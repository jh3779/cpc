"""기관 설정 템플릿의 선택 항목(v04부터) — 배포 역할과 서버용 역할 — 시험. AWS를 호출하지 않는다.

지키는 것:
- 기본은 꺼짐이다. 끄면 배포용 자원·출력이 하나도 만들어지지 않는다.
- 배포 역할은 이번 계획·이 학생의 태그를 붙인 소형 서버만 만든다. 지우기, 서버 안 명령 실행, 인바운드 열기, IAM 자원 만들기는 못 한다.
- 배포 역할이 만드는 것에는 만료일이 붙고, 승인 없이 AWS가 지우는 방식(스팟, 꺼짐=삭제)으로 만들지 않는다. 뒤의 것은 IAM이 막지 못해 코드 쪽을 시험한다.
- 배포 역할이 만든 자원은 **삭제 역할이 그대로 지울 수 있다**(태그가 모자라 남겨지는 자원이 생기지 않는다).
- 서버용 역할은 EC2만 맡고 SSM 등록에 필요한 동작 다섯만 가진다.

문구 비교 대신 IAM 조건을 계산하는 작은 평가기로 「되는 요청」과 「막혀야 하는 요청」을 판정한다. 이 평가기는 문서에 적힌 규칙을 옮긴 것이고
AWS가 실제로 그렇게 평가하는지는 확인하지 못한다 ⬜(DEC-006).
"""
from __future__ import annotations

import ast
import copy
import json
import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from server_guard import l2_org_check, org_aws
from test_cfn_org_setup_template import PARAMS, _acts, _doc, _l, gen, template  # noqa: F401

DEPLOY_RESOURCES = {"DeployRole": "AWS::IAM::Role", "ServerRole": "AWS::IAM::Role", "ServerInstanceProfile": "AWS::IAM::InstanceProfile"}
PLAN, OWNER = "plan-web-202612271200-ab12", "student-0001"
REGION = "arn:aws:ec2:ap-northeast-2"
SESSION = {"aws:PrincipalTag/provision-id": PLAN, "aws:PrincipalTag/cpc-owner": OWNER}
TAGS = {"env": "test", "responsible": "team-a", "purpose": "demo", "expires": "2027-01-03", "created-by": "agent",
        "provision-id": PLAN, "provision-spec": "s1", "cpc-owner": OWNER}
SERVER_ACTIONS = {"ssm:UpdateInstanceInformation", "ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel",
                  "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"}


# ---------- IAM 조건 평가기(이 템플릿이 쓰는 연산자만) ----------
def _value(ctx, key):
    return next((v for k, v in ctx.items() if k.lower() == key.lower()), None)


def _fill(text, ctx):
    """정책 변수를 채운다. 값이 없으면 None — 어떤 값과도 같지 않다."""
    missing = False

    def one(m):
        nonlocal missing
        got = _value(ctx, m[1])
        missing |= got is None
        return str(got)
    out = re.sub(r"\$\{(aws:[^}]+)\}", one, text)
    return None if missing else out


def _condition(op, key, wanted, ctx):
    got = _value(ctx, key)
    want = [_fill(str(w), ctx) for w in _l(wanted)]
    if op == "Null":
        return (got is None) == (want == ["true"])
    if op == "StringEquals":
        return got is not None and got in want
    if op == "StringNotEquals":
        return got is None or got not in want
    if op == "StringLike":
        return got is not None and any(fnmatchcase(got, w) for w in want if w is not None)
    if op == "NumericLessThanEquals":
        return got is not None and float(got) <= float(want[0])
    if op == "NumericGreaterThanEquals":
        return got is not None and float(got) >= float(want[0])
    if op == "Bool":
        return got is not None and str(got).lower() == want[0]
    if op == "ForAllValues:StringEquals":
        return all(g in want for g in got or [])
    if op == "ForAnyValue:StringEqualsIgnoreCase":
        return any(g.lower() in [w.lower() for w in want] for g in got or [])
    raise AssertionError(f"평가기가 모르는 연산자: {op}")


