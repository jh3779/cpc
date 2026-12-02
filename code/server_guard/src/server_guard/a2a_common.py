"""A2A 모듈이 함께 쓰는 SDK 없는 작은 도구 두 가지.
- `fmt`: 실험 모듈(`a2a_real`·`a2a_extra`·`a2a_aws`)이 결과표에 쓰는 공통 서식 — 세 곳에 같은 함수가 복사돼 있던 것을 한 곳으로 모았다(2026-12-01(화) 구조 감사).
- `safe_task_file`·`write_task_file`·`list_task_files`: 작업 저장소(`a2a_service.FileTaskStore`)가 작업 ID를 파일 경로로 바꿀 때의 규칙과 경로 검사, 그리고 그 검사를 거치는 쓰기·목록(D-070 보안-4 ④, 경로 순회 방어).
`statistics`·`re`·`os`·`tempfile`·`pathlib`만 쓰고 A2A SDK·boto3를 import하지 않는다(그래서 SDK가 없어도 불러와지고, 규칙을 SDK 없이 시험할 수 있다)."""
from __future__ import annotations

import os
import re
import statistics
import tempfile
from pathlib import Path

# 영문·숫자로 시작하고 영문·숫자·`_`·`-`·(연속이 아닌) `.`만 쓴다. 길이 128 이하, 점으로 끝나지 않는다.
# 슬래시·역슬래시·`..`·NUL·공백·줄바꿈·콜론·한글은 모두 막힌다. 정상 ID는 `restore-<스냅샷 ID>`와 UUID다.
_TASK_ID = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]|\.(?!\.)){0,127}(?<!\.)")


def safe_task_file(directory: Path, task_id: str) -> Path:
    """`directory` 바로 아래의 `<task_id>.json` 경로를 돌려준다. 저장 디렉터리 밖이나 다른 이름을 가리킬 수 있는 ID는 ValueError.
    파일이 아직 없어도 된다(새 작업 저장). 링크로 밖을 가리키는 기존 파일도 거부한다."""
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ValueError("허용하지 않는 작업 ID")                  # 입력 원문은 오류 문구에 넣지 않는다(로그 오염 방지)
    path = Path(directory).resolve() / f"{task_id}.json"
    if path.resolve() != path:
        raise ValueError("저장 디렉터리 밖이나 다른 파일을 가리키는 작업 경로")
    return path


def write_task_file(directory: Path, task_id: str, text: str) -> Path:
    """검사를 거친 `<task_id>.json`에 `text`를 원자적으로 쓴다. 쓰는 곳은 **예측할 수 없는 이름의 임시 파일**(`mkstemp`가 배타적으로 만들어 기존 링크를 따라가지 않는다)이고,
    다 쓴 뒤 `os.replace`로 바꾼다. 확장자만 바꾼 `<id>.tmp`를 쓰면 미리 만들어 둔 링크를 따라 저장소 밖의 파일을 덮어쓸 수 있다(자동 리뷰 #192)."""
    final = safe_task_file(directory, task_id)
    final.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".task-", suffix=".part", dir=final.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return final


def list_task_files(directory: Path) -> list[Path]:
    """`directory` 바로 아래의 작업 파일만 돌려준다. ID 규칙 밖의 이름과, 링크로 저장소 밖(또는 다른 이름)을 가리키는 파일은 건너뛴다
    (`glob("*.json")`을 그대로 읽으면 링크된 밖의 JSON을 읽는다, 자동 리뷰 #192)."""
    out: list[Path] = []
    for p in sorted(Path(directory).glob("*.json")):
        try:
            out.append(safe_task_file(directory, p.stem))
        except ValueError:
            continue
    return out


def fmt(v: list[float | None]) -> str:
    nums = [x for x in v if x is not None]
    held = len(v) - len(nums)
    s = f"{min(nums):.1f} / {statistics.median(nums):.1f} / {max(nums):.1f}" if nums else "-"
    return s + (f" (HELD {held}/{len(v)})" if held else "")
