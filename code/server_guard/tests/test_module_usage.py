"""모듈별 사용량 기록(`module_usage`)."""
from __future__ import annotations

import asyncio
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi import BackgroundTasks, FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import module_usage as mu  # noqa: E402

SRC = str(Path(mu.__file__).parents[1])


class Clock:
    """`now`를 옮기면 시간이 실제로 흐른다. `shift`를 옮기면 시스템 시계의 표시만 바뀐다."""
    now, shift = 1_700_000_000.0, 0.0

    def __call__(self):
        return self.now + self.shift

    def elapsed(self):
        return self.now


def make_store(path, clock):
    return mu.UsageStore(path, clock=clock, elapsed=clock.elapsed)


@pytest.fixture
def site(tmp_path):
    """경로 몇 개짜리 앱에 측정을 붙인다. (손님, 저장소, 시계, 열고 닫는 문)"""
    app, gate = FastAPI(), threading.Event()

    @app.get("/api/design/busy")
    def busy(ms: int = 60):
        end = time.thread_time() + ms / 1000
        while time.thread_time() < end:
            pass
        return "ok"

    @app.get("/api/design/{plan_id}")
    def fail(plan_id: str, status: int = 500):
        raise HTTPException(status)

    @app.get("/api/cleanup/{plan_id}/wait")
    def wait(plan_id: str):
        gate.wait(5)

    @app.get("/api/analyze/upload")
    async def upload():
        return "ok"

    @app.get("/api/deploy/later")
    def later(after: BackgroundTasks):
        after.add_task(time.sleep, 0.3)

    @app.get("/api/ops/crash")
    def crash():
        raise RuntimeError
    clock = Clock()
    store = make_store(tmp_path / "deep" / "usage.db", clock)
    mu.install(app, store)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, store, clock, gate


def rows(store, table="module_usage"):
    store.flush()
    with sqlite3.connect(store.path) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY minute")]


def by_module(store):
    return {r["module"]: r for r in rows(store)}


def test_time_and_cpu_are_kept_per_module(site):
    client, store, _, _ = site
    for _ in range(2):
        assert client.get("/api/design/busy").text == '"ok"'
    client.get("/api/analyze/upload")
    found = by_module(store)
    design, upload = found["design"], found["analyze"]
    assert set(found) == {"design", "analyze"}
    assert (design["requests"], design["handled"], design["cpu_measured"]) == (2, 2, 2)
    assert 120 <= design["cpu_ms"] <= design["total_ms"] and 60 <= design["max_ms"] < design["total_ms"]
    assert sum(design[n] for n in design if n.startswith("le_") or n == "over") == 2
    assert (upload["handled"], upload["cpu_measured"]) == (1, 0)                       # 스레드를 나눠 쓰는 async 함수의 CPU는 재지 않는다


def test_errors_and_refusals_are_counted_apart(site):
    client, store, _, _ = site
    assert [client.get("/api/design/p-1", params={"status": s}).status_code for s in (500, 503, 429, 404)] == [500, 503, 429, 404]
    assert client.get("/api/ops/crash").status_code == 500
    found = by_module(store)
    assert (found["design"]["requests"], found["design"]["server_errors"], found["design"]["rejected"]) == (4, 2, 1)
    assert found["ops"]["server_errors"] == 1


def test_addresses_and_identifiers_are_not_stored(site):
    client, store, _, _ = site
    unknown = ("/api/secret-name", "/", "/api", "/elsewhere/design/x", "/api/{plan_id}", "/api/design", "/api/design/a/secret-name", "/api/ops/crash/typo")
    for path in (*unknown, "/api/design/secret-name"):
        client.get(path, params={"q": "secret-name"})
    assert {m: r["requests"] for m, r in by_module(store).items()} == {"other": len(unknown), "design": 1}     # 첫 칸만 같은 주소는 그 기능이 아니다
    assert b"secret-name" not in store.path.read_bytes()


def test_requests_at_the_same_time_and_waiting_for_a_thread_show_up(site):
    client, store, clock, gate = site
    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(client.get, "/api/cleanup/p/wait") for _ in range(3)]
        while store._active.get("cleanup") != 3:
            time.sleep(0.01)
        store.flush()
        clock.now += 60                                                                 # 다음 1분에도 셋 다 처리 중이다
        store.flush()
        gate.set()
        assert [job.result().status_code for job in jobs] == [200] * 3
    first, *_, last = rows(store)
    assert (first["requests"], first["peak_active"]) == (0, 3) and (last["requests"], last["peak_active"]) == (3, 3)
    assert store._active == {"cleanup": 0}


