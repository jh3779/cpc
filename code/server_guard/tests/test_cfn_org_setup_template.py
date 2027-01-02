"""기관 설정 CloudFormation 템플릿(`CFN템플릿-기관설정-v08.json`, D-117 ②) 정적 시험 — AWS를 호출하지 않는다.

이 시험이 보장하는 것: 템플릿이 정책 JSON(단일 원본)과 같고, 역할 4종의 정책이 D-117 ①이 정한 조건·Deny를 **문자 그대로** 담고 있다
(삭제 역할의 env·계획 태그·owner 태그 일치, owner 태그 변경 Deny, 태그 역할의 허용 키 제한, 읽기 역할의 태그 쓰기 없음, 신뢰 정책의 External ID, 학생 가드레일).
조건 하나를 지우면 실패하는지는 아래 「변조 시험」이 같은 검사 함수(`violations`)로 고정한다.

이 시험이 보장하지 못하는 것 ⬜: AWS가 이 템플릿으로 스택을 **실제로 만드는지**, IAM이 이 조건을 **의도대로 평가하는지**(예: 세션 태그 변수·`sts:TagSession`과 External ID 조합,
`ec2:CreateAction` 조건, 서비스별 태그 조건 키 지원). 정책 문구는 D-117 ⑥이 정한 대로 승인된 실제 시험 전에는 「문구가 맞다」까지만 말한다.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
from pathlib import Path

import pytest

from server_guard.aws_session import SESSION_TAG_KEY
from server_guard.provision import ProvisionPolicy

try:                                                    # 필수 의존성(requirements.txt에 고정) — 없으면 아래 시험이 '설치하라'는 문장으로 실패한다(조용히 건너뛰지 않는다)
    from cfnlint.api import lint_all
except ImportError:                                     # pragma: no cover - 환경이 낡았을 때만
    lint_all = None

REPO = Path(__file__).resolve().parents[3]
GENERATOR = REPO / "code" / "server_guard" / "scripts" / "build_cfn_start_template.py"

# 템플릿 자리표시를 채우는 시험용 값 — 12자리 숫자·실제 External ID가 아니다
PARAMS = {"TagPrefix": "cpc-", "ExternalId": "EXAMPLE-EXTERNAL-ID-0001", "BrokerPrincipalArn": "arn:aws:iam::BROKER-ACCOUNT:role/broker", "AWS::AccountId": "ACCOUNT"}
EXTERNAL_ID, BROKER = PARAMS["ExternalId"], PARAMS["BrokerPrincipalArn"]
PLAN_TAG = "aws:ResourceTag/provision-id"
PLAN_VAR = "${aws:PrincipalTag/provision-id}"

TAG_WRITE_ACTIONS = {                                   # 태그를 쓰거나 지우는 동작 전부(서비스별 이름이 달라 한 곳에 모은다)
    "ec2:CreateTags", "ec2:DeleteTags", "rds:AddTagsToResource", "rds:RemoveTagsFromResource", "lambda:TagResource", "lambda:UntagResource",
    "logs:TagResource", "logs:UntagResource", "logs:TagLogGroup", "logs:UntagLogGroup", "tag:TagResources", "tag:UntagResources", "iam:TagRole", "iam:UntagRole",
}
DELETE_ACTIONS = {"ec2:TerminateInstances", "ec2:DeleteVolume", "ec2:DeleteSecurityGroup", "lambda:DeleteFunction", "logs:DeleteLogGroup", "rds:DeleteDBInstance"}
BACKUP_LOCK_ACTIONS = {"ec2:LockSnapshot", "ec2:UnlockSnapshot"}   # 거버넌스 잠금은 `LockSnapshot`을 다시 불러 기간을 줄일 수 있어 둘을 함께 막는다
BACKUP_REMOVE_ACTIONS = BACKUP_LOCK_ACTIONS | {"ec2:DeleteSnapshot", "rds:DeleteDBSnapshot"}
TAG_ROLE_ACTIONS = {"ec2:CreateTags", "ec2:DeleteTags", "rds:AddTagsToResource", "rds:RemoveTagsFromResource", "lambda:TagResource", "lambda:UntagResource", "logs:TagResource", "logs:UntagResource"}
TAG_ROLE_KEYS = {"expires", "keep", "delete-lock"}      # 연장·유지·삭제 잠금 키. `keep`·`expires`는 코드가 쓰는 키, `delete-lock`은 이 PR이 가정한 이름이다 🟡
CREATE_ACTIONS = {"ec2:RunInstances", "ec2:CreateVolume", "ec2:CreateSnapshot", "ec2:CreateSecurityGroup", "lambda:CreateFunction", "logs:CreateLogGroup", "rds:CreateDBInstance"}
# 생성 동작마다 그 요청이 **기존 자원으로** 평가하는 자원 종류(서비스 권한 참조의 자원 표 기준 — 새로 만드는 자원은 넣지 않는다).
# 기존 자원에는 aws:RequestTag가 없어 `Null`·`StringNotEquals` Deny가 참이 된다 — 그 Deny의 대상에 이 종류가 있으면 태그를 맞게 붙인 정상 생성도 막힌다.
# (RunInstances의 보안 그룹·AMI 스냅샷, 스냅샷에서 만드는 CreateVolume의 원본 스냅샷, CreateSnapshot의 원본 볼륨 — PR #397 `jeonggyoungkim` 님 의견)
EXISTING_RESOURCE_TYPES = {
    "ec2:RunInstances": {"ec2:security-group", "ec2:snapshot", "ec2:image", "ec2:subnet", "ec2:network-interface", "ec2:key-pair", "ec2:launch-template", "ec2:placement-group"},
    "ec2:CreateVolume": {"ec2:snapshot"}, "ec2:CreateSnapshot": {"ec2:volume"}, "ec2:CreateSecurityGroup": {"ec2:vpc"},
    "lambda:CreateFunction": set(), "logs:CreateLogGroup": set(), "rds:CreateDBInstance": {"rds:subgrp", "rds:og", "rds:pg", "rds:secgrp", "rds:cluster"},
}
# 생성 동작마다 그 요청이 **새로 만드는** 자원 종류 — 요청 태그 Deny 두 조건(태그 없음·남의 값) 모두 이 종류를 대상에 넣어야 한다.
# 동작만 있고 대상에서 이 종류가 빠지면(예: 스냅샷 생성 Deny에서 `snapshot/*`만 지움) 그 생성에는 Deny가 걸리지 않는다(PR #397 자동 리뷰 `688fe453` 선택 개선)
CREATED_RESOURCE_TYPES = {
    "ec2:RunInstances": {"ec2:instance", "ec2:volume"}, "ec2:CreateVolume": {"ec2:volume"}, "ec2:CreateSnapshot": {"ec2:snapshot"},
    "ec2:CreateSecurityGroup": {"ec2:security-group"}, "lambda:CreateFunction": {"lambda:function"}, "logs:CreateLogGroup": {"logs:log-group"},
    "rds:CreateDBInstance": {"rds:db"},
}
IAM_USER_TAG_ACTIONS = {"iam:TagUser", "iam:UntagUser"}   # 학생 신원은 주체의 owner 태그다 — 사용자 주체의 태그를 바꾸면 남의 ID로 행세할 수 있다
REMOVE_ACTIONS = {"ec2:DeleteTags", "rds:RemoveTagsFromResource", "lambda:UntagResource", "logs:UntagResource"}
UNTAG_ACTIONS = {"ec2:DeleteTags", "rds:RemoveTagsFromResource", "lambda:UntagResource", "logs:UntagResource", "logs:UntagLogGroup", "tag:UntagResources", "iam:UntagRole"}   # 태그를 지우는 동작 — 키 목록 없이 부르면 모든 태그를 지울 수 있다(EC2)
READ_VERB = re.compile(r"^(cloudtrail:LookupEvents|[a-z0-9]+:(Describe|List|Get)[A-Za-z]*)$")
# Allow 문장에서 `Resource: "*"`를 허용하는 예외(이유와 함께). 자원 수준 제한을 지원하지 않는 읽기 동작뿐이다
STAR_ALLOWED = {("read", "ReadInventoryWithoutResourceLevel"): "Describe·List·tag:Get 동작은 자원 수준 권한을 지원하지 않는다(읽기 전용, 값이 아니라 목록을 돌려줌)",
                ("read", "ReadDeletionEvidenceWithoutResourceLevel"): "CloudTrail 기록 조회는 자원·이벤트로 좁힐 수 없다(읽기 전용, 계정의 활동 기록 전체가 보인다). 휴지통 규칙 조회의 자원 제한은 확인하지 못했다"}


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("build_cfn_start_template_org", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def template(gen):
    return json.loads(gen.ORG_OUT_FILE.read_text(encoding="utf-8"))


# ---------- 템플릿 값을 시험용 매개변수로 풀어 정책 문서로 되돌린다(생성기 코드를 쓰지 않는 독립 구현) ----------
def resolve(node, params=PARAMS):
    if isinstance(node, dict):
        if set(node) == {"Ref"}:
            return params[node["Ref"]]
        if set(node) == {"Fn::Sub"}:
            return re.sub(r"\$\{([^}]*)\}", lambda m: params[m.group(1)], node["Fn::Sub"])
        if set(node) == {"Fn::Join"}:
            sep, parts = node["Fn::Join"]
            return sep.join(resolve(p, params) for p in parts)
        return {k: resolve(v, params) for k, v in node.items()}
    if isinstance(node, list):
        return [resolve(v, params) for v in node]
    return node


def _doc(value, params=PARAMS) -> dict:
    out = resolve(value, params)
    return json.loads(out) if isinstance(out, str) else out


def resolved(template, params=PARAMS) -> dict:
    """{'read': {'trust','policy'}, 'delete': ..., 'tag': ..., 'student': 정책}."""
    res = template["Resources"]
    out = {}
    for key, rid in (("read", "ReadRole"), ("delete", "DeleteRole"), ("tag", "TagRole")):
        props = res[rid]["Properties"]
        (policy,) = props["Policies"]
        out[key] = {"trust": _doc(props["AssumeRolePolicyDocument"], params), "policy": _doc(policy["PolicyDocument"], params)}
    out["student"] = _doc(res["StudentPolicy"]["Properties"]["PolicyDocument"], params)
    return out


# ---------- 검사 함수: 정책 문서가 D-117 ①의 조건을 담고 있는지(변조 시험도 같은 함수를 쓴다) ----------
def _l(x):
    return x if isinstance(x, list) else [x]


def _acts(st) -> set[str]:
    return set(_l(st.get("Action", [])))


def _stmts(doc, effect):
    return [s for s in doc["Statement"] if s["Effect"] == effect]


def _cond(st, op, key):
    return st.get("Condition", {}).get(op, {}).get(key)


def _deny_covers(doc, actions, op, key, value=None) -> bool:
    """`actions`를 모두 덮는 Deny 문장 하나가 `Condition[op][key]`를 갖는다(value가 있으면 같은 값, 목록이면 value를 포함)."""
    for st in _stmts(doc, "Deny"):
        got = _cond(st, op, key)
        if got is None or not actions <= _acts(st):
            continue
        if value is None or got == value or (isinstance(got, list) and set(_l(value)) <= set(got)):
            return True
    return False


def _deny_union_covers(doc, actions, op, key, value) -> bool:
    """같은 조건(`Condition[op][key] == value`)을 가진 Deny 문장들을 합쳐 `actions`를 모두 덮는다(동작별로 문장을 나눈 경우)."""
    got = set()
    for st in _stmts(doc, "Deny"):
        if _cond(st, op, key) == value:
            got |= _acts(st)
    return actions <= got


def _denied_always(doc, actions) -> bool:
    """`actions`를 모두 덮는, 조건 없고 모든 자원에 거는 Deny 문장이 있다."""
    return any(actions <= _acts(s) and "Condition" not in s and s["Resource"] == "*" for s in _stmts(doc, "Deny"))


def _created_types_missing(doc, op, key, value) -> list[str]:
    """같은 조건의 Deny 문장들 가운데 생성 동작 `act`를 가진 문장의 대상 종류를 합쳐, `CREATED_RESOURCE_TYPES[act]`에서 빠진 것을 돌려준다."""
    missing = []
    for act in sorted(CREATE_ACTIONS):
        types = set()
        for st in _stmts(doc, "Deny"):
            if _cond(st, op, key) == value and act in _acts(st):
                types |= {_resource_type(a) for a in _l(st.get("Resource", []))}
        lack = CREATED_RESOURCE_TYPES[act] - types
        if lack:
            missing.append(f"{act}→{sorted(lack)}")
    return missing


def _resource_type(arn: str) -> str:
    """`arn:aws:ec2:*:ACCOUNT:instance/*` → `ec2:instance`, `arn:aws:logs:*:ACCOUNT:log-group:*` → `logs:log-group`. `*`는 그대로."""
    if arn == "*":
        return "*"
    parts = arn.split(":", 5)
    return f"{parts[2]}:{re.split(r'[/:]', parts[5])[0]}"


def _request_tag_absent_is_true(st) -> bool:
    """요청 태그가 없는 자원(기존 자원)에서 참이 되는 조건 — `Null: aws:RequestTag/* = true` 또는 `StringNot*: aws:RequestTag/*`."""
    for op, kv in st.get("Condition", {}).items():
        for key, val in kv.items():
            if key.startswith("aws:RequestTag/") and ((op == "Null" and val == "true") or op.startswith("StringNot")):
                return True
    return False


def _star_problems(who: str, doc) -> list[str]:
    out = []
    for st in doc["Statement"]:
        if any("*" in a for a in _l(st["Action"])):
            out.append(f"{who}: 동작에 와일드카드가 있다 {st['Sid']}")
        if st["Effect"] == "Allow" and "*" in _l(st.get("Resource", [])) and (who, st["Sid"]) not in STAR_ALLOWED:
            out.append(f"{who}: 허용 목록 밖의 Resource * 허용 {st['Sid']}")
        if st["Effect"] == "Deny" and "*" in _l(st.get("Resource", [])) and "Condition" not in st and not (_acts(st) <= TAG_WRITE_ACTIONS or _acts(st) <= BACKUP_REMOVE_ACTIONS):
            out.append(f"{who}: 조건 없는 Deny(Resource *)는 태그 쓰기·백업 제거 금지 말고는 두지 않는다 {st['Sid']}")
    return out


def _trust_problems(who: str, trust, tags_allowed: bool) -> list[str]:
    out = []
    assume = [s for s in trust["Statement"] if "sts:AssumeRole" in _acts(s)]
    if not assume:
        out.append(f"{who}: AssumeRole 문장이 없다")
    for st in trust["Statement"]:
        if st["Effect"] != "Allow" or st.get("Principal") != {"AWS": BROKER}:
            out.append(f"{who}: 신뢰 주체가 브로커 매개변수가 아니다 {st['Sid']}")
        if any("*" in a for a in _acts(st)):
            out.append(f"{who}: 신뢰 동작에 와일드카드 {st['Sid']}")
    for st in assume:
        if _cond(st, "StringEquals", "sts:ExternalId") != EXTERNAL_ID:
            out.append(f"{who}: External ID 조건이 없다 {st['Sid']}")
    tagging = [s for s in trust["Statement"] if "sts:TagSession" in _acts(s)]
    if tags_allowed:
        if not tagging:
            out.append(f"{who}: 세션 태그 문장이 없다")
        for st in tagging:
            if set(_cond(st, "ForAllValues:StringEquals", "aws:TagKeys") or []) != {SESSION_TAG_KEY, "cpc-owner"} or _cond(st, "Null", "aws:TagKeys") != "false":
                out.append(f"{who}: 세션 태그 키 제한이 계획 ID·owner 둘로 고정돼 있지 않다 {st['Sid']}")
    elif tagging:
        out.append(f"{who}: 읽기 역할은 세션 태그를 받지 않는다")
    if not any(_acts(s) == {"sts:SetSourceIdentity"} and "Condition" not in s for s in trust["Statement"]):
        out.append(f"{who}: 소스 신원 허용 문장이 없다")
    return out


def violations(r: dict) -> list[str]:
    """정책 문서 묶음의 위반 목록(빈 목록이 정상). 문구는 변조 시험이 어느 검사가 잡았는지 보는 표지다."""
    v: list[str] = []
    for who in ("read", "delete", "tag"):
        v += _star_problems(who, r[who]["policy"])
    v += _star_problems("student", r["student"])
    v += _trust_problems("read-trust", r["read"]["trust"], tags_allowed=False)
    v += _trust_problems("delete-trust", r["delete"]["trust"], tags_allowed=True)
    v += _trust_problems("tag-trust", r["tag"]["trust"], tags_allowed=True)

    # 읽기 역할 — 읽기 동작뿐, 태그 쓰기 Allow 없음, 태그 쓰기 Deny
    read = r["read"]["policy"]
    allowed = set().union(*[_acts(s) for s in _stmts(read, "Allow")])
    if allowed & TAG_WRITE_ACTIONS:
        v.append(f"READ-TAGWRITE: 읽기 역할이 태그를 쓸 수 있다 {sorted(allowed & TAG_WRITE_ACTIONS)}")
    if [a for a in allowed if not READ_VERB.match(a)]:
        v.append(f"READ-NONREAD: 읽기 동작이 아닌 허용 {sorted(a for a in allowed if not READ_VERB.match(a))}")
    if not any(TAG_WRITE_ACTIONS <= _acts(s) for s in _stmts(read, "Deny")):
        v.append("READ-NODENY: 태그 쓰기 Deny가 없다")

    # 삭제 역할 — D-117 ① (가)(나)를 모두 만족할 때만, owner 태그 변경 Deny
    dele = r["delete"]["policy"]
    allows = _stmts(dele, "Allow")
    if set().union(*[_acts(s) for s in allows]) != DELETE_ACTIONS:
        v.append("DEL-ACTIONS: 삭제 역할의 허용 동작이 정해진 삭제 동작과 다르다")
    for st in allows:
        eq = st.get("Condition", {}).get("StringEquals", {})
        if eq.get("aws:ResourceTag/env") != "test":
            v.append(f"DEL-ENV: env=test 조건이 없다 {st['Sid']}")
        if eq.get(PLAN_TAG) != PLAN_VAR:
            v.append(f"DEL-PLAN: 계획 태그 일치 조건이 없다 {st['Sid']}")
        if eq.get("aws:ResourceTag/cpc-owner") != "${aws:PrincipalTag/cpc-owner}":
            v.append(f"DEL-OWNER: owner 태그 일치 조건이 없다 {st['Sid']}")
    if not _deny_covers(dele, TAG_WRITE_ACTIONS, "ForAnyValue:StringEqualsIgnoreCase", "aws:TagKeys", "cpc-owner"):
        v.append("DEL-OWNERDENY: owner 태그 변경·삭제를 막는 명시적 Deny가 없다")
    for key, label in (("aws:PrincipalTag/provision-id", "계획"), ("aws:PrincipalTag/cpc-owner", "owner")):
        if not _deny_covers(dele, DELETE_ACTIONS, "Null", key, "true"):
            v.append(f"DEL-NULLDENY: 세션의 {label} 태그가 없으면 막는 Deny가 없다")
    for key, value, label in (("aws:ResourceTag/env", "test", "env"), (PLAN_TAG, PLAN_VAR, "계획"), ("aws:ResourceTag/cpc-owner", "${aws:PrincipalTag/cpc-owner}", "owner")):
        if not _deny_covers(dele, DELETE_ACTIONS, "StringNotEquals", key, value):
            v.append(f"DEL-MISMATCHDENY: 자원 {label} 태그가 다르면 막는 Deny가 없다")

    if not _denied_always(dele, BACKUP_REMOVE_ACTIONS):
        v.append("DEL-BACKUP: 삭제 역할이 백업을 지우거나 잠금을 바꾸는 것을 조건 없이 막는 Deny가 없다")

    # 태그 역할 — 허용 키 제한, env·계획·owner 일치, owner·env·계획 태그 쓰기 금지
    tag = r["tag"]["policy"]
    tag_allows = _stmts(tag, "Allow")
    if not tag_allows or not set().union(*[_acts(s) for s in tag_allows]) <= TAG_ROLE_ACTIONS:
        v.append("TAG-ACTIONS: 태그 역할의 허용 동작이 정해진 태그 쓰기 동작이 아니다")
    for st in tag_allows:
        eq = st.get("Condition", {}).get("StringEquals", {})
        if eq.get("aws:ResourceTag/env") != "test":
            v.append(f"TAG-ENV: env=test 조건이 없다 {st['Sid']}")
        if eq.get(PLAN_TAG) != PLAN_VAR:
            v.append(f"TAG-PLAN: 계획 태그 일치 조건이 없다 {st['Sid']}")
        if eq.get("aws:ResourceTag/cpc-owner") != "${aws:PrincipalTag/cpc-owner}":
            v.append(f"TAG-OWNER: owner 태그 일치 조건이 없다 {st['Sid']}")
        if set(_cond(st, "ForAllValues:StringEquals", "aws:TagKeys") or []) != TAG_ROLE_KEYS or _cond(st, "Null", "aws:TagKeys") != "false":
            v.append(f"TAG-KEYS: 허용 키가 {sorted(TAG_ROLE_KEYS)}로 고정돼 있지 않다 {st['Sid']}")
    if not _deny_covers(tag, TAG_WRITE_ACTIONS, "ForAnyValue:StringEqualsIgnoreCase", "aws:TagKeys", ["cpc-owner", "env", "provision-id"]):
        v.append("TAG-KEYDENY: owner·env·계획 태그 쓰기를 막는 Deny가 없다")
    for key in ("aws:PrincipalTag/provision-id", "aws:PrincipalTag/cpc-owner"):
        if not _deny_covers(tag, TAG_WRITE_ACTIONS, "Null", key, "true"):
            v.append(f"TAG-NULLDENY: 세션 태그({key})가 없으면 막는 Deny가 없다")

    # 학생 권한 정책 — 생성 때 소유 태그 필수, 태그는 자기 자원만, 소유 태그 삭제 금지
    stu = r["student"]
    if not _denied_always(stu, BACKUP_LOCK_ACTIONS):
        v.append("STU-BACKUPLOCK: 학생이 백업 잠금을 풀거나 줄이는 것을 조건 없이 막는 Deny가 없다")
    if not any("ec2:AttachVolume" in _acts(s) and {_resource_type(a) for a in _l(s["Resource"])} & {"ec2:volume", "*"}
               and s.get("Condition") == {"Null": {"aws:ResourceTag/delete-lock": "false"}} for s in _stmts(stu, "Deny")):
        v.append("STU-ATTACH: 삭제 잠금이 붙은 볼륨을 학생이 다시 붙이는 것을 막는 Deny가 없다")
    own = "${aws:PrincipalTag/cpc-owner}"
    if not _deny_union_covers(stu, CREATE_ACTIONS, "Null", "aws:RequestTag/cpc-owner", "true"):
        v.append("STU-CREATE: 소유 태그 없이 만들면 막는 Deny가 없다")
    if not _deny_union_covers(stu, CREATE_ACTIONS, "StringNotEquals", "aws:RequestTag/cpc-owner", own):
        v.append("STU-CREATEVALUE: 자기 것이 아닌 소유 태그로 만들면 막는 Deny가 없다")
    for op, val, label in (("Null", "true", "STU-CREATE"), ("StringNotEquals", own, "STU-CREATEVALUE")):
        lack = _created_types_missing(stu, op, "aws:RequestTag/cpc-owner", val)
        if lack:
            v.append(f"{label}-TARGET: 요청 태그 Deny의 대상에 새로 만드는 자원이 빠졌다 {lack}")
    # 요청 태그 Deny는 새로 만드는 자원에만 — 기존 자원(보안 그룹·원본 볼륨·원본 스냅샷)이 대상에 있으면 태그를 맞게 붙인 정상 생성도 막힌다
    for st in _stmts(stu, "Deny"):
        if not _request_tag_absent_is_true(st):
            continue
        types = {_resource_type(a) for a in _l(st.get("Resource", []))}
        for act in sorted(_acts(st) & CREATE_ACTIONS):                 # 태그 쓰기 동작은 쓰는 자원만 평가한다 — 기존 자원을 함께 평가하는 것은 생성 동작이다
            if act not in EXISTING_RESOURCE_TYPES:
                v.append(f"STU-REQTAG-SCOPE: {st['Sid']}의 {act}는 기존 자원 종류 표에 없다 — 표에 먼저 더한다")
                continue
            bad = types & (EXISTING_RESOURCE_TYPES[act] | {"*"})
            if bad:
                v.append(f"STU-REQTAG-SCOPE: {st['Sid']}의 {act}가 기존 자원 {sorted(bad)}까지 요청 태그로 막는다(정상 생성 거부)")
    if not any(IAM_USER_TAG_ACTIONS <= _acts(s) and s.get("Condition") == {"ForAnyValue:StringEqualsIgnoreCase": {"aws:TagKeys": ["cpc-owner"]}} for s in _stmts(stu, "Deny")):
        v.append("STU-IAMUSER: 학생이 IAM 사용자 주체의 소유 태그를 바꾸거나 지우는 것을 막는 Deny가 없다")
    if not _deny_covers(stu, CREATE_ACTIONS | TAG_WRITE_ACTIONS, "Null", "aws:PrincipalTag/cpc-owner", "true"):
        v.append("STU-NOPRINCIPALTAG: 학생 주체에 소유 태그가 없으면 막는 Deny가 없다")
    if not any(REMOVE_ACTIONS <= _acts(s) and s.get("Condition") == {"ForAnyValue:StringEqualsIgnoreCase": {"aws:TagKeys": ["cpc-owner"]}} for s in _stmts(stu, "Deny")):
        v.append("STU-REMOVE: 소유 태그 삭제를 값과 상관없이 막는 Deny가 없다")           # 다른 Deny(값 비교)가 우연히 막아 주는 것에 기대지 않는다 — 조건이 키 하나뿐인 문장을 요구한다
    if not any(TAG_WRITE_ACTIONS <= _acts(s) and s.get("Condition", {}).get("ForAnyValue:StringEqualsIgnoreCase", {}).get("aws:TagKeys") == ["cpc-owner"]
               and s["Condition"].get("StringNotEquals", {}).get("aws:RequestTag/cpc-owner") == own for s in _stmts(stu, "Deny")):
        v.append("STU-OVERWRITE: 소유 태그를 남의 값으로 쓰는 것을 막는 Deny가 없다")
    if not (_deny_covers(stu, TAG_WRITE_ACTIONS, "Null", "aws:ResourceTag/cpc-owner", "false") and _deny_covers(stu, TAG_WRITE_ACTIONS, "StringNotEquals", "aws:ResourceTag/cpc-owner", own)):
        v.append("STU-OTHERS: 남의 자원에 태그를 쓰는 것을 막는 Deny가 없다")
    # 학생은 env·계획 태그를 쓸 수 없다 — 이 둘은 제공 경로(브로커)만 쓴다. 학생이 쓸 수 있으면 삭제 역할의 세 조건을 스스로 맞출 수 있다
    if not _deny_covers(stu, CREATE_ACTIONS | TAG_WRITE_ACTIONS, "ForAnyValue:StringEqualsIgnoreCase", "aws:TagKeys", ["env", "provision-id"]):
        v.append("STU-ENVPLAN: 학생이 env·provision-id 태그를 쓰는 것을 막는 Deny가 없다")
    # 연장·유지·삭제 잠금 키도 학생은 쓸 수 없다 — 서비스의 태그 역할만 쓴다(연장·유지 승인 흐름을 건너뛰어 수명을 늘리거나 정리를 막는 길을 닫는다). 키마다 따로 확인한다
    for key in sorted(TAG_ROLE_KEYS | {"cleanup-request-id"}):                          # 백업 태그도 서비스만 쓴다(v08)
        if not _deny_covers(stu, CREATE_ACTIONS | TAG_WRITE_ACTIONS, "ForAnyValue:StringEqualsIgnoreCase", "aws:TagKeys", [key]):
            v.append(f"STU-LIFECYCLE: 학생이 {key} 태그를 쓰는 것을 막는 Deny가 없다")
    # 소유 태그가 없는 기존 자원의 소유권 주장 불가 — 생성 시점(ec2:CreateAction이 있는 요청)만 소유 태그 없는 자원에 쓸 수 있다
    if not any(TAG_WRITE_ACTIONS <= _acts(s) and s.get("Condition", {}).get("Null") == {"aws:ResourceTag/cpc-owner": "true", "ec2:CreateAction": "true"} for s in _stmts(stu, "Deny")):
        v.append("STU-CLAIM: 소유 태그 없는 기존 자원에 태그를 쓰는(소유권 주장) 경로를 막는 Deny가 없다")
    for st in _stmts(stu, "Allow"):
        if not _acts(st) <= TAG_WRITE_ACTIONS:
            v.append(f"STU-ALLOW: 학생 정책이 태그 쓰기 밖의 동작을 허용한다 {st['Sid']}")
        eq = st.get("Condition", {}).get("StringEquals", {})
        if eq.get("aws:ResourceTag/cpc-owner") == own:
            continue                                                                   # 이미 자기 소유 태그가 붙은 자원만
        at_creation = eq.get("aws:RequestTag/cpc-owner") == own and _acts(st) == {"ec2:CreateTags"} and bool(eq.get("ec2:CreateAction"))
        if not at_creation:                                                            # 그 밖의 허용은 생성 시점(EC2 CreateAction)으로만 묶여야 한다 — 비EC2 태그 쓰기는 생성 시점을 구분할 수 없어 허용하지 않는다
            v.append(f"STU-ALLOWCLAIM: 허용이 자기 소유 자원이나 EC2 생성 시점으로 묶여 있지 않다(기존 자원 소유권 주장 가능) {st['Sid']}")
    # 태그를 지우는 동작은 키 목록 없는 요청을 막는다 — `ec2:DeleteTags`는 Tags를 주지 않으면 자원의 모든 태그를 지우는데 그때 aws:TagKeys가 없어 `ForAnyValue` Deny가 걸리지 않는다
    for who, doc in (("delete", dele), ("tag", tag), ("student", stu)):
        if not _deny_covers(doc, UNTAG_ACTIONS, "Null", "aws:TagKeys", "true"):
            v.append(f"UNTAG-NOKEYS: {who} 정책에 키 목록 없는 태그 삭제 요청을 막는 Deny가 없다")
    return v


@pytest.fixture(scope="module")
def docs(template):
    return resolved(template)


# ---------- 단일 원본·구조 ----------
def test_the_template_file_is_exactly_what_the_generator_makes_from_the_policy_files(gen):
    assert gen.ORG_OUT_FILE.read_text(encoding="utf-8") == gen.render_org()        # 정책 JSON을 고치고 `--target org --write`를 안 했거나 템플릿을 손으로 고쳤다면 여기서 실패한다


def test_the_generator_is_deterministic_and_the_cli_checks_both_targets(gen):
    assert gen.render_org() == gen.render_org() and gen.build_org() == gen.build_org()
    assert gen.main(["--target", "org", "--check"]) == 0
    assert gen.main(["--check"]) == 0                                                  # 기본(시작용) 동작은 그대로다 — `--target`을 안 쓰면 지금까지처럼 시작용을 본다


def test_the_resolved_policies_equal_the_policy_json_sources_with_only_placeholders_replaced(gen, template):
    """역할 정책을 풀면 저장소 정책 JSON을 자리표시만 바꿔 읽은 것과 같다 — 템플릿 안에서 정책이 몰래 달라지지 않는다."""
    def fill(text: str) -> str:
        return re.sub(r"\$\{(TagPrefix|ExternalId|BrokerPrincipalArn|AWS::AccountId)\}", lambda m: PARAMS[m.group(1)], text)
    r = resolved(template)
    for rid, key in (("ReadRole", "read"), ("DeleteRole", "delete"), ("TagRole", "tag")):
        policy_file, trust_file = gen.ORG_POLICY_FILES[rid]
        assert r[key]["policy"] == json.loads(fill((gen.POLICY_DIR / policy_file).read_text(encoding="utf-8")))
        assert r[key]["trust"] == json.loads(fill((gen.POLICY_DIR / trust_file).read_text(encoding="utf-8")))
    assert r["student"] == json.loads(fill((gen.POLICY_DIR / gen.ORG_STUDENT_FILE).read_text(encoding="utf-8")))


def test_parameters_are_external_id_tag_prefix_broker_and_the_deploy_switch_with_safe_defaults(template):
    params = template["Parameters"]
    assert set(params) == {"ExternalId", "TagPrefix", "BrokerPrincipalArn", "EnableDeploy"}
    assert params["TagPrefix"]["Default"] == "cpc-"
    assert "Default" not in params["ExternalId"] and "Default" not in params["BrokerPrincipalArn"]      # 기본값이 없으면 빠뜨린 스택 생성이 실패한다(실패-폐쇄) — 고정 External ID·브로커가 템플릿에 박히지 않는다
    assert params["ExternalId"]["MinLength"] >= 16 and re.fullmatch(params["ExternalId"]["AllowedPattern"], "x" * 16)
    assert not re.fullmatch(params["ExternalId"]["AllowedPattern"], "short")
    assert not re.fullmatch(params["BrokerPrincipalArn"]["AllowedPattern"], "*") and not re.fullmatch(params["BrokerPrincipalArn"]["AllowedPattern"], "arn:aws:iam::*:root")
    assert re.fullmatch(params["BrokerPrincipalArn"]["AllowedPattern"], "arn:aws:iam::" + "1" * 12 + ":role/broker")      # 시험용 모양 확인(파일에는 12자리 숫자를 쓰지 않는다)
    assert re.fullmatch(params["TagPrefix"]["AllowedPattern"], "cpc-") and not re.fullmatch(params["TagPrefix"]["AllowedPattern"], "aws:")
    assert "<서비스 브로커 계정 번호>" in params["BrokerPrincipalArn"]["Description"]                      # 자리표시값은 설명에만 있다


def test_broker_principal_accepts_only_a_role_arn_never_a_whole_account(template):
    """자동 리뷰 #397 필수 보완 ①: `...:root`는 그 계정 전체(External ID와 AssumeRole 권한이 있는 다른 주체 포함)를 신뢰한다 — 특정 브로커 역할만 받는다."""
    pat = template["Parameters"]["BrokerPrincipalArn"]["AllowedPattern"]
    acct = "1" * 12                                                                        # 시험용 모양(파일에는 12자리 숫자를 쓰지 않는다)
    ok = [f"arn:aws:iam::{acct}:role/broker", f"arn:aws:iam::{acct}:role/path/to/broker", f"arn:aws:iam::{acct}:role/aws-reserved/sso.amazonaws.com/x_Y+=,.@-1"]
    bad = [f"arn:aws:iam::{acct}:root", f"arn:aws:iam::{acct}:role/", f"arn:aws:iam::{acct}:role//x", f"arn:aws:iam::{acct}:role/x/", f"arn:aws:iam::{acct}:role/*",
           f"arn:aws:iam::{acct}:role/a*b", f"arn:aws:iam::{acct}:role/${{aws:username}}", f"arn:aws:iam::{acct}:user/broker", f"arn:aws:iam::{acct}:Root", f"arn:aws:iam::{acct}:ROOT",
           f"arn:aws:iam::{acct}:role/broker\n", f"arn:aws:iam::{acct}:role/x:root", "arn:aws:iam::*:root", acct, "*",
           f"arn:aws-cn:iam::{acct}:role/broker", f"arn:aws-us-gov:iam::{acct}:role/broker",    # 이 템플릿은 `arn:aws:` 파티션만 쓴다(다른 파티션은 정책 ARN도 어긋난다) — 거부가 기본
           f"arn:aws:iam::{acct[:-1]}:role/broker", f"arn:aws:iam::{acct}1:role/broker"]
    assert [a for a in ok if not re.fullmatch(pat, a)] == []
    assert [a for a in bad if re.fullmatch(pat, a)] == []
    assert "root" not in pat and "role/" in pat


