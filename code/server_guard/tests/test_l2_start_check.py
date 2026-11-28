"""L2 C4 실행기(`l2_start_check.py`)의 흐름·정리 로직 시험 — **실제 AWS를 호출하지 않는다**(moto + 가짜 SSM).

확인하는 것: 정상 흐름(생성 → 재확인 → SSM → 정리 → 남은 자원 0), 실패해도 정리하는지, **이번 계획 ID가 아닌 자원은 건드리지 않는지**, 정리 실패를 숨기지 않는지,
`--dry-run`이 AWS에 연결하지 않는지, 확인(y/N)을 거절하면 세션을 만들지 않는지, 권한 경계 설정이 없으면 시작하지 않는지.
한계(정직하게): moto는 SSM 세션을 구현하지 않으므로 SSM 부분은 대역이다 — **실제 AWS에서 SSM 접속이 되는지는 이 시험으로 알 수 없다**(그래서 실행기가 있다)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard import l2_start_check as mod
from server_guard.audit import AuditLog
from server_guard.deployer import make_approval
from server_guard.model import ResourceSpec
from server_guard.port import CloudUnavailable, ResourceInUse
from server_guard.provision import DESIGN_KINDS, CreateIntentLog, ProvisionPolicy
from test_boto3_access_resources import IamWithManagedPolicies, TAGS
from test_provision import moto_world  # noqa: F401  (moto 시험 환경)


class FakeSsm:
    """가짜 SSM: 몇 번째 조회부터 Online인지, 세션 시작이 성공하는지를 정한다. 세션 토큰은 주고받지 않는다."""
    def __init__(self, online_after: int | None = 1, session_error: str | None = None):
        self.online_after, self.session_error = online_after, session_error
        self.polls, self.sessions, self.terminated = 0, [], []

    def describe_instance_information(self, Filters):
        self.polls += 1
        if self.online_after is not None and self.polls >= self.online_after:
            return {"InstanceInformationList": [{"InstanceId": Filters[0]["Values"][0], "PingStatus": "Online"}]}
        return {"InstanceInformationList": []}

    def start_session(self, Target):
        if self.session_error:
            raise ClientError({"Error": {"Code": self.session_error, "Message": "x"}}, "StartSession")
        self.sessions.append(Target)
        return {"SessionId": f"sess-{len(self.sessions)}", "TokenValue": "SECRET", "StreamUrl": "wss://secret"}

    def terminate_session(self, SessionId):
        self.terminated.append(SessionId)


class Clock:
    """가짜 시간: sleep이 시간을 흘려 보낸다(실제로 자지 않는다)."""
    def __init__(self):
        self.t = 0.0
        self.slept: list[float] = []

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def monotonic(self):
        return self.t


@pytest.fixture
def cloud(moto_world):
    moto_world.iam = IamWithManagedPolicies(moto_world.iam)
    moto_world._sleep = lambda s: None
    return moto_world


def prepared(now, run_id="aaaa1111"):
    audit = AuditLog(lambda: now)
    prep = mod.build_deployment(now, run_id=run_id, audit=audit)
    assert prep.ok, prep.code
    approval = make_approval(prep.deployment, request_id="req-1", approver="owner", policy_version="l2-start", now=now)
    return prep.deployment, approval, audit


def go(cloud, ssm=None, now=None, policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), clock=None, **kw):
    now = now or datetime.now(timezone.utc)
    dep, approval, audit = prepared(now)
    clock = clock or Clock()
    rep = mod.run_check(cloud=cloud, ssm=ssm or FakeSsm(), deployment=dep, approval=approval, audit=audit, intents=CreateIntentLog(), now=now, policy=policy,
                        sleep=clock.sleep, monotonic=clock.monotonic, note=lambda m: None, poll=5.0, **kw)
    return rep, dep, audit


def left(cloud, plan_id):
    return [r.id for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == plan_id]


def test_the_whole_flow_passes_and_leaves_nothing_behind(cloud):
    ssm = FakeSsm(online_after=3)
    rep, dep, audit = go(cloud, ssm)
    assert rep.passed, (rep.problems, rep.log)
    assert rep.deployment_status == "CREATED" and rep.deviations == [] and rep.inbound_zero and rep.egress_443_only
    assert rep.ssm_online and rep.session_started and ssm.polls == 3 and ssm.terminated == ["sess-1"]     # 두 번 기다린 뒤 Online, 세션은 시작하자마자 종료
    assert left(cloud, rep.plan_id) == [] and rep.left_over == []                                             # 정리 뒤 남은 것 0
    assert audit.verify() == []


def test_the_session_token_and_stream_address_never_reach_the_log_or_report(cloud):
    rep, _, _ = go(cloud)
    text = "\n".join(rep.log) + mod.report_markdown(rep, region="ap-southeast-2", started=datetime.now(timezone.utc))
    assert "SECRET" not in text and "wss://" not in text


def test_when_ssm_never_comes_online_the_run_fails_but_still_cleans_up(cloud):
    rep, _, _ = go(cloud, FakeSsm(online_after=None), online_timeout=30.0)
    assert not rep.passed and rep.ssm_online is False and rep.session_started is None
    assert any("Online이 되지 않았다" in p for p in rep.problems)
    assert left(cloud, rep.plan_id) == []                                                                       # 실패해도 만든 자원은 지운다


def test_when_the_session_cannot_start_the_run_fails_with_the_aws_error_code_and_still_cleans_up(cloud):
    rep, _, _ = go(cloud, FakeSsm(session_error="AccessDeniedException"))
    assert not rep.passed and rep.session_started is False
    assert any("AccessDeniedException" in p for p in rep.problems)
    assert left(cloud, rep.plan_id) == []


def test_when_the_gate_refuses_nothing_is_created_and_the_run_fails(cloud):
    rep, _, _ = go(cloud, policy=ProvisionPolicy())                                                             # 기본 정책은 접속용 종류를 거부한다
    assert not rep.passed and rep.deployment_status in ("DENIED", "HELD") and rep.created == []
    assert cloud.list_inventory(list(mod.RUN_KINDS)) == []


def test_an_exception_in_the_middle_still_triggers_cleanup(cloud):
    class ExplodingSsm(FakeSsm):
        def describe_instance_information(self, Filters):
            raise RuntimeError("조회 실패")
    rep, _, _ = go(cloud, ExplodingSsm())
    assert not rep.passed and any("예외" in p for p in rep.problems)
    assert left(cloud, rep.plan_id) == []                                                                       # 예외가 나도 만든 자원은 지운다


def test_the_cleanup_touches_only_resources_tagged_with_this_plan_id(cloud):
    """같은 종류의 다른 자원(다른 계획 ID 태그·태그 없음)은 정리 때 보지도 않는다 — 시험 환경의 다른 자원을 지우지 않는다."""
    other = dict(TAGS, **{"provision-id": "plan-someone-else"})
    decoy_sg = cloud.create(ResourceSpec("security_group", "server-guard-decoy-ssm-sg-zzzz", other, {"egress_ports": [443]}))
    cloud.create(ResourceSpec("role", "sg-decoy-ssm-role-zzzz", other, {"trust_service": "ec2.amazonaws.com", "managed_policy_arns": []}))
    cloud.create(ResourceSpec("instance_profile", "sg-decoy-ssm-profile-zzzz", other, {"role": "sg-decoy-ssm-role-zzzz"}))
    untagged = cloud.ec2.create_security_group(GroupName="manual-untagged", Description="d")["GroupId"]
    rep, _, _ = go(cloud)
    assert rep.passed, rep.problems
    survivors = {r.id for r in cloud.list_inventory(["security_group", "role", "instance_profile"])}
    assert {decoy_sg, "sg-decoy-ssm-role-zzzz", "sg-decoy-ssm-profile-zzzz", untagged} <= survivors


def test_a_cleanup_failure_is_reported_not_hidden(cloud, monkeypatch):
    real = cloud.delete
    def stubborn(rid):
        if cloud._SG_ID.fullmatch(rid):
            raise ResourceInUse("DependencyViolation")                                  # 실제 어댑터는 이 오류를 `ResourceInUse`로 번역해 올린다(`_wrap`)
        return real(rid)
    monkeypatch.setattr(cloud, "delete", stubborn)
    rep, _, _ = go(cloud)
    assert not rep.passed and rep.left_over and any("정리 뒤 남은 자원" in p for p in rep.problems)
    assert any("timeout" in e for e in rep.teardown_errors)                                                      # 기다려도 안 지워졌다는 사실이 남는다


def test_keep_leaves_the_resources_and_the_run_is_not_a_pass(cloud):
    rep, _, _ = go(cloud, keep=True)
    assert rep.teardown_skipped and rep.left_over and not rep.passed                                              # 남겼으면 합격이 아니다(과금이 이어진다)
    assert len(left(cloud, rep.plan_id)) >= 4


def test_the_report_marks_a_pass_and_names_the_limits(cloud):
    rep, _, _ = go(cloud)
    md = mod.report_markdown(rep, region="ap-southeast-2", started=datetime.now(timezone.utc))
    assert "합격 ✅" in md and "터미널 입출력" in md and "한계" in md and "<ACCT>" in md.replace("(계정 번호는 `<ACCT>`로 가렸다)", "<ACCT>")


# ---- 명령줄: AWS에 연결하기 전의 안전장치 ----
def test_dry_run_never_creates_a_session(monkeypatch, capsys):
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: pytest.fail("--dry-run은 세션을 만들지 않는다"))
    assert mod.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "승인 요청문" in out and "설정 점검" in out and "AWS에 연결하지 않았다" in out


def test_declining_the_confirmation_never_creates_a_session(monkeypatch):
    monkeypatch.setenv(mod.ENV_START_BOUNDARY, "arn:aws:iam::123456789012:policy/sg-start-boundary")
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: pytest.fail("확인을 거절하면 세션을 만들지 않는다"))
    assert mod.main([]) == 1


def test_a_missing_permissions_boundary_stops_before_asking_or_connecting(monkeypatch, capsys):
    monkeypatch.delenv(mod.ENV_START_BOUNDARY, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("설정이 모자라면 묻지도 않는다"))
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: pytest.fail("세션을 만들지 않는다"))
    assert mod.main([]) == 2
    assert "권한 경계" in capsys.readouterr().out


def test_the_plugin_check_is_off_when_the_tools_are_missing(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    assert mod.make_plugin_check(object(), "ap-southeast-2") is None


def test_the_plan_is_a_single_small_ssm_server_with_the_access_resources(cloud):
    dep, _, _ = prepared(datetime.now(timezone.utc))
    assert [s.kind for s in dep.plan.specs] == ["security_group", "role", "instance_profile", "instance"]
    inst = dep.plan.specs[-1].params
    assert inst["instance_type"] == "t3.micro" and inst["imds"] == "required" and inst["data_volume_gb"] == 1
    assert dep.plan.specs[1].params["managed_policy_arns"] == ["arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"]


# ---------- 자동 리뷰 #64 지적: 정리 중 조회 오류가 나도 기록과 후속 정리가 남아야 한다 ----------
def _failing_cleanup_listing(cloud, times):
    """정리 단계의 종류 지정 조회(`list_inventory(RUN_KINDS)`)만 `times`번 일시 장애로 실패시킨다(게이트의 전체 조회는 건드리지 않는다)."""
    real, calls = cloud.list_inventory, {"n": 0}

    def flaky(kinds=None):
        if kinds is not None and list(kinds) == list(mod.RUN_KINDS):
            calls["n"] += 1
            if times is None or calls["n"] <= times:
                raise CloudUnavailable("Throttling")
        return real(kinds) if kinds is not None else real()
    cloud.list_inventory = flaky
    return calls


def test_a_transient_listing_failure_during_cleanup_is_retried_and_the_run_still_passes(cloud):
    calls = _failing_cleanup_listing(cloud, times=2)                                 # 두 번 실패하고 세 번째에 성공(재시도 3회 안)
    rep, _, _ = go(cloud)
    assert rep.passed, rep.problems
    assert calls["n"] >= 3 and rep.left_over == []


def test_a_persistent_listing_failure_never_escapes_marks_the_leftovers_unknown_and_keeps_the_report(cloud):
    _failing_cleanup_listing(cloud, times=None)                                      # 정리 단계 조회가 계속 실패
    rep, _, _ = go(cloud)                                                            # 예외가 밖으로 나오지 않아야 한다
    assert not rep.passed
    assert rep.left_over == [mod.UNKNOWN_LEFT_OVER] and rep.teardown_errors
    assert any("확인하지 못했다" in p for p in rep.problems)
    text = mod.report_markdown(rep, region="ap-southeast-2", started=datetime.now(timezone.utc))
    assert "수동 정리 안내" in text and rep.plan_id in text                          # 서버가 남았을 수 있으니 직접 지우는 방법과 계획 ID가 보고서에 있다
    assert rep.created and all(i in text for i in rep.created[:1])


def test_a_listing_outage_longer_than_the_retries_is_recovered_by_later_passes_and_the_server_is_still_deleted(cloud):
    """자동 리뷰 #64(2차): 조회가 세 번 연속 실패하고 그 뒤 회복돼도, 서버 종료 요청을 다시 보내지 않고 사라지기만 기다리면 서버·디스크가 남는다."""
    _failing_cleanup_listing(cloud, times=3)                                         # 첫 조회가 재시도(3회)까지 모두 실패한 뒤 회복
    rep, _, _ = go(cloud)
    assert left(cloud, rep.plan_id) == []                                            # 서버·디스크·프로파일·역할·보안 그룹이 모두 지워졌다
    assert rep.passed, (rep.problems, rep.teardown_errors)


