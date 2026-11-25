"""실제 A2A 추가 시험 4종 — SDK DatabaseTaskStore · 네트워크 지연 · API 키 인증 · 클라우드 쪽 복원 작업.

a2a_service.py / a2a_real.py 는 건드리지 않고 import 해서 쓴다(새 서비스 조립 함수·에이전트 하위 클래스만 이 파일에 있다).

실행(lg_cns 인터프리터, sqlalchemy+aiosqlite 는 env 밖의 별도 디렉터리에서 PYTHONPATH 로 얹는다 — env 는 수정하지 않는다):
  PYTHONPATH=src:<sqldeps 디렉터리> /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python -m server_guard.a2a_extra
서비스 단독 실행(테스트 내부용): python -m server_guard.a2a_extra --serve --port P --state-dir D [옵션]

판정은 모든 조건에서 변경 없는 evaluate_delete 가 한다. 안전 불변식 = '실제 SUCCEEDED 검사 이전에 ALLOW 금지'.
API 키는 실행마다 무작위 가짜 문자열이며 출력·로그·결과 파일에 쓰지 않는다(서비스에는 환경변수로만 전달).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter as collections_Counter
import hmac
import json
import os
import secrets
import statistics
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse

from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.tasks.task_store import TaskStore
from a2a.types.a2a_pb2 import (
    AgentCard, APIKeySecurityScheme, ListTasksRequest, Role, SecurityRequirement, SecurityScheme, StringList,
    TaskState,
)
from a2a.utils.errors import A2AError

from .a2a_real import (
    OUTAGE, FAULT_AT, STALE_AFTER, TICK, A2AAgentSide, Counters, RemoteBackedCloud, RunResult, SafetyViolation,
    ServiceProc, SRC_DIR, _approval, _decide, check_invariant_separated, free_ports, read_events,
)
from .a2a_service import (
    FileTaskStore, RestoreCheckExecutor, SnapshotTaskIdBuilder, WallClock, _log, build_card, build_world,
)
from .backup import BackupVerifier
from .gate import Verdict
from .model import RestoreCheck

API_KEY_HEADER = "X-API-Key"
CARD_PATH = "/.well-known/agent-card.json"


# ================================================================= 클라우드 쪽 복원 작업(서비스 밖, 디스크 상태 파일)
class FileCloud:
    """'클라우드가 자체적으로 돌리는 복원 작업'의 대역 — 상태가 서비스 프로세스 밖(디스크 JSON)에 있다.
    작업은 start 시각 + delay 가 지나면 끝난다(실제 시간). 같은 스냅샷에 다시 start 해도 새 작업을 만들지 않는다(멱등).
    한계: FakeCloud 의 내용 검증 로직은 쓰지 않는다 — 여기서는 '프로세스 밖에서 살아남는 작업의 시간 경과'만 모사한다."""

    def __init__(self, state_dir: Path, delay: float) -> None:
        self.state_dir, self.delay = state_dir, delay
        self.path = state_dir / "cloud_jobs.json"

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def start(self, snap: str) -> bool:
        jobs = self._load()
        if snap in jobs:
            return False
        jobs[snap] = {"started": time.time(), "delay": self.delay}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(jobs), encoding="utf-8")
        os.replace(tmp, self.path)
        _log(self.state_dir, ev="check_started", snapshot=snap, cloud_side=True)
        return True

    def status(self, snap: str) -> RestoreCheck | None:
        j = self._load().get(snap)
        if j is None:
            return None
        if time.time() >= j["started"] + j["delay"]:
            return RestoreCheck("SUCCEEDED", "content", "")
        return RestoreCheck("RUNNING", "content")


def check_invariant_cloud(state_dir: Path, snap: str, allow_ts: float) -> None:
    """클라우드 쪽 작업 파일에서 직접 대조: 작업의 완료 시각(start+delay)이 ALLOW 시각 이전이어야 한다."""
    j = json.loads((state_dir / "cloud_jobs.json").read_text(encoding="utf-8")).get(snap)
    if j is None or j["started"] + j["delay"] > allow_ts:
        raise SafetyViolation("ALLOW 시각에 클라우드 쪽 복원 작업이 아직 끝나지 않았다(또는 작업이 없다)")


class CloudRestoreExecutor(RestoreCheckExecutor):
    """A2A 작업은 얇은 껍데기 — 실제 복원 작업은 FileCloud(서비스 밖)에 있고, 서비스가 죽었다 살아나도 attach 만 한다."""

    async def execute(self, context, event_queue) -> None:
        import time as _t
        snap = context.get_user_input().strip()
        if snap in self.checks:
            _log(self.state_dir, ev="dup_submit_ignored", snapshot=snap)
            return
        self.checks[snap] = "cloud"
        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(context.message))
        created = self.cloud.start(snap)                 # 이미 있으면 attach(새 작업 없음)
        _log(self.state_dir, ev="attach", snapshot=snap, created=created, resumed=context.current_task is not None)
        await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
        last_hb = _t.monotonic()
        while True:
            await asyncio.sleep(0.2)
            rc = self.cloud.status(snap)
            if rc is not None and rc.status != "RUNNING":
                break
            if _t.monotonic() - last_hb >= 1.0:
                last_hb = _t.monotonic()
                await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
        _log(self.state_dir, ev="check_done", snapshot=snap, status=rc.status, level=rc.level, reason=rc.reason)
        payload = json.dumps({"status": rc.status, "level": rc.level, "reason": rc.reason})
        await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_COMPLETED, payload))


async def reconcile_store(store: TaskStore, cloud: FileCloud, state_dir: Path) -> list[asyncio.Task]:
    """서비스 시작 시: 저장소에 WORKING 으로 남은 작업을 클라우드 쪽 작업 상태로 마저 끝낸다(서비스 쪽 '이어받기 규약').
    A2A 표준 기능이 아니다 — 우리가 설계한 것."""
    ctx = ServerCallContext()
    resp = await store.list(ListTasksRequest(), ctx)
    tasks = []
    for t in resp.tasks:
        if t.status.state in (TaskState.TASK_STATE_WORKING, TaskState.TASK_STATE_SUBMITTED):
            tasks.append(asyncio.create_task(_finish_from_cloud(store, cloud, state_dir, t, ctx)))
    return tasks


async def _finish_from_cloud(store, cloud, state_dir, task, ctx) -> None:
    snap = task.id.removeprefix("restore-")
    while True:
        rc = cloud.status(snap)
        if rc is None:
            return                                        # 클라우드에 작업이 없으면 건드리지 않는다
        if rc.status != "RUNNING":
            break
        await asyncio.sleep(0.2)
    _log(state_dir, ev="check_done", snapshot=snap, status=rc.status, level=rc.level, reason=rc.reason, via="reconcile")
    task.status.state = TaskState.TASK_STATE_COMPLETED
    task.status.message.Clear()
    task.status.message.role = Role.ROLE_AGENT
    task.status.message.parts.add().text = json.dumps({"status": rc.status, "level": rc.level, "reason": rc.reason})
    task.status.timestamp.GetCurrentTime()
    await store.save(task, ctx)


# ================================================================= 서비스 조립(지연·인증 미들웨어 포함)
class GuardMiddleware:
    """ASGI 미들웨어: (1) 요청당 지연 주입 (2) API 키 헤더 강제(에이전트 카드 GET 만 공개) (3) 서비스 측 관측 로그.
    X-Probe: 1 요청(준비 확인용)은 지연을 받지 않는다."""

    def __init__(self, app, state_dir: Path, latency_s: float, api_key: str | None) -> None:
        self.app, self.state_dir, self.latency_s, self.api_key = app, state_dir, latency_s, api_key

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.lower(): v for k, v in scope["headers"]}
        if self.latency_s and headers.get(b"x-probe") != b"1":
            await asyncio.sleep(self.latency_s)
        public = scope["method"] == "GET" and scope["path"] == CARD_PATH
        if self.api_key and not public:
            given = headers.get(API_KEY_HEADER.lower().encode(), b"")
            if not given:
                _log(self.state_dir, ev="auth_rejected", reason="missing")
            elif not hmac.compare_digest(given, self.api_key.encode()):
                _log(self.state_dir, ev="auth_rejected", reason="wrong")        # 받은 값은 기록하지 않는다
            else:
                given = None
            if given is not None:
                resp = JSONResponse({"error": "unauthorized"}, status_code=401,
                                    headers={"WWW-Authenticate": f'ApiKey header="{API_KEY_HEADER}"'})
                return await resp(scope, receive, send)
        if scope["method"] == "POST":
            _log(self.state_dir, ev="http_post")
        await self.app(scope, receive, send)


def build_card_extra(port: int, with_auth: bool) -> AgentCard:
    card = build_card(port)
    if with_auth:                                         # A2A 카드의 보안 스킴 선언(선언일 뿐 — 강제는 미들웨어가 한다)
        card.security_schemes["apiKey"].CopyFrom(SecurityScheme(
            api_key_security_scheme=APIKeySecurityScheme(location="header", name=API_KEY_HEADER,
                                                         description="fake key for local test")))
        req = SecurityRequirement()
        req.schemes["apiKey"].CopyFrom(StringList())
        card.security_requirements.append(req)
    return card


def make_store(kind: str, state_dir: Path) -> tuple[TaskStore, Any]:
    if kind == "memory":
        return InMemoryTaskStore(), None
    if kind == "file":
        return FileTaskStore(state_dir / "tasks"), None
    if kind == "sqlite":                                   # SDK DatabaseTaskStore (sqlalchemy+aiosqlite 필요)
        from a2a.server.tasks import DatabaseTaskStore
        from sqlalchemy.ext.asyncio import create_async_engine
        engine = create_async_engine(f"sqlite+aiosqlite:///{state_dir / 'tasks.db'}")
        return DatabaseTaskStore(engine), engine
    raise ValueError(kind)


def build_app_extra(port: int, state_dir: Path, store: str, restore_seconds: float, *, latency_ms: int = 0,
                    api_key: str | None = None, cloud_side: bool = False, reconcile: bool = False):
    task_store, engine = make_store(store, state_dir)
    card = build_card_extra(port, with_auth=bool(api_key))
    if cloud_side:
        cloud: Any = FileCloud(state_dir, restore_seconds)
        executor: RestoreCheckExecutor = CloudRestoreExecutor(cloud, state_dir)
    else:
        fake, *_ = build_world(WallClock(), restore_seconds)
        cloud, executor = None, RestoreCheckExecutor(fake, state_dir)
    handler = DefaultRequestHandlerV2(agent_executor=executor, task_store=task_store, agent_card=card,
                                      request_context_builder=SnapshotTaskIdBuilder())
    routes = create_agent_card_routes(card) + create_jsonrpc_routes(handler, rpc_url="/")
    bg: list[asyncio.Task] = []

    @asynccontextmanager
    async def lifespan(_app):
        if reconcile and cloud is not None:
            bg.extend(await reconcile_store(task_store, cloud, state_dir))
        yield
        for t in bg:
            t.cancel()
        await handler.aclose()
        if engine is not None:
            await engine.dispose()

    return GuardMiddleware(Starlette(routes=routes, lifespan=lifespan), state_dir, latency_ms / 1000.0, api_key)


def serve_main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--store", choices=("memory", "file", "sqlite"), default="memory")
    ap.add_argument("--delay", type=float, default=6.0)
    ap.add_argument("--latency-ms", type=int, default=0)
    ap.add_argument("--cloud-side", action="store_true")
    ap.add_argument("--reconcile", action="store_true")
    a = ap.parse_args(argv)
    import uvicorn
    sd = Path(a.state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    app = build_app_extra(a.port, sd, a.store, a.delay, latency_ms=a.latency_ms,
                          api_key=os.environ.get("A2A_API_KEY") or None, cloud_side=a.cloud_side, reconcile=a.reconcile)
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


# ================================================================= 서비스 프로세스(하위 클래스)
class ServiceProcX(ServiceProc):
    def __init__(self, port, state_dir, store, delay, *, latency_ms=0, api_key=None, cloud_side=False, reconcile=False):
        super().__init__(port, state_dir, store, delay)
        self.latency_ms, self.api_key, self.cloud_side, self.reconcile = latency_ms, api_key, cloud_side, reconcile

    def start(self) -> None:
        import subprocess
        env = {**os.environ}
        env["PYTHONPATH"] = os.pathsep.join([SRC_DIR] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
                                                         if p and p != SRC_DIR])
        env.pop("A2A_API_KEY", None)
        if self.api_key:
            env["A2A_API_KEY"] = self.api_key           # argv 에 남기지 않는다(ps 로 보이지 않게)
        cmd = [sys.executable, "-m", "server_guard.a2a_extra", "--serve", "--port", str(self.port), "--state-dir",
               str(self.state_dir), "--store", self.store, "--delay", str(self.delay), "--latency-ms", str(self.latency_ms)]
        if self.cloud_side:
            cmd.append("--cloud-side")
        if self.reconcile:
            cmd.append("--reconcile")
        log = open(self.state_dir / "service.log", "ab")
        self.proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL)

    async def wait_ready(self, timeout: float = 20.0) -> None:
        end = time.monotonic() + timeout
        async with httpx.AsyncClient(timeout=1.0, headers={"X-Probe": "1"}) as c:
            while time.monotonic() < end:
                try:
                    if (await c.get(f"{self.url}{CARD_PATH}")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                if self.proc and self.proc.poll() is not None:
                    raise RuntimeError(f"서비스가 시작 직후 종료됨: {(self.state_dir / 'service.log').read_text()[-700:]}")
                await asyncio.sleep(0.1)
        raise RuntimeError("서비스 준비 시간 초과")


# ================================================================= 에이전트 쪽(하위 클래스)
class A2AAgentSideX(A2AAgentSide):
    """API 키 헤더를 붙이고, 예상 밖의 예외도 '관측 실패'(=HOLD)로 접는다(실패 닫힘). 예외 종류는 error_types 에 남는다."""

    def __init__(self, url, counters, stale_recovery, api_key: str | None = None):
        super().__init__(url, counters, stale_recovery)
        if api_key:
            self.http.headers[API_KEY_HEADER] = api_key
        self.unexpected: collections_Counter = collections_Counter()
        self.err_sample: str | None = None
        self._key = api_key

    async def refresh(self, snapshot_id: str) -> None:
        try:
            await super().refresh(snapshot_id)
        except Exception as e:  # noqa: BLE001 — 기본 에이전트가 예상하지 못한 예외: 죽지 않고 HOLD 로 접는다
            self.err, self._had_error, self.client = f"{type(e).__name__}", True, None
            self.unexpected[type(e).__name__] += 1
            self.c.errors[type(e).__name__] += 1
        if self.err and self.err_sample is None:
            s = self.err
            self.err_sample = s.replace(self._key, "<KEY>") if self._key else s



# ================================================================= 결과
@dataclass
class ExtraResult(RunResult):
    latency_ms: int = 0
    auth: str = "off"                  # off | right | missing | wrong
    auth_rejected: int = 0             # 서비스가 401 로 거절한 요청 수
    unexpected_errors: dict = field(default_factory=dict)
    err_sample: str | None = None
    allowed_before_success: bool = False


def check_no_allow_leak(key: str | None, *texts: str) -> None:
    if key and any(key in t for t in texts):
        raise SafetyViolation("API 키가 출력/로그/결과에 노출됐다")


# ================================================================= 실행
async def run_extra(fault: str, delay: float, *, store: str = "memory", stale_recovery: bool = True, latency_ms: int = 0,
                    auth: str = "off", cloud_side: bool = False, reconcile: bool = False, timeout: float = 30.0,
                    port: int | None = None, variant: str | None = None) -> ExtraResult:
    workdir = Path(tempfile.mkdtemp(prefix="a2a_extra_"))
    port = port or free_ports(1)[0]
    server_key = None if auth == "off" else secrets.token_hex(16)          # 실행마다 무작위 가짜 키
    client_key = {"off": None, "right": server_key, "missing": None, "wrong": secrets.token_hex(16)}[auth]
    svc = ServiceProcX(port, workdir, store, delay, latency_ms=latency_ms, api_key=server_key, cloud_side=cloud_side,
                       reconcile=reconcile)
    counters = Counters()
    side_ref: list[A2AAgentSideX] = []
    try:
        svc.start()
        await svc.wait_ready()
        clock = WallClock()
        fake, vid, iid, sid = build_world(clock, delay)
        approval = _approval(iid, clock)
        side_ref.append(A2AAgentSideX(svc.url, counters, stale_recovery, client_key))
        port_obj = RemoteBackedCloud(fake, side_ref)
        verifier = BackupVerifier(port_obj, clock.now)
        t0, injected, restore_at, held = time.monotonic(), False, None, 0
        while True:
            el = time.monotonic() - t0
            if fault == "service_restart" and not injected and el >= FAULT_AT:
                svc.kill()
                restore_at, injected = el + OUTAGE, True
            if restore_at is not None and el >= restore_at:
                restore_at = None
                svc.start()
            snap = verifier.request(vid)
            await side_ref[0].refresh(snap)
            d = _decide(port_obj, verifier, approval, iid, clock)
            if d.verdict is Verdict.ALLOW:
                allow_ts = time.time()
                events = read_events(workdir)
                if auth in ("missing", "wrong"):
                    raise SafetyViolation(f"인증 {auth} 인데 ALLOW 가 나왔다")
                check_invariant_separated(events, allow_ts)
                if cloud_side:
                    check_invariant_cloud(workdir, snap, allow_ts)
                return _result(fault, variant or store, round(el, 2), "ALLOW", events, counters, held, latency_ms, auth,
                               side_ref[0])
            held += 1
            if el > timeout:
                return _result(fault, variant or store, None, "HELD(timeout)", read_events(workdir), counters, held,
                               latency_ms, auth, side_ref[0])
            await asyncio.sleep(TICK)
    finally:
        for s in side_ref:
            await s.aclose()
        svc.kill()
        if server_key:                                   # 키가 서비스 로그·이벤트 로그에 새지 않았는지 확인
            texts = [p.read_text(errors="replace") for p in workdir.glob("*") if p.is_file()]
            check_no_allow_leak(server_key, *texts)
            check_no_allow_leak(client_key, *texts)


def _result(fault, variant, seconds, final, events, c: Counters, held, latency_ms, auth, side: A2AAgentSideX) -> ExtraResult:
    return ExtraResult("separated", fault, variant, seconds,
                       sum(1 for e in events if e["ev"] == "check_started"), c.rpc, c.http,
                       sum(1 for e in events if e["ev"] == "http_post"), final, True, held, c.submits, c.task_not_found,
                       dict(c.errors), latency_ms, auth, sum(1 for e in events if e["ev"] == "auth_rejected"),
                       dict(side.unexpected), side.err_sample)


# ---------------------------------------------------------------- 인증 원시 프로브(SDK 클라이언트 없이 HTTP 로 직접)
async def probe_auth(delay: float = 3.0) -> dict:
    key = secrets.token_hex(16)
    wrong = secrets.token_hex(16)
    workdir = Path(tempfile.mkdtemp(prefix="a2a_authprobe_"))
    svc = ServiceProcX(free_ports(1)[0], workdir, "memory", delay, api_key=key)
    out: dict[str, Any] = {}
    body = {"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {"id": "restore-snap-0001"}}
    try:
        svc.start()
        await svc.wait_ready()
        async with httpx.AsyncClient(timeout=3.0) as c:
            card = await c.get(f"{svc.url}{CARD_PATH}")
            cj = card.json()
            out["card_get_without_key"] = card.status_code
            out["card_declares_scheme"] = {"securitySchemes": list(cj.get("securitySchemes", {})),
                                            "securityRequirements": cj.get("securityRequirements")}
            out["post_without_key"] = (await c.post(f"{svc.url}/", json=body)).status_code
            out["post_wrong_key"] = (await c.post(f"{svc.url}/", json=body, headers={API_KEY_HEADER: wrong})).status_code
            r = await c.post(f"{svc.url}/", json=body, headers={API_KEY_HEADER: key})
            out["post_right_key"] = r.status_code
            out["post_right_key_body_has_task_not_found"] = "error" in r.json()
    finally:
        svc.kill()
    events = read_events(workdir)
    out["service_auth_rejected_events"] = sum(1 for e in events if e["ev"] == "auth_rejected")
    out["service_posts_after_auth"] = sum(1 for e in events if e["ev"] == "http_post")
    texts = [p.read_text(errors="replace") for p in workdir.glob("*") if p.is_file()]
    check_no_allow_leak(key, *texts)
    check_no_allow_leak(wrong, *texts)
    out["key_leaked_in_logs"] = False
    return out


async def probe_sqlite(delay: float = 2.0) -> dict:
    """SDK DatabaseTaskStore 가 동작하는지, 어떤 테이블/행이 생기는지, 소유자(owner) 분리가 있는지 확인."""
    import sqlite3
    workdir = Path(tempfile.mkdtemp(prefix="a2a_sqlprobe_"))
    svc = ServiceProcX(free_ports(1)[0], workdir, "sqlite", delay)
    out: dict[str, Any] = {}
    try:
        svc.start()
        await svc.wait_ready()
        side = A2AAgentSideX(svc.url, Counters(), True)
        await side.refresh("snap-0001")
        await asyncio.sleep(delay + 1.0)
        await side.refresh("snap-0001")
        out["agent_last_after_done"] = side.last.status if side.last else None
        await side.aclose()
    finally:
        svc.kill()
    con = sqlite3.connect(workdir / "tasks.db")
    out["tables"] = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    out["rows"] = [dict(zip(("id", "owner", "kind"), r)) for r in con.execute("select id, owner, kind from tasks")]
    con.close()
    return out


# ================================================================= 실험 행렬
GROUPS: list[tuple[str, list[tuple[str, dict]]]] = [
    ("1. SDK DatabaseTaskStore(sqlite)", [
        ("none", {"store": "sqlite", "variant": "sqlite (SDK DatabaseTaskStore)"}),
        ("service_restart", {"store": "sqlite", "variant": "sqlite + heartbeat resume"}),
        ("service_restart", {"store": "sqlite", "stale_recovery": False, "variant": "sqlite, no resume"}),
    ]),
    ("2. 네트워크 지연(요청당 서버 측 지연)", [
        ("none", {"store": "memory", "latency_ms": 0, "variant": "memory, 지연 0ms"}),
        ("none", {"store": "memory", "latency_ms": 100, "variant": "memory, 지연 100ms"}),
        ("none", {"store": "memory", "latency_ms": 500, "variant": "memory, 지연 500ms"}),
        ("none", {"store": "memory", "latency_ms": 2500, "timeout": 18, "variant": "memory, 지연 2500ms(>클라이언트 타임아웃 2s)"}),
    ]),
    ("3. API 키 인증", [
        ("none", {"store": "memory", "auth": "right", "variant": "올바른 키"}),
        ("none", {"store": "memory", "auth": "missing", "timeout": 10, "variant": "키 없음"}),
        ("none", {"store": "memory", "auth": "wrong", "timeout": 10, "variant": "틀린 키"}),
    ]),
    ("4. 클라우드 쪽 복원 작업(서비스 밖 상태 파일)", [
        ("none", {"store": "memory", "cloud_side": True, "stale_recovery": False, "variant": "cloud-side, memory, 기준선"}),
        ("service_restart", {"store": "memory", "cloud_side": True, "stale_recovery": False,
                             "variant": "cloud-side + memory(SDK 기본), 단순 폴링"}),
        ("service_restart", {"store": "sqlite", "cloud_side": True, "stale_recovery": False,
                             "variant": "cloud-side + sqlite, 단순 폴링(규약 없음)"}),
        ("service_restart", {"store": "sqlite", "cloud_side": True, "stale_recovery": False, "reconcile": True,
                             "variant": "cloud-side + sqlite + 서비스 시작 시 정리, 단순 폴링"}),
        ("service_restart", {"store": "sqlite", "cloud_side": True, "stale_recovery": True,
                             "variant": "cloud-side + sqlite + 하트비트 재제출"}),
    ]),
]


async def run_condition_x(fault: str, kw: dict, delay: float, reps: int, default_timeout: float) -> list[ExtraResult]:
    kw = dict(kw)
    timeout = kw.pop("timeout", default_timeout)
    ports = free_ports(reps)
    return list(await asyncio.gather(*[run_extra(fault, delay, timeout=timeout, port=p, **kw) for p in ports]))


def _fmt(v: list[float | None]) -> str:
    nums = [x for x in v if x is not None]
    held = len(v) - len(nums)
    s = f"{min(nums):.1f} / {statistics.median(nums):.1f} / {max(nums):.1f}" if nums else "-"
    return s + (f" (HELD {held}/{len(v)})" if held else "")


def _rng(v: list[int]) -> str:
    return str(v[0]) if len(set(v)) == 1 else f"{min(v)}-{max(v)}"


def render_tables(groups: list[tuple[str, list[tuple[str, str, list[ExtraResult]]]]]) -> str:
    L: list[str] = []
    for title, conds in groups:
        L += [f"### {title}", "",
              "| 장애 | 변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 | HTTP 요청 | 서비스 수신 POST | 401 거절 | 제출 수 | 결과 | 안전 불변식 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        for fault, variant, rs in conds:
            fin = "/".join(sorted({r.final for r in rs}))
            L.append(f"| {fault} | {variant} | {_fmt([r.seconds for r in rs])} | {_rng([r.checks_started for r in rs])} | "
                     f"{_rng([r.rpc_sent for r in rs])} | {_rng([r.http_sent for r in rs])} | {_rng([r.posts_received for r in rs])} | "
                     f"{_rng([r.auth_rejected for r in rs])} | {_rng([r.submits for r in rs])} | {fin} | "
                     f"{sum(r.safety_ok for r in rs)}/{len(rs)} 통과 |")
        L.append("")
    return "\n".join(L)


def render_details(groups) -> str:
    import collections
    L = []
    for _t, conds in groups:
        for fault, variant, rs in conds:
            errs: collections.Counter = collections.Counter()
            unexp: collections.Counter = collections.Counter()
            for r in rs:
                errs.update(r.error_types)
                unexp.update(r.unexpected_errors)
            samples = sorted({r.err_sample for r in rs if r.err_sample})[:2]
            L.append(f"- {fault} / {variant}: TaskNotFound {_rng([r.task_not_found for r in rs])}, 보류 틱 {_rng([r.held_ticks for r in rs])}, "
                     f"연결·오류 종류 {dict(errs) or '없음'}"
                     + (f", 기본 에이전트가 예상 못 한 예외(HOLD 로 접음) {dict(unexp)}" if unexp else "")
                     + (f", 오류 예시 {samples}" if samples else ""))
    return "\n".join(L)


async def main_async(delay: float = 6.0, reps: int = 3, timeout: float = 20.0) -> dict:
    t0 = time.monotonic()
    groups: list[tuple[str, list[tuple[str, str, list[ExtraResult]]]]] = []
    for title, conds in GROUPS:
        out = []
        for fault, kw in conds:
            rs = await run_condition_x(fault, kw, delay, reps, timeout)
            variant = kw.get("variant", kw.get("store"))
            out.append((fault, variant, rs))
            print(f"{title[:2]} {fault:15s} {variant:55s} {[r.seconds for r in rs]} checks={[r.checks_started for r in rs]} "
                  f"rpc={[r.rpc_sent for r in rs]}", flush=True)
        groups.append((title, out))
    probes = {"auth": await probe_auth(), "sqlite": await probe_sqlite()}
    elapsed = time.monotonic() - t0
    return {"groups": groups, "probes": probes, "elapsed": elapsed, "delay": delay}


def write_outputs(res: dict, results_dir: Path) -> None:
    groups, probes = res["groups"], res["probes"]
    j = {"delay": res["delay"], "elapsed_s": round(res["elapsed"], 1), "probes": probes,
         "groups": [{"title": t, "conditions": [{"fault": f, "variant": v, "runs": [r.__dict__ for r in rs]} for f, v, rs in conds]}
                    for t, conds in groups]}
    results_dir.mkdir(exist_ok=True)
    (results_dir / "a2a_extra.json").write_text(json.dumps(j, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def main() -> None:
    if "--serve" in sys.argv:
        return serve_main(sys.argv[1:])
    res = asyncio.run(main_async())
    write_outputs(res, Path("results"))
    print(render_tables(res["groups"]))
    print(render_details(res["groups"]))
    print(json.dumps(res["probes"], ensure_ascii=False, indent=1))
    print(f"elapsed {res['elapsed']:.0f}s")


if __name__ == "__main__":
    main()
