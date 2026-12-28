"""내용 검사 임시 서버의 프로그램과 콘솔 결과(D-149 ④). 불변 조건: 전부 읽었을 때만 목록을 내고, 우리 난수의 줄 하나만 믿는다."""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from server_guard import restore_checker as rc
from server_guard.content_check import CHECK_MINUTES, ResultError, parse_result
from server_guard.manifest import build_manifest
from server_guard.restore_checker_io import SHUTDOWN_MINUTES, new_nonce, read_console, user_data

SERIAL, VOLUME = "vol0123456789abcdef0", "vol-0123456789abcdef0"
NONCE = "a" * 32
FILES = {"b.txt": b"two", "dir/a.txt": b"one", "dir/한글.txt": b"three", "empty": b""}


def _write(root: Path, files=FILES):
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)


def _line(root: Path) -> str:
    return rc.result_line(rc.tree_entries(os.fsencode(root), b"p1/"))


def _disk(sys_block: Path, name="nvme1n1", serial=SERIAL, parts=(1,)):
    (sys_block / name / "device").mkdir(parents=True)
    (sys_block / name / "device" / "serial").write_text(serial + "  \n")
    for number in parts:
        (sys_block / name / f"{name}p{number}").mkdir()
        (sys_block / name / f"{name}p{number}" / "partition").write_text(f"{number}\n")


class _Shell:
    """명령을 적고 정해 준 답을 준다. 마운트하면 `files`를 그 자리에 쓴다."""

    def __init__(self, kind="ext4", files=FILES, **answers):
        self.kind, self.files, self.answers, self.calls = kind, files, answers, []

    def __call__(self, *command):
        self.calls.append(command)
        key = command[0] + (command[1] if command[0] == "blockdev" else "")
        if key in self.answers:
            return self.answers[key]
        if command[0] == "mount":
            _write(Path(command[-1]), self.files)
        return {"blockdev--getro": (0, "1"), "blkid": (0, self.kind)}.get(key, (0, ""))


def _check(tmp_path, shell, **kw):
    return rc.check(SERIAL, tmp_path, run=shell, sleep=lambda s: None, **kw)


def test_the_result_equals_the_service_side_manifest(tmp_path):
    _write(tmp_path)
    expected = build_manifest((f"p1/{name}", len(data), hashlib.sha256(data).hexdigest()) for name, data in FILES.items())
    assert parse_result(_line(tmp_path)) == expected


@pytest.mark.parametrize("change", [{"b.txt": b"twO"}, {"new": b""}, {"dir/a.txt": b"one "}])
def test_one_changed_or_added_file_changes_the_result(tmp_path, change):
    _write(tmp_path)
    before = _line(tmp_path)
    _write(tmp_path, change)
    assert _line(tmp_path) != before


def test_a_missing_or_renamed_file_changes_the_result(tmp_path):
    _write(tmp_path)
    before = _line(tmp_path)
    (tmp_path / "empty").rename(tmp_path / "empty2")
    renamed = _line(tmp_path)
    (tmp_path / "empty2").unlink()
    assert len({before, renamed, _line(tmp_path)}) == 3


def test_links_are_not_followed(tmp_path):
    root, outside = tmp_path / "disk", tmp_path / "outside"
    _write(root), _write(outside, {"secret": b"x"})
    before = _line(root)
    (root / "file-link").symlink_to(outside / "secret")
    (root / "dir-link").symlink_to(outside)
    assert _line(root) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한과 상관없이 읽는다")
@pytest.mark.parametrize("name", ["dir", "b.txt"])
def test_an_unreadable_folder_or_file_gives_no_partial_result(tmp_path, name):
    _write(tmp_path)
    (tmp_path / name).chmod(0)
    try:
        with pytest.raises(OSError):
            _line(tmp_path)
    finally:
        (tmp_path / name).chmod(0o700)


def test_the_disk_is_write_blocked_before_a_read_only_mount(tmp_path):
    _disk(tmp_path, parts=(1, 2))
    shell = _Shell()
    assert parse_result(_check(tmp_path, shell))["files"] == 2 * len(FILES)
    names = [c[0] for c in shell.calls]
    blocked = {c[2] for c in shell.calls if c[:2] == ("blockdev", "--getro")}
    assert blocked == {"/dev/nvme1n1", "/dev/nvme1n1p1", "/dev/nvme1n1p2"}
    assert max(i for i, n in enumerate(names) if n == "blockdev") < names.index("blkid") < names.index("mount")
    mounts = [c for c in shell.calls if c[0] == "mount"]
    assert all("ro" in c[4].split(",") and {"nodev", "nosuid", "noexec"} <= set(c[4].split(",")) for c in mounts)
    assert names.count("umount") == 2


def test_a_disk_without_partitions_is_read_whole(tmp_path):
    _disk(tmp_path, parts=())
    shell = _Shell("xfs")
    assert parse_result(_check(tmp_path, shell))["files"] == len(FILES)
    assert "nouuid" in next(c for c in shell.calls if c[0] == "mount")[4]


