"""기관 설정 템플릿의 읽기 역할이 삭제 게이트의 조회를 할 수 있는지 — v05: 보안 그룹의 사용처, v06: CloudTrail 기록과 휴지통 규칙. AWS를 호출하지 않는다."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import boto3
from conftest import World
from botocore.stub import ANY, Stubber
from moto import mock_aws

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.executor import execute_delete
from server_guard.gate import Approval
from test_cfn_org_setup_template import gen, template  # noqa: F401 — fixture
from test_org_deploy_role import OWNER, PLAN, SESSION, _policy, allowed


def test_v05_differs_from_v04_only_in_one_read_permission(gen):  # noqa: F811
    """둘 다 기록이라 고치지 않는다 — 더한 읽기 동작 하나와 버전 표기를 되돌리면 v04와 같아야 한다."""
    old = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v04.json").read_text(encoding="utf-8"))
    back = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v05.json").read_text(encoding="utf-8"))
    inventory = back["Resources"]["ReadRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][0]
    assert inventory["Sid"] == "ReadInventoryWithoutResourceLevel" and inventory["Resource"] == "*"
    inventory["Action"].remove("ec2:DescribeNetworkInterfaces")
    text = json.dumps(back, ensure_ascii=False)
    for new, prev in (("org-setup-v05", "org-setup-v04"), ("org-read-v04", "org-read-v03"), ("기관설정-읽기-v04.json", "기관설정-읽기-v03.json")):
        text = text.replace(new, prev)
    assert json.loads(text) == old


EVIDENCE_READS = {"cloudtrail:LookupEvents", "rbin:ListRules", "rbin:GetRule"}


def test_v06_differs_from_v05_only_in_the_deletion_evidence_reads(gen):  # noqa: F811
    """둘 다 기록이라 고치지 않는다 — 더한 읽기 문장 하나와 버전 표기를 되돌리면 v05와 같아야 한다."""
    old = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v05.json").read_text(encoding="utf-8"))
    back = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v06.json").read_text(encoding="utf-8"))
    added = back["Resources"]["ReadRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].pop(1)
    assert added == {"Sid": "ReadDeletionEvidenceWithoutResourceLevel", "Effect": "Allow", "Action": ["cloudtrail:LookupEvents", "rbin:ListRules", "rbin:GetRule"],
                     "Resource": "*"}
    text = json.dumps(back, ensure_ascii=False)
    for new, prev in (("org-setup-v06", "org-setup-v05"), ("org-read-v05", "org-read-v04"), ("기관설정-읽기-v05.json", "기관설정-읽기-v04.json")):
        text = text.replace(new, prev)
    assert json.loads(text) == old


def test_the_read_role_allows_every_call_that_reads_deletion_evidence(gen, template, monkeypatch):  # noqa: F811
    """중지·붙임·접속·삭제 기록과 휴지통 규칙을 읽는 코드가 실제로 부르는 동작을 모아 읽기 역할과 대조한다. 삭제·태그 역할에는 주지 않는다."""
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "testing")
    for key in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(key, "/nonexistent")
    called, region = [], "ap-northeast-2"
    session = boto3.Session(region_name=region)
    session.events.register("before-parameter-build.*.*", lambda model, **_: called.append(f"{model.service_model.endpoint_prefix}:{model.name}"))
    cloud, since = Boto3Cloud(region, session=session), datetime(2026, 12, 1, tzinfo=timezone.utc)
    reads = (lambda: cloud.stop_events("i-1", since), lambda: cloud.attach_events("vol-1", since), lambda: cloud.access_events("i-1", since),
             lambda: cloud.delete_calls("vol-1", "volume", since))
    with Stubber(cloud.ct) as trail, Stubber(cloud.rbin) as rbin:              # 준비한 응답만 돌려준다 — 네트워크로 나가지 않는다
        for _ in range(20):
            trail.add_response("lookup_events", {"Events": []})
        for read in reads:
            before = len(called)
            assert read() == [] and len(called) > before
        rule, period = "a" * 11, {"RetentionPeriodValue": 7, "RetentionPeriodUnit": "DAYS"}
        rbin.add_response("list_rules", {"Rules": [{"Identifier": rule, "RetentionPeriod": period}]}, {"ResourceType": "EBS_VOLUME"})
        rbin.add_response("get_rule", {"Identifier": rule, "Status": "available", "ResourceTags": []}, {"Identifier": rule})
        for _ in range(2):
            rbin.add_response("list_rules", {"Rules": []}, {"ResourceType": ANY})
        assert [r["status"] for r in cloud.recycle_bin_rules()] == ["available"]
    assert set(called) == EVIDENCE_READS
    old = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v05.json").read_text(encoding="utf-8"))
    for action in EVIDENCE_READS:
        assert allowed(_policy(template, "ReadRole"), action, "*", {}) and not allowed(_policy(old, "ReadRole"), action, "*", {})
        assert not any(allowed(_policy(template, role), action, "*", SESSION) for role in ("DeleteRole", "TagRole"))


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
