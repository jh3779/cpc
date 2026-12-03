"""운영 화면의 로그 그룹 보존 기간 설정(D-089 ④) — 파이프라인 경로와 재시작 복구. fastapi 없이 돈다(화면 경로 시험은 `test_ops_actions.py`).

지키는 것
- 보존 기간 설정은 **되돌릴 수 없는 조치로** 승인을 묻고, 무응답이면 아무것도 하지 않는다(사전 동의 자동 중지를 켠 파이프라인이어도).
- 승인 뒤에는 실행기(`execute_set_retention`)만 쓴다: 쓰기 직전 재확인 → 요청 ID 선점 → 한 번 쓰기 → 다시 읽어 확인.
- 결과를 모르는 쓰기는 의도 기록(aws 모드의 정리 의도 파일)에 남아 새 조치를 막고, 서버를 다시 띄우면 복구가 값만 읽어 확정한다.
- aws 모드의 권한 정책 대조(`v03_allows`)는 보존 기간 설정을 허용하지 않는다(D-089 한계 — aws 모드에서는 대상이 보이지 않는다)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from server_guard import web_backend as wb
from server_guard.audit import AuditLog, FileAuditLog
from server_guard.clock import SimClock
from server_guard.executor import RETENTION_ACTION, RETENTION_DAYS, RETENTION_SUMMARY, RetentionCode
from server_guard.model import LogGroup
from server_guard.pipeline import Pipeline, ScriptedChannel, retention_item
from server_guard.port import CloudTimeout, CloudUnavailable

from conftest import World

GROUP = "/aws/lambda/guard-test-fn"
PID = "plan-retention"


def world_with_group() -> World:
    w = World()
    w.fake.add_log_group(GROUP, tags={"env": "test"})
    return w


def pipeline(w: World, script: dict, **over) -> Pipeline:
    return Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, script), audit=AuditLog(w.clock.now),
                    verifier=w.verifier, intents=w.intents, **over)


def writes(w: World) -> int:
    return w.cloud.calls.get("set_log_retention", 0)


# ---------------------------------------------------------------- 파이프라인: 승인 → 실행기
def test_an_approved_retention_goes_through_the_executor_and_is_confirmed():
    w = world_with_group()
    p = pipeline(w, {GROUP: (0, "approve", "owner")})
    r = p.run_retention(GROUP)
    assert (r.kind, r.action, r.outcome, r.code) == ("log_group", RETENTION_ACTION, "EXECUTED", RetentionCode.SET)
    assert w.fake.get(GROUP).retention_days == RETENTION_DAYS and writes(w) == 1
    assert [(e["event"], e["code"]) for e in p.audit.entries] == [
        ("owner_asked", RETENTION_ACTION), ("approval_issued", RETENTION_ACTION), ("intent", RETENTION_ACTION), ("retention_set", RetentionCode.SET)]
    assert p.audit.verify() == []


def test_the_retention_request_says_it_cannot_be_undone_and_why_it_is_safe():
    w = world_with_group()
    p = pipeline(w, {GROUP: (0, "approve", "owner")})
    p.run_retention(GROUP)
    [(_, message)] = p.channel.sent
    assert "되돌릴 수 없습니다" in message and RETENTION_SUMMARY in message and "응답이 없으면 아무것도 하지 않습니다" in message


@pytest.mark.parametrize("auto_stop", [False, True])
def test_a_retention_nobody_answers_is_held_and_never_written_even_with_the_opt_in_stop(auto_stop):
    """사전 동의 자동 실행은 되돌릴 수 있는 중지에만 있다 — 되돌릴 수 없는 보존 기간 설정은 무응답이면 하지 않는다(D-089)."""
    w = world_with_group()
    p = pipeline(w, {}, auto_stop_on_timeout=auto_stop)
    r = p.run_retention(GROUP)
    assert (r.outcome, r.code) == ("NO_RESPONSE_HELD", "no_response") and writes(w) == 0
    assert w.fake.get(GROUP).retention_days is None and not w.intents.to_list()


@pytest.mark.parametrize("decision, outcome", [("hold", "HELD"), ("deny", "OWNER_DENIED")])
def test_a_retention_that_is_not_approved_does_nothing(decision, outcome):
    w = world_with_group()
    r = pipeline(w, {GROUP: (0, decision, "owner")}).run_retention(GROUP)
    assert r.outcome == outcome and writes(w) == 0 and not w.intents.to_list()


def test_an_approval_from_someone_outside_the_approvers_is_denied_by_the_executor():
    w = world_with_group()
    r = pipeline(w, {GROUP: (0, "approve", "mallory")}).run_retention(GROUP)
    assert (r.outcome, r.code) == ("DENIED", RetentionCode.UNAUTHORIZED_APPROVER) and writes(w) == 0


def test_each_retention_request_gets_a_new_request_id():
    w = world_with_group()
    p = pipeline(w, {GROUP: (0, "approve", "owner")})
    p.run_retention(GROUP)
    w.fake._resources[GROUP].retention_days = None                       # 누군가 보존 기간을 지웠다(가짜 클라우드의 get은 사본을 준다)
    p.run_retention(GROUP)
    asked = [e["request_id"] for e in p.audit.entries if e["event"] == "owner_asked"]
    assert len(asked) == len(set(asked)) == 2 and writes(w) == 2


def test_aws_mode_policy_check_does_not_allow_retention():
    """aws 모드의 화면 범위는 정리용 정책 v03이 허용하는 조치만(D-089: `env=test` 서버 중지·시작). 보존 기간 설정은 열지 않는다."""
    group = LogGroup(GROUP, {"env": "test"}, datetime.now(timezone.utc))
    assert wb.v03_allows(retention_item(GROUP), group) is False


# ---------------------------------------------------------------- 결과를 모르는 쓰기와 재시작 복구(aws 모드와 같은 파일 기록)
def durable_backend(state_dir, world, tag) -> wb.CleanupBackend:
    return wb.CleanupBackend(lambda _pid: world, audit=FileAuditLog(state_dir / wb.AUDIT_FILE, SimClock().now),
                             intents_path=state_dir / wb.CLEANUP_INTENTS_FILE, request_tag=tag)


def lose_the_write(fake, group, *, landed: bool) -> None:
    """쓰기 응답을 잃는다. `landed`면 값은 바뀌었지만 다시 읽기도 한 번 실패해 실행기가 확인하지 못한다."""
    real_set, real_get = fake.set_log_retention, fake.get
    pending_reread = {"fail": landed}

    def set_log_retention(g, days):
        if landed:
            real_set(g, days)
            raise CloudTimeout("set_log_retention")
        raise CloudUnavailable("set_log_retention")

    def get(rid, kind=None):
        if rid == group and pending_reread["fail"] and fake._resources[group].retention_days == RETENTION_DAYS:
            pending_reread["fail"] = False
            raise CloudUnavailable("get")
        return real_get(rid, kind)
    fake.set_log_retention, fake.get = set_log_retention, get


@pytest.mark.parametrize("landed, recovered", [(True, "RECOVERED_EXECUTED"), (False, "NEW_APPROVAL_REQUIRED")])
def test_an_unknown_retention_blocks_new_actions_until_a_restart_settles_it(tmp_path, landed, recovered):
    world = wb.engine_world(PID)
    first = durable_backend(tmp_path, world, "srv1")
    s = first.session(PID)
    gid = next(it.resource_id for it in first.retention_targets(s))
    lose_the_write(world[0]._inner, gid, landed=landed)
    out = first.ops_retention(PID, gid)
    assert (out.ok, out.outcome) == (False, "UNKNOWN")
    assert first.blocked_reason() is not None and first.ops_blocked_reason(s, "retention") is not None   # 결과를 모르는 쓰기가 남아 있다
    with pytest.raises(wb.WebActionError) as refused:
        first.ops_stop(PID, next(it.resource_id for it in first.ops_stop_targets(s)))
    assert refused.value.status == 409
    restarted = durable_backend(tmp_path, world, "srv2")
    assert restarted.recover(world[0]) == {f"web-srv1-{PID}-0001": recovered}
    assert restarted.blocked_reason() is None
    audit = FileAuditLog(tmp_path / wb.AUDIT_FILE, SimClock().now)
    assert audit.verify() == [] and [(e["event"], e["code"]) for e in audit.entries][-1] == ("resumed", recovered)
