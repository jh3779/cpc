"""삭제 게이트에 `content` 검증기(`content_check.py`)를 꽂는 연결층 — **모의 포트까지**(실제 AWS를 부르지 않는다. 실제 어댑터는 S5, 소유자 승인·비용 확인 뒤, DEC-006).

`gate.py`·`BackupVerifier`는 바꾸지 않는다. 게이트는 검증기의 `status(volume_id)`가 돌려주는 `check.status`·`check.level`만 읽으므로(`gate.py`의 `_check_backup_restore`),
`BackupVerifier`와 같은 모양(`request`·`status`)의 이 검증기가 `check_content`의 결과를 건네면 게이트의 판정 규칙(성공만 통과, 상한·모르는 상태·깊이 부족=보류)이 그대로 적용된다.

- **검증 실패·읽기 실패는 거부가 아니라 보류다**(D-107 (3)①, K-35). `check_content`가 `FAILED`로 돌려주는 모든 경우(목록 불일치·결과 읽기 실패·15분 초과·임시 자원 잔존·의도 기록 문제 등)를
  `INCONCLUSIVE`로 바꿔 건넨다. 게이트는 이를 「모르는 상태」로 읽어 보류하고(`restore_pending`), 일시적인 읽기 오류가 「백업이 틀렸다」는 최종 거부가 되지 않는다.
  이유(`reason`)는 그대로 남긴다. 어느 쪽이든 삭제는 허용되지 않는다(막힘 쪽). 게이트의 `FAILED`→거부 의미는 바꾸지 않는다(복원 모의 비교를 읽는 `BackupVerifier`가 쓴다).

- 검사는 스냅샷당 **한 번만** 돈다(`request`가 처음 불릴 때). 상태 조회·판정을 몇 번 불러도 과금 호출(볼륨 복원·임시 서버)은 늘지 않는다.
- `request`는 검사가 끝날 때까지 돌아오지 않는다(`check_content`가 15분 안에 결과를 기다린다). 모의에서는 즉시 끝난다.
- 결과는 이 프로세스의 메모리에만 둔다. 한 번 실패한 스냅샷은 같은 프로세스에서 다시 검사하지 않는다(막힘 쪽). 다시 검사하려면 새 스냅샷이나 새 프로세스다.
- 기준 목록은 스냅샷이 만들 때 기록한 값(`Snapshot.reference`)이다. 복원해서 계산한 값을 기준으로 쓰지 않는다(설계 3-1의 A).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from .backup import BackupStatus, BackupVerifier
from .content_check import IsolatedRestorePort, check_content
from .model import RestoreCheck

INCONCLUSIVE = "INCONCLUSIVE"        # 성공도 실패도 아닌 상태 — 게이트가 보류로 읽는다(모르는 상태 이름은 성공으로 읽지 않는다)


class ContentBackupVerifier(BackupVerifier):
    def __init__(self, cloud: Any, now: Callable[[], datetime], port: IsolatedRestorePort, ledger: Any, intents: Any, *, account: str, region: str,
                 day: str | Callable[[], str] | None = None, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        super().__init__(cloud, now)
        self.port, self.ledger, self.intents = port, ledger, intents
        self.account, self.region = account, region
        self._day = day if day is not None else (lambda: self.now().astimezone(timezone.utc).strftime("%Y-%m-%d"))     # 호출마다 그 시각의 UTC 날짜
        self._sleep, self._monotonic = sleep, monotonic
        self._results: dict[str, RestoreCheck] = {}  # snapshot_id -> 결과

    def request(self, volume_id: str, request_id: str | None = None, snapshot_id: str | None = None) -> str | None:
        """최신 완료 스냅샷(`snapshot_id`를 주면 그 스냅샷만)을 격리 복원으로 검사한다. `request_id`는 받기만 한다(검사가 자기 요청 태그를 만든다).
        이미 검사한 스냅샷이면 다시 돌리지 않는다."""
        snap = self._pick(volume_id, snapshot_id)
        if snap is None:
            return None
        if snap.id not in self._results:
            res = check_content(self.port, self.ledger, self.intents, volume_id=volume_id, snapshot_id=snap.id, reference=snap.reference, day=self._day,
                                account=self.account, region=self.region, sleep=self._sleep, monotonic=self._monotonic)
            check = res.check
            if check.status == "FAILED":                                       # 검증 실패·읽기 실패는 보류다(D-107) — 거부(`restore_failed`)로 굳히지 않는다
                check = RestoreCheck(INCONCLUSIVE, check.level, check.reason)
            self._results[snap.id] = check
        return snap.id

    def status(self, volume_id: str) -> BackupStatus | None:
        snap = self._newest_completed(volume_id)
        if snap is None:
            return None
        return BackupStatus(snap.id, self.now() - snap.created_at, self._results.get(snap.id))          # 요청하지 않았으면 None — 게이트가 보류로 읽는다
