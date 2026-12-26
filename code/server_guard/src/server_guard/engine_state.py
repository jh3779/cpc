"""engine 모드(가상 환경)의 선택형 영속 기록과 `content` 복원 검사 연결. **실제 AWS를 부르지 않는다.**

- `SERVER_GUARD_WEB_STATE_DIR`: 감사 기록(계획마다 한 파일)·삭제/백업 의도 기록을 파일에 남긴다. 없으면 지금처럼 메모리에만 둔다.
- `SERVER_GUARD_WEB_RESTORE_CHECK=content`: 삭제 게이트의 복원 검증기를 `content_gate.ContentBackupVerifier`(격리 복원, 모의 포트)로 바꾼다. 기록 폴더가 필요하다.

모의 세계는 서버를 다시 띄우면 처음 상태가 된다. 그래서 지난 실행의 삭제·백업 의도를 그 세계와 대조해 확정하지 않는다 — 열린 채 남겨 새 실행을 막는다.
content 검사에서는 모의 원본을 스냅샷 생성 전에 수집해 별도 원장과 대조한다."""
from __future__ import annotations

import hashlib
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .audit import AuditLogCorrupt, FileAuditLog
from .content_check import FileContentLedger, recover_content_checks
from .content_check_mock import MockIsolatedRestore
from .content_gate import ContentBackupVerifier
from .executor import DurableIntentLog
from .manifest import build_manifest
from . import engine_evidence

MARKER_FILE = "state-folder-mode"      # 폴더의 주인 모드(`engine` 또는 `aws`). 한 번 정해지면 바꾸지 않는다
CONTENT_INTENTS_FILE = "web_content_intents.json"
CONTENT_LEDGER_FILE = "web_content_ledger.json"
MOCK_ACCOUNT, MOCK_REGION = "engine-mock", "local"
RESTORE_CHECKS = ("", "content")

# 모의 볼륨에 담겨 있다고 치는 파일 목록(경로·크기·해시). 스냅샷 기준값과 모의 격리 복원이 같은 목록에서 계산한다.
DEMO_FILES = tuple((path, len(path), hashlib.sha256(path.encode()).hexdigest()) for path in ("app/config.yml", "app/data.db", "app/README"))
DEMO_MANIFEST = build_manifest(DEMO_FILES)


class MixedState(ValueError):
    """모의 기록과 실제 AWS 기록이 같은 폴더에 있다."""


