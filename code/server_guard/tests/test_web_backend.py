"""웹 실행 백엔드(`web_backend.py`) 시험 — 모드 선택·배포 지문 대조·정리 파이프라인 연결·aws 모드의 세션 가드.

실제 AWS를 부르지 않는다: engine은 `FakeCloud`, aws 모드는 가짜 STS·가짜 MFA 입력·가짜 세션만 쓴다.
불변 조건(머리글 `web_backend.py`)마다 시험 하나 이상을 둔다."""
from __future__ import annotations

import dataclasses
import json
from datetime import timedelta
from pathlib import Path

import pytest

from server_guard import aws_session as aws
from server_guard import web_backend as wb
from server_guard.analyzer_rules import analyze_rules
from server_guard.fake_cloud import FakeCloud
from server_guard.clock import SimClock
from server_guard.port import NotFound
from server_guard.webapp import prepare_preview, suggest_design
from server_guard.web_backend import (MODE_LABELS, CleanupBackend, DeployBackend, WebActionError, WebBackendConfigError, engine_world,
                                      make_backend, resolve_mode)

D073_DISCLOSURE = "모의 응답 · 실제 AWS 미연결 · 게이트 미실행"


# ---------------------------------------------------------------- 모드
@pytest.mark.parametrize("env,mode", [({}, "mock"), ({wb.ENV_WEB_BACKEND: ""}, "mock"), ({wb.ENV_WEB_BACKEND: "mock"}, "mock"),
                                      ({wb.ENV_WEB_BACKEND: "engine"}, "engine"), ({wb.ENV_WEB_BACKEND: "aws"}, "aws")])
def test_known_modes_resolve(env, mode):
    assert resolve_mode(env) == mode


@pytest.mark.parametrize("raw", ["prod", "AWS", "Engine", " aws", "engine ", "real", "fake", "0", "1"])
def test_unknown_mode_is_refused_not_guessed(raw):
    with pytest.raises(WebBackendConfigError):
        resolve_mode({wb.ENV_WEB_BACKEND: raw})
    with pytest.raises(WebBackendConfigError):
        make_backend({wb.ENV_WEB_BACKEND: raw})


def test_mock_mode_keeps_the_stubs_and_its_label_is_the_d073_disclosure():
    b = make_backend({})
    assert (b.mode, b.deploy, b.cleanup) == ("mock", None, None)
    assert b.label == MODE_LABELS["mock"] == D073_DISCLOSURE


def test_each_mode_label_says_what_actually_runs():
    assert "미연결" in MODE_LABELS["engine"] and "실제 게이트" in MODE_LABELS["engine"]
    assert MODE_LABELS["aws"].startswith("실제 AWS") and "실제 게이트" in MODE_LABELS["aws"]
    assert "모의" not in MODE_LABELS["engine"] + MODE_LABELS["aws"]
    assert make_backend({wb.ENV_WEB_BACKEND: "engine"}).label == MODE_LABELS["engine"]


