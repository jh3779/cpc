"""허가 표 파일판·경쟁 — 같은 표를 동시에 쓰면 하나만 성공하고(삭제 호출은 1회를 넘지 않는다), 저장하지 못하면 호출하지 않는다.
설계 3-3·4절 불변 조건 3·8. 스레드(같은 프로세스)와 **두 프로세스 이상**(`flock`)을 모두 시험한다. 실제 클라우드는 부르지 않는다."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from permit_helpers import T0, CallCounter, gate_permit, inject_record_state, make_store, run_gate
from server_guard import permit as permit_module
from server_guard.permit import DurablePermitStore, MemoryPermitStore, PermitState, PermitStoreUnreadable

SRC = str(Path(__file__).resolve().parents[1] / "src")
NOW = T0 + timedelta(minutes=1)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "permits.json"


def _race(n: int, work) -> list:
    """`n`개 스레드가 같은 문 앞에서 기다렸다가 동시에 `work(i)`를 시작한다."""
    barrier, out, errors = threading.Barrier(n), [None] * n, []

    def run(i: int) -> None:
        try:
            barrier.wait(timeout=10)
            out[i] = work(i)
        except BaseException as exc:                                            # noqa: BLE001 — 시험이 원인을 보이도록 모은다
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(timeout=60) for t in threads]
    assert not errors, errors
    return out


# ------------------------------------------------------------------ 경쟁: 스레드
@pytest.mark.parametrize("kind", ["memory", "durable-separate-objects"])
def test_threads_racing_on_one_permit_produce_exactly_one_delete(kind, tmp_path):
    for round_ in range(5):
        p = gate_permit(f"p{round_}", f"i-{round_}")
        shared = MemoryPermitStore() if kind == "memory" else None
        stores = [shared or DurablePermitStore(tmp_path / "permits.json") for _ in range(16)]
        stores[0].issue_or_get(p)
        counter = CallCounter()
        codes = _race(16, lambda i: run_gate(stores[i], p, counter))
        assert codes.count("ok") == 1 and sorted(set(codes) - {"ok"}) == ["not_issued"], codes
        assert counter.calls == [f"i-{round_}"]                                 # 삭제 호출 1회


@pytest.mark.parametrize("kind", ["memory", "durable-separate-objects"])
def test_threads_racing_on_different_permits_for_one_resource_produce_one_delete(kind, tmp_path):
    permits = [gate_permit(f"req-{i}", "i-1") for i in range(12)]
    shared = MemoryPermitStore() if kind == "memory" else None
    stores = [shared or DurablePermitStore(tmp_path / "permits.json") for _ in permits]
    for p in permits:
        stores[0].issue_or_get(p)
    counter = CallCounter()
    codes = _race(len(permits), lambda i: run_gate(stores[i], permits[i], counter))
    assert codes.count("ok") == 1 and set(codes) - {"ok"} == {"resource_busy"}, codes
    assert counter.calls == ["i-1"]                                             # 같은 자원에 실행 확정은 하나(불변 조건 8)


def test_the_memory_store_stays_correct_under_forced_thread_switches():
    """잠금이 없으면 「확인 → 저장」 사이에서 스레드가 바뀌어 둘이 통과한다 — 전환 간격을 극단으로 줄여 여러 번 겨룬다."""
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for round_ in range(60):
            store = MemoryPermitStore()
            permits = [gate_permit(f"r{round_}-{i}", "i-1") for i in range(8)]
            for p in permits:
                store.issue_or_get(p)
            counter = CallCounter()
            codes = _race(8, lambda i: run_gate(store, permits[i], counter))
            assert codes.count("ok") == 1, (round_, codes)
    finally:
        sys.setswitchinterval(old)


# ------------------------------------------------------------------ 경쟁: 프로세스
CHILD = r"""
import sys, time, pathlib
sys.path.insert(0, sys.argv[1])
from datetime import datetime, timezone
from server_guard.permit import DurablePermitStore
path, pid, ready, go = sys.argv[2:6]
store = DurablePermitStore(path)
pathlib.Path(ready).touch()
deadline = time.time() + 60
while not pathlib.Path(go).exists():
    if time.time() > deadline:
        sys.exit(3)
    time.sleep(0.0005)
