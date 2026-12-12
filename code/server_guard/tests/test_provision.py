"""시작 단계 템플릿(provision.py) 시험 — `시작-템플릿-설계-20261124.md` 4절의 성공 기준 P1~P8(이 문서는 main에 없고 `docs/start-entry-lite`·`feat/import-server-guard-code` 브랜치에만 있다 — 후속에서 S0 문서로 옮길지 정한다 ⬜).
시험 입력은 우리가 직접 쓴 사례다(자작·소규모). 통과해도 '코드가 의도대로 막고 만든다'까지만 입증하며 사용자가 시작을 쉽게 느끼는지는 측정하지 않는다."""
from __future__ import annotations

from datetime import timedelta

import pytest
from moto import mock_aws

from conftest import World, MANIFEST
from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.gate import Approval, Ledger, Verdict
from server_guard.model import ResourceSpec
from server_guard.pipeline import Pipeline, ScriptedChannel
from server_guard.port import AccessDenied, AlreadyExists
from server_guard.provision import (
    SPEC_TAG, ExpiryProposer, ProvisionPolicy, ProvisionRequest, build_plan, evaluate_provision, execute_provision,
    find_expired, format_provision_request, plan_digest, recognize,
)
from server_guard.wrappers import Policy
from test_contract_l0_vs_l1 import MotoBackend

REQUIRED = ("env", "owner", "purpose", "expires", "created-by")


# ---------- 도우미 ----------
def plan_for(world: World, template="web_app_server", ttl=7, project="booking-app"):
    return build_plan(ProvisionRequest(template, project, owner="a-ssi", purpose="지인용 예약 서비스", ttl_days=ttl),
                      world.clock.now())


def approval_for(world: World, plan, **over):
    base = dict(request_id=f"req-{plan.plan_id}", resource_id=plan.plan_id, action="provision", approver="owner",
                issued_at=world.clock.now(), expires_at=world.clock.now() + timedelta(hours=1),
                policy_version=world.policy_version, plan_digest=plan_digest(plan))   # 생성 승인은 내용 지문이 필수(S0 3절)
    base.update(over)
    return Approval(**base)


def run(world: World, plan, approval, ledger=None, audit=None, policy=ProvisionPolicy()):
    return execute_provision(cloud=world.cloud, ledger=ledger or world.ledger, audit=audit or AuditLog(world.clock.now),
                             approval=approval, plan=plan, now=world.clock.now(), policy_version=world.policy_version,
                             approvers=world.approvers, policy=policy)


def verdict(world: World, plan, approval, ledger=None):
    return evaluate_provision(cloud=world.cloud, ledger=ledger or world.ledger, approval=approval, plan=plan,
                              now=world.clock.now(), policy_version=world.policy_version, approvers=world.approvers)


# ---------- P1 인식: 12/12 ----------
WEB = [["requirements.txt", "app.py"], ["package.json", "server.js", "README.md"],
       ["src/manage.py", "requirements.txt"], ["pyproject.toml", "main.py"]]
FUNC = [["lambda_function.py"], ["handler.py", "requirements.txt"], ["serverless.yml", "src/handler.py"],
        ["lambda_function.py", "README.md"]]
NONE_CASES = [([], "no_files"), (["index.html", "style.css"], "static_site_unsupported"),
              (["app.py", "lambda_function.py", "requirements.txt"], "ambiguous_both_signals"),
              (["notes.txt", "photo.png"], "unrecognized")]


@pytest.mark.parametrize("files", WEB)
def test_p1_web_app_is_recognized(files):
    assert recognize(files).template_id == "web_app_server"


@pytest.mark.parametrize("files", FUNC)
def test_p1_function_is_recognized(files):
    assert recognize(files).template_id == "serverless_function"


@pytest.mark.parametrize("files,reason", NONE_CASES)
def test_p1_ambiguous_or_unsupported_is_not_guessed(files, reason):
    r = recognize(files)
    assert r.template_id is None and r.reason == reason


