"""MCP 서버를 **실제 stdio 프로세스**로 띄워 진짜 MCP 클라이언트로 연결하는 시험(소유자 지시 12-04 「MCP 실제 연결 ①」).

`tests/test_mcp_langgraph.py`는 같은 프로세스 안의 메모리 전송(`mcp.Client(server)`)만 쓴다. 여기서는 Claude Code·Claude Desktop 같은
클라이언트가 하는 것과 같은 방식 — `python -m server_guard.mcp_server`를 **별도 프로세스**로 실행하고 표준 입출력(JSON-RPC)으로 붙는다.

확인하는 것(전부 모의 클라우드 L0 — 실제 AWS를 부르지 않는다):
  - 에이전트용 서버(`--role agent`)의 도구 목록에 승인 도구가 없고, 서버 안내문이 「no real AWS」를 말한다.
  - 승인 없는 삭제는 stdio 경로에서도 게이트가 거부하고, 감사 기록·의도 기록 파일은 지정한 폴더(시험 임시 폴더)에만 생긴다.
  - 승인자 자격 증명은 도구 응답이 아니라 서버 표준 오류(stderr)로만 나온다.
  - 한 프로세스(`--role all`)에서 제안 → 승인 요청 → 사람 승인 → 게이트 통과 삭제까지 stdio로 끝까지 간다.
  - **역할을 프로세스로 나누면 세션 상태를 공유하지 않는다**(에이전트 프로세스의 승인 요청이 승인자 프로세스에 보이지 않음) —
    메모리 시험의 「두 서버가 같은 세션을 공유」는 같은 프로세스 안에서만 성립한다. 이 한계를 시험으로 고정한다.

mcp는 SDK 환경(`requirements-sdk.txt`)에만 있다 — 기본 환경에서는 이 파일 전체가 건너뛰어진다."""
from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters, stdio_client  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "src"
AGENT_TOOLS = {"list_inventory", "propose_cleanup", "check_backup", "prepare_backup", "request_approval", "request_status",
               "execute_stop", "execute_delete", "audit_tail", "audit_verify"}
APPROVER_TOOLS = {"list_pending_requests", "submit_approval"}
GONE_LOG = "/aws/lambda/gone-a"                        # 모의 세계의 「함수를 지운 뒤 남은, 데이터 없는 로그 그룹」 — 승인이 있으면 게이트가 허용한다