def _sync_dir(directory: Path) -> None:
    """디렉터리에 새로 생긴 항목(파일 이름)을 디스크에 확정한다. Windows는 디렉터리를 열어 동기화할 수 없어 건너뛴다."""
    if os.name == "nt":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def claim_state_dir(path: Path, mode: str) -> str:
    """폴더의 주인 모드를 정하고, 이미 정해졌으면 그 값을 돌려준다. 확인과 표시가 한 번의 작업이다 — 다 쓴 임시 파일을 링크로 붙이며,
    표시가 이미 있으면 링크가 실패한다. 두 모드가 동시에 시작해도 한쪽만 주인이 된다. 표시와 상위 폴더 항목을 디스크에 확정하지 못하면
    `OSError`다 — 전원이 끊겨 표시만 사라지면 다른 모드가 남은 기록을 열 수 있다."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path, prefix=".mode-")
    try:
        try:
            os.write(fd, mode.encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, path / MARKER_FILE)
        except FileExistsError:
            pass
    finally:
        os.unlink(tmp)
    # 상위 폴더까지 모두 확정한 뒤에 읽는다. 「이미 있다」는 「저장됐다」가 아니다 — 먼저 온 쪽이 만들고 아직 동기화하지 않았을 수 있다
    real = path.resolve()
    for directory in (real, *real.parents):
        try:
            _sync_dir(directory)
        except OSError:
            if os.access(directory, os.W_OK):          # 쓸 수 없는 폴더의 항목은 우리가 만든 것일 수 없다
                raise
    return (path / MARKER_FILE).read_text(encoding="utf-8")


def open_state_dir(path: Path, aws_files: tuple[str, ...]) -> Path:
    """폴더를 모의 기록용으로 연다. 주인 표시 없이 실제 AWS의 기록이 이미 있거나 주인이 다른 모드면 거부한다."""
    if not (path / MARKER_FILE).exists():
        found = [name for name in aws_files if (path / name).exists()]
        if found:
            raise MixedState(f"이 폴더에는 실제 AWS 모드의 기록({found[0]})이 있다 — engine 모드는 다른 폴더를 쓴다")
    if claim_state_dir(path, "engine") != "engine":
        raise MixedState("이 폴더는 실제 AWS 모드의 기록 폴더다 — engine 모드는 다른 폴더를 쓴다")
    return path


class _PlanLedger:
    """모의 세계는 계획마다, 서버를 띄울 때마다 자원 ID가 같은 번호에서 시작한다 — 검사별 상한이 다른 세계와 섞이지 않게
    검사 ID에 서버 인스턴스와 계획을 붙인다(하루 상한은 공용)."""

    def __init__(self, ledger: Any, world: str) -> None:
        self._ledger, self._world = ledger, world

    def reserve(self, *, check_id: str, **kwargs: Any) -> Any:
        return self._ledger.reserve(check_id=f"{self._world}|{check_id}", **kwargs)

    def finish(self, reservation: Any, *, ok: bool) -> bool:
        return self._ledger.finish(reservation, ok=ok)


class EngineState:
    """기록 폴더 하나에 매인 것들. `content`가 참이면 복원 검증기도 만든다."""

    def __init__(self, path: Path, *, instance: str, content: bool, port_factory: Callable[[], Any] | None = None) -> None:
        self.path, self.content, self.instance = path, content, instance
        self.content_intents = path / CONTENT_INTENTS_FILE
        self._port_factory = port_factory or (lambda: MockIsolatedRestore(DEMO_FILES))
        DurableIntentLog(self.content_intents)                                     # 깨진 기록이면 여기서 멈춘다(서버를 띄우지 않는다)
        if content:
            engine_evidence.initialize(path / engine_evidence.EVIDENCE_FILE)
            self._ledger = FileContentLedger(path / CONTENT_LEDGER_FILE)
            # 지난 실행이 만들기 전에 끊긴 검사만 닫힌다. 만든 뒤 끊긴 것은 새 모의 포트가 확인할 수 없어 열린 채 남는다.
            recover_content_checks(self._port_factory(), DurableIntentLog(self.content_intents))

    def audit_for(self, plan_id: str, clock: Any) -> FileAuditLog:
        name = hashlib.sha256(plan_id.encode()).hexdigest()[:16]
        return FileAuditLog(self.path / f"audit-{name}.jsonl", clock.now)

    def verifier_for(self, plan_id: str, cloud: Any, clock: Any) -> ContentBackupVerifier:
        source = engine_evidence.EngineEvidence(self.path / engine_evidence.EVIDENCE_FILE, self.instance,
                                                plan_id, cloud, clock, MOCK_ACCOUNT, MOCK_REGION)
        return ContentBackupVerifier(cloud, clock.now, self._port_factory(), _PlanLedger(self._ledger, f"{self.instance}|{plan_id}"),
                                     DurableIntentLog(self.content_intents), account=MOCK_ACCOUNT, region=MOCK_REGION,
                                     source_ledger=source,
                                     day=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))      # 상한은 실제 날짜로 센다(모의 시계는 멈춰 있다)


__all__ = ["AuditLogCorrupt", "CONTENT_INTENTS_FILE", "CONTENT_LEDGER_FILE", "DEMO_FILES", "DEMO_MANIFEST", "EngineState",
           "MARKER_FILE", "MixedState", "RESTORE_CHECKS", "claim_state_dir", "open_state_dir"]
