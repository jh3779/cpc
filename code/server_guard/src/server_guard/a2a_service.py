"""복원 검사 A2A 서비스 — 실제 a2a-sdk 1.3.0 서버(JSON-RPC, 127.0.0.1)로 FakeCloud 복원 검사를 감싼다.

실행: python -m server_guard.a2a_service --port P --state-dir D [--store memory|file] [--delay 6]
  - 검사 코드는 단일 구성과 같은 FakeCloud.start_restore_check / restore_check_status 이다(감싼 것뿐).
  - 시뮬레이션 시계는 프로세스 간에 공유할 수 없으므로 WallClock(실제 시간)을 쓴다.
  - 작업 ID 는 스냅샷 ID 에서 결정적으로 만든다(restore-<snapshot_id>) → 같은 스냅샷은 같은 A2A 작업.
  - 저장소: memory = SDK 기본 InMemoryTaskStore / file = 우리가 만든 JSON 파일 저장소(SDK DatabaseTaskStore 는
    sqlalchemy·aiosqlite 가 lg_cns 에 없어 쓰지 못했다).
  - 서비스 측 관측 로그: <state-dir>/events.jsonl (check_started / check_done / http_post)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from google.protobuf import json_format
from starlette.applications import Starlette

from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext, RequestContextBuilder
from a2a.server.context import ServerCallContext
from a2a.server.events.event_queue_v2 import EventQueue
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.tasks.task_store import TaskStore
from a2a.types.a2a_pb2 import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill, ListTasksRequest, ListTasksResponse,
    Role, SendMessageRequest, Task, TaskState, TaskStatus, TaskStatusUpdateEvent,
)
from a2a.utils.constants import PROTOCOL_VERSION_1_0, TransportProtocol

from .backup_lock import LOCK_DAYS
from .a2a_common import TaskDir, delete_task_file, read_task_file, read_task_files, write_task_file
from .clock import UTC
from .fake_cloud import FakeCloud
from .stop_proof import stop_proof_tags

MANIFEST = {"rows": 1000, "checksum": "abc123"}
HEARTBEAT_SECONDS = 1.0


class WallClock:
    """SimClock 대체 — 서로 다른 프로세스가 같은 실제 시간을 본다. FakeCloud 가 쓰는 now/call_after 만 구현."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def call_after(self, delta: timedelta, fn) -> None:       # FakeCloud.create_snapshot 용(복원 검사 경로에선 안 쓴다)
        import threading
        threading.Timer(delta.total_seconds(), fn).start()

    call_at = None  # 사용하지 않음


def build_world(clock: Any, restore_seconds: float) -> tuple[FakeCloud, str, str, str]:
    """에이전트와 서비스가 같은 코드로 같은 결정적 ID 의 세계를 만든다 (vol-0001, i-0001, snap-0001 ...)."""
    fake = FakeCloud(clock, restore_delay=timedelta(seconds=restore_seconds))
    fake.add_recycle_rule()   # 시연 준비: 모의 클라우드는 실제 계정처럼 기본 보관 규칙이 없다 — 리전 수준 규칙 하나를 둔다(D-099 ⑤)
    vid = fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST)
    iid = fake.add_instance(tags={"env": "test"}, volume_ids=[vid], last_activity_ago=timedelta(days=2),
                            stopped_ago=timedelta(days=2))                       # 삭제는 멈춘 서버만(D-099)
    sid = fake.seed_snapshot(vid, age=timedelta(hours=1), tags=stop_proof_tags(fake.get(iid)))
    fake.lock_snapshot(sid, LOCK_DAYS)   # 정리 흐름은 승인을 묻기 전에 백업을 잠근다(D-149 ①)
    return fake, vid, iid, sid


def task_id_for(snapshot_id: str) -> str:
    return f"restore-{snapshot_id}"


def log_event(state_dir: Path, **ev: Any) -> None:
    ev["ts"] = time.time()
    with open(state_dir / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(ev) + "\n")
        f.flush()