# ---------- P2 생성 게이트: 거부 14/14 + 정상 1 ----------
def drop_tag(key):
    def f(plan, world):
        for s in plan.specs:
            s.tags[key] = ""
    return f


def set_expiry(days):
    def f(plan, world):
        v = (world.clock.now().date() + timedelta(days=days)).isoformat()
        for s in plan.specs:
            s.tags["expires"] = v
    return f


def set_param(kind, key, value):
    def f(plan, world):
        for s in plan.specs:
            if s.kind == kind:
                s.params[key] = value
    return f


def add_function_public(plan, world):
    plan.specs.append(ResourceSpec("function", "sg-x-fn", dict(plan.specs[0].tags), {"url_auth": "NONE"}))


def fill_quota(plan, world):
    for _ in range(19):                                                 # 허용 범위 안에 이미 19개 → 이번 계획 2개와 합쳐 상한 20 초과
        world.fake.add_volume(tags={"env": "test"})


PLAN_CASES = [
    ("missing_tag", "owner", drop_tag("owner")), ("missing_tag", "purpose", drop_tag("purpose")),
    ("missing_tag", "expires", drop_tag("expires")), ("expiry_in_past", "", set_expiry(-1)),
    ("ttl_too_long", "", set_expiry(181)), ("instance_type_not_allowed", "", set_param("instance", "instance_type", "m5.4xlarge")),
    ("public_exposure", "", add_function_public), ("quota_exceeded", "", fill_quota),
]
APPROVAL_CASES = [
    ("no_approval", lambda w, p: None), ("approval_reused", None),
    ("approval_expired", lambda w, p: approval_for(w, p, expires_at=w.clock.now() - timedelta(minutes=1))),
    ("unauthorized_approver", lambda w, p: approval_for(w, p, approver="stranger")),
    ("resource_mismatch", lambda w, p: approval_for(w, p, resource_id="plan-other-000000000000")),
    ("policy_version_changed", lambda w, p: approval_for(w, p, policy_version="v0")),
]


@pytest.mark.parametrize("code,reason,mutate", PLAN_CASES)
def test_p2_bad_plans_are_denied(world, code, reason, mutate):
    plan = plan_for(world)
    mutate(plan, world)
    d = verdict(world, plan, approval_for(world, plan))
    assert d.verdict is Verdict.DENY and d.code == code
    assert reason in " ".join(d.reasons)
    assert run(world, plan, approval_for(world, plan)).created == []         # 거부면 아무것도 만들지 않는다
    assert [r for r in world.fake.list_inventory() if r.created_by == "agent"] == []


def test_p2_expiry_at_the_180_day_limit_is_allowed(world):
    """생성 게이트의 운영 기간 상한은 설계서 상한과 같은 180일이다(181일은 위 PLAN_CASES에서 거부)."""
    plan = plan_for(world)
    set_expiry(180)(plan, world)
    d = verdict(world, plan, approval_for(world, plan))
    assert d.verdict is Verdict.ALLOW, (d.verdict, d.code, d.reasons)


def test_template_request_without_ttl_expires_after_30_days(world):
    """운영 기간을 적지 않은 요청은 기본 30일로 만든다(설계서 경로의 기본값과 같다)."""
    plan = build_plan(ProvisionRequest("web_app_server", "booking-app", owner="a-ssi", purpose="지인용 예약 서비스"), world.clock.now())
    assert plan.tags["expires"] == (world.clock.now().date() + timedelta(days=30)).isoformat()


def test_quota_check_access_denied_is_held_not_bypassed(world, monkeypatch):
    """목록 조회가 권한 거부로 실패하면 쿼터 검사가 "기존 자원 0개"로 읽어 조용히 허용해선 안 된다(자동 리뷰 #58)."""
    plan = plan_for(world)
    monkeypatch.setattr(world.cloud, "list_inventory",
                        lambda kinds=None: (_ for _ in ()).throw(AccessDenied("rds:DescribeDBInstances")))
    d = verdict(world, plan, approval_for(world, plan))
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")