def test_outputs_are_the_role_arns_and_the_template_version(template, gen):
    out = template["Outputs"]
    assert set(out) == {"ReadRoleArn", "DeleteRoleArn", "TagRoleArn", "DeployRoleArn", "TemplateVersion"}
    assert [out[k]["Value"] for k in ("ReadRoleArn", "DeleteRoleArn", "TagRoleArn")] == [{"Fn::GetAtt": [rid, "Arn"]} for rid in ("ReadRole", "DeleteRole", "TagRole")]
    assert out["TemplateVersion"]["Value"] == gen.ORG_TEMPLATE_VERSION == "org-setup-v08"
    for rid in ("ReadRole", "DeleteRole", "TagRole", "DeployRole", "ServerRole"):
        assert template["Resources"][rid]["Properties"]["Tags"] == [{"Key": {"Fn::Sub": "${TagPrefix}template-version"}, "Value": gen.ORG_TEMPLATE_VERSION}]


def test_only_roles_and_one_unattached_managed_policy_no_billable_or_overwriting_resources(template):
    types = {rid: r["Type"] for rid, r in template["Resources"].items()}
    assert types == {"ReadRole": "AWS::IAM::Role", "DeleteRole": "AWS::IAM::Role", "TagRole": "AWS::IAM::Role", "StudentPolicy": "AWS::IAM::ManagedPolicy",
                     "DeployRole": "AWS::IAM::Role", "ServerRole": "AWS::IAM::Role", "ServerInstanceProfile": "AWS::IAM::InstanceProfile"}
    props = template["Resources"]["StudentPolicy"]["Properties"]
    assert not {"Users", "Groups", "Roles"} & set(props)                              # 누구에게도 붙이지 않는다 — 붙이는 것은 기관 관리자의 몫
    for rid in ("ReadRole", "DeleteRole", "TagRole", "DeployRole", "ServerRole"):
        p = template["Resources"][rid]["Properties"]
        assert p["MaxSessionDuration"] == 3600 and len(p["Policies"]) == 1 and "ManagedPolicyArns" not in p and "PermissionsBoundary" not in p


