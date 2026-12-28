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


def test_a_shallow_restore_check_fails_the_backup_and_blocks_approval():
    """기준 목록이 없는 볼륨은 얕은 검사만 성공한다 — 게이트가 보류할 삭제이므로 백업 단계에서 끝내고 승인을 받지 않는다(D-067 ②)."""
    def shallow_world(pid):
        cloud, clock = engine_world(pid)
        for v in [r for r in cloud._inner._resources.values() if r.kind == "volume"]:
            v.data_manifest = None
        for r in cloud._inner._resources.values():
            if r.kind == "snapshot":
                r.manifest = r.reference = None
        return cloud, clock
    cb = CleanupBackend(shallow_world)
    cb.backup("p9")
    s = cb.session("p9")
    assert cb.deletes(s) and s.backup == "failed"
    with pytest.raises(WebActionError) as e:
        cb.submit("p9", "approve", True, "initial")
    assert e.value.status == 409 and s.results == {}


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

    def boom(*args, **kwargs):
        raise RuntimeError("예상 못 한 오류")
    s.pipeline.verifier.status = boom                               # 백업 단계 안에서 예상 못 한 오류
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


STATE = {"dir": None}


@pytest.fixture(autouse=True)
def aws_state_dir(tmp_path):
    """aws 모드의 기록 폴더(시험마다 새 임시 폴더)."""
    STATE["dir"] = tmp_path / "web-state"
    yield STATE["dir"]
    STATE["dir"] = None


def aws_env(**over):
    env = {wb.ENV_WEB_BACKEND: "aws", aws.ENV_ALLOW_REAL: "1", aws.ENV_ROLE_ARN: ROLE, aws.ENV_MFA_SERIAL: MFA, aws.ENV_ACCOUNT: ACCT,
           aws.ENV_PROFILE: "sg-tester", aws.ENV_REGION: "ap-southeast-2", wb.ENV_WEB_STATE_DIR: str(STATE["dir"])}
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


@pytest.mark.parametrize("extra", [{}, {aws.ENV_ALLOW_START: "1"}, {aws.ENV_ALLOW_START: "1", aws.ENV_START_ROLE_ARN: START_ROLE}])
def test_aws_mode_keeps_deploy_closed_until_a_recovery_role_exists(extra):
    """#200 2차 리뷰 ③: 정리용 역할(v03)은 인스턴스 프로파일·RDS를 읽지 못해, 표준 SSM 배포가 중간에 끊기면 재시작 복구를 끝낼 수 없다.
    복구 역할이 준비될 때까지 aws 모드 배포는 시작용 승인 표시가 있어도 닫는다(fail-closed). 시작용 MFA는 묻지 않는다."""
    prompt, sts = Prompt(), FakeSts()
    b = make_backend(aws_env(**extra), token_provider=prompt, sts=sts)
    assert prompt.calls == 1 and len(sts.calls) == 1 and sts.calls[0]["RoleArn"] == ROLE    # 정리용 세션 하나뿐
    assert not b.deploy.enabled
    with pytest.raises(WebActionError) as e:
        b.deploy.connect("p", START_ROLE)
    assert e.value.status == 409 and "복구" in e.value.message
    lines = (STATE["dir"] / "web_audit.jsonl").read_text(encoding="utf-8")
    assert '"deploy_enabled": false' in lines