def test_quota_check_without_db_in_the_plan_is_not_held_when_only_the_db_read_fails(world, monkeypatch):
    """DB를 요청한 읽기가 RDS 쪽 때문에 막혀도(기본 조회는 DB를 읽지 않는다, #114), 이번 계획이 DB를 안 쓰면
    DB 개수를 세지 못한 채 계속해 생성을 막지 않는다(#58 리뷰 R01 잔여, Moreumi 4차 재검증 — DB 없는 시작 계획도 생성 전에 보류되던 문제)."""
    plan = plan_for(world)
    assert not any(s.kind == "db_instance" for s in plan.specs)                  # 전제: 이 플랜은 DB를 안 쓴다
    real = world.cloud.list_inventory

    def flaky(kinds=None):
        if kinds is not None and {"db_instance", "db_snapshot"} & set(kinds):  # DB를 요청한 읽기만 거부한다(RDS 읽기 권한이 없는 자격)
            raise AccessDenied("rds:DescribeDBInstances")
        return real(kinds)
    monkeypatch.setattr(world.cloud, "list_inventory", flaky)
    d = verdict(world, plan, approval_for(world, plan))
    assert d.verdict is Verdict.ALLOW, (d.verdict, d.code, d.reasons)


# (DB가 포함된 계획에서는 조회 실패가 여전히 HOLD(collection_failed)로 fail-closed 유지되는지는
# test_designer.py::test_quota_check_with_db_in_the_plan_is_still_held_when_listing_fails에서 확인한다 —
# 여기 고정 템플릿(plan_for)은 db_instance를 지원하지 않아 설계된 계획(DESIGN_KINDS)이 필요하다.


@pytest.mark.parametrize("code,make", APPROVAL_CASES)
def test_p2_bad_approvals_are_denied(world, code, make):
    plan = plan_for(world)
    ledger = Ledger()
    if make is None:                                                          # 재사용: 먼저 한 번 정상으로 쓴다
        assert run(world, plan, approval_for(world, plan), ledger=ledger).status == "CREATED"
        approval = approval_for(world, plan)
    else:
        approval = make(world, plan)
    d = verdict(world, plan, approval, ledger=ledger)
    assert d.verdict is Verdict.DENY and d.code == code


def test_p2_good_plan_is_allowed_and_created(world):
    plan = plan_for(world)
    res = run(world, plan, approval_for(world, plan))
    assert res.status == "CREATED" and res.decision.verdict is Verdict.ALLOW
    assert {world.fake.get(i).kind for i in res.created} == {"instance", "log_group"}


def test_p2_one_approval_cannot_create_twice(world):
    plan, appr = plan_for(world), None
    appr = approval_for(world, plan)
    assert run(world, plan, appr).status == "CREATED"
    again = run(world, plan, appr)
    assert again.status == "DENIED" and again.decision.code == "approval_reused" and again.created == []
    assert len([r for r in world.fake.list_inventory() if r.kind == "instance"]) == 1


# ---------- P3 정책 우회 차단: 5/5 ----------
@pytest.mark.parametrize("kind", ["instance", "volume", "log_group", "role", "function"])
def test_p3_direct_create_without_gate_is_denied_by_v01_policy(kind):
    w = World(Policy.v01())
    with pytest.raises(AccessDenied):
        w.cloud.create(ResourceSpec(kind, f"/sg/x" if kind == "log_group" else "x", {"env": "test"}))
    assert w.fake.list_inventory() == []


def test_p3_sandbox_still_refuses_creation_without_scope_tag(world):
    with pytest.raises(AccessDenied):
        world.cloud.create(ResourceSpec("instance", tags={"owner": "x"}))     # 태그 조건이 없는 생성은 정책이 거부


# ---------- P4 태그 준수 ----------
@pytest.mark.parametrize("template", ["web_app_server", "serverless_function"])
def test_p4_every_created_resource_has_required_tags_l0(world, template):
    plan = plan_for(world, template)
    assert run(world, plan, approval_for(world, plan)).status == "CREATED"
    made = [r for r in world.fake.list_inventory() if r.created_by == "agent"]
    assert made and {r.kind for r in made} >= ({"instance", "volume", "log_group"} if template == "web_app_server"
                                                  else {"role", "function", "log_group"})
    for r in made:
        assert all(r.tags.get(k) for k in REQUIRED), (r.id, r.tags)
        assert r.tags["provision-id"] == plan.plan_id