def test_the_instance_is_terminated_again_on_every_pass_until_it_is_gone(cloud):
    """종료 요청이 한 번 거부돼도(일시 오류) 다음 반복에서 다시 보낸다 — 대기만 하지 않는다."""
    real, calls = cloud.delete, {"n": 0}

    def flaky(rid):
        if rid.startswith("i-"):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise CloudUnavailable("RequestLimitExceeded")
        return real(rid)
    cloud.delete = flaky
    rep, _, _ = go(cloud)
    assert calls["n"] >= 3 and left(cloud, rep.plan_id) == [] and rep.passed, (rep.problems, rep.teardown_errors)


def test_when_the_server_can_never_be_deleted_the_later_steps_still_run_and_the_failure_is_recorded(cloud):
    real = cloud.delete

    def stubborn(rid):
        if rid.startswith("i-"):
            raise CloudUnavailable("AccessDenied")
        return real(rid)
    cloud.delete = stubborn
    rep, _, _ = go(cloud)
    assert not rep.passed and any(e.startswith("instance:i-") for e in rep.teardown_errors)
    remaining = {r.kind for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == rep.plan_id}
    assert "instance" in remaining                                                   # 서버는 못 지웠다
    assert not ({"instance_profile", "role"} & remaining)                            # 그래도 제한 시간 뒤 나머지는 최선으로 정리했다


