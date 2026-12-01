"""정리용 IAM 정책 `IAM정책-v03-r1.json` 오프라인 검증 — 실제 AWS를 호출하지 않는다.

r1은 v03에 **읽기 권한 `ec2:DescribeSecurityGroups` 하나만** 더한 파일이다(서버 중지 직전 재확인이 보안 그룹 인바운드 규칙을 읽는다, `boto3_compute._sg_ingress`).
v03 자체가 바뀌지 않았는지는 `test_start_policy.py::test_the_cleanup_policy_v03_is_unchanged`(SHA-256 고정)가 이미 확인하므로 여기서 중복하지 않는다.
한계: 정적 비교이며 AWS의 판정이 아니다. 계정 적용(계정 관리자)과 정책 시뮬레이터 검증은 이 시험 밖이다 ⬜."""
from __future__ import annotations

import copy
import json
from pathlib import Path

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
V03 = json.loads((DIR / "IAM정책-v03.json").read_text(encoding="utf-8"))
R1 = json.loads((DIR / "IAM정책-v03-r1.json").read_text(encoding="utf-8"))
ADDED = "ec2:DescribeSecurityGroups"


def _stmt(policy: dict, sid: str) -> dict:
    return next(s for s in policy["Statement"] if s["Sid"] == sid)


def _allowed_actions(policy: dict) -> set[str]:
    out: set[str] = set()
    for s in policy["Statement"]:
        if s["Effect"] == "Allow":
            acts = s["Action"]
            out.update([acts] if isinstance(acts, str) else acts)
    return out


def test_r1_differs_from_v03_only_by_one_read_action_in_read_only_inventory():
    assert R1["Version"] == V03["Version"]
    assert [s["Sid"] for s in R1["Statement"]] == [s["Sid"] for s in V03["Statement"]]           # 문 개수·순서 동일
    for a, b in zip(V03["Statement"], R1["Statement"]):
        if a["Sid"] == "ReadOnlyInventory":
            continue
        assert a == b, f"{a['Sid']} 문이 달라졌다"                                              # Effect·Resource·Condition 포함 전부 동일
    v, r = _stmt(V03, "ReadOnlyInventory"), _stmt(R1, "ReadOnlyInventory")
    assert {k: x for k, x in r.items() if k != "Action"} == {k: x for k, x in v.items() if k != "Action"}   # Effect·Resource(*) 동일
    assert r["Effect"] == "Allow" and r["Resource"] == "*" and "Condition" not in r
    assert ADDED not in v["Action"]
    assert sorted(set(r["Action"]) - set(v["Action"])) == [ADDED] and set(v["Action"]) <= set(r["Action"])
    assert len(r["Action"]) == len(set(r["Action"])) == len(v["Action"]) + 1                  # 중복 없이 정확히 하나 늘었다
    removed = copy.deepcopy(R1)
    _stmt(removed, "ReadOnlyInventory")["Action"].remove(ADDED)
    assert removed == V03                                                                      # 그 하나를 빼면 v03과 완전히 같다


def test_r1_adds_no_write_capability_and_leaves_the_deny_statements_untouched():
    added = _allowed_actions(R1) - _allowed_actions(V03)
    assert added == {ADDED} and all(a.split(":")[1].startswith("Describe") for a in added)    # 추가된 허용은 Describe 읽기뿐
    assert [s for s in R1["Statement"] if s["Effect"] == "Deny"] == [s for s in V03["Statement"] if s["Effect"] == "Deny"]
    assert not any(s["Effect"] == "Allow" and ("NotAction" in s or "NotResource" in s) for s in R1["Statement"])


def test_r1_allows_the_read_apis_the_stop_path_calls():
    allowed = _allowed_actions(R1)
    assert "ec2:DescribeSecurityGroups" in allowed        # boto3_compute._sg_ingress → describe_security_groups
    assert "cloudtrail:LookupEvents" in allowed           # boto3_compute.access_events → lookup_events
