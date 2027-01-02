"""기관 설정 템플릿 v07·v08 — 삭제 역할과 학생은 백업을 지우거나 잠금을 바꾸지 못하고, 읽기 역할은 잠금 상태를 볼 수 있다(D-149 ①⑥).
읽기 역할은 휴지통에 있는 디스크와 스냅샷의 목록도 읽는다(과금 계산, K-84). AWS를 호출하지 않는다.

정책 문구를 이 저장소의 판정 함수로 풀어 본 것이다. 실제 IAM이 같은 판정을 하는지는 이 시험으로 알 수 없다 ⬜.
"""
from __future__ import annotations

import json

import boto3
import pytest
from botocore.stub import Stubber

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.boto3_usage import AwsUsageReader
from server_guard.detectors import BACKUP_TAG
from test_cfn_org_setup_template import _doc, gen, resolved, template  # noqa: F401 — fixture
from test_org_deploy_role import OWNER, REGION, SESSION, TAGS, _policy, allowed

SNAPSHOT = f"{REGION}::snapshot/snap-1"
VOLUME, INSTANCE = f"{REGION}:ACCOUNT:volume/vol-1", f"{REGION}:ACCOUNT:instance/i-1"
MINE = {**SESSION, **{f"aws:ResourceTag/{k}": v for k, v in TAGS.items()}}
STUDENT = {"aws:PrincipalTag/cpc-owner": OWNER, "aws:ResourceTag/cpc-owner": OWNER}
REMOVE_BACKUP = [("ec2:DeleteSnapshot", SNAPSHOT), ("ec2:LockSnapshot", SNAPSHOT), ("ec2:UnlockSnapshot", SNAPSHOT),
                 ("rds:DeleteDBSnapshot", "arn:aws:rds:ap-northeast-2:ACCOUNT:snapshot:db-1")]

RECYCLE_BIN_READS = ["ec2:ListVolumesInRecycleBin", "ec2:ListSnapshotsInRecycleBin"]


def _saved(gen, version):  # noqa: F811
    return json.loads((gen.POLICY_DIR / f"CFN템플릿-기관설정-{version}.json").read_text(encoding="utf-8"))


def _with_everything_allowed(doc):
    """기관이 다른 정책으로 모든 동작을 허용해도 막히는지 본다 — 명시적 Deny만 남는 상황."""
    return {"Statement": [*doc["Statement"], {"Sid": "OrgGrantsAll", "Effect": "Allow", "Action": "*", "Resource": "*"}]}


@pytest.mark.parametrize("action,resource", REMOVE_BACKUP)
def test_the_delete_role_cannot_remove_a_backup_even_when_every_tag_matches(gen, template, action, resource):  # noqa: F811
    role = _policy(template, "DeleteRole")
    for ctx in (MINE, {**MINE, "aws:ResourceTag/delete-lock": "x"}, SESSION, {}):
        assert not allowed(role, action, resource, ctx) and not allowed(_with_everything_allowed(role), action, resource, ctx)
    assert allowed(_policy(_saved(gen, "v06"), "DeleteRole"), "ec2:DeleteSnapshot", SNAPSHOT, MINE)         # v06에서는 됐다 — 이 시험이 바뀐 점을 본다
    assert allowed(role, "ec2:DeleteVolume", VOLUME, MINE)                                                   # 볼륨 삭제는 그대로다


def test_a_student_cannot_weaken_a_backup_lock(template):  # noqa: F811
    student = _with_everything_allowed(resolved(template)["student"])
    for action in ("ec2:LockSnapshot", "ec2:UnlockSnapshot"):
        assert not allowed(student, action, SNAPSHOT, STUDENT) and not allowed(student, action, SNAPSHOT, {})


def test_a_student_cannot_attach_a_volume_that_waits_for_deletion_but_can_attach_others(template):  # noqa: F811
    student = _with_everything_allowed(resolved(template)["student"])
    for value in ("cleanup-1", ""):                                                    # 태그가 있기만 하면 막는다 — 값은 보지 않는다
        assert not allowed(student, "ec2:AttachVolume", VOLUME, {**STUDENT, "aws:ResourceTag/delete-lock": value})
    assert allowed(student, "ec2:AttachVolume", VOLUME, STUDENT)
    assert allowed(student, "ec2:AttachVolume", INSTANCE, STUDENT)
    assert allowed(student, "ec2:DetachVolume", VOLUME, {**STUDENT, "aws:ResourceTag/delete-lock": "cleanup-1"})