@pytest.mark.parametrize("saved_between", [False, True])
def test_requests_that_end_in_the_next_minute_keep_their_overlap(tmp_path, saved_between):
    """분이 바뀐 뒤 새 요청도 중간 저장도 없이 모두 끝나도, 끝난 분에 겹쳐 처리하던 수가 남는다."""
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    for _ in range(3):
        store.enter("design")
    if saved_between:
        store.flush()
    clock.now += 60
    for _ in range(3):
        store.leave("design", 200, 2000, mu._Call())
    assert [(r["requests"], r["peak_active"]) for r in rows(store)] == [(0, 3), (3, 3)]


@pytest.mark.parametrize("next_event", ["flush", "end", "start"])
def test_minutes_without_any_event_keep_the_requests_in_progress(tmp_path, next_event):
    """저장이 늦어 분을 건너뛰어도, 그동안 처리 중이던 수가 빠진 분마다 남는다."""
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    for _ in range(3):
        store.enter("design")
    store.flush()
    clock.now += 180
    if next_event == "flush":
        store.flush()
    if next_event == "start":
        store.enter("design")
    for _ in range(3 + (next_event == "start")):
        store.leave("design", 200, 9, mu._Call())
    clock.now += 120                                                                    # 아무 요청도 없던 분은 남기지 않는다
    assert [r["peak_active"] for r in rows(store)] == [3, 3, 3, 4 if next_event == "start" else 3]


def test_each_save_shows_the_requests_still_in_progress(tmp_path):
    """끝나지 않은 요청도 저장할 때마다 그 분까지 보인다 — 끝날 때까지 미루지 않는다."""
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    store.enter("design")
    seen = []
    for _ in range(3):
        seen.append([(r["requests"], r["peak_active"]) for r in rows(store)])
        clock.now += 60
    assert seen == [[(0, 1)], [(0, 1)] * 2, [(0, 1)] * 3]


def test_work_after_the_response_is_not_counted_as_in_progress(tmp_path):
    """응답을 마친 뒤의 작업이 분을 넘겨도, 그 분에 처리 중이던 요청으로 세지 않는다."""
    clock, active = Clock(), []
    store = make_store(tmp_path / "u.db", clock)

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"a", "more_body": True})
        active.append(store._active["other"])
        await send({"type": "http.response.body", "body": b""})
        active.append(store._active["other"])
        clock.now += 120
    asyncio.run(mu.UsageMiddleware(app, store, {})({"type": "http", "path": "/"}, None, _accept))
    assert active == [1, 0] and store._active == {"other": 0}
    assert [(r["requests"], r["peak_active"]) for r in rows(store)] == [(1, 1)]


@pytest.mark.parametrize("broken_at", ["http.response.start", "http.response.body"])
def test_a_request_cut_off_before_its_last_piece_is_closed_once(tmp_path, broken_at):
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)

    async def send(message):
        if message["type"] == broken_at:
            raise OSError("closed")

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    with pytest.raises(OSError):
        asyncio.run(mu.UsageMiddleware(app, store, {})({"type": "http", "path": "/"}, None, send))
    assert store._active == {"other": 0} and [r["requests"] for r in rows(store)] == [1]


async def _accept(message):
    pass


@pytest.mark.parametrize("next_event", ["flush", "end"])
@pytest.mark.parametrize("shift, spent, minutes", [(3600, 2, [0, 60]), (3600, 62, [0, 61]), (-3600, 2, [-60, 0]), (-3600, 62, [-59, 0]), (-11, 60, [0]),
                                                    (0, 182, [0, 1, 2, 3]), (0.5, 182, [0, 1, 2, 3]), (-0.5, 182, [0, 1, 2, 3])])
def test_a_corrected_clock_does_not_invent_minutes(tmp_path, shift, spent, minutes, next_event):
    """시스템 시계가 보정됐으면 언제 바뀌었는지 알 수 없다. 그사이의 분은 추정해 채우지 않고 관측한 분에만 남긴다. 1초 안의 차이는 보정으로 보지 않는다."""
    clock = Clock()
    clock.now += 60 - clock.now % 60 + 10
    store = make_store(tmp_path / "u.db", clock)
    clock.now += 600                                                                    # 시작한 뒤 한동안 요청이 없었다
    start = clock.now // 60
    store.enter("design")
    store.enter("deploy")                                                               # 끝까지 처리 중인 다른 모듈도 같다
    clock.now += spent
    clock.shift += shift                                                                # 끝나기 직전에 보정된다. 집계는 사건이 있을 때만 하므로 처음에 보정된 것과 구별되지 않는다
    if next_event == "end":
        store.leave("design", 200, 9, mu._Call())
    found = {name: [r["minute"] - start for r in rows(store) if r["module"] == name] for name in ("design", "deploy")}
    assert found == {"design": minutes, "deploy": minutes}