def test_the_template_holds_no_account_number_secret_or_placeholder_and_fits_cloudformation_limits(template, gen):
    body = gen.ORG_OUT_FILE.read_text(encoding="utf-8")
    assert "<ACCT>" not in body and not re.search(r"(?<!\d)\d{12}(?!\d)", body)         # 계정 번호는 스택이 채운다(AWS::AccountId)·브로커 주체는 입력이다
    assert len(body.encode("utf-8")) <= 51_200                                          # 명령·API로 본문을 직접 넘길 때의 한도(S3를 거치면 1MB)
    assert len(template["Description"].encode("utf-8")) <= 1_024
    r = resolved(template)
    for key in ("read", "delete", "tag"):
        assert len(json.dumps(r[key]["policy"], separators=(",", ":"))) <= 10_240       # 역할 인라인 정책 합계 한도
        assert len(json.dumps(r[key]["trust"], separators=(",", ":"))) <= 2_048         # 신뢰 정책 한도(기본 2,048자)
    real = resolved(template, {**PARAMS, "AWS::AccountId": "123456789012"})              # 계정 번호는 실제로 12자리다 — 「ACCOUNT」(7자)로 재면 22곳에서 110자를 덜 센다
    assert len(json.dumps(real["student"], separators=(",", ":"))) <= 6_144             # 고객 관리형 정책 한도(기본 접두어 `cpc-`)


