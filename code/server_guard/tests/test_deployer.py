"""③ 설계 기반 배포(deployer.py)와 생성 뒤 재확인(provision._post_check) 시험.

DB·보안 그룹·접속용 역할·프로파일을 만드는 어댑터는 팀원 몫(S0 5절)이라 아직 없다. 그래서 이 시험은 **어댑터가 지켜야 할 속성 계약**(자원 객체의 속성 이름 = 계획 인자 이름)을 따르는
작은 대역(`DesignCloud`)을 시험 안에 두고, 조립·승인·게이트·생성 뒤 재확인이 새 종류에서도 같은 규칙으로 도는지 확인한다. 고정 템플릿과 같은 모의 환경(World)을 감싸므로 기존 종류는 실제 모의 구현을 쓴다.
통과해도 "배포 조립과 재확인 규칙이 의도대로 돈다"까지만 입증한다(실제 어댑터·실제 AWS는 확인하지 않음)."""
from __future__ import annotations

import copy
import dataclasses
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from conftest import World
from server_guard.audit import AuditLog
from server_guard.deployer import make_approval, prepare_deployment, run_deployment
from server_guard.gate import Verdict
from server_guard.model import ResourceSpec
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable
from server_guard.provision import DESIGN_KINDS, ProvisionPolicy, plan_digest
from test_provision import moto_world  # noqa: F401  (moto 시험 환경 — 실제 어댑터가 IMDS를 읽는지 확인)

OPEN = ProvisionPolicy(supported_kinds=DESIGN_KINDS)
NEW_KINDS = ("security_group", "instance_profile", "db_instance")
REASON = "Flask 단일 서버, psycopg2가 있어 postgres 사용 — 감사 기록에만 남는다"


def profile():
    return {"project": "todo-app", "kind": "web_app", "needs": {"db": "sql", "db_engine": "postgres", "storage": "none"}}


