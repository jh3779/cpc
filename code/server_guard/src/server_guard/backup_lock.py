"""원본을 지우기 전에 백업 스냅샷을 잠그고, 잠겨 있는지 확인한다(D-149 ①).

잠근 스냅샷은 기간 안에는 IAM 권한과 상관없이 지울 수 없다. CPC는 잠금을 풀지 않고, 잠금이 끝난 백업도 지우지 않는다(D-149 ②).
게이트가 쓰는 안전 규칙이다 — 실제 클라우드 어댑터를 가져오지 않는다."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Mapping

LOCK_DAYS = 14
MIN_REMAINING = timedelta(days=7)          # 삭제하는 순간 잠금이 이만큼은 남아 있어야 한다
_LOCKED_STATES = frozenset({"governance", "compliance"})      # `compliance-cooloff`는 아직 풀 수 있어 잠긴 것으로 보지 않는다


def _state(cloud: Any, snapshot_id: str, now: datetime) -> tuple[str | None, bool]:
    """(보류 이유 코드, CPC가 잠가도 되는가). 충분히 오래 잠겨 있으면 (None, False)."""
    try:
        lock = cloud.snapshot_lock(snapshot_id)
        if lock is None or lock.state == "expired":
            return "backup_not_locked", True
        if lock.state == "compliance-cooloff":
            return "backup_not_locked", False                    # 다시 잠그면 기관이 고른 더 강한 방식을 거버넌스로 낮춘다
        if lock.state not in _LOCKED_STATES or lock.expires_at is None:
            return "backup_lock_unknown", False
        if lock.expires_at - now >= MIN_REMAINING:
            return None, False
        return "backup_not_locked", False                        # 이미 걸린 잠금은 늘리지 않는다: 읽은 뒤 기관이 더 늘렸으면 14일로 줄이게 된다
    except Exception:                                            # noqa: BLE001 — 읽지 못한 모든 이유는 보류다(잠금 조회가 없는 어댑터 포함)
        return "backup_lock_unknown", False


def ensure_locked(cloud: Any, snapshot_id: str, now: datetime, before_call: Callable[[], None] = lambda: None) -> str | None:
    """잠겨 있지 않으면(만료 포함) 잠그고 **다시 읽어** 확인한다. 보류 이유 코드 또는 None.

    상태를 읽지 못하면 잠그지 않는다: 기관이 더 길게 걸어 둔 잠금을 14일로 줄일 수 있다. 잠금 호출의 오류는 결과로 쓰지 않는다 — 응답만 유실됐을 수 있어 다시 읽은 상태로 정한다.
    백업 나이 기준은 기본 24시간이라 그 값에서는 CPC가 건 잠금이 7일 아래로 남지 않는다. 기준을 늘리면 나이는 통과하고 잠금은 7일보다 짧아 보류될 수 있다(두 검사는 따로 한다). `[알려진 한계]` 잠금이 없다고 읽은 직후 기관이 처음으로 더 긴 잠금을 걸면 14일로 바뀔 수 있다(조건부 쓰기가 없다).
    `before_call`은 잠금 호출 직전에 부른다. 여기서 난 예외는 그대로 나가 잠그지 않는다 — 호출 전 기록을 저장하지 못한 경우다(D-123 ④)."""
    code, may_lock = _state(cloud, snapshot_id, now)
    if not may_lock:
        return code
    before_call()
    try:
        cloud.lock_snapshot(snapshot_id, LOCK_DAYS)
    except Exception:                                            # noqa: BLE001
        pass
    return _state(cloud, snapshot_id, now)[0]


def cannot_be_extended(cloud: Any, snapshot_id: str, now: datetime) -> bool:
    """잠금이 이미 걸려 있는데 모자라다(7일 미만·유예 중). CPC는 걸린 잠금을 고치지 않으므로 이 백업으로는 지울 수 없다."""
    return _state(cloud, snapshot_id, now) == ("backup_not_locked", False)


def backup_lock_hold(cloud: Any, backups: Mapping[str, str], now: datetime) -> str | None:
    """`backups`는 볼륨 ID → 게이트가 백업으로 인정한 스냅샷 ID. 하나라도 잠금을 확인하지 못하면 보류 이유 코드를 돌려준다."""
    for snapshot_id in backups.values():
        if (code := _state(cloud, snapshot_id, now)[0]) is not None:
            return code
    return None
