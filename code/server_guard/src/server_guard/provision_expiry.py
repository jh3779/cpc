"""만료 탐지와 정리 흐름 연결 — 사용 기한이 지난 자원을 찾고(`find_expired`) 정리 후보로 올린다(`ExpiryProposer`).

`provision.py`에서 분리한 부분(동작 불변). 생성 게이트·실행·복구와 이름을 공유하지 않는다. `provision.py`가 같은 이름으로 다시 내보낸다. 이 모듈은 `provision`을 import하지 않는다.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .detectors import Finding
from .pipeline import Item
from .port import DB_KINDS as _DB_KINDS
from .port import AccessDenied, CloudTimeout, CloudUnavailable


def find_expired(cloud: Any, now: datetime, scope: tuple[str, str] = ("env", "test"), *, unchecked: list[str] | None = None) -> list[Finding]:
    """사용 기한(expires 태그, 그날까지 포함)이 지난 자원. keep=true·태그가 읽히지 않는 환경의 자원은 대상이 아니다.
    DB(`_DB_KINDS`)는 어댑터 기본 전체 조회에 없어(#114) 따로 읽는다. **DB를 못 읽으면 조용히 빼지 않는다**: `unchecked`를 넘기면 못 읽은 종류를 거기에 담고 DB 아닌
    만료는 그대로 돌려주며(RDS 읽기 권한이 없는 자격에서도 다른 만료를 찾는다), 넘기지 않으면 예외를 그대로 올린다."""
    out: list[Finding] = []
    resources = {(r.kind, r.id): r for r in cloud.list_inventory()}                 # (종류, ID)로 합친다 — 종류가 다르면 ID가 같을 수 있다(자동 리뷰 #124)
    try:
        resources.update({(r.kind, r.id): r for r in cloud.list_inventory(list(_DB_KINDS))})
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        if unchecked is None:
            raise
        unchecked.extend(_DB_KINDS)
    for r in resources.values():
        raw = r.tags.get("expires")
        if not raw or r.tags.get(scope[0]) != scope[1] or r.tags.get("keep") == "true":
            continue
        try:
            if date.fromisoformat(raw) < now.date():
                out.append(Finding(r.id, r.kind, "expired", (("tags.expires", raw),)))
        except ValueError:
            continue
    return out


_RANK = {"instance": 0, "volume": 1, "log_group": 2, "role": 3, "function": 4}


class ExpiryProposer:
    """만료된 자원을 정리 후보로 올리는 제안자(규칙). 삭제는 기존 파이프라인의 복원 시험→승인→게이트 재검사를 그대로 거친다.
    함수는 삭제 게이트가 아직 다루지 않으므로(kind_not_supported) 삭제를 제안하지 않고 소유자에게 묻는다."""

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        out: list[Item] = []
        unchecked: list[str] = []
        for f in sorted(find_expired(cloud, now, unchecked=unchecked), key=lambda f: (_RANK.get(f.kind, 9), f.resource_id)):
            if f.kind == "function":
                out.append(Item(f.resource_id, f.kind, "ask_owner", "none", "expired_function_manual", f.evidence))
            else:
                out.append(Item(f.resource_id, f.kind, "cleanup", "delete", "expired", f.evidence))
        if unchecked:                                  # DB를 못 읽었다 — 조용히 빼지 않고 알림 항목으로 남긴다(자원을 건드리지 않는다, `warn`은 알리기만 한다)
            out.append(Item("rds-unchecked", "db_instance", "warn", "none", "expired_db_unchecked", (("unchecked_kinds", ",".join(unchecked)),)))
        return out