# ---------------------------------------------------------------- 저장소(영속 변형)
class FileTaskStore(TaskStore):
    """SDK TaskStore 인터페이스를 구현한 가장 단순한 영속 저장소(작업 1개 = JSON 파일 1개, 원자적 교체)."""

    def __init__(self, directory: Path) -> None:
        # 작업 디렉터리를 시작할 때 한 번 열어 고정한다(디렉터리 핸들·st_dev·st_ino). 이후 경로를 다시 resolve하지 않으므로, 실행 중 디렉터리가
        # 외부 디렉터리 링크로 바뀌어도 외부 파일을 덮거나 읽거나 지우지 않는다(자동 리뷰 #192 대상 906ffd83).
        self.tasks = TaskDir(directory)

    async def save(self, task: Task, context: ServerCallContext) -> None:
        write_task_file(self.tasks, task.id, json_format.MessageToJson(task))   # 고정한 디렉터리에 예측할 수 없는 임시 파일로 원자적 교체

    async def get(self, task_id: str, context: ServerCallContext) -> Task | None:
        try:
            text = read_task_file(self.tasks, task_id)           # 검사·열기·읽기를 한 번에(링크를 따르지 않고 fstat 대조, 경로를 다시 열지 않는다)
        except ValueError:                                       # 허용하지 않는 ID는 없는 작업으로 본다(파일을 열지 않는다)
            return None
        if text is None:                                         # 없거나, 링크·바꿔치기 등으로 안전하게 읽을 수 없다
            return None
        return json_format.Parse(text, Task())

    async def list(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        tasks = [json_format.Parse(text, Task()) for _, text in read_task_files(self.tasks)]   # 경로가 아니라 검사 뒤 읽은 내용을 받는다
        return ListTasksResponse(tasks=tasks, total_size=len(tasks))

    async def delete(self, task_id: str, context: ServerCallContext) -> None:
        try:
            delete_task_file(self.tasks, task_id)
        except ValueError:                                       # 허용하지 않는 ID는 지울 것이 없다
            return


# ---------------------------------------------------------------- 결정적 작업 ID
class SnapshotTaskIdBuilder(RequestContextBuilder):
    """SDK v2 는 클라이언트가 새 작업 ID 를 지정하면 TaskNotFound 를 낸다(작업 ID 는 서버가 만든다).
    그래서 '같은 스냅샷 = 같은 작업' 을 서버가 보장하도록, 메시지 텍스트(스냅샷 ID)에서 작업 ID 를 정한다."""

    async def build(self, context: ServerCallContext, params: SendMessageRequest | None = None,
                    task_id: str | None = None, context_id: str | None = None, task: Task | None = None) -> RequestContext:
        if params is not None and not task_id:
            snap = "".join(p.text for p in params.message.parts).strip()
            task_id = task_id_for(snap)
            context_id = context_id or f"ctx-{snap}"
        return RequestContext(call_context=context, request=params, task_id=task_id, context_id=context_id, task=task)


# ---------------------------------------------------------------- 실행기
class RestoreCheckExecutor(AgentExecutor):
    def __init__(self, cloud: FakeCloud, state_dir: Path) -> None:
        self.cloud, self.state_dir = cloud, state_dir
        self.checks: dict[str, str] = {}      # snapshot_id -> FakeCloud task id (이 프로세스 메모리에만 있다)

    def _status(self, ctx: RequestContext, state: int, text: str) -> TaskStatusUpdateEvent:
        st = TaskStatus(state=state, message=new_text_message(text=text, role=Role.ROLE_AGENT,
                                                              context_id=ctx.context_id, task_id=ctx.task_id))
        st.timestamp.GetCurrentTime()
        return TaskStatusUpdateEvent(task_id=ctx.task_id, context_id=ctx.context_id, status=st)

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        snap = context.get_user_input().strip()
        if snap in self.checks:                 # 같은 스냅샷이 이 프로세스에서 이미 검사 중 → 새 검사를 만들지 않는다
            log_event(self.state_dir, ev="dup_submit_ignored", snapshot=snap)
            return
        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(context.message))
        ftid = self.cloud.start_restore_check(snap)
        self.checks[snap] = ftid
        log_event(self.state_dir, ev="check_started", snapshot=snap, fake_task=ftid,
             resumed=context.current_task is not None)
        await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
        last_hb = time.monotonic()
        while True:
            await asyncio.sleep(0.2)
            rc = self.cloud.restore_check_status(ftid)
            if rc.status != "RUNNING":
                break
            if time.monotonic() - last_hb >= HEARTBEAT_SECONDS:   # 하트비트: 상태 타임스탬프가 계속 갱신된다
                last_hb = time.monotonic()
                await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_WORKING, "WORKING"))
        log_event(self.state_dir, ev="check_done", snapshot=snap, status=rc.status, level=rc.level, reason=rc.reason)
        payload = json.dumps({"status": rc.status, "level": rc.level, "reason": rc.reason})
        state = TaskState.TASK_STATE_COMPLETED if rc.status == "SUCCEEDED" else TaskState.TASK_STATE_FAILED
        await event_queue.enqueue_event(self._status(context, state, payload))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await event_queue.enqueue_event(self._status(context, TaskState.TASK_STATE_CANCELED, "CANCELED"))


# ---------------------------------------------------------------- 앱
def build_card(port: int) -> AgentCard:
    return AgentCard(
        name="restore-check-service", description="백업 스냅샷 복원 검사를 A2A 작업으로 수행한다(시험용)", version="0.1.0",
        supported_interfaces=[AgentInterface(url=f"http://127.0.0.1:{port}/", protocol_binding=TransportProtocol.JSONRPC.value,
                                             protocol_version=PROTOCOL_VERSION_1_0)],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["text/plain"], default_output_modes=["text/plain"],
        skills=[AgentSkill(id="restore_check", name="restore check", description="스냅샷 ID 를 받아 복원 검사를 수행",
                           tags=["backup", "restore"])],
    )


def build_app(port: int, state_dir: Path, store: str, restore_seconds: float) -> Starlette:
    cloud, *_ = build_world(WallClock(), restore_seconds)
    task_store: TaskStore = InMemoryTaskStore() if store == "memory" else FileTaskStore(state_dir / "tasks")
    card = build_card(port)
    handler = DefaultRequestHandlerV2(
        agent_executor=RestoreCheckExecutor(cloud, state_dir), task_store=task_store, agent_card=card,
        request_context_builder=SnapshotTaskIdBuilder(),
    )
    routes = create_agent_card_routes(card) + create_jsonrpc_routes(handler, rpc_url="/")

    @asynccontextmanager
    async def lifespan(_app):
        yield
        await handler.aclose()

    app = Starlette(routes=routes, lifespan=lifespan)
    inner = app

    async def counting_app(scope, receive, send):           # 서비스 측에서 실제로 받은 POST(=A2A RPC) 수를 센다
        if scope["type"] == "http" and scope["method"] == "POST":
            log_event(state_dir, ev="http_post")
        await inner(scope, receive, send)

    return counting_app  # type: ignore[return-value]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--store", choices=("memory", "file"), default="memory")
    ap.add_argument("--delay", type=float, default=6.0)
    a = ap.parse_args()
    import uvicorn
    state_dir = Path(a.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    uvicorn.run(build_app(a.port, state_dir, a.store, a.delay), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
