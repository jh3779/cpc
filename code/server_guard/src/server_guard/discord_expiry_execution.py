"""Entry point for an *approved* expiry deletion, driven from Discord state, using the existing deletion gate.

This is NOT the no-response automatic deletion of FR-36: the existing gate still needs a human
`Approval`, so calling it with none is refused (`no_approval`). The unattended path needs a separate
permit and gate and is not built here. Names containing `automatic` in `ResponseStore` are historical.
"""
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from .audit import FileAuditLog
from .discord_notifications import Destination
from .discord_responses import ResponseStore
from .executor import DurableIntentLog, ExecResult, execute_delete, resolve_unknown_dispatch
from .gate import Approval, Decision, Ledger, Verdict


_NOT_DELETED_CODES = frozenset({"access_denied", "not_permitted", "resource_in_use"})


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
    """Delete an expired resource only with a human `Approval`; recheck expiry right before dispatch.

    No approval means `DENIED/no_approval` (this is not the FR-36 no-response deletion). When the
    provider definitively refuses (nothing was deleted), the expiry reservation is released so the
    same approval can be retried.
    """
    if not isinstance(intents, DurableIntentLog):
        raise ValueError("expiry deletion requires a durable intent log")
    key = (resource_id, assignment, generation)

    intent_path = str(intents.path.resolve())
    reserved = False

    def reserve_dispatch() -> bool:
        nonlocal reserved
        assert approval is not None
        reserved = store.reserve_automatic_deletion(
            *key, approver_channel=approver_channel, request_id=approval.request_id,
            intent_path=intent_path,
        )
        return reserved

    with intents.exclusive_resolve():
        if not store.automatic_deletion_ready(*key, approver_channel=approver_channel):
            return ExecResult("HELD", Decision(Verdict.HOLD, "expiry_not_ready", ("expiry_not_ready",)))
        try:
            result = execute_delete(
                cloud=cloud, ledger=ledger, intents=_ReservingIntents(intents, reserve_dispatch),
                resource_id=resource_id, approval=approval, action="delete", now=store.now(), **gate,
            )
        except _ExpiryChanged:
            return ExecResult("HELD", Decision(Verdict.HOLD, "expiry_changed", ("expiry_changed",)))
        except BaseException:
            # The executor released the intent and re-raised (for example the dispatch mark could not be
            # saved). With no intent left nothing was sent, so reopen the expiry reservation.
            if reserved and approval is not None and intents.entry(approval.request_id) is None:
                try:
                    store.release_automatic_deletion(resource_id, approval.request_id, intent_path)
                except Exception:  # noqa: BLE001 - recovery can still close it later
                    pass
            raise
        if (reserved and approval is not None and result.status == "DENIED" and result.decision is not None
                and result.decision.code in _NOT_DELETED_CODES):
            # The provider definitively refused: the executor freed the intent, so free the reservation too.
            store.release_automatic_deletion(resource_id, approval.request_id, intent_path)
        return result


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