def _hits(st, action, resource, ctx):
    return (any(fnmatchcase(action.lower(), a.lower()) for a in _acts(st))
            and any(fnmatchcase(resource, r) for r in _l(st["Resource"]))
            and all(_condition(op, k, v, ctx) for op, kv in st.get("Condition", {}).items() for k, v in kv.items()))


def allowed(doc, action, resource, ctx):
    hit = [st["Effect"] for st in doc["Statement"] if _hits(st, action, resource, ctx)]
    return "Allow" in hit and "Deny" not in hit


def _tagged(prefix, tags):
    return {f"aws:{prefix}/{k}": v for k, v in tags.items()}


def _launch(*, tags=TAGS, volume_tags=None, group_tags=TAGS, session=SESSION, instance_type="t3.micro", imds="required", disk=8,
            image_owner="amazon", role="cpc-server", market="on-demand"):
    """서버 한 대를 만드는 요청이 평가하는 (동작, 자원, 문맥) 전부 — 하나라도 거부되면 만들어지지 않는다."""
    volume_tags = tags if volume_tags is None else volume_tags

    def request(t):
        return {**session, **_tagged("RequestTag", t), **({"aws:TagKeys": list(t)} if t else {})}
    calls = [
        ("ec2:RunInstances", f"{REGION}:ACCOUNT:instance/*", {**request(tags), "ec2:InstanceType": instance_type, "ec2:MetadataHttpTokens": imds,
                                                                  **({"ec2:InstanceMarketType": market} if market else {})}),
        ("ec2:RunInstances", f"{REGION}:ACCOUNT:volume/*", {**request(volume_tags), "ec2:VolumeSize": disk}),
        ("ec2:RunInstances", f"{REGION}:ACCOUNT:security-group/sg-1", {**session, **_tagged("ResourceTag", group_tags)}),
        ("ec2:RunInstances", f"{REGION}:ACCOUNT:subnet/subnet-1", dict(session)),
        ("ec2:RunInstances", f"{REGION}:ACCOUNT:network-interface/*", dict(session)),
        ("ec2:RunInstances", f"{REGION}::image/ami-1", {**session, "ec2:Owner": image_owner}),
        ("iam:PassRole", f"arn:aws:iam::ACCOUNT:role/{role}", {**session, "iam:PassedToService": "ec2.amazonaws.com"}),
    ]
    for kind, t in (("instance", tags), ("volume", volume_tags)):
        if t:
            calls.append(("ec2:CreateTags", f"{REGION}:ACCOUNT:{kind}/*", {**request(t), "ec2:CreateAction": "RunInstances"}))
    return calls


def _group(*, tags=TAGS, session=SESSION):
    request = {**session, **_tagged("RequestTag", tags), **({"aws:TagKeys": list(tags)} if tags else {})}
    calls = [("ec2:CreateSecurityGroup", f"{REGION}:ACCOUNT:security-group/*", request),
             ("ec2:CreateSecurityGroup", f"{REGION}:ACCOUNT:vpc/vpc-1", dict(session))]
    if tags:
        calls.append(("ec2:CreateTags", f"{REGION}:ACCOUNT:security-group/*", {**request, "ec2:CreateAction": "CreateSecurityGroup"}))
    return calls


def refused(doc, calls):
    return [(a, r) for a, r, ctx in calls if not allowed(doc, a, r, ctx)]


def _policy(template, rid, params=PARAMS):
    (policy,) = template["Resources"][rid]["Properties"]["Policies"]
    return _doc(policy["PolicyDocument"], params)


@pytest.fixture(scope="module")
def deploy(template):  # noqa: F811
    return _policy(template, "DeployRole")


# ---------- 선택 항목(기본 꺼짐) ----------
def test_the_deploy_part_is_off_unless_the_administrator_turns_it_on(template):  # noqa: F811
    param = template["Parameters"]["EnableDeploy"]
    assert (param["Type"], param["Default"], param["AllowedValues"]) == ("String", "false", ["false", "true"])
    assert template["Conditions"] == {"DeployEnabled": {"Fn::Equals": [{"Ref": "EnableDeploy"}, "true"]}}
    conditional = {rid: r["Type"] for rid, r in template["Resources"].items() if r.get("Condition") == "DeployEnabled"}
    assert conditional == DEPLOY_RESOURCES
    assert {k for k, o in template["Outputs"].items() if o.get("Condition") == "DeployEnabled"} == {"DeployRoleArn"}