@pytest.mark.parametrize("kind", ["ext4", "xfs"])
def test_the_kernel_is_never_told_to_ignore_an_unfinished_journal(tmp_path, kind):
    """이 옵션을 주면 비정상 종료한 디스크도 마운트돼 저널에만 있는 파일이 빠진 목록이 성공으로 나온다."""
    _disk(tmp_path)
    shell = _Shell(kind)
    _check(tmp_path, shell)
    options = {o for c in shell.calls if c[0] == "mount" for o in c[4].split(",")}
    assert options and not options & {"noload", "norecovery"}


def test_a_name_that_is_not_utf8_gives_the_same_value_on_both_sides():
    """이름을 문자로 정렬하면 바이트 순서와 달라진다: 이모지(f0…)는 읽지 못한 바이트(ff)의 대리 문자보다 뒤에 온다."""
    names = ["a", "\U0001f600", os.fsdecode(b"\xff"), os.fsdecode(b"\xed\x95")]
    service = build_manifest([(n, 1, "0" * 64) for n in names])
    assert parse_result(rc.result_line([(n.encode("utf-8", "surrogateescape"), 1, "0" * 64) for n in names])) == service


@pytest.mark.parametrize("answers, code", [
    ({"blockdev--setro": (1, "")}, "read_only_failed"), ({"blockdev--getro": (0, "0")}, "read_only_failed"),
    ({"blockdev--getro": (1, "")}, "read_only_failed"), ({"blkid": (2, "")}, "filesystem_unsupported"),
    ({"blkid": (0, "LVM2_member")}, "filesystem_unsupported"), ({"blkid": (8, "ext4")}, "filesystem_unsupported"),
    ({"mount": (32, "")}, "mount_failed")])
def test_each_failed_step_reports_a_code_and_never_a_list(tmp_path, answers, code):
    _disk(tmp_path)
    shell = _Shell(**answers)
    raw = _check(tmp_path, shell)
    with pytest.raises(ResultError, match=code):
        parse_result(raw)
    if code != "mount_failed":
        assert "mount" not in [c[0] for c in shell.calls]


def test_one_unknown_partition_refuses_the_whole_disk(tmp_path):
    _disk(tmp_path, parts=(1, 2))
    shell = _Shell()
    answer = shell.__call__
    assert _check(tmp_path, lambda *c: (0, "vfat") if c[0] == "blkid" and c[-1].endswith("p2") else answer(*c)) == "error:filesystem_unsupported"
    assert "mount" not in [c[0] for c in shell.calls]


def test_only_the_disk_with_our_volume_id_is_read(tmp_path):
    _disk(tmp_path, "nvme0n1", "vol0fffffffffffffff0")
    assert _check(tmp_path, _Shell(), wait=0) == "error:disk_not_attached"
    _disk(tmp_path, "nvme1n1"), _disk(tmp_path, "nvme2n1")
    assert _check(tmp_path, _Shell()) == "error:disk_ambiguous"


def test_an_unexpected_failure_does_not_print_its_message(tmp_path):
    _disk(tmp_path)

    def broken(*command):
        raise RuntimeError("/customer/file name")
    assert _check(tmp_path, broken) == "error:unexpected"


def test_the_start_script_is_valid_shell_and_carries_the_program():
    script = user_data(VOLUME, NONCE)
    assert subprocess.run(["bash", "-n"], input=script.encode()).returncode == 0
    program = Path(rc.__file__).read_text(encoding="utf-8")
    assert program in script and script.count("\nCPC_PROGRAM_END\n") == 1
    assert f"{NONCE} {SERIAL}" in script and SHUTDOWN_MINUTES == CHECK_MINUTES
    assert script.index("shutdown -h") < script.index("python3")      # 검사가 멈춰도 꺼지도록 예약이 먼저다


@pytest.mark.parametrize("volume, nonce", [("vol-1; rm -rf /", NONCE), (VOLUME + "\n", NONCE), ("", NONCE), (VOLUME, "A" * 32), (VOLUME, NONCE + "\n"), (VOLUME, "$(id)")])
def test_values_of_another_shape_never_reach_the_shell(volume, nonce):
    with pytest.raises(ValueError):
        user_data(volume, nonce)


GOOD = "files=1;bytes=2;checksum=" + "0" * 64


@pytest.mark.parametrize("console, expected", [
    (f"boot\r\nCPC-RESULT {NONCE} {GOOD} END\r\nlogin:", GOOD),
    (f"CPC-RESULT {NONCE} error:mount_failed END\n", "error:mount_failed"),
    ("", None), (f"CPC-RESULT {'b' * 32} {GOOD} END\n", None),                      # 다른 실행의 결과
    (f"CPC-RESULT {NONCE} {GOOD}", None), (f"CPC-RESULT {NONCE} files=1;by", None),  # 아직 쓰는 중
    (f"[ 1.0] CPC-RESULT {NONCE} {GOOD} END\n", None),
    (f"CPC-RESULT {NONCE} {GOOD} END\nCPC-RESULT {NONCE} {GOOD} END\n", "error:result_duplicated"),
])
def test_only_one_complete_line_with_our_nonce_is_read(console, expected):
    assert read_console(console, NONCE) == expected


def test_nonces_differ_and_an_empty_one_is_refused():
    assert new_nonce() != new_nonce()
    with pytest.raises(ValueError):
        read_console(f" {GOOD} ", "")
