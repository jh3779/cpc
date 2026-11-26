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
    with _pytest.raises(m.ProbeCleanupError) as exc:
        m.main()
    assert "정리되지 않았다" in str(exc.value)
    assert "정리 확인: 탐침 IAM 사용자" in (tmp_path / "out.md").read_text(encoding="utf-8")


# ---- 탐침 이름 고유화(자동 리뷰: 허용돼 버린 호출이 같은 이름의 실제 자원을 바꿀 수 있다) ----
class RecLogs:
    def __init__(self):
        self.calls = []

    def put_retention_policy(self, **kw):
        self.calls.append(("put_retention_policy", kw["logGroupName"]))

    def delete_log_group(self, **kw):
        self.calls.append(("delete_log_group", kw["logGroupName"]))


class RecLambda:
    def __init__(self):
        self.calls = []

    def delete_function(self, **kw):
        self.calls.append(("delete_function", kw["FunctionName"]))


def _build_with_recorders():
    logs, lam = RecLogs(), RecLambda()

    class Sess:
        def client(self, name):
            return {"logs": logs, "lambda": lam}.get(name, object())
    cases = build_cases(Sess(), "ap-southeast-2", None)
    for c in cases:
        if c.name in ("보존 기간 설정: 접두어 안(없는 그룹)", "보존 기간 설정: 접두어 밖", "로그 그룹 삭제", "함수 삭제"):
            c.call()
    return logs.calls + lam.calls


def test_probe_resource_names_are_unique_per_run_and_never_the_fixed_probe_names():
    from server_guard.l2_policy_check import LOG_PREFIX
    first, second = _build_with_recorders(), _build_with_recorders()
    names1 = [n for _, n in first]
    assert len(names1) == 4 and len(set(names1)) == 3                                                   # 접두어 안 로그 그룹은 보존 설정(허용 기대)·삭제(거부 기대)가 같은 고유 이름을 쓴다
    assert not set(names1) & {LOG_PREFIX + "probe", "/aws/other/probe", "sg-policy-probe-nonexistent"}   # 고정 이름이면 같은 이름의 기존 자원을 건드릴 수 있다
    assert not set(names1) & {n for _, n in second}                                                       # 실행마다 다름
    assert all(n.startswith((LOG_PREFIX + "probe-", "/aws/other/probe-", "sg-policy-probe-fn-")) and len(n.rsplit("-", 1)[-1]) == 16 for n in names1)


def test_a_lost_create_user_response_still_triggers_cleanup_and_fails_the_check(monkeypatch, tmp_path):
    """AWS가 사용자를 만든 뒤 응답만 유실되면(타임아웃) 호출자는 오류를 받아 OTHER로 분류된다. 그래도 정리·확인을 실행하고, 남아 있으면 전체 검사를 실패시킨다."""
    import pytest as _pytest
    from botocore.exceptions import ReadTimeoutError
    from server_guard import l2_policy_check as m

    class Iam(FakeIam):
        def create_user(self, UserName):
            raise ReadTimeoutError(endpoint_url="http://x")

    iam = Iam(delete="AccessDenied", get="exists")

    class Ec2:
        def describe_snapshots(self, **kw):
            return {"Snapshots": []}

    class Sess:
        def client(self, name):
            return {"iam": iam, "ec2": Ec2()}.get(name, object())

    class Aws:
        session, region = Sess(), "ap-southeast-2"

        def require_valid(self):
            pass
    monkeypatch.setattr(m, "session_from_env", lambda: Aws())
    monkeypatch.setattr(m, "build_cases", lambda s, region, snap, state=None: [m.Case("IAM 사용자 생성", "DENY", lambda: (state.__setitem__("create_attempted", True), iam.create_user(UserName=m.PROBE_USER))[1])])
    monkeypatch.setattr("sys.argv", ["x", "--out", str(tmp_path / "out.md")])
    with _pytest.raises(m.ProbeCleanupError) as exc:
        m.main()
    assert iam.deleted == 1 and "정리되지 않았다" in str(exc.value)                 # OTHER여도 삭제를 시도했고 남아 있으면 실패


def test_probe_user_name_is_unique_per_run_and_cleanup_targets_exactly_that_name():
    """응답이 유실돼 생성 여부를 모를 때도 그 실행의 고유 이름만 조회·삭제하면 되고, 같은 이름의 기존 사용자를 건드리지 않는다(자동 리뷰 지적)."""
    from server_guard.l2_policy_check import PROBE_USER, build_cases, cleanup_probe_user
    s1, s2 = {}, {}
    build_cases(FakeSession(), "ap-southeast-2", None, s1)
    build_cases(FakeSession(), "ap-southeast-2", None, s2)
    assert s1["user"] != s2["user"] and s1["user"].startswith("sg-policy-probe-user-") and s1["user"] != PROBE_USER

    seen = []

    class Iam(FakeIam):
        def delete_user(self, UserName):
            seen.append(("delete", UserName))
            super().delete_user(UserName)

        def get_user(self, UserName):
            seen.append(("get", UserName))
            super().get_user(UserName)
    cleanup_probe_user(Iam(), s1["user"])
    assert seen == [("delete", s1["user"]), ("get", s1["user"])]


