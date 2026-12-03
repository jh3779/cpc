"""#64 후속: **강제 종료 뒤 재실행**이 이전 실행을 이어받는지(리뷰 지적 — 실행마다 새 의도 기록 파일을 열어 죽은 실행의 자원을 다음 실행이 보지 못하고 새 서버를 만들 수 있었다).

고정하는 것: ① 이전 실행의 기록(공유 파일 + 이전 방식의 실행별 파일)을 새 계획 전에 모두 열어 클라우드와 대조한다 ② 자원이 남아 있거나 생성 여부를 확정하지 못했으면 **막는다** ③ 기록이 깨졌거나
클라우드를 읽지 못하면 정상으로 보지 않는다 ④ 복구 결과는 감사 기록에 남는다 ⑤ 깨끗이 끝난 이전 실행은 막지 않는다."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard import l2_start_check as mod
from server_guard.audit import FileAuditLog
from server_guard.port import CloudUnavailable
from server_guard.provision import DESIGN_KINDS, FileIntentLog, IntentLogCorrupt, ProvisionPolicy
from test_l2_start_check import Clock, FakeSsm, cloud, prepared   # noqa: F401  (cloud: moto 시험 환경)
from test_provision import moto_world  # noqa: F401


@pytest.fixture(params=["random", "twelve_digit_instance_id"])
def server_id_shape(request, monkeypatch):
    """moto는 서버(인스턴스) ID를 무작위로 만든다. 그 17자리 안에 **숫자 12자리 연속**이 우연히 들어가면(예: `i-d3c8b605603559557`) 출력의 `mask()`가 그 부분을 `<ACCT>`로 가려,
    출력에서 ID를 원문 그대로 찾는 단언이 **간혹** 어긋났다(푸시 훅에서 간헐 실패, 11-29(일)). 그래서 출력과 비교하는 시험은 마스킹된 값(`mod.mask`)으로 비교하고,
    이 fixture로 그 경우를 **매번 한 번씩 돌려** 간헐적으로만 드러나지 않게 한다. 반드시 `cloud`가 서버를 만들기 **전에** 적용돼야 한다(시험 인자로 받는다)."""
    if request.param == "twelve_digit_instance_id":
        monkeypatch.setattr("moto.ec2.models.instances.random_instance_id", lambda: "i-d3c8b605603559557")
    return request.param


def _run(cloud, tmp_path, *, keep: bool, name: str = None, run_id: str = "aaaa1111", audit_name: str = "audit.jsonl"):
    """이전 실행 하나를 공유 의도 기록(파일)과 감사 기록(파일)으로 돌린다."""
    now = datetime.now(timezone.utc)
    dep, approval, _ = prepared(now, run_id=run_id)
    audit = FileAuditLog(tmp_path / audit_name, lambda: now)
    intents = FileIntentLog(tmp_path / (name or f"{mod.INTENTS_STEM}.json"))
    clock = Clock()
    mod.run_check(cloud=cloud, ssm=FakeSsm(), deployment=dep, approval=approval, audit=audit, intents=intents, now=now, policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS),
                  sleep=clock.sleep, monotonic=clock.monotonic, note=lambda m: None, poll=5.0, keep=keep)
    return dep.plan.plan_id, audit


def _inspect(cloud, tmp_path, audit=None, **kw):
    now = datetime.now(timezone.utc)
    audit = audit or FileAuditLog(tmp_path / "audit.jsonl", lambda: now)
    return mod.inspect_previous_runs(cloud, tmp_path, audit=audit, now=now, sleep=lambda s: None, **kw)


def _rewrite(path, plan_id, fn):
    data = json.loads(path.read_text(encoding="utf-8"))
    for e in data:
        if e["plan_id"] == plan_id:
            fn(e)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_previous_run_that_ended_cleanly_does_not_block(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=False)
    runs = _inspect(cloud, tmp_path)
    assert [r.plan_id for r in runs] == [plan_id] and not runs[0].blocking and runs[0].leftovers == []


def test_a_previous_run_that_left_its_resources_blocks_the_next_one_and_names_them(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=True)
    runs = _inspect(cloud, tmp_path)
    assert len(runs) == 1 and runs[0].blocking
    assert any(i.startswith("i-") for i in runs[0].leftovers)
    msg = mod.previous_runs_message(runs)
    assert plan_id in msg and "--cleanup-previous" in msg


def test_a_run_killed_after_creating_the_server_is_recovered_not_forgotten_and_still_blocks(cloud, tmp_path):
    """프로세스 사망을 흉내 낸다: 서버는 만들어져 있고 기록은 '끝나지 않은' 상태다. 다음 실행은 새 서버를 만들기 전에 이것을 확정하고, 남은 자원 때문에 막는다."""
    plan_id, audit = _run(cloud, tmp_path, keep=True)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"

    def die(e):
        e["phase"] = "begin" if e["index"] == -1 else ("created" if e.get("resource_id") else e["phase"])
    _rewrite(log_path, plan_id, die)
    assert FileIntentLog(log_path).unresolved() == [plan_id]                            # 사망 직후: 확정하지 못한 배포가 있다
    runs = _inspect(cloud, tmp_path, audit)
    assert runs[0].status in ("CREATED", "DEVIATION") and runs[0].blocking and runs[0].leftovers
    assert FileIntentLog(log_path).unresolved() == []                                   # 복구가 확정했다(새로 만들지 않았다)
    assert any(e["event"] == "resumed" for e in audit.entries)                          # 복구 결과가 감사 기록에 있다


def test_a_run_whose_creation_cannot_be_confirmed_blocks_until_a_person_confirms(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=False)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"

    def lost(e):
        e["phase"] = "begin" if e["index"] == -1 else "intent"
        e.pop("resource_id", None)
    _rewrite(log_path, plan_id, lost)
    runs = _inspect(cloud, tmp_path)
    assert runs[0].status == "UNKNOWN" and runs[0].blocking
    assert "confirm_not_created" in mod.previous_runs_message(runs)


def test_the_per_run_files_of_the_old_layout_are_also_inspected(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=True, name=f"{mod.INTENTS_STEM}_deadbeef.json")
    paths = mod.intent_log_paths(tmp_path)
    assert [p.name for p in paths] == [f"{mod.INTENTS_STEM}_deadbeef.json"]
    runs = _inspect(cloud, tmp_path)
    assert runs[0].plan_id == plan_id and runs[0].blocking


def test_an_unreadable_record_stops_instead_of_starting_fresh(cloud, tmp_path):
    (tmp_path / f"{mod.INTENTS_STEM}.json").write_text("not json", encoding="utf-8")
    with pytest.raises(IntentLogCorrupt):
        _inspect(cloud, tmp_path)


def test_when_the_cloud_cannot_be_read_the_leftovers_are_unknown_and_block(cloud, tmp_path, monkeypatch):
    _run(cloud, tmp_path, keep=False)

    def boom(kinds=None):
        raise CloudUnavailable("x")
    monkeypatch.setattr(cloud, "list_inventory", boom)
    notes: list[str] = []
    runs = _inspect(cloud, tmp_path, note=notes.append)
    assert runs[0].leftovers == [mod.UNKNOWN_LEFT_OVER] and runs[0].blocking and notes


# ---------- #58 리뷰 R04 2차: db_instance 조회 거부가 무관한 이전 실행까지 막으면 안 된다 ----------
def test_a_db_instance_listing_denial_does_not_block_a_previous_run_that_used_no_db(cloud, tmp_path, monkeypatch):
    """`inspect_previous_runs`가 쓰는 `_list_run_kinds`도 RUN_KINDS를 한 번에 묻던 걸 종류별로 나눴다(sweep_run과 같은
    패턴). 이 이전 실행은 DB를 안 썼으니(시작 시험 플랜엔 db_instance가 없다), db_instance 조회만 거부돼도 새 실행을
    막으면 안 된다.

    **종류를 안 좁힌 기본 전체 조회(`kinds=None`)도 db_instance를 포함하므로 똑같이 거부한다** — 실제로는 RDS가
    막히면 이것도 함께 막힌다. 이렇게 해야 태그가 빠진 자원을 기록한 ID로 재확인하는 `cloud.get(rid)` 경로(힌트 없이
    부르면 내부적으로 기본 전체 조회를 탄다)가 종류 힌트 없이 불리면 이 시험이 실제로 잡아낸다(자체 2차 리뷰로 발견—
    이전 버전은 `kinds=None` 호출을 그냥 통과시켜서 이 경로의 결함을 놓쳤다)."""
    _run(cloud, tmp_path, keep=False)                      # 깨끗이 끝남(남은 자원 없음)
    real = cloud.list_inventory

    def deny_db_only(kinds=None):
        if kinds is None or "db_instance" in kinds:        # 기본 전체 조회(db_instance 포함)나 db_instance를 직접 묻는 호출을 거부
            raise CloudUnavailable("AccessDenied")
        return real(kinds)
    monkeypatch.setattr(cloud, "list_inventory", deny_db_only)
    runs = _inspect(cloud, tmp_path)
    assert len(runs) == 1 and not runs[0].blocking and runs[0].leftovers == []


def test_a_db_instance_listing_denial_still_blocks_a_previous_run_that_used_a_db(cloud, tmp_path, monkeypatch):
    """반대로 이전 실행의 의도 기록에 db_instance 종류가 있으면, 확인 못한 db_instance 상태를 "없음"으로 조용히
    넘기지 않고 여전히 막는다(fail-closed 유지) — DB 없는 실행에 대한 완화가 DB 쓴 실행의 안전성까지 깨면 안 된다."""
    plan_id, _ = _run(cloud, tmp_path, keep=False)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"
    _rewrite(log_path, plan_id, lambda e: e.update({"kind": "db_instance"}) if e["index"] == 1 else None)
    real = cloud.list_inventory

    def deny_db_only(kinds=None):
        if kinds is not None and "db_instance" in kinds:
            raise CloudUnavailable("AccessDenied")
        return real(kinds) if kinds is not None else real()
    monkeypatch.setattr(cloud, "list_inventory", deny_db_only)
    runs = _inspect(cloud, tmp_path)
    assert len(runs) == 1 and runs[0].blocking and mod.UNKNOWN_LEFT_OVER in runs[0].leftovers


def test_without_any_record_there_is_nothing_to_block(cloud, tmp_path):
    assert _inspect(cloud, tmp_path) == []


def test_the_second_run_sharing_the_record_is_held_while_the_first_is_unresolved(cloud, tmp_path):
    """공유 기록의 두 번째 안전망: 검사를 건너뛰어도 `claim`이 확정하지 못한 이전 배포를 보고 새 배포를 보류한다."""
    plan_id, _ = _run(cloud, tmp_path, keep=True)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"
    _rewrite(log_path, plan_id, lambda e: e.update(phase="begin") if e["index"] == -1 else None)
    other = FileIntentLog(log_path)
    assert other.claim("another-plan", 1) == "unresolved_deployment"


# ---- main: 이전 실행이 남아 있으면 새 서버를 만들지 않고, 정리 모드는 이전 자원만 지운다 ----
class _Aws:
    region = "ap-southeast-2"

    def __init__(self):
        self.session = self

    def require_valid(self):
        pass

    def client(self, name):
        class Sts:
            def get_caller_identity(self):
                return {"Arn": "arn:aws:sts::123456789012:assumed-role/sg-start-test/s"}
        return Sts()


def _wire_main(monkeypatch, cloud, tmp_path):
    calls: list[dict] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(mod.ENV_START_BOUNDARY, "arn:aws:iam::123456789012:policy/sg-start-boundary")
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: calls.append(k) or _Aws())
    monkeypatch.setattr(mod, "Boto3Cloud", lambda *a, **k: cloud)
    monkeypatch.setattr(mod, "preflight", lambda c: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)                                        # 이 컴퓨터에 aws·session-manager-plugin이 깔려 있어도 실제 플러그인 확인으로 새지 않게(가짜 세션에는 자격이 없다)
    (tmp_path / "results").mkdir()
    return calls


def test_main_refuses_to_create_a_new_server_while_the_previous_run_left_one(cloud, tmp_path, monkeypatch, capsys):
    calls = _wire_main(monkeypatch, cloud, tmp_path)
    _run(cloud, tmp_path / "results", keep=True)
    before = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    assert mod.main(["--approve"]) == 2
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before          # 아무것도 새로 만들지 않았다
    assert "새 서버를 만들지 않았다" in capsys.readouterr().out
    assert len(calls) == 1 and calls[0]["session_tags"]["provision-id"].startswith("plan-start-check-")      # 이번 계획 ID로 세션 태그를 붙여 역할을 맡는다(이전 계획의 ID가 아니다)


def test_cleanup_previous_removes_only_the_previous_runs_resources_and_creates_nothing(cloud, tmp_path, monkeypatch):
    calls = _wire_main(monkeypatch, cloud, tmp_path)
    plan_id, _ = _run(cloud, tmp_path / "results", keep=True)
    assert mod.main(["--approve", "--cleanup-previous"]) == 0
    assert [c["session_tags"]["provision-id"] for c in calls][1:] == [plan_id]                       # 정리는 **이전 계획의 ID로** 다시 맡은 세션으로 한다(정책 v03은 같은 ID의 자원만 지우게 한다)
    assert [r.id for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == plan_id] == []
    runs = _inspect(cloud, tmp_path / "results")
    assert not any(r.blocking for r in runs)


def test_declining_or_dry_run_writes_no_files(cloud, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(mod.ENV_START_BOUNDARY, "arn:aws:iam::123456789012:policy/sg-start-boundary")
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: pytest.fail("거절하면 세션을 만들지 않는다"))
    assert mod.main([]) == 1 and mod.main(["--dry-run"]) == 0
    assert list(tmp_path.iterdir()) == []


# ---- 자동 리뷰 #77 필수 보완 ----
def _cleanup_prompts(monkeypatch):
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or "y")
    return prompts


def test_cleanup_previous_still_runs_when_the_creation_preflight_fails_and_never_asks_the_creation_question(cloud, tmp_path, monkeypatch):
    """정리 명령이 새 서버용 사전 점검(기본 VPC·서브넷·이미지)에 막혀 과금 중인 자원을 못 지우던 문제."""
    calls = _wire_main(monkeypatch, cloud, tmp_path)
    prompts = _cleanup_prompts(monkeypatch)
    plan_id, _ = _run(cloud, tmp_path / "results", keep=True)

    def broken(c):
        raise CloudUnavailable("subnet lookup failed")
    monkeypatch.setattr(mod, "preflight", broken)
    assert mod.main(["--approve", "--cleanup-previous"]) == 0
    assert [r.id for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == plan_id] == []
    assert prompts and not any("서버 1대" in p for p in prompts)                                      # 생성 확인 문구를 묻지 않았다(정리 확인만)


def test_a_new_run_is_still_stopped_by_a_failing_preflight(cloud, tmp_path, monkeypatch, capsys):
    _wire_main(monkeypatch, cloud, tmp_path)
    _cleanup_prompts(monkeypatch)

    def broken(c):
        raise CloudUnavailable("subnet lookup failed")
    monkeypatch.setattr(mod, "preflight", broken)
    before = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    assert mod.main(["--approve"]) == 2
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before and "사전 점검에 실패" in capsys.readouterr().out


def test_resources_that_lost_their_tags_are_not_deleted_automatically_but_reported_for_manual_cleanup(cloud, tmp_path, monkeypatch, capsys, server_id_shape):
    """태그가 사라진 보안 그룹·역할·프로파일은 정리가 발견만 하고 지우지 못한다 — 약속을 좁히고 수동 정리 대상으로 알린다(서버는 기록한 ID로 계속 정리)."""
    _wire_main(monkeypatch, cloud, tmp_path)
    _cleanup_prompts(monkeypatch)
    plan_id, _ = _run(cloud, tmp_path / "results", keep=True)
    log = FileIntentLog(tmp_path / "results" / f"{mod.INTENTS_STEM}.json")
    ids = {e["resource_id"] for e in log.to_list() if e.get("resource_id")}
    sg = next(i for i in ids if i.startswith("sg-") and not i.startswith("sg-start"))
    role = next(i for i in ids if "ssm-role" in i)
    profile = next(i for i in ids if "ssm-profile" in i)
    server = next(i for i in ids if i.startswith("i-"))
    keys = ["provision-id", "env", "created-by", "owner", "purpose", "expires", "provision-spec"]
    cloud.ec2.delete_tags(Resources=[sg, server], Tags=[{"Key": k} for k in keys])
    cloud.iam.untag_role(RoleName=role, TagKeys=["provision-id", "env", "created-by", "owner", "purpose", "expires", "provision-spec"])
    cloud.iam.untag_instance_profile(InstanceProfileName=profile, TagKeys=["provision-id", "env", "created-by", "owner", "purpose", "expires", "provision-spec"])
    runs = _inspect(cloud, tmp_path / "results")
    assert {sg, role, profile} <= set(runs[0].untagged) and server in runs[0].untagged
    before = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    assert mod.main(["--approve", "--cleanup-previous"]) == 2                                         # 수동 정리가 남았으므로 성공으로 끝내지 않는다
    out = capsys.readouterr().out
    assert "수동 정리 필요" in out and "자동으로 지우지 않음" in out and mod.mask(server) in out                    # 서버도 수동 정리 목록에 나온다(자동 종료는 v03이 거부한다 — 자동 리뷰 #78)
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before                         # 아무것도 지우지 않았다(서버가 남은 채 의존 자원만 지우지 않는다)
    assert sg in {r.id for r in cloud.list_inventory(["security_group"])}


def test_one_server_that_lost_its_tag_stops_the_automatic_cleanup_of_the_whole_plan(cloud, tmp_path, monkeypatch, capsys, server_id_shape):
    """서버만 태그가 빠졌고 나머지는 태그가 있어도, 서버가 남은 채 보안 그룹·역할·프로파일만 지우면 실패·잔여가 생기므로 그 계획은 통째로 수동 정리다."""
    _wire_main(monkeypatch, cloud, tmp_path)
    _cleanup_prompts(monkeypatch)
    plan_id, _ = _run(cloud, tmp_path / "results", keep=True)
    log = FileIntentLog(tmp_path / "results" / f"{mod.INTENTS_STEM}.json")
    server = next(e["resource_id"] for e in log.to_list() if e.get("resource_id", "").startswith("i-"))
    cloud.ec2.delete_tags(Resources=[server], Tags=[{"Key": k} for k in ["provision-id", "env", "created-by", "owner", "purpose", "expires", "provision-spec"]])
    before = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    assert any(r.tags.get("provision-id") == plan_id for r in cloud.list_inventory(list(mod.RUN_KINDS)))        # 태그가 붙은 나머지가 있다
    assert mod.main(["--approve", "--cleanup-previous"]) == 2
    out = capsys.readouterr().out
    assert mod.mask(server) in out and "수동 정리 필요" in out         # 출력은 숫자 12자리 연속을 <ACCT>로 가린다 — 같은 규칙으로 비교한다
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before                         # 태그가 붙은 보안 그룹·역할·프로파일도 지우지 않았다
    assert "cleanup_previous:manual" in (tmp_path / "results" / "l2_start_audit.jsonl").read_text(encoding="utf-8")


def _gap(tmp_path, plan_id):
    """복구 상태를 바꾼 뒤 감사 기록 단계에서 죽은 흔적: 쓰기 전 기록만 있고 끝 기록이 없다."""
    now = datetime.now(timezone.utc)
    FileAuditLog(tmp_path / "audit.jsonl", lambda: now).append("resumed", resource_id=plan_id, code="resume:started")


def test_an_unfinished_recovery_record_in_the_audit_log_blocks_the_next_run_and_the_automatic_cleanup(cloud, tmp_path, monkeypatch, capsys):
    """`audit_incomplete`가 운영 흐름에서 쓰이지 않아, 복구 도중 죽은 흔적을 다음 실행이 지나치던 문제."""
    plan_id, _ = _run(cloud, tmp_path, keep=False)
    _gap(tmp_path, plan_id)
    runs = _inspect(cloud, tmp_path)
    assert runs[0].audit_gap and runs[0].blocking and runs[0].leftovers == []                         # 자원은 남지 않았어도 막는다
    assert "--acknowledge-audit-gap" in mod.previous_runs_message(runs)


def test_a_gap_only_in_the_audit_log_still_blocks(cloud, tmp_path):
    _gap(tmp_path, "plan-start-check-202611290000-ffff9999")
    runs = _inspect(cloud, tmp_path)
    assert [r.plan_id for r in runs] == ["plan-start-check-202611290000-ffff9999"] and runs[0].blocking and runs[0].status == "AUDIT_INCOMPLETE"


def test_main_skips_the_automatic_cleanup_of_a_plan_with_an_unfinished_audit_record_until_a_person_acknowledges(cloud, tmp_path, monkeypatch, capsys):
    _wire_main(monkeypatch, cloud, tmp_path)
    _cleanup_prompts(monkeypatch)
    results = tmp_path / "results"
    plan_id, _ = _run(cloud, results, keep=True, audit_name="l2_start_audit.jsonl")
    now = datetime.now(timezone.utc)
    FileAuditLog(results / "l2_start_audit.jsonl", lambda: now).append("resumed", resource_id=plan_id, code="resume:started")
    before = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    assert mod.main(["--approve", "--cleanup-previous"]) == 2
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before and "자동 정리를 건너뜀" in capsys.readouterr().out
    assert mod.main(["--acknowledge-audit-gap", plan_id]) == 0                                          # 사람이 확인했다고 표시한다(AWS에 연결하지 않는다)
    assert mod.main(["--approve", "--cleanup-previous"]) == 0
    assert [r.id for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == plan_id] == []


def test_acknowledging_writes_nothing_unless_there_is_an_unfinished_record_and_the_person_says_yes(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path / "audit.jsonl"
    assert mod.acknowledge_audit_gap(path, "plan-x", lambda: now, ask=lambda p: "y") == 2               # 감사 기록 자체가 없다
    FileAuditLog(path, lambda: now).append("resumed", resource_id="plan-x", code="resume:started")
    assert mod.acknowledge_audit_gap(path, "plan-other", lambda: now, ask=lambda p: "y") == 2           # 그 계획에는 끝나지 않은 기록이 없다
    assert mod.acknowledge_audit_gap(path, "plan-x", lambda: now, ask=lambda p: "n") == 1               # 사람이 거절했다
    assert len(FileAuditLog(path, lambda: now).entries) == 1
    assert mod.acknowledge_audit_gap(path, "plan-x", lambda: now, ask=lambda p: "y") == 0
    from server_guard.provision import audit_incomplete
    assert audit_incomplete(FileAuditLog(path, lambda: now)) == []


# ---- 자동 리뷰 #77 2차 필수 보완 ----
def test_acknowledging_closes_a_lone_confirm_not_created_request_too(tmp_path):
    """확인 명령이 `resume:acknowledged`만 남기면 `confirm_not_created:requested` 단독 불일치는 닫히지 않아 계획이 계속 막혔다."""
    from server_guard.provision import audit_incomplete
    now = datetime.now(timezone.utc)
    path = tmp_path / "audit.jsonl"
    FileAuditLog(path, lambda: now).append("resumed", resource_id="plan-x", actor="alice", code="confirm_not_created:requested", details={})
    assert audit_incomplete(FileAuditLog(path, lambda: now)) == ["plan-x"]
    assert mod.acknowledge_audit_gap(path, "plan-x", lambda: now, ask=lambda p: "y") == 0
    assert audit_incomplete(FileAuditLog(path, lambda: now)) == []                                     # 실제로 닫혔다


def test_acknowledging_closes_every_kind_and_every_count_for_the_plan_but_not_other_plans(tmp_path):
    from server_guard.provision import audit_incomplete
    now = datetime.now(timezone.utc)
    path = tmp_path / "audit.jsonl"
    log = FileAuditLog(path, lambda: now)
    for code in ("resume:started", "confirm_not_created:requested", "resume:started"):
        log.append("resumed", resource_id="plan-x", code=code, details={})
    log.append("resumed", resource_id="plan-y", code="resume:started", details={})
    asked: list[str] = []
    assert mod.acknowledge_audit_gap(path, "plan-x", lambda: now, ask=lambda p: asked.append(p) or "y") == 0
    assert audit_incomplete(FileAuditLog(path, lambda: now)) == ["plan-y"]                              # 다른 계획은 그대로
    assert "resume:started 2건" in asked[0] and "confirm_not_created:requested 1건" in asked[0]          # 무엇을 닫는지 묻는 말에 나온다


def test_the_claim_sees_an_unfinished_audit_record_written_after_the_startup_check(tmp_path):
    """시작 때 감사 기록이 깨끗했어도, 그 뒤 다른 프로세스가 `resume:started`를 남기고 의도 기록을 끝낸 채 죽으면 새 계획의 시작 등록이 최신 파일로 다시 보고 막아야 한다."""
    now = datetime.now(timezone.utc)
    audit_path = tmp_path / "l2_start_audit.jsonl"
    stale_view = FileAuditLog(audit_path, lambda: now)                                                  # 시작 때 본 (깨끗한) 감사 기록 객체
    intents = FileIntentLog(tmp_path / "intents.json")
    intents.claim_guard = mod._audit_gap_guard(audit_path, lambda: now)
    FileAuditLog(audit_path, lambda: now).append("resumed", resource_id="plan-other", code="resume:started", details={})      # 다른 프로세스가 그 뒤에 남긴 기록
    from server_guard.provision import audit_incomplete
    assert audit_incomplete(stale_view) == []                                                           # 낡은 객체는 못 본다(예전 방식이 놓치던 틈)
    assert intents.claim("plan-new", 2) == "audit_incomplete"                                           # 시작 등록은 최신 파일을 본다
    assert not intents.has("plan-new")                                                                  # 등록하지 않았다


def test_the_claim_guard_lets_a_clean_audit_through_and_blocks_an_unreadable_one(tmp_path):
    now = datetime.now(timezone.utc)
    audit_path = tmp_path / "audit.jsonl"
    intents = FileIntentLog(tmp_path / "intents.json")
    intents.claim_guard = mod._audit_gap_guard(audit_path, lambda: now)
    assert intents.claim("plan-a", 1) is None                                                           # 기록이 없거나 깨끗하면 통과
    intents.finish("plan-a")                                                                            # (끝나지 않은 배포가 있으면 `unresolved_deployment`가 먼저 막는다)
    audit_path.write_text("this is not a hash chain\n", encoding="utf-8")
    assert intents.claim("plan-b", 1) == "audit_unreadable"                                             # 읽을 수 없으면 모른다 → 막는다


def test_main_gives_the_shared_intent_log_the_audit_guard(cloud, tmp_path, monkeypatch):
    _wire_main(monkeypatch, cloud, tmp_path)
    seen = []

    def fake_run_check(**kw):
        seen.append(kw["intents"])
    monkeypatch.setattr(mod, "run_check", fake_run_check)
    try:
        mod.main(["--approve"])
    except mod.StartCheckFailed:                                                                       # 가짜 점검은 보고서를 채우지 않아 합격하지 못한다 — 여기서는 넘겨진 기록만 본다
        pass
    assert seen and seen[0].claim_guard is not None


# ---- 자동 리뷰 #77 3차: 전체 실행 잠금 ----
def _hold_run_lock(path):
    """다른 프로세스가 시작 실행 잠금을 쥐고 있는 상태를 만든다(동작 중인 첫 번째 실행). 잠금을 쥔 것을 확인한 뒤 돌려준다."""
    import subprocess, sys, os
    from pathlib import Path
    code = ("import sys, time\nfrom server_guard.l2_start_check import acquire_run_lock\n"
            "lock = acquire_run_lock(sys.argv[1])\nprint('held' if lock else 'busy', flush=True)\ntime.sleep(120)\n")
    env = {**os.environ, "PYTHONPATH": str(Path(mod.__file__).resolve().parents[1])}
    proc = subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True, env=env)
    assert proc.stdout.readline().strip() == "held"
    return proc


def _release(proc):
    proc.terminate()
    proc.wait(timeout=10)


def test_the_run_lock_is_exclusive_and_released_when_the_holder_ends(tmp_path):
    path = tmp_path / "l2_start_run.lock"
    holder = _hold_run_lock(path)
    try:
        assert mod.acquire_run_lock(path) is None                                                    # 다른 프로세스가 쥐고 있다
    finally:
        _release(holder)
    mine = mod.acquire_run_lock(path)                                                                # 프로세스가 끝나면(죽어도) 풀린다
    assert mine is not None
    assert mod.acquire_run_lock(path) is None                                                        # 같은 프로세스의 다른 시도도 막힌다(한 번에 한 실행)
    mine.release()
    again = mod.acquire_run_lock(path)
    assert again is not None
    again.release()


def test_a_second_command_does_nothing_while_another_start_run_is_alive(cloud, tmp_path, monkeypatch, capsys):
    """A가 `claim`만 저장한 직후(자원 의도 기록 전)에 B가 들어와도, B는 A를 중단된 실행으로 보고 복구·정리·새 생성을 하면 안 된다."""
    _wire_main(monkeypatch, cloud, tmp_path)
    _cleanup_prompts(monkeypatch)
    results = tmp_path / "results"
    log = FileIntentLog(results / f"{mod.INTENTS_STEM}.json")
    assert log.claim("plan-start-check-202611290000-aaaa1111", 4) is None                          # A: 시작 등록만 하고 멈춤
    before_file = (results / f"{mod.INTENTS_STEM}.json").read_text(encoding="utf-8")
    before_cloud = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    holder = _hold_run_lock(results / "l2_start_run.lock")
    try:
        for argv in (["--approve"], ["--approve", "--cleanup-previous"]):
            assert mod.main(argv) == 2
            assert "다른 시작 실행이 진행 중" in capsys.readouterr().out
    finally:
        _release(holder)
    assert (results / f"{mod.INTENTS_STEM}.json").read_text(encoding="utf-8") == before_file       # A의 시작 등록을 끝내지(`finished`) 않았다
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before_cloud               # 새로 만들지도 지우지도 않았다
    assert not (results / "l2_start_audit.jsonl").exists() or "resumed" not in (results / "l2_start_audit.jsonl").read_text(encoding="utf-8")   # 복구 기록도 남기지 않았다


def test_the_run_lock_is_released_when_main_ends_so_the_next_command_can_run(cloud, tmp_path, monkeypatch):
    _wire_main(monkeypatch, cloud, tmp_path)
    _cleanup_prompts(monkeypatch)
    results = tmp_path / "results"
    assert mod.main(["--approve", "--cleanup-previous"]) == 0                                       # 정리할 것이 없어 정상 종료
    after = mod.acquire_run_lock(results / "l2_start_run.lock")                                     # main이 끝났으니 잠금이 풀려 있다
    assert after is not None
    after.release()
