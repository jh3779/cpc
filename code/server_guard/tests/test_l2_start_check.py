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
from server_guard.port import CloudUnavailable, PartiallyCreated, ResourceInUse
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


def test_cleanup_passes_the_known_kind_to_delete(cloud):
    """sweep_run의 delete_kind(kind)가 cloud.delete(r.id, kind=kind)로 실제로 종류 힌트를 넘기는지 직접 확인한다 —
    kind=kind를 지워도 통과하는 시험만 있으면 이 힌트가 빠져도 아무도 모르고 지나간다(jh3779 리뷰, #58)."""
    seen = {}
    real = cloud.delete
    cloud.delete = lambda rid, kind=None: (seen.__setitem__(rid, kind), real(rid, kind))[1]
    rep, _, _ = go(cloud)
    assert rep.passed, rep.problems
    hinted = {rid: kind for rid, kind in seen.items() if not rid.startswith("i-")}   # instance는 drain_instances가 지워서 힌트가 없다(이미 i- 접두어로 모호함이 없다)
    assert hinted and all(kind is not None for kind in hinted.values())


def test_a_cleanup_failure_is_reported_not_hidden(cloud, monkeypatch):
    real = cloud.delete
    def stubborn(rid, kind=None):
        if cloud._SG_ID.fullmatch(rid):
            raise ResourceInUse("DependencyViolation")                                  # 실제 어댑터는 이 오류를 `ResourceInUse`로 번역해 올린다(`_wrap`)
        return real(rid, kind)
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


# ---------- #58 리뷰 R01: 역할·인스턴스 프로파일 재확인이 RDS 권한과 무관해야 한다 ----------
def test_post_check_of_role_and_profile_does_not_need_rds_permission(cloud, monkeypatch):
    """이 플랜은 DB를 안 쓰는데(`security_group`·`role`·`instance_profile`·`instance`뿐), RDS 단일 조회(`describe_db_instances`에
    `DBInstanceIdentifier`를 주는 모양 — `_identify_named`·`_db_instance_detail`이 쓴다)가 거부돼도, 역할·인스턴스 프로파일의
    **생성 뒤 재확인**이 `post_check_unavailable`로 끝나면 안 된다(#58 리뷰 R01). `_post_check`가 `get(new_id, kind=spec.kind)`로
    힌트를 주면 역할/프로파일 확인은 RDS를 전혀 안 부른다.

    (알려진 남은 문제, 이번 수정 범위 밖: `delete()`의 일반 경로는 이 힌트가 없어 **정리** 단계의 역할·프로파일 삭제는 여전히
    RDS를 확인한다 — 그래서 이 시험은 생성·재확인 결과만 보고, 정리 뒤 전체 합격 여부(`rep.passed`)는 보지 않는다.)"""
    real_describe = cloud.rds.describe_db_instances

    def denied(*a, **k):
        if k.get("DBInstanceIdentifier") is not None:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "DescribeDBInstances")
        return real_describe(*a, **k)
    monkeypatch.setattr(cloud.rds, "describe_db_instances", denied)
    rep, _, _ = go(cloud)
    assert rep.deployment_status == "CREATED" and rep.deviations == []
    assert not any("post_check_unavailable" in p for p in rep.problems)


# ---------- 자동 리뷰 #64 지적: 정리 중 조회 오류가 나도 기록과 후속 정리가 남아야 한다 ----------
def _failing_cleanup_listing(cloud, times):
    """정리 단계의 종류별 조회(`list_inventory([kind])` — #58 리뷰 R04로 종류마다 따로 묻게 바뀌었다)를 `times`번 일시 장애로 실패시킨다
    (게이트가 쓰는, 종류를 안 좁힌 전체 조회는 건드리지 않는다)."""
    real, calls = cloud.list_inventory, {"n": 0}

    def flaky(kinds=None):
        if kinds is not None:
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
    assert "수동 정리 안내" in text and mod.mask(rep.plan_id) in text                          # 서버가 남았을 수 있으니 직접 지우는 방법과 계획 ID가 보고서에 있다
    assert rep.created and all(mod.mask(i) in text for i in rep.created[:1])            # 보고서는 계정 번호처럼 보이는 12자리 숫자를 가린다 — 가려진 모양으로 비교한다(ID가 우연히 12자리 숫자를 품어도 흔들리지 않게)


