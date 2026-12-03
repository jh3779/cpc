"""A2A 모듈이 함께 쓰는 SDK 없는 작은 도구 두 가지.
- `fmt`: 실험 모듈(`a2a_real`·`a2a_extra`·`a2a_aws`)이 결과표에 쓰는 공통 서식 — 세 곳에 같은 함수가 복사돼 있던 것을 한 곳으로 모았다(2026-12-01(화) 구조 감사).
- `safe_task_file`·`TaskDir`·`write_task_file`·`read_task_file`·`read_task_files`·`delete_task_file`: 작업 저장소(`a2a_service.FileTaskStore`)가 작업 ID를
  파일 이름으로 바꿀 때의 규칙과, 그 규칙을 거치는 쓰기·단건 읽기·목록 읽기·삭제(D-070 보안-4 ④, 경로 순회 방어).
  · 읽기는 경로가 아니라 **내용**을 돌려준다 — 검사한 경로를 호출부가 다시 열면 그 사이에 파일이 밖을 가리키는 링크로 바뀔 수 있다(TOCTOU, 자동 리뷰 #192 대상 7a4304c).
  · 작업 디렉터리는 `TaskDir`로 **한 번 열어 고정**하고 모든 작업을 그 핸들 기준(`dir_fd`)으로 한다 — 경로 문자열만 들고 매번 `resolve()`하면 실행 중 디렉터리가
    외부 디렉터리 링크로 바뀌었을 때 외부 파일을 덮어쓰고 읽고 지운다(자동 리뷰 #192 대상 906ffd83). 그래서 이 함수들은 경로를 받지 않고 `TaskDir`만 받는다.
`statistics`·`re`·`os`·`stat`·`errno`·`secrets`·`tempfile`·`weakref`·`pathlib`만 쓰고 A2A SDK·boto3를 import하지 않는다(그래서 SDK가 없어도 불러와지고, 규칙을 SDK 없이 시험할 수 있다)."""
from __future__ import annotations

import errno
import os
import re
import secrets
import stat
import statistics
import tempfile
import weakref
from pathlib import Path

# 영문·숫자로 시작하고 영문·숫자·`_`·`-`·(연속이 아닌) `.`만 쓴다. 길이 128 이하, 점으로 끝나지 않는다.
# 슬래시·역슬래시·`..`·NUL·공백·줄바꿈·콜론·한글은 모두 막힌다. 정상 ID는 `restore-<스냅샷 ID>`와 UUID다.
_TASK_ID = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]|\.(?!\.)){0,127}(?<!\.)")


def _task_name(task_id: str) -> str:
    """작업 ID를 저장 디렉터리 바로 아래의 파일 이름 `<task_id>.json`으로. 규칙 밖의 ID는 ValueError(입력 원문은 오류 문구에 넣지 않는다, 로그 오염 방지)."""
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ValueError("허용하지 않는 작업 ID")
    return f"{task_id}.json"


def safe_task_file(directory: Path, task_id: str) -> Path:
    """`directory` 바로 아래의 `<task_id>.json` 경로를 계산·검사만 한다(열지 않는다). 저장 디렉터리 밖이나 다른 이름을 가리킬 수 있는 ID는 ValueError.
    파일이 아직 없어도 된다. 링크로 밖을 가리키는 기존 파일도 거부한다. 실제 읽기·쓰기·삭제는 경로를 다시 resolve하지 않는 `TaskDir` 함수들로 한다."""
    path = Path(directory).resolve() / _task_name(task_id)
    if path.resolve() != path:
        raise ValueError("저장 디렉터리 밖이나 다른 파일을 가리키는 작업 경로")
    return path


# 링크를 따르지 않고 여는 플래그. 없는 플랫폼에서는 0이 되고, 그때는 아래 fstat 대조만으로 지킨다(같은 파일임을 보장 못 하면 읽지 않는다).
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | _CLOEXEC   # O_NONBLOCK: 바꿔치기된 FIFO에서 열기가 멈추지 않게
_LINK_REFUSED = {errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP), getattr(errno, "EFTYPE", errno.ELOOP)}
# 디렉터리 핸들 기준 작업이 모두 되는 플랫폼(POSIX). `os.replace`는 `supports_dir_fd`에 이름이 없지만 `os.rename`과 같은 구현(renameat)이라 rename으로 판단한다.
_USE_DIR_FD = (all(f in os.supports_dir_fd for f in (os.open, os.stat, os.unlink, os.rename)) and os.listdir in os.supports_fd
               and hasattr(os, "O_DIRECTORY") and bool(_NOFOLLOW))


