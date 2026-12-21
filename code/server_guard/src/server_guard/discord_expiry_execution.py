"""Explicit entry point for unattended Discord expiry using the existing deletion gate."""
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from .audit import FileAuditLog
from .discord_notifications import Destination
from .discord_responses import ResponseStore
from .executor import DurableIntentLog, ExecResult, execute_delete, resolve_unknown_dispatch
from .gate import Approval, Decision, Ledger, Verdict


class _ExpiryChanged(Exception):
    """The reservation failed right before dispatch; nothing was sent to the cloud."""


class _ReservingIntents:
    """Delegates to the real intent log and reserves the expiry just before the dispatch mark.

    A raise here is released by the executor's existing `except BaseException` path (the intent
    is freed and the cloud is never called), so `executor.py` needs no change.
    """

    def __init__(self, inner: DurableIntentLog, reserve: Callable[[], bool]) -> None:
        self._inner = inner
        self._reserve = reserve

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def dispatching(self, request_id: str, at: str = "") -> bool:
        if not self._reserve():
            raise _ExpiryChanged()
        return self._inner.dispatching(request_id, at)


def execute_expiry_deletion(
    *, store: ResponseStore, resource_id: str, assignment: int, generation: int,
    approver_channel: Destination, approval: Approval | None, cloud: Any,
    ledger: Ledger, intents: DurableIntentLog, **gate: Any,
) -> ExecResult:
    """Require external approval and recheck expiry immediately before dispatch."""
    if not isinstance(intents, DurableIntentLog):
        raise ValueError("expiry deletion requires a durable intent log")
    key = (resource_id, assignment, generation)

    def reserve_dispatch() -> bool:
        assert approval is not None
        return store.reserve_automatic_deletion(
            *key, approver_channel=approver_channel, request_id=approval.request_id,
            intent_path=str(intents.path.resolve()),
        )

    with intents.exclusive_resolve():
        if not store.automatic_deletion_ready(*key, approver_channel=approver_channel):
            return ExecResult("HELD", Decision(Verdict.HOLD, "expiry_not_ready", ("expiry_not_ready",)))
        try:
            return execute_delete(
                cloud=cloud, ledger=ledger, intents=_ReservingIntents(intents, reserve_dispatch),
                resource_id=resource_id, approval=approval, action="delete", now=store.now(), **gate,
            )
        except _ExpiryChanged:
            return ExecResult("HELD", Decision(Verdict.HOLD, "expiry_changed", ("expiry_changed",)))


def recover_expiry_reservation(*, store: ResponseStore, resource_id: str, intents: DurableIntentLog) -> bool:
    """Close an unflagged intent before reopening its matching expiry reservation."""
    with intents.exclusive_resolve():
        reservation = store.automatic_deletion_reservation(resource_id)
        intent_path = str(intents.path.resolve())
        if reservation is None or reservation[1] != intent_path:
            return False
        request_id, _ = reservation
        entry = intents.entry(request_id)
        if (entry is None or entry["resource_id"] != resource_id or entry["action"] != "delete"
                or entry.get("dispatching")):
            return False
        if entry["phase"] == "intent":
            if not intents.begin_close_unflagged(request_id):
                return False
        elif entry["phase"] not in ("closing", "closed"):
            return False
        intents.finish_close(request_id)
        return store.release_automatic_deletion(resource_id, request_id, intent_path)


def resolve_expiry_unknown_dispatch(
    *, store: ResponseStore, resource_id: str, request_id: str, intents: DurableIntentLog,
    cloud: Any, audit: FileAuditLog, operator: str, authorized_operators: frozenset[str],
    evidence_ref: str, min_wait: timedelta,
) -> bool:
    """Reopen only the reservation backed by a recorded, verified final provider failure."""
    if not isinstance(intents, DurableIntentLog) or not isinstance(audit, FileAuditLog):
        raise ValueError("durable intents and audit are required")
    if not operator.strip() or operator not in authorized_operators:
        raise PermissionError("an authorized operator is required")
    if not evidence_ref.strip() or min_wait < timedelta(0):
        raise ValueError("an evidence reference and a nonnegative wait are required")
    intent_path = str(intents.path.resolve())
    if store.automatic_deletion_reservation(resource_id) != (request_id, intent_path):
        return False
    entry = intents.entry(request_id)
    if (entry is None or entry["resource_id"] != resource_id or entry["action"] != "delete"
            or not entry.get("dispatching")):
        return False

    # The existing resolver serializes evidence checking and saves the audit before closing.
    resolve_unknown_dispatch(
        intents, request_id, cloud=cloud, audit=audit, resolved_by=operator,
        evidence_kind="provider_call_failed", evidence_ref=evidence_ref,
        now=store.now(), min_wait=min_wait,
    )
    entry = intents.entry(request_id)
    if entry is None or entry["phase"] != "closed":
        return False
    # Replay safely if interrupted after closing the intent and before reopening SQLite.
    if not audit.has_event("dispatch_resolved", request_id=request_id, code="owner_confirmed"):
        return False
    if not any(event["event"] == "dispatch_resolved" and event["request_id"] == request_id
               and event["resource_id"] == resource_id and event["code"] == "owner_confirmed"
               and event.get("details", {}).get("evidence_kind") == "provider_call_failed"
               for event in audit.entries):
        return False
    return store.release_automatic_deletion(resource_id, request_id, intent_path)
