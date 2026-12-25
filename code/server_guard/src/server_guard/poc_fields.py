"""#417 PoC 결과 필드의 공통 정의. 이름과 상태는 결과 형식 초안(#459)·④ 모의 응답과 같게 둔다(형식 확정 전 ⬜)."""
from __future__ import annotations

from typing import Any

FIELD_NAMES = ("is_server", "language", "version", "framework", "entry", "port",
               "env_names", "db_candidates", "build_tool", "build_command", "start_command")
STATUSES = ("confirmed", "candidate", "not_applicable", "unknown")
SET_FIELDS = ("env_names", "db_candidates")


# 저장소를 **훑을 때** 들어가지 않는 폴더(②와 0안의 런타임 혼합 검사가 같이 쓴다). 시작 명령이 직접 가리키는 파일은 여기 있어도 읽는다.
SKIPPED_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "target", "build", "dist",
                          ".gradle", ".idea", "test", "tests"})


def field(status: str, value: Any = None, evidence: tuple | list = (), candidates: tuple | list = (),
          reason: str | None = None) -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(status)
    return {"status": status, "value": value, "candidates": list(candidates),
            "evidence": list(evidence), "reason": reason}


def evidence(path: str, start: int, end: int | None = None) -> dict[str, Any]:
    return {"path": path, "line_start": start, "line_end": end or start}