def test_a_small_step_back_into_the_last_minute_counts_everyone_running(tmp_path):
    """0.5초만 되돌아가도 앞 분을 다시 관측한 것이다. 그 분에는 이번에 들어온 요청뿐 아니라 이미 처리 중이던 요청도 남는다."""
    clock = Clock()
    clock.now = clock.now // 60 * 60 + 0.25
    store, start = make_store(tmp_path / "u.db", clock), clock.now // 60
    store.enter("design")
    clock.shift -= 0.5
    store.enter("deploy")
    clock.now += 60
    assert {(r["module"], r["minute"] - start) for r in rows(store)} == {("design", -1), ("deploy", -1), ("design", 0), ("deploy", 0)}


def test_a_minute_seen_twice_keeps_the_larger_number_running(tmp_path):
    """앞 분에 1건으로 남긴 뒤 다음 분에 2건이 됐고, 시계가 되돌아가 앞 분을 다시 봤다. 앞 분의 값도 2건이다."""
    clock = Clock()
    clock.now = clock.now // 60 * 60 - 0.25
    store, start = make_store(tmp_path / "u.db", clock), clock.now // 60
    store.enter("design")
    clock.now += 0.5
    store.enter("design")
    clock.shift -= 0.5
    store.enter("deploy")
    assert {(r["module"], r["minute"] - start): r["peak_active"] for r in rows(store)} == {("design", 0): 2, ("design", 1): 2, ("deploy", 0): 1}


@pytest.mark.parametrize("shift, minutes", [(3600, [0, 60, 61, 62, 63]), (-3600, [-60, -59, -58, -57, 0])])
def test_minutes_after_a_corrected_clock_are_filled_again(tmp_path, shift, minutes):
    """보정은 다른 모듈의 요청이 들어올 때 처음 드러난다. 그 분에도 처리 중이던 요청이 남고, 그 뒤는 다시 분마다 이어진다."""
    clock = Clock()
    store, start = make_store(tmp_path / "u.db", clock), clock.now // 60
    store.enter("design")
    clock.shift += shift
    store.enter("deploy")
    clock.now += 180
    assert [r["minute"] - start for r in rows(store) if r["module"] == "design"] == minutes


def test_a_long_pause_does_not_fill_more_than_what_is_kept(tmp_path):
    """저장이 아주 오래 밀리거나 시계가 크게 바뀌어도, 보관하지 않을 분까지 만들지 않는다."""
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    store.enter("design")
    clock.now += 400 * 24 * 3600
    store.leave("design", 200, 9, mu._Call())
    assert len(store._rows) <= mu.KEEP_DAYS * 24 * 60 + 2
    clock.now -= 800 * 24 * 3600
    store.enter("design")
    assert store._active == {"design": 1}


def test_a_module_that_has_not_answered_yet_is_shown(tmp_path):
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    for _ in range(3):
        store.enter("design")
    store.flush()
    assert "| design | 0 | 0 | 3 | - | - | - | - | - | 0 | 0 |" in mu.report(store.path, now=clock.now)


def test_wait_is_the_time_before_the_handler_runs(tmp_path):
    store = mu.UsageStore(tmp_path / "u.db", clock=Clock())
    store.enter("design")
    store.leave("design", 200, 500, mu._Call(run_ms=120, cpu_ms=30))
    store.enter("design")
    store.leave("design", 401, 5, mu._Call())                                             # 처리 함수까지 가지 않은 요청
    row = by_module(store)["design"]
    assert (row["requests"], row["handled"], row["wait_ms"], row["cpu_ms"]) == (2, 1, 380, 30)


def test_work_after_the_response_is_not_response_time(site):
    client, store, _, _ = site
    client.get("/api/deploy/later")
    assert by_module(store)["deploy"]["max_ms"] < 250


def test_two_workers_and_repeated_flushes_add_up(tmp_path):
    clock = Clock()
    one, two = (make_store(tmp_path / "u.db", clock) for _ in range(2))
    for store, ms in ((one, 40), (one, 90), (two, 200)):
        store.enter("design")
        store.leave("design", 200, ms, mu._Call(ms, 10))
        store.flush()
    assert sorted((r["requests"], r["total_ms"], r["max_ms"]) for r in rows(one)) == [(1, 200, 200), (2, 130, 90)]
    text = mu.report(one.path, now=clock.now)
    assert "| design | 3 | 3 | 2 | 250 이하 | 200 | 0.0 | 10.0 | 0.0 | 0 | 0 |" in text


def test_the_process_row_holds_cpu_and_memory(tmp_path):
    store = mu.UsageStore(tmp_path / "u.db", clock=Clock())
    end = time.process_time() + 0.05
    while time.process_time() < end:
        pass
    [row] = rows(store, "process_usage")
    assert row["cpu_ms"] >= 50 and (row["peak_memory_mb"] or 0) > 1
    assert (row["memory_mb"] is None) == (not Path("/proc/self/statm").exists())