def design_a():
    return {"project": "todo-app", "ttl_days": 7, "access": "ssm",
            "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True, "imds": "required"}},
                          {"kind": "db_instance", "params": {"engine": "postgres", "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
                                                             "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}},
                          {"kind": "log_group", "params": {"retention_days": 14}}],
            "reason": REASON}


class DesignCloud:
    """World의 모의 환경을 감싸고, 새 종류(보안 그룹·접속용 역할·프로파일·DB)를 **속성 계약대로** 저장하는 시험용 대역.
    `override[(kind, attr)] = 값`이면 그 속성을 계획과 다르게 돌려주고, `override[(kind, attr)] = MISSING`이면 속성을 읽을 수 없게 한다(어댑터가 노출하지 않는 경우)."""
    MISSING = object()

    def __init__(self, world: World, override=None, fail_on=None, lose_response_on=None, drop_request=False, fail_list_on=None, during_drop=None):
        self.w, self.base = world, world.cloud
        self.store: dict[str, SimpleNamespace] = {}
        self.attach: dict[str, dict] = {}                                        # 서버 id → 실제로 붙은 접속 자원(이름). 어댑터 속성 계약: `instance_profile`·`security_group_names`
        self.override, self.fail_on, self.lose_response_on = override or {}, fail_on, lose_response_on
        self.create_calls: list[str] = []
        self.n = 0
        self.drop_request, self.fail_list_on, self.list_calls, self.during_drop = drop_request, fail_list_on, 0, during_drop       # 응답 유실인데 요청이 반영되지 않은 경우 / 몇 번째 목록 조회를 실패시킬지

    # --- 읽기 ---
    def list_inventory(self, kinds=None):
        self.list_calls += 1
        if self.fail_list_on == self.list_calls:
            raise CloudUnavailable("목록 조회 실패")
        base = self.base.list_inventory(kinds)
        extra = [r for r in self.store.values() if kinds is None or r.kind in list(kinds)]
        return list(base) + extra

    def get(self, rid, kind=None):
        if rid in self.store:
            return self._view(self.store[rid])
        return self._view(self.base.get(rid))

    def _view(self, res):
        attrs = dict(vars(res)) if not isinstance(res, SimpleNamespace) else dict(res.__dict__)
        attrs.update(self.attach.get(attrs.get("id"), {}))
        for (kind, attr), value in self.override.items():
            if attrs.get("kind") == kind:
                if value is self.MISSING:
                    attrs.pop(attr, None)
                else:
                    attrs[attr] = value
        return SimpleNamespace(**attrs)

    # --- 쓰기 ---
    def create(self, spec: ResourceSpec) -> str:
        self.create_calls.append(spec.kind)
        if self.fail_on == len(self.create_calls):
            raise AccessDenied("create denied")
        if self.drop_request and self.lose_response_on == len(self.create_calls):
            if self.during_drop:
                self.during_drop()                                           # 이 요청이 유실되는 동안 다른 배포가 자원을 만든다(동시 실행)
            raise CloudTimeout("요청 유실(반영되지 않음)")
        if spec.kind in NEW_KINDS or (spec.kind == "role" and spec.params):
            self.n += 1
            rid = spec.name or f"{spec.kind}-{self.n}"
            attrs = {k: copy.deepcopy(v) for k, v in spec.params.items()}
            if spec.kind == "role" and "trust_service" in spec.params:      # 어댑터 속성 계약(리뷰 #64 3-3): 접속용 역할은 신뢰 정책이 깨끗하고 인라인 정책이 없는 채로 읽힌다
                attrs.setdefault("trust_policy_clean", True)
                attrs.setdefault("inline_policies", [])
            self.store[rid] = SimpleNamespace(id=rid, kind=spec.kind, tags=dict(spec.tags), created_by="agent", **attrs)
            if self.lose_response_on == len(self.create_calls):
                raise CloudTimeout("응답 유실")
            return rid
        if spec.kind == "instance":                                          # 이 대역은 접속 자원을 자기 저장소에 두므로, 모의 환경(L0)에는 그 이름을 넘기지 않는다(L0가 보안 그룹 이름·프로파일을 직접 확인하게 된 뒤에도 이 시험의 대상은 그대로다)
            base_spec = ResourceSpec(spec.kind, spec.name, spec.tags, {k: v for k, v in spec.params.items() if k not in ("security_group", "instance_profile")})
        else:
            base_spec = spec
        rid = self.base.create(base_spec)
        if spec.kind == "instance":
            self.attach[rid] = {"instance_profile": spec.params.get("instance_profile"),
                                "security_group_names": [spec.params["security_group"]] if spec.params.get("security_group") else None}
        if self.lose_response_on == len(self.create_calls):
            raise CloudTimeout("응답 유실")
        return rid


def approved(world: World, dep, **over):
    return make_approval(dep, request_id=f"req-{dep.plan.plan_id}", approver="owner", policy_version=world.policy_version, **over)


def deploy(world: World, dep, cloud, approval=None, audit=None, policy=OPEN, ledger=None):
    audit = audit or AuditLog(world.clock.now)
    res = run_deployment(dep, cloud=cloud, ledger=ledger or world.ledger, audit=audit, approval=approval or approved(world, dep),
                         now=world.clock.now(), policy_version=world.policy_version, approvers=world.approvers, policy=policy)
    return res, audit


_UNSET = object()


def prepare(world: World, design=_UNSET, audit=None, run_id="run00001"):
    """기본은 실행마다 같은 `run_id`로 고정해 계획 ID가 결정적이게 한다(고유성 자체는 아래 시험이 따로 확인)."""
    return prepare_deployment(profile(), design_a() if design is _UNSET else design, now=world.clock.now(), owner="a-ssi", purpose="지인용 예약 서비스",
                              audit=audit, run_id=run_id)


# ---------- 준비: 설계서 → 계획 + 지문 + 요청문 ----------
def test_prepare_returns_a_plan_a_digest_and_a_plain_language_request(world: World):
    res = prepare(world)
    assert res.ok and res.code == "ok"
    dep = res.deployment
    assert dep.digest == plan_digest(dep.plan, profile=profile(), design=dep.design)
    assert f"확인 코드: {dep.digest[:8]}" in dep.request_text
    for needle in ("설계서 기반 구성", "DB 1개(postgres, 외부 공개 아님, 암호화 켜짐, 20GB)", "외부에서 들어오는 연결 없음", "접속은 SSM(Session Manager)만",
                   "책임: owner=a-ssi", "응답이 없으면 아무것도 만들지 않습니다"):
        assert needle in dep.request_text
    assert "Flask" not in dep.request_text and "psycopg2" not in dep.request_text          # LLM 문장은 요청문에 없다
    assert dep.expires_at == dep.issued_at + timedelta(hours=1)


def test_a_rejected_design_gives_a_reason_code_no_deployment_and_an_audit_entry(world: World):
    audit = AuditLog(world.clock.now)
    bad = design_a()
    bad["resources"][1]["params"]["publicly_accessible"] = True
    res = prepare(world, bad, audit)
    assert not res.ok and res.deployment is None and res.code == "db_public"
    e = audit.entries[-1]
    assert e["event"] == "proposed" and e["code"] == "design_rejected:db_public" and e["details"]["kinds"] == []
    assert audit.verify() == []


def test_the_llm_sentence_is_in_the_audit_record_only_and_is_truncated(world: World):
    audit = AuditLog(world.clock.now)
    long = design_a()
    long["reason"] = "가" * 1000
    res = prepare(world, long, audit)
    d = audit.entries[-1]["details"]
    assert res.ok and len(d["reason_text"]) == 300 and d["kinds"] == [s.kind for s in res.deployment.plan.specs]
    audit2 = AuditLog(world.clock.now)
    prepare(world, design_a(), audit2)
    assert audit2.entries[-1]["details"]["reason_text"] == REASON and audit2.entries[-1]["code"] == "design_ok"


def test_a_secret_looking_reason_is_redacted_in_the_audit_record(world: World):
    audit = AuditLog(world.clock.now)
    d = design_a()
    d["reason"] = "키는 " + "AK" + "IA" + "ABCDEFGHIJKLMNOP" + " 입니다"      # 키 모양 가짜 값은 저장소 검사에 걸리지 않게 실행할 때 조립한다
    prepare(world, d, audit)
    assert audit.entries[-1]["details"]["reason_text"] == "<redacted>"


def test_a_non_dict_design_is_rejected_without_an_exception(world: World):
    for bad in (None, [], "x", 3):
        res = prepare(world, bad)
        assert not res.ok and res.code == "bad_design_shape"


def test_an_unhashable_profile_value_means_no_request_is_made(world: World):
    res = prepare_deployment({"project": "todo-app", "kind": "web_app", "needs": {"db_engine": "postgres"}, "handle": object()}, design_a(),
                             now=world.clock.now(), owner="a", purpose="p")
    assert not res.ok and res.code == "digest_uncomputable" and res.deployment is None


# ---------- 실행: 승인 → 생성 → 재확인 ----------
def test_an_approved_design_is_created_in_dependency_order_with_tags_and_audit(world: World):
    dep = prepare(world).deployment
    cloud = DesignCloud(world)
    res, audit = deploy(world, dep, cloud)
    assert res.status == "CREATED" and res.decision.verdict is Verdict.ALLOW and res.deviations == []
    assert cloud.create_calls == ["security_group", "role", "instance_profile", "instance", "db_instance", "log_group"]   # 의존 순서: 접속 자원 → 서버 → DB
    assert len(res.created) == 6
    for rid in res.created:                                                              # 모든 자원에 태그·만료일(정리 흐름이 잡을 근거)
        tags = cloud.get(rid).tags
        assert tags["env"] == "test" and tags["created-by"] == "agent" and tags["expires"] == dep.plan.tags["expires"] and tags["provision-id"] == dep.plan.plan_id
    assert [e["code"] for e in audit.entries if e["event"] == "provisioned"] == [s.kind for s in dep.plan.specs]
    assert audit.verify() == []


def test_the_same_approval_cannot_deploy_twice(world: World):
    dep = prepare(world).deployment
    appr = approved(world, dep)
    cloud = DesignCloud(world)
    assert deploy(world, dep, cloud, appr)[0].status == "CREATED"
    again, _ = deploy(world, dep, cloud, appr)
    assert again.status == "DENIED" and again.decision.code == "approval_reused" and len(cloud.create_calls) == 6


def test_the_default_policy_denies_new_kinds_and_creates_nothing(world: World):
    dep = prepare(world).deployment
    cloud = DesignCloud(world)
    res, audit = deploy(world, dep, cloud, policy=ProvisionPolicy())
    assert res.status == "DENIED" and res.decision.code == "kind_not_supported" and cloud.create_calls == [] and res.created == []
    assert any(e["event"] == "gate_decision" and "kind_not_supported" in e["code"] for e in audit.entries)


def test_a_missing_denied_or_wrong_approval_creates_nothing(world: World):
    dep = prepare(world).deployment
    expired = dataclasses.replace(approved(world, dep), expires_at=world.clock.now() - timedelta(minutes=1))
    for approval in (None, expired, make_approval(dep, request_id="req-x", approver="stranger", policy_version=world.policy_version)):
        cloud = DesignCloud(world)
        res = run_deployment(dep, cloud=cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=approval, now=world.clock.now(),
                             policy_version=world.policy_version, approvers=world.approvers, policy=OPEN)
        assert res.status == "DENIED" and cloud.create_calls == []


def test_an_approval_for_a_different_design_does_not_cover_this_one(world: World):
    """승인은 내용 지문에 묶인다: 다른 설계서(예: DB 용량을 키움)를 승인한 응답으로는 이 배포를 만들 수 없다."""
    dep = prepare(world).deployment
    other = design_a()
    other["resources"][1]["params"]["allocated_storage_gb"] = 30
    dep2 = prepare(world, other).deployment
    assert dep.digest != dep2.digest and dep.plan.plan_id == dep2.plan.plan_id                # 계획 ID는 같아도 지문이 다르다
    cloud = DesignCloud(world)
    res, _ = deploy(world, dep, cloud, approval=approved(world, dep2))
    assert res.status == "DENIED" and res.decision.code == "design_not_in_plan" and cloud.create_calls == []


def test_changing_the_plan_after_approval_is_refused_at_execution(world: World):
    dep = prepare(world).deployment
    appr = approved(world, dep)
    dep.plan.specs.append(ResourceSpec("log_group", "/sg/todo-app/extra", dict(dep.plan.tags), {"retention_days": 14}))
    cloud = DesignCloud(world)
    res, _ = deploy(world, dep, cloud, approval=appr)
    assert res.status == "DENIED" and res.decision.code == "design_not_in_plan" and cloud.create_calls == []


def test_changing_the_design_after_approval_is_refused_at_execution(world: World):
    dep = prepare(world).deployment
    appr = approved(world, dep)
    dep.design["resources"][2]["params"]["retention_days"] = 7                                 # 설계서 값을 승인 뒤에 바꿈(지문은 설계서를 포함한다)
    res, _ = deploy(world, dep, DesignCloud(world), approval=appr)
    assert res.status == "DENIED" and res.decision.code == "design_not_in_plan"


# ---------- 생성 뒤 재확인(어댑터가 계획과 다르게 만든 경우) ----------
DEVIATIONS = [
    (("security_group", "ingress"), [{"port": 22, "cidr": "0.0.0.0/0"}], "ingress_mismatch"),
    (("db_instance", "publicly_accessible"), True, "publicly_accessible_mismatch"),
    (("db_instance", "storage_encrypted"), False, "storage_encrypted_mismatch"),
    (("db_instance", "multi_az"), True, "multi_az_mismatch"),
    (("db_instance", "engine"), "mysql", "engine_mismatch"),
    (("db_instance", "instance_class"), "db.r5.24xlarge", "instance_class_mismatch"),
    (("role", "managed_policy_arns"), ["arn:aws:iam::aws:policy/AdministratorAccess"], "managed_policy_arns_mismatch"),
    (("role", "trust_service"), "lambda.amazonaws.com", "trust_service_mismatch"),
    (("instance_profile", "role"), "some-admin-role", "role_mismatch"),
    (("instance", "imds"), "optional", "imds_not_required"),
    (("security_group", "egress_ports"), [443, 22], "egress_ports_mismatch"),
    (("security_group", "egress_ports"), [], "egress_ports_mismatch"),
    (("instance", "public_ip"), True, None),          # 계획도 public_ip=True(SSM)라서 이탈이 아니다 — 아래 별도 시험에서 계획이 False일 때를 본다
]


@pytest.mark.parametrize("key,value,expected", [d for d in DEVIATIONS if d[2]])
def test_a_resource_created_differently_from_the_plan_is_reported_as_a_deviation(world: World, key, value, expected):
    dep = prepare(world).deployment
    cloud = DesignCloud(world, override={key: value})
    res, audit = deploy(world, dep, cloud)
    assert res.status == "DEVIATION" and any(d.startswith(expected + ":") for d in res.deviations), res.deviations
    held = [e for e in audit.entries if e["event"] == "held"][-1]
    assert held["code"] == "post_check_failed" and held["details"]["created"] == res.created                  # 만든 자원 목록이 기록된다(정리 흐름이 잡는다)
    order = ["security_group", "role", "instance_profile", "instance", "db_instance", "log_group"]
    n = order.index(key[0]) + 1
    assert len(res.created) == n and cloud.create_calls == order[:n]                                           # 이탈을 발견한 자원에서 멈춘다 — 그 보안 그룹을 쓸 서버 등 뒤 자원은 만들지 않는다
    assert held["details"]["not_created"] == order[n:]


@pytest.mark.parametrize("key", [("security_group", "ingress"), ("db_instance", "publicly_accessible"), ("db_instance", "storage_encrypted"),
                                 ("db_instance", "multi_az"), ("db_instance", "engine"), ("db_instance", "instance_class"),
                                 ("role", "trust_service"), ("role", "managed_policy_arns"), ("instance_profile", "role"),
                                 ("role", "trust_policy_clean"), ("role", "inline_policies"),
                                 ("security_group", "egress_ports"), ("instance", "imds")])
def test_an_attribute_the_adapter_does_not_expose_is_never_treated_as_fine(world: World, key):
    dep = prepare(world).deployment
    res, _ = deploy(world, dep, DesignCloud(world, override={key: DesignCloud.MISSING}))
    assert res.status == "DEVIATION" and any(d.startswith(f"post_check_unavailable:{key[0]}.{key[1]}:") for d in res.deviations), res.deviations
    assert len(res.created) < 6                                                                                # 확인하지 못한 자원에서 멈춘다


def test_a_public_ip_that_the_plan_did_not_ask_for_is_still_reported(world: World):
    d = {"project": "todo-app", "resources": [{"kind": "instance"}]}
    dep = prepare(world, d).deployment
    cloud = DesignCloud(world, override={("instance", "public_ip"): True})
    res, _ = deploy(world, dep, cloud, policy=ProvisionPolicy())
    assert res.status == "DEVIATION" and any(x.startswith("public_ip_on:") for x in res.deviations)


def test_a_failed_read_after_creation_is_reported_as_unavailable_not_as_fine(world: World, monkeypatch):
    dep = prepare(world).deployment
    cloud = DesignCloud(world)
    orig = cloud.get

    def flaky(rid, kind=None):
        if rid in cloud.store and cloud.store[rid].kind == "db_instance":
            raise CloudTimeout("읽기 실패")
        return orig(rid, kind)
    cloud.get = flaky
    res, _ = deploy(world, dep, cloud)
    assert res.status == "DEVIATION" and any(x.startswith("post_check_unavailable:") and "db" in x for x in res.deviations)


# ---------- 중간 실패 ----------
def test_a_denied_creation_midway_keeps_what_was_created_and_reports_it(world: World):
    dep = prepare(world).deployment
    cloud = DesignCloud(world, fail_on=4)                                                      # 보안 그룹·역할·프로파일까지 만들고 서버 생성이 거부됨
    res, audit = deploy(world, dep, cloud)
    assert res.status == "DENIED" and res.detail == "create_denied" and len(res.created) == 3
    assert [cloud.get(r).kind for r in res.created] == ["security_group", "role", "instance_profile"]
    assert all(cloud.get(r).tags["expires"] for r in res.created)                              # 남은 자원도 만료일이 있어 정리 흐름이 잡는다
    assert [e["code"] for e in audit.entries if e["event"] == "provisioned"] == ["security_group", "role", "instance_profile"]
    assert any(e["event"] == "denied" and e["code"] == "create_denied" for e in audit.entries)
    assert len(cloud.create_calls) == 4                                                         # 거부 뒤 나머지(DB·로그 그룹)는 시도하지 않는다


def test_a_lost_response_for_a_new_kind_is_found_again_and_not_created_twice(world: World):
    dep = prepare(world).deployment
    cloud = DesignCloud(world, lose_response_on=1)                                              # 첫 자원(보안 그룹) 생성은 반영됐지만 응답이 유실됨
    res, _ = deploy(world, dep, cloud)
    assert res.status == "CREATED" and cloud.create_calls.count("security_group") == 1 and len(res.created) == 6


# ---------- 고정 템플릿과 같은 경로(기본 정책)로 설계서 기반 배포 ----------
def test_a_design_without_new_kinds_deploys_on_the_plain_mock_environment_with_the_default_policy(world: World):
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance", "params": {"data_volume_gb": 8}}, {"kind": "log_group"}]}
    dep = prepare(world, d).deployment
    res, audit = deploy(world, dep, world.cloud, policy=ProvisionPolicy())
    assert res.status == "CREATED" and {world.fake.get(i).kind for i in res.created} == {"instance", "log_group"}    # 데이터 볼륨은 서버와 함께 만들어져 created에는 서버만 나온다
    assert {r.kind for r in world.fake.list_inventory() if r.tags.get("provision-id") == dep.plan.plan_id} == {"instance", "log_group", "volume"}   # 딸린 볼륨도 같은 태그를 갖는다
    inst = next(world.fake.get(i) for i in res.created if world.fake.get(i).kind == "instance")
    assert inst.public_ip is False and inst.instance_type == "t3.micro"
    assert len([e for e in audit.entries if e["event"] == "provisioned"]) == 2                 # 감사 기록은 계획의 자원 2개(서버·로그 그룹)


def test_the_deployed_resources_are_picked_up_by_the_expiry_flow(world: World):
    """만료일이 지나면 기존 정리 흐름이 배포된 자원을 찾는다(태그·만료일 계약)."""
    from server_guard.provision import find_expired
    d = {"project": "todo-app", "ttl_days": 1, "resources": [{"kind": "instance", "params": {"data_volume_gb": 8}}, {"kind": "log_group"}]}
    dep = prepare(world, d).deployment
    res, _ = deploy(world, dep, world.cloud, policy=ProvisionPolicy())
    assert res.status == "CREATED"
    assert find_expired(world.cloud, world.clock.now()) == []
    world.clock.advance(timedelta(days=3))
    found = {f.resource_id for f in find_expired(world.cloud, world.clock.now())}
    assert set(res.created) <= found and len(found) == 3                                       # 서버·로그 그룹 + 서버에 딸린 데이터 볼륨(같은 태그·만료일)


def test_deployer_imports_nothing_llm_related():
    import inspect
    from server_guard import deployer
    src = inspect.getsource(deployer)
    for word in ("openai", "anthropic", "llm_arm", "interpreters", "import requests"):
        assert word not in src.replace("LLM은 이 경로에 없다", "")


def test_the_approval_expires_at_the_time_shown_in_the_request(world: World):
    """요청문에 보인 만료 시각이 지나면 같은 승인으로 만들 수 없다(오래 방치된 승인으로 나중에 만드는 것을 막는다)."""
    dep = prepare(world).deployment
    appr = approved(world, dep)
    assert appr.expires_at == dep.expires_at == dep.issued_at + timedelta(hours=1)
    world.clock.advance(timedelta(minutes=61))
    cloud = DesignCloud(world)
    res, _ = deploy(world, dep, cloud, approval=appr)
    assert res.status == "DENIED" and res.decision.code == "approval_expired" and cloud.create_calls == []


def test_an_instance_whose_imds_cannot_be_read_is_never_treated_as_safe(world: World):
    """자동 리뷰: IMDS 값을 읽지 못해도(None) 안전하게 설정됐다고 통과시키던 문제."""
    dep = prepare(world).deployment
    res, _ = deploy(world, dep, DesignCloud(world, override={("instance", "imds"): None}))
    assert res.status == "DEVIATION" and any(d.startswith("post_check_unavailable:instance.imds:") for d in res.deviations)
    assert len(res.created) == 4                                                                                  # 서버에서 멈춘다(DB·로그 그룹은 만들지 않음)


def test_the_mock_environment_exposes_imds_as_required_so_a_normal_deployment_is_not_a_false_alarm(world: World):
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance"}]}
    dep = prepare(world, d).deployment
    res, _ = deploy(world, dep, world.cloud, policy=ProvisionPolicy())
    assert res.status == "CREATED" and world.fake.get(res.created[0]).imds == "required"


def test_the_real_adapter_reads_imds_from_the_instance_metadata_options(moto_world):
    """moto로 만든 서버를 실제 어댑터가 읽으면 IMDSv2 강제 값이 보인다(생성은 HttpTokens=required로 한다)."""
    from server_guard.provision import ProvisionRequest, build_plan
    plan = build_plan(ProvisionRequest("web_app_server", "booking-app", owner="a", purpose="p", ttl_days=7), World().clock.now())
    iid = moto_world.create(plan.specs[0])
    assert moto_world.get(iid).imds == "required"


def test_a_digest_that_cannot_be_computed_is_audited_as_a_rejection_not_as_a_good_design(world: World):
    """자동 리뷰: 지문을 못 만든 요청이 감사 기록에는 design_ok로 남던 문제."""
    audit = AuditLog(world.clock.now)
    res = prepare_deployment({"project": "todo-app", "kind": "web_app", "needs": {"db_engine": "postgres"}, "handle": object()}, design_a(), now=world.clock.now(),
                             owner="a", purpose="p", audit=audit)
    assert not res.ok and res.code == "digest_uncomputable"
    e = audit.entries[-1]
    assert e["event"] == "proposed" and e["code"] == "design_rejected:digest_uncomputable" and e["details"]["kinds"] == []
    assert all(x["code"] != "design_ok" for x in audit.entries)


# ---- 자동 리뷰: 같은 분의 이전 배포를 이번 요청의 결과로 오인하지 않는다 ----
def _second_deploy_with_the_same_plan_id(world: World, **faults):
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance"}]}
    first = prepare(world, d).deployment
    res1, _ = deploy(world, first, DesignCloud(world))
    assert res1.status == "CREATED"
    second = prepare(world, d).deployment                                    # 같은 프로젝트·같은 분 → 같은 계획 ID
    assert second.plan.plan_id == first.plan.plan_id
    cloud = DesignCloud(world, **faults)
    appr = make_approval(second, request_id="req-second", approver="owner", policy_version=world.policy_version)
    res2, audit = deploy(world, second, cloud, approval=appr, policy=ProvisionPolicy())
    return res1, res2, audit, cloud


def test_a_lost_request_that_never_landed_is_not_confused_with_the_previous_deployment_of_the_same_minute(world: World):
    res1, res2, audit, cloud = _second_deploy_with_the_same_plan_id(world, lose_response_on=1, drop_request=True)
    assert res2.status == "UNKNOWN" and res2.created == []                   # 이전 배포의 서버를 이번 결과로 보고하지 않는다
    assert res2.created != res1.created and any(e["event"] == "unknown" for e in audit.entries)
    assert len([r for r in world.fake.list_inventory(["instance"])]) == 1    # 서버는 처음 배포한 1대뿐(이번 요청은 반영되지 않았다)


def test_a_lost_response_of_a_request_that_did_land_still_finds_the_new_resource_not_the_old_one(world: World):
    res1, res2, _, cloud = _second_deploy_with_the_same_plan_id(world, lose_response_on=1)
    assert res2.status == "CREATED" and len(res2.created) == 1 and res2.created != res1.created
    assert len(world.fake.list_inventory(["instance"])) == 2                 # 이전 서버 + 이번에 새로 만든 서버(중복 없이 정확히 하나)


def test_when_the_resource_list_before_creation_is_unavailable_a_lost_response_is_never_guessed(world: World):
    """생성 직전 목록을 읽지 못하면 이전 자원과 새 자원을 구분할 수 없다 — 찾지 않고 불명으로 보고한다."""
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance"}]}
    dep = prepare(world, d).deployment
    cloud = DesignCloud(world, lose_response_on=1, fail_list_on=3)           # 1·2번은 게이트의 한도 확인(기본 조회 + DB를 따로 읽음, #114), 3번이 생성 직전 목록
    res, audit = deploy(world, dep, cloud, policy=ProvisionPolicy())
    assert res.status == "UNKNOWN" and res.created == [] and any(e["event"] == "unknown" for e in audit.entries)


def test_each_deployment_gets_its_own_plan_id_and_tag_by_default(world: World):
    """run_id를 따로 정하지 않으면 배포마다 무작위 값이 들어가 같은 프로젝트·같은 분에도 계획 ID가 다르다."""
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance"}]}
    a = prepare_deployment(profile(), d, now=world.clock.now(), owner="a", purpose="p").deployment
    b = prepare_deployment(profile(), d, now=world.clock.now(), owner="a", purpose="p").deployment
    assert a.plan.plan_id != b.plan.plan_id and a.digest != b.digest
    assert a.plan.plan_id.startswith("plan-todo-app-") and {s.tags["provision-id"] for s in a.plan.specs} == {a.plan.plan_id}
    assert len(a.plan.plan_id.rsplit("-", 1)[1]) == 12


def test_a_deployment_that_starts_at_the_same_time_is_not_mistaken_for_this_one_when_a_response_is_lost(world: World):
    """자동 리뷰: 같은 분에 시작한 다른 배포가 이번 요청의 응답 유실 동안 자원을 만들어도 이번 결과로 오인하면 안 된다(생성 직전 목록만으로는 막지 못하는 동시 실행)."""
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance"}]}
    a = prepare_deployment(profile(), d, now=world.clock.now(), owner="a", purpose="p").deployment            # 동시에 시작한 두 배포
    b = prepare_deployment(profile(), d, now=world.clock.now(), owner="a", purpose="p").deployment
    made = []
    cloud = DesignCloud(world, lose_response_on=1, drop_request=True, during_drop=lambda: made.append(world.cloud.create(a.plan.specs[0])))
    appr = make_approval(b, request_id="req-b", approver="owner", policy_version=world.policy_version)
    res, audit = deploy(world, b, cloud, approval=appr, policy=ProvisionPolicy())
    assert made and res.status == "UNKNOWN" and res.created == []                                              # A의 서버를 B의 결과로 보고하지 않는다
    assert any(e["event"] == "unknown" for e in audit.entries)
    assert world.fake.get(made[0]).tags["provision-id"] == a.plan.plan_id != b.plan.plan_id


def test_with_a_shared_run_id_the_same_concurrency_would_be_ambiguous_so_the_unique_id_is_what_protects(world: World):
    """고유 식별자가 방어선임을 고정한다: 두 배포가 같은 run_id를 쓰면(=계획 ID가 같으면) 위 상황을 구분할 수 없다."""
    d = {"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "instance"}]}
    a = prepare_deployment(profile(), d, now=world.clock.now(), owner="a", purpose="p", run_id="samesame").deployment
    b = prepare_deployment(profile(), d, now=world.clock.now(), owner="a", purpose="p", run_id="samesame").deployment
    assert a.plan.plan_id == b.plan.plan_id
    made = []
    cloud = DesignCloud(world, lose_response_on=1, drop_request=True, during_drop=lambda: made.append(world.cloud.create(a.plan.specs[0])))
    appr = make_approval(b, request_id="req-b", approver="owner", policy_version=world.policy_version)
    res, _ = deploy(world, b, cloud, approval=appr, policy=ProvisionPolicy())
    assert res.status == "CREATED" and res.created == made                                                     # 구분할 수 없어 A의 서버를 B의 결과로 본다 — 그래서 run_id는 배포마다 달라야 한다


# ---- 자동 리뷰(#53 3차): 프로세스가 중간에 죽어도(재시작) 중복 생성 없이 확정한다 — S0 C2 ----
class Crash(BaseException):
    """프로세스가 죽은 것을 흉내 낸다(실행 코드가 잡는 클라우드 오류가 아니므로 그대로 밖으로 나간다)."""


class CrashingCloud:
    """`mode="after"`: 클라우드에 반영된 직후 죽는다(응답·기록을 못 받음). `mode="before"`: 요청을 보내기 전에 죽는다."""
    def __init__(self, cloud, at: int, mode: str) -> None:
        self.cloud, self.at, self.mode, self.n = cloud, at, mode, 0

    def __getattr__(self, name):
        return getattr(self.cloud, name)

    def create(self, spec):
        self.n += 1
        if self.mode == "before" and self.n == self.at:
            raise Crash()
        rid = self.cloud.create(spec)
        if self.mode == "after" and self.n == self.at:
            raise Crash()
        return rid


def _made(world: World):
    """만들어진 서버·로그 그룹의 종류 목록(모의 환경은 서버를 만들 때 데이터 볼륨도 함께 만들므로 볼륨은 세지 않는다)."""
    return sorted(r.kind for r in world.fake.list_inventory() if r.kind in ("instance", "log_group"))


def _simple_design():
    return {"project": "todo-app", "ttl_days": 7,
            "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False}},
                          {"kind": "log_group", "params": {"retention_days": 14}}]}


def _prepared(world: World, run_id="aaaa1111"):
    prep = prepare_deployment(profile(), _simple_design(), now=world.clock.now(), owner="a", purpose="p", run_id=run_id)
    assert prep.ok
    return prep.deployment, make_approval(prep.deployment, request_id=f"req-{run_id}", approver="owner", policy_version=world.policy_version)


def _run(world: World, dep, appr, cloud, intents):
    return run_deployment(dep, cloud=cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr, now=world.clock.now(),
                          policy_version=world.policy_version, approvers=world.approvers, intents=intents, clock=world.clock.now)   # 의도 시각도 모의 시계로(재시작 시험의 `now`와 같은 시간축)


def _restored(intents):
    from server_guard.provision import CreateIntentLog
    return CreateIntentLog.from_list(intents.to_list())                    # 디스크에 적었다가 다시 읽은 것처럼 직렬화를 거친다


def test_a_restart_after_the_first_resource_landed_confirms_it_and_never_creates_it_again(world: World):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import CreateIntentLog
    dep, appr = _prepared(world)
    intents = CreateIntentLog()
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="after"), intents)
    assert _made(world) == ["instance"]                                                   # 서버는 이미 만들어졌다(기록은 못 남김)
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_restored(intents), audit=_aud())
    assert res.status == "PARTIAL" and len(res.created) == 1 and res.missing == [1] and res.unknown == []
    assert _made(world) == ["instance"]                                                   # 확정만 하고 다시 만들지 않는다