def test_every_tag_prefix_the_parameter_accepts_keeps_the_student_policy_under_the_limit(template):
    """접두어는 학생 정책에 여러 번 들어간다 — 받는 접두어 중 가장 긴 것으로도 한도(6,144자) 안이어야 한다(PR #397 자동 리뷰 `688fe453`: 당시 학생 정책 v01은 7자부터 6,150자)."""
    pat = template["Parameters"]["TagPrefix"]["AllowedPattern"]
    accepted = [n for n in range(2, 65) if re.fullmatch(pat, "a" + "b" * (n - 2) + "-")]
    assert accepted and max(accepted) == 6 and min(accepted) == 3                        # 3~6자(ConstraintDescription과 같다)
    assert "3~6자" in template["Parameters"]["TagPrefix"]["ConstraintDescription"]
    for n in accepted:
        prefix = "a" + "b" * (n - 2) + "-"
        real = resolved(template, {**PARAMS, "TagPrefix": prefix, "AWS::AccountId": "123456789012"})
        assert len(json.dumps(real["student"], separators=(",", ":"))) <= 6_144, prefix


def test_iam_descriptions_use_only_characters_iam_accepts(template):
    bad = [rid for rid, res in template["Resources"].items() if not re.fullmatch(r"[\t\n\r -~¡-ÿ]*", res["Properties"].get("Description", ""))]
    assert bad == [], bad                                                               # IAM은 라틴 문자만 받는다(한글이면 스택 생성이 실패한다, cfn-lint E3031)