def test_a_listing_outage_longer_than_the_retries_is_recovered_by_later_passes_and_the_server_is_still_deleted(cloud):
    """자동 리뷰 #64(2차): 조회가 세 번 연속 실패하고 그 뒤 회복돼도, 서버 종료 요청을 다시 보내지 않고 사라지기만 기다리면 서버·디스크가 남는다."""
    _failing_cleanup_listing(cloud, times=3)                                         # 첫 조회가 재시도(3회)까지 모두 실패한 뒤 회복
    rep, _, _ = go(cloud)
    assert left(cloud, rep.plan_id) == []                                            # 서버·디스크·프로파일·역할·보안 그룹이 모두 지워졌다
    assert rep.passed, (rep.problems, rep.teardown_errors)


def test_the_instance_is_terminated_again_on_every_pass_until_it_is_gone(cloud):
    """종료 요청이 한 번 거부돼도(일시 오류) 다음 반복에서 다시 보낸다 — 대기만 하지 않는다."""
    real, calls = cloud.delete, {"n": 0}

    def flaky(rid, kind=None):
        if rid.startswith("i-"):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise CloudUnavailable("RequestLimitExceeded")
        return real(rid, kind)
    cloud.delete = flaky
    rep, _, _ = go(cloud)
    assert calls["n"] >= 3 and left(cloud, rep.plan_id) == [] and rep.passed, (rep.problems, rep.teardown_errors)


def test_when_the_server_can_never_be_deleted_its_dependent_resources_are_kept_and_the_hold_is_recorded(cloud):
    """리뷰 #64(3-2): 서버가 계속 남아 있거나 종료를 확인하지 못하면, 서버가 쓰는 프로파일·역할·보안 그룹·디스크를 지우지 않는다(실행 중인 서버의 SSM 접근이 끊긴다)."""
    real = cloud.delete

    def stubborn(rid, kind=None):
        if rid.startswith("i-"):
            raise CloudUnavailable("AccessDenied")
        return real(rid, kind)
    cloud.delete = stubborn
    rep, _, _ = go(cloud)
    assert not rep.passed and any(e.startswith("instance:i-") for e in rep.teardown_errors)
    remaining = {r.kind for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == rep.plan_id}
    assert {"instance", "instance_profile", "role", "security_group", "volume"} <= remaining       # 서버뿐 아니라 의존 자원도 그대로 남았다
    held = [e for e in rep.teardown_errors if e.startswith("held:")]
    assert {"volume", "instance_profile", "role", "security_group"} == {e.split(":")[1] for e in held}
    assert all(e.endswith(":server_not_terminated") for e in held)
    text = mod.report_markdown(rep, region="ap-southeast-2", started=datetime.now(timezone.utc))
    assert "정리 보류" in text and mod.mask(rep.plan_id) in text                                              # 왜 남겼는지·다음에 무엇을 할지가 보고서에 있다


def test_when_the_listing_never_recovers_the_dependent_resources_are_not_deleted_either(cloud):
    """종료를 '확인하지 못한' 경우도 종료 실패와 같다 — 조회가 끝내 안 되면 의존 자원 삭제를 시도하지 않는다(삭제 호출 0)."""
    _failing_cleanup_listing(cloud, times=None)
    real, deleted = cloud.delete, []
    cloud.delete = lambda rid, kind=None: (deleted.append(rid), real(rid, kind))[1]
    rep, _, _ = go(cloud)
    assert not rep.passed and rep.left_over == [mod.UNKNOWN_LEFT_OVER]
    assert not any(r.startswith(("sg-", "vol-")) or "ssm" in r for r in deleted)                  # 보안 그룹·디스크·역할·프로파일 삭제 호출이 없다
    assert any(e.startswith("held:") for e in rep.teardown_errors)


