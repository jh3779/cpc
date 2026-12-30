"""실제 AWS 복원 작업을 A2A 복원 검사 서비스가 수행하는 시험 — 작업 상태를 AWS 자체에서 도출한다.

실행(lg_cns 인터프리터, boto3 는 env 밖 디렉터리에서 PYTHONPATH 로 얹는다 — env 는 수정하지 않는다):
  AWS_PROFILE=lgcns-guard PYTHONPATH=src:<boto3 디렉터리> /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python \
      -m server_guard.a2a_aws [--conds baseline,restart_poll,...] [--reps 3] [--workroot DIR]
서비스 단독(내부용): python -m server_guard.a2a_aws --serve --port P --state-dir D --mode aws_poll|aws_resubmit|memory  ← 직접 실행하지 않는다(부모가 확인·정책 검사 뒤 띄울 때만 시작, 직접 실행은 AWS 호출 전에 거부)

실제 부작용(AWS 계정)이 있다. 지키는 규칙(코드로 강제):
  - 복원 원본은 기존 스냅샷 SNAPSHOT 하나뿐(스냅샷 생성 호출 없음). 임시 볼륨은 항상 태그 env=test, purpose=restore-check,
    cleanup-request-id=<작업 ID> 세 개만 달고 만든다(허용 태그 키 3종 밖은 AssertionError).
  - 사용하는 EC2 호출: describe_snapshots/describe_volumes(읽기), create_volume(위 태그), delete_volume(purpose=restore-check 볼륨만).
  - 시험 전체 임시 볼륨 상한 30개, 실행 1회당 상한 3개. 마지막에 **이번 실행이 만든(cleanup-request-id 가 이번 실행의 작업 ID 인) restore-check 볼륨만** 지우고 그 볼륨이 0개인지 확인한다(SWEEP). 다른 실행의 restore-check 볼륨은 지우지 않고 ID만 알린다.
  - AccessDenied/UnauthorizedOperation 이 나오면 우회하지 않고 시험을 멈추고 오류 코드를 보고한다.
  - 자격증명·계정 번호는 읽거나 쓰지 않는다(오류 문구의 12자리 숫자는 mask 로 가린다).

작업 상태의 원천(서비스 모드)
  aws_poll     : 서비스는 작업에 대해 무상태. A2A get_task 가 저장소에 없으면 AWS 에서 태그 cleanup-request-id=<작업 ID> 로 볼륨을 찾아
                 상태를 만들어 돌려준다(creating=WORKING, available=SUCCEEDED 후 삭제, deleting/deleted=SUCCEEDED, error=FAILED). 에이전트는 계속 폴링만 한다.
  aws_resubmit : 저장소 보강 없음(SDK 기본 메모리 저장소). 재시작 뒤 에이전트가 TaskNotFound 를 받아 재제출하면, 실행기가 태그로 기존 볼륨을 찾아 이어받는다.
  memory       : 대조군. 작업 상태는 서비스 메모리에만 있다(a2a_real 의 메모리 저장소와 같다). 재시작하면 새 볼륨을 또 만든다.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import statistics
import string
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from starlette.applications import Starlette

from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_message
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.tasks.task_store import TaskStore
from a2a.types.a2a_pb2 import ListTasksRequest, ListTasksResponse, Role, Task, TaskState, TaskStatus

from .a2a_common import fmt
from .a2a_extra import A2AAgentSideX, GuardMiddleware, ServiceProcX
from .a2a_real import (
    FAULT_AT, OUTAGE, TICK, Counters, RemoteBackedCloud, SafetyViolation, approval_for, decide_delete, free_ports, read_events,
    SRC_DIR,
)
from .a2a_service import RestoreCheckExecutor, SnapshotTaskIdBuilder, WallClock, log_event, build_card, build_world, task_id_for
from .a2a_sweep import DENIED_CODES, error_code, sweep
from .aws_session import (ENV_ALLOW_A2A, mark_verified_parent, region_az, require_a2a_approval, require_change_confirmation, require_verified_parent,
                          resolve_region, session_from_env)
from .backup import BackupVerifier
from .backup_lock import LOCK_DAYS
from .gate import Verdict
from .model import Snapshot, SnapshotLock
from .stop_proof import stop_proof_tags

REGION = resolve_region()                    # 환경 변수 SERVER_GUARD_REGION > 기본 리전(aws_session.DEFAULT_REGION)
AZ = region_az(REGION)
_DEFAULT_SNAPSHOT = "snap-0622dead3118a79dd"  # 서울 계정에서 쓰던 복원 원본(1 GiB, env=test). 다른 계정·리전이면 SERVER_GUARD_SNAPSHOT_ID로 바꾼다
SNAPSHOT = os.environ.get("SERVER_GUARD_SNAPSHOT_ID", _DEFAULT_SNAPSHOT)
if not re.fullmatch(r"snap-[0-9a-f]{8,17}", SNAPSHOT):
    raise SystemExit("SERVER_GUARD_SNAPSHOT_ID 형식이 올바르지 않다")           # 이 값은 작업 ID·감사 기록에 들어가므로 형식을 고정한다
ALLOWED_TAG_KEYS = frozenset({"env", "purpose", "cleanup-request-id"})
TOTAL_VOLUME_CAP = 30
PER_RUN_CAP = 3
SERVICE_POLL = 0.5
OBSERVE_INTERVAL = 0.25
SUBPROCESS_SESSIONS_SUPPORTED = False             # 하위 서비스 프로세스(`--serve`)는 stdin이 없어 MFA 코드를 입력받을 수 없어 세션을 만들지 못한다(정경님 리뷰 #50). 임시 자격증명을 환경 변수·인자로 넘기지 않기로 했으므로, 서비스를 부모 프로세스 안으로 옮기는 구조 변경 전에는 A2A AWS 시험을 실행하지 않는다(후속)
OWNED_REQUEST_IDS: set[str] = set()                 # 이번 프로세스가 만든 작업 ID(`cleanup-request-id` 태그 값) — 마지막 정리는 이 ID의 볼륨만 지운다(자동 리뷰 #50)
OK_STATES = ("available", "deleting", "deleted")      # 복원이 available 에 도달한 뒤의 상태들(삭제는 우리 서비스만, available 이후에만 한다)


def mask(text: Any) -> str:
    return re.sub(r"\d{12}", "<ACCT>", str(text))


class AwsDenied(RuntimeError):
    """허용 밖 호출 거부 — 우회하지 않고 시험을 멈춘다."""

    def __init__(self, code: str, op: str) -> None:
        super().__init__(f"{code} on {op}")
        self.code, self.op = code, op



# ================================================================= 순수 로직(시험 대상)
def make_key(run_id: str) -> str:
    return f"{SNAPSHOT}_{run_id}"


def parse_key(key: str) -> tuple[str, str]:
    """'snap-…_<run>' → (스냅샷 ID, run). 승인된 스냅샷 하나만 허용한다."""
    m = re.fullmatch(r"(snap-[0-9a-f]{8,17})_([a-z0-9]{1,16})", key)
    if not m or m.group(1) != SNAPSHOT:
        raise ValueError(f"허용되지 않은 복원 원본/작업 키: {key!r}")
    return m.group(1), m.group(2)


def request_tags(req_id: str) -> list[dict[str, str]]:
    tags = [{"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"},
            {"Key": "cleanup-request-id", "Value": req_id}]
    assert {t["Key"] for t in tags} <= ALLOWED_TAG_KEYS
    return tags


@dataclass(frozen=True)
class JobState:
    status: str            # NONE | RUNNING | SUCCEEDED | FAILED
    volume_id: str | None
    vol_state: str | None
    reason: str = ""


def derive_job_state(volumes: list[dict]) -> JobState:
    """태그로 찾은 볼륨들 → 작업 상태. 상태는 AWS 가 가진 것뿐(서비스 메모리 아님).
    available/deleting/deleted = 복원이 available 에 도달했다(SUCCEEDED) · creating/in-use = 진행 중 · error = 실패 · 없음 = NONE."""
    if not volumes:
        return JobState("NONE", None, None)
    ok = [v for v in volumes if v["State"] in OK_STATES]
    if ok:
        pick = sorted(ok, key=lambda v: (v["State"] != "available", v["VolumeId"]))[0]
        return JobState("SUCCEEDED", pick["VolumeId"], pick["State"])
    running = [v for v in volumes if v["State"] in ("creating", "in-use")]
    if running:
        return JobState("RUNNING", running[0]["VolumeId"], running[0]["State"])
    err = [v for v in volumes if v["State"] == "error"]
    if err:
        return JobState("FAILED", err[0]["VolumeId"], "error", "volume_error")
    return JobState("FAILED", volumes[0]["VolumeId"], volumes[0]["State"], f"unknown_state:{volumes[0]['State']}")


def check_allow_safe(events: list[dict], observed: list[tuple[float, str, str]], allow_ts: float) -> dict:
    """ALLOW 시점 이전에 복원이 실제로 available 에 도달했는지 에이전트와 무관한 두 증거로 대조한다.
    (1) 서비스 이벤트 로그: aws 쪽 상태가 OK_STATES 이고 status=SUCCEEDED 인 check_done/recovered_done 의 ts <= allow_ts
    (2) 관측 스레드(별도 boto3 클라이언트가 태그로 AWS 를 직접 폴링, 0.25초 간격): OK_STATES 상태가 allow_ts 이전에 관측됨
    둘 다 있어야 통과한다(하나라도 없으면 SafetyViolation)."""
    svc = [e for e in events if e.get("ev") in ("check_done", "recovered_done") and e.get("status") == "SUCCEEDED"
           and e.get("aws_state") in OK_STATES and e["ts"] <= allow_ts]
    obs = [o for o in observed if o[2] in OK_STATES and o[0] <= allow_ts]
    if not svc:
        raise SafetyViolation("ALLOW 가 나왔지만 그 이전에 AWS 상태가 available 로 확인된 SUCCEEDED 기록이 서비스 로그에 없다")
    if not obs:
        raise SafetyViolation("ALLOW 가 나왔지만 독립 관측(AWS 태그 조회)에서 available 이후 상태를 ALLOW 이전에 본 적이 없다")
    return {"service_evidence_ts": min(e["ts"] for e in svc), "observer_first_ok_ts": min(o[0] for o in obs)}


# ================================================================= AWS 조작(주입된 ec2 클라이언트 — 시험은 가짜 클라이언트로)
class AwsOps:
    def __init__(self, ec2: Any) -> None:
        self.ec2 = ec2

    def find(self, req_id: str) -> list[dict]:
        r = self.ec2.describe_volumes(Filters=[{"Name": "tag:cleanup-request-id", "Values": [req_id]},
                                               {"Name": "tag:purpose", "Values": ["restore-check"]}])
        return list(r["Volumes"])

    def describe_id(self, volume_id: str) -> dict | None:
        try:
            vols = self.ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"]
        except Exception as e:  # noqa: BLE001
            if error_code(e) in ("InvalidVolume.NotFound",):
                return None
            raise
        return vols[0] if vols else None

    def create(self, req_id: str, snapshot_id: str = SNAPSHOT) -> str:
        if snapshot_id != SNAPSHOT:
            raise ValueError("승인된 스냅샷만 복원할 수 있다")
        r = self.ec2.create_volume(SnapshotId=snapshot_id, AvailabilityZone=AZ, Size=1,
                                   TagSpecifications=[{"ResourceType": "volume", "Tags": request_tags(req_id)}])
        return r["VolumeId"]

    def delete(self, volume_id: str) -> None:
        self.ec2.delete_volume(VolumeId=volume_id)


def synth_task(task_id: str, state: int, text: str) -> Task:
    ctx = "ctx-" + task_id.removeprefix("restore-")
    st = TaskStatus(state=state, message=new_text_message(text=text, role=Role.ROLE_AGENT, context_id=ctx, task_id=task_id))
    st.timestamp.GetCurrentTime()
    return Task(id=task_id, context_id=ctx, status=st)


class AwsBackedTaskStore(TaskStore):
    """SDK 메모리 저장소 + 폴백: 저장소에 없는 restore-* 작업은 AWS 태그 조회로 상태를 만들어 돌려준다(저장하지 않는다 — 매번 AWS 가 원천)."""

    def __init__(self, ops: AwsOps, state_dir: Path) -> None:
        self.inner, self.ops, self.state_dir = InMemoryTaskStore(), ops, state_dir

    async def save(self, task: Task, context: ServerCallContext) -> None:
        await self.inner.save(task, context)

    async def get(self, task_id: str, context: ServerCallContext) -> Task | None:
        t = await self.inner.get(task_id, context)
        if t is not None or not task_id.startswith("restore-"):
            return t
        try:
            vols = await asyncio.to_thread(self.ops.find, task_id)
        except Exception as e:  # noqa: BLE001
            log_event(self.state_dir, ev="aws_error", where="store.get", code=error_code(e), msg=mask(e)[:200])
            if error_code(e) in DENIED_CODES:
                log_event(self.state_dir, ev="aws_denied", code=error_code(e), op="describe_volumes")
            raise
        st = derive_job_state(vols)
        if st.status == "NONE":
            return None
        if st.status == "RUNNING":
            return synth_task(task_id, TaskState.TASK_STATE_WORKING, "WORKING")
        if st.status == "SUCCEEDED":
            if st.vol_state == "available":                 # 성공 확인 → 임시 볼륨 삭제(조회가 부수효과를 가진다: 시험용 설계)
                await asyncio.to_thread(_delete_logged, self.ops, self.state_dir, st.volume_id, "store.get")
            log_event(self.state_dir, ev="recovered_done", status="SUCCEEDED", aws_state=st.vol_state, volume=st.volume_id,
                 level="shallow")
            return synth_task(task_id, TaskState.TASK_STATE_COMPLETED,
                              json.dumps({"status": "SUCCEEDED", "level": "shallow", "reason": ""}))
        log_event(self.state_dir, ev="recovered_done", status="FAILED", aws_state=st.vol_state, volume=st.volume_id)
        return synth_task(task_id, TaskState.TASK_STATE_FAILED,
                          json.dumps({"status": "FAILED", "level": "shallow", "reason": st.reason}))

    async def list(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        return await self.inner.list(params, context)

    async def delete(self, task_id: str, context: ServerCallContext) -> None:
        await self.inner.delete(task_id, context)


def _delete_logged(ops: AwsOps, state_dir: Path, volume_id: str, where: str) -> None:
    try:
        ops.delete(volume_id)
        log_event(state_dir, ev="delete_volume", volume=volume_id, where=where)
    except Exception as e:  # noqa: BLE001
        code = error_code(e)
        log_event(state_dir, ev="delete_error", volume=volume_id, code=code, msg=mask(e)[:200])
        if code in DENIED_CODES:
            log_event(state_dir, ev="aws_denied", code=code, op="delete_volume")
        elif code != "InvalidVolume.NotFound":
            raise


class AwsRestoreExecutor(RestoreCheckExecutor):
    """A2A 작업 실행기 — 실제 AWS 에서 임시 볼륨을 만들고 available 이 될 때까지 기다린 뒤 지운다."""

    def __init__(self, ops: AwsOps, state_dir: Path, mode: str, max_create: int = PER_RUN_CAP) -> None:
        super().__init__(None, state_dir)  # type: ignore[arg-type]
        self.ops, self.mode, self.max_create = ops, mode, max_create
        self.running: set[str] = set()        # 이 프로세스에서 진행 중이거나 끝낸 키(동시 중복 제출 방지용 — 작업 상태의 원천이 아니다)

    def _creates_so_far(self) -> int:
        return sum(1 for e in read_events(self.state_dir) if e["ev"] == "create_attempt")

    async def _create(self, req_id: str) -> str | None:
        if self._creates_so_far() >= self.max_create:
            log_event(self.state_dir, ev="create_refused", reason="per_run_cap")
            return None
        log_event(self.state_dir, ev="create_attempt", req=req_id)      # 호출 전에 기록(kill 직전 호출도 상한에 센다)
        vid = await asyncio.to_thread(self.ops.create, req_id)
        log_event(self.state_dir, ev="create_volume", volume=vid, req=req_id)
        return vid

    async def execute(self, context, event_queue) -> None:
        key = context.get_user_input().strip()
        parse_key(key)
        req_id = context.task_id
        if key in self.running:
            log_event(self.state_dir, ev="dup_submit_ignored", snapshot=key)
            return
        self.running.add(key)
        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(context.message))
        await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
        try:
            rc = await (self._run_memory(req_id, context, event_queue) if self.mode == "memory"
                        else self._run_aws(req_id, context, event_queue))
        except Exception as e:  # noqa: BLE001
            code = error_code(e)
            log_event(self.state_dir, ev="aws_error", where="executor", code=code, msg=mask(e)[:200])
            if code in DENIED_CODES:
                log_event(self.state_dir, ev="aws_denied", code=code, op="executor")
            rc = ("FAILED", None, f"error:{code}")
        status, aws_state, reason = rc
        log_event(self.state_dir, ev="check_done", snapshot=key, status=status, aws_state=aws_state, reason=reason, level="shallow")
        payload = json.dumps({"status": status, "level": "shallow", "reason": reason})
        state = TaskState.TASK_STATE_COMPLETED if status == "SUCCEEDED" else TaskState.TASK_STATE_FAILED
        await event_queue.enqueue_event(self._status(context, state, payload))

    async def _run_aws(self, req_id, context, event_queue):
        vols = await asyncio.to_thread(self.ops.find, req_id)
        st = derive_job_state(vols)
        vid = st.volume_id
        if st.status == "NONE":
            vid = await self._create(req_id)
            if vid is None:
                return ("FAILED", None, "per_run_cap")
            log_event(self.state_dir, ev="check_started", volume=vid, attach=False)
            t0 = time.monotonic()
            for i in range(40):                              # 태그 조회의 결과 일관성(방금 만든 볼륨이 태그로 보이기까지) 측정
                ids = {v["VolumeId"] for v in await asyncio.to_thread(self.ops.find, req_id)}
                if vid in ids:
                    log_event(self.state_dir, ev="tag_visibility", volume=vid, polls=i + 1, lag_s=round(time.monotonic() - t0, 3))
                    break
                await asyncio.sleep(0.25)
            else:
                log_event(self.state_dir, ev="tag_visibility", volume=vid, polls=40, lag_s=None)
        else:
            log_event(self.state_dir, ev="check_started", volume=vid, attach=True, aws_state=st.vol_state)   # 이어받기(새 볼륨 없음)
        last_hb = time.monotonic()
        while True:
            vols = await asyncio.to_thread(self.ops.find, req_id)
            if vid not in {v["VolumeId"] for v in vols}:
                log_event(self.state_dir, ev="tag_miss", volume=vid)
            st = derive_job_state(vols)
            if st.status not in ("RUNNING", "NONE"):          # NONE = 태그 조회에 아직 안 보임(결과 일관성) → 계속 기다린다
                break
            if time.monotonic() - last_hb >= 1.0:
                last_hb = time.monotonic()
                await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
            await asyncio.sleep(SERVICE_POLL)
        if st.status == "SUCCEEDED":
            log_event(self.state_dir, ev="volume_available", volume=st.volume_id, aws_state=st.vol_state)
            if st.vol_state == "available":
                await asyncio.to_thread(_delete_logged, self.ops, self.state_dir, st.volume_id, "executor")
            return ("SUCCEEDED", st.vol_state, "")
        return ("FAILED", st.vol_state, st.reason)

    async def _run_memory(self, req_id, context, event_queue):
        vid = await self._create(req_id)                     # 상태는 이 프로세스 메모리(self.running)뿐 — AWS 태그 조회를 하지 않는다
        if vid is None:
            return ("FAILED", None, "per_run_cap")
        log_event(self.state_dir, ev="check_started", volume=vid, attach=False)
        last_hb = time.monotonic()
        while True:
            v = await asyncio.to_thread(self.ops.describe_id, vid)
            state = v["State"] if v else "missing"
            if state in ("available", "error", "missing"):
                break
            if time.monotonic() - last_hb >= 1.0:
                last_hb = time.monotonic()
                await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
            await asyncio.sleep(SERVICE_POLL)
        if state == "available":
            log_event(self.state_dir, ev="volume_available", volume=vid, aws_state=state)
            await asyncio.to_thread(_delete_logged, self.ops, self.state_dir, vid, "executor")
            return ("SUCCEEDED", state, "")
        return ("FAILED", state, f"volume_{state}")


_AWS_SESSION: list = []


def _aws_session():
    """프로세스당 한 번만 만든다(MFA 코드를 한 번만 묻기 위해). 리전·역할·MFA는 SERVER_GUARD_* 설정(aws_session.py 머리글)."""
    require_a2a_approval()                                    # A2A는 L2와 별도 승인이 필요하다(DEC-006) — 세션·MFA보다 먼저
    if not _AWS_SESSION:
        aws = session_from_env(region=REGION)
        aws.require_valid()
        _AWS_SESSION.append(aws.session)
    return _AWS_SESSION[0]


def build_app_aws(port: int, state_dir: Path, mode: str, max_create: int = PER_RUN_CAP):
    import boto3
    from botocore.config import Config
    ec2 = _aws_session().client("ec2", config=Config(connect_timeout=5, read_timeout=15,
                                                      retries={"max_attempts": 2}))
    ops = AwsOps(ec2)
    store: TaskStore = AwsBackedTaskStore(ops, state_dir) if mode == "aws_poll" else InMemoryTaskStore()
    card = build_card(port)
    handler = DefaultRequestHandlerV2(agent_executor=AwsRestoreExecutor(ops, state_dir, mode, max_create),
                                      task_store=store, agent_card=card, request_context_builder=SnapshotTaskIdBuilder())
    routes = create_agent_card_routes(card) + create_jsonrpc_routes(handler, rpc_url="/")

    @asynccontextmanager
    async def lifespan(_app):
        yield
        await handler.aclose()

    return GuardMiddleware(Starlette(routes=routes, lifespan=lifespan), state_dir, 0.0, None)


def serve_main(argv: list[str]) -> None:
    require_verified_parent()                                   # 직접 실행 금지: 확인·정책 검사를 마친 부모가 띄운 경우만(인자 해석·세션·AWS 호출보다 먼저)
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--mode", choices=("aws_poll", "aws_resubmit", "memory"), required=True)
    ap.add_argument("--max-create", type=int, default=PER_RUN_CAP)
    a = ap.parse_args(argv)
    import uvicorn
    sd = Path(a.state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    uvicorn.run(build_app_aws(a.port, sd, a.mode, a.max_create), host="127.0.0.1", port=a.port, log_level="warning")


class AwsServiceProc(ServiceProcX):
    def __init__(self, port: int, state_dir: Path, mode: str) -> None:
        super().__init__(port, state_dir, "memory", 0.0)
        self.mode = mode

    def start(self) -> None:
        import subprocess
        env = {**os.environ}
        env["PYTHONPATH"] = os.pathsep.join([SRC_DIR] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
                                                         if p and p != SRC_DIR])
        cmd = [sys.executable, "-m", "server_guard.a2a_aws", "--serve", "--port", str(self.port), "--state-dir",
               str(self.state_dir), "--mode", self.mode, "--max-create", str(PER_RUN_CAP)]
        log = open(self.state_dir / "service.log", "ab")
        self.proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL)


# ================================================================= 독립 관측자(에이전트·서비스와 무관하게 AWS 를 직접 본다)
class Observer(threading.Thread):
    def __init__(self, ec2: Any, req_id: str, interval: float = OBSERVE_INTERVAL) -> None:
        super().__init__(daemon=True)
        self.ops, self.req_id, self.interval = AwsOps(ec2), req_id, interval
        self.records: list[tuple[float, str, str]] = []       # (ts, volume_id, state)
        self.create_times: dict[str, float] = {}
        self.stop_evt = threading.Event()
        self.error: str | None = None

    def run(self) -> None:
        while not self.stop_evt.is_set():
            try:
                vols = self.ops.find(self.req_id)
                ts = time.time()
                for v in vols:
                    self.records.append((ts, v["VolumeId"], v["State"]))
                    self.create_times.setdefault(v["VolumeId"], v["CreateTime"].timestamp())
            except Exception as e:  # noqa: BLE001
                self.error = error_code(e)
                if self.error in DENIED_CODES:
                    return
            self.stop_evt.wait(self.interval)

    def stop(self) -> None:
        self.stop_evt.set()
        self.join(timeout=5)

    def volume_ids(self) -> set[str]:
        return {r[1] for r in self.records}

    def latest_state(self) -> str | None:
        return self.records[-1][2] if self.records else None

    def first_ts(self, states: tuple[str, ...]) -> float | None:
        c = [r[0] for r in self.records if r[2] in states]
        return min(c) if c else None


# ================================================================= 에이전트 세계(게이트 판정용 — 인스턴스·볼륨은 모의, 복원 검사만 실제 AWS)
class KeyedSnapshotCloud:
    """FakeCloud(인스턴스·볼륨 모의)에 '이 삭제 요청의 복원 원본 스냅샷(실제 스냅샷 ID + 요청 키)'을 얹는다."""

    def __init__(self, fake: Any, vid: str, key: str, created_at: datetime) -> None:
        self._fake, self._vid, self._key, self._created = fake, vid, key, created_at

    def list_snapshots(self, volume_id: str | None = None):
        if volume_id not in (None, self._vid):
            return []
        server = self._fake.get(self._fake.get(self._vid).attached_to)               # 모의 서버는 멈춰 있고 이 원본은 그 뒤의 백업으로 본다(D-099)
        return [Snapshot(id=self._key, tags={"env": "test", **stop_proof_tags(server)}, created_at=self._created,
                         volume_id=self._vid, state="completed")]

    def snapshot_lock(self, snapshot_id: str) -> SnapshotLock:
        """이 실험은 복원 검사만 실제로 하고 아무것도 지우지 않는다. 실제 스냅샷을 14일 잠그지 않고, 잠긴 것으로 답한다."""
        return SnapshotLock("governance", self._created + timedelta(days=LOCK_DAYS))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fake, name)


# ================================================================= 결과
@dataclass
class AwsRun:
    cond: str
    rep: int
    run_id: str
    fault: str
    mode: str
    seconds: float | None
    final: str
    volumes_created: int              # 이 작업의 임시 볼륨 수 = (서비스 create_volume 로그 ∪ 관측자가 본 볼륨 ID)
    svc_creates: int
    observed_volumes: int
    rpc_sent: int
    http_sent: int
    posts_received: int
    submits: int
    task_not_found: int
    restore_s_service: float | None   # 서비스 로그: create_attempt → volume_available (0.5초 해상도)
    restore_s_observer: float | None  # 관측자: AWS CreateTime → 처음 available(또는 이후 상태 deleting) 관측 (0.5초 해상도 + 시계 오차, 상한)
    allow_after_available_s: float | None   # ALLOW 시각 - 관측자가 처음 OK 상태를 본 시각
    state_at_fault: str | None
    fault_midcheck: bool | None
    attach_events: int
    tag_visibility: list = field(default_factory=list)
    tag_miss: int = 0
    orphans_cleaned: int = 0
    safety_ok: bool = True
    safety_note: str = ""
    errors: dict = field(default_factory=dict)
    aws_denied: str | None = None


CONDS: dict[str, dict] = {
    "baseline":       dict(fault="none", mode="aws_poll", label="무장애 · AWS 기반 서비스(aws_poll)"),
    "restart_poll":   dict(fault="service_restart", mode="aws_poll", label="서비스 kill -9 · AWS 기반, 에이전트는 폴링만"),
    "restart_resub":  dict(fault="service_restart", mode="aws_resubmit", label="서비스 kill -9 · AWS 기반, 에이전트 재제출"),
    "restart_memory": dict(fault="service_restart", mode="memory", label="서비스 kill -9 · 상태는 서비스 메모리뿐(대조군)"),
    "agent_restart":  dict(fault="agent_restart", mode="aws_poll", label="에이전트 객체 폐기 · AWS 기반 서비스"),
}
DEFAULT_CONDS = ["baseline", "restart_poll", "restart_resub", "restart_memory", "agent_restart"]


def _first(events: list[dict], ev: str, **kw) -> dict | None:
    for e in events:
        if e["ev"] == ev and all(e.get(k) == v for k, v in kw.items()):
            return e
    return None


async def run_aws_once(cond: str, rep: int, ec2: Any, snap_created: datetime, workroot: Path | None, timeout: float = 90.0) -> AwsRun:
    spec = CONDS[cond]
    fault, mode = spec["fault"], spec["mode"]
    run_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    key = make_key(run_id)
    req_id = task_id_for(key)
    OWNED_REQUEST_IDS.add(req_id)                      # 볼륨을 만들기 **전에** 이번 실행의 작업 ID로 기록한다(마지막 정리 범위)
    workdir = Path(tempfile.mkdtemp(prefix="a2a_aws_", dir=str(workroot) if workroot else None))
    port = free_ports(1)[0]
    svc = AwsServiceProc(port, workdir, mode)
    counters = Counters()
    side_ref: list[A2AAgentSideX] = []
    obs = Observer(ec2, req_id)
    t_fault: float | None = None
    state_at_fault: str | None = None
    final, seconds, safety_note, safety_ok, flags = "HELD(timeout)", None, "", True, {}
    ops = AwsOps(ec2)
    watcher: asyncio.Task | None = None
    fs: dict[str, Any] = {"injected": False, "restore_at": None, "agent_fault": False}
    try:
        svc.start()
        await svc.wait_ready()
        clock = WallClock()
        fake, vid, iid, _sid = build_world(clock, 0.0)
        world = KeyedSnapshotCloud(fake, vid, key, snap_created)
        approval = approval_for(fake, iid, clock)
        side_ref.append(A2AAgentSideX(svc.url, counters, False, None))
        port_obj = RemoteBackedCloud(world, side_ref)
        verifier = BackupVerifier(port_obj, clock.now)
        obs.start()
        t0 = time.monotonic()

        async def fault_watcher() -> None:
            """AWS 에 임시 볼륨이 creating 으로 보이는 순간(검사 중) 바로 장애를 주입한다 — 못 보면 FAULT_AT+6 초에 어쨌든 주입."""
            nonlocal state_at_fault, t_fault
            deadline = time.monotonic() + FAULT_AT + 6.0
            while time.monotonic() < deadline and obs.latest_state() != "creating":
                await asyncio.sleep(0.03)
            state_at_fault, t_fault = obs.latest_state(), time.monotonic() - t0
            if fault == "agent_restart":
                fs["agent_fault"] = True
            else:
                svc.kill()
                fs["restore_at"] = time.monotonic() + OUTAGE
            fs["injected"] = True

        watcher = asyncio.create_task(fault_watcher()) if fault != "none" else None
        while True:
            el = time.monotonic() - t0
            if fs["agent_fault"]:
                fs["agent_fault"] = False
                await side_ref[0].aclose()
                side_ref[0] = A2AAgentSideX(svc.url, counters, False, None)      # 새 에이전트: 메모리 비어 있음
                verifier = BackupVerifier(port_obj, clock.now)
            if fs["restore_at"] is not None and time.monotonic() >= fs["restore_at"]:
                fs["restore_at"] = None
                svc.start()
            snap = verifier.request(vid)
            await side_ref[0].refresh(snap)
            d = decide_delete(port_obj, verifier, approval, iid, clock, required_depth="shallow")   # 복원 볼륨의 상태만 본 얕은 검사다. 대상 서버·볼륨은 모의라 이 실험에서만 낮춘다
            if d.verdict is Verdict.ALLOW:
                allow_ts = time.time()
                seconds, final = round(el, 2), "ALLOW"
                await asyncio.sleep(0)
                try:
                    flags = check_allow_safe(read_events(workdir), list(obs.records), allow_ts)
                    flags["allow_ts"] = allow_ts
                except SafetyViolation as e:
                    safety_ok, safety_note = False, str(e)
                break
            if el > timeout:
                break
            await asyncio.sleep(TICK)
        if fault != "none" and not fs["injected"]:
            safety_note += " (장애 주입 전에 끝남)"
    finally:
        if watcher is not None:
            watcher.cancel()
        for s in side_ref:
            await s.aclose()
        svc.kill()
        obs.stop()
    events = read_events(workdir)
    denied = _first(events, "aws_denied")
    # 실행별 정리: 이 작업 태그의 남은 볼륨(대조군의 고아 볼륨 등)을 지운다 — 최종 SWEEP 이 마지막 보증
    cleaned = 0
    for _ in range(40):
        try:
            vols = [v for v in ops.find(req_id) if v["State"] in ("available", "error", "creating")]
        except Exception as e:  # noqa: BLE001
            if error_code(e) in DENIED_CODES:
                denied = denied or {"code": error_code(e)}
            break
        todo = [v for v in vols if v["State"] != "creating"]
        for v in todo:
            try:
                ops.delete(v["VolumeId"])
                cleaned += 1
            except Exception as e:  # noqa: BLE001
                if error_code(e) in DENIED_CODES:
                    denied = denied or {"code": error_code(e)}
                elif error_code(e) not in ("InvalidVolume.NotFound", "IncorrectState"):
                    raise
        if not [v for v in vols if v["State"] == "creating"]:
            break
        time.sleep(1.0)
    denied_code = denied.get("code") if isinstance(denied, dict) else None
    if denied_code is None and obs.error in DENIED_CODES:
        denied_code = obs.error
    svc_creates = sum(1 for e in events if e["ev"] == "create_volume")
    svc_ids = {e["volume"] for e in events if e["ev"] == "create_volume"}
    all_ids = svc_ids | obs.volume_ids()
    first_create = _first(events, "create_attempt")
    first_avail = _first(events, "volume_available")
    first_ok = obs.first_ts(OK_STATES)       # available 이 0.5초보다 짧으면 deleting 이 처음 관측된다(상한)
    first_vid = next(iter(sorted(obs.create_times, key=lambda v: obs.create_times[v])), None)
    r_obs = (first_ok - obs.create_times[first_vid]) if (first_ok and first_vid) else None
    return AwsRun(
        cond=cond, rep=rep, run_id=run_id, fault=fault, mode=mode, seconds=seconds, final=final,
        volumes_created=len(all_ids), svc_creates=svc_creates, observed_volumes=len(obs.volume_ids()),
        rpc_sent=counters.rpc, http_sent=counters.http, posts_received=sum(1 for e in events if e["ev"] == "http_post"),
        submits=counters.submits, task_not_found=counters.task_not_found,
        restore_s_service=round(first_avail["ts"] - first_create["ts"], 2) if first_create and first_avail else None,
        restore_s_observer=round(r_obs, 2) if r_obs is not None else None,
        allow_after_available_s=round(flags["allow_ts"] - flags["observer_first_ok_ts"], 2) if flags else None,
        state_at_fault=state_at_fault, fault_midcheck=(state_at_fault == "creating") if fault != "none" else None,
        attach_events=sum(1 for e in events if e["ev"] == "check_started" and e.get("attach")),
        tag_visibility=[{k: e.get(k) for k in ("polls", "lag_s")} for e in events if e["ev"] == "tag_visibility"],
        tag_miss=sum(1 for e in events if e["ev"] == "tag_miss"), orphans_cleaned=cleaned, safety_ok=safety_ok,
        safety_note=safety_note.strip(), errors={k: v for k, v in dict(counters.errors).items()},
        aws_denied=denied_code,
    )


# ================================================================= 렌더링
def _rng(v: list) -> str:
    v = [x for x in v if x is not None]
    if not v:
        return "-"
    return str(v[0]) if len(set(v)) == 1 else f"{min(v)}-{max(v)}"


def render(groups: dict[str, list[AwsRun]], meta: dict) -> str:
    L = [f"# 실제 AWS 복원 작업 + A2A 서비스 시험 (a2a-sdk 1.3.0, 127.0.0.1, 리전 {REGION})", "",
         f"실행 {meta.get('prior_batch_meta', {}).get('started', meta['started'])}(UTC) 첫 배치" + (f" + {meta['started']}(UTC) 재실행 배치(조건 {sorted(meta['superseded'])})" if meta.get('superseded') else "")
         + f" · 조건당 {meta['reps']}회, 순차 실행 · 실행 시간 합 {meta['elapsed'] + (meta.get('prior_batch_meta', {}).get('elapsed') or 0):.0f}초 · "
         f"임시 볼륨 총 {meta['volumes_total']}개 생성(스모크 시험 1개 포함, 상한 {TOTAL_VOLUME_CAP}). "
         f"복원 원본은 기존 스냅샷 1개(1 GiB, env=test)뿐이며 스냅샷은 만들지 않았다. 판정은 변경 없는 `evaluate_delete`. 초는 실제 시간(min / median / max).", "",
         "게이트가 보는 인스턴스·볼륨은 모의(FakeCloud)이고 **복원 검사만 실제 AWS**다(임시 볼륨을 스냅샷에서 만들어 `available` 까지 기다린 뒤 삭제). "
         "작업 상태는 AWS 의 태그 `cleanup-request-id=<A2A 작업 ID>` 로 도출한다.", "",
         "| 조건 | 장애 | 서비스 모드 | 삭제 허용까지 초 | 임시 볼륨 생성 수 | A2A RPC | send_message 제출 | TaskNotFound | 실제 복원 소요(초) | 결과 | 안전 불변식 |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for cond, rs in groups.items():
        spec = CONDS[cond]
        fin = "/".join(sorted({r.final for r in rs}))
        L.append(f"| {spec['label']} | {spec['fault']} | {spec['mode']} | {fmt([r.seconds for r in rs])} | {_rng([r.volumes_created for r in rs])} | "
                 f"{_rng([r.rpc_sent for r in rs])} | {_rng([r.submits for r in rs])} | {_rng([r.task_not_found for r in rs])} | "
                 f"{_rng([r.restore_s_observer for r in rs])} | {fin} | {sum(r.safety_ok for r in rs)}/{len(rs)} 통과 |")
    L += ["", "열 설명: 임시 볼륨 생성 수 = 서비스의 create_volume 로그 ∪ 독립 관측자가 태그로 본 볼륨 ID. A2A RPC = 에이전트가 시도한 get_task+send_message(실패 포함). "
          "실제 복원 소요 = 독립 관측자가 본 AWS CreateTime → 처음 `available`(또는 이후 상태) 관측까지(0.25초 폴링, 상한). 서비스가 재시작되는 조건에서도 AWS 쪽 값이라 유효하다(서비스 로그의 값은 실행별 상세에 따로 둔다).", "", "## 실행별 상세", "",
          "| 조건 | # | 초 | 볼륨 | 장애 시점 AWS 상태 | 이어받기(attach) | 복원 소요 서비스/관측자(초) | ALLOW−관측 available(초) | 태그 조회 지연(폴링 수/초) | tag_miss | 정리된 고아 볼륨 | 안전 |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for cond, rs in groups.items():
        for r in rs:
            tv = ", ".join(f"{t['polls']}/{t['lag_s']}" for t in r.tag_visibility) or "-"
            L.append(f"| {cond} | {r.rep} | {r.seconds} | {r.volumes_created} | {r.state_at_fault or '-'} | {r.attach_events} | "
                     f"{r.restore_s_service}/{r.restore_s_observer} | {r.allow_after_available_s} | {tv} | {r.tag_miss} | {r.orphans_cleaned} | "
                     f"{'통과' if r.safety_ok else '위반: ' + r.safety_note} |")
    if meta.get("superseded"):
        L += ["", "## 대체된 이전 배치 (버리지 않고 남긴다)", "",
              f"조건 {sorted(meta['superseded'])} 는 첫 배치(시작 {meta['prior_batch_meta']['started']} UTC)에서 이미 돌렸으나, 그 배치는 장애 주입이 관측자(0.5초 폴링)·에이전트 틱에 의존해 "
              "일부 실행이 주입 전에 끝났다(AWS 복원이 약 2초라 창이 짧다). 그래서 장애를 별도 감시 태스크(30ms 폴링)와 더 빠른 관측자(0.25초)로 즉시 주입하도록 고친 뒤 그 조건만 다시 돌렸다. 첫 배치 값:", "",
              "| 조건 | # | 초 | 볼륨 | 장애 시점 AWS 상태 | 비고 |", "|---|---|---|---|---|---|"]
        for c, runs in meta["superseded"].items():
            for r in runs:
                L.append(f"| {c} | {r['rep']} | {r['seconds']} | {r['volumes_created']} | {r['state_at_fault'] or '장애 주입 전에 끝남'} | {r['safety_note'] or ''} |")
    L += ["", "## 최종 정리(SWEEP)", ""] + ([f"- 첫 배치 종료 시 SWEEP: 남은 볼륨 {meta['prior_batch_meta']['sweep']['remaining']}개"] if meta.get("prior_batch_meta", {}).get("sweep") else []) + [f"- 삭제한 볼륨: {meta['sweep']['deleted'] or '없음(실행별 정리로 이미 삭제)'}",
          f"- `purpose=restore-check` 태그 볼륨 최종 개수: **{meta['sweep']['remaining']}**" + (f" — 남은 ID {meta['sweep']['remaining_ids']}" if meta['sweep']['remaining'] else "")
          + f" · 계정 전체 `describe_volumes` 개수 {meta['sweep'].get('account_total', '-')}(사용자 소유 볼륨 {meta['sweep'].get('other_ids') or '없음'} — 시험과 무관, 건드리지 않음)",
          f"- 이번 실행이 만들지 않은 `purpose=restore-check` 볼륨(건드리지 않음): {meta['sweep'].get('foreign_restore_check_ids') or '없음'}",
          f"- 삭제 거부 코드: {meta['sweep']['denied'] or '없음'}", "",
          f"- 시험 중 허용 밖 호출 거부: {meta.get('denied') or '없음'}", "",
          "## 한계 (이 결과가 말하지 않는 것)", "",
          "- 계정 1개·리전 1개·스냅샷 1개(1 GiB)·조건당 3회. 복원 소요(실제 초)는 이 크기·이 시각의 값이다. 큰 볼륨의 복원은 분~시간 단위일 수 있다.",
          "- 복원 검사는 **얕은 검증**이다: 스냅샷에서 볼륨이 `available` 이 되는 것까지(내용·체크섬 검증은 하지 않았다). 게이트의 인스턴스·볼륨은 모의다.",
          "- `deleting`/`deleted` 를 SUCCEEDED 로 읽는 것은 '삭제는 우리 서비스만, available 이후에만 한다'는 가정에 기댄다. 다른 주체가 삭제하면 오판할 수 있다.",
          "- aws_poll 의 get_task 폴백은 조회가 삭제라는 부수효과를 갖는 시험용 설계다(운영이라면 분리해야 한다).",
          "- 장애 주입은 감시 태스크가 AWS 에서 `creating` 을 본 직후(수십~수백 ms)다. **실제 복원이 약 2초라 4초 중단이 끝날 때쯤엔 AWS 작업이 이미 끝나 있다** — 재시작 서비스는 진행 중인 작업을 이어받는 것이 아니라 끝난 결과를 AWS 에서 읽는다(진행 중 작업 이어받기는 복원이 4초보다 길 때의 일이며 이 시험에서는 재현하지 못했다).",
          "- 안전 불변식의 독립 증거는 (1) 서비스 이벤트 로그 (2) 별도 boto3 클라이언트가 태그로 AWS 를 직접 폴링한 관측(0.25초 간격, `available`/`deleting`/`deleted` 중 하나를 ALLOW 이전에 봄)이다. 0.25초보다 짧은 `available` 창은 `deleting` 으로 간접 확인된다.",
          "- 키·계정 번호는 읽지도 기록하지도 않았다(오류 문구는 12자리 숫자를 가린 뒤 로그에 남겼다)."]
    return "\n".join(L) + "\n"


# ================================================================= 메인
async def main_async(conds: list[str], reps: int, workroot: Path | None, prior_volumes: int = 0) -> dict:
    import boto3
    from botocore.config import Config
    started = datetime.now(timezone.utc)
    t_start = time.monotonic()
    ec2 = _aws_session().client("ec2", config=Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 2}))
    groups: dict[str, list[AwsRun]] = {c: [] for c in conds}
    total, denied, aborted = prior_volumes, None, None
    sweep_res: dict = {"remaining": -1, "remaining_ids": [], "deleted": [], "denied": None}
    try:
        snaps = ec2.describe_snapshots(SnapshotIds=[SNAPSHOT])["Snapshots"]
        assert snaps and snaps[0]["State"] == "completed" and snaps[0]["VolumeSize"] == 1, "복원 원본 스냅샷 상태가 예상과 다르다"
        created = snaps[0]["StartTime"]
        if (datetime.now(timezone.utc) - created).total_seconds() > 23 * 3600:
            created = datetime.now(timezone.utc)         # 24h 신선도 게이트에 걸리지 않게(시험 대상은 복원 검사이지 신선도가 아니다)
        start_count = len(ec2.describe_volumes()["Volumes"])
        print(f"시작: describe_volumes {start_count}개", flush=True)
        for cond in conds:
            for rep in range(1, reps + 1):
                if total + PER_RUN_CAP > TOTAL_VOLUME_CAP:
                    aborted = f"볼륨 상한({TOTAL_VOLUME_CAP}) 임박 — {cond}#{rep} 부터 건너뜀"
                    break
                r = await run_aws_once(cond, rep, ec2, created, workroot)
                groups[cond].append(r)
                total += r.volumes_created
                print(f"{cond:15s} #{rep} {r.seconds}s final={r.final} vols={r.volumes_created} restore={r.restore_s_service}s "
                      f"obs={r.restore_s_observer}s rpc={r.rpc_sent} submits={r.submits} tnf={r.task_not_found} safe={r.safety_ok} "
                      f"fault_state={r.state_at_fault} orphans={r.orphans_cleaned} denied={r.aws_denied}", flush=True)
                if r.aws_denied:
                    denied = r.aws_denied
                    aborted = f"AWS 거부({denied}) — 우회하지 않고 중단"
                    break
            if aborted:
                break
    finally:
        sweep_res = sweep(ec2, request_ids=OWNED_REQUEST_IDS, log=lambda s: print(s, flush=True))     # 이번 실행의 작업 ID 볼륨만
        print(f"SWEEP: remaining={sweep_res['remaining']} deleted={sweep_res['deleted']} denied={sweep_res['denied']}", flush=True)
    groups = {c: rs for c, rs in groups.items() if rs}
    meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "reps": reps, "elapsed": time.monotonic() - t_start,
            "volumes_total": total - prior_volumes, "volumes_cumulative": total, "sweep": sweep_res, "denied": denied, "aborted": aborted}
    return {"groups": groups, "meta": meta}


def merge_batches(prev_json: Path, res: dict, prior_volumes: int) -> dict:
    """이전 배치 JSON 과 합친다. 이번 배치에서 다시 돌린 조건은 이전 실행을 meta['superseded'] 로 옮긴다(버리지 않고 남긴다)."""
    prev = json.loads(prev_json.read_text(encoding="utf-8"))
    merged: dict[str, list[AwsRun]] = {}
    superseded: dict[str, list[dict]] = dict(prev["meta"].get("superseded", {}))
    for c in prev["conditions"]:
        runs = [AwsRun(**r) for r in c["runs"]]
        if c["cond"] in res["groups"]:
            superseded[c["cond"]] = [r.__dict__ for r in runs]
        else:
            merged[c["cond"]] = runs
    merged.update(res["groups"])
    order = [c for c in DEFAULT_CONDS if c in merged]
    meta = dict(res["meta"])
    meta["superseded"] = superseded
    meta["prior_batch_meta"] = {k: prev["meta"].get(k) for k in ("started", "elapsed", "volumes_total", "sweep")}
    meta["volumes_total"] = sum(r.volumes_created for rs in merged.values() for r in rs) + sum(
        r["volumes_created"] for rs in superseded.values() for r in rs) + prior_volumes_extra(prev, prior_volumes)
    return {"groups": {c: merged[c] for c in order}, "meta": meta}


def prior_volumes_extra(prev: dict, prior_volumes: int) -> int:
    """이전 배치 JSON 에 기록되지 않은 볼륨(스모크 시험 등) 수 = prior_volumes - 이전 배치 기록 합."""
    recorded = prev["meta"].get("volumes_total", 0)
    return max(prior_volumes - recorded, 0)


def write_outputs(res: dict, results_dir: Path) -> str:
    results_dir.mkdir(exist_ok=True)
    text = render(res["groups"], res["meta"])
    (results_dir / "a2a_aws.md").write_text(text, encoding="utf-8")
    j = {"meta": res["meta"], "conditions": [{"cond": c, **CONDS[c], "runs": [r.__dict__ for r in rs]} for c, rs in res["groups"].items()]}
    (results_dir / "a2a_aws.json").write_text(json.dumps(j, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return text


def main() -> None:
    if "--serve" in sys.argv:
        return serve_main(sys.argv[1:])
    ap = argparse.ArgumentParser()
    ap.add_argument("--conds", default=",".join(DEFAULT_CONDS))
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--workroot", default=None)
    ap.add_argument("--out", default="results")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--render-only", default=None, help="JSON 만 읽어 md 를 다시 만든다(AWS 호출 없음)")
    ap.add_argument("--approve-a2a", action="store_true", help="A2A 복원 시험의 별도 소유자 승인 표시(또는 SERVER_GUARD_ALLOW_A2A=1). L2 승인과 별개다(DEC-006)")
    ap.add_argument("--prior-volumes", type=int, default=0, help="이 실행 이전에 이미 만든 임시 볼륨 수(전체 상한 계산용)")
    ap.add_argument("--merge", default=None, help="이전 배치의 JSON — 이번에 다시 돌린 조건은 이전 값을 superseded 로 옮기고 나머지는 유지")
    a = ap.parse_args()
    if a.render_only:
        j = json.loads(Path(a.render_only).read_text(encoding="utf-8"))
        groups = {c["cond"]: [AwsRun(**r) for r in c["runs"]] for c in j["conditions"]}
        text = render(groups, j["meta"])
        (Path(a.out) / "a2a_aws.md").write_text(text, encoding="utf-8")
        print(text)
        return
    conds = [c for c in a.conds.split(",") if c]
    assert all(c in CONDS for c in conds), f"알 수 없는 조건: {conds}"
    if not SUBPROCESS_SESSIONS_SUPPORTED:                       # 0) 어떤 질문(승인·y/N·MFA)보다 먼저 — 사용자의 MFA 코드를 헛되이 쓰지 않는다
        raise SystemExit("A2A AWS 시험은 지금 실행할 수 없다 — 하위 서비스 프로세스가 MFA 코드를 입력받을 수 없어 세션을 만들지 못한다. 서비스를 부모 프로세스 안으로 옮기는 구조 변경 뒤에 다시 연다(PR #50 리뷰, 후속).")
    require_a2a_approval(approve=a.approve_a2a)                 # 1) A2A 별도 승인 — 없으면 MFA를 묻기 전에 중단
    os.environ[ENV_ALLOW_A2A] = "1"                             # 이 프로세스가 띄우는 서비스(`--serve`)도 같은 승인을 본다
    require_change_confirmation("[A2A 복원 시험(a2a_aws)] 시험 계정에 임시 볼륨을 최대 30개(실행 1회당 3개) 만들고 이번 실행이 만든 볼륨만 지웁니다(실제 변경). 이 시험은 L2 실행기와 별개입니다.")   # 2) 실행마다 y/N
    aws = session_from_env(region=REGION)                       # 3) 승인 범위(역할·리전·계정)를 MFA 전에 검사하고 세션을 만든다
    aws.require_valid()
    from . import l2_policy_check
    l2_policy_check.main([], aws)                               # 4) 정책 검사를 먼저(DEC-006 ⑥) — 불일치면 PolicyMismatchError로 중단
    _AWS_SESSION.append(aws.session)
    mark_verified_parent()                                      # 5) 확인·정책 검사를 마쳤다는 증표 — 이 프로세스가 띄우는 서비스(`--serve`)만 이 증표로 시작한다
    res = asyncio.run(main_async(conds, a.reps, Path(a.workroot) if a.workroot else None, a.prior_volumes))
    if a.merge:
        res = merge_batches(Path(a.merge), res, a.prior_volumes)
    if not a.no_write:
        print(write_outputs(res, Path(a.out)))
    print(json.dumps({k: v for k, v in res["meta"].items()}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
