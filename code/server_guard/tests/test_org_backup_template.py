"""기관 백업 템플릿(선택 스택)의 권한. 포트가 **실제로 보내는 호출**을 받아 정책이 허용하는지 보고, 값을 하나씩 바꾸면 거부되는지 본다.

평가기는 문서의 규칙을 옮긴 것이다. AWS가 그렇게 평가하는지와 이 스택을 받아들이는지는 확인하지 못한다 ⬜."""
from __future__ import annotations

import copy
import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from moto import mock_aws
from test_cfn_org_setup_template import _doc
from test_org_deploy_role import OWNER, PLAN, REGION, _tagged, allowed
from test_org_deploy_role import SESSION as PLAN_SESSION
from test_restore_port_aws import World as CheckWorld
from test_source_compare_aws import RUN
from test_source_compare_aws import World as CompareWorld

from server_guard import aws_temps
from server_guard.backup_lock import LOCK_DAYS
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.executor import ensure_snapshot

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_cfn_backup_template.py"
PARAMS = {"TagPrefix": "cpc-", "ExternalId": "EXAMPLE-EXTERNAL-ID-0001", "BrokerPrincipalArn": "arn:aws:iam::BROKER-ACCOUNT:role/broker",
          "AWS::AccountId": "ACCOUNT", "CheckerSubnet": "subnet-check", "CheckerSecurityGroup": "sg-check"}
