"""l2_policy_check(정책 23건 재구성)의 판정 논리 시험 — 실제 AWS를 호출하지 않는다(가짜 클라이언트)."""
from botocore.exceptions import ClientError

from server_guard.l2_policy_check import Case, build_cases, classify, render, run_cases
from datetime import datetime, timezone


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


def test_classification_matches_the_seoul_t1_rules():
    assert classify(None) == ("ALLOW", "성공")
    for code in ("NoSuchEntity", "ResourceNotFoundException", "DryRunOperation"):
        assert classify(err(code)) == ("ALLOW", code)                       # 권한은 통과했고 대상이 없거나 시험 모드
    for code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "UnauthorizedAccess"):
        assert classify(err(code))[0] == "DENY"
    assert classify(err("InvalidSnapshotID.Malformed"))[0] == "OTHER"      # 판정 불가는 일치로 세지 않는다
    assert classify(ValueError("x"))[0] == "OTHER"


def test_run_cases_counts_mismatches_and_unexpected_allow():
    def ok():
        return {}

    def boom():
        raise err("AccessDenied")
    rows = run_cases([Case("a", "ALLOW", ok), Case("b", "DENY", boom), Case("c", "DENY", ok), Case("d", "ALLOW", boom)])
    assert [r["match"] for r in rows] == ["일치", "일치", "불일치", "불일치"]      # 거부돼야 할 것이 허용되면(c) 불일치
    text = render(rows, "ap-southeast-2", datetime(2026, 11, 26, tzinfo=timezone.utc), [])
    assert "2/4 기대와 일치" in text and "❌" in text


class FakeSession:
    """build_cases가 클라이언트를 요청하기만 하면 되는 가짜 세션(호출은 하지 않는다)."""
    def client(self, name):
        return object()


def test_case_list_is_thirteen_allow_and_ten_deny_with_a_snapshot_else_nine():
    with_snap = build_cases(FakeSession(), "ap-southeast-2", "snap-0123456789abcdef0")
    assert (sum(c.expected == "ALLOW" for c in with_snap), sum(c.expected == "DENY" for c in with_snap)) == (13, 10)
    without = build_cases(FakeSession(), "ap-southeast-2", None)
    assert (sum(c.expected == "ALLOW" for c in without), sum(c.expected == "DENY" for c in without)) == (13, 9)
    assert len({c.name for c in with_snap}) == len(with_snap)               # 이름 중복 없음


def test_no_case_can_change_or_delete_a_real_resource_if_allowed():
    """허용돼 버려도 영향이 없는 설계인지 정적으로 점검한다 — 쓰기 시도는 DryRun이거나 존재하지 않는 이름을 대상으로 한다."""
    import inspect
    from server_guard import l2_policy_check as m
    src = inspect.getsource(m.build_cases)
    assert "DryRun=True" in src and 'delete_snapshot(SnapshotId=snapshot_id, DryRun=True)' in src
    assert "probe" in src and "sg-policy-probe-nouser" in src
