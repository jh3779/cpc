"""Full-repository-only connection tests; no AWS client, approval or deployment execution.
Not executed in the partial environment.
"""
from copy import deepcopy
from test_step08_9a_integration import chain, TOML, FLASK, toml_suggestions, NOW
from server_guard.deployer import prepare_deployment
from server_guard.provision import plan_digest


def test_preparation_binds_and_copies_final_profile(tmp_path):
    original, _, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK},toml_suggestions())
    profile = report.profile
    design = {'project': profile.project, 'ttl_days':3,
              'resources':[{'kind':'instance','params':{}},{'kind':'db_instance','params':{'engine':'postgres'}}]}
    def prepare(p):
        return prepare_deployment(p,design,now=NOW,owner='synthetic-owner',purpose='integration',run_id='case0001')
    assert prepare(original).code == 'db_engine_mismatch'
    result=prepare(profile)
    assert result.ok
    deployment=result.deployment
    old=deepcopy(profile)
    assert deployment.profile == old and deployment.profile is not profile
    assert deployment.digest == plan_digest(deployment.plan,profile=deployment.profile,design=deployment.design)
    assert deployment.digest[:8] in deployment.request_text
    profile.port=8080
    assert deployment.profile==old
    assert deployment.digest != plan_digest(deployment.plan,profile=profile,design=deployment.design)