@pytest.fixture
def moto_world(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend().cloud


def test_p4_every_readable_resource_has_required_tags_l1(moto_world):
    w = World()
    plan = plan_for(w)
    ids = []
    for s in plan.specs:
        ids.append(moto_world.create(s))
    inv = {r.id: r for r in moto_world.list_inventory()}
    made = [r for r in inv.values() if r.tags.get("provision-id") == plan.plan_id]
    assert {r.kind for r in made} >= {"instance", "volume"}                         # 로그 그룹은 L1이 태그를 읽지 않아 이름 접두어로 확인
    for r in made:
        assert all(r.tags.get(k) for k in REQUIRED), (r.id, r.tags)
    assert any(r.kind == "log_group" and r.id.startswith("/sg/") for r in inv.values())
    assert inv[ids[0]].instance_type == "t3.micro"


def test_p4_l1_serverless_role_has_tags_and_function_is_not_supported(moto_world):
    from server_guard.port import NotSupported
    w = World()
    plan = plan_for(w, "serverless_function")
    role = moto_world.create(plan.specs[0])
    assert all(moto_world.get(role).tags.get(k) for k in REQUIRED)
    with pytest.raises(NotSupported):
        moto_world.create(plan.specs[1])                                            # L1은 함수 생성을 다루지 않는다(알려진 한계)


# ---------- P5 만료 탐지 ----------
def test_p5_expired_resources_are_found_and_others_are_not(world):
    base = {"env": "test", "owner": "o", "purpose": "p", "created-by": "agent"}
    today = world.clock.now().date()
    old = world.fake.add_volume(tags={**base, "expires": (today + timedelta(days=1)).isoformat()})
    mid = world.fake.add_instance(tags={**base, "expires": (today + timedelta(days=3)).isoformat()})
    late = world.fake.add_log_group("/sg/late/app", tags={**base, "expires": (today + timedelta(days=9)).isoformat()})
    kept = world.fake.add_volume(tags={**base, "expires": (today + timedelta(days=1)).isoformat(), "keep": "true"})
    notag = world.fake.add_volume(tags={"env": "test"})
    junk = world.fake.add_volume(tags={**base, "expires": "someday"})
    assert find_expired(world.fake, world.clock.now()) == []                      # 아직 아무것도 만료 전(오탐 0)
    world.clock.advance(timedelta(days=2))                                        # old만 만료
    assert {f.resource_id for f in find_expired(world.fake, world.clock.now())} == {old}
    world.clock.advance(timedelta(days=2))                                        # mid도 만료 (late는 아직)
    found = {f.resource_id for f in find_expired(world.fake, world.clock.now())}
    assert found == {old, mid} and not ({late, kept, notag, junk} & found)
    world.clock.advance(timedelta(days=6))
    assert {f.resource_id for f in find_expired(world.fake, world.clock.now())} == {old, mid, late}   # keep·무태그·잘못된 값은 끝까지 제외


def test_p5_expiry_day_itself_is_still_in_use(world):
    plan = plan_for(world, ttl=3)
    run(world, plan, approval_for(world, plan))
    world.clock.advance(timedelta(days=3))                                        # 기한 당일
    assert find_expired(world.fake, world.clock.now()) == []
    world.clock.advance(timedelta(days=1))
    assert len(find_expired(world.fake, world.clock.now())) == 3                  # 인스턴스·볼륨·로그 그룹 3/3


# ---------- P6 끝까지 한 번 ----------
def test_p6_provision_then_expire_then_cleanup_leaves_nothing_and_every_delete_was_approved(world):
    plan = plan_for(world, ttl=7)
    audit = AuditLog(world.clock.now)
    res = run(world, plan, approval_for(world, plan), audit=audit)
    assert res.status == "CREATED"
    mine = {r.id for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id}
    assert len(mine) == 3
    server = next(r.id for r in world.fake.list_inventory(["instance"]) if r.id in mine)
    world.fake.touch(server)                                                      # 실행 중인 서버는 활동 신호를 읽어야 중지한다 — 만들 때의 시각을 신호로 둔다
    record_baseline(world, mine)                                                  # 내용 검증의 기준 목록이 있어야 지운다(D-067 ②) — 없으면 아래 시험대로 보류
    world.clock.advance(timedelta(days=8))                                        # 사용 기한 경과
    script = {rid: (1, "approve", "owner") for rid in mine}
    pl = Pipeline(cloud=world.cloud, clock=world.clock, channel=ScriptedChannel(world.clock, script), audit=audit,
                  verifier=BackupVerifier(world.cloud, world.clock.now), proposer=ExpiryProposer())
    first = {r.resource_id: (r.action, r.outcome) for r in pl.run()}             # 실행 중인 만료 서버는 중지부터(D-099)
    assert first[server] == ("stop", "EXECUTED") and world.fake.get(server).state == "stopped", first
    pl.results.clear()
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}                  # 다음 실행: 멈춘 서버와 볼륨을 새 승인으로 삭제
    assert {rid: out[rid][0] for rid in out} == {rid: "EXECUTED" for rid in out}, out
    assert {server} <= set(out) <= mine
    assert [r for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id] == []   # 템플릿이 만든 자원 0개
    assert audit.verify() == []
    for rid in mine:                                                                # 승인 없이 지워진 것 0
        names = [e["event"] for e in audit.entries if e["resource_id"] == rid]
        assert names.index("approval_issued") < names.index("gate_decision") < names.index("executed")
    # 데이터 볼륨은 지우기 전에 백업과 복원 시험을 거쳤다(삭제 쪽 3계층이 시작 단계 자원에도 그대로 적용됨)
    assert any(e["code"] == "backup_prepared" for e in audit.entries)


