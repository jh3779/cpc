"""보조 IAM 정책 `IAM정책-정리용-휴지통읽기-v01.json`(휴지통 안전장치 #292의 실제 AWS 확인용) 오프라인 검증 — 실제 AWS를 호출하지 않는다.

이 정책은 정리용 정책 v03·v04·v05·v03-시드니를 **바꾸지 않고** 따로 붙이는 읽기 권한 한 줄이다(떼면 규칙 범위를 못 읽어 휴지통 판정이 `unknown`이 되고 삭제는 보류 — 안전한 쪽).
확인하는 것: ① 허용이 `rbin:GetRule` 하나뿐이고 시드니 리전 조건이 붙음 ② 코드가 실제로 부르는 `rbin` 읽기 동작의 집합에서 기존 정책이 이미 허용하는 `ListRules`를 뺀 것과 정확히 같음
③ 기존 정책의 명시 거부가 이 동작을 막지 않음(막으면 붙여도 동작하지 않는다) ④ 고정된 v04 정책은 그대로. 한계(정직하게): 로컬 구조 검사일 뿐 AWS 판정이 아니다 —
`rbin:GetRule`이 규칙 자원 수준 권한(`rule/*` ARN)을 지원하는지 공식 참조 표를 읽지 못해 확인하지 못했고 ⚠️, 그래서 자원은 `*`로 두고 리전 조건으로 좁혔다(정책 v05의 같은 동작도 `*`).
정책 시뮬레이터 대조와 계정 적용·실제 호출은 소유자 몫 ⬜."""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
SRC = Path(__file__).resolve().parents[1] / "src" / "server_guard"
POLICY = json.loads((DIR / "IAM정책-정리용-휴지통읽기-v01.json").read_text(encoding="utf-8"))
ACTION = "rbin:GetRule"


def _stmts(doc):
    s = doc["Statement"]
    return [s] if isinstance(s, dict) else s


def _acts(st):
    return [st["Action"]] if isinstance(st["Action"], str) else st["Action"]


def test_only_get_rule_in_the_sydney_region_is_allowed():
    (st,) = _stmts(POLICY)
    assert st["Effect"] == "Allow" and st["Action"] == ACTION                        # 목록이 아니라 문자열 하나(다른 동작이 슬며시 늘어나지 않게)
    assert st["Resource"] == "*"                                                      # 규칙 ARN 수준 권한 지원은 확인하지 못했다(⚠️) — 안 맞으면 조용히 거부되므로 `*`로 두고 아래 조건으로 좁힌다
    assert st["Condition"] == {"StringEquals": {"aws:RequestedRegion": "ap-southeast-2"}}
    assert set(POLICY) == {"Version", "Statement"} and POLICY["Version"] == "2012-10-17"
    assert "NotAction" not in st and "NotResource" not in st


def test_the_policy_adds_exactly_the_rbin_reads_the_adapter_makes_beyond_list_rules():
    tree = ast.parse((SRC / "boto3_compute.py").read_text(encoding="utf-8"))
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "rbin"
              and isinstance(n.func.value.value, ast.Name) and n.func.value.value.id == "self"}     # `self.rbin.<메서드>(…)` 전부 — 이름을 미리 적어 둔 목록으로 거르지 않는다
    camel = {"list_rules": "ListRules", "get_rule": "GetRule"}
    assert called == set(camel), called                                               # 어댑터는 두 읽기만 한다(다른 호출이 생기면 이 시험이 먼저 깨진다)
    needed = {f"rbin:{camel[c]}" for c in called}
    already = {a for a in _all_allowed_in("IAM정책-v03-시드니.json")}
    assert needed - already == {ACTION}                                               # 시드니 정책이 이미 여는 `ListRules`를 뺀 나머지가 이 보조 정책의 몫


def _all_allowed_in(name):
    doc = json.loads((DIR / name).read_text(encoding="utf-8"))
    return {a for st in _stmts(doc) if st.get("Effect") == "Allow" for a in _acts(st)}


@pytest.mark.parametrize("name", ["IAM정책-v03.json", "IAM정책-v03-r1.json", "IAM정책-v04.json", "IAM정책-v05.json", "IAM정책-v03-시드니.json"])
def test_existing_cleanup_policies_do_not_explicitly_deny_this_action(name):
    doc = json.loads((DIR / name).read_text(encoding="utf-8"))
    for st in _stmts(doc):
        if st.get("Effect") != "Deny":
            continue
        assert "Action" in st and "NotAction" not in st, (name, st.get("Sid"))           # NotAction 거부는 목록 밖 동작을 모두 막으므로 이 시험이 먼저 알린다
        assert not any(fnmatch.fnmatchcase(ACTION, pat) for pat in _acts(st)), (name, st.get("Sid"))


def test_the_fixed_cleanup_policies_are_untouched():
    from server_guard.l2_start_policy_check import V04_SHA256
    assert hashlib.sha256((DIR / "IAM정책-v04.json").read_bytes()).hexdigest() == V04_SHA256