# ---------- #58 리뷰 R04: db_instance 조회 거부가 무관한 종류의 정리까지 막아선 안 된다 ----------
def test_a_db_instance_listing_denial_does_not_block_cleanup_of_other_kinds(cloud):
    """이 "시작 시험" 플랜은 DB를 쓰지 않는다(`security_group`·`role`·`instance_profile`·`instance`뿐). `db_instance` 종류의 조회만(RDS 권한이
    없다고 가정) 거부돼도, 그와 무관한 volume·role·instance_profile·security_group·instance는 정상적으로 지워져야 한다 — db_instance의
    불확실함이 다른 종류의 실제 결과를 삼키면 안 된다. 이 실행은 원래 DB를 안 썼으므로(`plan_kinds`에 db_instance가 없다), db_instance를
    확인 못한 건 경고로만 남고 전체 합격을 막지 않는다(D-048 C안, Moreumi 4차 재검증 — #58 리뷰 R04 2차)."""
    real = cloud.list_inventory

    def deny_db_only(kinds=None):
        if kinds is not None and "db_instance" in kinds:                  # 단독이든 다른 종류와 섞여 와도(합쳐 묻는 호출로 바뀌어도) 잡는다
            raise CloudUnavailable("AccessDenied")
        return real(kinds) if kinds is not None else real()
    cloud.list_inventory = deny_db_only
    rep, _, _ = go(cloud)
    assert rep.passed, (rep.problems, rep.teardown_errors)
    assert rep.left_over == []
    assert any(e.startswith("final_list:db_instance:") for e in rep.teardown_errors)   # 경고는 남지만(확인은 못 했다) 합격을 막지는 않는다


def test_a_db_instance_listing_denial_still_blocks_a_run_that_actually_used_a_db(cloud, monkeypatch):
    """이 실행이 DB를 썼다면(`plan_kinds`에 db_instance가 있다), db_instance 확인 실패를 경고로 넘기지 않고 여전히
    `UNKNOWN_LEFT_OVER`로 보류한다 — DB 없는 실행에 대한 완화가 DB 쓴 실행의 fail-closed 안전성까지 깨면 안 된다.
    `sweep_run()`을 직접 불러 확인한다(`go()`의 고정 플랜은 db_instance를 안 써서 이 경로를 못 탄다)."""
    real = cloud.list_inventory

    def deny_db_only(kinds=None):
        if kinds is not None and "db_instance" in kinds:
            raise CloudUnavailable("AccessDenied")
        return real(kinds) if kinds is not None else real()
    monkeypatch.setattr(cloud, "list_inventory", deny_db_only)
    clock = Clock()
    left, errors = mod.sweep_run(cloud, "plan-with-db-0001", sleep=clock.sleep, monotonic=clock.monotonic, poll=1.0,
                                 plan_kinds=["instance", "db_instance"])
    assert left == [mod.UNKNOWN_LEFT_OVER]
    assert any(e.startswith("final_list:db_instance:") for e in errors)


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

def test_a_partially_created_resource_keeps_its_id_in_the_result_the_intent_log_and_the_audit(cloud, monkeypatch):
    """리뷰 #64(3-4): 첫 생성 성공 뒤 설정·되돌리기가 함께 실패하면, '만들어지지 않았다'로 끝내지 않고 만들어진 ID를 결과·의도 기록·감사에 남긴다."""
    real = cloud.create

    def create(spec_):
        if spec_.kind == "role":
            real(spec_)                                                                   # 역할은 실제로 만들어졌다
            raise PartiallyCreated(spec_.name, "AccessDenied")                           # 뒤 설정과 되돌리기가 모두 실패했다
        return real(spec_)
    cloud.create = create
    now = datetime.now(timezone.utc)
    dep, approval, audit = prepared(now)
    intents = CreateIntentLog()
    res = mod.run_deployment(dep, cloud=cloud, ledger=mod.Ledger(), audit=audit, approval=approval, now=now, policy_version="l2-start",
                             approvers=frozenset({"owner"}), policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), intents=intents)
    assert res.status == "DEVIATION" and any(d.startswith("partial_create:") for d in res.deviations)
    role_name = next(s.name for s in dep.plan.specs if s.kind == "role")
    assert role_name in res.created                                                       # 만들어진 ID가 결과에 있다
    entry = next(e for e in intents.entries if e["kind"] == "role" and e["index"] >= 0)
    assert entry["phase"] == "deviated" and entry["resource_id"] == role_name             # 의도 기록에도 ID가 남았다(실패로 끝내지 않았다)
    assert any(e["code"] == "create_partial" for e in audit.entries)                         # 감사 기록에 복구가 필요한 상태로 남았다