@asynccontextmanager
async def stdio_server(tmp: Path, role: str):
    """서버를 별도 프로세스로 띄워 stdio로 연결한다. 작업 폴더·의도 기록·stderr 모두 시험 임시 폴더 안."""
    err = (tmp / f"{role}.stderr.log").open("w", encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, cwd=str(tmp),
                                   args=["-m", "server_guard.mcp_server", "--role", role, "--intents", str(tmp / f"{role}-intents.json")],
                                   env={"PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        async with stdio_client(params, errlog=err) as (read, write), ClientSession(read, write) as s:
            init = await s.initialize()
            yield s, init
    finally:
        err.close()


async def call(s: ClientSession, name: str, **args):
    r = await s.call_tool(name, args)
    assert not r.is_error, (name, args, r.content)
    return r.structured_content if r.structured_content is not None else json.loads(r.content[0].text)


def credentials(tmp: Path, role: str) -> dict[str, str]:
    line = next(l for l in (tmp / f"{role}.stderr.log").read_text(encoding="utf-8").splitlines() if l.startswith("approver credentials: "))
    return ast.literal_eval(line.split(": ", 1)[1])


def test_agent_server_over_stdio_has_no_approval_tools_and_denies_unapproved_delete(tmp_path):
    async def go():
        async with stdio_server(tmp_path, "agent") as (s, init):
            assert "no real AWS" in (init.instructions or "")                         # 모의 클라우드라는 것을 클라이언트에 먼저 말한다
            names = {t.name for t in (await s.list_tools()).tools}
            assert names == AGENT_TOOLS                                                  # 승인 도구(submit_approval 등)가 아예 없다
            inv = await call(s, "list_inventory")
            assert any(r["id"] == GONE_LOG for r in inv["resources"]), inv
            items = (await call(s, "propose_cleanup"))["items"]
            assert any(i["resource_id"] == GONE_LOG and i["action"] == "delete" for i in items)
            denied = await call(s, "execute_delete", resource_id=GONE_LOG, request_id="")
            assert (denied["outcome"], denied["verdict"], denied["code"]) == ("DENIED", "DENY", "no_approval"), denied
            after = await call(s, "list_inventory")
            assert any(r["id"] == GONE_LOG for r in after["resources"])                  # 지워지지 않았다
            tail = await call(s, "audit_tail", n=5)
            last = tail["entries"][-1]                                                    # 게이트 판정은 감사 기록에 gate_decision으로 남는다
            assert (last["event"], last["resource_id"], last["code"]) == ("gate_decision", GONE_LOG, "no_approval"), last
            assert (await call(s, "audit_verify"))["ok"] is True
    asyncio.run(go())
    assert (tmp_path / "agent-intents.audit.jsonl").exists()                           # 기록은 지정한 폴더에만(저장소 results/에 쓰지 않음)
    assert "approver credentials" not in (tmp_path / "agent.stderr.log").read_text(encoding="utf-8")   # 에이전트 서버는 자격 증명을 만들어 알리지 않는다


def test_approver_server_over_stdio_exposes_only_approval_tools_and_credentials_only_on_stderr(tmp_path):
    async def go():
        async with stdio_server(tmp_path, "approver") as (s, _):
            tools = (await s.list_tools()).tools
            assert {t.name for t in tools} == APPROVER_TOOLS
            assert (await call(s, "list_pending_requests"))["pending"] == []
            return json.dumps([t.model_dump(mode="json") for t in tools], ensure_ascii=False)
    listing = asyncio.run(go())
    cred = credentials(tmp_path, "approver")
    assert set(cred) == {"owner", "intern"}
    assert all(v not in listing for v in cred.values())                                 # 자격 증명은 도구 정의·응답에 실리지 않는다


def test_separate_role_processes_do_not_share_requests(tmp_path):
    """에이전트·승인자를 서로 다른 프로세스로 띄우면 각자 따로 세션을 만든다 — 에이전트의 승인 요청이 승인자에게 보이지 않는다.
    실제 클라이언트에서 역할을 나눠 쓰려면 공유 저장소가 필요하다(후속). 지금 한 프로세스 흐름은 `--role all`뿐이다."""
    async def go():
        async with stdio_server(tmp_path, "agent") as (agent, _), stdio_server(tmp_path, "approver") as (human, _):
            await call(agent, "propose_cleanup")
            req = await call(agent, "request_approval", resource_id=GONE_LOG)
            assert req["status"] == "PENDING_HUMAN_APPROVAL"
            assert (await call(human, "list_pending_requests"))["pending"] == []
            cred = credentials(tmp_path, "approver")
            sub = await call(human, "submit_approval", request_id=req["request_id"], decision="approve", approver="owner",
                             credential=cred["owner"])
            assert sub == {"status": "REFUSED", "code": "unknown_request"}
            r = await call(agent, "execute_delete", resource_id=GONE_LOG, request_id=req["request_id"])
            assert (r["outcome"], r["code"]) == ("DENIED", "no_approval")
    asyncio.run(go())


def test_all_role_process_runs_propose_approve_and_gated_delete_over_stdio(tmp_path):
    async def go():
        async with stdio_server(tmp_path, "all") as (s, _):
            assert {t.name for t in (await s.list_tools()).tools} == AGENT_TOOLS | APPROVER_TOOLS
            await call(s, "propose_cleanup")
            req = await call(s, "request_approval", resource_id=GONE_LOG)
            assert req["status"] == "PENDING_HUMAN_APPROVAL"
            pending = (await call(s, "list_pending_requests"))["pending"]
            assert [p["request_id"] for p in pending] == [req["request_id"]]
            cred = credentials(tmp_path, "all")
            bad = await call(s, "submit_approval", request_id=req["request_id"], decision="approve", approver="owner", credential="guess")
            assert bad == {"status": "REFUSED", "code": "bad_credential"}
            ok = await call(s, "submit_approval", request_id=req["request_id"], decision="approve", approver="owner",
                            credential=cred["owner"])
            assert ok["status"] == "approved"
            dl = await call(s, "execute_delete", resource_id=GONE_LOG, request_id=req["request_id"])
            assert (dl["outcome"], dl["verdict"], dl["code"]) == ("EXECUTED", "ALLOW", "ok"), dl
            again = await call(s, "execute_delete", resource_id=GONE_LOG, request_id=req["request_id"])
            assert again["outcome"] != "EXECUTED"                                         # 같은 승인 재사용은 거부
            inv = await call(s, "list_inventory")
            assert all(r["id"] != GONE_LOG for r in inv["resources"])
            assert (await call(s, "audit_verify"))["ok"] is True
    asyncio.run(go())
    intents = json.loads((tmp_path / "all-intents.json").read_text(encoding="utf-8"))
    assert intents, "삭제 의도가 파일에 남아야 한다(D-067 ①)"