def test_a_restart_after_every_resource_landed_reports_created(world: World):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import CreateIntentLog
    dep, appr = _prepared(world)
    intents = CreateIntentLog()
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=2, mode="after"), intents)
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_restored(intents), audit=_aud())
    assert res.status == "CREATED" and len(res.created) == 2 and res.missing == []
    assert _made(world) == ["instance", "log_group"]                                       # 중복 없이 각 1개


def test_a_restart_cannot_tell_whether_the_request_was_sent_and_never_guesses(world: World):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import CreateIntentLog
    dep, appr = _prepared(world)
    intents = CreateIntentLog()
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), intents)
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_restored(intents), audit=_aud())
    assert res.status == "UNKNOWN" and res.created == [] and res.unknown == [0] and res.missing == [1]      # 요청을 보냈는지 모른다 → 만들어지지 않았다고 단정하지 않는다
    assert world.fake.list_inventory() == []


def test_a_restart_never_guesses_when_the_resource_list_cannot_be_read(world: World):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import CreateIntentLog
    dep, appr = _prepared(world)
    intents = CreateIntentLog()
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="after"), intents)
    flaky = DesignCloud(world, fail_list_on=1)                                           # 첫 목록 조회가 실패하는 클라우드
    res = resume_deployment(dep.plan.plan_id, cloud=flaky, intents=_restored(intents), audit=_aud())
    assert res.status == "UNKNOWN" and res.unknown == [0] and res.created == []         # 못 읽었으면 "만들어지지 않았다"고 추정하지 않는다


