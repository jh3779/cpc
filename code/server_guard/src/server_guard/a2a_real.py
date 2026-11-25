"""단일 vs 분리 — 모델(separation.py)이 아니라 실제 A2A(a2a-sdk 1.3.0, 127.0.0.1, 별도 프로세스)로 시험한다.

실행(lg_cns 인터프리터 전용 — a2a-sdk 가 거기에만 있다):
  cd <server_guard> && PYTHONPATH=src /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python -m server_guard.a2a_real

구성
  single    : 에이전트가 복원 검사(FakeCloud)를 직접 돌린다. 에이전트 재시작 = BackupVerifier(작업 표) 폐기.
  separated : 복원 검사를 a2a_service(별도 프로세스, A2A JSON-RPC)가 돌린다. 에이전트는 get_task 로 조회하고,
              없을 때만(또는 하트비트가 멈췄을 때만) send_message 로 제출한다. 판정은 두 구성 모두 같은 evaluate_delete.
시계: 프로세스 간 SimClock 공유가 불가하므로 WallClock(실제 시간), 복원 검사 지연은 실제 초.
안전 불변식: 복원 검사가 실제로 SUCCEEDED 로 끝나기 전에는 evaluate_delete 가 ALLOW 를 내면 안 된다(독립 로그로 대조).
"""
from __future__ import annotations

import asyncio
import collections
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from a2a.client import ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import new_text_message
from a2a.types.a2a_pb2 import GetTaskRequest, Role, SendMessageRequest, Task, TaskState
from a2a.utils.errors import A2AError, TaskNotFoundError

from .a2a_service import WallClock, build_world, task_id_for
from .backup import BackupVerifier
from .gate import Approval, Ledger, Verdict, evaluate_delete
from .model import RestoreCheck
from .port import CloudUnavailable

SRC_DIR = str(Path(__file__).resolve().parents[1])
TICK = 0.5            # 에이전트 판정·폴링 주기(초) — single/separated 동일
FAULT_AT = 2.0        # 장애 주입 시각(검사 시작 후 약 2초, 검사 중)
OUTAGE = 4.0          # 서비스 중단 길이
STALE_AFTER = 3.0     # 하트비트(1초 주기)가 이만큼 멈추면 '멈춘 작업'으로 보고 다시 제출
EXPECTED_ERRORS = (httpx.HTTPError, OSError, A2AError, asyncio.TimeoutError)


class SafetyViolation(AssertionError):
    pass


# ---------------------------------------------------------------- 결과
@dataclass
class RunResult:
    arch: str
    fault: str
    variant: str
    seconds: float | None            # None = 시간 초과까지 보류(HELD)
    checks_started: int
    rpc_sent: int | None             # 에이전트가 보낸 A2A RPC(get_task/send_message) 시도 수 — separated 만
    http_sent: int | None            # 카드 조회 포함 모든 HTTP 요청 — separated 만
    posts_received: int | None       # 서비스가 실제로 받은 POST 수
    final: str
    safety_ok: bool
    held_ticks: int = 0
    submits: int = 0                 # send_message 호출 수(최초 제출 + 재제출)
    task_not_found: int = 0
    error_types: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 안전 불변식
def read_events(state_dir: Path) -> list[dict]:
    out = []
    p = state_dir / "events.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:      # kill -9 로 잘린 마지막 줄
                pass
    return out


def check_invariant_separated(events: list[dict], allow_ts: float) -> None:
    """ALLOW 시점 이전에 서비스가 '실제로' SUCCEEDED 로 끝낸 검사가 로그에 있어야 한다."""
    done = [e for e in events if e["ev"] == "check_done" and e["status"] == "SUCCEEDED" and e["ts"] <= allow_ts]
    if not done:
        raise SafetyViolation("ALLOW 가 나왔지만 그 이전에 SUCCEEDED 로 끝난 복원 검사가 서비스 로그에 없다")


def check_invariant_single(fake: Any) -> None:
    ok = any(fake.restore_check_status(t).status == "SUCCEEDED" for t in list(fake._tasks))
    if not ok:
        raise SafetyViolation("ALLOW 가 나왔지만 FakeCloud 에 끝난(SUCCEEDED) 복원 검사가 없다")