def test_a_created_resource_that_lost_its_tag_is_still_reported_as_left_over_by_its_recorded_id(cloud):
    """리뷰 #64(3-3): 태그만으로 잔존을 찾으면, 태그가 빠진 자원은 '남은 것 0'으로 보인다. 생성 때 기록한 ID로도 확인한다."""
    from test_boto3_access_resources import ROLE, spec
    from server_guard.provision import SSM_POLICY_ARN
    cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    cloud.iam.untag_role(RoleName=ROLE, TagKeys=["provision-id", "env", "created-by"])          # 태그가 사라졌다(누군가 지웠거나 생성 때 빠졌다)
    clock = Clock()
    left_ids, errors = mod.sweep_run(cloud, "plan-x-1", sleep=clock.sleep, monotonic=clock.monotonic, poll=5.0, created_ids=[ROLE])
    assert ROLE in left_ids                                                                      # 태그 조회로는 안 보이지만 기록한 ID로 찾았다
    assert [r.id for r in cloud.list_inventory(["role"])] == [ROLE]                              # 태그가 없는 자원을 우리가 임의로 지우지는 않았다


def test_an_id_that_is_really_gone_is_not_reported(cloud):
    clock = Clock()
    left_ids, errors = mod.sweep_run(cloud, "plan-x-1", sleep=clock.sleep, monotonic=clock.monotonic, poll=5.0, created_ids=["sg-todo-ssm-role-gone"])
    assert left_ids == [] and not errors


def _strip_server_tag_after_creation(cloud):
    """서버가 만들어진 직후 식별 태그(`provision-id`)가 사라진 상황(누군가 지웠거나 생성 때 빠졌다)을 만든다."""
    real = cloud.create

    def create(spec_):
        rid = real(spec_)
        if spec_.kind == "instance":
            cloud.ec2.delete_tags(Resources=[rid], Tags=[{"Key": "provision-id"}])
        return rid
    cloud.create = create


def test_a_server_that_lost_its_identifying_tag_is_still_terminated_by_its_recorded_id_before_its_dependents_are_deleted(cloud):
    """자동 리뷰 #64 3차: 서버를 태그로만 찾으면 태그가 빠진 서버는 '없다'로 보여, 서버가 실행 중인데 역할·프로파일이 먼저 지워진다. 생성 때 기록한 ID도 함께 본다."""
    _strip_server_tag_after_creation(cloud)
    order, real = [], cloud.delete
    cloud.delete = lambda rid, kind=None: (order.append(rid), real(rid, kind))[1]
    rep, _, _ = go(cloud)
    instance_id = next(i for i in rep.created if i.startswith("i-"))
    assert instance_id in order, order                                                           # 태그가 없어도 기록한 ID로 종료를 시도했다
    first_dependent = next(i for i, r in enumerate(order) if not r.startswith("i-"))
    assert order.index(instance_id) < first_dependent                                            # 서버 종료가 의존 자원 삭제보다 먼저다


def test_a_server_without_its_tag_that_cannot_be_terminated_keeps_its_dependents(cloud):
    _strip_server_tag_after_creation(cloud)
    real = cloud.delete

    def stubborn(rid, kind=None):
        if rid.startswith("i-"):
            raise CloudUnavailable("AccessDenied")                                               # 태그가 없으면 실제 AWS 정책도 종료를 거부한다
        return real(rid, kind)
    cloud.delete = stubborn
    rep, _, _ = go(cloud)
    remaining = {r.id for r in cloud.list_inventory(["role", "instance_profile", "instance"])}
    dependents = [i for i in rep.created if "-ssm-role-" in i or "-ssm-profile-" in i]
    assert dependents and all(i in remaining for i in dependents)                                 # 서버가 남았으니 역할·프로파일은 지워지지 않았다
    assert any(e.startswith("held:") for e in rep.teardown_errors) and not rep.passed
    assert any(i.startswith("i-") for i in rep.left_over)                                        # 남은 서버가 보고서에 있다(태그 없이도 기록한 ID로 찾았다)


