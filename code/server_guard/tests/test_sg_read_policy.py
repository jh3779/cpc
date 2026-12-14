"""보조 IAM 정책 `IAM정책-정리용-보안그룹읽기-v01.json`(방치 서버 중지 L2 4단계용) 오프라인 검증 — 실제 AWS를 호출하지 않는다.

정리용 정책 v03의 시드니 변형에는 `ec2:DescribeSecurityGroups`가 없어, 중지 직전 재확인이 인바운드 규칙을 읽지 못하고 `activity_unobservable`로 보류한다(D-076 ③ — 서울용은 `IAM정책-v03-r1.json`).
이 보조 정책은 **r1이 v03에 더한 읽기 한 줄과 같은 효과**를 시드니 변형에 정책 파일을 바꾸지 않고 따로 붙인다(떼면 다시 보류 — 안전한 쪽).
확인하는 것: ① 허용이 `ec2:DescribeSecurityGroups` 하나뿐이고 시드니 리전 조건이 붙음(이 동작은 자원 수준 권한이 없어 `*`) ② r1이 v03에 더한 동작과 정확히 같음 ③ 코드가 실제로 부르는 보안 그룹 조회와 같음
④ 기존 정리 정책의 명시 거부가 이 동작을 막지 않음 ⑤ 고정된 v04는 그대로. 한계: 로컬 구조 검사일 뿐 AWS 판정이 아니다 — 정책 시뮬레이터 대조와 계정 적용·실제 호출은 소유자 몫 ⬜."""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
SRC = Path(__file__).resolve().parents[1] / "src" / "server_guard"
POLICY = json.loads((DIR / "IAM정책-정리용-보안그룹읽기-v01.json").read_text(encoding="utf-8"))
ACTION = "ec2:DescribeSecurityGroups"


def _load(name):
    return json.loads((DIR / name).read_text(encoding="utf-8"))


def _stmts(doc):
    s = doc["Statement"]
    return [s] if isinstance(s, dict) else s


def _acts(st):
    return [st["Action"]] if isinstance(st["Action"], str) else st["Action"]


def _allowed(doc):
    return {a for st in _stmts(doc) if st.get("Effect") == "Allow" for a in _acts(st)}


def test_only_describe_security_groups_in_the_sydney_region_is_allowed():
    (st,) = _stmts(POLICY)
    assert st["Effect"] == "Allow" and st["Action"] == ACTION                        # 목록이 아니라 문자열 하나(다른 동작이 슬며시 늘어나지 않게)
    assert st["Resource"] == "*"                                                      # 이 조회 동작은 자원 수준 권한을 지원하지 않는 쪽이라 `*`(r1도 `*`) — 아래 조건으로 좁힌다
    assert st["Condition"] == {"StringEquals": {"aws:RequestedRegion": "ap-southeast-2"}}
    assert set(POLICY) == {"Version", "Statement"} and POLICY["Version"] == "2012-10-17"
    assert "NotAction" not in st and "NotResource" not in st


def test_it_is_exactly_what_r1_adds_to_v03():
    assert _allowed(_load("IAM정책-v03-r1.json")) - _allowed(_load("IAM정책-v03.json")) == {ACTION}
    assert ACTION not in _allowed(_load("IAM정책-v03-시드니.json"))                    # 시드니 변형에는 아직 없다 — 이 보조 정책이 메운다


def test_the_adapter_reads_security_groups_with_that_one_call():
    tree = ast.parse((SRC / "boto3_compute.py").read_text(encoding="utf-8"))
    called = set()
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Attribute)
                and n.func.value.attr == "ec2" and isinstance(n.func.value.value, ast.Name) and n.func.value.value.id == "self"):
            continue                                                                  # `self.ec2.<메서드>(…)`만 본다
        if n.func.attr == "get_paginator" and n.args and isinstance(n.args[0], ast.Constant):
            called.add(n.args[0].value)                                               # 페이지 조회는 `get_paginator("<동작>")`로 부른다
        else:
            called.add(n.func.attr)
    sg = {c for c in called if "security_group" in c}
    assert sg == {"describe_security_groups"}, sg                                     # 다른 보안 그룹 호출(수정·삭제 등)이 생기면 이 시험이 먼저 깨진다


@pytest.mark.parametrize("name", ["IAM정책-v03.json", "IAM정책-v03-r1.json", "IAM정책-v04.json", "IAM정책-v05.json", "IAM정책-v03-시드니.json"])
def test_existing_cleanup_policies_do_not_explicitly_deny_this_action(name):
    for st in _stmts(_load(name)):
        if st.get("Effect") != "Deny":
            continue
        assert "Action" in st and "NotAction" not in st, (name, st.get("Sid"))           # NotAction 거부는 목록 밖 동작을 모두 막으므로 이 시험이 먼저 알린다
        assert not any(fnmatch.fnmatchcase(ACTION, pat) for pat in _acts(st)), (name, st.get("Sid"))


def test_the_fixed_cleanup_policies_are_untouched():
    from server_guard.l2_start_policy_check import V04_SHA256
    assert hashlib.sha256((DIR / "IAM정책-v04.json").read_bytes()).hexdigest() == V04_SHA256
