"""격리된 임시 서버 **안에서** 도는 내용 검사 프로그램(D-149 ④, 설계 5-2·5-3). 서비스 쪽은 `restore_checker_io.py`가 이 파일을 시작 스크립트에 넣고 결과를 읽는다.

붙인 디스크를 읽기 전용으로 마운트해 일반 파일의 (경로, 크기, sha256)을 `manifest.build_manifest`와 **같은 바이트**로 해시하고, 콘솔에 결과를 한 줄 쓴다.
- 디스크의 내용은 믿지 않는다: 파일 이름·오류 문장을 출력하지 않고, 링크를 따라가지 않고, 실행하지 않는다(`nodev,nosuid,noexec`).
- 하나라도 읽지 못하면 부분 결과를 내지 않고 `error:<code>`를 쓴다. 모르는 파티션·파일 시스템이 하나라도 있으면 거부한다 — 건너뛰면 검사하지 않은 내용을 「같다」고 말하게 된다.
- 표준 라이브러리만 쓴다. 서버 이미지의 파이썬(3.9)에서 돌아야 하므로 새 문법을 쓰지 않는다.

`[알려진 한계]` 소유자·권한·링크·빈 폴더의 차이는 찾지 못한다. 실제 AWS ⬜."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Tuple

# `noload`·`norecovery`를 주지 않는다: 저널을 무시하면 비정상 종료한 디스크에서 파일이 빠진 목록이 성공으로 나온다.
# 장치를 읽기 전용으로 바꿔 두었으므로, 재생할 저널이 있으면 커널이 마운트를 거부한다(`mount_failed`).
MOUNT_OPTIONS = {"ext4": "ro", "xfs": "ro,nouuid"}
DISK_WAIT_SECONDS = 300
_CHUNK = 1 << 20

Entry = Tuple[bytes, int, str]


class CheckError(Exception):
    """검사를 끝내지 못한 이유 코드(영문 소문자·숫자·밑줄, 40자 이내)."""


def _run(*command: str) -> Tuple[int, str]:
    done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    return done.returncode, done.stdout.decode("ascii", "replace").strip()


def find_disk(serial: str, sys_block: Path) -> str:
    """볼륨 ID가 일련번호인 디스크의 장치 이름. 아직 없으면 빈 문자열. 장치 순서로 고르면 서버의 루트 디스크를 검사할 수 있다."""
    found = []
    for disk in sys_block.iterdir():
        try:
            if (disk / "device" / "serial").read_text().strip() == serial:
                found.append(disk.name)
        except OSError:
            continue
    if len(found) > 1:
        raise CheckError("disk_ambiguous")
    return found[0] if found else ""


def filesystems(disk: str, sys_block: Path) -> List[Tuple[int, str]]:
    """(파티션 번호, 장치 이름). 파티션이 없으면 디스크 전체를 0번으로 본다."""
    parts = [(int((p / "partition").read_text()), p.name) for p in (sys_block / disk).iterdir() if (p / "partition").is_file()]
    return sorted(parts) or [(0, disk)]


def tree_entries(root: bytes, prefix: bytes) -> List[Entry]:
    """`root` 아래 일반 파일의 목록. 읽지 못한 폴더·파일이 하나라도 있으면 예외다."""
    def stop(error: OSError) -> None:
        raise error

    entries = []
    for folder, _, names in os.walk(root, onerror=stop, followlinks=False):
        for name in names:
            path = os.path.join(folder, name)
            if stat.S_ISREG(os.lstat(path).st_mode):
                size, digest = _hash_file(path)
                entries.append((prefix + os.path.relpath(path, root), size, digest))
    return entries


def _hash_file(path: bytes) -> Tuple[int, str]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as file:
        digest, size = hashlib.sha256(), 0
        while True:
            chunk = file.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        if size != os.fstat(file.fileno()).st_size:
            raise CheckError("short_read")
        return size, digest.hexdigest()


def result_line(entries: List[Entry]) -> str:
    """`manifest.build_manifest`와 같은 값. 이름이 UTF-8이 아닌 파일도 다루려고 바이트로 정렬하고 계산한다."""
    total = hashlib.sha256()
    for path, size, digest in sorted(entries):
        total.update(path + b"\0" + str(size).encode() + b"\0" + digest.encode() + b"\n")
    return "files=%d;bytes=%d;checksum=%s" % (len(entries), sum(e[1] for e in entries), total.hexdigest())


def make_read_only(device: str, run: Callable[..., Tuple[int, str]]) -> None:
    """붙인 디스크는 원본일 수 있다. 쓰기를 막았다고 **확인**하지 못하면 마운트하지 않는다."""
    if run("blockdev", "--setro", device)[0] != 0 or run("blockdev", "--getro", device) != (0, "1"):
        raise CheckError("read_only_failed")


def inspect(disk: str, sys_block: Path, run: Callable[..., Tuple[int, str]] = _run) -> str:
    parts = filesystems(disk, sys_block)
    for device in sorted({disk} | {name for _, name in parts}):
        make_read_only("/dev/" + device, run)
    kinds = []
    for number, name in parts:                                    # 마운트하기 전에 모두 확인한다
        code, kind = run("blkid", "-p", "-o", "value", "-s", "TYPE", "/dev/" + name)
        if code != 0 or kind not in MOUNT_OPTIONS:
            raise CheckError("filesystem_unsupported")
        kinds.append((number, "/dev/" + name, kind))
    entries: List[Entry] = []
    for number, device, kind in kinds:
        target = tempfile.mkdtemp(prefix="cpc-")
        if run("mount", "-t", kind, "-o", "nodev,nosuid,noexec," + MOUNT_OPTIONS[kind], device, target)[0] != 0:
            raise CheckError("mount_failed")
        try:
            entries += tree_entries(os.fsencode(target), b"p%d/" % number)
        finally:
            run("umount", target)
    return result_line(entries)


def check(serial: str, sys_block: Path = Path("/sys/block"), *, run: Callable[..., Tuple[int, str]] = _run, wait: float = DISK_WAIT_SECONDS,
          sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic) -> str:
    """결과 한 줄 또는 `error:<code>`. 디스크는 서버가 켜진 뒤에 붙으므로 나타날 때까지 기다린다."""
    try:
        deadline = monotonic() + wait
        while not (disk := find_disk(serial, sys_block)):
            if monotonic() >= deadline:
                raise CheckError("disk_not_attached")
            sleep(2)
        sleep(2)                                                  # 커널이 파티션을 읽을 시간. 덜 읽힌 상태면 아래에서 거부된다
        return inspect(disk, sys_block, run)
    except CheckError as error:
        return "error:%s" % error
    except OSError:
        return "error:read_failed"
    except Exception:                                             # noqa: BLE001 — 원인 문장에는 디스크의 파일 이름이 섞일 수 있다
        return "error:unexpected"


if __name__ == "__main__":
    line = "\nCPC-RESULT %s %s END\n" % (sys.argv[1], check(sys.argv[2]))
    with open("/dev/console", "w") as console:                    # 앞의 줄바꿈: 커널 기록과 같은 줄에 섞이지 않게
        console.write(line)