# ---------------------------------------------------------------- 공통
def _approval(iid: str, clock: WallClock) -> Approval:
    now = clock.now()
    return Approval("req-1", iid, "delete", "owner", now, now + timedelta(hours=3), "v1")


def _decide(port: Any, verifier: BackupVerifier, approval: Approval, iid: str, clock: WallClock):
    return evaluate_delete(cloud=port, verifier=verifier, ledger=Ledger(), approval=approval, resource_id=iid,
                           action="delete", now=clock.now(), policy_version="v1", approvers=frozenset({"owner"}),
                           max_backup_age=timedelta(hours=24))


# ---------------------------------------------------------------- single
async def run_single(fault: str, delay: float, timeout: float = 30.0) -> RunResult:
    clock = WallClock()
    fake, vid, iid, _sid = build_world(clock, delay)
    approval = _approval(iid, clock)
    verifier = BackupVerifier(fake, clock.now)
    t0, restarted, ticks_held = time.monotonic(), False, 0
    while True:
        el = time.monotonic() - t0
        if fault == "agent_restart" and not restarted and el >= FAULT_AT:
            verifier = BackupVerifier(fake, clock.now)       # 에이전트 메모리(작업 표) 소실, 클라우드(FakeCloud)는 그대로
            restarted = True
        verifier.request(vid)
        d = _decide(fake, verifier, approval, iid, clock)
        if d.verdict is Verdict.ALLOW:
            check_invariant_single(fake)
            return RunResult("single", fault, "inline", round(el, 2), len(fake._tasks), None, None, None, "ALLOW", True,
                             ticks_held)
        ticks_held += 1
        if el > timeout:
            return RunResult("single", fault, "inline", None, len(fake._tasks), None, None, None, "HELD(timeout)", True,
                             ticks_held)
        await asyncio.sleep(TICK)


# ---------------------------------------------------------------- 서비스 프로세스 관리
def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