def test_the_read_role_allows_the_call_that_reads_a_backup_lock(gen, template, monkeypatch):  # noqa: F811
    """잠금 상태를 읽는 코드가 실제로 부르는 동작을 모아 읽기 역할과 대조한다."""
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "testing")
    for key in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(key, "/nonexistent")
    called, session = [], boto3.Session(region_name="ap-northeast-2")
    session.events.register("before-parameter-build.*.*", lambda model, **_: called.append(f"{model.service_model.endpoint_prefix}:{model.name}"))
    cloud = Boto3Cloud("ap-northeast-2", session=session)
    with Stubber(cloud.ec2) as stub:                                                   # 준비한 응답만 돌려준다 — 네트워크로 나가지 않는다
        stub.add_response("describe_locked_snapshots", {"Snapshots": []}, {"SnapshotIds": ["snap-1"]})
        assert cloud.snapshot_lock("snap-1") is None
    assert called == ["ec2:DescribeLockedSnapshots"]
    assert allowed(_policy(template, "ReadRole"), called[0], "*", {}) and not allowed(_policy(_saved(gen, "v06"), "ReadRole"), called[0], "*", {})


def test_only_the_read_role_allows_the_calls_that_list_the_recycle_bin(gen, template, monkeypatch):  # noqa: F811
    """지운 디스크·스냅샷이 휴지통에 남은 동안의 요금을 읽는 코드가 실제로 부르는 동작을 모아 읽기 역할과 대조한다."""
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "testing")
    for key in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(key, "/nonexistent")
    called, session = [], boto3.Session(region_name="ap-northeast-2")
    session.events.register("before-parameter-build.*.*", lambda model, **_: called.append(f"{model.service_model.endpoint_prefix}:{model.name}"))
    ec2 = session.client("ec2")
    reader = AwsUsageReader(ec2, None, cloud_account_id="account-1", account_number="ACCOUNT", region="ap-northeast-2")
    with Stubber(ec2) as stub:                                                         # 준비한 응답만 돌려준다 — 네트워크로 나가지 않는다
        stub.add_response("list_volumes_in_recycle_bin", {"Volumes": []})
        stub.add_response("list_snapshots_in_recycle_bin", {"Snapshots": []})
        assert reader.recycle_bin() == []
    assert called == RECYCLE_BIN_READS
    for action in called:
        assert allowed(_policy(template, "ReadRole"), action, "*", {}) and not allowed(_policy(_saved(gen, "v06"), "ReadRole"), action, "*", {})
        for rid in ("DeleteRole", "TagRole", "DeployRole", "ServerRole"):
            assert not allowed(_policy(template, rid), action, "*", MINE), (rid, action)


def test_no_role_of_this_template_can_lock_a_backup(template):  # noqa: F811
    """잠그는 권한은 이 템플릿에 없다 — 백업 역할은 별도 선택 스택이 만든다. 이 템플릿만 올린 기관의 디스크 삭제는 계속 보류된다."""
    for rid in ("ReadRole", "DeleteRole", "TagRole", "DeployRole", "ServerRole"):
        assert not allowed(_policy(template, rid), "ec2:LockSnapshot", SNAPSHOT, MINE), rid


def _statements(doc, name):
    body = doc["Resources"][name]["Properties"]
    found = body["Policies"][0]["PolicyDocument"] if "Policies" in body else body["PolicyDocument"]
    params = {"TagPrefix": "cpc-", "ExternalId": "E" * 16, "BrokerPrincipalArn": "BROKER", "AWS::AccountId": "ACCOUNT"}
    return {s["Sid"]: s for s in _doc(found, params)["Statement"]}


