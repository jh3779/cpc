"""복원 검사에 `block_integrity`를 **켜는 옵션**(D-100 S2b) — `Boto3Cloud`의 믹스인. **기본은 꺼져 있다**(켜지 않으면 이 모듈은 아무것도 하지 않는다).

켜는 방법은 `enable_block_integrity(ledger, account)` 하나뿐이다. 읽기 어댑터는 여기서 **총 시도 1회 클라이언트로 직접 만든다** — 임의 클라이언트를 받으면 재시도로 장부에 없는 호출이 나갈 수 있다(#312 자동 리뷰).
켠 뒤의 복원 검사는 **얕은 검사가 성공했을 때만** 블록 검사를 이어 하고, 결과는 더 깊은 증거를 주장하지 않는다:
- 블록 검사 성공 → `block_integrity`(요구 깊이 `content`에는 여전히 못 미쳐 게이트는 삭제를 보류한다)
- 블록 읽기 권한 거부 → 얕은 검사 결과 그대로(`shallow`, 사유 `block_read_denied`)
- 체크섬 불일치·읽기 실패·원장 저장 실패 → 실패(`FAILED`), 상한 도달·원장을 읽지 못함 → `BUDGET_EXHAUSTED`(게이트가 보류로 읽는다)
호출 횟수 제한은 `block_integrity.check_block_integrity`와 원장(`restore_budget`)이 호출 전에 건다. **실제 AWS 호출은 이 옵션을 소유자가 켠 뒤에만 일어난다**(DEC-006)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .block_integrity import SnapshotBlockReader, check_block_integrity
from .boto3_ebs import Boto3SnapshotBlockReader, ebs_client
from .model import RestoreCheck

_ACCOUNT = re.compile(r"^\d{12}$")


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


@dataclass
class _BlockCheck:
    reader: SnapshotBlockReader
    ledger: Any
    account: str
    today: Callable[[], str]


class _BlockCheckMixin:
    _block: _BlockCheck | None = None                       # 기본 꺼짐

    def enable_block_integrity(self, ledger: Any, account: str, *, today: Callable[[], str] | None = None) -> None:
        """복원 검사 뒤에 블록 무결성 검사를 잇는다. `ledger`는 호출 예산 원장(실제 사용에는 `FileBudgetLedger`), `account`는 12자리 계정 번호(상한이 계정·리전·UTC 날짜별로 걸린다).
        `today`는 UTC 날짜를 돌려주는 함수(시험용 시계, 기본은 지금의 UTC 날짜)."""
        if ledger is None:
            raise ValueError("호출 예산 원장이 필요하다")
        if not isinstance(account, str) or not _ACCOUNT.match(account):
            raise ValueError("계정 번호는 12자리 숫자여야 한다")
        reader = Boto3SnapshotBlockReader(ebs_client(self._session, self.region))     # type: ignore[attr-defined]
        self._block = _BlockCheck(reader, ledger, account, today or _utc_today)

    def _deepen(self, volume_id: str, snapshot_id: str, shallow: RestoreCheck) -> RestoreCheck:
        """얕은 검사 결과에 블록 검사를 더한다. 꺼져 있거나 얕은 검사가 성공이 아니면 그대로 돌려준다(호출 없음)."""
        block = self._block
        if block is None or shallow.status != "SUCCEEDED":
            return shallow
        res = check_block_integrity(block.reader, block.ledger, volume_id=volume_id, snapshot_id=snapshot_id,
                                    day=block.today(), account=block.account, region=self.region)   # type: ignore[attr-defined]
        return res.check                                                 # 성공은 `block_integrity`, 읽기 거부는 `shallow`(검사기가 이미 더 깊은 증거를 주장하지 않게 돌려준다)