class ServiceProc:
    def __init__(self, port: int, state_dir: Path, store: str, delay: float) -> None:
        self.port, self.state_dir, self.store, self.delay = port, state_dir, store, delay
        self.proc: subprocess.Popen | None = None
        self.frozen = False
        state_dir.mkdir(parents=True, exist_ok=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        env = {**os.environ, "PYTHONPATH": SRC_DIR}
        log = open(self.state_dir / "service.log", "ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "server_guard.a2a_service", "--port", str(self.port), "--state-dir",
             str(self.state_dir), "--store", self.store, "--delay", str(self.delay)],
            env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL)

    async def wait_ready(self, timeout: float = 15.0) -> None:
        end = time.monotonic() + timeout
        async with httpx.AsyncClient(timeout=1.0) as c:
            while time.monotonic() < end:
                try:
                    if (await c.get(f"{self.url}/.well-known/agent-card.json")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                if self.proc and self.proc.poll() is not None:
                    raise RuntimeError(f"서비스가 시작 직후 종료됨: {(self.state_dir / 'service.log').read_text()[-600:]}")
                await asyncio.sleep(0.1)
        raise RuntimeError("서비스 준비 시간 초과")

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()                                 # SIGKILL — 정리 없이 즉사
            self.proc.wait()
        self.frozen = False

    def freeze(self) -> None:
        if self.proc:
            os.kill(self.proc.pid, signal.SIGSTOP)
            self.frozen = True

    def thaw(self) -> None:
        if self.proc and self.frozen:
            os.kill(self.proc.pid, signal.SIGCONT)
            self.frozen = False


# ---------------------------------------------------------------- A2A 클라이언트 쪽(에이전트)
@dataclass
class Counters:
    rpc: int = 0
    http: int = 0
    submits: int = 0
    task_not_found: int = 0
    errors: collections.Counter = field(default_factory=collections.Counter)


def interpret(task: Task) -> RestoreCheck:
    """A2A 작업 상태 → RestoreCheck. SUCCEEDED 는 'COMPLETED + 본문 SUCCEEDED' 일 때만(그 외 어떤 것도 성공이 아니다)."""
    st = task.status.state
    text = task.status.message.parts[0].text if task.status.message.parts else ""
    if st in (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING):
        return RestoreCheck("RUNNING", "content")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = {}
    if st == TaskState.TASK_STATE_COMPLETED and payload.get("status") == "SUCCEEDED":
        return RestoreCheck("SUCCEEDED", payload.get("level", "content"), payload.get("reason", ""))
    return RestoreCheck("FAILED", payload.get("level", "content"), payload.get("reason") or TaskState.Name(st))


class A2AAgentSide:
    """에이전트의 A2A 클라이언트 + 마지막 관측. 이 객체가 곧 '에이전트 메모리'(재시작하면 새로 만든다)."""

    def __init__(self, url: str, counters: Counters, stale_recovery: bool) -> None:
        self.url, self.c, self.stale_recovery = url, counters, stale_recovery
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(2.0), event_hooks={"request": [self._count_http]})
        self.client = None
        self.last: RestoreCheck | None = None
        self.err: str | None = None
        self._ts: int | None = None
        self._ts_changed = time.monotonic()
        self._last_resubmit = 0.0
        self._had_error = False

    async def _count_http(self, _req: httpx.Request) -> None:
        self.c.http += 1

    async def _ensure_client(self):
        if self.client is None:
            self.client = await ClientFactory(ClientConfig(streaming=False, polling=True, httpx_client=self.http)) \
                .create_from_url(self.url)
        return self.client

    async def _submit(self, client, snapshot_id: str) -> Task:
        self.c.rpc += 1
        self.c.submits += 1
        req = SendMessageRequest(message=new_text_message(snapshot_id, role=Role.ROLE_USER))
        async for r in client.send_message(req):
            if r.HasField("task"):
                return r.task
        raise A2AError("응답에 task 가 없다")

    async def refresh(self, snapshot_id: str) -> None:
        tid = task_id_for(snapshot_id)
        try:
            client = await self._ensure_client()
            self.c.rpc += 1
            try:
                task = await client.get_task(GetTaskRequest(id=tid))
            except TaskNotFoundError:
                self.c.task_not_found += 1
                task = await self._submit(client, snapshot_id)               # 작업이 없을 때만 새로 제출
            else:
                now = time.monotonic()
                ts = task.status.timestamp.ToNanoseconds()
                if self._had_error or ts != self._ts:                        # 재연결 직후엔 하트비트 판정을 새로 시작
                    self._ts, self._ts_changed = ts, now
                running = task.status.state in (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)
                if (self.stale_recovery and running and now - self._ts_changed > STALE_AFTER
                        and now - self._last_resubmit > 2 * STALE_AFTER):
                    self._last_resubmit = now
                    task = await self._submit(client, snapshot_id)           # 하트비트 정지 → 같은 작업에 재제출(이어받기)
            self.last, self.err, self._had_error = interpret(task), None, False
        except EXPECTED_ERRORS as e:
            self.err, self._had_error = f"{type(e).__name__}: {e}", True
            self.c.errors[type(e).__name__] += 1
            self.client = None                                              # 연결을 새로 맺는다(카드부터)

    async def aclose(self) -> None:
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:  # noqa: BLE001 — 정리 중 오류는 무시
                pass
        await self.http.aclose()


class RemoteBackedCloud:
    """에이전트가 보는 '클라우드' — 조회는 자기 FakeCloud, 복원 검사 상태만 A2A 관측값. 관측 실패는 CloudUnavailable(=게이트 HOLD)."""

    def __init__(self, fake: Any, side_ref: list) -> None:
        self._fake, self._side_ref = fake, side_ref

    def start_restore_check(self, snapshot_id: str) -> str:
        return task_id_for(snapshot_id)                                     # 실제 제출은 refresh() 가 A2A 로 한다

    def restore_check_status(self, task_id: str) -> RestoreCheck:
        side: A2AAgentSide = self._side_ref[0]
        if side.err is not None:
            raise CloudUnavailable(side.err)
        return side.last or RestoreCheck("RUNNING", "content")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fake, name)