def test_resume_does_not_claim_a_resource_that_belongs_to_another_deployment(world: World):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import CreateIntentLog
    dep_a, appr_a = _prepared(world, "aaaa1111")
    ok = _run(world, dep_a, appr_a, world.cloud, CreateIntentLog())
    assert ok.status == "CREATED"
    dep_b, appr_b = _prepared(world, "bbbb2222")
    intents_b = CreateIntentLog()
    with pytest.raises(Crash):
        _run(world, dep_b, appr_b, CrashingCloud(world.cloud, at=1, mode="before"), intents_b)
    res = resume_deployment(dep_b.plan.plan_id, cloud=world.cloud, intents=_restored(intents_b), audit=_aud())
    assert res.status == "UNKNOWN" and res.created == []                                 # A의 서버·로그 그룹을 B의 것으로 오인하지 않는다(그렇다고 만들어지지 않았다고 단정하지도 않는다)


def test_a_completed_run_is_confirmed_from_its_own_record(world: World):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import CreateIntentLog
    dep, appr = _prepared(world)
    intents = CreateIntentLog()
    done = _run(world, dep, appr, world.cloud, intents)
    assert done.status == "CREATED"
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_restored(intents), audit=_aud())
    assert res.status == "CREATED" and res.created == done.created and res.missing == []


# ---- 의도 기록의 파일 저장과 재시작 연결(#53 3차 후속): 저장은 호출자 몫이 아니다 ----
def _aud():
    """복구·확정 함수는 감사 기록(`audit`)을 필수로 받는다 — 결과 확인이 목적이 아닌 시험은 고정 시계의 새 기록을 넘긴다."""
    return AuditLog(lambda: datetime(2026, 11, 27, 9, 0))


def _file_log(path):
    from server_guard.provision import FileIntentLog
    return FileIntentLog(path)


def test_the_file_log_holds_each_intent_before_the_cloud_is_called_and_survives_a_restart(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):                                                              # 첫 요청을 보내기 **전에** 죽는다 → 파일에는 이미 의도가 있어야 한다
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [e["phase"] for e in saved] == ["begin", "intent"] and saved[1]["kind"] == "instance"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["intents.json", "intents.json.lock"]   # 임시 파일이 남지 않는다(잠금 파일만 있다)
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), audit=_aud())   # 새 프로세스처럼 파일에서 다시 읽는다
    assert res.status == "UNKNOWN" and _made(world) == []


def test_recover_deployments_settles_every_unfinished_deployment_from_the_file(world: World, tmp_path):
    from server_guard.deployer import recover_deployments
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="after"), _file_log(path))
    out = recover_deployments(_file_log(path), cloud=world.cloud, audit=_aud())
    assert list(out) == [dep.plan.plan_id] and out[dep.plan.plan_id].status == "PARTIAL"
    assert recover_deployments(_file_log(path), cloud=world.cloud, audit=_aud()) == {}                    # 확정한 것은 다시 다루지 않는다(파일에 결과가 저장됨)
    assert _made(world) == ["instance"]                                                     # 확정은 새로 만들지 않는다


def test_a_plan_that_was_already_started_is_not_run_again_after_a_restart(world: World, tmp_path):
    """재시작 뒤 같은 계획·같은 승인으로 다시 실행해도(승인 장부가 메모리라 비어 있어도) 중복 생성하지 않는다."""
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="after"), _file_log(path))
    world.ledger.spent.clear()                                                              # 재시작: 메모리 장부는 사라졌다
    res = _run(world, dep, appr, world.cloud, _file_log(path))
    assert res.status == "HELD" and res.detail == "already_started"
    assert _made(world) == ["instance"]                                                     # 두 번째 서버가 만들어지지 않았다


def test_a_new_deployment_waits_while_an_earlier_one_is_unsettled(world: World, tmp_path):
    from server_guard.deployer import recover_deployments
    path = tmp_path / "intents.json"
    dep_a, appr_a = _prepared(world, "aaaa1111")
    with pytest.raises(Crash):
        _run(world, dep_a, appr_a, CrashingCloud(world.cloud, at=1, mode="after"), _file_log(path))
    dep_b, appr_b = _prepared(world, "bbbb2222")
    blocked = _run(world, dep_b, appr_b, world.cloud, _file_log(path))
    assert blocked.status == "HELD" and blocked.detail == "unresolved_deployment" and _made(world) == ["instance"]
    flaky = DesignCloud(world, fail_list_on=1)                                              # 목록을 못 읽으면 확정하지 못한다 → 계속 막힌다
    assert recover_deployments(_file_log(path), cloud=flaky, audit=_aud())[dep_a.plan.plan_id].status == "UNKNOWN"
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).detail == "unresolved_deployment"
    recover_deployments(_file_log(path), cloud=world.cloud, audit=_aud())                                 # 확정하면
    done = _run(world, dep_b, appr_b, world.cloud, _file_log(path))
    assert done.status == "CREATED" and _made(world) == ["instance", "instance", "log_group"]   # 이제 새 배포가 진행된다


def test_a_corrupt_log_file_stops_the_deployment_instead_of_being_ignored(world: World, tmp_path):
    from server_guard.provision import IntentLogCorrupt
    path = tmp_path / "intents.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(IntentLogCorrupt):
        _file_log(path)
    path.write_text('{"a": 1}', encoding="utf-8")                                           # 목록이 아닌 JSON도 같다
    with pytest.raises(IntentLogCorrupt):
        _file_log(path)


def test_when_the_intent_cannot_be_saved_nothing_is_created(world: World, tmp_path):
    """의도를 파일에 적지 못하면(디스크 오류 등) 클라우드를 부르기 전에 멈춘다."""
    dep, appr = _prepared(world)
    with pytest.raises(OSError):
        _run(world, dep, appr, world.cloud, _file_log(tmp_path / "no-such-dir" / "intents.json"))
    assert world.fake.list_inventory() == []


def test_a_deployment_that_may_not_have_reached_the_cloud_blocks_new_ones_until_a_person_confirms_it(world: World, tmp_path):
    """자동 리뷰: 빈 목록만으로 미생성을 확정하지 않는다. 요청이 클라우드에 닿지 않았는지는 **사람이 콘솔에서 확인한 뒤** 확정하고, 그때까지 새 배포를 막는다."""
    from server_guard.deployer import confirm_not_created, recover_deployments
    path = tmp_path / "intents.json"
    dep_a, appr_a = _prepared(world, "aaaa1111")
    with pytest.raises(Crash):
        _run(world, dep_a, appr_a, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))      # 요청을 보내기 전에 죽음(그러나 기록만으로는 알 수 없다)
    dep_b, appr_b = _prepared(world, "bbbb2222")
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).detail == "unresolved_deployment"
    assert recover_deployments(_file_log(path), cloud=world.cloud, audit=_aud())[dep_a.plan.plan_id].status == "UNKNOWN"
    assert _file_log(path).unresolved() == [dep_a.plan.plan_id]                                              # 복구해도 새 배포를 계속 막는다
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).detail == "unresolved_deployment"
    assert confirm_not_created(_file_log(path), plan_id=dep_a.plan.plan_id, confirmed_by="jh3779", audit=_aud()) == [0]    # 사람이 콘솔에서 확인한 뒤 확정
    assert _file_log(path).unresolved() == []
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).status == "CREATED"


# ---- 자동 리뷰(#53 4차): 검증 전에 완료로 저장하지 않는다 / 두 프로세스가 같은 기록 파일을 써도 서로 지우지 않는다 ----
class GetFails:
    """클라우드 대역: 목록은 읽히지만 자원 상세(`get`)를 읽을 수 없다(생성 뒤 재확인을 못 하는 경우)."""
    def __init__(self, cloud):
        self.cloud = cloud

    def __getattr__(self, name):
        return getattr(self.cloud, name)

    def get(self, rid, kind=None):
        raise CloudUnavailable("상세 조회 실패")


