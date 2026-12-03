"""도구 비교 시험용 IAM 정책·신뢰 정책·설정 스택(`IAM정책-비교시험-v01.json` 외, D-081 초안) 시험 — AWS를 호출하지 않는다.

이 시험이 보장하는 것: ① 정책이 허용하는 행동이 하네스 계획(`l2_compare.PLANS`)이 선언한 행동과 **정확히 같다**(넘치게 열어 두지도, 모자라 실행이 막히지도 않는다)
② 바꾸는 행동은 이름 접두어(`sgcmp`)나 태그(`purpose=tool-compare`)로 좁혀져 있고, 자원 `*`는 읽기뿐이다 ③ 템플릿이 정책 JSON·코드 상수와 어긋나지 않는다
④ cfn-lint 오류·경고가 없고 인라인 정책 크기 한도 안이다.
이 시험이 보장하지 못하는 것: AWS가 이 정책·스택을 **실제로 받아들이는지**와 조건 키가 의도대로 평가되는지(⬜) — 적용 전에 IAM 정책 시뮬레이터로 확인한다.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
from pathlib import Path

import pytest

from server_guard import l2_compare as lc
from server_guard.aws_session import APPROVED_COMPARE_ROLE_NAME

try:
    from cfnlint.api import lint_all
except ImportError:                                     # pragma: no cover
    lint_all = None

REPO = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO / "docs" / "02_technical-design" / "policies"
POLICY = json.loads((POLICY_DIR / "IAM정책-비교시험-v01.json").read_text(encoding="utf-8"))
TRUST = json.loads((POLICY_DIR / "IAM신뢰정책-비교시험-v01.json").read_text(encoding="utf-8"))

READ_PREFIXES = ("Describe", "List", "Get", "Search")
# 자원을 접두어·태그로 좁히지 못하는 허용(이유와 함께): 실행 중 AWS가 요구하는 부수 자원, 원본 볼륨 읽기 권한
EXEMPT_FROM_NARROWING = {
    "RunInstancesNeedsTheseOtherResources": "RunInstances는 이미지·서브넷·보안 그룹·네트워크 인터페이스에도 권한을 요구한다(태그 조건을 걸 수 없는 자원)",
    "CreateUntaggedSnapshotsOfThoseVolumes": "CloudFormation의 Snapshot 삭제 정책이 만드는 스냅샷에는 우리 태그가 없다 — 원본 볼륨(ParentVolume)이 이 계정의 볼륨이고, 원본 볼륨 권한 문장이 태그로 좁힌다",
    "BackupAndRestoreJobsAndRecoveryPoints": "복구 지점·복원 대상은 AWS Backup이 이름을 정해 접두어로 좁힐 수 없다(금고는 접두어로 좁혔다)",
    "ResourceExplorerIndexAndViewOfThisComparison": "인덱스·보기는 AWS가 ID를 만들어 접두어로 좁힐 수 없다(이 계정·리전으로만 좁혔다)",
    "ReadPublicAmiParameter": "공개 AMI 파라미터 읽기(경로로 좁혔다)",
    "CloudWatchMayCreateItsOwnServiceLinkedRoleForAlarmActions": "알람의 EC2 중지 동작이 쓰는 AWS 서비스 연결 역할 하나(경로·서비스 이름으로 좁혔다)",
    "BackupVaultCreationNeedsStorageMountPermission": "금고를 만들 때 AWS가 요구하는 행동으로 자원 종류가 없다(자원 `*`만 가능) — 리전 조건으로만 좁혔다. 실제 AWS 첫 실행에서 `CreateBackupVault`가 이 권한 없이 거부됐다",
    "BackupVaultEncryptionKeyUseOnlyThroughBackup": "금고 암호화 키는 AWS가 정한다(기본 `aws/backup`, ID를 미리 모른다) — 이 계정·리전의 키로, 그리고 AWS Backup을 거치는 요청으로만 좁혔다",
}


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("build_cfn_compare_template", REPO / "code" / "server_guard" / "scripts" / "build_cfn_compare_template.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _actions(stmt) -> list[str]:
    a = stmt.get("Action", [])
    return [a] if isinstance(a, str) else list(a)


def _allows():
    return [s for s in POLICY["Statement"] if s["Effect"] == "Allow"]


def _denies():
    return [s for s in POLICY["Statement"] if s["Effect"] == "Deny"]


def _resources(stmt) -> list[str]:
    r = stmt.get("Resource", [])
    return [r] if isinstance(r, str) else list(r)


# ---- ① 정책 ↔ 계획
def test_the_policy_allows_exactly_the_actions_the_plans_declare():
    allowed = {a for s in _allows() for a in _actions(s)}
    declared = lc.required_actions(lc.STEPS)
    assert allowed - declared == set(), f"계획에 없는 행동을 허용한다(넘치게 열었다): {sorted(allowed - declared)}"
    assert declared - allowed == set(), f"계획의 행동을 정책이 허용하지 않는다(실행이 막힌다): {sorted(declared - allowed)}"


def test_no_allowed_action_is_denied_by_the_policys_own_deny_statements():
    allowed = {a for s in _allows() for a in _actions(s)}
    for stmt in _denies():
        denied = set(_actions(stmt))
        clash = {a for a in allowed if a in denied or any(d.endswith("*") and a.startswith(d[:-1]) for d in denied)}
        assert not clash, (stmt["Sid"], sorted(clash))


def test_the_only_iam_actions_are_the_service_linked_role_for_explorer_and_passing_the_backup_role():
    iam = {a for s in _allows() for a in _actions(s) if a.startswith("iam:")}
    assert iam == {"iam:CreateServiceLinkedRole", "iam:PassRole"}


# ---- ② 좁힘
def test_resource_star_is_only_ever_used_for_read_only_actions():
    star_ok = {"BackupVaultCreationNeedsStorageMountPermission"}                 # 자원 종류가 없는 행동 하나(위 면제 사유) — 리전 조건이 있어야 한다
    for s in _allows():
        if "*" in _resources(s):
            if s["Sid"] in star_ok:
                assert _actions(s) == ["backup-storage:MountCapsule"] and s["Condition"]["StringEquals"]["aws:RequestedRegion"] == "ap-southeast-2"
                continue
            assert all(a.split(":", 1)[1].startswith(READ_PREFIXES) for a in _actions(s)), (s["Sid"], _actions(s))


def test_backup_vault_creation_has_the_storage_and_kms_permissions_real_aws_demanded():
    """실제 AWS 첫 시도에서 `CreateBackupVault`가 「backup-storage와 KMS 권한이 필요하다」며 거부됐다(실행 57f6df97)."""
    allowed = {a for s in _allows() for a in _actions(s)}
    assert {"backup-storage:MountCapsule", "kms:CreateGrant", "kms:GenerateDataKey", "kms:Decrypt", "kms:RetireGrant", "kms:DescribeKey"} <= allowed
    kms = next(s for s in _allows() if "kms:Decrypt" in _actions(s))
    assert kms["Condition"]["StringEquals"]["kms:ViaService"] == "backup.ap-southeast-2.amazonaws.com"   # AWS Backup을 거칠 때만 키를 쓴다
    assert _resources(kms) == ["arn:aws:kms:ap-southeast-2:<ACCT>:key/*"]                                 # 이 계정·리전의 키만
    assert not any(a in _actions(kms) for a in ("kms:Encrypt", "kms:ScheduleKeyDeletion", "kms:DisableKey", "kms:PutKeyPolicy", "kms:CreateKey"))


def test_every_mutating_allow_is_narrowed_by_name_prefix_or_tag_or_has_a_documented_reason():
    bad = []
    for s in _allows():
        acts = _actions(s)
        if all(a.split(":", 1)[1].startswith(READ_PREFIXES) for a in acts):
            continue
        cond = json.dumps(s.get("Condition", {}))
        narrowed = ("RequestTag/purpose" in cond or "ResourceTag/purpose" in cond or any("sgcmp-" in r or "sgcmp" in r for r in _resources(s))
                    or s["Sid"] in EXEMPT_FROM_NARROWING or any("role/sg-compare-backup" in r or "aws-service-role/resource-explorer" in r for r in _resources(s)))
        if not narrowed:
            bad.append(s["Sid"])
    assert bad == [], f"접두어·태그로 좁히지 않은 변경 허용: {bad}"


def test_the_exemptions_name_real_statements_only():
    sids = {s["Sid"] for s in _allows()}
    assert set(EXEMPT_FROM_NARROWING) <= sids


def test_the_tag_and_prefix_in_the_policy_are_the_ones_the_harness_uses():
    text = json.dumps(POLICY)
    assert lc.PURPOSE_TAG[1] in text and f"aws:RequestTag/{lc.PURPOSE_TAG[0]}" in text and f"{lc.NAME_PREFIX}-" in text
    assert f"aws:RequestTag/{lc.RUN_TAG_KEY}" in text
    assert all("ap-southeast-2" in json.dumps(s) for s in _allows() if "Condition" in s and "RequestedRegion" in json.dumps(s["Condition"]))
    assert "ec2:InstanceType" in text and '"t3.micro"' in text                    # 서버는 t3.micro만


def test_the_policy_has_a_region_deny_and_a_destructive_deny():
    sids = {s["Sid"] for s in _denies()}
    assert {"DenyEverythingOutsideTheApprovedRegionExceptGlobalServices", "DenyDestructiveCalls"} <= sids


# ---- ③ 신뢰 정책·상수
def test_the_trust_policy_lets_only_the_tester_in_and_only_with_mfa():
    assert len(TRUST["Statement"]) == 1
    st = TRUST["Statement"][0]
    assert st["Principal"] == {"AWS": "arn:aws:iam::<ACCT>:user/sg-tester"} and st["Action"] == "sts:AssumeRole"
    assert st["Condition"]["Bool"]["aws:MultiFactorAuthPresent"] == "true" and st["Condition"]["NumericLessThan"]["aws:MultiFactorAuthAge"] == "3600"


def test_the_role_names_in_code_policy_and_template_agree(gen):
    assert gen.ROLE_NAME == APPROVED_COMPARE_ROLE_NAME == "sg-compare-test"
    pass_role = next(s for s in _allows() if "iam:PassRole" in _actions(s))
    assert _resources(pass_role) == [f"arn:aws:iam::<ACCT>:role/{gen.BACKUP_ROLE_NAME}"]
    assert pass_role["Condition"]["StringEquals"]["iam:PassedToService"] == "backup.amazonaws.com"


# ---- ③ 템플릿
def test_the_checked_in_template_equals_what_the_generator_builds(gen):
    assert gen.OUT_FILE.read_text(encoding="utf-8") == gen.render()
    assert gen.main(["--check"]) == 0


def test_the_template_contains_no_placeholder_no_account_number_and_no_extra_resources(gen):
    text = gen.OUT_FILE.read_text(encoding="utf-8")
    assert "<ACCT>" not in text and not re.search(r"(?<!\d)\d{12}(?!\d)", text)
    tpl = json.loads(text)
    assert {k: v["Type"] for k, v in tpl["Resources"].items()} == {
        "CompareRole": "AWS::IAM::Role", "BackupServiceRole": "AWS::IAM::Role", "TesterMayAssumeCompareRole": "AWS::IAM::ManagedPolicy"}
    role = tpl["Resources"]["CompareRole"]["Properties"]
    assert role["RoleName"] == "sg-compare-test" and role["MaxSessionDuration"] == 3600 and len(role["Policies"]) == 1 and "ManagedPolicyArns" not in role
    assert tpl["Resources"]["BackupServiceRole"]["Properties"]["ManagedPolicyArns"] == gen.BACKUP_MANAGED
    assert tpl["Resources"]["TesterMayAssumeCompareRole"]["Properties"]["Users"] == ["sg-tester"]            # 인라인(AWS::IAM::Policy)로 덮어쓰지 않는다


def test_the_account_placeholder_becomes_a_template_variable_not_a_literal(gen):
    tpl = json.loads(gen.OUT_FILE.read_text(encoding="utf-8"))
    doc = tpl["Resources"]["CompareRole"]["Properties"]["Policies"][0]["PolicyDocument"]
    flat = json.dumps(doc)
    assert "${AWS::AccountId}" in flat and "Fn::Sub" in flat


# ---- ④ cfn-lint·크기
def _need_lint():
    if lint_all is None:
        pytest.fail("cfn-lint가 필요하다(requirements.txt에 고정된 의존성) — `pip install -r code/server_guard/requirements.txt`")


def _problems(body: str):
    return [m for m in lint_all(body) if not m.rule.id.startswith("I")]


def test_cfn_lint_finds_no_errors_or_warnings_in_the_template(gen):
    _need_lint()
    found = [(m.rule.id, m.linenumber, m.message[:90]) for m in _problems(gen.OUT_FILE.read_text(encoding="utf-8"))]
    assert found == [], found


def test_cfn_lint_really_flags_what_aws_would_refuse(gen):
    _need_lint()
    bad = json.loads(gen.OUT_FILE.read_text(encoding="utf-8"))
    bad = copy.deepcopy(bad)
    bad["Resources"]["CompareRole"]["Properties"]["Description"] = "비교 역할"
    bad["Resources"]["CompareRole"]["Properties"]["Bogus"] = 1
    ids = {m.rule.id for m in _problems(json.dumps(bad, ensure_ascii=False))}
    assert ids, "cfn-lint가 아무것도 못 잡는다 — 위 시험이 의미가 없다"


def test_the_inline_policy_fits_the_cloudformation_inline_size_limit():
    compact = re.sub(r"\s+", "", json.dumps(POLICY, ensure_ascii=False))
    assert len(compact) <= 10_240, len(compact)                                  # 역할 인라인 정책 한도(공백 제외)


# ---- 실제 AWS 첫 실행이 드러낸 결함의 회귀 시험(2026-12-03(목) 실행 4feb4b23) ----
REQUEST_TAG_ONLY_ACTIONS = ("Create", "Run", "Put", "Tag", "Start")        # 요청에 태그를 싣는 동작(태그 요청 조건을 걸 수 있는 동작)


def test_request_tag_conditions_are_only_on_actions_that_carry_tags_in_the_request():
    """`aws:RequestTag/…` 조건은 **요청에 태그가 실리는** 만들기 동작에만 걸 수 있다. 삭제·중지·종료 요청에는 태그가 없어 항상 거부된다
    (실제 AWS: `cloudformation:DeleteStack`에 걸어 두었다가 정리가 AccessDenied로 실패했다)."""
    bad = []
    for s in _allows():
        if "RequestTag/" in json.dumps(s.get("Condition", {})):
            for a in _actions(s):
                verb = a.split(":", 1)[1]
                if not verb.startswith(REQUEST_TAG_ONLY_ACTIONS):
                    bad.append((s["Sid"], a))
    assert bad == [], bad


def test_deleting_a_comparison_stack_is_allowed_by_name_prefix_without_a_tag_condition():
    stmt = next(s for s in _allows() if "cloudformation:DeleteStack" in _actions(s))
    assert "Condition" not in stmt and all("stack/sgcmp-*/*" in r for r in _resources(stmt))


def test_cloudformation_may_add_its_own_system_tags_when_it_creates_a_tagged_volume():
    """CloudFormation은 자원에 `aws:cloudformation:*` 시스템 태그를 붙인다. 태그 키를 두 개로만 제한하면 스택이 만든 볼륨의 태그 부여가 거부돼 스택 생성이 실패한다."""
    stmt = next(s for s in _allows() if s["Sid"] == "TagOnlyAtCreationWithTheRunTagsAndCloudFormationSystemTags")
    keys = next(v for k, v in stmt["Condition"].items() if k.startswith("ForAllValues:")).get("aws:TagKeys")
    assert "purpose" in keys and "compare-run-id" in keys and "aws:cloudformation:*" in keys
    assert next(k for k in stmt["Condition"] if k.startswith("ForAllValues:")) == "ForAllValues:StringLike"      # 와일드카드를 쓰려면 StringLike여야 한다


# ---- 실제 AWS 둘째 실행이 드러낸 결함의 회귀 시험(2026-12-03(목) 실행 7955008b: CreateSnapshot UnauthorizedOperation) ----
ACCOUNTLESS_EC2 = ("snapshot", "image")                              # 계정 번호가 ARN에 들어가지 않는 EC2 자원 유형
ACCOUNTFUL_EC2 = ("volume", "instance", "subnet", "security-group", "network-interface")


def _ec2_arns():
    return [(s["Sid"], r) for s in _allows() for r in _resources(s) if r.startswith("arn:aws:ec2:")]


def test_ec2_snapshot_and_image_arns_have_no_account_but_volume_and_instance_arns_do():
    """EBS 스냅샷·AMI의 ARN은 `arn:aws:ec2:리전::snapshot/…`처럼 계정 칸이 **비어 있다**. 계정 번호를 넣으면 어떤 자원과도 일치하지 않아 항상 거부된다."""
    bad = []
    for sid, arn in _ec2_arns():
        parts = arn.split(":", 5)                                      # arn : aws : ec2 : region : account : resource
        rtype = parts[5].split("/", 1)[0]
        if rtype in ACCOUNTLESS_EC2 and parts[4] != "":
            bad.append((sid, arn, "계정 칸이 비어 있어야 한다"))
        if rtype in ACCOUNTFUL_EC2 and parts[4] != "<ACCT>":
            bad.append((sid, arn, "계정 칸이 <ACCT>여야 한다"))
    assert bad == [], bad


def test_the_policy_lets_our_own_restore_check_create_and_delete_its_tagged_volume():
    """우리 복원 검사(`Boto3Cloud.start_restore_check`)는 `env=test`·`purpose=restore-check` 태그의 볼륨을 만들고 지운다. 정책이 그 태그를 허용하지 않으면
    비교 시험의 「우리 쪽」 측정이 AccessDenied로 실패하고 볼륨이 남는다."""
    create = [s for s in _allows() if "ec2:CreateVolume" in _actions(s) and "restore-check" in json.dumps(s.get("Condition", {}))]
    assert create, "restore-check 태그의 CreateVolume을 허용하는 문장이 없다"
    delete = next(s for s in _allows() if "ec2:DeleteVolume" in _actions(s))
    assert "restore-check" in json.dumps(delete["Condition"])
    tag = next(s for s in _allows() if "ec2:CreateTags" in _actions(s))
    keys = next(v for k, v in tag["Condition"].items() if k.startswith("ForAllValues:"))["aws:TagKeys"]
    assert "env" in keys                                                 # 복원 검사가 붙이는 env 태그


def test_creating_a_volume_from_a_snapshot_is_allowed_on_the_snapshot_resource_by_the_snapshots_own_tag():
    """실제 AWS 일곱째 실행(09666828): 스냅샷에서 볼륨을 만드는 `CreateVolume`이 **스냅샷 자원**에서 거부됐다. 만드는 쪽 태그 조건(`aws:RequestTag/*`)은 새로 만들어지는 볼륨에만
    걸리고, 원본으로 읽히는 스냅샷 자원에는 걸리지 않는다(스냅샷 자원 항목을 태그 요청 조건 문장에 넣어 둬도 일치하지 않았다). 원본 스냅샷은 **그 스냅샷의 태그**로 좁힌다."""
    src = next(s for s in _allows() if s["Sid"] == "CreateVolumesOnlyFromSnapshotsTaggedForThisComparison")
    assert _actions(src) == ["ec2:CreateVolume"] and _resources(src) == ["arn:aws:ec2:ap-southeast-2::snapshot/*"]
    assert src["Condition"]["StringEquals"]["aws:ResourceTag/purpose"] == "tool-compare"        # 우리 스냅샷에서만 만든다
    assert "RequestTag" not in json.dumps(src["Condition"])                                        # 이 자원에는 요청 태그 키가 없다
    for s in _allows():                                                                            # 요청 태그로 거는 CreateVolume 문장은 스냅샷 자원을 쓰지 않는다(일치하지 않는다)
        if "ec2:CreateVolume" in _actions(s) and "RequestTag" in json.dumps(s.get("Condition", {})) and s["Sid"] != "CreateTaggedVolumesAndSnapshotsOnly":
            assert not any("::snapshot/" in r for r in _resources(s)), s["Sid"]
    backup = next(s for s in _allows() if s["Sid"] == "BackupAndRestoreJobsAndRecoveryPoints")
    assert "arn:aws:ec2:ap-southeast-2::snapshot/*" in _resources(backup)       # EBS 복구 지점의 ARN은 스냅샷 ARN이다


def test_running_the_server_is_allowed_on_the_instance_and_on_its_root_volume_separately():
    """`ec2:InstanceType` 키는 **인스턴스 자원에만** 있다. 한 문장에 인스턴스와 볼륨을 같이 넣고 서버 크기 조건을 걸면 볼륨 쪽이 일치하지 않아 `RunInstances`가 거부된다
    (스냅샷 원본 `CreateVolume`과 같은 부류 — 실행 전에 코드로 점검해 고쳤고, 실제 AWS 확인은 ⬜)."""
    sized = [s for s in _allows() if "ec2:RunInstances" in _actions(s) and "ec2:InstanceType" in json.dumps(s.get("Condition", {}))]
    assert sized and all(":instance/" in r for s in sized for r in _resources(s))
    vol = next(s for s in _allows() if s["Sid"] == "RunOneSmallTaggedServerItsRootVolume")
    assert _resources(vol) == ["arn:aws:ec2:ap-southeast-2:<ACCT>:volume/*"]
    assert vol["Condition"]["StringEquals"]["aws:RequestTag/purpose"] == "tool-compare" and "ec2:InstanceType" not in json.dumps(vol)


def test_the_alarm_may_only_create_the_cloudwatch_service_linked_role():
    slr = next(s for s in _allows() if s["Sid"] == "CloudWatchMayCreateItsOwnServiceLinkedRoleForAlarmActions")
    assert _actions(slr) == ["iam:CreateServiceLinkedRole"] and slr["Condition"]["StringEquals"]["iam:AWSServiceName"] == "events.amazonaws.com"
    assert _resources(slr) == ["arn:aws:iam::<ACCT>:role/aws-service-role/events.amazonaws.com/AWSServiceRoleForCloudWatchEvents"]


# ---- 실제 AWS 셋째 실행이 드러낸 결함(실행 a1dadd77: 스택 삭제가 DELETE_FAILED로 멈춘 정황) ----
def test_cloudformations_snapshot_on_delete_is_allowed_but_only_from_our_tagged_volumes():
    """`DeletionPolicy: Snapshot`은 삭제 때 CloudFormation이 스냅샷을 만든다. 이 요청에는 우리 태그가 없어 「태그 요청 조건」 문장으로는 허용되지 않는다 —
    원본 볼륨이 우리 태그를 가질 때만 허용하는 두 문장(원본 볼륨 권한 + 스냅샷 자원 권한)이 짝으로 있어야 한다."""
    src = next(s for s in _allows() if s["Sid"] == "CreateSnapshotOnlyFromVolumesTaggedForThisComparison")
    assert "ec2:CreateSnapshot" in _actions(src) and "ResourceTag/purpose" in json.dumps(src["Condition"])
    assert all(":volume/" in r for r in _resources(src))
    snap = next(s for s in _allows() if s["Sid"] == "CreateUntaggedSnapshotsOfThoseVolumes")
    assert "ec2:CreateSnapshot" in _actions(snap) and _resources(snap) == ["arn:aws:ec2:ap-southeast-2::snapshot/*"]
    assert "ec2:ParentVolume" in json.dumps(snap["Condition"]) and "<ACCT>" in json.dumps(snap["Condition"])


# ---- 팀(공유) 계정용 템플릿: 남의 것을 지울 수 있는 권한은 열지 않는다
def _team_statements(gen):
    props = gen.build("team")["Resources"]["CompareRole"]["Properties"]
    return props["Policies"][0]["PolicyDocument"]["Statement"]


def test_the_team_template_cannot_create_or_delete_a_resource_explorer_index_or_others_views(gen):
    stmts = _team_statements(gen)
    allowed = {a for s in stmts if s["Effect"] == "Allow" for a in _actions(s)}
    assert not {"resource-explorer-2:CreateIndex", "resource-explorer-2:DeleteIndex"} & allowed
    assert not any("AWSServiceRoleForResourceExplorer" in json.dumps(s) for s in stmts)
    views = [s for s in stmts if "resource-explorer-2:DeleteView" in _actions(s)]
    assert views and all(":view/sgcmp-" in json.dumps(s["Resource"]) and ":index/" not in json.dumps(s["Resource"]) for s in views)


def test_the_team_template_deletes_only_recovery_points_tagged_for_this_comparison(gen):
    stmts = [s for s in _team_statements(gen) if s["Effect"] == "Allow" and "backup:DeleteRecoveryPoint" in _actions(s)]
    assert stmts and all(s["Condition"]["StringEquals"]["aws:ResourceTag/purpose"] == "tool-compare" for s in stmts)


def test_the_team_template_differs_from_the_personal_one_only_by_removing_or_narrowing(gen):
    mine = {a for s in _team_statements(gen) if s["Effect"] == "Allow" for a in _actions(s)}
    base = {a for s in _allows() for a in _actions(s)}
    assert base - mine == {"resource-explorer-2:CreateIndex", "resource-explorer-2:DeleteIndex"} and mine <= base | {"iam:CreateServiceLinkedRole"}
    assert gen.build()["Resources"].keys() == gen.build("team")["Resources"].keys()
    assert [s for s in _team_statements(gen) if s["Effect"] == "Deny"] == [s for s in gen.build()["Resources"]["CompareRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"] if s["Effect"] == "Deny"]


def test_the_checked_in_team_template_equals_what_the_generator_builds(gen):
    assert gen.OUT_FILE_TEAM.read_text(encoding="utf-8") == gen.render("team")
    assert gen.main(["--check"]) == 0


def test_cfn_lint_finds_no_errors_or_warnings_in_the_team_template(gen):
    _need_lint()
    found = [(m.rule.id, m.linenumber, m.message[:90]) for m in _problems(gen.OUT_FILE_TEAM.read_text(encoding="utf-8"))]
    assert found == [], found


def test_the_team_role_can_search_only_this_comparisons_views(gen):
    searching = [s for s in _team_statements(gen) if s["Effect"] == "Allow" and "resource-explorer-2:Search" in _actions(s)]
    assert searching and all(":view/sgcmp-" in json.dumps(r) and ":index/" not in json.dumps(r) for s in searching for r in _resources(s))   # 템플릿의 ARN은 Fn::Sub 객체다
    assert not any("resource-explorer-2:Search" in _actions(s) and _resources(s) == ["*"] for s in _team_statements(gen) if s["Effect"] == "Allow")


def test_the_team_template_says_it_needs_the_d086_approval(gen):
    meta = json.dumps(gen.build("team")["Metadata"], ensure_ascii=False)
    assert "D-086" in meta and "D-081)으로 승인한 뒤에만" not in meta


def test_the_readme_tells_team_accounts_to_use_the_team_template():
    row = next(l for l in (REPO / "code" / "server_guard" / "README.md").read_text(encoding="utf-8").splitlines() if l.startswith("| `l2_compare.py`"))
    assert "CFN템플릿-비교시험-팀-v01.json" in row and "팀 계정에 개인용 템플릿을 쓰지 않는다" in row