def test_every_iam_and_ec2_read_of_a_whole_run_including_the_preflight_is_allowed_by_the_start_policy(cloud):
    """자동 리뷰 #64 4차: 권한 수집 시험이 서버 생성 전 사전 점검(기본 VPC·서브넷)과 서버 생성·재확인·정리까지 **한 번의 실행 전체**를 보지 않으면 `ec2:DescribeSubnets` 같은
    누락을 CI가 놓친다. 실행 전체의 IAM·EC2 읽기 호출을 모아 정책과 대조하고, 모은 읽기 권한을 하나씩 빼면 정책 검사가 **실제로 실패하는지**(빈 검사가 아닌지)도 본다."""
    import copy
    import json
    from pathlib import Path
    from server_guard.start_policy_cases import Case, evaluate
    from botocore.exceptions import ClientError as CE
    from server_guard.port import CloudError
    policy = json.loads((Path(__file__).resolve().parents[3] / "docs/02_technical-design/policies/IAM정책-시작용-v02.json").read_text(encoding="utf-8"))
    seen: set[str] = set()

    def record(model, **kw):
        seen.add(f"{model.service_model.endpoint_prefix}:{model.name}")
    cloud.iam._inner.meta.events.register("before-call.iam", record)
    cloud.ec2.meta.events.register("before-call.ec2", record)
    try:
        mod.preflight(cloud)                                                                   # main()이 서버를 만들기 전에 하는 읽기 점검(이미지 파라미터는 moto에 없을 수 있다)
    except (CloudError, CE):
        pass
    rep, _, _ = go(cloud)
    assert rep.passed, (rep.problems, rep.teardown_errors)
    reads = sorted(a for a in seen if a.split(":")[0] in ("iam", "ec2") and a.split(":")[1].startswith(("Get", "List", "Describe")))
    assert {"ec2:DescribeSubnets", "ec2:DescribeVpcs", "iam:ListRolePolicies", "ec2:DescribeInstances"} <= set(reads), reads        # 사전 점검과 재확인·정리 읽기를 실제로 잡았다
    allowed = lambda pol, a: evaluate(pol, Case("R", a, "*", {}, "allow", "")) == "allow"
    assert [a for a in reads if not allowed(policy, a)] == []
    for a in reads:                                                                            # 변조: 이 읽기 권한을 정책에서 빼면 검사가 실패해야 한다
        weak = copy.deepcopy(policy)
        acts = weak["Statement"][0]["Action"]
        if a in acts:
            acts.remove(a)
            assert not allowed(weak, a), a


def test_the_report_masks_twelve_digit_runs_even_inside_an_id_so_tests_must_compare_the_masked_form():
    """CI에서 실제로 났던 흔들림(2026-11-28(토)): 무작위 보안 그룹 ID `sg-688484504878df29d`가 12자리 숫자를 품어 보고서에서 계정 번호로 가려졌다.
    가림은 의도된 동작(비밀·계정 번호를 기록하지 않는다)이므로, 시험이 원문 ID를 찾으면 우연에 따라 실패한다 — 가려진 모양과 비교한다."""
    rep = mod.StartCheckReport(plan_id="plan-x-1", created=["sg-688484504878df29d"], left_over=["sg-688484504878df29d"])
    text = mod.report_markdown(rep, region="ap-southeast-2", started=datetime.now(timezone.utc))
    assert "688484504878" not in text and mod.mask("sg-688484504878df29d") in text