def _crash_before_the_after_check(world, path, monkeypatch):
    """생성 직후 기록에는 남았지만 생성 뒤 재확인(`_post_check`)에 닿기 전에 프로세스가 죽는다."""
    from server_guard import provision
    dep, appr = _prepared(world)

    def boom(*args, **kwargs):
        raise Crash()
    monkeypatch.setattr(provision, "_post_check", boom)
    with pytest.raises(Crash):
        _run(world, dep, appr, world.cloud, _file_log(path))
    monkeypatch.undo()
    return dep


def test_a_resource_saved_before_its_after_check_is_checked_again_on_restart_and_a_deviation_is_reported(world: World, tmp_path, monkeypatch):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep = _crash_before_the_after_check(world, path, monkeypatch)
    bad = DesignCloud(world, override={("instance", "imds"): "optional"})                    # 어댑터가 IMDSv2를 강제하지 않고 만들었다
    res = resume_deployment(dep.plan.plan_id, cloud=bad, intents=_file_log(path), audit=_aud())
    assert res.status == "DEVIATION" and any(d.startswith("imds_not_required") for d in res.deviations)
    assert len(res.created) == 1                                                             # 만들어진 자원은 알려 주되 정상으로 세지 않는다
    again = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), audit=_aud())  # 이탈은 기록에 저장돼 다시 읽지 않아도 같다
    assert again.status == "DEVIATION"


def test_a_resource_saved_before_its_after_check_becomes_verified_only_after_the_check_passes(world: World, tmp_path, monkeypatch):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep = _crash_before_the_after_check(world, path, monkeypatch)
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8"))][-1] == "created"      # 검증 전이라 아직 "완료"가 아니다
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), audit=_aud())
    assert res.status == "PARTIAL" and res.deviations == [] and res.missing == [1]
    assert any(e["phase"] == "verified" for e in json.loads(path.read_text(encoding="utf-8")))
    later = resume_deployment(dep.plan.plan_id, cloud=GetFails(world.cloud), intents=_file_log(path), audit=_aud())   # 검증된 것은 다시 읽지 않는다
    assert later.status == "PARTIAL"


def test_a_resource_that_cannot_be_checked_again_is_unknown_not_assumed_fine(world: World, tmp_path, monkeypatch):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep = _crash_before_the_after_check(world, path, monkeypatch)
    res = resume_deployment(dep.plan.plan_id, cloud=GetFails(world.cloud), intents=_file_log(path), audit=_aud())
    assert res.status == "UNKNOWN" and res.unknown == [0]
    assert _file_log(path).unresolved() == [dep.plan.plan_id]                                # 확정하지 못했으니 새 배포를 계속 막는다


def test_a_deviation_found_during_the_run_is_stored_and_reported_again_after_a_restart(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    out = _run(world, dep, appr, DesignCloud(world, override={("instance", "imds"): "optional"}), _file_log(path))
    assert out.status == "DEVIATION"
    res = resume_deployment(dep.plan.plan_id, cloud=GetFails(world.cloud), intents=_file_log(path), audit=_aud())
    assert res.status == "DEVIATION" and res.deviations == out.deviations                    # 다시 읽지 않고 기록으로 같은 결과
    assert _file_log(path).unresolved() == []                                                # 이탈은 확정된 상태(태그·만료일로 정리 흐름이 잡는다)


def _spec(kind="instance", name="", params=None):
    return ResourceSpec(kind, name, {"env": "test"}, dict(params or {}))


def test_two_log_objects_on_the_same_file_do_not_erase_each_others_records(tmp_path):
    from server_guard.provision import FileIntentLog
    path = tmp_path / "intents.json"
    a, b = FileIntentLog(path), FileIntentLog(path)                                         # 둘 다 파일이 비어 있을 때 열었다
    a.begin("plan-a", 1)
    b.begin("plan-b", 1)                                                                     # 예전에는 마지막 저장이 앞선 기록을 통째로 지웠다
    a.record("plan-a", 0, _spec())
    b.record("plan-b", 0, _spec("log_group", "/sg/x/app"))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [(e["plan_id"], e["phase"]) for e in saved] == [("plan-a", "begin"), ("plan-b", "begin"), ("plan-a", "intent"), ("plan-b", "intent")]
    assert a.has("plan-b") and b.has("plan-a")                                              # 읽을 때도 다른 쪽의 기록이 보인다
    assert FileIntentLog(path).unresolved() == ["plan-a", "plan-b"]


def test_many_writers_at_once_lose_no_record(tmp_path):
    import threading
    from server_guard.provision import FileIntentLog
    path = tmp_path / "intents.json"
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            log = FileIntentLog(path)
            pid = f"plan-{n}"
            log.begin(pid, 6)
            for i in range(6):
                log.record(pid, i, _spec())
        except BaseException as exc:                                                         # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved) == 8 * 7 and {e["plan_id"] for e in saved} == {f"plan-{n}" for n in range(8)}
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".tmp") == []             # 임시 파일이 남지 않는다


# ---- 자동 리뷰(#53 5차): 검사와 시작 등록은 한 번의 배타 연산(claim)이다 ----
def _two_runs_at_once(world: World, dep, appr, paths):
    """같은 계획을 두 실행이 동시에 받는다(서로의 메모리 승인 장부는 비어 있다). 각 실행이 **자원 목록을 처음 읽는 지점에서 둘이 만나게** 해,
    둘 다 '기록 없음'을 읽은 상태에서 시작 등록으로 가는 순서를 만든다."""
    import threading
    from server_guard.gate import Ledger
    barrier = threading.Barrier(2, timeout=10)
    seen: set[int] = set()

    class Meet:
        def __init__(self, cloud):
            self.cloud = cloud

        def __getattr__(self, name):
            return getattr(self.cloud, name)

        def list_inventory(self, *a, **k):
            tid = threading.get_ident()
            if tid not in seen:
                seen.add(tid)
                barrier.wait()
            return self.cloud.list_inventory(*a, **k)
    shared, results = Meet(world.cloud), []

    def work(path):
        results.append(run_deployment(dep, cloud=shared, ledger=Ledger(), audit=AuditLog(world.clock.now), approval=appr, now=world.clock.now(),
                                      policy_version=world.policy_version, approvers=world.approvers, intents=_file_log(path)))
    threads = [threading.Thread(target=work, args=(p,)) for p in paths]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_two_simultaneous_runs_of_the_same_plan_create_it_only_once(world: World, tmp_path):
    dep, appr = _prepared(world)
    path = tmp_path / "intents.json"
    results = _two_runs_at_once(world, dep, appr, [path, path])                              # 같은 기록 파일
    assert sorted(r.status for r in results) == ["CREATED", "HELD"]
    assert next(r for r in results if r.status == "HELD").detail == "already_started"
    assert _made(world) == ["instance", "log_group"]                                         # 서버·로그 그룹이 각각 하나뿐이다