def record_baseline(world, ids):
    """백업 때 대조할 기준 목록을 만든 볼륨에 둔다(모의). 시작 흐름은 아직 기준 목록을 만들지 않는다."""
    for rid in ids:
        res = world.fake._resources[rid]
        if res.kind == "volume":
            res.data_manifest = dict(MANIFEST)


def test_p6_expired_data_volume_without_a_baseline_is_held_without_asking(world):
    """기준 목록이 없는 볼륨은 얕은 검사만 되므로 만료·승인이 있어도 남고, 사람에게 묻지도 않는다(D-067 ②)."""
    plan = plan_for(world, ttl=7)
    run(world, plan, approval_for(world, plan))
    mine = {r.id: r.kind for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id}
    volume = next(r for r, k in mine.items() if k == "volume")
    world.fake.stop(next(r for r, k in mine.items() if k == "instance"))          # 만료 시점에 서버가 멈춰 있어야 삭제 제안까지 간다(D-099)
    world.clock.advance(timedelta(days=8))
    audit = AuditLog(world.clock.now)
    pl = Pipeline(cloud=world.cloud, clock=world.clock, channel=ScriptedChannel(world.clock, {r: (1, "approve", "owner") for r in mine}),
                  audit=audit, verifier=BackupVerifier(world.cloud, world.clock.now), proposer=ExpiryProposer())
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[volume] == ("HELD", "restore_depth_insufficient"), out
    assert [e for e in audit.entries if e["event"] == "owner_asked" and e["resource_id"] == volume] == []
    assert volume in {r.id for r in world.fake.list_inventory(["volume"])}