# ---------- 실제 AWS 첫 C4 실행(2026-11-30 22:20 KST)에서 드러난 결함: RDS 읽기 권한이 없을 때 지운 뒤 확인이 「모름」으로 끝났다 ----------
def _deny_rds_describe(cloud):
    """시작용 역할은 RDS 읽기 권한이 없다 — `describe_db_instances`가 AccessDenied로 거부되는 상황. moto는 이 권한 검사를 하지 않아 기존 시험이 못 잡았다."""
    def denied(*a, **k):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "not authorized to perform: rds:DescribeDBInstances"}}, "DescribeDBInstances")
    cloud.rds.describe_db_instances = denied
    cloud.rds.get_paginator = lambda name: (_ for _ in ()).throw(ClientError({"Error": {"Code": "AccessDenied", "Message": "rds"}}, "DescribeDBInstances"))


def test_the_final_check_of_deleted_roles_and_profiles_does_not_ask_rds_when_the_plan_has_no_db(cloud):
    """지운 뒤 「생성 때 기록한 ID가 아직 있는가」를 `get(id)`로 확인하는데, `sg-…` 이름의 역할·프로파일은 종류를 몰라 DB까지 조회했다.
    RDS 권한이 없으면 AccessDenied → 「남은 자원을 모름」(`UNKNOWN_LEFT_OVER`)으로 보류돼 정리가 끝났는데도 합격하지 못했다."""
    _deny_rds_describe(cloud)
    rep, _, _ = go(cloud)
    assert not any(e.startswith("final_get:") for e in rep.teardown_errors), rep.teardown_errors
    assert mod.UNKNOWN_LEFT_OVER not in rep.left_over
    assert rep.left_over == []
    assert rep.passed, (rep.problems, rep.teardown_errors)


def test_a_role_or_profile_that_is_still_there_is_still_reported_when_the_plan_has_no_db(cloud, monkeypatch):
    """종류 힌트로 DB 조회를 피해도 **실제로 남은 자원은 여전히 잡는다**(fail-closed 유지). 지우지 못한 태그 없는 역할을 가정해 남은 자원으로 보고되는지 본다."""
    _deny_rds_describe(cloud)
    rep, dep, _ = go(cloud, keep=True)                       # 정리하지 않고 남긴다 → 만든 역할·프로파일이 모두 남아 있다
    created = list(rep.created)
    clock = Clock()
    left_ids, errors = mod.sweep_run(cloud, "no-such-plan-id", sleep=clock.sleep, monotonic=clock.monotonic, poll=1.0,
                                     created_ids=created, plan_kinds=["security_group", "role", "instance_profile", "instance"])
    named = [i for i in created if i.startswith("sg-") and not i.startswith(("sg-0", "sg-1", "sg-2", "sg-3", "sg-4", "sg-5", "sg-6", "sg-7", "sg-8", "sg-9", "sg-a", "sg-b", "sg-c", "sg-d", "sg-e", "sg-f"))] \
        or [i for i in created if "role" in i or "profile" in i]
    assert named, created
    assert all(i in left_ids for i in named), (named, left_ids, errors)       # 이름만 있는 역할·프로파일이 남아 있으면 모두 남은 자원으로 보고
    assert mod.UNKNOWN_LEFT_OVER not in left_ids


def test_a_plan_that_uses_a_db_still_asks_everything_when_checking_what_is_left(cloud):
    """DB를 쓰는(또는 모르는) 계획은 이름 충돌을 피하려고 종류를 가리지 않고 확인한다 — RDS가 거부되면 여전히 모름(fail-closed)."""
    _deny_rds_describe(cloud)
    cloud.create(ResourceSpec("role", "sg-dbuse-ssm-role-aaaa1111", dict(TAGS, **{"provision-id": "plan-db-1"}),
                              {"trust_service": "ec2.amazonaws.com"}))
    clock = Clock()
    left_ids, errors = mod.sweep_run(cloud, "plan-db-1", sleep=clock.sleep, monotonic=clock.monotonic, poll=1.0,
                                     created_ids=["sg-dbuse-ssm-role-aaaa1111"], plan_kinds=["role", "db_instance"])
    assert left_ids == [mod.UNKNOWN_LEFT_OVER] or "sg-dbuse-ssm-role-aaaa1111" in left_ids