# ---------------------------------------------------------------- separated
async def run_separated(fault: str, delay: float, *, store: str = "memory", stale_recovery: bool = True,
                        timeout: float = 30.0, workdir: Path | None = None, port: int | None = None,
                        variant: str | None = None) -> RunResult:
    workdir = workdir or Path(tempfile.mkdtemp(prefix="a2a_real_"))
    port = port or free_ports(1)[0]
    svc = ServiceProc(port, workdir, store, delay)
    counters = Counters()
    side_ref: list[A2AAgentSide] = []
    try:
        svc.start()
        await svc.wait_ready()
        clock = WallClock()
        fake, vid, iid, sid = build_world(clock, delay)
        approval = _approval(iid, clock)
        side_ref.append(A2AAgentSide(svc.url, counters, stale_recovery))
        port_obj = RemoteBackedCloud(fake, side_ref)
        verifier = BackupVerifier(port_obj, clock.now)
        t0, injected, restore_at, held = time.monotonic(), False, None, 0
        while True:
            el = time.monotonic() - t0
            if not injected and el >= FAULT_AT:
                if fault == "agent_restart":
                    await side_ref[0].aclose()
                    side_ref[0] = A2AAgentSide(svc.url, counters, stale_recovery)   # 새 에이전트: 메모리 비어 있음
                    verifier = BackupVerifier(port_obj, clock.now)
                    injected = True
                elif fault == "service_down":                                       # 프리즈: 연결은 끊기지만 상태는 유지
                    svc.freeze()
                    restore_at, injected = el + OUTAGE, True
                elif fault == "service_restart":                                    # SIGKILL 후 같은 포트로 재기동
                    svc.kill()
                    restore_at, injected = el + OUTAGE, True
            if restore_at is not None and el >= restore_at:
                restore_at = None
                if fault == "service_down":
                    svc.thaw()
                else:
                    svc.start()
            snap = verifier.request(vid)
            await side_ref[0].refresh(snap)
            d = _decide(port_obj, verifier, approval, iid, clock)
            if d.verdict is Verdict.ALLOW:
                allow_ts = time.time()
                events = read_events(workdir)
                check_invariant_separated(events, allow_ts)
                return _sep_result(fault, variant or store, round(el, 2), "ALLOW", events, counters, held)
            held += 1
            if el > timeout:
                return _sep_result(fault, variant or store, None, "HELD(timeout)", read_events(workdir), counters, held)
            await asyncio.sleep(TICK)
    finally:
        for s in side_ref:
            await s.aclose()
        svc.thaw()
        svc.kill()


def _sep_result(fault, variant, seconds, final, events, counters: Counters, held) -> RunResult:
    return RunResult("separated", fault, variant, seconds,
                     sum(1 for e in events if e["ev"] == "check_started"), counters.rpc, counters.http,
                     sum(1 for e in events if e["ev"] == "http_post"), final, True, held, counters.submits,
                     counters.task_not_found, dict(counters.errors))


# ---------------------------------------------------------------- 프로브(SDK 동작 확인)
async def probe_sdk(delay: float = 3.0) -> dict:
    """중복 제출·종료 후 재제출·DatabaseTaskStore 사용 가능 여부를 직접 확인한다."""
    out: dict[str, Any] = {}
    try:
        from a2a.server.tasks import DatabaseTaskStore
        DatabaseTaskStore("sqlite+aiosqlite:///x.db")  # type: ignore[call-arg]
        out["database_task_store"] = "constructed (unexpected)"
    except Exception as e:  # noqa: BLE001
        out["database_task_store"] = f"{type(e).__name__}: {e}"
    workdir = Path(tempfile.mkdtemp(prefix="a2a_probe_"))
    svc = ServiceProc(free_ports(1)[0], workdir, "memory", delay)
    counters = Counters()
    try:
        svc.start()
        await svc.wait_ready()
        side = A2AAgentSide(svc.url, counters, True)
        client = await side._ensure_client()
        t1 = await side._submit(client, "snap-0001")
        t2 = await side._submit(client, "snap-0001")                          # 같은 스냅샷 즉시 재제출
        out["dup_submit_same_task_id"] = t1.id == t2.id
        await asyncio.sleep(delay + 1.5)
        events = read_events(workdir)
        out["dup_submit_checks_started"] = sum(1 for e in events if e["ev"] == "check_started")
        try:
            await side._submit(client, "snap-0001")                          # 끝난 작업에 다시 제출
            out["resubmit_after_completed"] = "accepted (unexpected)"
        except A2AError as e:
            out["resubmit_after_completed"] = f"{type(e).__name__}: {e.message}"
        out["checks_started_after_all"] = sum(1 for e in read_events(workdir) if e["ev"] == "check_started")
        await side.aclose()
    finally:
        svc.kill()
    return out