def test_v07_differs_from_v06_only_in_backup_protection_and_recycle_bin_reads(gen):  # noqa: F811
    """v06은 기록으로 두고 고치지 않는다 — 아래에 적은 변경만 되돌리면 모든 역할·정책의 문장이 v06과 같아야 한다."""
    old, new = _saved(gen, "v06"), _saved(gen, "v07")
    same = ("TagRole", "DeployRole", "ServerRole")
    for rid in same:
        assert _statements(new, rid) == _statements(old, rid), rid
    for rid in ("ReadRole", "DeleteRole", *same):
        assert new["Resources"][rid]["Properties"]["AssumeRolePolicyDocument"] == old["Resources"][rid]["Properties"]["AssumeRolePolicyDocument"], rid
    assert (new["Parameters"].keys(), new["Conditions"], new["Resources"].keys()) == (old["Parameters"].keys(), old["Conditions"], old["Resources"].keys())
    assert {k: v["AllowedPattern"] for k, v in new["Parameters"].items() if "AllowedPattern" in v} == {
        k: v["AllowedPattern"] for k, v in old["Parameters"].items() if "AllowedPattern" in v}

    read = _statements(new, "ReadRole")
    for action in ("ec2:DescribeLockedSnapshots", *RECYCLE_BIN_READS):
        read["ReadInventoryWithoutResourceLevel"]["Action"].remove(action)
    assert read == _statements(old, "ReadRole")

    delete, before = _statements(new, "DeleteRole"), _statements(old, "DeleteRole")
    assert delete.pop("DenyRemovingBackupsOrTheirLock")["Action"] == [a for a, _ in REMOVE_BACKUP]
    before.pop("DeleteSnapshotsOnlyWhenEnvPlanAndOwnerMatch")
    for sid, st in before.items():                                                     # 조건 없는 Deny가 대신하므로 조건 있는 Deny의 목록에서만 빠졌다
        if st["Effect"] == "Deny" and "ec2:DeleteSnapshot" in st["Action"]:
            st["Action"].remove("ec2:DeleteSnapshot")
    assert delete == before

    student, before = _statements(new, "StudentPolicy"), _statements(old, "StudentPolicy")
    assert {student.pop("DenyChangingBackupLock")["Effect"], student.pop("DenyAttachingLockedVolume")["Effect"]} == {"Deny"}
    users = before.pop("DenyChangingOwnerTagOnIamUsers")                               # 크기 한도 때문에 조건이 같은 문장에 합쳤다(대상은 `user/*` → `*`)
    removing = before.pop("DenyRemovingOwnerTag")
    assert users["Condition"] == removing["Condition"] and removing["Resource"] == "*"
    before["DenyOwnerTagRemovalOrUserTagging"] = {**removing, "Sid": "DenyOwnerTagRemovalOrUserTagging", "Action": removing["Action"] + users["Action"]}
    for st in before.values():                                                         # 크기 한도 때문에 Deny 대상의 계정 번호 자리를 `*`로 줄였다 — Deny는 넓어지기만 한다
        if st["Effect"] == "Deny" and st["Resource"] != "*":
            st["Resource"] = [arn.replace(":ACCOUNT:", ":*:") for arn in st["Resource"]]
    assert student == before


BACKUP_TAG_WRITES = [("ec2:CreateSnapshot", SNAPSHOT), ("ec2:CreateTags", SNAPSHOT), ("ec2:DeleteTags", SNAPSHOT), ("tag:TagResources", "*")]


@pytest.mark.parametrize("action,resource", BACKUP_TAG_WRITES)
@pytest.mark.parametrize("key", [BACKUP_TAG, BACKUP_TAG.upper()])
def test_a_student_cannot_mark_a_snapshot_as_our_backup(gen, template, action, resource, key):  # noqa: F811
    """서비스는 이 태그로 자기가 만든 백업을 찾는다. 학생이 쓸 수 있으면 다른 스냅샷을 백업으로 내밀 수 있다."""
    own = [] if action == "ec2:DeleteTags" else ["cpc-owner"]                          # 소유 태그를 지우는 요청은 다른 규칙이 먼저 막는다
    ctx = {**STUDENT, "aws:RequestTag/cpc-owner": OWNER, "aws:TagKeys": [*own, key]}
    now, before = (_with_everything_allowed(resolved(doc)["student"]) for doc in (template, _saved(gen, "v07")))
    assert not allowed(now, action, resource, ctx) and allowed(before, action, resource, ctx)                  # v07에서는 됐다
    assert allowed(now, action, resource, {**ctx, "aws:TagKeys": [*own, "Name"]})                             # 다른 태그는 그대로 쓴다


def test_v08_differs_from_v07_only_in_the_backup_tag_the_student_cannot_write(gen, template):  # noqa: F811
    old = _saved(gen, "v07")
    new = json.loads(json.dumps(template, ensure_ascii=False).replace("org-setup-v08", "org-setup-v07"))
    student, before = _statements(new, "StudentPolicy"), _statements(old, "StudentPolicy")
    student["DenyWritingServiceOnlyTags"]["Condition"]["ForAnyValue:StringEqualsIgnoreCase"]["aws:TagKeys"].remove(BACKUP_TAG)
    assert student == before
    for doc in (new, old):
        doc["Resources"]["StudentPolicy"]["Properties"].pop("PolicyDocument")
        for key in ("Description", "Metadata"):                                       # 사람이 읽는 설명
            doc.pop(key, None)
    assert new == old
