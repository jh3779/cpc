"""추가 자원 확인 흐름(D-101 ②) — CPC가 만든 기록이 없는 자원은 태그를 **다시 읽어** 근거와 함께 보여 주고, **자원마다 소유자가 정리 후보·보존을 확인하기 전에는 아무것도 지우지 않는다.**

- 대상(`find_extra`): 범위(`env=test`) 안에 있고 `keep=true`가 아니며 CPC가 만든 표시(`created-by=agent`·`provision-id`)가 없는 자원. 목록의 태그가 아니라 **개별 조회로 다시 읽은 태그**로 판정하고 근거를 만든다.
- 확인(`ExtraDecisions.confirm`): 승인자만, 자원마다 `cleanup`/`keep` 중 하나. 확인은 **그때 읽은 종류·ID·모든 태그의 지문**(digest)에 묶이고 감사 기록에 남는다 — 태그가 하나라도 바뀌면 효력이 없어지고 다시 묻는다.
- 제안(`ExtraResourceProposer`): 확인 없음·변경됨·읽지 못함 → `ask_owner`(후보가 아니다) / 보존 → `keep` / 정리 → 그 종류의 정리 후보. **정리 확인은 삭제 승인이 아니다** — 후보는 기존 파이프라인의 복원 시험→사람 승인→게이트(D-099·D-100)를 그대로 거친다.

한계(알려진-한계-목록 K-34): 확인 기록은 메모리에만 있어 재시작하면 사라진다(다시 묻는다 — 안전한 쪽). 같은 이름으로 다시 만든 자원은 태그가 같으면 구별하지 못한다(삭제는 승인·게이트가 다시 막는다). CPC가 만든 표시는 태그라서 사람이 붙일 수 있다 —
붙이면 이 흐름 밖(만료 정리)으로 갈 뿐 승인·게이트를 건너뛰지는 않는다. DB 종류는 기본 조회에 없어(#114) 대상이 아니다.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .pipeline import Item
from .port import CloudError, NotFound

CHOICES = ("cleanup", "keep")
KNOWN_TAGS = ("env", "expires", "keep", "owner")                    # 태그 인식: 이 키만 뜻을 안다(나머지는 키 이름만 보여 준다)
EXTRA_UNCONFIRMED = "extra_resource_unconfirmed"
EXTRA_CHANGED = "extra_resource_changed_since_confirmation"
EXTRA_UNREADABLE = "extra_resource_tags_unreadable"
EXTRA_KEPT = "extra_resource_kept_by_owner"
EXTRA_CONFIRMED = "extra_resource_confirmed_cleanup"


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
    return hashlib.sha256(json.dumps([resource_id, kind, tags], ensure_ascii=False).encode("utf-8")).hexdigest()


def find_extra(cloud: Any, scope: tuple[str, str] = ("env", "test"), *, unreadable: list[tuple[str, str]] | None = None) -> list[ExtraResource]:
    """추가 자원. 목록의 태그로 범위를 거른 뒤 **개별 조회로 태그를 다시 읽어** 다시 판정한다. 다시 읽지 못한 자원은 `unreadable`에 `(ID, 종류)`로 담고(넘기지 않으면 예외를 올린다)
    조용히 빼지 않는다. 그 사이 사라진 자원(`NotFound`)만 건너뛴다."""
    out: list[ExtraResource] = []
    for listed in cloud.list_inventory():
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

    def confirm(self, extra: ExtraResource, choice: str, confirmed_by: str) -> Decision:
        """`choice`가 `CHOICES`가 아니거나 `confirmed_by`가 승인자가 아니면 아무것도 기록하지 않고 `ValueError`. 감사 기록을 먼저 쓰고, 쓰지 못하면 확인도 남지 않는다."""
        if choice not in CHOICES:
            raise ValueError(f"choice must be one of {CHOICES}")
        if confirmed_by not in self.approvers:
            raise ValueError("confirmed_by is not an approver")
        self.audit.append("extra_resource_decision", resource_id=extra.resource_id, actor=confirmed_by, code=choice,
                          details={"digest": extra.digest, "kind": extra.kind, "tags": dict(extra.tags)})
        d = Decision(extra.resource_id, choice, extra.digest, confirmed_by)
        self._by_id[extra.resource_id] = d
        return d

    def get(self, resource_id: str) -> Decision | None:
        return self._by_id.get(resource_id)


class ExtraResourceProposer:
    """추가 자원을 정리 후보로 올리는 제안자(규칙). 확인이 없거나 그 뒤 바뀌었거나 읽지 못한 자원은 **묻기만 하고**, 정리로 확인된 자원만 후보로 올린다."""

    def __init__(self, decisions: ExtraDecisions) -> None:
        self.decisions = decisions

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        out: list[Item] = []
        unreadable: list[tuple[str, str]] = []
        found = find_extra(cloud, unreadable=unreadable)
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
        return out

    @staticmethod
    def _cleanup_item(cloud: Any, e: ExtraResource, d: Decision) -> Item:
        ev = e.evidence + (("confirmed_by", d.confirmed_by),)
        if e.kind == "function":                                                    # 삭제 게이트가 아직 다루지 않는다(kind_not_supported) — 확인해도 사람에게 묻는다
            return Item(e.resource_id, e.kind, "ask_owner", "none", "extra_function_manual", ev)
        if e.kind == "instance":                                                    # 서버는 멈춰 있으면 삭제, 실행 중이면 중지부터(D-099). 그 밖의 상태·읽지 못함은 묻는다
            try:
                state = cloud.get(e.resource_id).state
            except CloudError:
                state = None
            action = {"stopped": "delete", "running": "stop"}.get(state)
            if action is None:
                return Item(e.resource_id, e.kind, "ask_owner", "none", "extra_server_state_unsettled", ev)
            return Item(e.resource_id, e.kind, "cleanup", action, EXTRA_CONFIRMED, ev)
        return Item(e.resource_id, e.kind, "cleanup", "delete", EXTRA_CONFIRMED, ev)