def test_nothing_that_is_always_created_depends_on_the_deploy_part(template):  # noqa: F811
    """껐을 때 없는 자원을 늘 만드는 쪽이 `Ref`·`GetAtt`로 가리키면 스택이 만들어지지 않는다."""
    always = {k: v for part in ("Resources", "Outputs") for k, v in template[part].items() if "Condition" not in v}
    text = json.dumps(always, ensure_ascii=False)
    assert not [rid for rid in DEPLOY_RESOURCES if f'"{rid}"' in text]


# ---------- 배포 역할: 되는 요청 ----------
def test_a_normal_launch_is_allowed(deploy):
    assert refused(deploy, _group()) == []
    assert refused(deploy, _launch()) == []
    for action in ("ec2:RevokeSecurityGroupEgress", "ec2:AuthorizeSecurityGroupEgress"):
        assert allowed(deploy, action, f"{REGION}:ACCOUNT:security-group/sg-1", {**SESSION, **_tagged("ResourceTag", TAGS)})
    assert allowed(deploy, "ssm:GetParameter", "arn:aws:ssm:ap-northeast-2::parameter/aws/service/ami-amazon-linux-latest/al2023", dict(SESSION))


def test_a_launch_that_does_not_name_a_market_type_is_allowed(deploy):
    """값이 요청에 실리지 않을 때 정상 배포가 막히지 않는다(AWS가 늘 싣는지는 확인하지 못했다 ⬜)."""
    assert refused(deploy, _launch(market=None)) == []


def test_everything_the_deploy_role_creates_can_be_deleted_by_the_delete_role(template, deploy):  # noqa: F811
    """허용되는 최소 태그만 붙인 자원도 삭제 역할의 조건을 만족해야 한다 — 만들 수는 있는데 지울 수 없는 자원이 없다."""
    least = {k: TAGS[k] for k in ("env", "created-by", "provision-id", "cpc-owner", "expires")}
    assert refused(deploy, _launch(tags=least)) == refused(deploy, _group(tags=least)) == []
    for dropped in least:
        fewer = {k: v for k, v in least.items() if k != dropped}
        assert refused(deploy, _launch(tags=fewer)) and refused(deploy, _group(tags=fewer)), dropped
    delete = _policy(template, "DeleteRole")
    for action, kind in (("ec2:TerminateInstances", "instance/i-1"), ("ec2:DeleteVolume", "volume/vol-1"), ("ec2:DeleteSecurityGroup", "security-group/sg-1")):
        assert allowed(delete, action, f"{REGION}:ACCOUNT:{kind}", {**SESSION, **_tagged("ResourceTag", least)}), action