def test_the_tag_prefix_is_a_parameter_everywhere_not_a_baked_in_value(template):
    other = dict(PARAMS, TagPrefix="acme-")
    r = resolved(template, other)
    text = json.dumps(r)
    assert "acme-owner" in text and "cpc-" not in text                                   # 접두어를 바꾸면 조건 키·값이 모두 따라간다 — 굳어진 `cpc-owner`가 없다


def test_session_tag_and_scope_names_match_what_the_code_already_uses(docs):
    # 삭제 자격의 기존 표현(D-117 ① (가)): 세션 태그 키 `provision-id`(aws_session.py:198)와 허용 범위 env=test(provision.py:287 `scope`)
    assert SESSION_TAG_KEY == "provision-id" and ProvisionPolicy().scope == ("env", "test")
    st = _stmts(docs["delete"]["policy"], "Allow")[0]["Condition"]["StringEquals"]
    assert st["aws:ResourceTag/" + ProvisionPolicy().scope[0]] == ProvisionPolicy().scope[1]
    assert st["aws:ResourceTag/" + SESSION_TAG_KEY] == "${aws:PrincipalTag/" + SESSION_TAG_KEY + "}"


def test_the_generator_refuses_an_unknown_placeholder_instead_of_guessing(gen, monkeypatch):
    original = gen._load
    for bad in ("${Bogus}", "<ACCT>"):
        def with_bad(name, _bad=bad):
            doc = original(name)
            if name == gen.ORG_STUDENT_FILE:
                doc["Statement"][0]["Sid"] = "X" + _bad
            return doc
        monkeypatch.setattr(gen, "_load", with_bad)
        with pytest.raises(ValueError, match="자리표시"):
            gen.build_org()
    monkeypatch.setattr(gen, "_load", original)


# ---------- 정책 조건 ----------
def test_the_real_template_has_no_violations(docs):
    assert violations(docs) == []


def test_delete_role_needs_env_plan_and_owner_match_on_every_delete_and_denies_owner_tag_changes(docs):
    dele = docs["delete"]["policy"]
    expect = {"aws:ResourceTag/env": "test", PLAN_TAG: PLAN_VAR, "aws:ResourceTag/cpc-owner": "${aws:PrincipalTag/cpc-owner}"}
    allows = _stmts(dele, "Allow")
    assert {a for s in allows for a in _acts(s)} == DELETE_ACTIONS
    assert all(s["Condition"] == {"StringEquals": expect} for s in allows)               # 세 조건이 한 StringEquals 안에 있다 = 모두 만족해야 허용
    assert not {a for s in allows for a in _acts(s)} & TAG_WRITE_ACTIONS                 # 삭제 역할은 태그를 쓸 수 없다


def test_read_role_cannot_write_tags_and_only_the_documented_statement_uses_resource_star(docs):
    read = docs["read"]["policy"]
    star = [s["Sid"] for s in _stmts(read, "Allow") if "*" in _l(s["Resource"])]
    assert star == ["ReadInventoryWithoutResourceLevel", "ReadDeletionEvidenceWithoutResourceLevel"] and all(("read", sid) in STAR_ALLOWED for sid in star)
    assert all(READ_VERB.match(a) for s in _stmts(read, "Allow") for a in _acts(s))


def test_the_design_document_names_every_statement_that_allows_resource_star(template):
    """기관 관리자가 승인 전에 읽는 목록이다. 배포 부분까지 템플릿 전체를 풀어 센다."""
    star = {}
    for rid, res in template["Resources"].items():
        props = res["Properties"]
        for body in [p["PolicyDocument"] for p in props.get("Policies", [])] + [props[k] for k in ("PolicyDocument",) if k in props]:
            for st in _stmts(_doc(body), "Allow"):
                if "*" in _l(st.get("Resource", [])):
                    star[st["Sid"]] = (rid, res.get("Condition"), len(_acts(st)))
    assert star == {"ReadInventoryWithoutResourceLevel": ("ReadRole", None, 20), "ReadDeletionEvidenceWithoutResourceLevel": ("ReadRole", None, 3),
                    "ReadForDeployAndRecheck": ("DeployRole", "DeployEnabled", 11), "RegisterWithSystemsManager": ("ServerRole", "DeployEnabled", 5)}
    text = (REPO / "docs/02_technical-design/기관-설정-템플릿-초안-20261219.md").read_text(encoding="utf-8")
    (line,) = [l for l in text.splitlines() if l.startswith("- 보장: ")]
    assert [sid for sid in star if f"`{sid}`" not in line] == []


