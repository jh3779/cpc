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
from dataclasses import dataclass
from string import hexdigits
from datetime import datetime, timezone
from typing import Any, Callable

from .backup import BackupStatus, BackupVerifier, backups_of
from .content_check import IsolatedRestorePort, check_content
from .model import RestoreCheck
from .port import CloudUnavailable

INCONCLUSIVE = "INCONCLUSIVE"        # 성공도 실패도 아닌 상태 — 게이트가 보류로 읽는다(모르는 상태 이름은 성공으로 읽지 않는다)


@dataclass(frozen=True, repr=False)
class RestoreEvidence:
    """이미 검증된 원본 원장의 한 행. 권한 부여나 스냅샷의 소유권 검증을 대신하지 않는다."""
    request_id: str
    generation: int
    account: str
    region: str
    volume_id: str
    snapshot_id: str
    captured_at: datetime
    completed_at: datetime
    expires_at: datetime
    algorithm: str
    files: int
    size: int
    checksum: str


def manifest_key(reference):
    if type(reference) is not dict:
        return None
    count, size, digest = (reference.get(key) for key in ("files", "bytes", "checksum"))
    if (type(count) is not int or count < 0 or type(size) is not int or size < 0
            or type(digest) is not str or len(digest) != 64 or not all(c in hexdigits for c in digest)):
        return None
    return count, size, digest


def _aware(value):
    return type(value) is datetime and value.utcoffset() is not None


class ContentBackupVerifier(BackupVerifier):
    def __init__(self, cloud: Any, now: Callable[[], datetime], port: IsolatedRestorePort, ledger: Any, intents: Any, *, account: str, region: str,
                 day: str | Callable[[], str] | None = None, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic,
                 evidence: RestoreEvidence | None = None, resolve_evidence: Callable[[str], RestoreEvidence] | None = None,
                 source_ledger: Any = None) -> None:
        super().__init__(cloud, now)
        self.port, self.ledger, self.intents = port, ledger, intents
        self.account, self.region = account, region
        self._day = day if day is not None else (lambda: self.now().astimezone(timezone.utc).strftime("%Y-%m-%d"))     # 호출마다 그 시각의 UTC 날짜
        self._sleep, self._monotonic = sleep, monotonic
        if (evidence is None) != (resolve_evidence is None):
            raise ValueError("both evidence and its source are required")
        if source_ledger is not None and evidence is not None:
            raise ValueError("choose one evidence source")
        self.source_ledger = source_ledger
        self._proofs: dict[str, RestoreEvidence] = {}
        self._evidence = evidence
        self._resolve_evidence = source_ledger.resolve if source_ledger is not None else resolve_evidence
        self._results: dict[str, tuple[tuple | None, RestoreCheck]] = {}

    def _newest_completed(self, volume_id):
        """시각을 모르는 완료본이 하나라도 있으면 다른 스냅샷을 최신으로 간주하지 않는다."""
        completed = [s for s in backups_of(self.cloud, volume_id) if s.state == "completed"]
        invalid = [s for s in completed if not _aware(s.created_at)]
        if invalid:
            for snap in invalid:
                self._invalidate(snap.id)
            raise CloudUnavailable("snapshot time unavailable")
        return max(completed, key=lambda s: s.created_at, default=None)

    def _binding(self, volume_id, snap, now):
        if (not _aware(now) or not _aware(snap.created_at) or snap.created_at > now
                or snap.volume_id != volume_id or any(type(v) is not str or not v.strip()
                                                       for v in (volume_id, snap.id, self.account, self.region))):
            return None
        key = manifest_key(snap.reference)
        if snap.reference is not None and key is None:
            return None
        proof = self._proofs.get(snap.id, self._evidence)
        if proof is not None:
            if (type(proof) is not RestoreEvidence or type(proof.request_id) is not str or not proof.request_id.strip()
                    or type(proof.generation) is not int or proof.generation <= 0
                    or proof.algorithm != "manifest-v1" or not key or not key[0]
                    or (proof.account, proof.region, proof.volume_id, proof.snapshot_id)
                    != (self.account, self.region, volume_id, snap.id)
                    or type(proof.files) is not int or type(proof.size) is not int
                    or (proof.files, proof.size, proof.checksum) != key
                    or not all(_aware(t) for t in (proof.captured_at, proof.completed_at, proof.expires_at))
                    or not proof.captured_at <= snap.created_at <= proof.completed_at <= now < proof.expires_at):
                return None
            try:
                live = self._resolve_evidence(proof.request_id)
            except Exception:
                return None
            if (type(live) is not RestoreEvidence or type(live.generation) is not int
                    or type(live.files) is not int or type(live.size) is not int or live != proof):
                return None
        return self.account, self.region, volume_id, snap.id, snap.created_at, key, proof

    def request(self, volume_id: str, request_id: str | None = None, snapshot_id: str | None = None) -> str | None:
        """최신 완료 스냅샷(`snapshot_id`를 주면 그 스냅샷만)을 격리 복원으로 검사한다. 원본 근거를 지정하면 `request_id`도 일치해야 한다.
        이미 검사한 스냅샷이면 다시 돌리지 않는다."""
        snap = self._pick(volume_id, snapshot_id)
        if snap is None:
            return None
        if self.source_ledger is not None:
            if snap.id in self._results and self._results[snap.id][0] is None:
                return None
            if snap.id not in self._proofs:
                try:
                    self._proofs[snap.id] = self.source_ledger.bind(volume_id, snap.id, request_id)
                except CloudUnavailable:
                    self._invalidate(snap.id)
                    return None
            if self._proofs[snap.id].request_id != request_id:
                return None
        binding = self._binding(volume_id, snap, self.now())
        if self._evidence is not None and (type(self._evidence) is not RestoreEvidence or request_id != self._evidence.request_id):
            return None
        if binding is None or (snap.id in self._results and self._results[snap.id][0] != binding):
            self._invalidate(snap.id)
            return None
        if snap.id in self._results:
            return snap.id
        reference = dict(snap.reference) if snap.reference is not None else None
        res = check_content(self.port, self.ledger, self.intents, volume_id=volume_id, snapshot_id=snap.id, reference=reference, day=self._day,
                            account=self.account, region=self.region, sleep=self._sleep, monotonic=self._monotonic)
        check = res.check
        if check.status == "FAILED":
            check = RestoreCheck(INCONCLUSIVE, check.level, check.reason)
        self._results[snap.id] = binding, check
        return snap.id

    def _invalidate(self, snapshot_id):
        check = RestoreCheck(INCONCLUSIVE, "content", "restore_evidence_changed")
        if self.source_ledger is not None or snapshot_id in self._results:
            self._results[snapshot_id] = None, check
        return check

    def status(self, volume_id: str) -> BackupStatus | None:
        snap = self._newest_completed(volume_id)
        if snap is None:
            return None
        now = self.now()
        if not _aware(snap.created_at) or not _aware(now):
            self._invalidate(snap.id)
            raise CloudUnavailable("snapshot time unavailable")
        binding = self._binding(volume_id, snap, now)
        saved, check = self._results.get(snap.id, (None, None))
        if binding is None or (saved is not None and binding != saved):
            check = self._invalidate(snap.id)
        return BackupStatus(snap.id, now - snap.created_at, check)