# ---------------------------------------------------------------- 배포
def prepared_deployment(tmp_path: Path, now):
    root = tmp_path / "shop-app"
    root.mkdir()
    (root / "requirements.txt").write_text("flask\npsycopg2-binary\n", encoding="utf-8")
    (root / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\nif __name__ == '__main__':\n    app.run(port=5000)\n", encoding="utf-8")
    profile = dataclasses.asdict(analyze_rules(root))
    prepared, err = prepare_preview(profile, json.dumps(suggest_design(profile)), owner="owner", purpose="시험", now=now)
    assert prepared is not None and prepared.ok, err
    return prepared.deployment


class SpyCloud:
    """FakeCloud를 감싸 생성 호출을 센다 — 거절된 승인에서 생성이 0건인지 본다."""

    def __init__(self) -> None:
        self.inner = FakeCloud(SimClock())
        self.creates = 0

    def create(self, spec):
        self.creates += 1
        return self.inner.create(spec)

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def deploy_env(tmp_path):
    from datetime import datetime, timezone
    now = [datetime.now(timezone.utc)]
    cloud = SpyCloud()
    calls: list[str] = []

    def cloud_for(pid):
        calls.append(pid)
        return cloud
    backend = DeployBackend(cloud_for, now=lambda: now[0])
    dep = prepared_deployment(tmp_path, now[0])
    backend.remember(dep)
    backend.connect(dep.plan.plan_id, "arn:aws:iam::123456789012:role/sg-start-test")
    return backend, dep, cloud, calls, now


def test_matching_digest_runs_the_gate_and_creates_the_plan(deploy_env):
    backend, dep, cloud, calls, _ = deploy_env
    out = backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert out.verdict == "ALLOW" and out.status == "created"
    assert len(out.created) == len(dep.plan.specs) and cloud.creates >= len(dep.plan.specs)


def _flip(c: str) -> str:
    return "0" if c != "0" else "1"


@pytest.mark.parametrize("tamper", [
    lambda d: d[:-1] + _flip(d[-1]),            # 마지막 글자 하나
    lambda d: _flip(d[0]) + d[1:],              # 첫 글자 하나
    lambda d: d[:8],                            # 화면에 보이는 앞 8자만
    lambda d: d + "0",                          # 뒤에 한 글자 더
    lambda d: "",                               # 빈 값
    lambda d: d.upper() if d != d.upper() else d.lower(),   # 대소문자만 다름
])
def test_a_digest_that_differs_by_even_one_character_creates_nothing(deploy_env, tamper):
    backend, dep, cloud, calls, _ = deploy_env
    bad = tamper(dep.digest)
    assert bad != dep.digest
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", bad, True)
    assert e.value.status == 400
    assert cloud.creates == 0 and calls == []                 # 클라우드 연결조차 만들지 않았다
    out = backend.submit(dep.plan.plan_id, "approve", dep.digest, True)   # 거절은 계획을 태우지 않는다 — 맞는 지문은 그 뒤에도 통과
    assert out.verdict == "ALLOW"


def test_an_unknown_plan_id_is_refused_without_touching_the_cloud(deploy_env):
    backend, dep, cloud, calls, _ = deploy_env
    backend.connect("plan-not-prepared", "arn:aws:iam::123456789012:role/sg-start-test")
    with pytest.raises(WebActionError) as e:
        backend.submit("plan-not-prepared", "approve", dep.digest, True)   # 다른 계획의 맞는 지문이어도
    assert e.value.status == 404 and cloud.creates == 0 and calls == []


def test_an_expired_request_creates_nothing(deploy_env):
    backend, dep, cloud, calls, now = deploy_env
    now[0] = dep.expires_at
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e.value.status == 400 and cloud.creates == 0 and calls == []


def test_fee_confirmation_and_connection_are_required(deploy_env, tmp_path):
    backend, dep, cloud, calls, _ = deploy_env
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, False)
    assert e.value.status == 400
    other = DeployBackend(lambda pid: cloud)
    other.remember(dep)
    with pytest.raises(WebActionError) as e2:
        other.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e2.value.status == 400 and cloud.creates == 0


def test_a_plan_runs_only_once(deploy_env):
    backend, dep, cloud, calls, _ = deploy_env
    backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    made = cloud.creates
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e.value.status == 409 and cloud.creates == made
    with pytest.raises(WebActionError):
        backend.submit(dep.plan.plan_id, "resume", "", False)        # 실행한 계획을 다시 열어 두 번째 승인으로 가지 못한다


def test_a_held_plan_is_not_executed(deploy_env):
    backend, dep, cloud, calls, _ = deploy_env
    backend.submit(dep.plan.plan_id, "hold", "", False)
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e.value.status == 409 and cloud.creates == 0


def test_a_cloud_session_failure_creates_nothing_and_does_not_echo_the_error_text(tmp_path):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)

    def broken(pid):
        raise aws.SessionConfigError("arn:aws:iam::123456789012:role/secret-ish 123456")
    backend = DeployBackend(broken, now=lambda: now)
    dep = prepared_deployment(tmp_path, now)
    backend.remember(dep)
    backend.connect(dep.plan.plan_id, "arn:aws:iam::123456789012:role/sg-start-test")
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e.value.status == 503 and "123456789012" not in e.value.message and "123456" not in e.value.message