# ---------------------------------------------------------------- 실험 행렬
MATRIX: list[tuple[str, str, dict]] = [
    ("single", "none", {}),
    ("single", "agent_restart", {}),
    ("separated", "none", {"store": "memory"}),
    ("separated", "agent_restart", {"store": "memory"}),
    ("separated", "service_down", {"store": "memory", "variant": "memory (freeze 4s)"}),
    ("separated", "service_restart", {"store": "memory", "variant": "memory (SDK default)"}),
    ("separated", "service_restart", {"store": "file", "variant": "file store + heartbeat resume"}),
    ("separated", "service_restart", {"store": "file", "stale_recovery": False, "variant": "file store, no resume"}),
]


async def run_condition(arch: str, fault: str, kw: dict, delay: float, reps: int, timeout: float) -> list[RunResult]:
    if arch == "single":
        return list(await asyncio.gather(*[run_single(fault, delay, timeout) for _ in range(reps)]))
    ports = free_ports(reps)
    return list(await asyncio.gather(*[run_separated(fault, delay, timeout=timeout, port=p, **kw) for p in ports]))


def _fmt(v: list[float | None]) -> str:
    nums = [x for x in v if x is not None]
    held = len(v) - len(nums)
    s = f"{min(nums):.1f} / {statistics.median(nums):.1f} / {max(nums):.1f}" if nums else "-"
    return s + (f" (HELD {held}/{len(v)})" if held else "")


def _rng(v: list[int]) -> str:
    return str(v[0]) if len(set(v)) == 1 else f"{min(v)}-{max(v)}"