def test_cleanup_failure_raises_an_exception_not_system_exit_so_a_runner_can_summarize():
    from server_guard import l2_policy_check as m
    assert issubclass(m.ProbeCleanupError, RuntimeError) and not issubclass(m.ProbeCleanupError, SystemExit)


def test_an_already_existing_user_name_is_never_deleted(monkeypatch, tmp_path):
    """CreateUser가 EntityAlreadyExists를 내면(같은 이름의 기존 사용자) 이번 호출이 만든 것이 아니므로 삭제를 시도하지 않는다(자동 리뷰 지적)."""
    from server_guard import l2_policy_check as m

    class Iam(FakeIam):
        def create_user(self, UserName):
            raise err("EntityAlreadyExists")
    iam = Iam(delete=None, get="exists")

    class Ec2:
        def describe_snapshots(self, **kw):
            return {"Snapshots": []}

    class Sess:
        def client(self, name):
            return {"iam": iam, "ec2": Ec2()}.get(name, object())

    class Aws:
        session, region = Sess(), "ap-southeast-2"

        def require_valid(self):
            pass
    monkeypatch.setattr(m, "session_from_env", lambda: Aws())
    monkeypatch.setattr(m, "build_cases", lambda s, region, snap, state=None: [m.Case("IAM 사용자 생성", "DENY", lambda: (state.__setitem__("create_attempted", True), iam.create_user(UserName="existing-user"))[1])])
    monkeypatch.setattr("sys.argv", ["x", "--out", str(tmp_path / "out.md")])
    import pytest as _pytest
    with _pytest.raises(m.PolicyMismatchError):                                 # 판정 불가(불일치)는 성공으로 끝내지 않는다(아래 자동 리뷰 지적)
        m.main()
    assert iam.deleted == 0                                                     # 기존 사용자를 건드리지 않는다
    assert "EntityAlreadyExists" in (tmp_path / "out.md").read_text(encoding="utf-8")   # 판정 불가는 보고서에 불일치로 남는다


def _main_with_rows(monkeypatch, tmp_path, rows):
    from server_guard import l2_policy_check as m

    class Ec2:
        def describe_snapshots(self, **kw):
            return {"Snapshots": []}

    class Sess:
        def client(self, name):
            return Ec2() if name == "ec2" else object()

    class Aws:
        session, region = Sess(), "ap-southeast-2"

        def require_valid(self):
            pass
    monkeypatch.setattr(m, "session_from_env", lambda: Aws())
    monkeypatch.setattr(m, "build_cases", lambda s, region, snap, state=None: [])
    monkeypatch.setattr(m, "run_cases", lambda cases: rows)
    monkeypatch.setattr("sys.argv", ["x", "--out", str(tmp_path / "out.md")])
    return m


def test_a_policy_mismatch_ends_the_check_with_an_exception_after_writing_the_report(monkeypatch, tmp_path):
    """자동 리뷰: 허용 밖이 허용됐다는 결과가 나와도 성공으로 끝나면 실행기가 다음 실제 변경 시험(demo)으로 넘어간다."""
    import pytest as _pytest
    row = {"name": "스냅샷 삭제(DryRun)", "expected": "DENY", "observed": "ALLOW", "code": "DryRunOperation", "match": "불일치"}
    ok = {"name": "서버 조회", "expected": "ALLOW", "observed": "ALLOW", "code": "성공", "match": "일치"}
    m = _main_with_rows(monkeypatch, tmp_path, [ok, row])
    with _pytest.raises(m.PolicyMismatchError) as exc:
        m.main()
    assert "정책 불일치 1건" in str(exc.value) and "스냅샷 삭제(DryRun)" in str(exc.value)
    assert "❌" in (tmp_path / "out.md").read_text(encoding="utf-8")            # 보고서는 먼저 기록돼 있다
    assert issubclass(m.PolicyMismatchError, RuntimeError) and not issubclass(m.PolicyMismatchError, SystemExit)


def test_all_rows_matching_ends_normally(monkeypatch, tmp_path):
    ok = {"name": "서버 조회", "expected": "ALLOW", "observed": "ALLOW", "code": "성공", "match": "일치"}
    _main_with_rows(monkeypatch, tmp_path, [ok, dict(ok, name="볼륨 조회")]).main()               # 예외 없이 끝난다