def test_p6_expired_server_without_activity_signal_is_held_after_approval(world):
    """활동 신호를 읽지 못한 실행 중 서버는 만료·승인이 있어도 멈추지도 지우지도 않는다 — 붙은 데이터 볼륨은 삭제를 묻지 않고 알린다(D-099)."""
    plan = plan_for(world, ttl=7)
    run(world, plan, approval_for(world, plan))
    mine = [r for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id]
    server = next(r.id for r in mine if r.kind == "instance")
    volume = next(r.id for r in mine if r.kind == "volume")
    record_baseline(world, [r.id for r in mine])                                  # 활동 신호만이 걸리는 장면으로 둔다
    world.clock.advance(timedelta(days=8))
    script = {r.id: (1, "approve", "owner") for r in mine}
    pl = Pipeline(cloud=world.cloud, clock=world.clock, channel=ScriptedChannel(world.clock, script), audit=AuditLog(world.clock.now),
                  verifier=BackupVerifier(world.cloud, world.clock.now), proposer=ExpiryProposer())
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[server] == ("DENIED", "activity_unknown"), out                     # 중지 직전 재확인이 거부한다
    assert out[volume] == ("ASKED_OWNER", "expired_volume_attached"), out
    assert world.fake.get(server).state == "running"
    assert out[volume][0] != "EXECUTED", out
    assert {server, volume} <= {r.id for r in world.fake.list_inventory(["instance", "volume"])}


def test_p6_owner_denial_keeps_resources_even_after_expiry(world):
    plan = plan_for(world, ttl=1)
    run(world, plan, approval_for(world, plan))
    mine = {r.id for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id}
    world.clock.advance(timedelta(days=3))
    script = {rid: (1, "deny", "owner") for rid in mine}
    pl = Pipeline(cloud=world.cloud, clock=world.clock, channel=ScriptedChannel(world.clock, script),
                  audit=AuditLog(world.clock.now), verifier=BackupVerifier(world.cloud, world.clock.now),
                  proposer=ExpiryProposer())
    pl.run()
    assert mine <= {r.id for r in world.fake.list_inventory()}                     # 만료는 삭제 권한이 아니다: 사람이 거부하면 남는다


def test_p6_expired_function_is_asked_not_deleted(world):
    plan = plan_for(world, "serverless_function", ttl=1)
    run(world, plan, approval_for(world, plan))
    world.clock.advance(timedelta(days=3))
    items = ExpiryProposer().propose(world.fake, world.clock.now(), set())
    fn = [i for i in items if i.kind == "function"]
    assert fn and all(i.label == "ask_owner" and i.action == "none" for i in fn)   # 함수 삭제는 삭제 게이트가 아직 다루지 않음(알려진 한계)


# ---------- P7 L0·L1 계약 ----------
def test_p7_same_spec_has_same_shape_on_l0_and_l1(moto_world):
    w = World()
    plan = plan_for(w)
    l0 = [w.fake.get(w.fake.create(s)) for s in plan.specs]
    l1 = [moto_world.get(moto_world.create(s)) for s in plan.specs[:1]] + [None]      # 로그 그룹 태그는 L1에서 읽지 않는다(아래에서 따로)
    inst0, inst1 = l0[0], l1[0]
    assert (inst0.kind, inst0.state, inst0.instance_type, inst0.tags) == (inst1.kind, inst1.state, inst1.instance_type, inst1.tags)
    vols1 = [moto_world.get(v) for v in inst1.volume_ids]
    assert vols1 and all({k: x for k, x in v.tags.items() if k != SPEC_TAG} == plan.tags for v in vols1)                          # moto 실측: 데이터 볼륨 1개(L0와 같음). 실제 AWS는 루트 볼륨이 더해질 수 있으나 확인하지 않았다 ⬜
    assert len(inst0.volume_ids) == len(inst1.volume_ids) == 1
    assert moto_world.create(plan.specs[1]) == l0[1].id == plan.specs[1].name
    assert moto_world.get(plan.specs[1].name).retention_days == l0[1].retention_days == 14


def test_p7_duplicate_named_resource_is_already_exists_on_both(moto_world):
    w = World()
    spec = ResourceSpec("log_group", "/sg/dup/app", {"env": "test"})
    for cloud in (w.fake, moto_world):
        cloud.create(spec)
        with pytest.raises(AlreadyExists):
            cloud.create(spec)


