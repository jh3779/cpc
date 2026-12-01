"""보안-1(D-070 ①) — 승인은 **요청을 만들 때의 정책 버전**에 묶인다.

배경: 파이프라인·LangGraph·MCP가 실행할 때 승인(`Approval`)을 **실행 시점의 현재 정책 버전**으로 다시 만들어, 요청과 실행 사이에
정책이 바뀌어도 게이트의 `policy_version_changed`가 실제 흐름에서는 나오지 않았다(`pipeline.py`·`graph.py`·`mcp_server.py`).
이제 요청(`ApprovalRequest.policy_version`)이 버전을 싣고, 실행은 그 값으로 승인을 만든다.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.demo import build_world, script_for
from server_guard.pipeline import ApprovalRequest, Pipeline, ScriptedChannel


class _PolicyBumpingChannel(ScriptedChannel):
    """승인 요청이 나간 뒤(사람이 답하기 전) 운영자가 정책을 바꾼 상황을 만든다."""

    def __init__(self, clock, script, bump_for: set[str]) -> None:
        super().__init__(clock, script)
        self.bump_for = bump_for
        self.pipeline: Pipeline | None = None

    def ask(self, req: ApprovalRequest) -> None:
        super().ask(req)
        if req.resource_id in self.bump_for and self.pipeline is not None:
            self.pipeline.policy_version = "v2"


def _run(bump: bool):
    clock, fake, cloud, names = build_world()
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    chan = _PolicyBumpingChannel(clock, script_for(names), {ids["⑥"]} if bump else set())
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=AuditLog(clock.now),
                  verifier=BackupVerifier(cloud, clock.now), active_functions=set())
    chan.pipeline = pl
    res = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    return res, ids, fake


def test_policy_change_between_request_and_execution_denies_the_delete():
    res, ids, fake = _run(bump=True)
    assert res[ids["⑥"]] == ("DENIED", "policy_version_changed")
    assert fake.get(ids["⑥"]) is not None                                        # 지워지지 않았다


def test_without_a_policy_change_the_same_flow_still_executes():
    res, ids, _ = _run(bump=False)
    assert res[ids["⑥"]][0] == "EXECUTED"


def test_requests_carry_the_policy_version_they_were_made_under():
    class Recording(ScriptedChannel):
        def __init__(self, clock, script):
            super().__init__(clock, script)
            self.requests: list[ApprovalRequest] = []

        def ask(self, req):
            super().ask(req)
            self.requests.append(req)

    clock, fake, cloud, names = build_world()
    chan = Recording(clock, script_for(names))
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=AuditLog(clock.now),
                  verifier=BackupVerifier(cloud, clock.now), active_functions=set(), policy_version="v7")
    pl.run()
    asked = [r for r in chan.requests if r.action in ("stop", "delete")]
    assert asked and all(r.policy_version == "v7" for r in asked)


def test_langgraph_request_records_keep_the_policy_version_and_old_records_fail_closed():
    pytest.importorskip("langgraph")
    from server_guard.graph import req_from_dict, req_to_dict
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    req = ApprovalRequest("req-1", "vol-1", "delete", "idle", (), False, "-", now, now, False, "v3")
    d = req_to_dict(req)
    assert d["policy_version"] == "v3" and req_from_dict(d).policy_version == "v3"
    d.pop("policy_version")                                                       # 보안-1 이전에 저장된 기록
    assert req_from_dict(d).policy_version == ""                                  # 빈 값 → 현재 버전과 달라 게이트가 거부


def test_mcp_execute_uses_the_request_policy_version():
    pytest.importorskip("mcp")
    from server_guard.mcp_server import (GuardSession, _tool_execute_delete, _tool_propose_cleanup,
                                         _tool_request_approval, _tool_submit_approval)

    def flow(bump: bool):
        s = GuardSession()
        ids = {v[0]: k for k, v in s.names.items() if k != "_ids"}
        rid = ids["⑥"]                                                            # 사라진 함수의 빈 로그 그룹(백업 단계 없음)
        _tool_propose_cleanup(s, "정리해 줘")
        req = _tool_request_approval(s, rid)
        assert req["status"] == "PENDING_HUMAN_APPROVAL"
        ok = _tool_submit_approval(s, req["request_id"], "approve", "owner", s.approver_credentials["owner"])
        assert ok["status"] == "approved"
        if bump:
            s.policy_version = "v2"                                               # 승인 뒤 실행 전에 정책이 바뀜
        return _tool_execute_delete(s, rid, req["request_id"]), s.fake.get(rid) if bump else None

    out, still_there = flow(bump=True)
    assert out["code"] == "policy_version_changed" and still_there is not None
    out, _ = flow(bump=False)
    assert out["outcome"] == "EXECUTED"
