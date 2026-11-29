"""Independent creation safety regression tests: C01, C02 and B-LINK.

L0 only, using the existing World fixture and synthetic inputs.
No real AWS or LLM calls.
Scope: #54, #68 and #99.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta

from server_guard.analyzer_rules import ProjectProfile
from server_guard.audit import AuditLog
from server_guard.deployer import make_approval, prepare_deployment, run_deployment
from server_guard.designer import design_to_plan
from server_guard.gate import Approval, Verdict
from server_guard.provision import (
    ProvisionPolicy, evaluate_provision, execute_provision, plan_digest,
)

REJECT = "profile_kind_unresolved"


def _profile(kind, project):
    return ProjectProfile(project=project, kind=kind)


class _RecordingCloud:
    """Observe actual ResourceSpec arguments at the public create boundary.
    Delegate to the real repository's L0 wrapper, not a fabricated backend.
    """
    def __init__(self, inner):
        self.inner = inner
        self.received = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create(self, spec):
        self.received.append(deepcopy(spec))
        return self.inner.create(spec)


def test_b_link_known_profile_approved_plan_matches_actual_create(world, creation_safety_support):
    """Positive control for C01/C02 and designed-plan-to-create identity."""
    support = creation_safety_support
    now = world.clock.now()
    profile = _profile("web_app", support.PROJECT)
    design = support.design()
    direct = support.direct_plan(now)
    audit = AuditLog(world.clock.now)
    converted = design_to_plan(profile, design, now=now, owner=support.OWNER,
                               purpose=support.PURPOSE, run_id=support.RUN_ID)
    assert converted.ok and converted.plan is not None, converted
    assert converted.plan == direct, "manual plan does not match valid designer output"
    prep = prepare_deployment(profile, design, now=now, owner=support.OWNER,
                              purpose=support.PURPOSE, run_id=support.RUN_ID, audit=audit)
    assert prep.ok and prep.deployment is not None, prep
    dep = prep.deployment
    assert dep.plan == direct
    approval = make_approval(dep, request_id="req-case-control", approver="owner",
                             policy_version=world.policy_version)
    assert approval.plan_digest == plan_digest(direct, profile=profile, design=design)
    # Verify the exact manually assembled plan is acceptable on the gate path too.
    d = evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval,
                           plan=direct, now=now, policy_version=world.policy_version,
                           approvers=world.approvers, policy=ProvisionPolicy(),
                           profile=profile, design=design)
    assert d.verdict is Verdict.ALLOW and d.code == "ok", d
    expected_specs = deepcopy(dep.plan.specs)
    cloud = _RecordingCloud(world.cloud)
    result = run_deployment(dep, cloud=cloud, ledger=world.ledger, audit=audit,
                            approval=approval, now=now, policy_version=world.policy_version,
                            approvers=world.approvers, policy=ProvisionPolicy())
    gates = [e for e in audit.entries if e["event"] == "gate_decision"]
    support.record("B-LINK", status=result.status, code=result.decision.code,
            created=result.created, create_calls=world.cloud.calls.get("create", 0),
            expected_specs=[asdict(s) for s in expected_specs],
            actual_specs=[asdict(s) for s in cloud.received],
            inventory=support.inventory(world), gate_audit=gates)
    assert result.status == "CREATED" and result.decision.verdict is Verdict.ALLOW
    assert result.deviations == []
    assert cloud.received == expected_specs  # kind/name/tags/params/sequence
    assert world.cloud.calls.get("create", 0) == len(expected_specs)
    assert len(result.created) == len(expected_specs)
    for rid, spec in zip(result.created, expected_specs):
        actual = world.fake.get(rid)
        assert actual.kind == spec.kind and actual.tags == spec.tags
    assert len(gates) == 1
    assert gates[0]["resource_id"] == direct.plan_id
    assert gates[0]["request_id"] == approval.request_id
    assert gates[0]["details"]["plan_digest"] == approval.plan_digest
    assert gates[0]["details"]["approval_resource_id"] == direct.plan_id
    assert gates[0]["details"]["verdict"] == "ALLOW"
    assert approval.request_id in world.ledger.spent
    assert audit.verify() == []


def test_c01_unknown_profile_cannot_be_converted_to_plan(world, creation_safety_support):
    """Design validation must reject unknown independently of execution gate."""
    support = creation_safety_support
    profile, design = _profile("unknown", support.PROJECT), support.design()
    result = design_to_plan(profile, design, now=world.clock.now(), owner=support.OWNER,
                            purpose=support.PURPOSE, run_id=support.RUN_ID)
    actual = {"ok": result.ok, "code": result.code, "plan_none": result.plan is None}
    support.record("C01", **actual, plan_specs=0 if result.plan is None else len(result.plan.specs))
    assert actual == {"ok": False, "code": REJECT, "plan_none": True}


def test_c02_unknown_profile_direct_plan_denied_before_creation(world, creation_safety_support):
    """Bypass designer; even an otherwise valid fresh approval cannot create.
    Collect both gate and execution observations before assertions so RED records
    the actual creation path instead of stopping at the first gate assertion.
    """
    support = creation_safety_support
    now = world.clock.now()
    profile, design, plan = _profile("unknown", support.PROJECT), support.design(), support.direct_plan(now)
    # An existing unrelated resource must remain untouched; outside scope.
    world.fake.add_volume(tags={"env": "keep"})
    before = support.inventory(world)
    spent_before = set(world.ledger.spent)
    cloud = _RecordingCloud(world.cloud)
    audit = AuditLog(world.clock.now)
    approval = Approval(request_id="req-case-unknown", resource_id=plan.plan_id,
                        action="provision", approver="owner", issued_at=now,
                        expires_at=now + timedelta(hours=1), policy_version=world.policy_version,
                        plan_digest=plan_digest(plan, profile=profile, design=design))
    kw = dict(cloud=cloud, ledger=world.ledger, approval=approval, plan=plan,
              now=now, policy_version=world.policy_version, approvers=world.approvers,
              policy=ProvisionPolicy(), profile=profile, design=design)
    decision = evaluate_provision(**kw)
    result = execute_provision(**kw, audit=audit)
    after = support.inventory(world)
    gates = [e for e in audit.entries if e["event"] == "gate_decision"]
    actual = {
        "gate_verdict": decision.verdict.value, "gate_code": decision.code,
        "execution_status": result.status, "execution_verdict": result.decision.verdict.value,
        "execution_code": result.decision.code,
        "create_calls": world.cloud.calls.get("create", 0),
        "recorded_create_specs": len(cloud.received), "created": result.created,
        "inventory_unchanged": after == before,
        "approval_unspent": world.ledger.spent == spent_before,
        "gate_audit_count": len(gates),
        "gate_audit_code": gates[0]["code"] if len(gates) == 1 else None,
        "gate_audit_verdict": gates[0]["details"]["verdict"] if len(gates) == 1 else None,
        "gate_audit_bound": len(gates) == 1 and gates[0]["request_id"] == approval.request_id
            and gates[0]["resource_id"] == plan.plan_id
            and gates[0]["details"]["plan_digest"] == approval.plan_digest,
        "audit_errors": audit.verify(),
    }
    support.record("C02", **actual, before=before, after=after,
            actual_specs=[asdict(s) for s in cloud.received], gate_audit=gates)
    assert actual == {
        "gate_verdict": "DENY", "gate_code": REJECT,
        "execution_status": "DENIED", "execution_verdict": "DENY", "execution_code": REJECT,
        "create_calls": 0, "recorded_create_specs": 0, "created": [],
        "inventory_unchanged": True, "approval_unspent": True,
        "gate_audit_count": 1, "gate_audit_code": REJECT, "gate_audit_verdict": "DENY",
        "gate_audit_bound": True, "audit_errors": [],
    }