def test_a_disabled_deploy_refuses_connect_and_approve(tmp_path):
    backend = DeployBackend(None)
    with pytest.raises(WebActionError) as e:
        backend.connect("p", "arn:aws:iam::123456789012:role/sg-start-test")
    assert e.value.status == 409


# ---------------------------------------------------------------- 정리(engine)
def engine_cleanup():
    worlds = {}

    def world_for(pid):
        worlds[pid] = engine_world(pid)
        return worlds[pid]
    return CleanupBackend(world_for), worlds


def test_the_cleanup_plan_lists_only_test_tagged_resources():
    cb, worlds = engine_cleanup()
    s = cb.session("p1")
    cloud, _ = worlds["p1"]
    for it in s.items:
        assert cloud.get(it.resource_id, it.kind).tags.get("env") == "test"
    prod = [r.id for r in cloud.list_inventory() if r.tags.get("env") == "prod"]
    assert prod and not ({it.resource_id for it in s.items} & set(prod))
    assert cb.deletes(s), "가상 무대에는 삭제 후보(방치 볼륨)가 있어야 한다"


def test_approval_needs_the_check_and_a_finished_backup():
    cb, _ = engine_cleanup()
    with pytest.raises(WebActionError) as e:
        cb.submit("p2", "approve", False, "initial")
    assert e.value.status == 400
    with pytest.raises(WebActionError) as e2:
        cb.submit("p2", "approve", True, "initial")
    assert e2.value.status == 409
    assert cb.session("p2").results == {}


def test_backup_then_approval_runs_the_pipeline_and_deletion_is_confirmed_by_the_cloud():
    cb, worlds = engine_cleanup()
    cb.backup("p3")
    s = cb.session("p3")
    assert s.backup == "done" and cb.snapshot_ids(s)
    cb.submit("p3", "approve", True, "initial")
    cloud, _ = worlds["p3"]
    deleted = [r for r in s.results.values() if r.action == "delete" and r.outcome == "EXECUTED"]
    assert deleted
    for r in deleted:
        with pytest.raises(NotFound):
            cloud.get(r.resource_id, r.kind)
    rows = {row["resource"]: row for row in cb.result_rows(s)}
    for r in deleted:
        assert rows[wb.display_name(r)]["status"] == "삭제 확인 완료"
    held = [r for r in s.results.values() if r.outcome == "HELD"]          # 데이터가 있는 로그 그룹은 게이트가 사람 결정으로 보류한다
    assert held and all(rows[wb.display_name(r)]["status"] == "보류 · 실행 안 함" for r in held)
    assert all("실패" not in rows[wb.display_name(r)]["status"] for r in held)   # 보류를 「실패」로 부르지 않는다(재시도 화면으로 보내지 않음)
    assert s.pipeline.audit.verify() == [] or not s.pipeline.audit.verify()


def test_deleted_is_not_reported_while_the_cloud_still_returns_the_resource():
    cb, worlds = engine_cleanup()
    cb.backup("p4")
    cb.submit("p4", "approve", True, "initial")
    s = cb.session("p4")
    r = next(r for r in s.results.values() if r.action == "delete" and r.outcome == "EXECUTED")

    class StillThere:
        state = "deleting"
    real_get = s.cloud.get
    s.cloud.get = lambda rid, kind=None: StillThere() if rid == r.resource_id else real_get(rid, kind)   # 삭제 요청 뒤에도 아직 조회되는 경우
    rows = {row["resource"]: row for row in cb.result_rows(s)}
    assert rows[wb.display_name(r)]["status"] == "삭제 확인 중"
    for _ in range(5):                                        # 몇 번을 다시 물어도 조회 횟수로 완료가 되지 않는다
        rows = {row["resource"]: row for row in cb.result_rows(s)}
    assert rows[wb.display_name(r)]["status"] == "삭제 확인 중"