SESSION = {**PLAN_SESSION, "aws:PrincipalTag/check-run": RUN}
PLANNED = {"env": "test", "provision-id": PLAN, "cpc-owner": OWNER}
TEMP = {"env": "test", "purpose": "restore-check", "provision-id": aws_temps.temp_mark(PLAN)}
VOLUME, SNAPSHOT, INSTANCE = f"{REGION}:ACCOUNT:volume/vol-1", f"{REGION}::snapshot/snap-1", f"{REGION}:ACCOUNT:instance/i-1"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("build_cfn_backup_template", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def template(script):
    return json.loads(script.OUT_FILE.read_text(encoding="utf-8"))


def _policy(template, rid, params=PARAMS):
    (policy,) = template["Resources"][rid]["Properties"]["Policies"]
    text = "".join(p if isinstance(p, str) else params[p["Ref"]] for p in policy["PolicyDocument"]["Fn::Join"][1])
    return json.loads(text)


@pytest.fixture(scope="module")
def check(template, ports):
    """네트워크 자리에는 포트가 받은 서브넷·보안 그룹 ID를 넣는다."""
    return _policy(template, "CheckRole", {**PARAMS, **ports.network})


@pytest.fixture(scope="module")
def backup(template):
    return _policy(template, "BackupRole")


# ---- 포트의 호출 → IAM이 판정하는 (동작, 자원, 문맥) ----
def _requests(real, name, kw):
    def tags_of(rid):
        return {t["Key"]: t["Value"] for t in real.describe_tags(Filters=[{"Name": "resource-id", "Values": [rid]}])["Tags"]}

    def existing(action, kind, rid, **extra):
        account = "" if kind == "snapshot" else "ACCOUNT"
        return action, f"{REGION}:{account}:{kind}/{rid}", {**SESSION, **_tagged("ResourceTag", tags_of(rid)), **extra}

    def new(action, kind, **extra):
        spec = next(s for s in kw["TagSpecifications"] if s["ResourceType"] == kind)
        tags = {t["Key"]: t["Value"] for t in spec["Tags"]}
        where, asked = f"{REGION}:{'' if kind == 'snapshot' else 'ACCOUNT'}:{kind}/*", {**SESSION, **_tagged("RequestTag", tags), "aws:TagKeys": list(tags)}
        return [(f"ec2:{action}", where, {**asked, **extra}), ("ec2:CreateTags", where, {**asked, "ec2:CreateAction": action})]

    def snapshot_size(rid):
        return real.describe_snapshots(SnapshotIds=[rid])["Snapshots"][0]["VolumeSize"]

    if name.startswith("describe_"):
        return [("ec2:" + "".join(w.title() for w in name.split("_")), "*", dict(SESSION))]
    if name == "create_volume":
        return [existing("ec2:CreateVolume", "snapshot", kw["SnapshotId"]), *new("CreateVolume", "volume", **{"ec2:VolumeType": kw["VolumeType"],
                                                                                                   "ec2:VolumeSize": kw.get("Size") or snapshot_size(kw["SnapshotId"])})]
    if name == "run_instances":
        assert "IamInstanceProfile" not in kw
        (nic,), (image,) = kw["NetworkInterfaces"], real.describe_images(ImageIds=[kw["ImageId"]])["Images"]
        sizes = {d["DeviceName"]: d["Ebs"]["VolumeSize"] for d in [*image["BlockDeviceMappings"], *kw.get("BlockDeviceMappings", ())]}      # 요청에 적은 크기가 이미지의 크기를 대신한다
        return [*new("RunInstances", "instance", **{"ec2:InstanceType": kw["InstanceType"], "ec2:MetadataHttpTokens": kw["MetadataOptions"]["HttpTokens"],
                                                    "ec2:InstanceMarketType": "on-demand"}),
                *(r for size in sizes.values() for r in new("RunInstances", "volume", **{"ec2:VolumeSize": size})),
                ("ec2:RunInstances", f"{REGION}:ACCOUNT:subnet/{nic['SubnetId']}", dict(SESSION)),
                *(("ec2:RunInstances", f"{REGION}:ACCOUNT:security-group/{g}", dict(SESSION)) for g in nic["Groups"]),
                ("ec2:RunInstances", f"{REGION}:ACCOUNT:network-interface/*", {**SESSION, "ec2:AssociatePublicIpAddress": nic["AssociatePublicIpAddress"]}),
                ("ec2:RunInstances", f"{REGION}::image/{kw['ImageId']}", {**SESSION, "ec2:Owner": image["ImageOwnerAlias"]})]
    if name == "attach_volume":
        return [existing("ec2:AttachVolume", "volume", kw["VolumeId"]), existing("ec2:AttachVolume", "instance", kw["InstanceId"])]
    if name == "create_snapshot":
        return [existing("ec2:CreateSnapshot", "volume", kw["VolumeId"]), *new("CreateSnapshot", "snapshot")]
    if name in ("create_tags", "delete_tags"):
        tags = {t["Key"]: t["Value"] for t in kw["Tags"]}
        asked = _tagged("RequestTag", tags) if name == "create_tags" else {}
        return [existing("ec2:CreateTags" if asked else "ec2:DeleteTags", "volume", kw["Resources"][0], **asked, **{"aws:TagKeys": list(tags)})]
    kind, rid = {"terminate_instances": ("instance", "InstanceIds"), "delete_volume": ("volume", "VolumeId"), "delete_snapshot": ("snapshot", "SnapshotId")}[name]
    target = kw[rid][0] if isinstance(kw[rid], list) else kw[rid]
    return [existing("ec2:" + "".join(w.title() for w in name.split("_")), kind, target)]


class _Listen(list):
    """호출이 나가는 순간의 태그로 판정해야 하므로 기록될 때 바로 바꾼다."""

    def __init__(self, real) -> None:
        super().__init__()
        self.real, self.seen = real, []

    def append(self, call) -> None:
        super().append(call)
        self.seen += _requests(self.real, *call)


def _altered_runs(kw):
    """실제로 나간 서버 만들기 요청에서 값 하나만 바꾼 것."""
    (nic,) = kw["NetworkInterfaces"]
    root = {"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 21}}
    return {"subnet": {**kw, "NetworkInterfaces": [{**nic, "SubnetId": "subnet-other"}]}, "group": {**kw, "NetworkInterfaces": [{**nic, "Groups": ["sg-other"]}]},
            "extra-group": {**kw, "NetworkInterfaces": [{**nic, "Groups": [*nic["Groups"], "sg-other"]}]}, "public": {**kw, "NetworkInterfaces": [{**nic, "AssociatePublicIpAddress": True}]},
            "big-root": {**kw, "BlockDeviceMappings": [root]}, "big-second-disk": {**kw, "BlockDeviceMappings": [{**root, "DeviceName": "/dev/sdb"}]}, "type": {**kw, "InstanceType": "t3.large"}}


@pytest.fixture(scope="module")
def ports(tmp_path_factory):
    """검사 한 번과 마지막 대조 한 번에서 나간 요청 전부. 콘솔 읽기·블록 비교·되살리기는 대역이 받지 않아 손으로 더한다."""
    seen = []
    planned = [{"Key": k, "Value": v} for k, v in PLANNED.items()]
    with mock_aws(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(aws_temps, "temp_mark", lambda plan, real=aws_temps.temp_mark: real(PLAN))       # 두 시험 환경의 계획 이름을 이 세션의 계획으로 맞춘다
        world = CheckWorld(tmp_path_factory.mktemp("check"))
        world.real.create_tags(Resources=[world.source, world.snapshot], Tags=planned)
        world.ec2.calls = _Listen(world.real)
        assert world.check().check.status == "SUCCEEDED" and world.left() == []
        seen += world.ec2.calls.seen
        network = {"CheckerSubnet": world.network.subnet_id, "CheckerSecurityGroup": world.network.security_group_id}
        altered = {name: _requests(world.real, "run_instances", kw) for name, kw in _altered_runs(world.made("run_instances")).items()}
    with mock_aws(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(aws_temps, "temp_mark", lambda plan, real=aws_temps.temp_mark: real(PLAN))
        world = CompareWorld(tmp_path_factory.mktemp("compare"))
        world.real.create_tags(Resources=[world.volume, world.backup], Tags=planned)
        world.ec2.calls = _Listen(world.real)
        assert world.hold() is None
        seen += world.ec2.calls.seen
    own, temp = {**SESSION, **_tagged("ResourceTag", PLANNED)}, {**SESSION, **_tagged("ResourceTag", TEMP)}
    seen += [("ec2:GetConsoleOutput", INSTANCE, temp), ("ebs:ListChangedBlocks", SNAPSHOT, own), ("ebs:ListChangedBlocks", SNAPSHOT, temp),
             ("ec2:RestoreVolumeFromRecycleBin", VOLUME, own), ("ec2:ListVolumesInRecycleBin", "*", dict(SESSION)), ("cloudtrail:LookupEvents", "*", dict(SESSION))]
    return SimpleNamespace(sent=seen, network=network, altered=altered)


@pytest.fixture(scope="module")
def sent(ports):
    return ports.sent


def _backup_requests(extra_tags=PLANNED):
    """실제 백업 코드가 만든 요청으로 판정한다."""
    sent = {}
    ec2 = SimpleNamespace(create_snapshot=lambda **kw: sent.update(create=kw) or {"SnapshotId": "snap-1"}, lock_snapshot=lambda **kw: sent.update(lock=kw))
    cloud = SimpleNamespace(ec2=ec2, list_snapshots=lambda volume_id: [])
    cloud.create_snapshot = lambda volume_id, tags: Boto3Cloud.create_snapshot(cloud, volume_id, tags)
    Boto3Cloud.lock_snapshot(cloud, ensure_snapshot(cloud, "vol-1", "r1", extra_tags=extra_tags), LOCK_DAYS)
    tags = {t["Key"]: t["Value"] for t in sent["create"]["TagSpecifications"][0]["Tags"]}
    asked = {**SESSION, **_tagged("RequestTag", tags), "aws:TagKeys": list(tags)}
    own = {**SESSION, **_tagged("ResourceTag", PLANNED)}
    return [("ec2:CreateSnapshot", VOLUME, own), ("ec2:CreateSnapshot", f"{REGION}::snapshot/*", asked),
            ("ec2:CreateTags", f"{REGION}::snapshot/*", {**asked, "ec2:CreateAction": "CreateSnapshot"}), ("ec2:LockSnapshot", SNAPSHOT, {**own, "ec2:SnapshotLockDuration": sent["lock"]["LockDuration"]}),
            ("ec2:DescribeLockedSnapshots", "*", dict(SESSION))]


# ---- 값을 하나씩 바꾼 요청 ----
FREE = {"aws:RequestTag/cleanup-request-id", "aws:RequestTag/content-check", "aws:RequestTag/isolated", "aws:RequestTag/creation-token"}      # 값이 실행마다 다르다
OTHER = {"ec2:VolumeSize": 21, "ec2:SnapshotLockDuration": 15, "ec2:AssociatePublicIpAddress": True, "ec2:InstanceMarketType": "spot"}


def _wrong(requests):
    """각 요청에서 문맥 값 하나를 다르게 하거나 뺀 것. 모두 거부돼야 한다."""
    for action, where, ctx in requests:
        if where == "*":
            continue
        for key, value in ctx.items():
            tag = key.split("/")[-1]
            fence = action in ("ec2:CreateTags", "ec2:DeleteTags") and "delete-lock" in ctx.get("aws:TagKeys", ())
            irrelevant = key in FREE or (key.startswith("aws:ResourceTag/") and tag not in {**PLANNED, **TEMP, "delete-lock": ""}) or (tag in ("check-run", "delete-lock") and not fence)
            if irrelevant:
                continue
            if key.startswith("aws:PrincipalTag/") and tag != "check-run" and not {f"aws:ResourceTag/{tag}", f"aws:RequestTag/{tag}"} & ctx.keys():       # 비교할 태그가 없는 자원에서는 세션 태그가 있기만 하면 된다
                yield action, where, {k: v for k, v in ctx.items() if k != key}
                continue
            yield action, where, {**ctx, key: [*value, "keep"] if key == "aws:TagKeys" else OTHER.get(key, "other")}
            if key not in ("aws:TagKeys", "ec2:InstanceMarketType"):
                yield action, where, {k: v for k, v in ctx.items() if k != key}


def _backup_wrong():
    lock = _backup_requests()[3]
    return [w for w in _wrong(_backup_requests()) if "aws:TagKeys" not in w[2] or w[2]["aws:TagKeys"][-1] != "keep"] + [
        (*lock[:2], {**lock[2], "ec2:SnapshotLockDuration": 6}),
        *((a, w, {**c, "aws:RequestTag/purpose": "restore-check"}) for a, w, c in _backup_requests()[1:2])]


def test_the_check_role_allows_every_call_the_ports_make(check, sent):
    assert {a for a, _, _ in sent} >= {"ec2:RunInstances", "ec2:AttachVolume", "ec2:CreateSnapshot", "ec2:DeleteTags", "ec2:DeleteSnapshot"}
    assert [(a, w, c) for a, w, c in sent if not allowed(check, a, w, c)] == []


def test_the_check_role_refuses_each_call_with_one_value_changed(check, sent):
    assert [(a, w, c) for a, w, c in _wrong(sent) if allowed(check, a, w, c)] == []


def test_the_backup_role_creates_and_locks_only_this_plans_backups(backup):
    assert [r[0] for r in _backup_requests() if not allowed(backup, *r)] == []
    assert [r for r in _backup_wrong() if allowed(backup, *r)] == []


@pytest.mark.parametrize("extra_tags", [None, {"provision-id": PLAN}, {"cpc-owner": OWNER}])
def test_a_backup_without_the_plan_and_owner_tags_is_refused(backup, extra_tags):
    """지금 정리 흐름은 이 태그들을 붙이지 않는다. C4에서 `extra_tags`로 넘기기 전에는 이 역할로 백업할 수 없다 ⬜."""
    refused = {(a, w) for a, w, c in _backup_requests(extra_tags) if not allowed(backup, a, w, c)}
    assert refused == {("ec2:CreateSnapshot", f"{REGION}::snapshot/*"), ("ec2:CreateTags", f"{REGION}::snapshot/*")}


@pytest.mark.parametrize("extra", [("ec2:InstanceProfile", "arn:aws:iam::ACCOUNT:instance-profile/x")])
def test_the_checker_server_cannot_have_a_role(check, sent, extra):
    action, where, ctx = next(r for r in sent if r[0] == "ec2:RunInstances" and ":instance/" in r[1])
    assert not allowed(check, action, where, {**ctx, extra[0]: extra[1]})


@pytest.mark.parametrize("name", ["subnet", "group", "extra-group", "public", "big-root", "big-second-disk", "type"])
def test_a_server_request_with_one_changed_value_is_refused(check, ports, name):
    """요청의 ID와 크기가 판정까지 그대로 전달되는지도 함께 본다."""
    assert any(not allowed(check, *r) for r in ports.altered[name])


ORIGINAL = {**SESSION, **_tagged("ResourceTag", PLANNED)}
TEMP_ACTIONS = [("ec2:AttachVolume", VOLUME), ("ec2:AttachVolume", INSTANCE), ("ec2:GetConsoleOutput", INSTANCE), ("ec2:TerminateInstances", INSTANCE), ("ec2:DeleteVolume", VOLUME),
                ("ec2:DeleteSnapshot", SNAPSHOT)]


@pytest.mark.parametrize("tags", [{**PLANNED, "purpose": "restore-check"}, {**PLANNED, "purpose": "restore-check", "provision-id": "plan-other", "cpc-owner": "student-0002"},
                                  {**TEMP, "provision-id": aws_temps.temp_mark("plan-other")}, {"env": "test", "purpose": "restore-check"}],
                         ids=["own-original", "other-students-original", "other-plans-temporary", "no-mark"])
def test_the_purpose_tag_alone_never_makes_a_resource_temporary(check, tags):
    """학생은 자기 원본에도 `purpose=restore-check`를 붙일 수 있다."""
    ctx = {**SESSION, **_tagged("ResourceTag", tags)}
    assert [a for a in TEMP_ACTIONS if allowed(check, *a, ctx)] == []


def test_a_student_cannot_write_the_mark_or_the_fence():
    """표식의 근거. 기관 설정 템플릿의 학생 정책이 두 키를 쓰거나 지우는 요청을 거부한다."""
    text = (SCRIPT.parents[3] / "docs/02_technical-design/policies/IAM정책-기관설정-학생-v03.json").read_text(encoding="utf-8")
    (rule,) = [st for st in json.loads(text)["Statement"] if st["Sid"] == "DenyWritingServiceOnlyTags"]
    assert rule["Effect"] == "Deny" and rule["Resource"] == "*" and rule["Condition"].keys() == {"ForAnyValue:StringEqualsIgnoreCase"}
    assert {"ec2:CreateTags", "ec2:DeleteTags", "ec2:RunInstances", "ec2:CreateVolume", "ec2:CreateSnapshot"} <= set(rule["Action"])
    assert {"provision-id", "delete-lock", "cleanup-request-id"} <= set(rule["Condition"]["ForAnyValue:StringEqualsIgnoreCase"]["aws:TagKeys"])


OTHER_LOCKS = ["true", "compare-" + "f" * 32, "compare-", ""]


@pytest.mark.parametrize("value", OTHER_LOCKS)
def test_the_check_role_keeps_locks_that_other_people_or_runs_wrote(check, value):
    locked = {**ORIGINAL, "aws:ResourceTag/delete-lock": value, "aws:TagKeys": ["delete-lock"]}
    assert not allowed(check, "ec2:DeleteTags", VOLUME, locked)
    assert not allowed(check, "ec2:CreateTags", VOLUME, {**locked, "aws:RequestTag/delete-lock": f"compare-{RUN}"})      # 덮어쓰기


def _trusted(template, rid, action, tags):
    doc = _doc(template["Resources"][rid]["Properties"]["AssumeRolePolicyDocument"], PARAMS)
    ctx = {"sts:ExternalId": PARAMS["ExternalId"], **_tagged("RequestTag", tags), **({"aws:TagKeys": list(tags)} if tags else {})}
    return allowed({"Statement": [{**st, "Resource": "*"} for st in doc["Statement"]]}, action, "*", ctx)


@pytest.mark.parametrize("rid", ["BackupRole", "CheckRole"])
def test_the_roles_need_both_session_tags(template, rid):
    both = {"provision-id": PLAN, "cpc-owner": OWNER}
    for tags in (both, {**both, "check-run": RUN}):
        assert _trusted(template, rid, "sts:AssumeRole", tags) and _trusted(template, rid, "sts:TagSession", tags)
    for tags in ({}, {"provision-id": PLAN}, {"cpc-owner": OWNER}, {**both, "provision-id": ""}, {**both, "cpc-owner": ""}):
        assert not _trusted(template, rid, "sts:AssumeRole", tags), tags
    assert not _trusted(template, rid, "sts:TagSession", {**both, "team": "x"})


@pytest.mark.parametrize("gone", ["provision-id", "cpc-owner"])
def test_the_audit_log_is_closed_to_a_session_without_a_plan_or_owner(check, gone):
    assert not allowed(check, "cloudtrail:LookupEvents", "*", {k: v for k, v in SESSION.items() if k != f"aws:PrincipalTag/{gone}"})


@pytest.mark.parametrize("action, where", [("ec2:AttachVolume", VOLUME), ("ec2:DeleteVolume", VOLUME), ("ec2:DeleteSnapshot", SNAPSHOT), ("ec2:UnlockSnapshot", SNAPSHOT),
                                           ("ec2:LockSnapshot", SNAPSHOT), ("ebs:GetSnapshotBlock", SNAPSHOT), ("ec2:TerminateInstances", INSTANCE), ("iam:PassRole", "*")])
def test_the_check_role_cannot_harm_the_original_or_the_backup(check, action, where):
    assert not allowed(check, action, where, ORIGINAL)


@pytest.mark.parametrize("action, where", [("ec2:DeleteSnapshot", SNAPSHOT), ("ec2:UnlockSnapshot", SNAPSHOT), ("ec2:ModifySnapshotAttribute", SNAPSHOT), ("ec2:DeleteVolume", VOLUME)])
def test_the_backup_role_cannot_remove_what_it_made(backup, action, where):
    assert not allowed(backup, action, where, ORIGINAL)


def test_removing_any_allow_condition_is_noticed(check, backup, sent):
    """조건을 하나 지우면 바꾼 요청 가운데 하나는 통과해야 한다. 아니면 그 조건은 시험되지 않고 있다."""
    survived = []
    run = next(r for r in sent if r[0] == "ec2:RunInstances" and ":instance/" in r[1])
    with_role = (*run[:2], {**run[2], "ec2:InstanceProfile": "x"})
    relocked = ("ec2:CreateTags", VOLUME, {**ORIGINAL, "aws:ResourceTag/delete-lock": "true", "aws:RequestTag/delete-lock": f"compare-{RUN}", "aws:TagKeys": ["delete-lock"]})
    for doc, wrong in ((check, [*_wrong(sent), with_role, relocked]), (backup, _backup_wrong())):
        for i, st in enumerate(doc["Statement"]):
            for op, kv in st.get("Condition", {}).items() if st["Effect"] == "Allow" else ():
                for key in kv:
                    broken = copy.deepcopy(doc)
                    del broken["Statement"][i]["Condition"][op][key]
                    if not any(allowed(broken, *w) for w in wrong):
                        survived.append((st["Sid"], op, key))
    twice = {("UseAndRemoveOnlyTemporaryResources", "StringEquals", "aws:ResourceTag/provision-id")}      # `DenyTouchingAnythingNotTemporary`가 한 번 더 막는다
    assert {s for s in survived if s[1:] != ("Null", "aws:TagKeys")} == twice, survived              # 태그 없는 요청은 요청 태그 비교가 이미 막는다


def test_removing_any_deny_is_noticed(check, backup):
    """다른 정책이 모든 동작을 허용해도 막는 마지막 층."""
    no_plan, no_owner = ({k: v for k, v in SESSION.items() if k != f"aws:PrincipalTag/{gone}"} for gone in ("provision-id", "cpc-owner"))
    cases = {"BackupRole": (backup, {"DenyChangesWithoutPlanSessionTag": ("ec2:LockSnapshot", no_plan), "DenyChangesWithoutOwnerSessionTag": ("ec2:LockSnapshot", no_owner),
                                     "DenyRemovingOrOpeningBackups": ("ec2:DeleteSnapshot", ORIGINAL)}),
             "CheckRole": (check, {"DenyUseWithoutPlanSessionTag": ("ec2:CreateVolume", no_plan), "DenyUseWithoutOwnerSessionTag": ("ec2:CreateVolume", no_owner),
                                   "DenyTouchingAnythingNotTemporary": ("ec2:DeleteSnapshot", ORIGINAL), "DenyReadingBlocksAndWeakening": ("ebs:GetSnapshotBlock", ORIGINAL)})}
    for doc, blocked in cases.values():
        assert {st["Sid"] for st in doc["Statement"] if st["Effect"] == "Deny"} == set(blocked)
        wide = [*doc["Statement"], {"Sid": "Wide", "Effect": "Allow", "Action": ["*"], "Resource": "*"}]
        for sid, (action, ctx) in blocked.items():
            assert not allowed({"Statement": wide}, action, SNAPSHOT, ctx), sid
            assert allowed({"Statement": [st for st in wide if st["Sid"] != sid]}, action, SNAPSHOT, ctx), sid


def test_wide_resources_are_only_for_reading(check, backup):
    for doc in (check, backup):
        for st in doc["Statement"]:
            assert not any("*" in a for a in st["Action"])
            if st["Effect"] == "Allow" and st["Resource"] == "*":
                assert all(re.match(r"^[a-z0-9]+:(Describe|List|Get|Lookup)", a) for a in st["Action"])


# ---- 템플릿 ----
def test_the_file_matches_the_policies(script):
    assert script.main(["--check"]) == 0


def test_the_network_is_closed(template):
    kinds = [r["Type"] for r in template["Resources"].values()]
    assert sorted(kinds) == ["AWS::EC2::SecurityGroup", "AWS::EC2::Subnet", "AWS::EC2::VPC", "AWS::IAM::Role", "AWS::IAM::Role"]
    props = {k: r["Properties"] for k, r in template["Resources"].items()}
    assert props["CheckerVpc"]["EnableDnsSupport"] is False and props["CheckerSubnet"]["MapPublicIpOnLaunch"] is False
    assert props["CheckerSecurityGroup"]["SecurityGroupEgress"] == [{"IpProtocol": "-1", "CidrIp": "127.0.0.1/32"}] and "SecurityGroupIngress" not in props["CheckerSecurityGroup"]


def test_the_roles_trust_only_the_broker_with_the_external_id(script, template):
    for rid in ("BackupRole", "CheckRole"):
        doc = _doc(template["Resources"][rid]["Properties"]["AssumeRolePolicyDocument"], PARAMS)
        assert all(st["Principal"] == {"AWS": PARAMS["BrokerPrincipalArn"]} for st in doc["Statement"])
        (assume,) = [st for st in doc["Statement"] if st["Action"] == "sts:AssumeRole"]
        assert assume["Condition"]["StringEquals"] == {"sts:ExternalId": PARAMS["ExternalId"]}
    assert template["Parameters"].items() <= script.org.build_org()["Parameters"].items()


def test_it_fits_the_aws_limits(script, template):
    assert len(script.OUT_FILE.read_bytes()) <= 51_200                                      # 요청에 직접 싣는 템플릿
    for rid in ("BackupRole", "CheckRole"):                                                 # 역할 하나의 인라인 정책은 공백을 빼고 10,240자
        assert len(json.dumps(_policy(template, rid), separators=(",", ":")).replace("ACCOUNT", "0" * 12)) <= 10_240, rid


def test_the_template_passes_the_linter(script):
    from cfnlint.api import lint_all
    assert [str(m) for m in lint_all(script.render()) if m.rule.id[0] in "EW"] == []