# ---------- 배포 역할: 막혀야 하는 요청 ----------
@pytest.mark.parametrize("label, over", [
    ("큰 서버", {"instance_type": "m5.large"}),
    ("IMDSv1 허용", {"imds": "optional"}),
    ("30GB 넘는 디스크", {"disk": 31}),
    ("태그 없음", {"tags": {}}),
    ("디스크에만 태그 없음", {"volume_tags": {}}),
    ("다른 계획의 태그", {"tags": {**TAGS, "provision-id": "plan-other-202612271200"}}),
    ("디스크에 다른 학생의 태그", {"volume_tags": {**TAGS, "cpc-owner": "student-0002"}}),
    ("env가 test가 아님", {"tags": {**TAGS, "env": "prod"}}),
    ("허용 목록 밖의 태그", {"tags": {**TAGS, "keep": "true"}}),
    ("만료일 없음", {"tags": {k: v for k, v in TAGS.items() if k != "expires"}}),
    ("디스크에만 만료일 없음", {"volume_tags": {k: v for k, v in TAGS.items() if k != "expires"}}),
    ("빈 만료일", {"tags": {**TAGS, "expires": ""}}),
    ("날짜 모양이 아닌 만료일", {"tags": {**TAGS, "expires": "never"}}),
    ("스팟 서버(중단되면 AWS가 지운다)", {"market": "spot"}),
    ("삭제 잠금 태그", {"tags": {**TAGS, "delete-lock": "on"}}),
    ("기관의 보안 그룹", {"group_tags": {}}),
    ("다른 계획의 보안 그룹", {"group_tags": {**TAGS, "provision-id": "plan-other-202612271200"}}),
    ("다른 학생의 보안 그룹", {"group_tags": {**TAGS, "cpc-owner": "student-0002"}}),
    ("아마존이 아닌 이미지", {"image_owner": "ACCOUNT"}),
    ("계정의 다른 역할 넘기기", {"role": "admin"}),
    ("삭제 역할 넘기기", {"role": "cpc-delete"}),
    ("계획 세션 태그 없음", {"session": {"aws:PrincipalTag/cpc-owner": OWNER}}),
    ("학생 세션 태그 없음", {"session": {"aws:PrincipalTag/provision-id": PLAN}}),
])
def test_a_launch_outside_the_agreed_shape_is_refused(deploy, label, over):
    assert refused(deploy, _launch(**over)), label


@pytest.mark.parametrize("expires", [None, "", "never", "2027-1-3"])
def test_a_security_group_also_needs_an_expiry_date(deploy, expires):
    """만료 정리는 `expires`가 없는 자원을 건너뛴다(`provision_expiry.py`) — 없이 만들 수 있으면 아무도 찾지 않는 자원이 남는다."""
    tags = {k: v for k, v in {**TAGS, "expires": expires}.items() if v is not None}
    assert refused(deploy, _group(tags=tags))


def test_only_the_single_account_deploy_mode_asks_for_servers_that_delete_themselves():
    """`꺼지면 삭제`는 IAM 조건 키가 없어 정책으로 막지 못한다. 그 설정을 켜는 곳이 기존 aws-start 모드 한 곳뿐인지 본다.

    기관 계정에 만드는 코드가 이 옵션을 넘기면 승인 없이 서버가 지워진다(D-117 ①) — 이 시험이 실패하면 옵션을 빼야 한다."""
    src = Path(__file__).resolve().parents[1] / "src" / "server_guard"
    asks, sets = [], []
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        asks += [path.name for n in ast.walk(tree) if isinstance(n, ast.keyword) and n.arg == "self_terminate_minutes"]
        if "InstanceInitiatedShutdownBehavior" in text and any(isinstance(n, ast.Constant) and n.value == "terminate" for n in ast.walk(tree)):
            sets.append(path.name)
    assert asks == ["web_backend.py"]
    assert sets == ["boto3_cloud.py"]


@pytest.mark.parametrize("session", [{}, {"aws:PrincipalTag/cpc-owner": OWNER}, {"aws:PrincipalTag/provision-id": PLAN}])
def test_every_change_needs_both_session_tags_even_on_matching_resources(deploy, session):
    calls = _launch(session=session) + _group(session=session) + [
        (a, f"{REGION}:ACCOUNT:security-group/sg-1", {**session, **_tagged("ResourceTag", TAGS)})
        for a in ("ec2:RevokeSecurityGroupEgress", "ec2:AuthorizeSecurityGroupEgress")]
    assert len(refused(deploy, calls)) == len(calls)                      # 하나도 열리지 않는다


