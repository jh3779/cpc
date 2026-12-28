"""웹 서버가 기능(모듈)마다 걸린 시간과 쓴 자원을 1분 단위로 남긴다. 요청이 몰릴 때 어디가 먼저 막히는지 미리 보려는 기록이다.

- 모듈은 주소의 `/api/` 다음 칸이다(`analyze`·`design`·`deploy`·`cleanup`·`ops` …). 등록된 경로와 맞지 않는 주소는 첫 칸이 같아도 `other`로 센다.
- 사용자·계획 ID·주소 전체·요청 내용은 남기지 않는다.
- `기다림`은 응답까지 걸린 시간에서 처리 함수가 돈 시간을 뺀 값이다. 처리할 스레드가 모자라면 늘어난다.
  요청 본문을 받는 시간과 응답을 만들어 보내는 시간도 들어 있어, 업로드가 많은 `analyze`는 원래 크다.
- CPU 시간은 처리 함수가 돈 스레드의 것이다. `async` 처리 함수는 다른 요청과 스레드를 나눠 쓰므로 재지 않는다(NULL).
  응답 뒤에 도는 작업과 따로 띄운 스레드는 모듈별 값(동시 처리 수 포함)에 없고 프로세스 값에만 있다.
- 메모리는 스레드가 함께 써서 모듈별로 나눌 수 없다. 프로세스 전체 값만 남긴다.
- 1분마다 파일에 쓰고, 정상으로 끝낼 때 한 번 더 쓴다. 강제로 끝나면 마지막 1분 남짓이 빠진다. 30일이 지난 줄은 지운다.
- 기록에 실패해도 요청은 막지 않는다. 파일을 열거나 쓸 수 없으면 서버를 시작하지 않는다.

보기: `python -m server_guard.module_usage <파일> [--hours 24]`
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import inspect
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
from bisect import bisect_left
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .poc_measure import peak_mb

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]

ENV_USAGE_DB = "SERVER_GUARD_USAGE_DB"
KEEP_DAYS = 30
FLUSH_SECONDS = 60
OTHER = "other"
BUCKETS_MS = (50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000)      # 응답 시간 구간의 위쪽 끝. 마지막 구간은 30초 초과
_LOG = logging.getLogger(__name__)

_SUMS = ("requests", "server_errors", "rejected", "total_ms", "handled", "wait_ms", "cpu_measured", "cpu_ms",
         *(f"le_{ms}" for ms in BUCKETS_MS), "over")
_PEAKS = ("max_ms", "peak_active")
_SCHEMA = (
    f"""CREATE TABLE IF NOT EXISTS module_usage (minute INTEGER NOT NULL, worker TEXT NOT NULL, module TEXT NOT NULL,
        {', '.join(f'{name} REAL NOT NULL' for name in (*_SUMS, *_PEAKS))}, PRIMARY KEY (minute, worker, module))""",
    """CREATE TABLE IF NOT EXISTS process_usage (minute INTEGER NOT NULL, worker TEXT NOT NULL, cpu_ms REAL NOT NULL,
        memory_mb REAL, peak_memory_mb REAL, PRIMARY KEY (minute, worker))""",
)
_UPSERT = (f"INSERT INTO module_usage (minute, worker, module, {', '.join((*_SUMS, *_PEAKS))}) VALUES ({', '.join('?' * (3 + len(_SUMS) + len(_PEAKS)))}) "
           "ON CONFLICT (minute, worker, module) DO UPDATE SET "
           + ", ".join([*(f"{n} = {n} + excluded.{n}" for n in _SUMS), *(f"{n} = max({n}, excluded.{n})" for n in _PEAKS)]))


class UsageConfigError(RuntimeError):
    """사용량 기록 파일을 쓸 수 없다."""


@dataclass
class _Call:
    """요청 하나. 처리 함수는 다른 스레드에서 돌 수 있어 값을 여기에 적어 넘긴다."""
    run_ms: float | None = None
    cpu_ms: float | None = None


_CALL: ContextVar[_Call | None] = ContextVar("module_usage_call", default=None)


@dataclass
class _Row:
    sums: dict[str, float] = field(default_factory=lambda: dict.fromkeys(_SUMS, 0.0))
    peaks: dict[str, float] = field(default_factory=lambda: dict.fromkeys(_PEAKS, 0.0))


def _memory_mb() -> tuple[float | None, float | None]:
    """(지금, 시작한 뒤 최고) 메모리. 지금 값은 Linux에서만 읽는다. 못 읽은 값은 None이다."""
    now = None
    with contextlib.suppress(OSError, ValueError, IndexError):
        now = round(int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1024 / 1024, 1)
    peak = None if resource is None else peak_mb(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, sys.platform)
    return now, peak


class UsageStore:
    """값을 메모리에 모았다가 `flush` 때 파일에 더한다. 작업 프로세스 여럿이 한 파일을 함께 써도 된다."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time, elapsed: Callable[[], float] = time.monotonic) -> None:
        self.path, self._clock, self._elapsed = Path(path).expanduser(), clock, elapsed
        self._worker = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._lock, self._writing = threading.Lock(), threading.Lock()
        self._rows: dict[tuple[int, str], _Row] = {}
        self._active: dict[str, int] = {}
        self._seen = clock(), elapsed()                                # 처리 중인 수를 여기까지는 분마다 남겼다(시스템 시계, 보정과 상관없이 흐르는 시계)
        self._cpu = time.process_time()
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with self._connect() as db:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute("INSERT INTO process_usage VALUES (0, ?, 0, NULL, NULL)", (self._worker,))   # 표가 이미 있으면 위 문장은 쓰지 않는다 — 실제로 써 보고 되돌린다
                db.rollback()
            os.chmod(self.path, 0o600)
        except (OSError, sqlite3.Error) as exc:
            raise UsageConfigError(f"{ENV_USAGE_DB} 파일을 열지 못했다({type(exc).__name__})") from None

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with contextlib.closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            yield db

    def _minute(self) -> int:
        return int(self._clock() // 60)

    def _row(self, module: str) -> _Row:
        """지금 분의 줄. 먼저 마지막으로 본 뒤 시작도 끝도 없이 처리 중이기만 한 분을 채운다. `_active`를 바꾸기 전에 부른다.
        그사이 시스템 시계가 보정됐으면(두 시계가 1초 넘게 다르게 흘렀으면) 어느 분을 지났는지 알 수 없어, 지금 분만 남긴다."""
        clock, elapsed = self._clock(), self._elapsed()
        last, now = int(self._seen[0] // 60), int(clock // 60)
        corrected = abs((clock - self._seen[0]) - (elapsed - self._seen[1])) > 1
        for minute in range(now if corrected else max(last + 1, now - KEEP_DAYS * 24 * 60), now + 1):     # 보관하지 않을 옛 분은 만들지 않는다
            for name, active in self._active.items():
                if active:
                    self._row_at(minute, name)
        self._seen = clock, elapsed
        return self._row_at(now, module)

    def _row_at(self, minute: int, module: str) -> _Row:
        """그 분의 줄. 새 줄의 동시 처리 수는 처리 중이던 요청 수에서 시작한다."""
        if (minute, module) not in self._rows:
            self._rows[minute, module] = _Row()
            self._rows[minute, module].peaks["peak_active"] = self._active.get(module, 0)
        return self._rows[minute, module]

    def enter(self, module: str) -> None:
        with self._lock:
            peaks = self._row(module).peaks
            active = self._active[module] = self._active.get(module, 0) + 1
            peaks["peak_active"] = max(peaks["peak_active"], active)

    def leave(self, module: str, status: int, total_ms: float, call: _Call) -> None:
        """응답을 마쳤다. 값을 더하고 처리 중인 수를 줄인다."""
        bucket = bisect_left(BUCKETS_MS, total_ms)
        values = {"requests": 1, "server_errors": status >= 500, "rejected": status == 429, "total_ms": total_ms,
                  "over" if bucket == len(BUCKETS_MS) else f"le_{BUCKETS_MS[bucket]}": 1}
        if call.run_ms is not None:
            values |= {"handled": 1, "wait_ms": max(0.0, total_ms - call.run_ms)}
        if call.cpu_ms is not None:
            values |= {"cpu_measured": 1, "cpu_ms": call.cpu_ms}
        with self._lock:
            row = self._row(module)
            for name, value in values.items():
                row.sums[name] += value
            row.peaks["max_ms"] = max(row.peaks["max_ms"], total_ms)
            self._active[module] -= 1

    def flush(self) -> None:
        """모은 값을 파일에 더한다. 쓰지 못한 값은 버리고 알린다 — 쌓아 두면 메모리가 계속 는다."""
        with self._writing:
            with self._lock:
                for module in [name for name, active in self._active.items() if active]:
                    self._row(module)
                rows, self._rows = self._rows, {}
                cpu = time.process_time()
                spent, self._cpu = (cpu - self._cpu) * 1000, cpu
            minute = self._minute()
            try:
                with self._connect() as db:
                    db.executemany(_UPSERT, [(at, self._worker, module, *(row.sums[n] for n in _SUMS), *(row.peaks[n] for n in _PEAKS))
                                             for (at, module), row in rows.items()])
                    db.execute("""INSERT INTO process_usage VALUES (?, ?, ?, ?, ?) ON CONFLICT (minute, worker) DO UPDATE SET
                        cpu_ms = cpu_ms + excluded.cpu_ms, memory_mb = max(coalesce(memory_mb, excluded.memory_mb), excluded.memory_mb),
                        peak_memory_mb = excluded.peak_memory_mb""", (minute, self._worker, spent, *_memory_mb()))
                    for table in ("module_usage", "process_usage"):
                        db.execute(f"DELETE FROM {table} WHERE minute < ?", (minute - KEEP_DAYS * 24 * 60,))
            except (OSError, sqlite3.Error) as exc:
                _LOG.warning("모듈별 사용량 %d줄을 기록하지 못했다(%s)", len(rows), type(exc).__name__)

    @contextlib.contextmanager
    def recording(self, seconds: float = FLUSH_SECONDS) -> Iterator[None]:
        """이 안에 있는 동안 `seconds`마다 쓰고, 나갈 때 남은 값을 마저 쓴다."""
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(seconds):
                self.flush()
        writer = threading.Thread(target=loop, name="module-usage", daemon=True)
        writer.start()
        try:
            yield
        finally:
            stop.set()
            writer.join()
            self.flush()


def _timed(endpoint: Callable[..., Any]) -> Callable[..., Any]:
    """처리 함수가 돈 시간을 지금 요청에 적는다."""
    if inspect.iscoroutinefunction(endpoint):
        @functools.wraps(endpoint)
        async def run_async(*args: Any, **kwargs: Any) -> Any:
            call, started = _CALL.get(), time.perf_counter()
            try:
                return await endpoint(*args, **kwargs)
            finally:
                if call is not None:
                    call.run_ms = (time.perf_counter() - started) * 1000
        return run_async

    @functools.wraps(endpoint)
    def run(*args: Any, **kwargs: Any) -> Any:
        call, started, cpu = _CALL.get(), time.perf_counter(), time.thread_time()
        try:
            return endpoint(*args, **kwargs)
        finally:
            if call is not None:
                call.run_ms, call.cpu_ms = (time.perf_counter() - started) * 1000, (time.thread_time() - cpu) * 1000
    return run


def _segment(path: str) -> str | None:
    parts = path.split("/")
    return parts[2] if len(parts) > 2 and parts[1] == "api" and parts[2] and "{" not in parts[2] else None


class UsageMiddleware:
    def __init__(self, app: Any, store: UsageStore, modules: Mapping[str, Sequence[re.Pattern[str]]]) -> None:
        self.app, self.store, self.modules = app, store, modules

    def _module(self, path: str) -> str:
        segment = _segment(path)
        return segment if segment is not None and any(p.match(path) for p in self.modules.get(segment, ())) else OTHER

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        module = self._module(scope["path"])
        call, started, status, done = _Call(), time.perf_counter(), 500, False

        def finish() -> None:
            nonlocal done
            if not done:
                done = True
                self.store.leave(module, status, (time.perf_counter() - started) * 1000, call)

        async def watch(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                finish()                                                # 응답 뒤에 도는 작업은 시간에도 처리 중인 수에도 넣지 않는다
        self.store.enter(module)
        token = _CALL.set(call)
        try:
            await self.app(scope, receive, watch)
        finally:
            _CALL.reset(token)
            finish()                                                    # 마지막 조각을 보내지 못하고 끝난 요청


def install(app: Any, store: UsageStore) -> None:
    """앱의 모든 경로에 측정을 붙이고, 앱이 켜져 있는 동안 기록한다. 경로를 모두 등록한 뒤, 서버를 시작하기 전에 한 번 부른다."""
    from fastapi.routing import APIRoute

    modules: dict[str, list[re.Pattern[str]]] = {}
    for route in app.routes:
        if isinstance(route, APIRoute):
            if (segment := _segment(route.path)) is not None:
                modules.setdefault(segment, []).append(route.path_regex)
            route.dependant.call = _timed(route.dependant.call)         # FastAPI가 요청마다 이 칸의 함수를 부른다(버전 고정, 시험이 확인한다)
    app.add_middleware(UsageMiddleware, store=store, modules=modules)
    lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def recorded(application: Any) -> AsyncIterator[Any]:
        """앱의 시작·종료 처리를 감싼다. 종료 신호로 끝나는 서버는 `atexit` 함수를 부르지 않으므로 앱이 끝날 때 쓴다."""
        with store.recording():                                         # 나갈 때 잠깐 막아도 된다 — 처리 중이던 요청이 모두 끝난 뒤다
            async with lifespan(application) as state:
                yield state
    app.router.lifespan_context = recorded


def _percentile_label(counts: list[float], share: float = 0.95) -> str:
    seen, total = 0.0, sum(counts)
    if not total:
        return "-"
    for ms, count in zip(BUCKETS_MS, counts):
        seen += count
        if seen >= total * share:
            return f"{ms} 이하"
    return f"{BUCKETS_MS[-1]} 초과"


def report(path: str | Path, *, hours: float = 24, now: float | None = None) -> str:
    since = int(((time.time() if now is None else now) - hours * 3600) // 60)
    with contextlib.closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        # 작업 프로세스가 여럿이면 같은 분의 값을 먼저 합친다. 동시 처리 수는 프로세스별 최고값의 합이라 실제보다 클 수 있다
        per_minute = (f"SELECT minute, module, {', '.join(f'sum({n}) AS {n}' for n in (*_SUMS, 'peak_active'))}, max(max_ms) AS max_ms "
                      "FROM module_usage WHERE minute >= ? GROUP BY minute, module")
        rows = db.execute(f"SELECT module, {', '.join(f'sum({n}) AS {n}' for n in _SUMS)}, max(requests) AS busiest, max(peak_active) AS peak_active, "
                          f"max(max_ms) AS max_ms FROM ({per_minute}) GROUP BY module HAVING sum(requests) > 0 OR max(peak_active) > 0 ORDER BY sum(cpu_ms) DESC, module", (since,)).fetchall()
        load = db.execute("""SELECT max(cpu) AS cpu, max(memory) AS memory, max(peak) AS peak FROM (SELECT sum(cpu_ms) AS cpu, sum(memory_mb) AS memory,
            sum(peak_memory_mb) AS peak FROM process_usage WHERE minute >= ? GROUP BY minute)""", (since,)).fetchone()

    def average(row: sqlite3.Row, total: str, count: str) -> str:
        return f"{row[total] / row[count]:.1f}" if row[count] else "-"

    def shown(value: float | None, unit: str) -> str:
        return "-" if value is None else f"{value:.0f}{unit}"
    lines = [f"# 최근 {hours:g}시간 모듈별 사용량", "",
             "| 모듈 | 요청 | 가장 많았던 1분 | 동시 처리 최고 | 95% 응답(ms) | 가장 긴 응답(ms) | 평균 기다림(ms) | 평균 CPU(ms) | CPU 합(초) | 서버 오류 | 한도 거절 |",
             "|" + "---|" * 11]
    for r in rows:
        buckets = [r[name] for name in _SUMS[_SUMS.index(f"le_{BUCKETS_MS[0]}"):]]
        longest = f"{r['max_ms']:.0f}" if r["requests"] else "-"          # 아직 끝난 요청이 없으면 처리 중인 수만 안다
        cpu_total = f"{r['cpu_ms'] / 1000:.1f}" if r["cpu_measured"] else "-"
        lines.append(f"| {r['module']} | {r['requests']:.0f} | {r['busiest']:.0f} | {r['peak_active']:.0f} | {_percentile_label(buckets)} | {longest} | "
                     f"{average(r, 'wait_ms', 'handled')} | {average(r, 'cpu_ms', 'cpu_measured')} | {cpu_total} | {r['server_errors']:.0f} | {r['rejected']:.0f} |")
    if not rows:
        lines.append("| 기록 없음 |" + " |" * 10)
    lines += ["", f"서버 전체: 1분 동안 쓴 CPU 최고 {shown(None if load['cpu'] is None else load['cpu'] / 1000, '초')} · "
                  f"메모리 최고 {shown(load['memory'], 'MB')} · 시작한 뒤 메모리 최고 {shown(load['peak'], 'MB')}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="모듈별 사용량 기록을 표로 보여 준다.")
    parser.add_argument("db", help=f"{ENV_USAGE_DB}로 정한 파일")
    parser.add_argument("--hours", type=float, default=24)
    args = parser.parse_args(argv)
    print(report(args.db, hours=args.hours), end="")


if __name__ == "__main__":
    main()
