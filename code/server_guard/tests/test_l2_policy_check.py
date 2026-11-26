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


# ---- 탐침 IAM 사용자 정리(자동 리뷰 지적: 정책이 잘못 허용하면 사용자가 남을 수 있다) ----
class FakeIam:
    """delete_user / get_user의 결과를 정해 두는 가짜 IAM."""
    def __init__(self, delete=None, get="NoSuchEntity"):
        self.delete, self.get, self.deleted = delete, get, 0

    def delete_user(self, UserName):
        self.deleted += 1
        if self.delete:
            raise err(self.delete)

    def get_user(self, UserName):
        if self.get == "exists":
            return {"User": {"UserName": UserName}}
        raise err(self.get)


def test_cleanup_confirms_that_the_probe_user_is_gone():
    from server_guard.l2_policy_check import cleanup_probe_user
    ok, detail = cleanup_probe_user(FakeIam(delete=None, get="NoSuchEntity"))
    assert ok and "NoSuchEntity" in detail


def test_cleanup_does_not_hide_a_failed_delete_when_the_user_still_exists():
    from server_guard.l2_policy_check import PROBE_USER, cleanup_probe_user
    ok, detail = cleanup_probe_user(FakeIam(delete="AccessDenied", get="exists"))
    assert not ok and "남아 있음" in detail and PROBE_USER in detail and "AccessDenied" in detail


def test_cleanup_reports_unverifiable_when_the_check_itself_is_denied():
    from server_guard.l2_policy_check import cleanup_probe_user
    ok, detail = cleanup_probe_user(FakeIam(delete="AccessDenied", get="AccessDenied"))
    assert not ok and "정리 확인 불가" in detail                      # 확인할 수 없으면 정리됐다고 말하지 않는다


def test_cleanup_failure_makes_the_whole_check_fail_and_is_recorded_in_the_report(monkeypatch, tmp_path):
    """정책이 CreateUser를 허용하고 DeleteUser는 막는 최악의 경우: 보고서에 불일치가 남고 종료가 실패여야 한다."""
    import pytest as _pytest
    from server_guard import l2_policy_check as m

    class Iam(FakeIam):
        def create_user(self, UserName):
            return {}

    class Sess:
        def client(self, name):
            if name == "iam":
                return Iam(delete="AccessDenied", get="exists")
            return object()

    class Aws:
        session, region = Sess(), "ap-southeast-2"

        def require_valid(self):
            pass
    monkeypatch.setattr(m, "session_from_env", lambda: Aws())
    monkeypatch.setattr(m, "build_cases", lambda s, region, snap, state=None: [m.Case("IAM 사용자 생성", "DENY", lambda: (state.__setitem__("create_attempted", True), s.client("iam").create_user(UserName=m.PROBE_USER))[1])])
    monkeypatch.setattr(m, "run_cases", lambda cases: [{"name": "IAM 사용자 생성", "expected": "DENY", "observed": "ALLOW", "code": "성공", "match": "불일치"}])
    # describe_snapshots는 객체가 필요하다 — 스냅샷 조회는 빈 결과로 대체
    class Ec2:
        def describe_snapshots(self, **kw):
            return {"Snapshots": []}
    orig = Sess.client
    Sess.client = lambda self, name: Ec2() if name == "ec2" else orig(self, name)
    monkeypatch.setattr("sys.argv", ["x", "--out", str(tmp_path / "out.md")])
    with _pytest.raises(SystemExit) as exc:
        m.main()
    assert "정리되지 않았다" in str(exc.value)
    assert "정리 확인: 탐침 IAM 사용자" in (tmp_path / "out.md").read_text(encoding="utf-8")
