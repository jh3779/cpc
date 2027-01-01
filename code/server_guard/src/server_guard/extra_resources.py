"""추가 자원 확인 흐름(D-101 ②) — CPC가 만든 기록이 없는 자원은 태그를 **다시 읽어** 근거와 함께 보여 주고, **자원마다 소유자가 정리 후보·보존을 확인하기 전에는 아무것도 지우지 않는다.**

- 대상(`find_extra`): 범위(`env=test`) 안에 있고 `keep=true`가 아니며 CPC가 만든 표시(`created-by=agent`·`provision-id`)가 없는 자원. 목록의 태그가 아니라 **개별 조회로 다시 읽은 태그**로 판정하고 근거를 만든다.
- 확인(`ExtraDecisions.confirm`): 승인자만, 자원마다 `cleanup`/`keep` 중 하나. 확인은 **그때 읽은 종류·ID·모든 태그의 지문**(digest)에 묶이고 감사 기록에 남는다 — 태그가 하나라도 바뀌면 효력이 없어지고 다시 묻는다.
- 제안(`ExtraResourceProposer`): 확인 없음·변경됨·읽지 못함 → `ask_owner`(후보가 아니다) / 보존 → `keep` / 정리 → 그 종류의 정리 후보. **정리 확인은 삭제 승인이 아니다** — 후보는 기존 파이프라인의 복원 시험→사람 승인→게이트(D-099·D-100)를 그대로 거친다.

한계(알려진-한계-목록 K-34): 확인 기록은 메모리에만 있어 재시작하면 사라진다(다시 묻는다 — 안전한 쪽). 같은 이름으로 다시 만든 자원은 태그가 같으면 구별하지 못한다(삭제는 승인·게이트가 다시 막는다). CPC가 만든 표시는 태그라서 사람이 붙일 수 있다 —
붙이면 이 흐름 밖(만료 정리)으로 갈 뿐 승인·게이트를 건너뛰지는 않는다. 기본 조회에 없는 종류(함수·보안 그룹·프로파일·DB, #114)는 종류별로 따로 읽는다.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .pipeline import Item
from .port import DB_KINDS, CloudError, NotFound
from .tag_digest import digest_of

CHOICES = ("cleanup", "keep")
KNOWN_TAGS = ("env", "expires", "keep", "owner", "responsible")                    # 태그 인식: 이 키만 뜻을 안다(나머지는 키 이름만 보여 준다)
EXTRA_UNCONFIRMED = "extra_resource_unconfirmed"
EXTRA_CHANGED = "extra_resource_changed_since_confirmation"
EXTRA_UNREADABLE = "extra_resource_tags_unreadable"
EXTRA_KEPT = "extra_resource_kept_by_owner"
EXTRA_CONFIRMED = "extra_resource_confirmed_cleanup"
EXTRA_SERVER_RUNNING = "extra_server_running"                       # 확인한 서버가 실행 중 — 자동으로 멈추지 않고 소유자에게 되묻는다
EXTRA_KIND_UNREADABLE = "extra_kind_unreadable"                     # 종류 전체를 조회하지 못했다 — 「추가 자원 없음」으로 보지 않는다
ON_REQUEST_KINDS = ("function", "security_group", "instance_profile", *DB_KINDS)   # 기본 목록에 없고 종류를 지정해야 보이는 종류(실제 어댑터의 `_ON_REQUEST_ONLY`)


def _cpc_created(tags: dict[str, str]) -> bool:
    return tags.get("created-by") == "agent" or "provision-id" in tags


def _in_scope(tags: dict[str, str], scope: tuple[str, str]) -> bool:
    return tags.get(scope[0]) == scope[1] and tags.get("keep") != "true"


@dataclass(frozen=True)
class ExtraResource:
    resource_id: str
    kind: str
    tags: tuple[tuple[str, str], ...]                                   # 다시 읽은 태그 전부(정렬)
    digest: str                                                         # 종류·ID·모든 태그의 지문 — 확인이 묶이는 대상

    @property
    def recognized(self) -> tuple[tuple[str, str], ...]:
        return tuple((k, v) for k, v in self.tags if k in KNOWN_TAGS)

    @property
    def unrecognized(self) -> tuple[str, ...]:
        return tuple(k for k, _ in self.tags if k not in KNOWN_TAGS)

    @property
    def evidence(self) -> tuple[tuple[str, Any], ...]:
        ev: list[tuple[str, Any]] = [(f"tags.{k}", v) for k, v in self.recognized]
        if self.unrecognized:
            ev.append(("unrecognized_tags", ",".join(self.unrecognized)))
        return tuple(ev)


def _digest(resource_id: str, kind: str, tags: tuple[tuple[str, str], ...]) -> str:
    return digest_of(resource_id, kind, tags)                           # 삭제 게이트가 지울 때 계산하는 값과 같다(`tag_digest.py`)


def _listed(cloud: Any, unreadable_kinds: list[str] | None) -> list[Any]:
    """기본 목록 + 기본 목록에 없는 종류를 **종류별로** 읽은 목록(ID·종류 중복 제거). 어떤 종류를 읽지 못하면 `unreadable_kinds`에 담고(넘기지 않으면 예외를 올린다)
    조용히 「없음」으로 보지 않는다 — 실제 어댑터는 함수·보안 그룹·인스턴스 프로파일·DB를 종류를 지정해야만 돌려준다."""
    seen: dict[tuple[str, str], Any] = {(r.kind, r.id): r for r in cloud.list_inventory()}
    for kind in ON_REQUEST_KINDS:
        try:
            rows = cloud.list_inventory(kinds=(kind,))
        except CloudError:
            if unreadable_kinds is None:
                raise
            unreadable_kinds.append(kind)
            continue
        for r in rows:
            seen.setdefault((r.kind, r.id), r)
    return list(seen.values())


def find_extra(cloud: Any, scope: tuple[str, str] = ("env", "test"), *, unreadable: list[tuple[str, str]] | None = None,
               unreadable_kinds: list[str] | None = None) -> list[ExtraResource]:
    """추가 자원. 목록의 태그로 범위를 거른 뒤 **개별 조회로 태그를 다시 읽어** 다시 판정한다. 다시 읽지 못한 자원은 `unreadable`에 `(ID, 종류)`로, 읽지 못한 종류는
    `unreadable_kinds`에 담고(넘기지 않으면 예외를 올린다) 조용히 빼지 않는다. 그 사이 사라진 자원(`NotFound`)만 건너뛴다."""
    out: list[ExtraResource] = []
    for listed in _listed(cloud, unreadable_kinds):
        if _cpc_created(listed.tags) or not _in_scope(listed.tags, scope):
            continue
        try:
            fresh = cloud.get(listed.id, listed.kind)
        except NotFound:
            continue
        except CloudError:
            if unreadable is None:
                raise
            unreadable.append((listed.id, listed.kind))
            continue
        if _cpc_created(fresh.tags) or not _in_scope(fresh.tags, scope):
            continue
        tags = tuple(sorted(fresh.tags.items()))
        out.append(ExtraResource(fresh.id, fresh.kind, tags, _digest(fresh.id, fresh.kind, tags)))
    return out


@dataclass(frozen=True)
class Decision:
    resource_id: str
    choice: str
    digest: str
    confirmed_by: str


@dataclass
class ExtraDecisions:
    """소유자가 자원마다 내린 확인. 메모리에만 둔다 — 잃으면 다시 묻는다(안전한 쪽). 승인자 집합은 파이프라인과 같은 값을 넘긴다."""
    audit: Any
    approvers: frozenset[str]
    _by_id: dict[str, Decision] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)      # 감사 기록의 순서와 저장된 확인이 같도록 한 번에 하나씩

    def confirm(self, extra: ExtraResource, choice: str, confirmed_by: str) -> Decision:
        """`choice`가 `CHOICES`가 아니거나 `confirmed_by`가 승인자가 아니면 아무것도 기록하지 않고 `ValueError`. 감사 기록을 먼저 쓰고, 쓰지 못하면 확인도 남지 않는다."""
        if choice not in CHOICES:
            raise ValueError(f"choice must be one of {CHOICES}")
        if confirmed_by not in self.approvers:
            raise ValueError("confirmed_by is not an approver")
        d = Decision(extra.resource_id, choice, extra.digest, confirmed_by)
        with self._lock:
            self.audit.append("extra_resource_decision", resource_id=extra.resource_id, actor=confirmed_by, code=choice,
                              details={"digest": extra.digest, "kind": extra.kind, "tags": dict(extra.tags)})
            self._by_id[extra.resource_id] = d
        return d

    def get(self, resource_id: str) -> Decision | None:
        return self._by_id.get(resource_id)


class ExtraResourceProposer:
    """추가 자원을 정리 후보로 올리는 제안자(규칙). 확인이 없거나 그 뒤 바뀌었거나 읽지 못한 자원은 **묻기만 하고**, 정리로 확인된 자원만 후보로 올린다."""

    def __init__(self, decisions: ExtraDecisions) -> None:
        self.decisions = decisions

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        return self.assess(cloud).items

    def assess(self, cloud: Any) -> "ExtraAssessment":
        """한 번 읽은 결과로 제안 항목과 화면에 보일 태그·지문을 함께 만든다(상태와 지문이 서로 다른 시점의 값이 되지 않게)."""
        out: list[Item] = []
        unreadable: list[tuple[str, str]] = []
        unreadable_kinds: list[str] = []
        found = find_extra(cloud, unreadable=unreadable, unreadable_kinds=unreadable_kinds)
        for kind in unreadable_kinds:
            out.append(Item(f"unchecked:{kind}", kind, "ask_owner", "none", EXTRA_KIND_UNREADABLE))
        for rid, kind in unreadable:
            out.append(Item(rid, kind, "ask_owner", "none", EXTRA_UNREADABLE))
        for e in sorted(found, key=lambda e: (e.kind, e.resource_id)):
            d = self.decisions.get(e.resource_id)
            if d is None:
                out.append(Item(e.resource_id, e.kind, "ask_owner", "none", EXTRA_UNCONFIRMED, e.evidence))
            elif d.digest != e.digest:
                out.append(Item(e.resource_id, e.kind, "ask_owner", "none", EXTRA_CHANGED, e.evidence))
            elif d.choice == "keep":
                out.append(Item(e.resource_id, e.kind, "keep", "none", EXTRA_KEPT, e.evidence + (("confirmed_by", d.confirmed_by),)))
            else:
                out.append(self._cleanup_item(cloud, e, d))
        return ExtraAssessment(out, {e.resource_id: e for e in found}, list(unreadable_kinds))

    @staticmethod
    def _cleanup_item(cloud: Any, e: ExtraResource, d: Decision) -> Item:
        ev = e.evidence + (("confirmed_by", d.confirmed_by),)
        if e.kind in _MANUAL_REASONS:                                   # 삭제 게이트가 아직 다루지 않는다(kind_not_supported) — 확인해도 사람에게 묻는다(종류별 사유 코드)
            return Item(e.resource_id, e.kind, "ask_owner", "none", _MANUAL_REASONS[e.kind], ev)
        if e.kind == "instance":                                                    # 서버는 멈춰 있을 때만 삭제 후보. 실행 중이면 자동으로 멈추지 않고 묻는다(멈춤 요청의 무응답 처리는 소유자가 정하지 않았다)
            try:
                state = cloud.get(e.resource_id).state
            except CloudError:
                state = None
            if state == "running":
                return Item(e.resource_id, e.kind, "ask_owner", "none", EXTRA_SERVER_RUNNING, ev)
            if state != "stopped":
                return Item(e.resource_id, e.kind, "ask_owner", "none", EXTRA_SERVER_UNSETTLED, ev)
        return Item(e.resource_id, e.kind, "cleanup", "delete", EXTRA_CONFIRMED, ev, tag_digest=d.digest)   # 확인한 때의 지문 — 승인 요청·승인을 거쳐 삭제 게이트가 지울 때 다시 대조한다


# ── 웹 연결(#330)이 쓰는 이름. 위쪽 줄 번호를 문서가 인용하므로 파일 끝에 둔다 ──
EXTRA_FUNCTION_MANUAL = "extra_function_manual"
EXTRA_DB_SNAPSHOT_MANUAL = "extra_db_snapshot_manual"
EXTRA_SNAPSHOT_MANUAL = "extra_snapshot_manual"
EXTRA_DB_INSTANCE_MANUAL = "extra_db_instance_manual"
_MANUAL_REASONS = {"function": EXTRA_FUNCTION_MANUAL, "snapshot": EXTRA_SNAPSHOT_MANUAL, "db_snapshot": EXTRA_DB_SNAPSHOT_MANUAL,
                   "db_instance": EXTRA_DB_INSTANCE_MANUAL}
EXTRA_SERVER_UNSETTLED = "extra_server_state_unsettled"
# 화면·API가 쓰는 상태 이름(기능명세서 3·4절). 종류 전체를 읽지 못한 항목(`EXTRA_KIND_UNREADABLE`)은 자원 행이 아니라 `unreadableKinds`로 따로 나간다.
STATUS_BY_REASON = {EXTRA_UNCONFIRMED: "unconfirmed", EXTRA_CHANGED: "changed", EXTRA_KEPT: "kept", EXTRA_CONFIRMED: "confirmed",
                    EXTRA_SERVER_RUNNING: "server_running", EXTRA_SERVER_UNSETTLED: "server_unsettled", EXTRA_FUNCTION_MANUAL: "manual",
                    EXTRA_SNAPSHOT_MANUAL: "manual", EXTRA_DB_SNAPSHOT_MANUAL: "manual", EXTRA_DB_INSTANCE_MANUAL: "manual", EXTRA_UNREADABLE: "unreadable"}
BLOCKING_REASONS = frozenset({EXTRA_UNCONFIRMED, EXTRA_CHANGED, EXTRA_UNREADABLE, EXTRA_KIND_UNREADABLE})    # 소유자가 풀기 전에는 백업을 만들지 않는 사유


@dataclass(frozen=True)
class ExtraAssessment:
    items: list[Item]
    found: dict[str, ExtraResource]                                     # 자원 ID → 다시 읽은 태그·지문(읽지 못한 자원은 없다)
    unreadable_kinds: list[str]


def is_cpc_created(tags: dict[str, str]) -> bool:
    """CPC가 만든 표시(`created-by=agent`·`provision-id`)가 있는가 — 없으면 추가 자원이다(`find_extra`)."""
    return _cpc_created(tags)