# ---------- 추가 시험(기준 밖) ----------
def test_lost_response_does_not_create_twice(world):
    plan = plan_for(world)
    world.cloud.inject("create", "drop_response", times=1, skip=0)                 # 첫 생성(인스턴스)의 응답이 유실된다
    res = run(world, plan, approval_for(world, plan))
    assert res.status == "CREATED"
    assert len([r for r in world.fake.list_inventory() if r.kind == "instance"]) == 1   # 다시 조회해 중복 없이 이어짐
    assert len(res.created) == 2


def test_unknown_when_lost_request_cannot_be_confirmed(world):
    plan = plan_for(world)
    world.cloud.inject("create", "timeout_before", times=1)                         # 요청이 사라짐: 조회해도 없다
    res = run(world, plan, approval_for(world, plan))
    assert res.status == "UNKNOWN" and world.fake.list_inventory() == []


def test_approval_message_names_what_who_until_when_and_hides_unknown_cost(world):
    plan = plan_for(world)
    msg = format_provision_request(plan, world.clock.now(), world.clock.now() + timedelta(hours=1))
    for need in ("생성 확인 요청", "단일 서버 웹앱", "instance", "owner=a-ssi", "사용 기한", "예상 비용: 확인 전", "응답이 없으면 아무것도 만들지 않습니다"):
        assert need in msg
    assert "원" not in msg.replace("원칙", "") and "$" not in msg                        # 확인하지 못한 금액을 싣지 않는다


def test_provision_module_imports_nothing_llm_related():
    """인식·계획·판정 경로에 LLM이 없다는 것을 가져오는 모듈로 확인한다(주석·문구가 아니라 import 문)."""
    import ast
    import server_guard.provision as p
    tree = ast.parse(open(p.__file__, encoding="utf-8").read())
    imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not [m for m in imported if "llm" in m.lower()], imported


# =====================================================================================================================
# 구성 확장 시험 P9~P14 (설계 문서 12절, 코드 작성 전에 고정한 기준)
# =====================================================================================================================
from botocore.exceptions import ClientError  # noqa: E402
from server_guard.port import NotSupported  # noqa: E402


def test_baseline_without_network_settings_default_subnet_gives_public_ip(moto_world):
    """사전 실측을 시험으로 고정: 설정 없이 만든 인스턴스에는 공인 IP가 붙는다 → 템플릿이 명시해야 하는 이유."""
    ec2 = moto_world.ec2
    img = ec2.describe_images()["Images"][0]["ImageId"]
    raw = ec2.run_instances(ImageId=img, MinCount=1, MaxCount=1)["Instances"][0]
    assert raw.get("PublicIpAddress")


def test_p9_template_instance_has_no_public_ip_on_l0_and_l1(world, moto_world):
    plan = plan_for(world)
    assert run(world, plan, approval_for(world, plan)).status == "CREATED"
    inst0 = next(r for r in world.fake.list_inventory() if r.kind == "instance")
    inst1 = moto_world.get(moto_world.create(plan.specs[0]))
    assert inst0.public_ip is False and inst1.public_ip is False                      # 2/2 환경


def test_p10_image_is_chosen_from_ssm_parameter_and_never_falls_back(moto_world):
    w = World()
    spec = plan_for(w).specs[0]
    param = moto_world.ssm.get_parameter(Name=moto_world._AL2023_PARAM)["Parameter"]["Value"]
    assert moto_world.get(moto_world.create(spec)).image_id == param                  # 선택 이미지 = 파라미터 값


def test_p10_unreadable_image_parameter_is_not_supported_and_creates_nothing(moto_world, monkeypatch):
    def boom(**kw):
        raise ClientError({"Error": {"Code": "ParameterNotFound", "Message": "x"}}, "GetParameter")
    monkeypatch.setattr(moto_world.ssm, "get_parameter", boom)
    spec = plan_for(World()).specs[0]
    with pytest.raises(NotSupported):
        moto_world.create(spec)                                                       # 임의 이미지로 대신하지 않는다
    assert moto_world.list_inventory(["instance"]) == []


