"""A2A 모듈이 함께 쓰는 SDK 없는 작은 도구 두 가지.
- `fmt`: 실험 모듈(`a2a_real`·`a2a_extra`·`a2a_aws`)이 결과표에 쓰는 공통 서식 — 세 곳에 같은 함수가 복사돼 있던 것을 한 곳으로 모았다(2026-12-01(화) 구조 감사).
- `safe_task_file`·`write_task_file`·`read_task_file`·`read_task_files`: 작업 저장소(`a2a_service.FileTaskStore`)가 작업 ID를 파일 경로로 바꿀 때의 규칙과 경로 검사,
  그리고 그 검사를 거치는 쓰기·단건 읽기·목록 읽기(D-070 보안-4 ④, 경로 순회 방어). 읽기는 경로가 아니라 **내용**을 돌려준다 — 검사한 경로를 호출부가 다시 열면
  그 사이에 파일이 밖을 가리키는 링크로 바뀔 수 있기 때문이다(TOCTOU, 자동 리뷰 #192 대상 7a4304c).
`statistics`·`re`·`os`·`stat`·`errno`·`tempfile`·`pathlib`만 쓰고 A2A SDK·boto3를 import하지 않는다(그래서 SDK가 없어도 불러와지고, 규칙을 SDK 없이 시험할 수 있다)."""
from __future__ import annotations

import errno
import os
import re
import stat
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


# 링크를 따르지 않고 여는 플래그. 없는 플랫폼에서는 0이 되고, 그때는 아래 fstat 대조만으로 지킨다(같은 파일임을 보장 못 하면 읽지 않는다).
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)   # O_NONBLOCK: 바꿔치기된 FIFO에서 열기가 멈추지 않게
_LINK_REFUSED = {errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP), getattr(errno, "EFTYPE", errno.ELOOP)}


def _snapshot(target: str, dir_fd: int | None) -> os.stat_result:
    """링크를 따르지 않는 검사 시점 스냅샷(lstat). 시험이 이 직후에 파일을 바꿔치기해 틈을 재현한다."""
    return os.stat(target, dir_fd=dir_fd, follow_symlinks=False)


def _same_file(before: os.stat_result, after: os.stat_result) -> bool:
    """열린 핸들(`after`)이 검사한 일반 파일(`before`)과 같은가. inode 번호를 못 주는 파일 시스템(st_ino 0)은 보장할 수 없으므로 거짓."""
    return (stat.S_ISREG(before.st_mode) and stat.S_ISREG(after.st_mode) and before.st_ino != 0
            and (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino))


def _read_regular_file(directory: Path, name: str) -> str | None:
    """`directory` 바로 아래 `name`이 일반 파일이면 그 내용을, 없거나 링크·FIFO·디렉터리이거나 검사와 열기 사이에 바뀌었으면 None.
    ① lstat 스냅샷이 일반 파일인지 ② 링크를 따르지 않고 연다(`O_NOFOLLOW`, 가능하면 저장 디렉터리 fd 기준 `dir_fd`)
    ③ 열린 핸들의 fstat이 스냅샷과 같은 파일(st_dev·st_ino)일 때만 읽는다. ②와 ③은 서로를 대신할 수 있게 각각 단독으로도 막는다."""
    use_dir_fd = os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
    dfd: int | None = None
    try:
        if use_dir_fd:
            try:
                dfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
            except FileNotFoundError:
                return None
            target = name
        else:
            target = os.path.join(directory, name)
        try:
            before = _snapshot(target, dfd)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(before.st_mode):
            return None
        try:
            fd = os.open(target, _OPEN_FLAGS | _NOFOLLOW, dir_fd=dfd)
        except FileNotFoundError:
            return None
        except OSError as e:
            if e.errno in _LINK_REFUSED:                         # 스냅샷 뒤 링크로 바뀌었다(O_NOFOLLOW가 거부)
                return None
            raise
        try:
            if not _same_file(before, os.fstat(fd)):             # 스냅샷과 다른 파일이 열렸다(바꿔치기) → 읽지 않는다
                return None
            f = os.fdopen(fd, "r", encoding="utf-8")
            fd = -1                                              # 이제 f가 fd를 닫는다
            with f:
                return f.read()
        finally:
            if fd >= 0:
                os.close(fd)
    finally:
        if dfd is not None:
            os.close(dfd)


def read_task_file(directory: Path, task_id: str) -> str | None:
    """검사를 거친 `<task_id>.json`의 **내용**을 돌려준다(없거나 안전하게 읽을 수 없으면 None). 허용하지 않는 ID·밖을 가리키는 링크는 ValueError.
    경로만 돌려주고 호출부가 다시 열면 그 사이에 링크로 바뀐 밖의 파일을 읽는다(자동 리뷰 #192 대상 7a4304c) — 그래서 열기까지 여기서 한다."""
    path = safe_task_file(directory, task_id)
    return _read_regular_file(path.parent, path.name)


def read_task_files(directory: Path) -> list[tuple[str, str]]:
    """`directory` 바로 아래 작업 파일들의 `(작업 ID, 내용)`을 이름순으로 돌려준다. ID 규칙 밖의 이름, 링크(밖이든 안이든), 일반 파일이 아닌 것,
    검사와 읽기 사이에 바뀐 파일은 건너뛴다(`glob("*.json")`을 그대로 읽거나 검사한 경로만 돌려주면 링크된 밖의 JSON을 읽는다, 자동 리뷰 #192)."""
    try:
        names = sorted(os.listdir(Path(directory)))
    except (FileNotFoundError, NotADirectoryError):
        return []
    out: list[tuple[str, str]] = []
    for name in names:
        if not name.endswith(".json"):
            continue
        task_id = name[: -len(".json")]
        try:
            text = read_task_file(directory, task_id)
        except ValueError:
            continue
        if text is not None:
            out.append((task_id, text))
    return out


def fmt(v: list[float | None]) -> str:
    nums = [x for x in v if x is not None]
    held = len(v) - len(nums)
    s = f"{min(nums):.1f} / {statistics.median(nums):.1f} / {max(nums):.1f}" if nums else "-"
    return s + (f" (HELD {held}/{len(v)})" if held else "")
