"""C07: approval binds the actual project kind; L0 only.
Separate from frozen C01/C02/B-LINK RED file. Owner proposal #54.
"""
from dataclasses import asdict, replace
from copy import deepcopy
import json

from server_guard.analyzer_rules import ProjectProfile
from server_guard.audit import AuditLog
from server_guard.deployer import make_approval, prepare_deployment, run_deployment
from server_guard.gate import Verdict
from server_guard.provision import evaluate_provision, plan_digest, ProvisionPolicy


def test_c07_changed_approved_profile_kind_denied_before_create(world):
    now = world.clock.now()
    profile = ProjectProfile(project="case-kind", kind="web_app")
    design = {"project": "case-kind", "ttl_days": 3, "access": "none",
              "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro",
                  "data_volume_gb": 8, "public_ip": False, "imds": "required"}}]}
    audit = AuditLog(world.clock.now)
    prep = prepare_deployment(profile, design, now=now, owner="synthetic-owner",
                              purpose="creation-safety-case", run_id="case0007", audit=audit)
    assert prep.ok and prep.deployment is not None, prep
    dep = prep.deployment
    approval = make_approval(dep, request_id="req-case-kind", approver="owner",
                             policy_version=world.policy_version)
    world.fake.add_volume(tags={"env": "keep"})
    def inventory():
        return sorted([asdict(r) for r in world.fake.list_inventory()], key=lambda r: (r["kind"], r["id"]))
    before, spent = inventory(), set(world.ledger.spent)
    kw = dict(cloud=world.cloud, ledger=world.ledger, approval=approval, plan=dep.plan,
              now=now, policy_version=world.policy_version, approvers=world.approvers,
              policy=ProvisionPolicy(), design=dep.design)
    assert approval.plan_digest == plan_digest(dep.plan, profile=dep.profile, design=dep.design)
    control = evaluate_provision(**kw, profile=dep.profile)
    assert control.verdict is Verdict.ALLOW and control.code == "ok", control
    # Change the profile inside the approved deployment, not the caller's original.
    changed = replace(dep, profile=replace(dep.profile, kind="function"))
    original_data, altered_data = asdict(dep.profile), asdict(changed.profile)
    assert {k for k in original_data if original_data[k] != altered_data[k]} == {"kind"}
    assert changed.plan == dep.plan and changed.design == dep.design
    assert changed.digest == dep.digest == approval.plan_digest
    altered_digest = plan_digest(changed.plan, profile=changed.profile, design=changed.design)
    assert altered_digest != approval.plan_digest
    # A fresh matching digest with the changed allowed kind remains eligible;
    # this distinguishes the digest rule from another policy rejecting the input.
    fresh = replace(approval, request_id="req-case-fresh", plan_digest=altered_digest)
    fresh_control = evaluate_provision(**{**kw, "approval": fresh}, profile=changed.profile)
    assert fresh_control.verdict is Verdict.ALLOW and fresh_control.code == "ok", fresh_control
    decision = evaluate_provision(**kw, profile=changed.profile)
    result = run_deployment(changed, cloud=world.cloud, ledger=world.ledger, audit=audit,
                            approval=approval, now=now, policy_version=world.policy_version,
                            approvers=world.approvers, policy=ProvisionPolicy())
    gates = [e for e in audit.entries if e["event"] == "gate_decision"]
    actual = {"gate_verdict": decision.verdict.value, "gate_code": decision.code,
              "execution_status": result.status, "execution_code": result.decision.code,
              "execution_verdict": result.decision.verdict.value,
              "create_calls": world.cloud.calls.get("create", 0), "created": result.created,
              "inventory_unchanged": inventory() == before, "approval_unspent": world.ledger.spent == spent,
              "audit_count": len(gates), "audit_code": gates[0]["code"] if len(gates) == 1 else None,
              "audit_bound": len(gates) == 1 and gates[0]["request_id"] == approval.request_id
                  and gates[0]["resource_id"] == dep.plan.plan_id
                  and gates[0]["details"]["plan_digest"] == approval.plan_digest
                  and gates[0]["details"]["verdict"] == "DENY",
              "audit_errors": audit.verify()}
    print("SG_OBSERVATION " + json.dumps({"case": "C07", "before_kind": dep.profile.kind,
          "after_kind": changed.profile.kind, "original_control": control.code,
          "fresh_digest_control": fresh_control.code, "digest_changed": True, **actual}, ensure_ascii=False))
    assert actual == {"gate_verdict": "DENY", "gate_code": "design_not_in_plan",
                      "execution_status": "DENIED", "execution_code": "design_not_in_plan",
                      "execution_verdict": "DENY", "create_calls": 0, "created": [],
                      "inventory_unchanged": True, "approval_unspent": True,
                      "audit_count": 1, "audit_code": "design_not_in_plan", "audit_bound": True,
                      "audit_errors": []}
