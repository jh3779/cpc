"""Q12 A submission candidate: C04-function and C05 only.
Original 12-node evidence is archived separately; C03/C06/C08 reuse owner tests.
C01/C02/B-LINK and C07 remain byte-for-byte independent files.
Synthetic inputs, L0 only. No production policy changes.
"""
from datetime import timedelta

import pytest

from server_guard.analyzer_rules import ProjectProfile
from server_guard.audit import AuditLog
from server_guard.deployer import prepare_deployment, make_approval
from server_guard.designer import design_to_plan
from server_guard.gate import Approval, Verdict
from server_guard.provision import ProvisionPolicy, evaluate_provision, execute_provision, plan_digest
from test_creation_safety_cases import (_design, _direct_plan, _inventory, _record,
                                        PROJECT, OWNER, PURPOSE, RUN_ID)


def _convert(profile, design, world):
    return design_to_plan(profile, design, now=world.clock.now(), owner=OWNER,
                          purpose=PURPOSE, run_id=RUN_ID)


def _gate_kwargs(world, profile, design, plan, approval):
    return dict(cloud=world.cloud, ledger=world.ledger, approval=approval, plan=plan,
                now=world.clock.now(), policy_version=world.policy_version,
                approvers=world.approvers, policy=ProvisionPolicy(), profile=profile, design=design)


@pytest.mark.parametrize('kind,case', [('function', 'C04-function')], ids=['function'])
def test_known_profile_design_and_gate_allowed(world, kind, case):
    profile = ProjectProfile(project=PROJECT, kind=kind)
    design = _design() if kind == 'static_site' else {
        'project': PROJECT, 'ttl_days': 3, 'access': 'none',
        'resources': [{'kind': 'role'}, {'kind': 'function', 'params': {'url_auth': 'AWS_IAM'}}, {'kind': 'log_group'}]}
    prep = prepare_deployment(profile, design, now=world.clock.now(), owner=OWNER,
                              purpose=PURPOSE, run_id=RUN_ID)
    assert prep.ok and prep.deployment is not None, prep
    dep = prep.deployment
    approval = make_approval(dep, request_id='req-known-case', approver='owner', policy_version=world.policy_version)
    decision = evaluate_provision(**_gate_kwargs(world, dep.profile, dep.design, dep.plan, approval))
    _record(case, kind=kind, prepare_code=prep.code, gate=decision.verdict.value, code=decision.code,
            specs=[s.kind for s in dep.plan.specs])
    assert decision.verdict is Verdict.ALLOW and decision.code == 'ok'
    assert approval.plan_digest == plan_digest(dep.plan, profile=dep.profile, design=dep.design)
    # ALLOW is not evidence that a static hosting stack or function was deployed.


@pytest.mark.parametrize('variant', ['missing', 'none', 'outside'])
def test_c05_invalid_kind_denied_by_designer_and_execution(world, variant):
    valid = {'project': PROJECT, 'kind': 'web_app', 'needs': {'db': 'none', 'db_engine': 'unknown', 'storage': 'none'}}
    profile = dict(valid)
    if variant == 'missing':
        profile.pop('kind')
    else:
        profile['kind'] = None if variant == 'none' else 'unsupported-kind'
    design, now = _design(), world.clock.now()
    plan = _direct_plan(now)
    control = _convert(valid, design, world)
    assert control.ok and control.plan == plan, control
    def approve(p):
        return Approval(request_id='req-invalid-kind', resource_id=plan.plan_id,
                        action='provision', approver='owner', issued_at=now,
                        expires_at=now + timedelta(hours=1), policy_version=world.policy_version,
                        plan_digest=plan_digest(plan, profile=p, design=design))
    assert evaluate_provision(**_gate_kwargs(world, valid, design, plan, approve(valid))).verdict is Verdict.ALLOW
    converted = _convert(profile, design, world)
    world.fake.add_volume(tags={'env': 'keep'})
    before, spent = _inventory(world), set(world.ledger.spent)
    audit = AuditLog(world.clock.now)
    kw = _gate_kwargs(world, profile, design, plan, approve(profile))
    decision = evaluate_provision(**kw)
    result = execute_provision(**kw, audit=audit)
    gates = [x for x in audit.entries if x['event'] == 'gate_decision']
    observed = dict(design_ok=converted.ok, design_code=converted.code, plan_none=converted.plan is None,
                    gate=decision.verdict.value, gate_code=decision.code, status=result.status,
                    execution_code=result.decision.code, create_calls=world.cloud.calls.get('create', 0),
                    inventory_unchanged=_inventory(world)==before, approval_unspent=world.ledger.spent==spent,
                    gate_audit_codes=[x['code'] for x in gates], audit_errors=audit.verify())
    _record('C05-'+variant, **observed)
    # Owner required rejection but did not specify the code for these three invalid shapes.
    assert not converted.ok and converted.plan is None
    assert decision.verdict is Verdict.DENY and result.status == 'DENIED'
    assert result.decision.code == decision.code and decision.code != 'ok'
    assert observed['create_calls'] == 0 and observed['inventory_unchanged'] and observed['approval_unspent']
    assert observed['gate_audit_codes'] == [decision.code] and observed['audit_errors'] == []