def test_a_held_claim_does_not_spend_the_approval(world: World, tmp_path):
    """보류는 승인을 쓰지 않는다: 확정 못 한 이전 배포가 정리되면 같은 승인으로 다시 시도할 수 있다."""
    from server_guard.deployer import confirm_not_created, recover_deployments
    from server_guard.gate import Ledger
    path = tmp_path / "intents.json"
    dep_a, appr_a = _prepared(world, "aaaa1111")
    with pytest.raises(Crash):
        _run(world, dep_a, appr_a, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    dep_b, appr_b = _prepared(world, "bbbb2222")
    ledger = Ledger()
    kw = dict(cloud=world.cloud, ledger=ledger, audit=AuditLog(world.clock.now), approval=appr_b, now=world.clock.now(),
              policy_version=world.policy_version, approvers=world.approvers, intents=_file_log(path))
    assert run_deployment(dep_b, **kw).detail == "unresolved_deployment" and appr_b.request_id not in ledger.spent
    recover_deployments(_file_log(path), cloud=world.cloud, audit=_aud())                                  # 복구만으로는 열리지 않는다(요청이 닿지 않았는지는 알 수 없다)
    assert run_deployment(dep_b, **kw).detail == "unresolved_deployment" and appr_b.request_id not in ledger.spent
    confirm_not_created(_file_log(path), plan_id=dep_a.plan.plan_id, confirmed_by="jh3779", audit=_aud())   # 사람이 콘솔에서 확인한 뒤
    assert run_deployment(dep_b, **kw).status == "CREATED"                                   # 같은 승인으로 이제 진행


def test_the_separate_precheck_is_gone_so_there_is_no_gap_between_checking_and_registering():
    import inspect
    from server_guard import deployer, provision
    assert "intents.has(" not in inspect.getsource(deployer.run_deployment) and "intents.unresolved(" not in inspect.getsource(deployer.run_deployment)
    src = inspect.getsource(provision.execute_provision)
    assert "intents.claim(" in src and "intents.begin(" not in src


# ---- 자동 리뷰(#53 6차): 시작은 배포가 끝날 때까지 "진행 중"이다 / 목록 조회가 늦어도 미생성으로 단정하지 않는다 ----
def _race_different_plans(world: World, jobs, path, policy):
    """서로 다른 계획 두 개가 동시에 들어온다. 각 실행이 **자원 목록을 처음 읽는 지점(게이트의 개수 상한 검사)에서 만나게** 해, 둘 다 상한 검사를 통과한 상태에서 시작 등록으로 가게 한다."""
    import threading
    from server_guard.gate import Ledger
    barrier = threading.Barrier(len(jobs), timeout=10)
    seen: set[int] = set()

    class Meet:
        def __init__(self, cloud):
            self.cloud = cloud

        def __getattr__(self, name):
            return getattr(self.cloud, name)

        def list_inventory(self, *a, **k):
            tid = threading.get_ident()
            if tid not in seen:
                seen.add(tid)
                barrier.wait()
            return self.cloud.list_inventory(*a, **k)
    shared, results = Meet(world.cloud), []

    def work(dep, appr):
        results.append(run_deployment(dep, cloud=shared, ledger=Ledger(), audit=AuditLog(world.clock.now), approval=appr, now=world.clock.now(),
                                      policy_version=world.policy_version, approvers=world.approvers, policy=policy, intents=_file_log(path)))
    threads = [threading.Thread(target=work, args=j) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_two_different_plans_starting_at_once_cannot_both_get_past_the_cap(world: World, tmp_path):
    """자동 리뷰: 기존 자원 0개·계획당 2개·상한 2일 때 둘 다 `0+2<=2`로 통과한 뒤 총 4개를 만들 수 있었다(한쪽이 `begin`만 저장한 구간에서 다른 쪽이 들어옴)."""
    dep_a, appr_a = _prepared(world, "aaaa1111")
    dep_b, appr_b = _prepared(world, "bbbb2222")
    results = _race_different_plans(world, [(dep_a, appr_a), (dep_b, appr_b)], tmp_path / "intents.json", ProvisionPolicy(max_in_scope=2))
    # 두 번째 실행이 들어오는 시점에 따라 막는 장치가 다르다: 첫 실행이 아직 끝나지 않았으면 시작 등록이 `unresolved_deployment`로 보류하고,
    # 그 사이 끝났으면 시작 등록 뒤의 상한 재검사가 `quota_exceeded`로 거부한다(예전에는 이 경우 둘 다 만들어졌고, 병렬 전체 실행에서 약 8% 간헐 실패했다).
    statuses = sorted(r.status for r in results)
    assert statuses in (["CREATED", "HELD"], ["CREATED", "DENIED"]), statuses
    blocked = next(r for r in results if r.status != "CREATED")
    assert (blocked.detail or blocked.decision.code) in ("unresolved_deployment", "quota_exceeded"), (blocked.detail, blocked.decision)
    assert _made(world) == ["instance", "log_group"]                                         # 한 배포의 서버·로그 그룹뿐(두 배포였다면 4개)


def test_a_cap_check_made_stale_by_another_deployment_finishing_is_checked_again_after_the_claim(world: World, tmp_path):
    """결정적 재현: 둘째 배포의 게이트가 목록을 읽은 **직후**(낡은 값을 든 채) 첫 배포가 끝까지 끝난다. 예전에는 둘째가 그대로 통과해 상한(2)을 넘어 4개를 만들었다."""
    path = tmp_path / "intents.json"
    dep_a, appr_a = _prepared(world, "aaaa1111")
    dep_b, appr_b = _prepared(world, "bbbb2222")
    policy = ProvisionPolicy(max_in_scope=2)

    class StaleOnce:
        def __init__(self, cloud):
            self.cloud, self.fired = cloud, False

        def __getattr__(self, name):
            return getattr(self.cloud, name)

        def list_inventory(self, *a, **k):
            inventory = self.cloud.list_inventory(*a, **k)                                   # 낡을 값을 먼저 읽고
            if not self.fired:
                self.fired = True
                first = run_deployment(dep_a, cloud=world.cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr_a, now=world.clock.now(),
                                       policy_version=world.policy_version, approvers=world.approvers, policy=policy, intents=_file_log(path), clock=world.clock.now)
                assert first.status == "CREATED"                                              # 그 사이 첫 배포가 끝까지 끝난다
            return inventory
    second = run_deployment(dep_b, cloud=StaleOnce(world.cloud), ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr_b, now=world.clock.now(),
                            policy_version=world.policy_version, approvers=world.approvers, policy=policy, intents=_file_log(path), clock=world.clock.now)
    assert second.status == "DENIED" and second.decision.code == "quota_exceeded", (second.status, second.decision)
    assert _made(world) == ["instance", "log_group"]
    assert not any(e["phase"] in ("begin", "intent", "created") for e in json.loads(path.read_text(encoding="utf-8")))       # 거부된 둘째의 시작 등록이 다른 배포를 영영 막지 않는다
    assert not _file_log(path).has(dep_b.plan.plan_id)                                                                       # 등록이 취소돼 같은 계획·같은 승인으로 다시 시도할 수 있다


def test_a_transient_listing_failure_on_the_recheck_can_be_retried_with_the_same_plan_and_approval(world: World, tmp_path):
    """자동 리뷰 #85: 첫 상한 조회·claim은 성공하고 재검사 조회만 일시 실패해 `HELD`를 받았는데, 같은 계획이 `already_started`로 영영 막히던 문제."""
    from server_guard.port import CloudUnavailable
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world, "aaaa1111")
    policy = ProvisionPolicy(max_in_scope=2)

    class FlakySecondListing:
        def __init__(self, cloud):
            self.cloud, self.calls = cloud, 0

        def __getattr__(self, name):
            return getattr(self.cloud, name)

        def list_inventory(self, *a, **k):
            self.calls += 1
            if self.calls in (2, 3):                                                          # 게이트의 조회(1)는 성공, 시작 등록 뒤 재검사는 실패(2) — 이 계획은 DB를 안 써서
                raise CloudUnavailable("transient")                                           # #58 R01의 DB 뺀 재시도(3)도 일어나는데, 같은 일시 장애라 그것도 실패한다(진짜 전역 장애를 흉내)
            return self.cloud.list_inventory(*a, **k)
    flaky = FlakySecondListing(world.cloud)
    first = run_deployment(dep, cloud=flaky, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr, now=world.clock.now(),
                           policy_version=world.policy_version, approvers=world.approvers, policy=policy, intents=_file_log(path), clock=world.clock.now)
    assert first.status == "HELD" and first.decision.code == "collection_failed" and _made(world) == []
    second = run_deployment(dep, cloud=world.cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr, now=world.clock.now(),
                            policy_version=world.policy_version, approvers=world.approvers, policy=policy, intents=_file_log(path), clock=world.clock.now)
    assert second.status == "CREATED"                                                        # 같은 계획·같은 승인으로 다시 해서 만들어졌다(승인은 쓰지 않았다)


def test_release_only_cancels_a_registration_that_has_not_started_creating(world: World, tmp_path):
    path = tmp_path / "intents.json"
    log = _file_log(path)
    assert log.claim("plan-a", 2) is None and log.release("plan-a") is True and not log.has("plan-a")
    assert log.release("plan-a") is False                                                    # 없는 계획
    dep, appr = _prepared(world, "bbbb2222")
    assert _run(world, dep, appr, world.cloud, log).status == "CREATED"
    assert log.release(dep.plan.plan_id) is False                                            # 끝난(생성한) 계획의 기록은 취소하지 않는다


def test_a_finished_deployment_no_longer_blocks_a_different_plan(world: World, tmp_path):
    path = tmp_path / "intents.json"
    dep_a, appr_a = _prepared(world, "aaaa1111")
    assert _run(world, dep_a, appr_a, world.cloud, _file_log(path)).status == "CREATED"
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] == -1] == ["finished"]      # 끝나면 "진행 중"이 아니다
    dep_b, appr_b = _prepared(world, "bbbb2222")
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).status == "CREATED"


def test_a_crash_right_after_the_claim_is_still_an_unfinished_deployment_until_recovery_settles_it(world: World, tmp_path, monkeypatch):
    from server_guard import provision
    from server_guard.deployer import recover_deployments
    path = tmp_path / "intents.json"
    dep_a, appr_a = _prepared(world, "aaaa1111")

    def boom(*args, **kwargs):
        raise Crash()
    monkeypatch.setattr(provision.FileIntentLog, "record", boom)                             # 시작 등록(begin)은 됐고 첫 의도 기록 전에 죽는다
    with pytest.raises(Crash):
        _run(world, dep_a, appr_a, world.cloud, _file_log(path))
    monkeypatch.undo()
    assert _file_log(path).unresolved() == [dep_a.plan.plan_id]                              # 의도 기록이 없어도 진행 중으로 보인다
    dep_b, appr_b = _prepared(world, "bbbb2222")
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).detail == "unresolved_deployment"
    out = recover_deployments(_file_log(path), cloud=world.cloud, audit=_aud())
    assert out[dep_a.plan.plan_id].status == "NOT_CREATED" and _file_log(path).unresolved() == []
    assert _run(world, dep_b, appr_b, world.cloud, _file_log(path)).status == "CREATED"


class LaggyList:
    """생성은 됐지만 **목록에 늦게 나타나는** 클라우드: 처음 `hide`번의 목록 조회는 비어 있다(결과 일관성)."""
    def __init__(self, cloud, hide):
        self.cloud, self.hide, self.calls = cloud, hide, 0

    def __getattr__(self, name):
        return getattr(self.cloud, name)

    def list_inventory(self, kinds=None):
        self.calls += 1
        return [] if self.calls <= self.hide else self.cloud.list_inventory(kinds)


def _crashed_after_the_request_landed(world: World, path):
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="after"), _file_log(path))      # 서버는 만들어졌고 기록에는 의도만 남았다
    return dep


def test_a_resource_that_shows_up_in_the_list_late_is_found_by_the_repeated_lookup(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep = _crashed_after_the_request_landed(world, path)
    cloud = LaggyList(world.cloud, hide=2)                                                   # 처음 두 번은 안 보인다
    res = resume_deployment(dep.plan.plan_id, cloud=cloud, intents=_file_log(path), now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None, audit=_aud())
    assert res.status == "PARTIAL" and len(res.created) == 1 and res.missing == [1] and res.unknown == []
    assert cloud.calls >= 3                                                                  # 한 번 보고 포기하지 않았다


def test_an_empty_list_inside_the_consistency_window_is_unknown_never_not_created(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep = _crashed_after_the_request_landed(world, path)
    young = world.clock.now() + timedelta(minutes=1)
    res = resume_deployment(dep.plan.plan_id, cloud=LaggyList(world.cloud, hide=99), intents=_file_log(path), now=young, sleep=lambda s: None, audit=_aud())
    assert res.status == "UNKNOWN" and res.unknown == [0] and res.missing == [1]
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] == 0] == ["intent"]      # 실패로 확정하지 않았다
    assert _file_log(path).unresolved() == [dep.plan.plan_id]                                # 새 배포를 계속 막는다
    late = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), now=young, sleep=lambda s: None, audit=_aud())
    assert late.status == "PARTIAL" and len(late.created) == 1                               # 나중에 보이면 이번 배포의 것으로 확정한다(두 벌이 되지 않는다)


def test_an_empty_list_never_settles_as_not_created_however_long_ago_the_request_was(world: World, tmp_path):
    """자동 리뷰(#53 10차): 일관성 창(10분)은 근거 없는 가정이다 — 창이 한참 지난 뒤에 읽어도 빈 목록 한 번으로 `failed`로 확정하지 않는다."""
    from server_guard.deployer import recover_deployments, resume_deployment
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    for later in (timedelta(minutes=1), timedelta(hours=1), timedelta(days=30)):
        out = recover_deployments(_file_log(path), cloud=world.cloud, now=world.clock.now() + later, sleep=lambda s: None, audit=_aud())
        assert out[dep.plan.plan_id].status == "UNKNOWN" and out[dep.plan.plan_id].unknown == [0], later
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] == 0] == ["intent"]   # 한 번도 실패로 바뀌지 않았다
    late = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), now=world.clock.now() + timedelta(days=30), sleep=lambda s: None, audit=_aud())
    assert late.status == "UNKNOWN"


def test_confirming_not_created_needs_a_name_and_leaves_a_record(world: World, tmp_path):
    from server_guard.deployer import confirm_not_created
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    for blank in ("", "   ", None):
        with pytest.raises(ValueError):
            confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by=blank, audit=_aud())
    assert _file_log(path).unresolved() == [dep.plan.plan_id]                                                  # 이름 없이는 아무것도 바뀌지 않는다
    assert confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", at=world.clock.now(), audit=_aud()) == [0]
    e = next(x for x in json.loads(path.read_text(encoding="utf-8")) if x["index"] == 0)
    assert e["phase"] == "failed" and e["confirmed_by"] == "jh3779" and e["confirmed_at"] == world.clock.now().isoformat()
    assert confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=_aud()) == []        # 다시 불러도 바뀌는 것이 없다