r = store.confirm(pid, datetime(2026, 12, 21, 9, 1, tzinfo=timezone.utc))
print(r.code)
"""


def _race_processes(path: Path, permit_ids: list[str], tmp_path: Path) -> list[str]:
    go = tmp_path / "go"
    procs, readies = [], []
    for i, pid in enumerate(permit_ids):
        ready = tmp_path / f"ready-{i}"
        readies.append(ready)
        procs.append(subprocess.Popen([sys.executable, "-I", "-B", "-c", CHILD, SRC, str(path), pid, str(ready), str(go)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    deadline = time.time() + 60
    while not all(r.exists() for r in readies):
        assert time.time() < deadline, "자식 프로세스가 준비되지 않았다"
        time.sleep(0.01)
    go.touch()                                                                  # 전원이 준비된 뒤 한 번에 시작
    codes = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
        codes.append(out.strip())
    return codes


def test_processes_racing_on_one_permit_produce_exactly_one_confirm(path, tmp_path):
    store = DurablePermitStore(path)
    store.issue_or_get(gate_permit())
    codes = _race_processes(path, ["p1"] * 5, tmp_path)
    assert sorted(codes) == ["not_issued"] * 4 + ["ok"], codes
    assert DurablePermitStore(path).get("p1").state is PermitState.CONFIRMED


def test_processes_racing_on_one_resource_produce_exactly_one_confirm(path, tmp_path):
    store = DurablePermitStore(path)
    ids = [f"req-{i}" for i in range(5)]
    for pid in ids:
        store.issue_or_get(gate_permit(pid, "i-1"))
    codes = _race_processes(path, ids, tmp_path)
    assert sorted(codes) == ["ok"] + ["resource_busy"] * 4, codes
    states = [DurablePermitStore(path).get(pid).state for pid in ids]
    assert states.count(PermitState.CONFIRMED) == 1 and states.count(PermitState.ISSUED) == 4


def test_every_change_waits_for_the_file_lock(path):
    """잠금 없이 읽고 쓰면 다른 프로세스의 변경을 덮어쓴다 — 외부에서 잠금을 쥐고 있는 동안 `confirm`은 끝나지 않아야 한다(결정적)."""
    import fcntl
    store = DurablePermitStore(path)
    store.issue_or_get(gate_permit())
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    done = threading.Event()
    result = []

    def worker():
        result.append(store.confirm("p1", NOW))
        done.set()

    t = threading.Thread(target=worker)
    t.start()
    try:
        assert not done.wait(0.4), "다른 쪽이 잠금을 쥐고 있는데 confirm이 끝났다 — 잠금 없이 바꾸고 있다"
    finally:
        os.close(fd)                                                            # 닫으면 잠금이 풀린다
    t.join(timeout=10)
    assert done.is_set() and result[0].ok


def test_reads_also_wait_for_a_writer(path):
    import fcntl
    store = DurablePermitStore(path)
    store.issue_or_get(gate_permit())
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    done = threading.Event()
    t = threading.Thread(target=lambda: (store.get("p1"), done.set()))
    t.start()
    try:
        assert not done.wait(0.4), "쓰는 쪽이 잠금을 쥐고 있는데 읽기가 끝났다 — 쓰다 만 내용을 볼 수 있다"
    finally:
        os.close(fd)
    t.join(timeout=10)
    assert done.is_set()


# ------------------------------------------------------------------ 재시작·최신 내용
def test_a_confirmed_permit_survives_a_restart_and_is_not_confirmed_again(path):
    counter = CallCounter()
    a = DurablePermitStore(path)
    a.issue_or_get(gate_permit())
    assert run_gate(a, gate_permit(), counter) == "ok"
    restarted = DurablePermitStore(path)                                         # 「실행 확정」 직후 재시작·재실행
    assert restarted.get("p1").state is PermitState.CONFIRMED
    assert run_gate(restarted, gate_permit(), counter) == "not_issued"
    assert counter.calls == ["i-1"]                                             # 다시 부르지 않는다(불변 조건 3)


def test_two_objects_on_one_file_always_see_the_latest_content(path):
    a, b = DurablePermitStore(path), DurablePermitStore(path)
    a.issue_or_get(gate_permit())
    assert b.get("p1").state is PermitState.ISSUED                               # b는 만든 뒤에 a가 쓴 것을 본다
    assert a.confirm("p1", NOW).ok
    assert b.get("p1").state is PermitState.CONFIRMED
    assert b.confirm("p1", NOW).code == "not_issued"                            # 낡은 기억으로 다시 확정하지 못한다
    b.issue_or_get(gate_permit("p2", "i-2"))
    assert [r.permit.permit_id for r in a.records()] == ["p1", "p2"]            # 서로 지우지 않는다


def test_every_state_and_the_retry_mark_are_persisted(path):
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit())
    s.confirm("p1", NOW)
    s.mark_retry("p1")
    rec = json.loads(path.read_text(encoding="utf-8"))["records"][0]
    assert rec["state"] == "confirmed" and rec["retry_marked"] is True and rec["permit"]["permit_id"] == "p1"
    assert DurablePermitStore(path).get("p1").retry_marked is True
    s.revert("p1")
    assert json.loads(path.read_text(encoding="utf-8"))["records"][0]["retry_marked"] is False


def test_the_generation_is_persisted(path):
    from permit_helpers import expiry_permit
    s = DurablePermitStore(path)
    s.issue_or_get(expiry_permit(generation=2))
    s.bump_generation("e1")
    assert DurablePermitStore(path).get("e1").generation == 3


def test_the_reserved_deleting_state_still_blocks_the_resource_after_a_reload(path):
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit("holder", "i-1"))
    s.confirm("holder", NOW)
    inject_record_state(path, "holder", "deleting")
    s2 = DurablePermitStore(path)
    s2.issue_or_get(gate_permit("late", "i-1"))
    assert s2.confirm("late", NOW).code == "resource_busy"


# ------------------------------------------------------------------ 원자적 쓰기·실패-폐쇄
class _Died(BaseException):
    """프로세스가 쓰는 도중 죽은 것을 흉내 낸다(어떤 `except Exception`도 잡지 않는다)."""


def _leftovers(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir() if p.name not in (path.name, path.name + ".lock"))


@pytest.mark.parametrize("boom", [OSError("디스크가 가득 찼다"), _Died()], ids=["oserror", "killed"])
@pytest.mark.parametrize("target", ["fsync", "replace"])
def test_a_failed_save_leaves_the_old_file_and_stops_before_the_cloud(path, monkeypatch, target, boom):
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit())
    before = path.read_bytes()

    def fail(*_a, **_k):
        raise boom
    monkeypatch.setattr(os, target, fail)
    counter = CallCounter()
    with pytest.raises(type(boom)):
        run_gate(s, gate_permit(), counter)                                     # 저장하지 못하면 예외가 나가 클라우드를 부르지 않는다
    monkeypatch.undo()
    assert counter.calls == []
    assert path.read_bytes() == before, "쓰다 실패했는데 파일이 바뀌었다 — 임시 파일에 쓰고 바꾸는 원자적 쓰기가 아니다"
    assert _leftovers(path) == [], "임시 파일이 남았다"
    assert DurablePermitStore(path).get("p1").state is PermitState.ISSUED        # 확정되지 않았으니 다시 시도할 수 있다
    assert run_gate(DurablePermitStore(path), gate_permit(), counter) == "ok" and counter.calls == ["i-1"]


def test_a_save_calls_fsync_on_the_file_and_on_its_directory(path, monkeypatch):
    """파일만 fsync하면 전원이 나갔을 때 이름 바꾸기가 사라질 수 있다 — 확정이 사라진 채 다시 삭제하지 않도록 디렉터리도 fsync한다."""
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real(fd))[1])
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit())
    assert synced == [False, True]


def test_a_rejected_change_does_not_rewrite_the_file(path, monkeypatch):
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit())
    before = path.stat().st_mtime_ns
    writes = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda *a, **k: (writes.append(a), real(*a, **k))[1])
    s.confirm("nope", NOW)
    s.revert("p1")
    s.issue_or_get(gate_permit())                                               # 같은 신원의 다시 발급은 읽기만
    assert writes == [] and path.stat().st_mtime_ns == before


def test_files_are_private(path):
    DurablePermitStore(path).issue_or_get(gate_permit())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(str(path) + ".lock").stat().st_mode) == 0o600


def test_the_file_store_needs_file_locking(path, monkeypatch):
    monkeypatch.setattr(permit_module, "fcntl", None)
    with pytest.raises(RuntimeError):
        DurablePermitStore(path)


# ------------------------------------------------------------------ 파일이 망가졌을 때(실패-폐쇄)
def _valid(path) -> dict:
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit())
    return json.loads(path.read_text(encoding="utf-8"))


def _mutated(data: dict, fn) -> str:
    import copy
    d = copy.deepcopy(data)
    fn(d)
    return json.dumps(d)


BAD_FILES = {
    "empty": lambda d: "",                                                      # 반쯤 쓰인 파일을 「빈 표」로 읽으면 안 된다
    "truncated": lambda d: json.dumps(d)[:-7],
    "not json": lambda d: "{not json",
    "list": lambda d: "[]",
    "wrong version": lambda d: _mutated(d, lambda x: x.update(version=2)),
    "no records": lambda d: _mutated(d, lambda x: x.pop("records")),
    "record not dict": lambda d: _mutated(d, lambda x: x.update(records=["x"])),
    "unknown state": lambda d: _mutated(d, lambda x: x["records"][0].update(state="gone")),
    "missing state": lambda d: _mutated(d, lambda x: x["records"][0].pop("state")),
    "bad mark type": lambda d: _mutated(d, lambda x: x["records"][0].update(retry_marked="yes")),
    "bad generation": lambda d: _mutated(d, lambda x: x["records"][0].update(generation=-1)),
    "naive time": lambda d: _mutated(d, lambda x: x["records"][0]["permit"].update(expires_at="2026-12-21T10:00:00")),
    "unknown kind": lambda d: _mutated(d, lambda x: x["records"][0]["permit"].update(kind="other")),
    "invalid permit": lambda d: _mutated(d, lambda x: x["records"][0]["permit"].update(resource_ids=[])),
    "duplicate id": lambda d: _mutated(d, lambda x: x["records"].append(x["records"][0])),
}


@pytest.mark.parametrize("name", sorted(BAD_FILES))
def test_an_unreadable_file_stops_everything_instead_of_starting_empty(path, name):
    data = _valid(path)
    path.write_text(BAD_FILES[name](data), encoding="utf-8")
    with pytest.raises(PermitStoreUnreadable):
        DurablePermitStore(path)                                                # 무시하고 새로 시작하면 이전 허가(확정 기록)를 잃는다


def test_a_file_that_breaks_after_opening_makes_every_operation_stop_before_the_cloud(path):
    s = DurablePermitStore(path)
    s.issue_or_get(gate_permit())
    path.write_text("garbage", encoding="utf-8")
    counter = CallCounter()
    with pytest.raises(PermitStoreUnreadable):
        run_gate(s, gate_permit(), counter)
    with pytest.raises(PermitStoreUnreadable):
        s.get("p1")
    with pytest.raises(PermitStoreUnreadable):
        s.issue_or_get(gate_permit("p2", "i-2"))
    assert counter.calls == [] and path.read_text(encoding="utf-8") == "garbage"   # 고쳐 쓰지도 않는다


def test_a_missing_file_is_an_empty_store_and_the_directory_must_exist(tmp_path):
    s = DurablePermitStore(tmp_path / "new.json")
    assert s.records() == [] and not (tmp_path / "new.json").exists()           # 읽기만으로는 파일을 만들지 않는다
    with pytest.raises(OSError):
        DurablePermitStore(tmp_path / "no-dir" / "p.json")


def test_make_store_helper_matches_the_documented_file_layout(tmp_path):
    s = make_store("durable", tmp_path)
    s.issue_or_get(gate_permit())
    d = json.loads((tmp_path / "permits.json").read_text(encoding="utf-8"))
    assert d["version"] == 1 and [r["permit"]["permit_id"] for r in d["records"]] == ["p1"]
