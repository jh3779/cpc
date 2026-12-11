"""`block_integrity` 복원 검사(D-067 ②·D-100) — 스냅샷 블록을 **표본으로** 읽어 공급자가 돌려준 체크섬과 대조한다.

**이 검사가 말하는 것은 「스냅샷 데이터가 손상 없이 읽힌다」뿐이다.** 원본과 같다는 보장이 아니므로 결과 깊이는 `block_integrity`이고 `content`가 될 수 없다
(`content`는 백업 때 저장한 기준 목록과 복원 결과를 대조해야 한다 — 설계는 `docs/02_technical-design/복원-검사-2단계-설계-20261207.md`).

- 모든 호출은 `restore_budget`의 **영속 예약 뒤에만** 나간다(검사 1회 64회·하루·계정·리전 1,000회). 상한에 닿으면 더 호출하지 않고 성공으로 읽히지 않는 상태 `BUDGET_EXHAUSTED`를 돌려준다
  (게이트는 모르는 상태를 보류로 읽는다). 부분만 읽은 검사는 성공이 아니다.
- 블록이 한도보다 많으면 목록에서 **고르게 뽑은** 표본만 읽고, 읽은 수·전체 수를 결과에 함께 남긴다.
- 호출 결과를 원장에 저장하지 못하면(`finish`가 `False`) 성공·권한 거부·호출 오류 어느 경로에서든 검사를 멈추고 `ledger_record_failed`로 실패한다 — 성공으로 끝내지 않는다.
- 블록 읽기 권한이 거부되면 블록 검사를 하지 않은 것으로 보고 `shallow`를 돌려준다. 블록이 하나도 없는 스냅샷은 실패다.
- 이 모듈은 클라우드를 직접 부르지 않는다 — 읽기는 `SnapshotBlockReader`가 한다(실제 구현은 `boto3_ebs.py`, 실제 호출은 소유자 승인 뒤, DEC-006). 체크섬은 공급자가 돌려준 값(SHA256, Base64 — 공식 문서로 확인 ✅)과 비교한다. ⚠️ 체크섬이 무엇에 대한 값인지는 문서에 없다.
"""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from typing import Callable, Protocol

from .model import RestoreCheck
from .port import AccessDenied, CloudError
from .restore_budget import CALLS_PER_CHECK, RestoreCheckBudget

BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
_ALGORITHM = "SHA256"


@dataclass(frozen=True)
class BlockRef:
    index: int
    token: str                                              # 블록을 읽을 때 필요한 공급자 토큰


class SnapshotBlockReader(Protocol):
    def list_blocks(self, snapshot_id: str, next_token: str | None) -> tuple[list[BlockRef], str | None]: ...
    def read_block(self, snapshot_id: str, ref: BlockRef) -> tuple[bytes, str, str]:
        """(데이터, 공급자가 돌려준 체크섬(Base64), 체크섬 알고리즘)."""
        ...


@dataclass(frozen=True)
class BlockIntegrityResult:
    check: RestoreCheck
    blocks_read: int
    blocks_total: int | None                                # 목록을 끝까지 읽지 못했으면 None


def _fail(reason: str, read: int = 0, total: int | None = None) -> BlockIntegrityResult:
    return BlockIntegrityResult(RestoreCheck("FAILED", "block_integrity", reason), read, total)


def _unrecorded(read: int = 0, total: int | None = None) -> BlockIntegrityResult:
    """호출 결과를 원장에 남기지 못했다 — 어떤 경로에서든 이 사실이 먼저 보고된다(성공도 「검사하지 않음」도 아니다)."""
    return _fail("ledger_record_failed", read, total)


def _budget(read: int = 0, total: int | None = None) -> BlockIntegrityResult:
    return BlockIntegrityResult(RestoreCheck(BUDGET_EXHAUSTED, "block_integrity", "restore_check_budget"), read, total)


def _denied(read: int = 0, total: int | None = None) -> BlockIntegrityResult:
    return BlockIntegrityResult(RestoreCheck("SUCCEEDED", "shallow", "block_read_denied"), read, total)


class _LedgerUnavailable(Exception):
    """원장이 예약을 저장하지 못했다(디스크 오류 등) — 호출 전이므로 호출은 나가지 않았다. 검사기 밖으로 새지 않고 `ledger_unavailable` 실패가 된다."""


def check_block_integrity(reader: SnapshotBlockReader, ledger, *, volume_id: str, snapshot_id: str, day: str | Callable[[], str], account: str, region: str) -> BlockIntegrityResult:
    check_id = f"{volume_id}:{snapshot_id}"

    def reserve(api: str):
        try:
            return ledger.reserve(check_id=check_id, api=api, day=day() if callable(day) else day, account=account, region=region)   # 함수로 받으면 **호출마다** 그 시각의 UTC 날짜 — 자정을 넘긴 검사가 어제 날짜로 묶이지 않는다
        except OSError as exc:                              # 저장하지 못한 예약은 호출하지 않는다(RestoreCheckBudget은 호출자가 보류로 읽는다)
            raise _LedgerUnavailable from exc

    refs: list[BlockRef] = []
    token: str | None = None
    while True:                                             # 블록 목록(쪽마다 유료 호출 한 번)
        try:
            res = reserve("ListSnapshotBlocks")
        except RestoreCheckBudget:
            return _budget()
        except _LedgerUnavailable:
            return _fail("ledger_unavailable")
        try:
            page, token = reader.list_blocks(snapshot_id, token)
        except AccessDenied:
            return _unrecorded() if not ledger.finish(res, ok=False) else _denied()
        except CloudError as exc:
            return _unrecorded() if not ledger.finish(res, ok=False) else _fail(f"block_list_failed:{type(exc).__name__}")
        if not ledger.finish(res, ok=True):                 # 호출은 됐는데 결과를 남기지 못했다 — 감사 기록과 결과가 어긋나므로 이어가지 않는다
            return _unrecorded()
        refs.extend(page)
        if token is None:
            break
    total = len(refs)
    if total == 0:
        return _fail("no_blocks", 0, 0)
    refs.sort(key=lambda r: r.index)
    try:
        remaining = CALLS_PER_CHECK - ledger.used_for_check(check_id)
    except RestoreCheckBudget:
        return _budget(0, total)
    except OSError:
        return _fail("ledger_unavailable", 0, total)
    k = min(total, remaining)
    if k <= 0:
        return _budget(0, total)
    sample = [refs[(i * total) // k] for i in range(k)]     # 처음부터 끝까지 고르게

    read = 0
    for ref in sample:
        try:
            res = reserve("GetSnapshotBlock")
        except RestoreCheckBudget:
            return _budget(read, total)                     # 부분만 읽은 검사는 성공이 아니다
        except _LedgerUnavailable:
            return _fail("ledger_unavailable", read, total)
        try:
            data, checksum, algorithm = reader.read_block(snapshot_id, ref)
        except AccessDenied:
            return _unrecorded(read, total) if not ledger.finish(res, ok=False) else _denied(read, total)
        except CloudError as exc:
            return _unrecorded(read, total) if not ledger.finish(res, ok=False) else _fail(f"block_read_failed:{type(exc).__name__}", read, total)
        if not ledger.finish(res, ok=True):
            return _unrecorded(read, total)
        if algorithm != _ALGORITHM:
            return _fail("block_checksum_algorithm_unsupported", read, total)
        if base64.b64encode(hashlib.sha256(data).digest()).decode() != checksum:
            return _fail("block_checksum_mismatch", read, total)
        read += 1
    return BlockIntegrityResult(RestoreCheck("SUCCEEDED", "block_integrity", f"sampled={read}/{total}"), read, total)