def render(groups: list[tuple[str, str, str, list[RunResult]]], delay: float, probe: dict, elapsed: float) -> str:
    L = [f"# 실제 A2A 시험 — 단일 vs 분리 (a2a-sdk 1.3.0, 127.0.0.1, 복원 검사 {delay:g}초 실시간)", "",
         f"실행: `PYTHONPATH=src .../envs/lg_cns/bin/python -m server_guard.a2a_real` · 조건당 3회 · 총 {elapsed:.0f}초. "
         f"에이전트 폴링 주기 {TICK}s, 장애 주입은 시작 후 {FAULT_AT:g}s(검사 중), 서비스 중단 {OUTAGE:g}s. "
         "초는 모두 실제 시간(min / median / max).", "",
         "| 장애 조건 | 구성 | 저장소·변형 | 삭제 허용까지 초 (min/med/max) | 복원 검사 시작 수 | A2A RPC 송신 수 | 서비스 수신 POST | 결과 | 안전 불변식 |",
         "|---|---|---|---|---|---|---|---|---|"]
    for arch, fault, variant, rs in groups:
        rpc = _rng([r.rpc_sent for r in rs]) if rs[0].rpc_sent is not None else "-"
        post = _rng([r.posts_received for r in rs]) if rs[0].posts_received is not None else "-"
        fin = "/".join(sorted({r.final for r in rs}))
        safe = f"{sum(r.safety_ok for r in rs)}/{len(rs)} 통과"
        L.append(f"| {fault} | {arch} | {variant} | {_fmt([r.seconds for r in rs])} | {_rng([r.checks_started for r in rs])} "
                 f"| {rpc} | {post} | {fin} | {safe} |")
    L += ["", "열 설명: 복원 검사 시작 수 = 서비스 로그의 check_started(separated) / FakeCloud 작업 수(single). "
          "A2A RPC 송신 수 = 에이전트가 시도한 get_task+send_message(실패 포함), 서비스 수신 POST 는 서비스가 실제로 받은 수.", ""]
    L += ["## 관측된 세부", ""]
    for arch, fault, variant, rs in groups:
        if arch != "separated":
            continue
        errs: collections.Counter = collections.Counter()
        for r in rs:
            errs.update(r.error_types)
        L.append(f"- {fault} / {variant}: 제출(send_message) 수 {_rng([r.submits for r in rs])}, "
                 f"TaskNotFound 관측(최초 조회 1회 포함) {_rng([r.task_not_found for r in rs])}회, 보류 틱 {_rng([r.held_ticks for r in rs])}, "
                 f"에이전트가 본 연결 오류 종류 {dict(errs) or '없음'}")
    L += ["", "## SDK 프로브", ""]
    for k, v in probe.items():
        L.append(f"- {k}: {v}")
    L += ["", "## 한계 (이 결과가 말하지 않는 것)", "",
          "- 로컬호스트·한 대의 머신·한 사용자. 네트워크 지연·패킷 손실·TLS는 없다. 복원 검사 지연은 실제 6초로 줄였다(실서비스는 분 단위).",
          "- 복원 검사 자체는 FakeCloud(메모리 모의)다. 서비스 재시작 시 서비스 프로세스 안의 모의 검사도 함께 사라진다 — "
          "실제 클라우드의 복원 작업이 서비스와 별개로 살아남는 경우는 시험하지 않았다(그 경우 재시작 후 이어받기가 더 쉽다).",
          "- single 의 agent_restart 는 '에이전트 객체(작업 표) 폐기'로 모사했고 FakeCloud 는 남겨 둔다(기존 모델과 같은 가정). 별도 에이전트 프로세스 kill 은 아님.",
          "- single 구성에는 서비스가 없어 service_down/service_restart 를 적용하지 않았다.",
          "- 인증(보안 스킴·토큰), 다중 에이전트 라우팅·에이전트 카드 탐색, 푸시 알림, 스트리밍(SSE), gRPC/REST 바인딩은 시험하지 않았다. JSON-RPC 폴링만.",
          "- 영속 저장소는 SDK DatabaseTaskStore 가 아니라 우리가 만든 JSON 파일 저장소다(lg_cns 에 sqlalchemy·aiosqlite 가 없어 SDK 것은 못 썼다 — 위 프로브 참조).",
          "- 하트비트·이어받기(file store + heartbeat resume)는 우리가 설계한 에이전트/서비스 규약이며 A2A 표준 기능이 아니다.",
          "- 세 번 반복은 동시 실행(서로 다른 포트·프로세스)이라 CPU 경합이 약간 있을 수 있다. 통계적 일반화는 불가.",
          "- 조건별 표본 3개: min/median/max 는 변동 범위 감을 주는 용도일 뿐이다."]
    return "\n".join(L) + "\n"


async def main_async(delay: float = 6.0, reps: int = 3, timeout: float = 25.0) -> str:
    t0 = time.monotonic()
    groups = []
    for arch, fault, kw in MATRIX:
        rs = await run_condition(arch, fault, kw, delay, reps, timeout)
        variant = kw.get("variant", kw.get("store", "inline"))
        groups.append((arch, fault, variant, rs))
        print(f"{arch:9s} {fault:15s} {variant:32s} {[r.seconds for r in rs]} checks={[r.checks_started for r in rs]}",
              flush=True)
    probe = await probe_sdk()
    text = render(groups, delay, probe, time.monotonic() - t0)
    out = Path("results")
    out.mkdir(exist_ok=True)
    (out / "a2a_real.md").write_text(text, encoding="utf-8")
    (out / "a2a_real.json").write_text(json.dumps(
        [{"arch": a, "fault": f, "variant": v, "runs": [r.__dict__ for r in rs]} for a, f, v, rs in groups] + [{"probe": probe}],
        ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return text


def main() -> None:
    print(asyncio.run(main_async()))


if __name__ == "__main__":
    main()