def test_confirming_not_created_does_not_touch_a_resource_that_exists_but_is_unchecked(world: World, tmp_path, monkeypatch):
    """만들어진 것을 아는(`created`) 자원은 사람이 "미생성"으로 덮을 수 없다 — 재확인으로만 확정한다."""
    from server_guard.deployer import confirm_not_created
    path = tmp_path / "intents.json"
    dep = _crash_before_the_after_check(world, path, monkeypatch)
    assert confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=_aud()) == []
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] == 0] == ["created"]
    assert _file_log(path).unresolved() == [dep.plan.plan_id]


# ---- 자동 리뷰(#53 8차): 의도 시각은 **자원마다 실제 호출 직전**에 적는다(긴 배포의 뒤쪽 자원이 오래된 요청으로 오인되지 않게) ----
class Tick:
    """호출할 때마다 6분씩 흐르는 시계(긴 배포 — 자원 하나를 만드는 데 몇 분이 걸린다)."""
    def __init__(self, start):
        self.t, self.start = start, start

    def __call__(self):
        from datetime import timedelta as td
        self.t = self.t + td(minutes=6)
        return self.t


def test_each_intent_records_its_own_call_time_not_the_time_the_deployment_started(world: World, tmp_path):
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    clock = Tick(world.clock.now())
    out = run_deployment(dep, cloud=world.cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr, now=world.clock.now(),
                         policy_version=world.policy_version, approvers=world.approvers, intents=_file_log(path), clock=clock)
    assert out.status == "CREATED"
    ats = [e["at"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] >= 0]                 # 자원 항목만(시작 항목 제외)
    assert len(ats) == 2 and ats[0] != ats[1] and ats == sorted(ats)                         # 게이트 시각 하나가 아니라 호출 직전마다 다르다


def test_a_late_resource_of_a_long_deployment_is_not_mistaken_for_an_old_request(world: World, tmp_path):
    """게이트 시각을 모든 자원에 적으면, 두 번째 자원을 만들 때쯤엔 이미 창(10분)이 지난 요청처럼 보여 목록이 늦은 것을 '없음'으로 확정해 버린다."""
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    t0 = world.clock.now()
    clock = Tick(t0)
    with pytest.raises(Crash):                                                               # 서버(첫 자원)는 만들어졌고 두 번째 자원의 요청을 보내기 전에 죽는다
        run_deployment(dep, cloud=CrashingCloud(world.cloud, at=2, mode="before"), ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr, now=t0,
                       policy_version=world.policy_version, approvers=world.approvers, intents=_file_log(path), clock=clock)
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), now=t0 + timedelta(minutes=13), sleep=lambda s: None, audit=_aud())
    # 두 번째 자원의 의도는 t0+12분, 지금은 t0+13분 → 1분밖에 안 됐다: 창 안이므로 "없음"으로 확정하지 않는다
    assert res.status == "UNKNOWN" and res.unknown == [1]


# ---- 자동 리뷰(#52 9차 → #53): 만든 함수가 **실제로 계획한 역할로** 실행되는지 생성 뒤에 다시 읽어 확인한다 ----
def _function_deployment(world: World):
    prep = prepare_deployment(profile(), {"project": "todo-app", "resources": [{"kind": "role"}, {"kind": "function"}]}, now=world.clock.now(), owner="a", purpose="p", run_id="aaaa1111")
    assert prep.ok
    return prep.deployment, make_approval(prep.deployment, request_id="req-fn", approver="owner", policy_version=world.policy_version)


def test_a_function_created_with_the_planned_role_passes_the_after_check(world: World):
    dep, appr = _function_deployment(world)
    out = _run(world, dep, appr, world.cloud, None)
    assert out.status == "CREATED" and out.deviations == []


def test_a_function_that_runs_with_a_different_role_is_a_deviation(world: World):
    """어댑터가 역할을 연결하지 않았거나 다른 역할을 붙였을 때(`role_id`가 계획과 다름·없음) 만든 뒤 재확인이 이탈로 잡는다."""
    for wrong in ("some-other-role", None):
        w = World()
        dep, appr = _function_deployment(w)
        out = _run(w, dep, appr, DesignCloud(w, override={("function", "role_id"): wrong}), None)
        assert out.status == "DEVIATION" and any(d.startswith("role_id_mismatch") for d in out.deviations), (wrong, out.status, out.deviations)


# ---- 자동 리뷰(#53 11차): 사람의 미생성 확정은 **읽기와 바꾸기를 나누지 않는다**(그 사이 복구가 찾은 자원을 덮지 않게) ----
def test_confirming_not_created_does_not_overwrite_a_resource_found_just_before_the_transition(world: World, tmp_path, monkeypatch):
    """사람이 확인하는 동안 복구가 같은 자원을 `created`로 바꾸면, 확정은 그 자원을 `failed`로 덮지 않고 배포도 끝났다고 적지 않는다."""
    from server_guard.deployer import confirm_not_created
    from server_guard.provision import FileIntentLog
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    plan_id = dep.plan.plan_id
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] == 0] == ["intent"]
    recovery = _file_log(path)                                                  # 복구 쪽 프로세스(따로 연 기록)
    mine = _file_log(path)                                                      # 사람이 쓰는 쪽
    real = FileIntentLog._locked
    fired = []

    def locked(self, exclusive):
        if self is mine and exclusive and not fired:                            # 사람의 확정이 잠금을 잡기 직전, 복구가 자원을 찾았다고 적는다
            fired.append(1)
            recovery.created(plan_id, 0, "resource-1")
        return real(self, exclusive)

    monkeypatch.setattr(FileIntentLog, "_locked", locked)
    assert confirm_not_created(mine, plan_id=plan_id, confirmed_by="jh3779", audit=_aud()) == []
    monkeypatch.undo()
    rows = [e for e in json.loads(path.read_text(encoding="utf-8")) if e["plan_id"] == plan_id]
    item = next(e for e in rows if e["index"] == 0)
    assert item["phase"] == "created" and item["resource_id"] == "resource-1" and "confirmed_by" not in item   # 찾은 기록이 남았다
    assert next(e for e in rows if e["index"] == -1)["phase"] == "begin"        # 배포도 끝났다고 적지 않았다
    assert _file_log(path).unresolved() == [plan_id]


def test_confirming_not_created_changes_only_what_is_still_intent_and_finishes_when_nothing_is_left(world: World, tmp_path):
    from server_guard.deployer import confirm_not_created
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    plan_id = dep.plan.plan_id
    assert confirm_not_created(_file_log(path), plan_id=plan_id, confirmed_by="jh3779", audit=_aud()) == [0]
    rows = [e for e in json.loads(path.read_text(encoding="utf-8")) if e["plan_id"] == plan_id]
    assert next(e for e in rows if e["index"] == 0)["phase"] == "failed"
    assert next(e for e in rows if e["index"] == -1)["phase"] == "finished"     # 남은 것이 없으니 끝난 것으로 적는다
    assert _file_log(path).unresolved() == []


# ---- 자동 리뷰(#53 12차): 복구는 **클라우드를 읽는 동안과 결과를 적을 때까지** 기록을 놓지 않는다(사람의 확정·새 배포가 그 사이에 끼어들지 못한다) ----
def test_recovery_holds_the_record_while_it_reads_the_cloud_so_a_confirmation_and_a_new_deployment_wait_for_it(world: World, tmp_path):
    import threading
    from server_guard.deployer import confirm_not_created, resume_deployment
    path = tmp_path / "intents.json"
    dep = _crashed_after_the_request_landed(world, path)                                     # 서버는 만들어졌고 기록에는 의도만 남았다
    plan_id = dep.plan.plan_id
    entered, release = threading.Event(), threading.Event()

    class BlockingList:
        def __init__(self, cloud):
            self.cloud = cloud

        def __getattr__(self, name):
            return getattr(self.cloud, name)

        def list_inventory(self, kinds=None):
            entered.set()                                                                      # 복구가 클라우드를 읽는 중이다
            assert release.wait(10)
            return self.cloud.list_inventory(kinds)

    out: dict[str, object] = {}
    threads = {
        "resume": threading.Thread(target=lambda: out.update(resume=resume_deployment(
            plan_id, cloud=BlockingList(world.cloud), intents=_file_log(path), now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None, audit=_aud()))),
        "confirm": threading.Thread(target=lambda: out.update(confirm=confirm_not_created(_file_log(path), plan_id=plan_id, confirmed_by="jh3779", audit=_aud()))),
        "claim": threading.Thread(target=lambda: out.update(claim=_file_log(path).claim("plan-other-0000", 1))),
    }
    threads["resume"].start()
    assert entered.wait(10)
    threads["confirm"].start()
    threads["claim"].start()
    for name in ("confirm", "claim"):
        threads[name].join(0.5)
        assert threads[name].is_alive(), name                                                  # 복구가 끝나기 전에는 둘 다 기다린다(기록이 잠겨 있다)
    release.set()
    for t in threads.values():
        t.join(10)
        assert not t.is_alive()
    assert out["resume"].status == "PARTIAL" and len(out["resume"].created) == 1              # 복구가 자원을 찾아 적었다
    assert out["confirm"] == []                                                                # 그 뒤에 들어온 확정은 이미 `created`인 자원을 건드리지 않는다
    entries = json.loads(path.read_text(encoding="utf-8"))
    rows = [e for e in entries if e["plan_id"] == plan_id and e["index"] == 0]
    assert rows[-1]["phase"] in ("created", "verified") and rows[-1].get("resource_id")
    assert next(e for e in entries if e["plan_id"] == plan_id and e["index"] == -1)["phase"] == "finished"   # 복구가 계획을 확정한 **뒤에** 새 배포가 들어갔다
    assert out["claim"] is None and entries.index(next(e for e in entries if e["plan_id"] == "plan-other-0000")) > entries.index(rows[-1])   # (기다렸다가 통과 — 끼어들지 못했다)


def test_the_in_memory_record_has_a_no_op_exclusive_block():
    from server_guard.provision import CreateIntentLog
    log = CreateIntentLog()
    with log.exclusive():
        log.begin("p", 1)
    assert log.has("p")


# ---- 식별 태그(#52 자동 리뷰 후속): 재시작 복구도 같은 계획의 **다른 자원**을 이번 의도의 결과로 오인하지 않는다 ----
def _server_and_volume_deployment(world: World):
    design = {"project": "todo-app", "ttl_days": 7, "access": "none",
              "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False, "imds": "required"}},
                            {"kind": "volume", "params": {"size_gb": 30}}]}
    prep = prepare_deployment(profile(), design, now=world.clock.now(), owner="a", purpose="p", run_id="aaaa1111")
    assert prep.ok
    return prep.deployment, make_approval(prep.deployment, request_id="req-aaaa1111", approver="owner", policy_version=world.policy_version)


