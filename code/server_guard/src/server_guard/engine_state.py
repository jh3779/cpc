"""engine 모드(가상 환경)의 선택형 영속 기록과 `content` 복원 검사 연결. **실제 AWS를 부르지 않는다.**

- `SERVER_GUARD_WEB_STATE_DIR`: 감사 기록(계획마다 한 파일)·삭제/백업 의도 기록을 파일에 남긴다. 없으면 지금처럼 메모리에만 둔다.
- `SERVER_GUARD_WEB_RESTORE_CHECK=content`: 삭제 게이트의 복원 검증기를 `content_gate.ContentBackupVerifier`(격리 복원, 모의 포트)로 바꾼다. 기록 폴더가 필요하다.

모의 세계는 서버를 다시 띄우면 처음 상태가 된다. 그래서 지난 실행의 삭제·백업 의도를 그 세계와 대조해 확정하지 않는다 — 열린 채 남겨 새 실행을 막는다.
원본 원장 대조(`RestoreEvidence`)는 서비스에 그 원장이 없어 연결하지 않는다."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .audit import AuditLogCorrupt, FileAuditLog
from .content_check import FileContentLedger, recover_content_checks
from .content_check_mock import MockIsolatedRestore
from .content_gate import ContentBackupVerifier
from .executor import DurableIntentLog
from .manifest import build_manifest

MARKER_FILE = "engine-mock-state"
CONTENT_INTENTS_FILE = "web_content_intents.json"
CONTENT_LEDGER_FILE = "web_content_ledger.json"
MOCK_ACCOUNT, MOCK_REGION = "engine-mock", "local"
RESTORE_CHECKS = ("", "content")

# 모의 볼륨에 담겨 있다고 치는 파일 목록(경로·크기·해시). 스냅샷 기준값과 모의 격리 복원이 같은 목록에서 계산한다.
DEMO_FILES = tuple((path, len(path), hashlib.sha256(path.encode()).hexdigest()) for path in ("app/config.yml", "app/data.db", "app/README"))
DEMO_MANIFEST = build_manifest(DEMO_FILES)


class MixedState(ValueError):
    """모의 기록과 실제 AWS 기록이 같은 폴더에 있다."""


def open_state_dir(path: Path, aws_files: tuple[str, ...]) -> Path:
    """폴더를 모의 기록용으로 연다. 표시 없이 실제 AWS의 기록이 이미 있으면 거부한다(아무것도 쓰지 않는다)."""
    marker = path / MARKER_FILE
    if not marker.exists():
        found = [name for name in aws_files if (path / name).exists()]
        if found:
            raise MixedState(f"이 폴더에는 실제 AWS 모드의 기록({found[0]})이 있다 — engine 모드는 다른 폴더를 쓴다")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(marker, "a", encoding="utf-8") as fh:
            fh.flush()
            os.fsync(fh.fileno())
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
            self._ledger = FileContentLedger(path / CONTENT_LEDGER_FILE)
            # 지난 실행이 만들기 전에 끊긴 검사만 닫힌다. 만든 뒤 끊긴 것은 새 모의 포트가 확인할 수 없어 열린 채 남는다.
            recover_content_checks(self._port_factory(), DurableIntentLog(self.content_intents))

    def audit_for(self, plan_id: str, clock: Any) -> FileAuditLog:
        name = hashlib.sha256(plan_id.encode()).hexdigest()[:16]
        return FileAuditLog(self.path / f"audit-{name}.jsonl", clock.now)

    def verifier_for(self, plan_id: str, cloud: Any, clock: Any) -> ContentBackupVerifier:
        return ContentBackupVerifier(cloud, clock.now, self._port_factory(), _PlanLedger(self._ledger, f"{self.instance}|{plan_id}"),
                                     DurableIntentLog(self.content_intents), account=MOCK_ACCOUNT, region=MOCK_REGION,
                                     day=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d"))      # 상한은 실제 날짜로 센다(모의 시계는 멈춰 있다)


__all__ = ["AuditLogCorrupt", "CONTENT_INTENTS_FILE", "CONTENT_LEDGER_FILE", "DEMO_FILES", "DEMO_MANIFEST", "EngineState",
           "MARKER_FILE", "MixedState", "RESTORE_CHECKS", "open_state_dir"]