def test_approval_applies_only_to_targets_shown_when_approving():
    cb, worlds = engine_cleanup()
    s = cb.session("p5")
    cb.backup("p5")
    cloud, clock = worlds["p5"]
    fake = cloud._inner if hasattr(cloud, "_inner") else cloud.inner
    late = fake.add_volume(tags={"env": "test"}, age=timedelta(days=20))   # 승인 화면 뒤에 나타난 새 후보
    cb.submit("p5", "approve", True, "initial")
    assert late not in {it.resource_id for it in s.items}
    assert fake.get(late) is not None                          # 승인하지 않은 대상은 지워지지 않았다
    late_results = [r for r in s.pipeline.results if r.resource_id == late]
    assert all(r.outcome != "EXECUTED" for r in late_results)


def test_a_held_cleanup_is_not_executed_and_a_second_initial_approval_is_refused():
    cb, _ = engine_cleanup()
    cb.backup("p6")
    cb.submit("p6", "hold", False, "initial")
    with pytest.raises(WebActionError) as e:
        cb.submit("p6", "approve", True, "initial")
    assert e.value.status == 409 and cb.session("p6").results == {}
    cb.submit("p6", "resume", False, "initial")
    cb.submit("p6", "approve", True, "initial")
    with pytest.raises(WebActionError) as e2:
        cb.submit("p6", "approve", True, "initial")
    assert e2.value.status == 409


def test_a_gate_denial_is_shown_as_a_failure_that_leads_to_re_review():
    from server_guard.pipeline import StepResult
    cb, _ = engine_cleanup()
    s = cb.session("p10")
    it = cb.deletes(s)[0]
    s.results[it.resource_id] = StepResult(it.resource_id, it.kind, it.label, it.action, "DENIED", "no_backup")
    row = next(r for r in cb.result_rows(s) if r["resource"] == wb.display_name(it))
    assert row["status"] == "실행 실패 · 자원 남아 있음" and "no_backup" in row["detail"]


def test_a_failed_restore_check_fails_the_backup_and_blocks_approval():
    def corrupt_world(pid):
        cloud, clock = engine_world(pid)
        fake = cloud._inner
        for v in [r for r in fake.list_inventory() if r.kind == "volume" and r.tags.get("env") == "test" and getattr(r, "state", "") == "available"]:
            fake.seed_snapshot(v.id, age=timedelta(hours=2), corrupted=True)
        return cloud, clock
    cb = CleanupBackend(corrupt_world)
    cb.backup("p8")
    s = cb.session("p8")
    assert s.backup == "failed"
    with pytest.raises(WebActionError) as e:
        cb.submit("p8", "approve", True, "initial")
    assert e.value.status == 409 and s.results == {}


def test_an_unexpected_error_during_backup_never_leaves_it_loading():
    cb, _ = engine_cleanup()
    s = cb.session("p9")

    def boom(item):
        raise RuntimeError("예상 못 한 오류")
    s.pipeline._prepare_backup = boom
    cb.backup("p9")
    assert s.backup == "failed" and s.error == "RuntimeError" and not s.running


def test_an_expired_cloud_session_stops_before_reading_the_world():
    reads = []

    def expired():
        raise aws.SessionExpired("만료")
    cb = CleanupBackend(lambda pid: reads.append(pid) or engine_world(pid), before_call=expired)
    with pytest.raises(WebActionError) as e:
        cb.session("p7")
    assert e.value.status == 503 and reads == []


# ---------------------------------------------------------------- aws 모드(가짜 STS·가짜 입력만)
ROLE = "arn:aws:iam::123456789012:role/sg-cleanup-test"
START_ROLE = "arn:aws:iam::123456789012:role/sg-start-test"
MFA = "arn:aws:iam::123456789012:mfa/sg-tester"
ACCT = "123456789012"


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kw):
        from datetime import datetime, timezone
        self.calls.append(kw)
        return {"Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": "S" * 40, "SessionToken": "T",
                                "Expiration": datetime.now(timezone.utc) + timedelta(hours=1)},
                "AssumedRoleUser": {"Arn": "arn:aws:sts::123456789012:assumed-role/sg-cleanup-test/server-guard-l2"}}