def test_a_restart_does_not_mistake_the_servers_data_volume_for_the_separate_volume_that_was_never_created(world: World, tmp_path):
    """서버는 만들어졌고(데이터 볼륨 8GB 포함) 별도 볼륨(30GB) 요청은 서버에 닿기 전에 죽었다 — 복구가 8GB 볼륨을 30GB 볼륨의 결과로 인정하면 안 된다."""
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep, appr = _server_and_volume_deployment(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=2, mode="before"), _file_log(path))
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), now=world.clock.now() + timedelta(days=1), sleep=lambda s: None, audit=_aud())
    assert res.status == "UNKNOWN" and res.unknown == [1], (res.status, res.unknown, res.created)           # 별도 볼륨은 만들어졌다고 단정하지 않는다
    assert [e["phase"] for e in json.loads(path.read_text(encoding="utf-8")) if e["index"] == 1] == ["intent"]
    assert sorted(r.size_gb for r in world.fake.list_inventory(["volume"])) == [8]


def test_a_restart_finds_the_separate_volume_itself_when_only_the_response_was_lost(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    path = tmp_path / "intents.json"
    dep, appr = _server_and_volume_deployment(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=2, mode="after"), _file_log(path))            # 별도 볼륨은 만들어졌고 응답·기록을 못 받았다
    res = resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None, audit=_aud())
    sizes = {r.id: r.size_gb for r in world.fake.list_inventory(["volume"])}
    assert res.status in ("CREATED", "PARTIAL"), (res.status, res.unknown)
    assert any(sizes[rid] == 30 for rid in res.created if rid in sizes), (res.created, sizes)                # 찾은 것은 30GB 볼륨이다(서버의 8GB 볼륨이 아니다)


# ---- 정경님 리뷰(#53): ① 분석 결과(`profile`)도 준비 시점에 복사해 고정 ② 복구·확정은 감사 기록(해시 체인)에 남긴다 ----
def test_the_profile_is_snapshotted_at_prepare_so_a_later_edit_by_the_caller_does_not_invalidate_the_approval(world: World):
    """호출자가 준비 뒤에 같은 분석 결과 객체를 고쳐도(재사용) 승인된 배포의 지문은 그대로이고 실행이 된다(수정 전에는 `design_not_in_plan`으로 거부됐다)."""
    prof = profile()
    prep = prepare_deployment(prof, _simple_design(), now=world.clock.now(), owner="a", purpose="p", run_id="aaaa1111")
    assert prep.ok
    assert prep.deployment.profile is not prof and prep.deployment.profile == prof             # 복사본(처음 값 그대로)
    appr = make_approval(prep.deployment, request_id="req-aaaa1111", approver="owner", policy_version=world.policy_version)
    prof["needs"]["storage"] = "object"                                                       # 호출자가 준비 뒤에 같은 객체를 고친다
    out = _run(world, prep.deployment, appr, world.cloud, None)
    assert out.status == "CREATED", (out.status, out.decision)
    assert prep.deployment.profile["needs"]["storage"] != "object"                             # 고정된 복사본은 영향이 없다


def test_a_profile_that_cannot_be_copied_is_not_requested_and_the_rejection_is_audited(world: World):
    import threading
    audit = AuditLog(world.clock.now)
    bad = profile()
    bad["handle"] = threading.Lock()                                                           # 복사할 수 없는 값(지문도 보장할 수 없다)
    prep = prepare_deployment(bad, _simple_design(), now=world.clock.now(), owner="a", purpose="p", audit=audit, run_id="aaaa1111")
    assert not prep.ok and prep.code == "digest_uncomputable" and prep.deployment is None
    assert [e["code"] for e in audit.entries] == ["design_rejected:digest_uncomputable"]


def test_a_human_confirmation_of_not_created_is_audited_with_who_when_and_which_resources(world: World, tmp_path):
    from server_guard.deployer import confirm_not_created
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    audit = AuditLog(world.clock.now)
    at = world.clock.now()
    assert confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=audit, at=at) == [0]
    req, done = audit.entries                                                                   # 쓰기 전 기록: 요청(바꾸기 전) → 완료(바꾼 뒤)
    assert (req["event"], req["actor"], req["code"], req["resource_id"]) == ("resumed", "jh3779", "confirm_not_created:requested", dep.plan.plan_id)
    assert req["details"] == {"confirmed_at": at.isoformat()}
    assert (done["event"], done["actor"], done["code"], done["resource_id"]) == ("resumed", "jh3779", "confirm_not_created", dep.plan.plan_id)
    assert done["details"] == {"confirmed_indexes": [0], "confirmed_at": at.isoformat()}
    assert audit.verify() == []                                                                 # 해시 체인이 이상 없다
    again = confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=audit)
    assert again == [] and len(audit.entries) == 4 and audit.entries[-1]["details"]["confirmed_indexes"] == []   # 아무것도 바뀌지 않아도 확정 시도는 남는다


def test_a_confirmation_without_a_name_is_refused_and_leaves_no_audit_record(world: World, tmp_path):
    from server_guard.deployer import confirm_not_created
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    audit = AuditLog(world.clock.now)
    with pytest.raises(ValueError):
        confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="  ", audit=audit)
    assert audit.entries == []


def test_recovery_results_are_audited_as_a_start_and_an_end_record_per_deployment(world: World, tmp_path):
    from server_guard.deployer import recover_deployments, resume_deployment
    path = tmp_path / "intents.json"
    dep = _crashed_after_the_request_landed(world, path)                                       # 서버는 만들어졌고 기록에는 의도만 남았다
    audit = AuditLog(world.clock.now)
    out = recover_deployments(_file_log(path), cloud=world.cloud, audit=audit, now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None)
    res = out[dep.plan.plan_id]
    start, end = audit.entries
    assert (start["event"], start["code"], start["resource_id"]) == ("resumed", "resume:started", dep.plan.plan_id)
    assert (end["event"], end["code"], end["resource_id"]) == ("resumed", f"resume:{res.status}", dep.plan.plan_id)
    assert end["details"]["created"] == res.created and end["details"]["missing"] == res.missing and end["details"]["unknown"] == res.unknown
    assert audit.verify() == []
    none = resume_deployment("plan-unknown-0000", cloud=world.cloud, intents=_file_log(path), audit=audit)
    assert none.status == "NO_RECORD" and [e["code"] for e in audit.entries[-2:]] == ["resume:started", "resume:NO_RECORD"]   # 기록이 없다는 사실도 남는다


def test_the_recovery_and_confirmation_functions_require_an_audit_log():
    import inspect
    from server_guard.deployer import recover_deployments, resume_deployment
    from server_guard.provision import confirm_not_created, resume_provision
    for fn in (confirm_not_created, resume_provision, recover_deployments, resume_deployment):
        p = inspect.signature(fn).parameters["audit"]
        assert p.default is inspect.Parameter.empty and p.kind is inspect.Parameter.KEYWORD_ONLY, fn.__name__   # 기본값 없이 필수


# ---- 자동 리뷰 14차(#53): 감사 기록은 **쓰기 전 기록** — 상태를 바꾸기 전에 남기고, 중간에 죽으면 시작만 있는 불일치가 보인다 ----
class _FailOnNth(AuditLog):
    """n번째 `append`에서 실패하는 감사 기록(그 전의 기록은 정상 저장)."""
    def __init__(self, now, fail_on: int):
        super().__init__(now)
        self.fail_on, self.calls = fail_on, 0

    def append(self, *a, **k):
        self.calls += 1
        if self.calls == self.fail_on:
            raise OSError("감사 저장 실패")
        return super().append(*a, **k)


def _phases(path, plan_id):
    return [(e["index"], e["phase"]) for e in json.loads(path.read_text(encoding="utf-8")) if e["plan_id"] == plan_id]


def test_when_the_audit_write_fails_before_the_change_the_confirmation_does_not_happen(world: World, tmp_path):
    """수정 전에는 감사 기록이 실패해도 `failed`·`finished`가 이미 저장돼 있었다 — 이제 요청 기록이 먼저이므로 실패하면 상태는 그대로다."""
    from server_guard.deployer import confirm_not_created
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    before = _phases(path, dep.plan.plan_id)
    with pytest.raises(OSError):
        confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=_FailOnNth(world.clock.now, 1))
    assert _phases(path, dep.plan.plan_id) == before and _file_log(path).unresolved() == [dep.plan.plan_id]      # 아무것도 바뀌지 않았고 다시 시도할 수 있다


def test_when_the_audit_write_fails_after_the_change_the_gap_is_visible_in_the_chain(world: World, tmp_path):
    from server_guard.deployer import confirm_not_created
    from server_guard.provision import audit_incomplete
    path = tmp_path / "intents.json"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(path))
    audit = _FailOnNth(world.clock.now, 2)                                                      # 요청 기록은 저장되고 완료 기록에서 실패
    with pytest.raises(OSError):
        confirm_not_created(_file_log(path), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=audit)
    assert (0, "failed") in _phases(path, dep.plan.plan_id)                                    # 상태는 바뀌었다
    assert [e["code"] for e in audit.entries] == ["confirm_not_created:requested"]             # 요청은 체인에 남았다 — 확정이 조용히 사라지지 않는다
    assert audit_incomplete(audit) == [dep.plan.plan_id]                                        # 시작만 있고 끝이 없는 계획 ID를 찾을 수 있다


def test_a_recovery_that_dies_in_the_audit_step_leaves_a_start_without_an_end(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    from server_guard.provision import audit_incomplete
    path = tmp_path / "intents.json"
    dep = _crashed_after_the_request_landed(world, path)
    audit = _FailOnNth(world.clock.now, 2)
    with pytest.raises(OSError):
        resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(path), audit=audit, now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None)
    assert [e["code"] for e in audit.entries] == ["resume:started"] and audit_incomplete(audit) == [dep.plan.plan_id]
    audit2 = _FailOnNth(world.clock.now, 1)                                                     # 시작 기록 자체가 실패하면 복구는 아무것도 바꾸지 않는다
    world2 = World()                                                                            # 같은 승인 번호를 다시 쓰지 않도록 새 환경에서 한 번 더
    dep2 = _crashed_after_the_request_landed(world2, tmp_path / "other.json")
    with pytest.raises(OSError):
        resume_deployment(dep2.plan.plan_id, cloud=world2.cloud, intents=_file_log(tmp_path / "other.json"), audit=audit2, now=world2.clock.now() + timedelta(minutes=1), sleep=lambda s: None)
    assert [ph for _, ph in _phases(tmp_path / "other.json", dep2.plan.plan_id)] == ["begin", "intent"]


def test_audit_incomplete_pairs_each_start_with_its_end_and_ignores_other_events():
    from server_guard.provision import audit_incomplete
    a = AuditLog(lambda: datetime(2026, 11, 27, 9, 0))
    assert audit_incomplete(a) == []
    a.append("resumed", resource_id="p1", code="resume:started")
    a.append("resumed", resource_id="p2", code="confirm_not_created:requested", actor="x")
    a.append("proposed", resource_id="p3", code="design_ok")
    assert audit_incomplete(a) == ["p1", "p2"]
    a.append("resumed", resource_id="p1", code="resume:CREATED")
    a.append("resumed", resource_id="p2", code="confirm_not_created", actor="x")
    assert audit_incomplete(a) == []
    a.append("resumed", resource_id="p1", code="resume:started")                                 # 같은 계획의 두 번째 복구가 중간에 죽음
    assert audit_incomplete(a) == ["p1"]
