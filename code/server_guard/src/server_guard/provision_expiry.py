"""만료 탐지와 정리 흐름 연결 — 사용 기한이 지난 자원을 찾고(`find_expired`) 정리 후보로 올린다(`ExpiryProposer`).

`provision.py`에서 분리한 부분(동작 불변). 생성 게이트·실행·복구와 이름을 공유하지 않는다. `provision.py`가 같은 이름으로 다시 내보낸다. 이 모듈은 `provision`을 import하지 않는다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .detectors import Finding
from .expiry_day import expiry_day
from .pipeline import EXPIRED_REASON, Item
from .port import DB_KINDS as _DB_KINDS
from .port import AccessDenied, CloudError, CloudTimeout, CloudUnavailable


def find_expired(cloud: Any, now: datetime, scope: tuple[str, str] = ("env", "test"), *, unchecked: list[str] | None = None) -> list[Finding]:
    """사용 기한(expires 태그, 한국 시간으로 그날 끝까지 포함)이 지난 자원. keep=true·태그가 읽히지 않는 환경의 자원은 대상이 아니다.
    DB(`_DB_KINDS`)는 어댑터 기본 전체 조회에 없어(#114) 따로 읽는다. **DB를 못 읽으면 조용히 빼지 않는다**: `unchecked`를 넘기면 못 읽은 종류를 거기에 담고 DB 아닌
    만료는 그대로 돌려주며(RDS 읽기 권한이 없는 자격에서도 다른 만료를 찾는다), 넘기지 않으면 예외를 그대로 올린다."""
    today = expiry_day(now)                                # 시각 오류를 아래의 태그 형식 오류로 삼키지 않는다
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
            if date.fromisoformat(raw) < today:
                out.append(Finding(r.id, r.kind, "expired", (("tags.expires", raw),)))
        except ValueError:
            continue
    return out


# 삭제 게이트가 거부하는 종류 → 묻는 사유. 삭제 후보로 올리면 사람이 승인해도 지워지지 않는다. 스냅샷은 백업이라 누가 만들었든 지우지 않는다.
# DB 서버는 게이트에 DB 백업 검사기(`db_verifier`)를 넘겨야 허용되는데 정리 흐름이 아직 넘기지 않고, 백업 준비와 복원 검사도 디스크만 다룬다.
# 검사기만 연결하면 백업이 없어 승인 뒤에 거부된다. DB 스냅샷 준비·복원 검사·게이트의 결과 확인이 모두 이어진 것을 시험한 뒤에 여기와 `extra_resources._MANUAL_REASONS`에서 함께 뺀다
_MANUAL = {"function": "expired_function_manual", "snapshot": "expired_snapshot_manual", "db_snapshot": "expired_db_snapshot_manual",
           "db_instance": "expired_db_instance_manual"}
_RANK = {"instance": 0, "volume": 1, "log_group": 2, "role": 3, "function": 4}


def _server_item(cloud: Any, f: Finding) -> Item:
    """만료 서버: 멈춰 있으면 삭제, 실행 중이면 **중지부터** 제안한다(삭제는 다음 실행에서 따로 승인, D-099). 그 밖의 상태나 읽지 못한 경우는 묻는다."""
    try:
        state = cloud.get(f.resource_id).state
    except CloudError:
        state = None
    action = {"stopped": "delete", "running": "stop"}.get(state)
    if action is None:
        return Item(f.resource_id, f.kind, "ask_owner", "none", "expired_server_state_unsettled", f.evidence)
    return Item(f.resource_id, f.kind, "cleanup", action, EXPIRED_REASON, f.evidence)


def _volume_hold(cloud: Any, volume_id: str, items: list[Item]) -> str | None:
    """같은 작업에서 먼저 없앨 서버만 예외로 둔다. 실행 시 게이트는 분리 여부를 다시 확인한다."""
    try:
        volume = cloud.get(volume_id)
    except CloudError:
        return "expired_volume_unverified"
    if volume.attached_to is None:
        return None if volume.state == "available" else "expired_volume_unverified"
    if volume.state == "in-use" and any(i.kind == "instance" and i.action == "delete"
                                         and i.resource_id == volume.attached_to for i in items):
        return None
    return "expired_volume_attached"


class ExpiryProposer:
    """만료된 자원을 정리 후보로 올리는 제안자(규칙). 삭제는 기존 파이프라인의 복원 시험→승인→게이트 재검사를 그대로 거친다.
    서버는 멈춰 있을 때만 삭제를 제안하고 실행 중이면 중지를 제안한다(D-099). 이 실행에서 지우지 않는 서버에 붙은 볼륨과, 삭제 게이트가
    다루지 않는 종류(`_MANUAL`, kind_not_supported)는 삭제를 제안하지 않고 소유자에게 묻는다."""

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        out: list[Item] = []
        unchecked: list[str] = []
        for f in sorted(find_expired(cloud, now, unchecked=unchecked), key=lambda f: (_RANK.get(f.kind, 9), f.resource_id)):
            if f.kind in _MANUAL:
                out.append(Item(f.resource_id, f.kind, "ask_owner", "none", _MANUAL[f.kind], f.evidence))
            elif f.kind == "instance":
                out.append(_server_item(cloud, f))
            elif f.kind == "volume" and (hold := _volume_hold(cloud, f.resource_id, out)):   # 서버가 먼저 정렬되므로 `out`에 서버 판단이 모두 있다
                out.append(Item(f.resource_id, f.kind, "ask_owner", "none", hold, f.evidence))
            else:
                out.append(Item(f.resource_id, f.kind, "cleanup", "delete", EXPIRED_REASON, f.evidence))
        if unchecked:                                  # DB를 못 읽었다 — 조용히 빼지 않고 알림 항목으로 남긴다(자원을 건드리지 않는다, `warn`은 알리기만 한다)
            out.append(Item("rds-unchecked", "db_instance", "warn", "none", "expired_db_unchecked", (("unchecked_kinds", ",".join(unchecked)),)))
        return out


_DESTRUCTION = {"none": 0, "start": 0, "stop": 1, "delete": 2}      # 알 수 없는 동작은 가장 파괴적인 것으로 본다(`_destruction`)


def _destruction(item: Item) -> int:
    return _DESTRUCTION.get(item.action, 3)


class RuleAndExpiryProposer:
    """규칙 제안(`RuleProposer`)과 만료 제안(`ExpiryProposer`)을 한 정리 세션에 합친다(WBS 3.2, FR-18). 승인·복원 시험·게이트는 그대로 거친다 — 후보를 늘릴 뿐 승인을 줄이지 않는다.

    같은 자원(종류·ID)을 둘 다 올리면 **덜 파괴적인 제안 하나만** 남긴다(묻기·알림 < 중지 < 삭제). 규칙이 「묻는다」고 한 자원을 만료 제안이 삭제로 덮지 않게 하기 위해서이고,
    파괴 정도가 같으면 규칙 제안을 남긴다. 규칙 제안의 순서를 지키고 만료에만 있는 자원을 뒤에 붙인다. `idle_for`는 규칙 쪽 값을 그대로 노출한다(`_ScopedProposer`가 읽는다)."""

    def __init__(self, rules: Any, expiry: Any | None = None) -> None:
        self.rules = rules
        self.expiry = expiry if expiry is not None else ExpiryProposer()
        self.idle_for: timedelta | None = getattr(rules, "idle_for", None)

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        merged: dict[tuple[str, str], Item] = {}
        for item in [*self.rules.propose(cloud, now, active_functions), *self.expiry.propose(cloud, now, active_functions)]:
            key = (item.kind, item.resource_id)
            kept = merged.get(key)
            if kept is None or _destruction(item) < _destruction(kept):
                merged[key] = item
        return list(merged.values())