# ---------------------------------------------------------------- #200 자동 리뷰 필수 보완(대상 73b576e9)
# ① aws 모드의 영속 감사·의도 기록, 시작 때 복구, 확정 못 하면 새 실행 차단, 저장할 수 없으면 시작하지 않음
def test_aws_mode_without_a_state_dir_stops_before_the_mfa_prompt():
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises(WebBackendConfigError):
        make_backend(aws_env(**{wb.ENV_WEB_STATE_DIR: None}), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


def test_aws_mode_with_a_read_only_state_dir_stops_before_the_mfa_prompt(tmp_path):
    import os as _os
    ro = tmp_path / "read-only"
    ro.mkdir()
    _os.chmod(ro, 0o500)                                            # 폴더는 있지만 쓸 수 없다
    try:
        if _os.access(ro, _os.W_OK):
            pytest.skip("이 환경(관리자 권한 등)에서는 쓰기 금지를 만들 수 없다")
        prompt, sts = Prompt(), FakeSts()
        with pytest.raises(WebBackendConfigError):                  # 기록을 열기 전에 쓰기 시험에서 분명한 사유로 멈춘다
            make_backend(aws_env(**{wb.ENV_WEB_STATE_DIR: str(ro)}), token_provider=prompt, sts=sts)
        assert prompt.calls == 0 and sts.calls == []
    finally:
        _os.chmod(ro, 0o700)


def test_aws_mode_with_an_unwritable_state_dir_stops_before_the_mfa_prompt(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")                     # 파일 자리라 폴더를 만들 수 없다
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises(WebBackendConfigError):
        make_backend(aws_env(**{wb.ENV_WEB_STATE_DIR: str(blocker / "state")}), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


@pytest.mark.parametrize("name", ["web_cleanup_intents.json", "web_backup_intents.json", "web_audit.jsonl"])
def test_aws_mode_with_an_unreadable_record_stops_before_the_mfa_prompt(name):
    STATE["dir"].mkdir(parents=True)
    (STATE["dir"] / name).write_text("{깨진 기록\n" if name.endswith(".json") else "{깨진 줄}\n{}\n", encoding="utf-8")
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises(Exception) as e:
        make_backend(aws_env(), token_provider=prompt, sts=sts)
    assert type(e.value).__name__ in ("IntentLogUnreadable", "IntentLogCorrupt", "AuditLogCorrupt")
    assert prompt.calls == 0 and sts.calls == []


def test_aws_mode_keeps_audit_and_intents_in_files_and_records_the_start():
    from server_guard.audit import FileAuditLog
    b = make_backend(aws_env(), token_provider=Prompt(), sts=FakeSts())
    assert isinstance(b.cleanup.audit, FileAuditLog)
    assert b.cleanup.intents_path == STATE["dir"] / "web_cleanup_intents.json"
    assert b.cleanup.backup_intents_path == STATE["dir"] / "web_backup_intents.json"
    lines = (STATE["dir"] / "web_audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert any('"web_server_started"' in ln and b.instance in ln for ln in lines)
    from types import SimpleNamespace
    item = SimpleNamespace(kind="instance", action="stop")
    assert not b.cleanup.allow(item, SimpleNamespace(tags={"env": "test", "provision-id": "plan-a"}))


def durable_cleanup(state_dir, world_for=None, tag="srv1"):
    from server_guard.audit import FileAuditLog
    clock = SimClock()
    return CleanupBackend(world_for or engine_world, audit=FileAuditLog(state_dir / "web_audit.jsonl", clock.now),
                          intents_path=state_dir / "web_cleanup_intents.json", request_tag=tag)


def test_a_durable_cleanup_writes_intents_and_audit_to_files(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb = durable_cleanup(tmp_path)
    cb.backup("p1")
    cb.submit("p1", "approve", True, "initial")
    entries = DurableIntentLog(tmp_path / "web_cleanup_intents.json").to_list()
    assert entries and all(e["phase"] != "intent" for e in entries) and all(e["request_id"].startswith("web-srv1-p1") for e in entries)
    text = (tmp_path / "web_audit.jsonl").read_text(encoding="utf-8")
    assert '"executed"' in text and '"stopped"' in text


def test_after_a_restart_a_leftover_delete_intent_is_resolved_and_an_unknown_one_blocks_new_work(tmp_path):
    from server_guard.executor import DurableIntentLog
    from server_guard.port import CloudUnavailable
    DurableIntentLog(tmp_path / "web_cleanup_intents.json").claim("web-old-p1-0001", "delete", "vol-gone")
    DurableIntentLog(tmp_path / "web_cleanup_intents.json").claim("web-old-p1-0002", "delete", "vol-unreadable")

    class Reader:
        def get(self, rid, kind=None):
            if rid == "vol-gone":
                raise NotFound(rid)
            raise CloudUnavailable(rid)
    cb = durable_cleanup(tmp_path, tag="srv2")
    out = cb.recover(Reader())
    assert out == {"web-old-p1-0001": "RECOVERED_EXECUTED", "web-old-p1-0002": "UNKNOWN"}
    assert "web-old-p1-0001" in cb.ledger.spent
    cb.session("p2")
    with pytest.raises(WebActionError) as e:                       # 확정하지 못한 이전 삭제가 있으면 백업(실제 변경)부터 막는다
        cb.backup("p2")
    assert e.value.status == 409 and cb.session("p2").backup == "idle"
    assert '"resumed"' in (tmp_path / "web_audit.jsonl").read_text(encoding="utf-8")


def test_a_pending_delete_intent_in_the_file_blocks_new_approvals(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb = durable_cleanup(tmp_path)
    cb.backup("p3")
    DurableIntentLog(tmp_path / "web_cleanup_intents.json").claim("web-other-0001", "delete", "vol-x")   # 다른 실행이 남긴 결과 모를 삭제
    with pytest.raises(WebActionError) as e:
        cb.submit("p3", "approve", True, "initial")
    assert e.value.status == 409 and cb.session("p3").results == {}


def test_an_unresolved_deployment_blocks_new_deployments_before_any_session(tmp_path):
    from datetime import datetime, timezone
    from server_guard.provision import FileIntentLog
    path = tmp_path / "web_create_intents.json"
    FileIntentLog(path).claim("plan-died-mid-way", 3)               # 지난 실행이 시작만 하고 끝내지 못한 배포
    calls = []
    backend = DeployBackend(lambda pid: calls.append(pid), intents_factory=lambda: FileIntentLog(path))
    dep = prepared_deployment(tmp_path, datetime.now(timezone.utc))
    backend.remember(dep)
    backend.connect(dep.plan.plan_id, START_ROLE)
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e.value.status == 409 and calls == []                    # MFA(세션 생성)조차 묻지 않는다


def test_aws_startup_recovers_leftovers_with_a_read_only_cloud_before_serving():
    from server_guard.executor import DurableIntentLog
    STATE["dir"].mkdir(parents=True)
    DurableIntentLog(STATE["dir"] / "web_cleanup_intents.json").claim("web-old-0001", "delete", "vol-still-there")
    read = []

    class Reader:
        def get(self, rid, kind=None):
            read.append(rid)
            return object()                                          # 아직 있다 → 그 승인은 닫고 새 승인 필요
    b = make_backend(aws_env(), token_provider=Prompt(), sts=FakeSts(), recovery_cloud=lambda session: Reader())
    assert read == ["vol-still-there"]
    assert DurableIntentLog(STATE["dir"] / "web_cleanup_intents.json").pending() == []
    assert b.cleanup.blocked_reason() is None and "web-old-0001" in b.cleanup.ledger.spent


@pytest.mark.parametrize("days, outcome, phase", [(7, "RECOVERED_EXECUTED", "done"), (None, "NEW_APPROVAL_REQUIRED", "closed")])
def test_aws_startup_settles_a_retention_intent_left_in_the_web_intents_file(days, outcome, phase):
    """운영 화면의 보존 기간 설정(D-089 ④)은 정리와 같은 의도 기록 파일에 선점한다 — 쓰다 죽으면 서버 시작 복구가 그 파일을 읽어
    값만 보고 확정한다(쓰지 않는다). 확정 전에는 새 조치를 막고, 확정 뒤에는 막지 않는다."""
    from datetime import datetime, timezone
    from server_guard.executor import RETENTION_ACTION, DurableIntentLog
    from server_guard.model import LogGroup
    STATE["dir"].mkdir(parents=True)
    path = STATE["dir"] / wb.CLEANUP_INTENTS_FILE
    DurableIntentLog(path).claim("web-old-0002", RETENTION_ACTION, "/aws/lambda/guard-test-fn")
    read, writes = [], []

    class Reader:
        def get(self, rid, kind=None):
            read.append(rid)
            return LogGroup(rid, {}, datetime.now(timezone.utc), retention_days=days)

        def set_log_retention(self, group, d):
            writes.append(group)
    b = make_backend(aws_env(), token_provider=Prompt(), sts=FakeSts(), recovery_cloud=lambda session: Reader())
    assert read == ["/aws/lambda/guard-test-fn"] and writes == []
    assert [e["phase"] for e in DurableIntentLog(path).to_list()] == [phase]
    assert b.cleanup.blocked_reason() is None
    resumed = [e for e in b.cleanup.audit.entries if e["event"] == "resumed" and e["request_id"] == "web-old-0002"]
    assert [e["code"] for e in resumed] == [outcome]


# ② 서버 인스턴스·모드 대조
def test_the_client_must_name_this_servers_mode_and_instance_outside_mock():
    b = make_backend({wb.ENV_WEB_BACKEND: "engine"})
    b.check_client("engine", b.instance)
    for mode, inst in [(None, None), ("engine", None), (None, b.instance), ("mock", b.instance), ("engine", "0" * 16), ("aws", b.instance)]:
        with pytest.raises(WebActionError) as e:
            b.check_client(mode, inst)
        assert e.value.status == 409
    m = make_backend({})
    m.check_client(None, None)                                       # mock은 기존 스텁과 같이 없어도 된다
    with pytest.raises(WebActionError):
        m.check_client("aws", m.instance)                            # 보냈다면 맞아야 한다
    assert make_backend({}).instance != m.instance                   # 시작할 때마다 새 ID


# ③ 정리용 정책 v03과 aws 화면 범위 일치
def test_aws_scope_only_offers_what_the_v03_policy_allows():
    cloud, clock = engine_world("p-scope")
    fake = cloud._inner
    temp = fake.add_volume(tags={"env": "test", "purpose": "restore-check"}, age=timedelta(days=15))
    allowed = wb._ScopedProposer(allow=wb.v03_allows).propose(cloud, clock.now(), set())
    plain = wb._ScopedProposer().propose(cloud, clock.now(), set())
    assert ("volume", "delete", temp) in {(it.kind, it.action, it.resource_id) for it in allowed}
    assert all(it.kind != "log_group" for it in allowed)            # 로그 그룹 삭제는 정책에 없다
    assert all(not (it.kind == "volume" and it.action == "delete" and fake.get(it.resource_id).tags.get("purpose") != "restore-check")
               for it in allowed)
    assert any(it.kind == "instance" and it.action == "stop" for it in allowed)
    assert len(plain) > len(allowed)                                 # engine(가상 환경)은 범위를 좁히지 않는다


@pytest.mark.parametrize("kind,action,tags,ok", [
    ("instance", "stop", {"env": "test"}, True),
    ("instance", "start", {"env": "test"}, True),                    # 되돌리기(D-089): 같은 문장 StopStartOnlyEnvTestInstances
    ("volume", "start", {"env": "test"}, False),
    ("volume", "delete", {"env": "test", "purpose": "restore-check"}, True),
    ("volume", "delete", {"env": "test"}, False),
    ("volume", "delete", {"env": "test", "purpose": "other"}, False),
    ("log_group", "delete", {"env": "test"}, False),
    ("instance", "delete", {"env": "test"}, False),
    ("snapshot", "delete", {"env": "test", "purpose": "restore-check"}, False),
])
def test_v03_allows_matches_the_policy_statements(kind, action, tags, ok):
    from server_guard.pipeline import Item

    class R:
        pass
    r = R()
    r.tags = tags
    assert wb.v03_allows(Item("x", kind, "cleanup", action, "r", (), "rule"), r) is ok


def test_the_v03_scope_follows_the_policy_file():
    """정책 파일이 바뀌면(예: 일반 볼륨 삭제 허용) 이 범위도 다시 정해야 한다 — 파일의 해당 문장이 그대로인지 고정한다."""
    import json as _json
    root = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
    for name in ("IAM정책-v03.json", "IAM정책-v03-r1.json"):
        st = {s["Sid"]: s for s in _json.loads((root / name).read_text(encoding="utf-8"))["Statement"]}
        assert st["DeleteOnlyRestoreCheckTempVolumes"]["Condition"]["StringEquals"]["aws:ResourceTag/purpose"] == "restore-check"
        assert st["DenyDeleteVolumeExceptRestoreCheckTemp"]["Effect"] == "Deny"
        assert "ec2:StopInstances" in st["StopStartOnlyEnvTestInstances"]["Action"]
        assert "ec2:StartInstances" in st["StopStartOnlyEnvTestInstances"]["Action"]          # v03_allows의 start(되돌리기)가 기대는 문장
        assert st["StopStartOnlyEnvTestInstances"]["Condition"]["StringEquals"]["aws:ResourceTag/env"] == "test"
        assert not any("logs:DeleteLogGroup" in (s.get("Action") if isinstance(s.get("Action"), list) else [s.get("Action")])
                       for s in st.values() if s["Effect"] == "Allow")


# ④ 실행 중 보류·재개 거부
def test_hold_and_resume_are_refused_while_a_background_cleanup_runs():
    import threading
    gate = threading.Event()
    cb = CleanupBackend(engine_world, background=True)
    cb.backup("p-bg")
    for _ in range(500):
        if not cb.session("p-bg").running:
            break
        gate.wait(0.01)
    s = cb.session("p-bg")
    assert s.backup == "done"
    real_run = s.pipeline.run
    started = threading.Event()

    def slow_run():
        started.set()
        gate.wait(5)
        return real_run()
    s.pipeline.run = slow_run
    cb.submit("p-bg", "approve", True, "initial")
    assert started.wait(5) and s.running
    try:
        for action in ("hold", "resume"):
            with pytest.raises(WebActionError) as e:
                cb.submit("p-bg", action, False, "initial")
            assert e.value.status == 409
        assert s.approval == "approved"
    finally:
        gate.set()


def test_deploy_hold_and_resume_are_refused_while_executing(tmp_path):
    import threading
    from datetime import datetime, timezone
    entered, release = threading.Event(), threading.Event()
    cloud = SpyCloud()

    def slow_cloud(pid):
        entered.set()
        release.wait(5)
        return cloud
    backend = DeployBackend(slow_cloud)
    dep = prepared_deployment(tmp_path, datetime.now(timezone.utc))
    backend.remember(dep)
    backend.connect(dep.plan.plan_id, START_ROLE)
    t = threading.Thread(target=lambda: backend.submit(dep.plan.plan_id, "approve", dep.digest, True))
    t.start()
    try:
        assert entered.wait(5)
        for action in ("hold", "resume"):
            with pytest.raises(WebActionError) as e:
                backend.submit(dep.plan.plan_id, action, "", False)
            assert e.value.status == 409
    finally:
        release.set()
        t.join(10)


# ⑤ 세션 생성(MFA) 뒤 만료 재검사
def test_an_approval_that_expires_while_waiting_for_mfa_creates_nothing(tmp_path):
    from datetime import datetime, timezone
    now = [datetime.now(timezone.utc)]
    cloud = SpyCloud()
    dep = prepared_deployment(tmp_path, now[0])

    def mfa_then_late(pid):
        now[0] = dep.expires_at + timedelta(seconds=1)              # 사람이 MFA를 입력하는 동안 만료 시각이 지났다
        return cloud
    backend = DeployBackend(mfa_then_late, now=lambda: now[0])
    backend.remember(dep)
    backend.connect(dep.plan.plan_id, START_ROLE)
    with pytest.raises(WebActionError) as e:
        backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert e.value.status == 400 and cloud.creates == 0
    assert backend.audit.entries == []                               # 게이트까지 가지 않았다


def test_the_gate_sees_the_time_after_the_mfa_prompt(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    now = [datetime.now(timezone.utc)]
    cloud = SpyCloud()
    dep = prepared_deployment(tmp_path, now[0])
    later = now[0] + timedelta(minutes=5)

    def mfa(pid):
        now[0] = later
        return cloud
    seen = {}
    real = wb.run_deployment

    def spy(*a, **kw):
        seen["now"], seen["issued"] = kw["now"], kw["approval"].issued_at
        return real(*a, **kw)
    monkeypatch.setattr(wb, "run_deployment", spy)
    backend = DeployBackend(mfa, now=lambda: now[0])
    backend.remember(dep)
    backend.connect(dep.plan.plan_id, START_ROLE)
    backend.submit(dep.plan.plan_id, "approve", dep.digest, True)
    assert seen == {"now": later, "issued": later}


# ---------------------------------------------------------------- #200 2차 자동 리뷰 필수 보완(대상 f3acb9a9)
# ① 백업 호출(스냅샷 생성·복원 검사용 임시 볼륨)도 호출 전에 영속 의도·감사를 남기고, 재시작 때 확정한다
class WatchedCloud:
    """정책 래퍼를 감싸, 과금 호출(스냅샷 생성·복원 검사) 직전에 의도·감사 파일에 그 호출이 이미 적혀 있는지 본다."""

    def __init__(self, inner, state_dir):
        self.inner, self.state_dir, self.checked = inner, state_dir, []

    def _pending(self):
        from server_guard.executor import DurableIntentLog
        return DurableIntentLog(self.state_dir / "web_backup_intents.json").pending()

    def create_snapshot(self, volume_id, tags=None):
        pend = [e for e in self._pending() if e["action"] == "snapshot" and e["resource_id"] == volume_id]
        audit = (self.state_dir / "web_audit.jsonl").read_text(encoding="utf-8")
        assert pend and pend[0]["request_id"] == tags["cleanup-request-id"] and pend[0]["request_id"] in audit
        self.checked.append(("snapshot", volume_id))
        return self.inner.create_snapshot(volume_id, tags)

    def start_restore_check(self, snapshot_id):
        pend = [e for e in self._pending() if e["action"] == "restore_check" and e["resource_id"] == snapshot_id]
        assert pend and pend[0]["request_id"] in (self.state_dir / "web_audit.jsonl").read_text(encoding="utf-8")
        self.checked.append(("restore_check", snapshot_id))
        return self.inner.start_restore_check(snapshot_id)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def watched_cleanup(state_dir, tag="srv1"):
    from server_guard.audit import FileAuditLog
    worlds = {}

    def world_for(pid):
        cloud, clock = engine_world(pid)
        worlds[pid] = WatchedCloud(cloud, state_dir)
        return worlds[pid], clock
    cb = CleanupBackend(world_for, audit=FileAuditLog(state_dir / "web_audit.jsonl", SimClock().now),
                        intents_path=state_dir / "web_cleanup_intents.json", backup_intents_path=state_dir / "web_backup_intents.json",
                        request_tag=tag)
    return cb, worlds


def test_backup_calls_are_recorded_durably_before_they_are_made(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb, worlds = watched_cleanup(tmp_path)
    cb.backup("p1")
    assert cb.session("p1").backup == "done"
    assert [k for k, _ in worlds["p1"].checked] == ["snapshot", "restore_check"]
    entries = DurableIntentLog(tmp_path / "web_backup_intents.json").to_list()
    assert {e["action"] for e in entries} == {"snapshot", "restore_check"} and all(e["phase"] == "done" for e in entries)


def test_a_backup_record_that_cannot_be_written_makes_no_cloud_call(tmp_path, monkeypatch):
    from server_guard.executor import DurableIntentLog
    cb, worlds = watched_cleanup(tmp_path)
    cb.session("p1")

    def no_disk(self, *a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(DurableIntentLog, "claim", no_disk)
    cb.backup("p1")
    assert cb.session("p1").backup == "failed" and worlds["p1"].checked == []


def test_an_interrupted_snapshot_call_is_resolved_from_its_request_tag_on_restart(tmp_path):
    from server_guard.executor import DurableIntentLog
    cloud, clock = engine_world("p1")
    fake = cloud._inner
    vol = next(r.id for r in fake.list_inventory() if r.kind == "volume" and r.tags.get("env") == "test" and getattr(r, "state", "") == "available")
    DurableIntentLog(tmp_path / "web_backup_intents.json").claim("web-p1-bk-" + vol, "snapshot", vol)    # 호출 직전 기록
    other = fake.seed_snapshot(vol, age=timedelta(days=3), tags={"env": "test"})                          # 이 요청과 무관한 예전 스냅샷
    sid = fake.create_snapshot(vol, {"env": "test", "cleanup-request-id": "web-p1-bk-" + vol})            # 호출은 AWS에 닿았고 그 뒤 서버가 죽었다
    cb, _ = watched_cleanup(tmp_path, tag="srv2")
    out = cb.recover(cloud)
    assert out["web-p1-bk-" + vol] == "BACKUP_FOUND"
    assert DurableIntentLog(tmp_path / "web_backup_intents.json").pending() == []
    import json as _json
    resumed = [e for e in map(_json.loads, (tmp_path / "web_audit.jsonl").read_text(encoding="utf-8").splitlines())
               if e["event"] == "resumed" and e["code"] == "backup_resumed"]
    assert len(resumed) == 1 and resumed[0]["details"]["snapshots"] == [sid] and other not in resumed[0]["details"]["snapshots"]   # 요청 태그로 찾은 것만
    assert cb.blocked_reason() is None


def test_an_interrupted_restore_check_tracks_only_its_own_temp_volumes_and_cleans_them_on_restart(tmp_path):
    """복원 검사 호출 중 죽었다: 그 요청 ID가 태그로 달린 임시 볼륨만 우리 것으로 보고 정확한 ID로 지운다.
    같은 공통 태그의 다른 임시 볼륨(이전 것·그 사이 다른 작업이 만든 것)은 건드리지 않는다(#200 3·4차)."""
    from server_guard.executor import DurableIntentLog
    cloud, clock = engine_world("p1")
    fake = cloud._inner
    rid = "web-p1-rc-snap-x-1"
    older = fake.add_volume(tags={"env": "test", "purpose": "restore-check"}, age=timedelta(days=1))    # 요청 태그 없는 예전 임시 볼륨
    DurableIntentLog(tmp_path / "web_backup_intents.json").claim(rid, "restore_check", "snap-x")
    ours = fake.add_volume(tags={"env": "test", "purpose": "restore-check", "cleanup-request-id": rid}, age=timedelta(minutes=1))
    theirs = fake.add_volume(tags={"env": "test", "purpose": "restore-check", "cleanup-request-id": "web-p2-rc-snap-y-1"},
                             age=timedelta(minutes=1))                                                  # 그 사이 다른 계획이 만든 것
    cb, _ = watched_cleanup(tmp_path, tag="srv2")
    out = cb.recover(cloud)
    assert out[rid] == "TEMP_VOLUMES_TRACKED"
    with pytest.raises(NotFound):
        fake.get(ours)                                                # 정확한 ID로 지웠다
    assert fake.get(older) is not None and fake.get(theirs) is not None   # 남의 임시 볼륨은 건드리지 않았다
    assert DurableIntentLog(tmp_path / "web_backup_intents.json").pending() == []
    audit = (tmp_path / "web_audit.jsonl").read_text(encoding="utf-8")
    assert ours in audit and theirs not in audit and older not in audit


def test_an_unreadable_backup_record_keeps_new_work_blocked(tmp_path):
    from server_guard.executor import DurableIntentLog
    from server_guard.port import CloudUnavailable
    DurableIntentLog(tmp_path / "web_backup_intents.json").claim("web-p1-bk-vol-1", "snapshot", "vol-1")

    class Reader:
        def list_snapshots(self, volume_id=None):
            raise CloudUnavailable("x")

        def list_inventory(self, kinds=None):
            raise CloudUnavailable("x")
    cb, _ = watched_cleanup(tmp_path, tag="srv2")
    assert cb.recover(Reader())["web-p1-bk-vol-1"] == "UNKNOWN"
    cb.session("p2")
    with pytest.raises(WebActionError) as e:
        cb.backup("p2")
    assert e.value.status == 409


def test_a_snapshot_still_being_created_is_not_duplicated(tmp_path):
    from server_guard.model import Snapshot
    cb, worlds = watched_cleanup(tmp_path)
    s = cb.session("p1")
    vol = cb.deletes(s)[0].resource_id
    inner = worlds["p1"].inner
    real = inner.list_snapshots

    def with_pending(volume_id=None):
        out = list(real(volume_id))
        if volume_id in (None, vol):
            out.append(Snapshot(id="snap-inflight", tags={"env": "test"}, created_at=SimClock().now(), volume_id=vol, state="pending"))
        return out
    worlds["p1"].inner.list_snapshots = with_pending
    cb.backup("p1")
    assert s.backup == "failed" and ("snapshot", vol) not in worlds["p1"].checked


def test_a_pending_backup_record_blocks_approval(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb, _ = watched_cleanup(tmp_path)
    cb.backup("p1")
    DurableIntentLog(tmp_path / "web_backup_intents.json").claim("web-other-bk-vol-9", "snapshot", "vol-9")
    with pytest.raises(WebActionError) as e:
        cb.submit("p1", "approve", True, "initial")
    assert e.value.status == 409


# ② 비동기(aws) 실행 중에는 결과가 「실행 중」이라고 명시하고, 끝나면 최종 상태가 된다
def test_the_result_says_running_until_a_background_run_finishes():
    import threading
    gate = threading.Event()
    cb = CleanupBackend(engine_world, background=True)
    cb.backup("p-run")
    for _ in range(500):
        if not cb.session("p-run").running:
            break
        gate.wait(0.01)
    s = cb.session("p-run")
    real_run = s.pipeline.run
    s.pipeline.run = lambda: (gate.wait(5), real_run())[1]
    cb.submit("p-run", "approve", True, "initial")
    try:
        assert cb.is_running(s) and any(r["status"] == "실행 중" for r in cb.result_rows(s))
    finally:
        gate.set()
    for _ in range(500):
        if not s.running:
            break
        threading.Event().wait(0.01)
    assert not cb.is_running(s) and not any(r["status"] == "실행 중" for r in cb.result_rows(s))


def test_the_web_channel_approves_only_the_targets_shown_at_approval():
    """두 번째 방어선: 승인 뒤 실행은 승인 대상만 제안하지만(`_OnlyTargets`), 채널도 승인 대상이 아니면 보류로 답한다."""
    from server_guard.pipeline import ApprovalRequest
    ch = wb._WebChannel()
    ch.approved = frozenset({("vol-a", "delete"), ("i-a", "stop")})
    now = SimClock().now()
    for rid, res, action in (("r1", "vol-a", "delete"), ("r2", "vol-b", "delete"), ("r3", "i-a", "delete"), ("r4", "i-a", "stop")):
        ch.ask(ApprovalRequest(rid, res, action, "r", (), False, "-", now, now, False))
    assert ch.answer("r1") == ch.answer("r4") == ("approve", wb.WEB_APPROVER)
    assert {ch.answer(rid)[0] for rid in ("r2", "r3", "unknown")} == {"hold"}      # 다른 자원, 같은 자원의 다른 조치, 모르는 요청


def test_the_approved_run_makes_no_unrecorded_backup_for_a_late_candidate(tmp_path):
    """승인 뒤 실행은 승인한 대상만 다룬다 — 그 사이 나타난 삭제 후보의 스냅샷(기록 없는 과금 호출)을 만들지 않는다(#200 2차 리뷰 ①)."""
    cb, worlds = watched_cleanup(tmp_path)
    cb.backup("p1")
    fake = worlds["p1"].inner._inner
    late = fake.add_volume(tags={"env": "test"}, age=timedelta(days=20))
    checked_before = list(worlds["p1"].checked)
    cb.submit("p1", "approve", True, "initial")
    s = cb.session("p1")
    assert s.error is None, s.error                                   # 감시 래퍼의 단언(기록 없는 과금 호출)이 터지지 않았다
    assert worlds["p1"].checked == checked_before
    assert fake.list_snapshots(late) == [] and late not in s.results


# ---------------------------------------------------------------- #200 3차 자동 리뷰 필수 보완(대상 0ec55c11)
class LeakyRestoreCloud:
    """실제 어댑터처럼 복원 검사가 **새 임시 볼륨을 만들고**(호출마다 다른 ID), 그 삭제가 실패해 남는 경우를 재현한다.
    `delete_failures`번까지는 임시 볼륨 삭제(우리 정리 호출)도 실패한다."""

    supports_restore_request_tag = True                           # 실제 어댑터(`Boto3Cloud`)처럼 임시 볼륨에 요청 태그를 단다

    def __init__(self, inner, delete_failures=0, concurrent_other=False):
        self.inner, self.fake = inner, inner._inner
        self.made: list[str] = []
        self.others: list[str] = []
        self.delete_failures = delete_failures
        self.concurrent_other = concurrent_other

    def start_restore_check(self, snapshot_id, request_id=None):
        tags = {"env": "test", "purpose": "restore-check", **({"cleanup-request-id": request_id} if request_id else {})}
        tmp = self.fake.add_volume(tags=tags, age=timedelta(0))   # 지우지 못하고 남는다(호출마다 새 ID)
        self.made.append(tmp)
        if self.concurrent_other:                                 # 그 사이 다른 계획의 복원 검사가 자기 임시 볼륨을 만들었다(같은 공통 태그, 다른 요청 태그)
            self.others.append(self.fake.add_volume(tags={"env": "test", "purpose": "restore-check", "cleanup-request-id": "web-other-plan-rc-snap-9-1"},
                                                    age=timedelta(0)))
        return self.inner.start_restore_check(snapshot_id)

    def delete(self, resource_id, kind=None):
        if resource_id in self.made and self.delete_failures > 0:
            self.delete_failures -= 1
            from server_guard.port import AccessDenied
            raise AccessDenied(resource_id)
        return self.inner.delete(resource_id, kind)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def leaky_cleanup(state_dir, delete_failures=0, tag="srv1", concurrent_other=False):
    from server_guard.audit import FileAuditLog
    worlds = {}

    def world_for(pid):
        cloud, clock = engine_world(pid)
        worlds[pid] = LeakyRestoreCloud(cloud, delete_failures, concurrent_other)
        return worlds[pid], clock
    cb = CleanupBackend(world_for, audit=FileAuditLog(state_dir / "web_audit.jsonl", SimClock().now),
                        intents_path=state_dir / "web_cleanup_intents.json", backup_intents_path=state_dir / "web_backup_intents.json",
                        request_tag=tag)
    return cb, worlds


def test_a_leftover_restore_check_volume_is_recorded_by_its_real_id_and_deleted(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb, worlds = leaky_cleanup(tmp_path)
    cb.backup("p1")
    w = worlds["p1"]
    assert len(w.made) == 1 and len(set(w.made)) == 1
    tmp = w.made[0]
    with pytest.raises(NotFound):
        w.fake.get(tmp)                                               # 남은 임시 볼륨을 정확한 ID로 지웠다
    audit = (tmp_path / "web_audit.jsonl").read_text(encoding="utf-8")
    assert tmp in audit
    assert DurableIntentLog(tmp_path / "web_backup_intents.json").pending() == []
    assert cb.session("p1").backup == "done"


def test_a_leftover_restore_check_volume_that_cannot_be_deleted_stays_tracked_and_blocks(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb, worlds = leaky_cleanup(tmp_path, delete_failures=5)
    cb.backup("p1")
    w = worlds["p1"]
    tmp = w.made[0]
    assert w.fake.get(tmp) is not None                                # 아직 남아 과금 중
    pend = DurableIntentLog(tmp_path / "web_backup_intents.json").pending()
    assert [e["resource_id"] for e in pend] == [tmp]                  # 원본 볼륨 ID가 아니라 실제 임시 볼륨 ID를 기록하고 닫지 않았다
    assert cb.session("p1").backup == "failed" and cb.blocked_reason() is not None
    w.delete_failures = 0                                             # 권한·일시 오류가 풀린 뒤 재시작
    cb2, _ = leaky_cleanup(tmp_path, tag="srv2")
    out = cb2.recover(w)
    assert out[pend[0]["request_id"]] == "TEMP_DELETED"
    with pytest.raises(NotFound):
        w.fake.get(tmp)
    assert cb2.blocked_reason() is None


def test_a_stale_snapshot_is_refreshed_so_the_gate_can_allow_the_delete(tmp_path):
    """24시간보다 오래된 스냅샷만 있으면 새 백업을 만든다 — 그래야 승인 뒤 게이트가 backup_stale로 보류하지 않는다(#200 3차 ②)."""
    worlds = {}

    def world_for(pid):
        cloud, clock = engine_world(pid)
        fake = cloud._inner
        for v in [r for r in fake.list_inventory() if r.kind == "volume" and r.tags.get("env") == "test" and getattr(r, "state", "") == "available"]:
            fake.seed_snapshot(v.id, age=timedelta(days=5), tags={"env": "test"})
        worlds[pid] = WatchedCloud(cloud, tmp_path)
        return worlds[pid], clock
    from server_guard.audit import FileAuditLog
    cb = CleanupBackend(world_for, audit=FileAuditLog(tmp_path / "web_audit.jsonl", SimClock().now),
                        intents_path=tmp_path / "web_cleanup_intents.json", backup_intents_path=tmp_path / "web_backup_intents.json")
    cb.backup("p1")
    s = cb.session("p1")
    assert s.backup == "done" and any(k == "snapshot" for k, _ in worlds["p1"].checked)   # 새 스냅샷을 만들었다(기록 뒤)
    cb.submit("p1", "approve", True, "initial")
    deleted = [r for r in s.results.values() if r.action == "delete" and r.kind == "volume"]
    assert deleted and all(r.outcome == "EXECUTED" for r in deleted), [(r.outcome, r.code) for r in deleted]


def test_while_running_the_remaining_lines_do_not_claim_a_final_state():
    cb, _ = engine_cleanup()
    s = cb.session("p-r")
    s.running = True
    try:
        lines = cb.remaining_lines(s)
        assert len(lines) == 1 and "실행 중" in lines[0]
    finally:
        s.running = False


def test_a_retry_run_shows_its_targets_as_running_not_their_old_failure():
    from server_guard.pipeline import StepResult
    cb, _ = engine_cleanup()
    s = cb.session("p-rr")
    it = cb.deletes(s)[0]
    s.results[it.resource_id] = StepResult(it.resource_id, it.kind, it.label, it.action, "DENIED", "no_backup")
    s.targets = frozenset({it.resource_id})
    s.running = True
    try:
        row = next(r for r in cb.result_rows(s) if r["resource"] == wb.display_name(it))
        assert row["status"] == "실행 중"
    finally:
        s.running = False


def test_the_backend_reports_whether_deploy_is_open_and_why_not():
    assert make_backend({}).deploy_enabled is True
    assert make_backend({wb.ENV_WEB_BACKEND: "engine"}).deploy_enabled is True
    b = make_backend(aws_env(), token_provider=Prompt(), sts=FakeSts())
    assert b.deploy_enabled is False and "복구" in (b.deploy_blocked_reason or "")


def test_a_delete_call_that_returns_but_leaves_the_temp_volume_keeps_it_tracked(tmp_path):
    """삭제 호출이 오류 없이 돌아와도 클라우드에 그대로 남아 있으면(지워지지 않음) 닫지 않는다 — 호출 성공이 아니라 재조회로 확정한다."""
    from server_guard.executor import DurableIntentLog
    cb, worlds = leaky_cleanup(tmp_path)
    cb.session("p1")
    w = worlds["p1"]
    w.delete = lambda resource_id, kind=None: None                    # 조용히 아무것도 하지 않는 삭제
    cb.backup("p1")
    tmp = w.made[0]
    assert w.fake.get(tmp) is not None
    assert [e["resource_id"] for e in DurableIntentLog(tmp_path / "web_backup_intents.json").pending()] == [tmp]
    assert cb.session("p1").backup == "failed"


def test_a_tracked_volume_that_is_no_longer_a_restore_check_temp_is_not_deleted(tmp_path):
    from server_guard.executor import DurableIntentLog
    cloud, clock = engine_world("p1")
    fake = cloud._inner
    vol = fake.add_volume(tags={"env": "test"}, age=timedelta(days=1))   # 같은 ID가 임시 볼륨 태그가 아니다(우리 것이 아님)
    DurableIntentLog(tmp_path / "web_backup_intents.json").claim("web-x-rc-snap-1-tmp-" + vol, "restore_temp", vol)
    cb, _ = watched_cleanup(tmp_path, tag="srv2")
    out = cb.recover(cloud)
    assert out["web-x-rc-snap-1-tmp-" + vol] == "TEMP_LEFT"
    assert fake.get(vol) is not None and cb.blocked_reason() is not None


def test_if_the_temp_volumes_cannot_be_listed_after_the_call_the_restore_check_stays_open(tmp_path):
    from server_guard.executor import DurableIntentLog
    from server_guard.port import CloudUnavailable
    cb, worlds = leaky_cleanup(tmp_path)
    cb.session("p1")
    w = worlds["p1"]
    real = w.inner.list_inventory
    calls = {"n": 0}

    def flaky(kinds=None):
        if kinds == ["volume"]:
            calls["n"] += 1
            if calls["n"] >= 1:                                         # 호출 뒤 이 요청의 임시 볼륨 목록을 읽지 못한다
                raise CloudUnavailable("x")
        return real(kinds)
    w.list_inventory = flaky
    cb.backup("p1")
    pend = DurableIntentLog(tmp_path / "web_backup_intents.json").pending()
    assert [e["action"] for e in pend] == ["restore_check"]              # 남았는지 모르니 닫지 않는다
    assert cb.session("p1").backup == "failed"



# ---------------------------------------------------------------- #200 4차 자동 리뷰 필수 보완(대상 dbc60377)
def test_a_concurrent_restore_check_of_another_plan_is_never_taken_as_ours(tmp_path):
    """복원 검사 도중 다른 계획이 같은 공통 태그(`env=test`·`purpose=restore-check`)의 임시 볼륨을 만들어도, 요청 태그로만 우리 것을 가린다."""
    from server_guard.executor import DurableIntentLog
    cb, worlds = leaky_cleanup(tmp_path, concurrent_other=True)
    cb.backup("p1")
    w = worlds["p1"]
    assert len(w.made) == 1 and len(w.others) == 1 and w.made[0] != w.others[0]
    with pytest.raises(NotFound):
        w.fake.get(w.made[0])                                         # 우리 임시 볼륨은 지웠다
    assert w.fake.get(w.others[0]) is not None                        # 다른 계획의 임시 볼륨은 그대로
    audit = (tmp_path / "web_audit.jsonl").read_text(encoding="utf-8")
    assert w.made[0] in audit and w.others[0] not in audit
    assert DurableIntentLog(tmp_path / "web_backup_intents.json").pending() == []
    assert cb.session("p1").backup == "done"


def test_the_restore_check_request_id_is_passed_to_the_adapter_as_a_tag(tmp_path):
    from server_guard.executor import DurableIntentLog
    cb, worlds = leaky_cleanup(tmp_path, delete_failures=5)
    cb.backup("p1")
    w = worlds["p1"]
    tags = w.fake.get(w.made[0]).tags
    recorded = [e for e in DurableIntentLog(tmp_path / "web_backup_intents.json").to_list() if e["action"] == "restore_check"]
    assert len(recorded) == 1 and tags.get("cleanup-request-id") == recorded[0]["request_id"]


def test_a_volume_with_the_common_tags_but_another_request_tag_is_not_deleted(tmp_path):
    from server_guard.executor import DurableIntentLog
    cloud, clock = engine_world("p1")
    fake = cloud._inner
    vol = fake.add_volume(tags={"env": "test", "purpose": "restore-check", "cleanup-request-id": "web-p2-rc-snap-y-1"}, age=timedelta(0))
    trid = "web-p1-rc-snap-x-1-tmp-" + vol                            # 기록은 p1 요청 것이라고 하지만 볼륨의 요청 태그는 p2
    DurableIntentLog(tmp_path / "web_backup_intents.json").claim(trid, "restore_temp", vol)
    cb, _ = watched_cleanup(tmp_path, tag="srv2")
    assert cb.recover(cloud)[trid] == "TEMP_LEFT"
    assert fake.get(vol) is not None and cb.blocked_reason() is not None


def test_the_verifier_passes_the_request_id_only_to_adapters_that_can_tag():
    from server_guard.backup import BackupVerifier

    class Tagging:
        supports_restore_request_tag = True

        def __init__(self):
            self.calls = []

        def list_snapshots(self, volume_id=None):
            from server_guard.model import Snapshot
            return [Snapshot(id="snap-1", tags={}, created_at=SimClock().now(), volume_id="vol-1", state="completed")]

        def start_restore_check(self, snapshot_id, request_id=None):
            self.calls.append((snapshot_id, request_id))
            return "task-1"

    class Plain(Tagging):
        supports_restore_request_tag = False

        def start_restore_check(self, snapshot_id):                 # 옛 서명(요청 ID를 받지 않는 어댑터)
            self.calls.append((snapshot_id, None))
            return "task-1"
    t, p = Tagging(), Plain()
    BackupVerifier(t, SimClock().now).request("vol-1", request_id="r-1")
    BackupVerifier(p, SimClock().now).request("vol-1", request_id="r-1")
    BackupVerifier(Tagging(), SimClock().now).request("vol-1")
    assert t.calls == [("snap-1", "r-1")] and p.calls == [("snap-1", None)]


def test_the_boto3_adapter_tags_the_restore_check_volume_with_the_request_id(monkeypatch):
    """실제 어댑터(moto): 요청 ID를 주면 임시 볼륨 생성 요청에 `cleanup-request-id` 태그가 실리고, 주지 않으면 지금까지와 같은 태그 두 개다(L2 경로 불변)."""
    from moto import mock_aws
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        from server_guard.boto3_cloud import Boto3Cloud
        c = Boto3Cloud("ap-northeast-2")
        vol = c.ec2.create_volume(AvailabilityZone="ap-northeast-2a", Size=1,
                                  TagSpecifications=[{"ResourceType": "volume", "Tags": [{"Key": "env", "Value": "test"}]}])["VolumeId"]
        sid = c.create_snapshot(vol, {"env": "test"})
        seen = []
        real = c.ec2.create_volume

        def spy(**kw):
            seen.append({t["Key"]: t["Value"] for t in kw["TagSpecifications"][0]["Tags"]})
            return real(**kw)
        c.ec2.create_volume = spy
        assert c.supports_restore_request_tag is True
        c.start_restore_check(sid, request_id="web-p1-rc-snap-1-1")
        c.start_restore_check(sid)
        assert seen == [{"env": "test", "purpose": "restore-check", "cleanup-request-id": "web-p1-rc-snap-1-1"},
                        {"env": "test", "purpose": "restore-check"}]


def test_aws_web_power_session_binds_the_server_plan():
    from types import SimpleNamespace
    sts = FakeSts()
    backend = make_backend(aws_env(SERVER_GUARD_WEB_POWER_PLAN_ID="plan-a"), token_provider=Prompt(), sts=sts)
    call, = sts.calls
    assert "Tags" not in call  # 정리 역할 신뢰 정책은 세션 태그를 허용하지 않는다.
    other, power = json.loads(call["Policy"])["Statement"]
    assert set(other["NotAction"]) == set(power["Action"]) == {"ec2:StartInstances", "ec2:StopInstances"}
    assert power["Condition"]["StringEquals"] == {
        "aws:ResourceTag/env": "test",
        "aws:ResourceTag/provision-id": "plan-a",
    }
    for action in ("start", "stop"):
        item = SimpleNamespace(kind="instance", action=action)
        for plan in ("plan-a", "plan-b", None):
            assert backend.cleanup.allow(item, SimpleNamespace(tags={"env": "test", "provision-id": plan})) == (plan == "plan-a")


def test_aws_web_power_without_a_plan_is_closed():
    sts = FakeSts()
    make_backend(aws_env(), token_provider=Prompt(), sts=sts)
    call, = sts.calls
    assert "Tags" not in call
    stmt, = json.loads(call["Policy"])["Statement"]
    assert set(stmt["NotAction"]) == {"ec2:StartInstances", "ec2:StopInstances"}


@pytest.mark.parametrize("invalid", ["plan-*", "plan-${aws:username}", "plan-a\n", "plan-"])
def test_web_power_rejects_nonliteral_plan_before_mfa(invalid):
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(aws.SessionConfigError):
        make_backend(aws_env(SERVER_GUARD_WEB_POWER_PLAN_ID=invalid), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and not sts.calls