def test_tag_role_writes_only_the_service_keys_and_never_owner_env_or_plan(docs):
    tag = docs["tag"]["policy"]
    for st in _stmts(tag, "Allow"):
        assert set(st["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"]) == TAG_ROLE_KEYS
        assert not TAG_ROLE_KEYS & {"cpc-owner", "env", "provision-id"}
    assert _deny_covers(tag, TAG_WRITE_ACTIONS, "ForAnyValue:StringEqualsIgnoreCase", "aws:TagKeys", ["cpc-owner", "env", "provision-id"])


def test_no_policy_allows_a_wildcard_action_or_the_whole_account(docs):
    for who in ("read", "delete", "tag"):
        for kind in ("policy", "trust"):
            for st in docs[who][kind]["Statement"]:
                assert not any("*" in a for a in _acts(st)), (who, kind, st["Sid"])
    for st in docs["student"]["Statement"]:
        assert not any("*" in a for a in _acts(st)), st["Sid"]
        if st["Effect"] == "Allow":
            assert "*" not in _l(st["Resource"]), st["Sid"]


def test_cfn_lint_finds_no_errors_or_warnings_in_the_template(gen):
    assert lint_all is not None, "cfn-lint가 없다 — `cd code/server_guard && pip install -r requirements.txt`를 다시 실행한다(requirements.txt에 고정돼 있다)"
    problems = [(m.rule.id, m.linenumber, m.message[:90]) for m in lint_all(gen.ORG_OUT_FILE.read_text(encoding="utf-8")) if not m.rule.id.startswith("I")]
    assert problems == [], problems                                                      # 정보(I) 등급(하드코딩된 `arn:aws:` 파티션 등)은 기존 시작용 시험과 같이 제외한다


def test_cfn_lint_really_flags_what_aws_would_refuse(template):
    assert lint_all is not None
    bad = copy.deepcopy(template)
    bad["Resources"]["ReadRole"]["Properties"]["Description"] = "읽기 역할"
    bad["Resources"]["ReadRole"]["Properties"]["Bogus"] = 1
    ids = {m.rule.id for m in lint_all(json.dumps(bad)) if not m.rule.id.startswith("I")}
    assert {"E3031", "E3002"} <= ids, ids


# ---------- 변조 시험: 조건 하나를 지우면 위 검사가 실패한다 ----------
def _drop_condition(doc, sids_prefix, op, key):
    for st in doc["Statement"]:
        if st["Sid"].startswith(sids_prefix) and st["Effect"] == "Allow":
            st["Condition"][op].pop(key, None)


def _remove_statement(doc, sid):
    doc["Statement"] = [s for s in doc["Statement"] if s["Sid"] != sid]


def _m_delete_env(r): _drop_condition(r["delete"]["policy"], "Delete", "StringEquals", "aws:ResourceTag/env")
def _m_delete_plan(r): _drop_condition(r["delete"]["policy"], "Delete", "StringEquals", PLAN_TAG)
def _m_delete_owner(r): _drop_condition(r["delete"]["policy"], "Delete", "StringEquals", "aws:ResourceTag/cpc-owner")
def _m_delete_owner_one_statement(r): r["delete"]["policy"]["Statement"][3]["Condition"]["StringEquals"].pop("aws:ResourceTag/cpc-owner")     # 한 자원 종류만 빠뜨려도 잡는다
def _m_delete_owner_deny(r): _remove_statement(r["delete"]["policy"], "DenyChangingOrRemovingOwnerTag")
def _m_delete_owner_deny_narrowed(r): next(x for x in r["delete"]["policy"]["Statement"] if x["Sid"] == "DenyChangingOrRemovingOwnerTag")["Action"] = ["ec2:DeleteTags"]                                   # Deny 대상 동작을 줄여도 잡는다
def _m_delete_null_deny(r): _remove_statement(r["delete"]["policy"], "DenyDeleteWithoutOwnerSessionTag")
def _m_delete_mismatch_deny(r): _remove_statement(r["delete"]["policy"], "DenyDeleteOfOtherPlansResources")
def _m_delete_trust_external_id(r): r["delete"]["trust"]["Statement"][0]["Condition"]["StringEquals"].pop("sts:ExternalId")
def _m_read_trust_external_id(r): r["read"]["trust"]["Statement"][0].pop("Condition")
def _m_tag_trust_external_id(r): r["tag"]["trust"]["Statement"][0]["Condition"]["StringEquals"]["sts:ExternalId"] = "fixed-value"
def _m_trust_principal_star(r): r["delete"]["trust"]["Statement"][0]["Principal"] = {"AWS": "*"}
def _drop_source_identity(who): return lambda r: _remove_statement(r[who]["trust"], "BrokerMaySetSourceIdentity")
def _m_source_identity_principal_root(r): r["read"]["trust"]["Statement"][-1]["Principal"] = {"AWS": "arn:aws:iam::BROKER-ACCOUNT:root"}
def _m_source_identity_widened(r): r["tag"]["trust"]["Statement"][-1]["Action"] = "sts:*"
def _m_read_tag_write(r): r["read"]["policy"]["Statement"][1]["Action"].append("ec2:CreateTags")
def _m_read_tag_deny(r): _remove_statement(r["read"]["policy"], "DenyAnyTagWrite")
def _m_tag_owner_write(r): [s["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"].append("cpc-owner") for s in r["tag"]["policy"]["Statement"] if s["Effect"] == "Allow"]
def _m_tag_env(r): _drop_condition(r["tag"]["policy"], "Tag", "StringEquals", "aws:ResourceTag/env")
def _m_tag_plan(r): _drop_condition(r["tag"]["policy"], "Tag", "StringEquals", PLAN_TAG)
def _m_tag_owner_match(r): _drop_condition(r["tag"]["policy"], "Tag", "StringEquals", "aws:ResourceTag/cpc-owner")
def _m_tag_key_deny(r): _remove_statement(r["tag"]["policy"], "DenyWritingOwnerEnvOrPlanTag")
def _m_wildcard_action(r): r["delete"]["policy"]["Statement"][0]["Action"] = ["*"]
def _m_wildcard_service_action(r): r["tag"]["policy"]["Statement"][0]["Action"] = ["ec2:*"]
def _m_wildcard_resource(r): r["delete"]["policy"]["Statement"][0]["Resource"] = "*"
def _m_student_create_deny(r): _remove_statement(r["student"], "DenyCreateWithoutOwnerTag")
def _m_student_remove_deny(r): _remove_statement(r["student"], "DenyOwnerTagRemovalOrUserTagging")
def _m_student_others_deny(r): _remove_statement(r["student"], "DenyTaggingResourcesOwnedBySomeoneElse")
def _stu(r, sid): return next(st for st in r["student"]["Statement"] if st["Sid"] == sid)
def _m_student_own_condition(r): _stu(r, "ChangeTagsOnlyOfOwnResources")["Condition"] = {"StringEquals": {}}
def _m_student_envplan_deny(r): _remove_statement(r["student"], "DenyWritingServiceOnlyTags")
def _m_student_envplan_deny_narrowed(r): _stu(r, "DenyWritingServiceOnlyTags")["Condition"]["ForAnyValue:StringEqualsIgnoreCase"]["aws:TagKeys"].remove("provision-id")
def _m_student_nonec2_create_time_allow(r): r["student"]["Statement"].append({"Sid": "TagOthersAtCreation", "Effect": "Allow", "Action": ["rds:AddTagsToResource", "lambda:TagResource", "logs:TagResource"],
                                                                        "Resource": ["arn:aws:rds:*:ACCOUNT:db:*"], "Condition": {"StringEquals": {"aws:RequestTag/cpc-owner": "${aws:PrincipalTag/cpc-owner}"}}})
def _m_student_ec2_allow_without_create_action(r): _stu(r, "TagEc2AtCreationWithOwnTag")["Condition"]["StringEquals"].pop("ec2:CreateAction")
def _m_student_lifecycle_deny(r): _remove_statement(r["student"], "DenyWritingServiceOnlyTags")
def _m_student_without(key): return lambda r: _stu(r, "DenyWritingServiceOnlyTags")["Condition"]["ForAnyValue:StringEqualsIgnoreCase"]["aws:TagKeys"].remove(key)
def _case_sensitive(who, sid):
    def mutate(r):
        doc = r[who]["policy"] if who != "student" else r["student"]
        st = next(x for x in doc["Statement"] if x["Sid"] == sid)
        st["Condition"] = {("ForAnyValue:StringEquals" if k == "ForAnyValue:StringEqualsIgnoreCase" else k): v for k, v in st["Condition"].items()}
    return mutate
def _drop_untag_deny(who):
    return lambda r: _remove_statement(r[who]["policy"] if who != "student" else r["student"], "DenyRemovingTagsWithoutKeyList")
