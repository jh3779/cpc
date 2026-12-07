"""보조 IAM 정책 `IAM정책-정리용-EBS읽기-v01.json`(D-067 ②·D-100 S2) 오프라인 검증 — 실제 AWS를 호출하지 않는다.

이 정책은 정리용 정책 v03·v04·v05를 **바꾸지 않고** 따로 붙이는 읽기 권한이다(블록 검사를 쓰지 않으면 붙이지 않으면 된다 — 떼면 검사가 `shallow`로 내려가고 삭제는 계속 보류).
확인하는 것: ① 허용이 읽기 두 개뿐 ② 범위는 리전의 `env=test` 스냅샷뿐(공식 참조 표에서 두 동작이 스냅샷 자원과 `aws:ResourceTag` 조건 키를 지원함을 확인 ✅ —
서비스 승인 참조 「Amazon Elastic Block Store」) ③ 코드가 실제로 부르는 EBS API 동작과 정확히 같은 집합 ④ 기존 정책의 명시 거부가 이 동작을 막지 않음(막으면 붙여도 동작하지 않는다)
⑤ 기존 정책 파일은 그대로. 한계(정직하게): 로컬 구조 검사일 뿐 AWS 판정이 아니다 — 암호화 스냅샷에는 KMS 키 권한이 더 필요하다고 문서에 있으나 이 정책은 KMS를 열지 않았다 ⬜(소유자가 필요 여부를 정한다),
정책 시뮬레이터 대조와 계정 적용은 소유자 몫 ⬜."""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
SRC = Path(__file__).resolve().parents[1] / "src" / "server_guard"
POLICY = json.loads((DIR / "IAM정책-정리용-EBS읽기-v01.json").read_text(encoding="utf-8"))
ACTIONS = {"ebs:ListSnapshotBlocks", "ebs:GetSnapshotBlock"}


def _stmts(doc):
    s = doc["Statement"]
    return [s] if isinstance(s, dict) else s


def test_only_the_two_read_actions_on_test_snapshots_are_allowed():
    (st,) = _stmts(POLICY)
    assert st["Effect"] == "Allow" and set(st["Action"]) == ACTIONS and len(st["Action"]) == 2
    assert st["Resource"] == "arn:aws:ec2:ap-northeast-2::snapshot/*"                  # 스냅샷 자원 형식은 `arn:aws:ec2:<리전>::snapshot/<id>`(리전 있고 계정 번호 칸은 비어 있음)
    assert st["Condition"] == {"StringEquals": {"aws:ResourceTag/env": "test"}}
    assert set(POLICY) == {"Version", "Statement"} and POLICY["Version"] == "2012-10-17"
    assert "NotAction" not in st and "NotResource" not in st


def test_the_policy_covers_exactly_the_ebs_calls_the_adapter_makes():
    tree = ast.parse((SRC / "boto3_ebs.py").read_text(encoding="utf-8"))
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "_ebs"
              and isinstance(n.func.value.value, ast.Name) and n.func.value.value.id == "self"}     # `self._ebs.<메서드>(…)` 전부 — 이름을 미리 적어 둔 목록으로 거르지 않는다(새 호출을 놓치지 않게)
    camel = {"list_snapshot_blocks": "ListSnapshotBlocks", "get_snapshot_block": "GetSnapshotBlock"}
    assert called == set(camel), called                                               # 어댑터는 읽기 두 호출만 한다(다른 호출이 생기면 이 시험이 먼저 깨진다)
    assert {f"ebs:{camel[c]}" for c in called} == ACTIONS


@pytest.mark.parametrize("name", ["IAM정책-v03.json", "IAM정책-v04.json", "IAM정책-v05.json", "IAM정책-v03-시드니.json"])
def test_existing_cleanup_policies_do_not_explicitly_deny_these_actions(name):
    doc = json.loads((DIR / name).read_text(encoding="utf-8"))
    for st in _stmts(doc):
        if st.get("Effect") != "Deny":
            continue
        assert "Action" in st and "NotAction" not in st, (name, st.get("Sid"))           # NotAction 거부는 목록 밖 동작을 모두 막으므로 이 시험이 먼저 알린다(지금은 없다)
        acts = [st["Action"]] if isinstance(st["Action"], str) else st["Action"]
        assert not any(fnmatch.fnmatchcase(a, pat) for a in ACTIONS for pat in acts), (name, st.get("Sid"))


def test_the_fixed_cleanup_policies_are_untouched():
    from server_guard.l2_start_policy_check import V04_SHA256
    assert hashlib.sha256((DIR / "IAM정책-v04.json").read_bytes()).hexdigest() == V04_SHA256