def test_an_exception_raised_by_the_cleanup_itself_is_recorded_not_raised(cloud, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("정리 도중 예상 밖 오류")
    monkeypatch.setattr(mod, "sweep_run", boom)
    rep, _, _ = go(cloud)                                                            # 밖으로 나오면 이 줄에서 시험이 실패한다
    assert not rep.passed and any("정리 중 예외" in p for p in rep.problems) and rep.left_over == [mod.UNKNOWN_LEFT_OVER]


def test_the_caller_can_hand_in_the_report_so_it_survives_an_interruption(cloud):
    """main()은 미리 만든 보고서를 넘기고 try/finally로 파일을 쓴다 — 중간에 끊겨도 같은 객체에 만든 자원 목록이 남는다."""
    from datetime import datetime as dt
    now = dt.now(timezone.utc)
    dep, approval, audit = prepared(now)
    rep = mod.StartCheckReport()
    class Interrupted(BaseException):
        pass
    class InterruptingSsm(FakeSsm):
        def describe_instance_information(self, Filters):
            raise Interrupted()                                                      # Ctrl+C처럼 Exception이 아닌 중단
    clock = Clock()
    with pytest.raises(Interrupted):
        mod.run_check(cloud=cloud, ssm=InterruptingSsm(), deployment=dep, approval=approval, audit=audit, intents=CreateIntentLog(), now=now,
                      policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), sleep=clock.sleep, monotonic=clock.monotonic, note=lambda m: None, poll=5.0, report=rep)
    assert rep.plan_id == dep.plan.plan_id and rep.created                           # 같은 객체에 기록이 남아 있다
    assert left(cloud, rep.plan_id) == []                                            # 중단돼도 finally에서 정리했다