class TaskDirChanged(OSError):
    """고정한 작업 디렉터리가 그 경로에 더는 없다(링크나 다른 디렉터리로 바뀜). 경로 방식에서 읽기·쓰기·삭제를 하지 않고 멈출 때 낸다."""


class TaskDir:
    """작업 디렉터리를 **한 번** 열어 고정한 것. 초기화 때 경로를 resolve해 디렉터리 핸들(`dir_fd` 가능 시)과 st_dev·st_ino를 잡고,
    이후 모든 작업은 그 핸들 기준 상대 이름으로 한다 — 실행 중 경로가 외부 디렉터리 링크로 바뀌어도 원래 디렉터리에서만 일한다.
    `dir_fd`를 못 쓰는 플랫폼에서는 매 작업 전에 경로를 lstat해 고정한 디렉터리(링크 아님, 같은 st_dev·st_ino)인지 확인하고, 다르면 `TaskDirChanged`."""

    def __init__(self, directory: Path) -> None:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        self.path = path.resolve()
        self._dfd: int | None = None
        if _USE_DIR_FD:
            self._dfd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW | _CLOEXEC)
            weakref.finalize(self, os.close, self._dfd)
            st = os.fstat(self._dfd)
        else:
            st = os.stat(self.path, follow_symlinks=False)
            if not stat.S_ISDIR(st.st_mode) or st.st_ino == 0:      # inode 번호를 못 주면 나중에 같은 디렉터리인지 보장할 수 없다
                raise TaskDirChanged("작업 디렉터리를 고정할 수 없다")
        self._ident = (st.st_dev, st.st_ino)

    def _where(self, name: str) -> tuple[str, int | None]:
        """`name`을 여는 데 쓸 (대상, dir_fd). 경로 방식이면 먼저 경로가 아직 고정한 디렉터리인지 확인한다(아니면 실패로 닫는다)."""
        if self._dfd is not None:
            return name, self._dfd
        self._check_path()
        return os.path.join(self.path, name), None

    def _check_path(self) -> None:
        try:
            st = os.stat(self.path, follow_symlinks=False)
        except FileNotFoundError:
            raise TaskDirChanged("작업 디렉터리가 사라졌다") from None
        if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != self._ident:
            raise TaskDirChanged("작업 디렉터리가 링크나 다른 디렉터리로 바뀌었다")


def _require(tasks: object) -> TaskDir:
    if not isinstance(tasks, TaskDir):                              # 경로를 받으면 호출마다 다시 resolve하게 된다(자동 리뷰 #192 대상 906ffd83)
        raise TypeError("작업 파일 함수는 고정한 TaskDir만 받는다")
    return tasks


def write_task_file(tasks: TaskDir, task_id: str, text: str) -> Path:
    """`<task_id>.json`에 `text`를 원자적으로 쓴다. 고정한 디렉터리 안에 **예측할 수 없는 이름의 임시 파일**을 `O_CREAT|O_EXCL|O_NOFOLLOW`로 만들어
    (기존 링크를 따라가지 않는다) 다 쓴 뒤 같은 디렉터리 핸들 기준 `os.replace`로 바꾼다. 확장자만 바꾼 `<id>.tmp`를 쓰면 미리 만들어 둔 링크를 따라
    저장소 밖의 파일을 덮어쓸 수 있다(자동 리뷰 #192). 돌려주는 경로는 기록용이다(다시 열지 말 것)."""
    tasks = _require(tasks)
    name = _task_name(task_id)
    if tasks._dfd is None:                                          # 경로 방식: 확인 뒤 mkstemp(배타 생성) + replace
        final, _ = tasks._where(name)
        fd, tmp = tempfile.mkstemp(prefix=".task-", suffix=".part", dir=tasks.path)
        tmp_name, dfd = tmp, None
    else:
        dfd = tasks._dfd
        for _ in range(100):
            tmp_name = f".task-{secrets.token_hex(8)}.part"
            try:
                fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC, 0o600, dir_fd=dfd)
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError("임시 파일 이름을 만들지 못했다")
        final = name
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, final, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(tmp_name, dir_fd=dfd)
        except OSError:
            pass
        raise
    return tasks.path / name


