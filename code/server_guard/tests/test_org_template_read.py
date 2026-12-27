"""기관 설정 템플릿 v05 — 읽기 역할이 보안 그룹의 사용처를 볼 수 있어야 삭제 게이트가 판정할 수 있다. AWS를 호출하지 않는다."""
from __future__ import annotations

import copy
import json
from datetime import timedelta

import boto3
from conftest import World
from moto import mock_aws

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.executor import execute_delete
from server_guard.gate import Approval
from test_cfn_org_setup_template import gen, template  # noqa: F401 — fixture
from test_org_deploy_role import OWNER, PLAN, SESSION, _policy, allowed


def test_v05_differs_from_v04_only_in_one_read_permission(gen, template):  # noqa: F811
    """v04는 기록으로 두고 고치지 않는다 — 더한 읽기 동작 하나와 버전 표기를 되돌리면 v04와 같아야 한다."""
    old = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v04.json").read_text(encoding="utf-8"))
    back = copy.deepcopy(template)
    inventory = back["Resources"]["ReadRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][0]
    assert inventory["Sid"] == "ReadInventoryWithoutResourceLevel" and inventory["Resource"] == "*"
    inventory["Action"].remove("ec2:DescribeNetworkInterfaces")
    text = json.dumps(back, ensure_ascii=False)
    for new, prev in (("org-setup-v05", "org-setup-v04"), ("org-read-v04", "org-read-v03"), ("기관설정-읽기-v04.json", "기관설정-읽기-v03.json")):
        text = text.replace(new, prev)
    assert json.loads(text) == old


def test_an_empty_security_group_can_be_listed_and_deleted_with_the_template_permissions(template, monkeypatch):  # noqa: F811
    """조회 → 승인된 삭제 → 삭제 뒤 확인에서 부르는 AWS 동작을 모두 모아 템플릿의 읽기·삭제 역할과 대조한다(모의 AWS는 권한을 보지 않으므로 여기서 본다)."""
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(key, "testing")
    for key in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(key, "/nonexistent")
    region, tags = "ap-northeast-2", {"env": "test", "provision-id": PLAN, "cpc-owner": OWNER}
    called = []
    with mock_aws():
        ec2 = boto3.client("ec2", region_name=region)
        vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
        rid = ec2.create_security_group(GroupName="app", Description="x", VpcId=vpc, TagSpecifications=[
            {"ResourceType": "security-group", "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}])["GroupId"]
        session = boto3.Session(region_name=region)
        session.events.register("before-call.*.*", lambda model, **_: called.append(f"{model.service_model.endpoint_prefix}:{model.name}"))
        cloud, w = Boto3Cloud(region, session=session), World()
        assert rid in {g.id for g in cloud.list_inventory(["security_group"])}
        approval = Approval(request_id="req-1", resource_id=rid, action="delete", approver="owner", issued_at=w.clock.now(),
                            expires_at=w.clock.now() + timedelta(hours=1), policy_version=w.policy_version)
        assert execute_delete(cloud=cloud, ledger=w.ledger, intents=w.intents, dispatch_now=w.clock.now, **w.gate(approval, rid)).status == "EXECUTED"
        assert rid not in {g.id for g in cloud.list_inventory(["security_group"])}
    reads = set(called) - {"ec2:DeleteSecurityGroup"}
    assert "ec2:DescribeNetworkInterfaces" in reads and called.count("ec2:DeleteSecurityGroup") == 1
    read, delete = _policy(template, "ReadRole"), _policy(template, "DeleteRole")
    assert [a for a in sorted(reads) if not allowed(read, a, "*", {})] == []
    group = f"arn:aws:ec2:{region}:ACCOUNT:security-group/{rid}"
    mine = {**SESSION, **{f"aws:ResourceTag/{k}": v for k, v in tags.items()}}
    assert allowed(delete, "ec2:DeleteSecurityGroup", group, mine)
    assert not allowed(delete, "ec2:DeleteSecurityGroup", group, {**mine, "aws:ResourceTag/cpc-owner": "someone-else"})