def _narrow_untag_deny(r): next(x for x in r["student"]["Statement"] if x["Sid"] == "DenyRemovingTagsWithoutKeyList")["Action"] = ["rds:RemoveTagsFromResource"]
def _m_student_claim_deny(r): _remove_statement(r["student"], "DenyClaimingResourcesWithoutOwnerTag")
def _m_student_claim_deny_without_create_action(r): _stu(r, "DenyClaimingResourcesWithoutOwnerTag")["Condition"]["Null"].pop("ec2:CreateAction")
def _m_student_claim_deny_narrowed(r): _stu(r, "DenyClaimingResourcesWithoutOwnerTag")["Action"] = ["ec2:CreateTags"]
def _m_student_create_one_action_missing(r): r["student"]["Statement"] = [s for s in r["student"]["Statement"] if s["Sid"] != "DenyCreateWithoutOwnerTagSnapshotOrSg"]   # 문장 하나(동작 둘)만 빠져도 잡는다
def _m_student_createvalue_deny(r): r["student"]["Statement"] = [s for s in r["student"]["Statement"] if not s["Sid"].startswith("DenyCreateWithSomeoneElsesOwnerTag")]
def _m_student_runinstances_sg(r): _stu(r, "DenyCreateWithoutOwnerTag")["Resource"].append("arn:aws:ec2:*:ACCOUNT:security-group/*")   # 지적된 원래 모양
def _m_student_snapshot_source_volume(r): _stu(r, "DenyCreateWithSomeoneElsesOwnerTagSnapshotOrSg")["Resource"].append("arn:aws:ec2:*:ACCOUNT:volume/*")
def _m_student_createvolume_source_snapshot(r): _stu(r, "DenyCreateWithoutOwnerTag")["Resource"].append("arn:aws:ec2:*::snapshot/*")
def _m_student_create_drop_snapshot_target(r):                            # 동작은 두고 대상에서 스냅샷만 뺌 — 스냅샷 생성에 Deny가 안 걸린다
    for sid in ("DenyCreateWithoutOwnerTagSnapshotOrSg", "DenyCreateWithSomeoneElsesOwnerTagSnapshotOrSg"):
        _stu(r, sid)["Resource"] = [a for a in _stu(r, sid)["Resource"] if "snapshot/" not in a]
def _m_student_create_drop_instance_target(r): _stu(r, "DenyCreateWithoutOwnerTag")["Resource"] = [a for a in _stu(r, "DenyCreateWithoutOwnerTag")["Resource"] if "instance/" not in a]
def _m_student_create_star(r): _stu(r, "DenyCreateWithoutOwnerTag")["Resource"] = "*"
def _m_student_create_merged_back(r):                                   # 고치기 전 모양: 두 문장을 하나로 합침
    a, b = _stu(r, "DenyCreateWithoutOwnerTag"), _stu(r, "DenyCreateWithoutOwnerTagSnapshotOrSg")
    a["Action"] = _l(a["Action"]) + _l(b["Action"]); a["Resource"] = _l(a["Resource"]) + _l(b["Resource"])
def _drop_action(who, sid, *actions):
    def mutate(r):
        doc = r[who]["policy"] if who != "student" else r["student"]
        st = next(x for x in doc["Statement"] if x["Sid"] == sid)
        st["Action"] = [a for a in _l(st["Action"]) if a not in actions]
    return mutate
_m_student_iam_user_deny = _drop_action("student", "DenyOwnerTagRemovalOrUserTagging", "iam:TagUser", "iam:UntagUser")
def _m_backup_deny_conditional(r): next(x for x in r["delete"]["policy"]["Statement"] if x["Sid"] == "DenyRemovingBackupsOrTheirLock")["Condition"] = {"StringEquals": {"aws:ResourceTag/env": "test"}}
def _m_delete_snapshot_allowed_again(r): r["delete"]["policy"]["Statement"][1]["Action"].append("ec2:DeleteSnapshot")
def _m_student_attach_condition_flipped(r): _stu(r, "DenyAttachingLockedVolume")["Condition"]["Null"]["aws:ResourceTag/delete-lock"] = "true"
_m_student_iam_user_deny_narrowed = _drop_action("student", "DenyOwnerTagRemovalOrUserTagging", "iam:UntagUser")
def _m_student_allow_create(r): r["student"]["Statement"].append({"Sid": "X", "Effect": "Allow", "Action": ["ec2:RunInstances"], "Resource": ["arn:aws:ec2:*:ACCOUNT:instance/*"]})