def _snapshot(target: str, dir_fd: int | None) -> os.stat_result:
    """링크를 따르지 않는 검사 시점 스냅샷(lstat). 시험이 이 직후에 파일을 바꿔치기해 틈을 재현한다."""
    return os.stat(target, dir_fd=dir_fd, follow_symlinks=False)


def _same_file(before: os.stat_result, after: os.stat_result) -> bool:
    """열린 핸들(`after`)이 검사한 일반 파일(`before`)과 같은가. inode 번호를 못 주는 파일 시스템(st_ino 0)은 보장할 수 없으므로 거짓."""
    return (stat.S_ISREG(before.st_mode) and stat.S_ISREG(after.st_mode) and before.st_ino != 0
            and (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino))


def _read_regular_file(target: str, dfd: int | None) -> str | None:
    """`target`(dir_fd 기준 이름 또는 경로)이 일반 파일이면 그 내용을, 없거나 링크·FIFO·디렉터리이거나 검사와 열기 사이에 바뀌었으면 None.
    ① lstat 스냅샷이 일반 파일인지 ② 링크를 따르지 않고 연다(`O_NOFOLLOW`) ③ 열린 핸들의 fstat이 스냅샷과 같은 파일(st_dev·st_ino)일 때만 읽는다.
    ②와 ③은 서로를 대신할 수 있게 각각 단독으로도 막는다."""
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
        if e.errno in _LINK_REFUSED:                                 # 스냅샷 뒤 링크로 바뀌었다(O_NOFOLLOW가 거부)
            return None
        raise
    try:
        if not _same_file(before, os.fstat(fd)):                     # 스냅샷과 다른 파일이 열렸다(바꿔치기) → 읽지 않는다
            return None
        f = os.fdopen(fd, "r", encoding="utf-8")
        fd = -1                                                      # 이제 f가 fd를 닫는다
        with f:
            return f.read()
    finally:
        if fd >= 0:
            os.close(fd)


def read_task_file(tasks: TaskDir, task_id: str) -> str | None:
    """`<task_id>.json`의 **내용**을 돌려준다(없거나 안전하게 읽을 수 없으면 None). 허용하지 않는 ID는 ValueError, 디렉터리가 바뀌었으면(경로 방식) TaskDirChanged.
    경로만 돌려주고 호출부가 다시 열면 그 사이에 링크로 바뀐 밖의 파일을 읽는다(자동 리뷰 #192 대상 7a4304c) — 그래서 열기까지 여기서 한다."""
    tasks = _require(tasks)
    target, dfd = tasks._where(_task_name(task_id))
    return _read_regular_file(target, dfd)


def read_task_files(tasks: TaskDir) -> list[tuple[str, str]]:
    """고정한 디렉터리 바로 아래 작업 파일들의 `(작업 ID, 내용)`을 이름순으로 돌려준다. ID 규칙 밖의 이름, 링크(밖이든 안이든), 일반 파일이 아닌 것,
    검사와 읽기 사이에 바뀐 파일은 건너뛴다(`glob("*.json")`을 그대로 읽거나 검사한 경로만 돌려주면 링크된 밖의 JSON을 읽는다, 자동 리뷰 #192)."""
    tasks = _require(tasks)
    if tasks._dfd is not None:
        names = os.listdir(tasks._dfd)
    else:
        tasks._check_path()
        names = os.listdir(tasks.path)
    out: list[tuple[str, str]] = []
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        task_id = name[: -len(".json")]
        try:
            text = read_task_file(tasks, task_id)
        except ValueError:
            continue
        if text is not None:
            out.append((task_id, text))
    return out


def delete_task_file(tasks: TaskDir, task_id: str) -> None:
    """`<task_id>.json`을 고정한 디렉터리에서 지운다(없으면 조용히 넘어간다). `unlink`는 링크 자체를 지우고 따라가지 않는다."""
    tasks = _require(tasks)
    target, dfd = tasks._where(_task_name(task_id))
    try:
        os.unlink(target, dir_fd=dfd)
    except FileNotFoundError:
        pass


def fmt(v: list[float | None]) -> str:
    nums = [x for x in v if x is not None]
    held = len(v) - len(nums)
    s = f"{min(nums):.1f} / {statistics.median(nums):.1f} / {max(nums):.1f}" if nums else "-"
    return s + (f" (HELD {held}/{len(v)})" if held else "")