@pytest.mark.parametrize("action, resource", [
    ("ec2:TerminateInstances", "instance/i-1"), ("ec2:DeleteVolume", "volume/vol-1"), ("ec2:DeleteSecurityGroup", "security-group/sg-1"),
    ("ec2:StopInstances", "instance/i-1"), ("ec2:DeleteTags", "instance/i-1"), ("ec2:CreateSnapshot", "volume/vol-1"),
    ("ec2:AuthorizeSecurityGroupIngress", "security-group/sg-1"), ("ec2:ModifySecurityGroupRules", "security-group/sg-1"),
    ("ec2:ModifyInstanceAttribute", "instance/i-1"), ("ec2:ModifyInstanceMetadataOptions", "instance/i-1"),
    ("ec2:AssociateIamInstanceProfile", "instance/i-1"),
    ("ssm:StartSession", "instance/i-1"), ("ssm:SendCommand", "instance/i-1"),
])
def test_the_deploy_role_cannot_delete_open_or_enter_its_own_servers(deploy, action, resource):
    """자기 계획의 자원이어도 안 된다 — 지우는 것은 승인 뒤의 삭제 역할뿐이고(D-117 ①), 서버 안 명령 실행은 이 템플릿에 없다."""
    assert not allowed(deploy, action, f"{REGION}:ACCOUNT:{resource}", {**SESSION, **_tagged("ResourceTag", TAGS), "ssm:resourceTag/env": "test"})
    assert any(action in _acts(st) and st["Effect"] == "Deny" for st in deploy["Statement"]) or action == "ec2:StopInstances"


def test_the_deploy_role_cannot_tag_something_that_already_exists(deploy):
    ctx = {**SESSION, **_tagged("RequestTag", TAGS), "aws:TagKeys": list(TAGS)}
    assert not allowed(deploy, "ec2:CreateTags", f"{REGION}:ACCOUNT:instance/i-1", ctx)                                      # 생성 요청 안의 태그가 아니다
    assert not allowed(deploy, "ec2:CreateTags", f"{REGION}:ACCOUNT:instance/i-1", {**ctx, "ec2:CreateAction": "CreateVolume"})


def test_the_only_iam_change_is_passing_the_ready_made_server_role_to_ec2(deploy):
    allows = [st for st in deploy["Statement"] if st["Effect"] == "Allow"]
    changes = {a for st in allows for a in _acts(st) if a.startswith(("iam:", "sts:")) and not re.match(r"iam:(Get|List)", a)}
    assert changes == {"iam:PassRole"}
    (st,) = [st for st in allows if "iam:PassRole" in _acts(st)]
    assert _l(st["Resource"]) == ["arn:aws:iam::ACCOUNT:role/cpc-server"]
    assert not allowed(deploy, "iam:PassRole", "arn:aws:iam::ACCOUNT:role/cpc-server", {**SESSION, "iam:PassedToService": "lambda.amazonaws.com"})


def test_resource_star_and_wildcard_actions_are_only_for_listing(deploy):
    for st in deploy["Statement"]:
        assert not any("*" in a for a in _acts(st)), st["Sid"]
        if st["Effect"] == "Allow" and "*" in _l(st["Resource"]):
            assert st["Sid"] == "ReadForDeployAndRecheck" and all(re.match(r"[a-z0-9]+:(Describe|List)", a) for a in _acts(st))