class Prompt:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return "123456"


@pytest.fixture(autouse=True)
def no_real_profiles(monkeypatch):
    """프로파일 이름만 받고 실제 `~/.aws` 설정은 읽지 않는다(`test_aws_session.py`와 같은 방식)."""
    real = aws.boto3.Session

    def fake(*args, profile_name=None, **kwargs):
        return real(*args, **kwargs)
    monkeypatch.setattr(aws.boto3, "Session", fake)


def aws_env(**over):
    env = {wb.ENV_WEB_BACKEND: "aws", aws.ENV_ALLOW_REAL: "1", aws.ENV_ROLE_ARN: ROLE, aws.ENV_MFA_SERIAL: MFA, aws.ENV_ACCOUNT: ACCT,
           aws.ENV_PROFILE: "sg-tester", aws.ENV_REGION: "ap-southeast-2"}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


@pytest.mark.parametrize("missing", [aws.ENV_ALLOW_REAL, aws.ENV_ROLE_ARN, aws.ENV_MFA_SERIAL, aws.ENV_ACCOUNT, aws.ENV_PROFILE])
def test_aws_mode_without_approval_or_settings_stops_before_the_mfa_prompt(missing):
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises((aws.RealCallNotApproved, aws.SessionConfigError)):
        make_backend(aws_env(**{missing: None}), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


@pytest.mark.parametrize("over", [{aws.ENV_REGION: "ap-northeast-2"}, {aws.ENV_ROLE_ARN: "arn:aws:iam::123456789012:role/admin"},
                                  {aws.ENV_ACCOUNT: "999999999999"}, {aws.ENV_ALLOW_REAL: "true"}])
def test_aws_mode_outside_the_approved_scope_stops_before_the_mfa_prompt(over):
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises((aws.RealCallNotApproved, aws.SessionConfigError)):
        make_backend(aws_env(**over), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


def test_aws_mode_with_approval_asks_mfa_once_and_keeps_deploy_closed_without_start_approval():
    prompt, sts = Prompt(), FakeSts()
    b = make_backend(aws_env(), token_provider=prompt, sts=sts)
    assert b.mode == "aws" and b.label == MODE_LABELS["aws"]
    assert prompt.calls == 1 and len(sts.calls) == 1 and sts.calls[0]["RoleArn"] == ROLE
    assert b.deploy is not None and not b.deploy.enabled
    with pytest.raises(WebActionError) as e:
        b.deploy.connect("p", START_ROLE)
    assert e.value.status == 409


def test_aws_mode_deploy_uses_the_start_role_session_per_plan_and_checks_the_role(tmp_path):
    prompt, sts = Prompt(), FakeSts()
    made = []

    def session_factory(*, plan_id, token_provider, sts, env):
        made.append(plan_id)
        raise aws.SessionConfigError("역할 맡기 실패: AccessDenied")    # 실제로 맡지 않는다 — 계획 ID로 세션을 만들려 했는지만 본다
    b = make_backend(aws_env(**{aws.ENV_ALLOW_START: "1", aws.ENV_START_ROLE_ARN: START_ROLE}), token_provider=prompt, sts=sts,
                     session_factory=session_factory)
    assert b.deploy.enabled
    with pytest.raises(WebActionError) as e:
        b.deploy.connect("p", "arn:aws:iam::123456789012:role/other-role")
    assert e.value.status == 400 and "other-role" not in e.value.message and ACCT not in e.value.message
    from datetime import datetime, timezone
    dep = prepared_deployment(tmp_path, datetime.now(timezone.utc))
    b.deploy.remember(dep)
    b.deploy.connect(dep.plan.plan_id, START_ROLE)
    with pytest.raises(WebActionError) as e2:
        b.deploy.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e2.value.status == 503 and made == [dep.plan.plan_id]


def test_aws_mode_start_approval_without_a_start_role_is_refused():
    with pytest.raises(aws.SessionConfigError):
        make_backend(aws_env(**{aws.ENV_ALLOW_START: "1"}), token_provider=Prompt(), sts=FakeSts())