MUTATIONS = [
    ("삭제 역할: 백업 제거 Deny에서 스냅샷 삭제 빼기", _drop_action("delete", "DenyRemovingBackupsOrTheirLock", "ec2:DeleteSnapshot"), "DEL-BACKUP"),
    ("삭제 역할: 백업 제거 Deny에서 잠금 해제 빼기", _drop_action("delete", "DenyRemovingBackupsOrTheirLock", "ec2:UnlockSnapshot"), "DEL-BACKUP"),
    ("삭제 역할: 백업 제거 Deny에서 잠금 변경 빼기", _drop_action("delete", "DenyRemovingBackupsOrTheirLock", "ec2:LockSnapshot"), "DEL-BACKUP"),
    ("삭제 역할: 백업 제거 Deny에서 DB 스냅샷 빼기", _drop_action("delete", "DenyRemovingBackupsOrTheirLock", "rds:DeleteDBSnapshot"), "DEL-BACKUP"),
    ("삭제 역할: 백업 제거 Deny에 조건 추가", _m_backup_deny_conditional, "DEL-BACKUP"),
    ("삭제 역할: 스냅샷 삭제를 다시 허용", _m_delete_snapshot_allowed_again, "DEL-ACTIONS"),
    ("학생: 백업 잠금 Deny에서 잠금 변경 빼기", _drop_action("student", "DenyChangingBackupLock", "ec2:LockSnapshot"), "STU-BACKUPLOCK"),
    ("학생: 백업 잠금 Deny에서 잠금 해제 빼기", _drop_action("student", "DenyChangingBackupLock", "ec2:UnlockSnapshot"), "STU-BACKUPLOCK"),
    ("학생: 잠긴 볼륨 붙이기 Deny 제거", lambda r: _remove_statement(r["student"], "DenyAttachingLockedVolume"), "STU-ATTACH"),
    ("학생: 잠긴 볼륨 붙이기 조건을 반대로", _m_student_attach_condition_flipped, "STU-ATTACH"),
    ("삭제 역할: env=test 조건 제거", _m_delete_env, "DEL-ENV"),
    ("삭제 역할: 계획 태그 조건 제거", _m_delete_plan, "DEL-PLAN"),
    ("삭제 역할: owner 태그 조건 제거", _m_delete_owner, "DEL-OWNER"),
    ("삭제 역할: 한 문장에서만 owner 조건 제거", _m_delete_owner_one_statement, "DEL-OWNER"),
    ("삭제 역할: owner 태그 변경 Deny 제거", _m_delete_owner_deny, "DEL-OWNERDENY"),
    ("삭제 역할: owner Deny 대상 동작 축소", _m_delete_owner_deny_narrowed, "DEL-OWNERDENY"),
    ("삭제 역할: 세션 owner 태그 없음 Deny 제거", _m_delete_null_deny, "DEL-NULLDENY"),
    ("삭제 역할: 계획 태그 불일치 Deny 제거", _m_delete_mismatch_deny, "DEL-MISMATCHDENY"),
    ("삭제 역할 신뢰: External ID 조건 제거", _m_delete_trust_external_id, "External ID"),
    ("읽기 역할 신뢰: 조건 전체 제거", _m_read_trust_external_id, "External ID"),
    ("태그 역할 신뢰: External ID를 고정값으로", _m_tag_trust_external_id, "External ID"),
    ("신뢰 주체를 *로", _m_trust_principal_star, "신뢰 주체"),
    ("읽기 역할 신뢰: 소스 신원 허용 제거", _drop_source_identity("read"), "read-trust: 소스 신원"),
    ("삭제 역할 신뢰: 소스 신원 허용 제거", _drop_source_identity("delete"), "delete-trust: 소스 신원"),
    ("태그 역할 신뢰: 소스 신원 허용 제거", _drop_source_identity("tag"), "tag-trust: 소스 신원"),
    ("소스 신원 허용 주체를 브로커 계정 전체로", _m_source_identity_principal_root, "신뢰 주체"),
    ("소스 신원 허용 동작을 sts:* 로", _m_source_identity_widened, "신뢰 동작에 와일드카드"),
    ("읽기 역할: 태그 쓰기 허용 추가", _m_read_tag_write, "READ-TAGWRITE"),
    ("읽기 역할: 태그 쓰기 Deny 제거", _m_read_tag_deny, "READ-NODENY"),
    ("태그 역할: owner 키 쓰기 허용 추가", _m_tag_owner_write, "TAG-KEYS"),
    ("태그 역할: env=test 조건 제거", _m_tag_env, "TAG-ENV"),
    ("태그 역할: 계획 태그 조건 제거", _m_tag_plan, "TAG-PLAN"),
    ("태그 역할: owner 일치 조건 제거", _m_tag_owner_match, "TAG-OWNER"),
    ("태그 역할: owner·env·계획 키 Deny 제거", _m_tag_key_deny, "TAG-KEYDENY"),
    ("동작 *를 추가(삭제 역할)", _m_wildcard_action, "와일드카드"),
    ("동작 ec2:*를 추가(태그 역할)", _m_wildcard_service_action, "와일드카드"),
    ("자원 *를 추가(삭제 역할)", _m_wildcard_resource, "Resource *"),
    ("학생: 소유 태그 없는 생성 Deny 제거", _m_student_create_deny, "STU-CREATE"),
    ("학생: 소유 태그 삭제 Deny 제거", _m_student_remove_deny, "STU-REMOVE"),
    ("학생: 남의 자원 태그 쓰기 Deny 제거", _m_student_others_deny, "STU-OTHERS"),
    ("학생: 자기 자원 조건 제거", _m_student_own_condition, "STU-ALLOWCLAIM"),
    ("학생: 생성 허용 추가", _m_student_allow_create, "STU-ALLOW"),
    ("학생: env·provision-id 태그 쓰기 Deny 제거", _m_student_envplan_deny, "STU-ENVPLAN"),
    ("학생: provision-id만 Deny에서 빼기", _m_student_envplan_deny_narrowed, "STU-ENVPLAN"),
    ("학생: 비EC2 태그 쓰기를 생성 시점 조건 없이 owner로 허용", _m_student_nonec2_create_time_allow, "STU-ALLOWCLAIM"),
    ("학생: EC2 태그 허용에서 CreateAction 조건 제거", _m_student_ec2_allow_without_create_action, "STU-ALLOWCLAIM"),
    ("학생: 연장·유지·잠금 키 Deny 제거", _m_student_lifecycle_deny, "STU-LIFECYCLE"),
    ("학생: expires를 Deny에서 빼기", _m_student_without("expires"), "STU-LIFECYCLE: 학생이 expires"),
    ("학생: keep을 Deny에서 빼기", _m_student_without("keep"), "STU-LIFECYCLE: 학생이 keep"),
    ("학생: delete-lock을 Deny에서 빼기", _m_student_without("delete-lock"), "STU-LIFECYCLE: 학생이 delete-lock"),
    ("학생: 백업 태그를 Deny에서 빼기", _m_student_without("cleanup-request-id"), "STU-LIFECYCLE: 학생이 cleanup-request-id"),
    ("학생: env·계획 키 Deny를 대소문자 구분 비교로", _case_sensitive("student", "DenyWritingServiceOnlyTags"), "STU-ENVPLAN"),
    ("학생: 수명 키 Deny를 대소문자 구분 비교로", _case_sensitive("student", "DenyWritingServiceOnlyTags"), "STU-LIFECYCLE"),
    ("학생: owner 삭제 Deny를 대소문자 구분 비교로", _case_sensitive("student", "DenyOwnerTagRemovalOrUserTagging"), "STU-REMOVE"),
    ("학생: owner 값 Deny를 대소문자 구분 비교로", _case_sensitive("student", "DenyWritingOwnerTagValueOtherThanOwn"), "STU-OVERWRITE"),
    ("삭제 역할: owner Deny를 대소문자 구분 비교로", _case_sensitive("delete", "DenyChangingOrRemovingOwnerTag"), "DEL-OWNERDENY"),
    ("태그 역할: owner·env·계획 Deny를 대소문자 구분 비교로", _case_sensitive("tag", "DenyWritingOwnerEnvOrPlanTag"), "TAG-KEYDENY"),
    ("학생: 키 목록 없는 태그 삭제 Deny 제거", _drop_untag_deny("student"), "UNTAG-NOKEYS: student"),
    ("태그 역할: 키 목록 없는 태그 삭제 Deny 제거", _drop_untag_deny("tag"), "UNTAG-NOKEYS: tag"),
    ("삭제 역할: 키 목록 없는 태그 삭제 Deny 제거", _drop_untag_deny("delete"), "UNTAG-NOKEYS: delete"),
    ("학생: 키 목록 없는 태그 삭제 Deny 대상 동작 축소", _narrow_untag_deny, "UNTAG-NOKEYS: student"),
    ("학생: 소유 태그 없는 기존 자원 소유권 주장 Deny 제거", _m_student_claim_deny, "STU-CLAIM"),
    ("학생: 소유권 주장 Deny에서 CreateAction 조건 제거", _m_student_claim_deny_without_create_action, "STU-CLAIM"),
    ("학생: 소유권 주장 Deny 대상 동작 축소", _m_student_claim_deny_narrowed, "STU-CLAIM"),
    ("학생: 생성 Deny에서 동작 하나(CreateSnapshot) 빠짐", _m_student_create_one_action_missing, "STU-CREATE"),
    ("학생: 남의 소유 태그로 생성 Deny 제거", _m_student_createvalue_deny, "STU-CREATEVALUE"),
    ("학생: RunInstances 요청 태그 Deny에 보안 그룹 포함", _m_student_runinstances_sg, "STU-REQTAG-SCOPE"),
    ("학생: CreateSnapshot 요청 태그 Deny에 원본 볼륨 포함", _m_student_snapshot_source_volume, "STU-REQTAG-SCOPE"),
    ("학생: CreateVolume 요청 태그 Deny에 원본 스냅샷 포함", _m_student_createvolume_source_snapshot, "STU-REQTAG-SCOPE"),
    ("학생: 생성 Deny 두 문장을 고치기 전처럼 하나로 합침", _m_student_create_merged_back, "STU-REQTAG-SCOPE"),
    ("학생: 요청 태그 Deny 대상을 * 로", _m_student_create_star, "STU-REQTAG-SCOPE"),
    ("학생: IAM 사용자 소유 태그 Deny 제거", _m_student_iam_user_deny, "STU-IAMUSER"),
    ("학생: IAM 사용자 소유 태그 Deny에서 UntagUser 빼기", _m_student_iam_user_deny_narrowed, "STU-IAMUSER"),
    ("학생: 스냅샷·보안 그룹 생성 Deny 두 문장에서 스냅샷 대상만 빼기", _m_student_create_drop_snapshot_target, "STU-CREATE-TARGET"),
    ("학생: 태그 없는 생성 Deny에서 인스턴스 대상만 빼기", _m_student_create_drop_instance_target, "STU-CREATE-TARGET"),
]


@pytest.mark.parametrize("label,mutate,marker", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_removing_or_widening_one_condition_makes_the_checks_fail(template, label, mutate, marker):
    r = resolved(template)
    mutate(r)
    found = violations(r)
    assert found and any(marker in line for line in found), (label, found)


def test_at_least_eight_distinct_mutation_kinds_are_pinned():
    assert len({marker for _, _, marker in MUTATIONS}) >= 8


def test_read_role_reads_inline_and_attached_policies_of_the_template_roles_only(docs):
    """v02(연결 점검, 12-22), v04(배포 부분): 읽기 역할의 정책 조회 권한은 이 템플릿의 역할에만 — 계정의 다른 역할(`role/*`) 정책은 읽지 않는다."""
    policy_reads = {"iam:ListRolePolicies", "iam:GetRolePolicy", "iam:ListAttachedRolePolicies"}
    stmts = [s for s in _stmts(docs["read"]["policy"], "Allow") if _acts(s) & policy_reads]
    assert len(stmts) == 1 and _acts(stmts[0]) == policy_reads
    assert sorted(_l(stmts[0]["Resource"])) == sorted(f"arn:aws:iam::ACCOUNT:role/cpc-{p}" for p in ("read", "delete", "tag", "deploy", "server"))
    for who in ("delete", "tag"):
        assert not any(_acts(s) & policy_reads for s in _stmts(docs[who]["policy"], "Allow"))


def test_every_role_lets_only_the_broker_role_carry_its_source_identity(docs):
    """v03: 인증서로 얻은 브로커 세션에는 소스 신원이 늘 붙어 있어, 신뢰 정책이 `sts:SetSourceIdentity`를 허용하지 않으면 역할 맡기가 거부된다.
    허용은 브로커 역할 하나에만 두고 다른 동작과 묶지 않는다."""
    for who in ("read", "delete", "tag"):
        stmts = [s for s in docs[who]["trust"]["Statement"] if "sts:SetSourceIdentity" in _acts(s)]
        assert stmts == [{"Sid": "BrokerMaySetSourceIdentity", "Effect": "Allow", "Principal": {"AWS": BROKER}, "Action": "sts:SetSourceIdentity"}], who


def test_v03_differs_from_v02_only_in_the_source_identity_statement_and_the_version(gen):
    """둘 다 기록이라 고치지 않는다 — v03에서 더한 문장과 버전 문자열을 되돌리면 v02와 같아야 한다(다른 권한이 함께 바뀌지 않았다는 확인). v04와의 비교는 `test_org_deploy_role.py`에 있다."""
    old = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v02.json").read_text(encoding="utf-8"))
    back = json.loads((gen.POLICY_DIR / "CFN템플릿-기관설정-v03.json").read_text(encoding="utf-8"))
    for rid in ("ReadRole", "DeleteRole", "TagRole"):
        stmts = back["Resources"][rid]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        assert stmts.pop()["Sid"] == "BrokerMaySetSourceIdentity"
    text = json.dumps(back, ensure_ascii=False).replace("org-setup-v03", "org-setup-v02")
    for kind in ("읽기", "세션태그"):                                                      # 메타데이터에 적는 원본 파일 이름
        text = text.replace(f"IAM신뢰정책-기관설정-{kind}-v02.json", f"IAM신뢰정책-기관설정-{kind}-v01.json")
    assert json.loads(text) == old