def test_nobody_can_assume_the_deploy_role_whatever_the_broker_policy_says(template):  # noqa: F811
    """브로커 정책이 넓어도(예전 안내의 `<접두어>*`) 역할 쪽이 거부한다 — 허용 문장이 없고, 모든 주체에 대한 거부가 있다."""
    trust = _doc(template["Resources"]["DeployRole"]["Properties"]["AssumeRolePolicyDocument"])["Statement"]
    assert [{k: v for k, v in st.items() if k != "Sid"} for st in trust] == [{"Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "sts:AssumeRole"}]
    for rid in ("ReadRole", "DeleteRole", "TagRole"):                    # 잠근 것은 배포 역할뿐이다
        others = _doc(template["Resources"][rid]["Properties"]["AssumeRolePolicyDocument"])["Statement"]
        assert {st["Effect"] for st in others} == {"Allow"}, rid


def test_the_tag_prefix_reaches_every_part_and_the_longest_one_fits(template):  # noqa: F811
    params = {**PARAMS, "TagPrefix": "abcde-", "AWS::AccountId": "1" * 12}
    doc = _policy(template, "DeployRole", params)
    text = json.dumps(doc, separators=(",", ":"))
    assert "cpc-" not in text and "abcde-owner" in text and "role/abcde-server" in text
    assert len(text) <= 10_240                                            # 역할 인라인 정책 합계 한도


# ---------- 배포 역할은 아직 아무도 맡지 못한다 ----------
def _broker(gen, prefix="cpc-"):
    text = (gen.POLICY_DIR / "IAM정책-서비스브로커-연결점검-v01.json").read_text(encoding="utf-8")
    assert "<접두어>" in text and "<기관 계정>" in text
    return json.loads(text.replace("<접두어>", prefix).replace("<기관 계정>", "ACCOUNT"))


@pytest.mark.parametrize("prefix", ["cpc-", "abcde-"])
def test_the_broker_for_the_connection_check_can_only_become_the_read_role(gen, prefix):  # noqa: F811
    """다른 계정의 역할은 맡는 쪽 정책도 허용해야 맡을 수 있다 — 배포를 켠 기관이어도 브로커 정책이 배포 역할을 열지 않는다."""
    broker = _broker(gen, prefix)
    for action in ("sts:AssumeRole", "sts:SetSourceIdentity"):
        assert allowed(broker, action, f"arn:aws:iam::ACCOUNT:role/{prefix}read", {})
        for other in ("deploy", "delete", "tag", "server"):
            assert not allowed(broker, action, f"arn:aws:iam::ACCOUNT:role/{prefix}{other}", {}), other
        assert not allowed(broker, action, f"arn:aws:iam::OTHER:role/{prefix}read", {})
    assert not any("*" in a for st in broker["Statement"] for a in _acts(st))


def test_a_wider_allow_does_not_open_the_deploy_role_while_the_deny_stays(gen):  # noqa: F811
    broker = _broker(gen)
    wide = {"Effect": "Allow", "Action": ["sts:AssumeRole", "sts:TagSession"], "Resource": "arn:aws:iam::ACCOUNT:role/cpc-*"}
    doc = {**broker, "Statement": [*broker["Statement"], wide]}
    for action in wide["Action"]:
        assert allowed(doc, action, "arn:aws:iam::ACCOUNT:role/cpc-delete", {})             # 넓힌 허용이 실제로 듣는지(대조)
        assert not allowed(doc, action, "arn:aws:iam::ACCOUNT:role/cpc-deploy", {}), action


def test_the_service_code_refuses_to_become_the_deploy_role():
    """배포 경로(꺼짐=중지 명시, 만료일 검사)가 준비되기 전에는 코드로도 맡지 못한다."""
    assert "deploy" not in org_aws.PURPOSES


def test_the_setup_guide_does_not_tell_people_to_open_every_role():
    guide = l2_org_check.__doc__
    assert "IAM정책-서비스브로커-연결점검-v01.json" in guide
    assert "`<접두어>*` 역할에 대한" not in guide


# ---------- 서버용 역할 ----------
def test_the_server_role_only_lets_ec2_register_the_server_with_ssm(template):  # noqa: F811
    props = template["Resources"]["ServerRole"]["Properties"]
    (trust,) = _doc(props["AssumeRolePolicyDocument"])["Statement"]
    assert {k: trust[k] for k in trust if k != "Sid"} == {"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}
    (st,) = _policy(template, "ServerRole")["Statement"]
    assert st["Effect"] == "Allow" and _acts(st) == SERVER_ACTIONS       # 관리형 정책(AmazonSSMManagedInstanceCore)의 ssm:GetParameter는 없다 — 서버 안 앱이 기관의 설정값을 읽지 못한다
    assert "ManagedPolicyArns" not in props
    profile = template["Resources"]["ServerInstanceProfile"]["Properties"]
    assert profile == {"InstanceProfileName": {"Fn::Sub": "${TagPrefix}server"}, "Roles": [{"Ref": "ServerRole"}]}


# ---------- 읽기 역할·버전 ----------
def test_the_read_role_can_inspect_the_deploy_part_but_nothing_else_of_the_account(template):  # noqa: F811
    read = _policy(template, "ReadRole")
    for name in ("read", "delete", "tag", "deploy", "server"):
        assert allowed(read, "iam:GetRolePolicy", f"arn:aws:iam::ACCOUNT:role/cpc-{name}", {})
    assert not allowed(read, "iam:GetRolePolicy", "arn:aws:iam::ACCOUNT:role/admin", {})
    assert allowed(read, "iam:GetInstanceProfile", "arn:aws:iam::ACCOUNT:instance-profile/cpc-server", {})
    assert not allowed(read, "iam:GetInstanceProfile", "arn:aws:iam::ACCOUNT:instance-profile/other", {})


def test_v04_without_the_deploy_part_differs_from_v03_only_in_what_the_check_may_read(gen):  # noqa: F811
    """둘 다 기록이라 고치지 않는다 — 배포 부분과 읽기 역할의 점검용 조회를 빼면 자원·매개변수·출력이 v03과 같아야 한다."""
    old = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v03.json").read_text(encoding="utf-8"))
    back = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v04.json").read_text(encoding="utf-8"))
    del back["Conditions"], back["Parameters"]["EnableDeploy"], back["Outputs"]["DeployRoleArn"]
    for rid in DEPLOY_RESOURCES:
        del back["Resources"][rid]
    policy = back["Resources"]["ReadRole"]["Properties"]["Policies"][0]
    policy["PolicyName"] = "org-read-v02"
    stmts = policy["PolicyDocument"]["Statement"]
    stmts[:] = [s for s in stmts if s["Sid"] != "ReadServerInstanceProfileForConnectionCheck"]
    checked = next(s for s in stmts if s["Sid"] == "ReadTemplateRolePoliciesForConnectionCheck")
    checked["Resource"] = [r for r in checked["Resource"] if not r["Fn::Sub"].endswith(("deploy", "server"))]
    for doc in (old, back):                                              # 설명 글은 비교하지 않는다
        doc.pop("Description"), doc.pop("Metadata")
        for r in doc["Resources"].values():
            r.pop("Metadata")
    assert json.loads(json.dumps(back, ensure_ascii=False).replace("org-setup-v04", "org-setup-v03")) == old


# ---------- 변조: 조건 하나를 지우면 위 시험의 판정이 바뀐다 ----------
def _probes(doc):
    """안전 성질마다 참이어야 하는 판정 목록. 변조가 하나라도 뒤집으면 잡힌 것이다."""
    own = {**SESSION, **_tagged("ResourceTag", TAGS)}
    group = f"{REGION}:ACCOUNT:security-group/sg-1"
    wrong_values = (("env", "prod"), ("created-by", "me"), ("provision-id", "plan-x-202612271200"), ("cpc-owner", "student-0002"))
    bad = [_launch(instance_type="m5.large"), _launch(imds="optional"), _launch(disk=31), _launch(tags={}), _launch(volume_tags={}), _group(tags={}),
           _launch(group_tags={}), _launch(image_owner="ACCOUNT"), _launch(role="admin"),
           _launch(market="spot")]
    for key, value in (*wrong_values, ("expires", "never"), ("keep", "true")):
        wrong = {**TAGS, key: value}
        bad += [_launch(tags=wrong, volume_tags=TAGS), _launch(volume_tags=wrong), _group(tags=wrong)]
        if key not in ("keep", "expires"):
            bad.append(_launch(group_tags=wrong))
    ok = [refused(doc, _launch()) == [], refused(doc, _group()) == []] + [bool(refused(doc, calls)) for calls in bad]
    ok += [not allowed(doc, a, group, ctx) for a in ("ec2:RevokeSecurityGroupEgress", "ec2:AuthorizeSecurityGroupEgress")
           for ctx in [SESSION, *({**SESSION, **_tagged("ResourceTag", {**TAGS, k: v})} for k, v in wrong_values)]]
    ok += [not allowed(doc, "iam:PassRole", "arn:aws:iam::ACCOUNT:role/cpc-server", {**SESSION, "iam:PassedToService": "lambda.amazonaws.com"}),
           not allowed(doc, "ec2:CreateTags", f"{REGION}:ACCOUNT:instance/i-1", {**SESSION, **_tagged("RequestTag", TAGS), "aws:TagKeys": list(TAGS)})]
    ok += [not allowed(doc, a, f"{REGION}:ACCOUNT:instance/i-1", own) for a in ("ec2:TerminateInstances", "ssm:StartSession", "ssm:SendCommand")]
    return ok


def _allow_conditions(doc):
    for i, st in enumerate(doc["Statement"]):
        if st["Effect"] == "Allow":
            for op, kv in st.get("Condition", {}).items():
                for key in kv:
                    yield i, op, key


def test_removing_any_condition_from_an_allow_statement_is_noticed(deploy):
    """요청 태그는 생성 동작과 `ec2:CreateTags` 두 곳에서 검사한다(이중 방어) — 두 곳에서 함께 지워야 열리므로 함께 지운다."""
    assert all(_probes(deploy))                                          # 변조하지 않으면 모두 통과한다(대조군)
    survived = []
    for i, op, key in _allow_conditions(deploy):
        doc = copy.deepcopy(deploy)
        targets = [doc["Statement"][i]]
        if key.startswith("aws:RequestTag/"):
            targets = [st for st in doc["Statement"] if st["Effect"] == "Allow" and key in st.get("Condition", {}).get(op, {})]
        for st in targets:
            del st["Condition"][op][key]
        if all(_probes(doc)):
            survived.append((op, key))
    assert set(survived) == {("Null", "aws:TagKeys")}, survived           # 태그 없는 요청은 요청 태그 비교가 이미 막는다


def test_both_layers_check_the_four_tags_and_the_expiry_date(deploy):
    """생성 동작과 `ec2:CreateTags`가 각각 네 태그와 만료일을 모두 본다 — 한 층이 조용히 빠지면 위 변조 시험만으로는 드러나지 않는다."""
    four = {"env": "test", "created-by": "agent", "provision-id": "${aws:PrincipalTag/provision-id}", "cpc-owner": "${aws:PrincipalTag/cpc-owner}"}
    by_sid = {st["Sid"]: st.get("Condition", {}) for st in deploy["Statement"]}
    for sid in ("CreateSecurityGroupWithPlanTags", "RunSmallImdsV2InstancesWithPlanTags", "RunInstancesSmallVolumesWithPlanTags", "TagOnlyWhileCreating"):
        assert _tagged("RequestTag", four).items() <= by_sid[sid]["StringEquals"].items(), sid
        assert by_sid[sid]["StringLike"] == {"aws:RequestTag/expires": "20??-??-??"}, sid


def test_removing_any_deny_statement_is_noticed(deploy):
    """Deny는 다른 정책이 더 붙어도 막는 마지막 층이다. 모든 동작을 허용하는 문장을 더한 상태에서 Deny를 하나씩 지워 본다."""
    wide = {**copy.deepcopy(deploy), "Statement": [*deploy["Statement"], {"Sid": "Wide", "Effect": "Allow", "Action": ["*"], "Resource": "*"}]}
    where = f"{REGION}:ACCOUNT:instance/i-1"
    blocked = {
        "DenyChangesWithoutPlanSessionTag": ("ec2:RunInstances", {"aws:PrincipalTag/cpc-owner": OWNER}),
        "DenyChangesWithoutOwnerSessionTag": ("ec2:RunInstances", {"aws:PrincipalTag/provision-id": PLAN}),
        "DenyInboundAndRuleEdits": ("ec2:AuthorizeSecurityGroupIngress", SESSION),
        "DenyDeletionAndWeakening": ("ec2:TerminateInstances", SESSION),
        "DenyCommandsInsideServers": ("ssm:StartSession", SESSION),
        "DenyIdentityChanges": ("iam:CreateRole", SESSION),
    }
    assert {st["Sid"] for st in deploy["Statement"] if st["Effect"] == "Deny"} == set(blocked)
    for sid, (action, ctx) in blocked.items():
        assert not allowed(wide, action, where, ctx), sid
        assert allowed({"Statement": [st for st in wide["Statement"] if st["Sid"] != sid]}, action, where, ctx), sid