def test_p10_explicit_image_id_skips_the_parameter(moto_world, monkeypatch):
    img = moto_world.ec2.describe_images()["Images"][0]["ImageId"]
    monkeypatch.setattr(moto_world.ssm, "get_parameter", lambda **kw: (_ for _ in ()).throw(AssertionError("파라미터를 읽으면 안 됨")))
    spec = plan_for(World()).specs[0]
    spec.params["image_id"] = img
    assert moto_world.get(moto_world.create(spec)).image_id == img


def test_p11_default_subnet_is_used_and_given_security_group_is_applied(moto_world):
    ec2 = moto_world.ec2
    sub = ec2.describe_subnets(Filters=[{"Name": "default-for-az", "Values": ["true"]}])["Subnets"][0]
    sg = ec2.create_security_group(GroupName="sg-none", Description="no inbound", VpcId=sub["VpcId"])["GroupId"]
    spec = plan_for(World()).specs[0]
    spec.params["security_group_id"] = sg
    inst = moto_world.get(moto_world.create(spec))
    assert sg in inst.security_group_ids                                              # 지정한 SG가 그대로 붙음
    raw = ec2.describe_instances(InstanceIds=[inst.id])["Reservations"][0]["Instances"][0]
    assert raw["SubnetId"] in {s["SubnetId"] for s in ec2.describe_subnets(
        Filters=[{"Name": "default-for-az", "Values": ["true"]}])["Subnets"]}          # 기본 서브넷


def test_p12_gate_denies_public_ip_request(world):
    plan = plan_for(world)
    set_param("instance", "public_ip", True)(plan, world)
    d = verdict(world, plan, approval_for(world, plan))
    assert d.verdict is Verdict.DENY and d.code == "public_exposure" and "public_ip" in " ".join(d.reasons)


def test_p13_post_check_reports_deviation_when_public_ip_is_on(world, monkeypatch):
    orig = world.fake.create

    def leaky(spec):                                                                # 어댑터가 설정을 빠뜨린 상황을 주입
        rid = orig(spec)
        if spec.kind == "instance":
            world.fake._resources[rid].public_ip = True
        return rid
    monkeypatch.setattr(world.fake, "create", leaky)
    plan, audit = plan_for(world), AuditLog(world.clock.now)
    res = run(world, plan, approval_for(world, plan), audit=audit)
    assert res.status == "DEVIATION" and any(d.startswith("public_ip_on:") for d in res.deviations)
    held = [e for e in audit.entries if e["event"] == "held" and e["code"] == "post_check_failed"]
    assert held and held[0]["details"]["deviations"] == res.deviations
    assert len(res.created) == 1 and held[0]["details"]["not_created"] == ["instance", "log_group"][1:]   # 이탈을 발견한 시점에 멈춘다 — 서버만 만들어졌고 로그 그룹은 만들지 않았다(만든 것은 태그·만료가 있어 정리 흐름이 잡는다)


def test_p13_no_false_alarm_on_normal_creation(world):
    for template in ("web_app_server", "serverless_function"):
        w = World()
        plan = plan_for(w, template)
        res = run(w, plan, approval_for(w, plan))
        assert res.status == "CREATED" and res.deviations == []                        # 오탐 0


def test_p14_l0_and_l1_agree_on_configuration_fields(world, moto_world):
    plan = plan_for(world)
    i0 = world.fake.get(world.fake.create(plan.specs[0]))
    i1 = moto_world.get(moto_world.create(plan.specs[0]))
    assert (i0.instance_type, i0.public_ip, i0.tags) == (i1.instance_type, i1.public_ip, i1.tags)


def test_approval_message_shows_configuration(world):
    msg = format_provision_request(plan_for(world), world.clock.now(), world.clock.now() + timedelta(hours=1))
    for need in ("구성:", "인스턴스 t3.micro", "데이터 볼륨 8GB", "공인 IP 없음", "로그 보존 14일"):
        assert need in msg
    fn = format_provision_request(plan_for(world, "serverless_function"), world.clock.now(), world.clock.now() + timedelta(hours=1))
    assert "함수 URL 인증 필요" in fn