def test_old_rows_are_removed(tmp_path):
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    store.enter("design")
    store.leave("design", 200, 1, mu._Call())
    store.flush()
    clock.now += (mu.KEEP_DAYS * 24 * 60 - 1) * 60
    assert len(rows(store)) == 1
    clock.now += 2 * 60
    assert rows(store) == []


def test_a_failed_write_does_not_break_requests(site, caplog, monkeypatch):
    client, store, _, _ = site
    path, store.path = store.path, store.path.parent                                   # 폴더라서 열 수 없다
    assert client.get("/api/analyze/upload").status_code == 200
    store.flush()
    assert "기록하지 못했다" in caplog.text and store._rows == {}
    store.path = path
    client.get("/api/analyze/upload")
    assert by_module(store)["analyze"]["requests"] == 1


def test_an_unusable_file_stops_the_start(tmp_path):
    with pytest.raises(mu.UsageConfigError):
        mu.UsageStore(tmp_path)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="폴더 권한을 무시하는 계정")
def test_an_existing_file_that_cannot_be_written_stops_the_start(tmp_path):
    folder = tmp_path / "state"
    mu.UsageStore(folder / "u.db")
    folder.chmod(0o500)                                                                 # 파일은 내 것이지만 SQLite가 옆에 만드는 보조 파일을 쓸 수 없다
    try:
        with pytest.raises(mu.UsageConfigError):
            mu.UsageStore(folder / "u.db")
    finally:
        folder.chmod(0o700)


def test_the_start_check_leaves_nothing_behind(tmp_path):
    store = mu.UsageStore(tmp_path / "u.db")
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT (SELECT count(*) FROM module_usage) + (SELECT count(*) FROM process_usage)").fetchone() == (0,)


def test_the_report_reads_only_the_asked_hours_and_says_when_empty(tmp_path, capsys):
    clock = Clock()
    store = make_store(tmp_path / "u.db", clock)
    store.enter("design")
    store.leave("design", 200, 40000, mu._Call())
    store.flush()
    assert "| design | 1 | 1 | 1 | 30000 초과 | 40000 | - | - | - | 0 | 0 |" in mu.report(store.path, hours=1, now=clock.now)
    assert "기록 없음" in mu.report(store.path, hours=1, now=clock.now + 7200)
    mu.main([str(store.path), "--hours", "1"])
    assert "기록 없음" in capsys.readouterr().out


def _server(tmp_path, code, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SERVER_GUARD_")}
    return subprocess.run([sys.executable, "-c", code], env=clean | {"PYTHONPATH": SRC} | env, cwd=tmp_path, capture_output=True, text=True, timeout=60)


def test_the_real_server_is_measured_and_saves_when_it_stops(tmp_path):
    code = """from fastapi.testclient import TestClient
from server_guard.api_measured import app
with TestClient(app, base_url="http://127.0.0.1") as client:
    assert app.state.natural_language_service is not None
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/cleanup/p-1").status_code == 200
    assert client.get("/api/health", headers={"host": "elsewhere.example"}).status_code == 403
"""
    done = _server(tmp_path, code, **{mu.ENV_USAGE_DB: str(tmp_path / "u.db")})
    assert done.returncode == 0, done.stderr
    with sqlite3.connect(tmp_path / "u.db") as db:
        assert db.execute("SELECT module, sum(requests), sum(handled) FROM module_usage GROUP BY module ORDER BY module").fetchall() == [("cleanup", 1, 1), ("health", 2, 1)]


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM")
def test_a_server_told_to_stop_saves_the_last_requests(tmp_path):
    """첫 저장 주기가 오기 전에 SIGTERM을 받는다 — uvicorn은 정리를 마친 뒤 같은 신호로 끝나 atexit 함수가 돌지 않는다."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("SERVER_GUARD_")} | {"PYTHONPATH": SRC, mu.ENV_USAGE_DB: str(tmp_path / "u.db")}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "server_guard.api_measured:app", "--host", "127.0.0.1", "--port", str(port)],
                              env=env, cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(300):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5).close()
                break
            except OSError:
                assert server.poll() is None
                time.sleep(0.1)
        server.send_signal(signal.SIGTERM)
        server.wait(30)
    finally:
        server.kill()
        server.wait()
    with sqlite3.connect(tmp_path / "u.db") as db:
        assert db.execute("SELECT module, sum(requests) FROM module_usage GROUP BY module").fetchall() == [("health", 1)]


def test_the_measured_server_needs_a_file(tmp_path):
    done = _server(tmp_path, "import server_guard.api_measured")
    assert done.returncode != 0 and mu.ENV_USAGE_DB in done.stderr.splitlines()[-1]
