"""배포한 저장소를 운영 변경 알림에 연결(`ops_connect`): 등록, 「새 커밋 확인」, 공개 여부, 모의 분석. GitHub는 부르지 않는다."""
from __future__ import annotations

import json
import threading

import pytest

from server_guard import ops_connect as cn
from server_guard import ops_watch as ow
from server_guard import web_github as wg
from test_ops_change import f, record

A, B, C = "a" * 40, "b" * 40, "c" * 40
APP = {"source": "https://github.com/owner/name", "commit": A}


def port(value, **extra):
    return {**record(port=f("confirmed", value)), **extra}


class Source:
    """가짜 GitHub. `head`·`private`·`error`를 바꿔 가며 쓴다."""

    def __init__(self):
        self.head, self.private, self.error, self.files, self.status, self.calls = A, False, None, ["app.py"], "ahead", 0

    def repo(self, full_name, *, token):
        self.calls += 1
        if self.error:
            raise self.error
        return wg.Repo(full_name, self.private, f"https://github.com/{full_name}", "main", "", "")

    def head_commit(self, full_name, branch, *, token):
        return self.head

    def changed_files(self, full_name, base, head, *, token):
        return wg.Comparison(list(self.files), False, self.status)


class Analyzer:
    def __init__(self, table=None):
        self.table, self.seen = {A: record(), B: port(9000), C: port(9001), **(table or {})}, []

    def __call__(self, repo, sha, *, token):
        self.seen.append(sha)
        result = self.table[sha]
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def store(tmp_path):
    return ow.OpsWatchStore(tmp_path / "web.db")


@pytest.fixture
def source():
    return Source()


def press(connect, store, source, plan="plan-1", app=APP):
    return connect.check(store, source, plan, "u1", app, None)


def connected(store, source, table=None, plan="plan-1", backend=None):
    analyzer = Analyzer(table)
    connect = cn.OpsConnect(analyzer, analysis=cn.MOCK)
    connect.register_deployed(store, source, plan, "u1", APP, None, *([backend] if backend else []))
    return connect, analyzer


def row(store, plan="plan-1"):
    with store._connect() as db:
        return dict(db.execute("SELECT * FROM ops_watches WHERE plan_id=?", (plan,)).fetchone())


def test_a_deployment_is_registered_with_the_deployed_commit_as_the_baseline(store, source):
    source.head = B                                           # 등록할 때 머리가 이미 바뀌었어도 기준은 배포한 커밋이다
    _, analyzer = connected(store, source)
    watch = store.view("plan-1")["watch"]
    assert (watch["repo"], watch["branch"], watch["baseline_sha"], watch["is_public"]) == ("owner/name", "main", A, True)
    assert analyzer.seen == [A]


def test_the_same_registration_again_keeps_the_watch_the_answer_and_the_history(store, source):
    connect, analyzer = connected(store, source)
    source.head = B
    press(connect, store, source)
    before = store.view("plan-1")
    store.respond(before["watch"]["watch_id"], before["notices"][0]["notice_id"], "adopt", "", "u1")
    before, calls = store.view("plan-1"), (source.calls, len(analyzer.seen))
    connect.register_deployed(store, source, "plan-1", "u1", APP, None)
    assert store.view("plan-1") == before and before["notices"][0]["response"] == "adopt" and before["history"]
    assert (source.calls, len(analyzer.seen)) == calls        # 반복 요청에 GitHub·분석을 다시 쓰지 않는다


def test_another_deployment_of_the_same_repo_leaves_the_first_one_alone(store, source):
    connect, _ = connected(store, source)
    source.head = B
    press(connect, store, source)
    before = store.view("plan-1")
    connect.register_deployed(store, source, "plan-2", "u1", APP, None)
    assert store.view("plan-1") == before
    assert store.view("plan-2")["watch"]["watch_id"] != before["watch"]["watch_id"]


def test_new_code_goes_from_the_button_to_a_notice_and_the_same_commit_is_not_analysed_again(store, source):
    connect, analyzer = connected(store, source)
    assert press(connect, store, source) == {"kind": "unchanged", "head_sha": A, "analyzed": False}
    source.head = B
    assert press(connect, store, source) == {"kind": "code_changed", "head_sha": B, "analyzed": True}
    assert [n["kind"] for n in store.view("plan-1")["notices"]] == ["check_config"]
    assert press(connect, store, source)["kind"] == "unchanged"
    assert analyzer.seen == [A, B] and row(store)["last_checked_at"]


def test_a_docs_only_commit_is_seen_without_analysis(store, source):
    connect, analyzer = connected(store, source)
    source.head, source.files = B, ["README.md"]
    assert press(connect, store, source) == {"kind": "docs_only", "head_sha": B, "analyzed": False}
    assert analyzer.seen == [A] and row(store)["last_seen_sha"] == B and store.view("plan-1")["notices"] == []


def test_a_commit_that_could_not_be_analysed_is_tried_again(store, source):
    connect, analyzer = connected(store, source, {B: RuntimeError("비밀 원문")})
    source.head = B
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    assert err.value.status == 502 and "비밀 원문" not in err.value.message
    assert row(store)["last_seen_sha"] == A and store.view("plan-1")["notices"] == []
    analyzer.table[B] = port(9000)
    assert press(connect, store, source)["analyzed"] is True


@pytest.mark.parametrize("status", ["failure", "partial_failure"])
def test_a_failed_result_is_analysed_again_even_if_the_commit_is_the_same(store, source, status):
    connect, analyzer = connected(store, source, {B: port(9000, run_status=status)})
    source.head = B
    press(connect, store, source)
    assert "unverified" in [n["kind"] for n in store.view("plan-1")["notices"]]
    assert row(store)["last_seen_sha"] == A                   # 분석에 성공해야 본 커밋을 옮긴다
    analyzer.table[B] = port(9000)
    assert press(connect, store, source) == {"kind": "code_changed", "head_sha": B, "analyzed": True}
    assert [n["kind"] for n in store.view("plan-1")["notices"]] == ["check_config"] and row(store)["last_seen_sha"] == B


def test_the_first_deployed_commit_stays_after_the_baseline_moves(store, source):
    connect, _ = connected(store, source)
    source.head = B
    press(connect, store, source)
    watch = store.view("plan-1")["watch"]
    store.acknowledge(watch["watch_id"], watch["latest_sha"], watch["revision"])
    connect.register_deployed(store, source, "plan-1", "u1", {**APP, "commit": C}, None)
    assert (row(store)["baseline_sha"], row(store)["deployed_sha"]) == (B, A)


# --- 공개 여부 ---

def test_a_repo_that_comes_back_returns_to_the_bots_list(store, source):
    connect, _ = connected(store, source)
    source.error = wg.RepoError(404, "x")
    assert press(connect, store, source) == {"kind": "unreachable", "head_sha": None, "analyzed": False}
    assert row(store)["state"] == "unreachable" and store.public_active() == []
    source.error = None
    press(connect, store, source)
    assert len(store.public_active()) == 1


def test_a_public_repo_that_turned_private_leaves_the_list_and_returns_when_public_again(store, source):
    connect, _ = connected(store, source)
    assert len(store.public_active()) == 1
    source.private = True
    press(connect, store, source)
    assert (row(store)["state"], row(store)["is_public"]) == ("active", 0) and store.public_active() == []
    source.private = False
    press(connect, store, source)
    assert len(store.public_active()) == 1


@pytest.mark.parametrize("status", [401, 429, 502])
def test_a_github_failure_is_not_taken_as_a_missing_repo(store, source, status):
    connect, _ = connected(store, source)
    source.error = wg.RepoError(status, "잠시 뒤")
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    assert err.value.status == status and row(store)["state"] == "active"


def test_a_repo_is_not_back_until_its_commit_is_read(store, source, monkeypatch):
    connect, _ = connected(store, source)
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error = None

    def limited(*_a, **_k):
        raise wg.RepoError(429, "한도")

    with monkeypatch.context() as m:
        m.setattr(source, "head_commit", limited)
        with pytest.raises(cn.ConnectError) as err:
            press(connect, store, source)
    assert err.value.status == 429 and row(store)["state"] == "unreachable" and store.public_active() == []
    press(connect, store, source)
    assert len(store.public_active()) == 1


def test_a_repo_is_not_back_until_its_new_commit_is_analysed(store, source):
    connect, analyzer = connected(store, source, {B: RuntimeError("x")})
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head = None, B
    with pytest.raises(cn.ConnectError):
        press(connect, store, source)
    assert row(store)["state"] == "unreachable" and store.public_active() == []


@pytest.mark.parametrize("status", ["failure", "partial_failure"])
def test_a_repo_is_not_back_while_the_analysis_returns_a_failure(store, source, status):
    connect, analyzer = connected(store, source, {B: port(9000, run_status=status)})
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head = None, B
    press(connect, store, source)
    assert row(store)["state"] == "unreachable" and store.public_active() == [] and row(store)["last_seen_sha"] == A
    assert "unverified" in [n["kind"] for n in store.view("plan-1")["notices"]]                # 실패는 기록한다
    analyzer.table[B] = port(9000)
    press(connect, store, source)
    assert len(store.public_active()) == 1 and row(store)["last_seen_sha"] == B


def test_a_waiting_commit_stays_when_its_analysis_failed(store, source):
    from datetime import datetime, timezone

    connect, _ = connected(store, source, {B: port(9000, run_status="failure")})
    watch, source.head = row(store)["watch_id"], B
    assert store.report_head(watch, B, datetime.now(timezone.utc)) == "accepted"
    press(connect, store, source)
    assert row(store)["pending_sha"] == B
    assert store.report_head(watch, B, datetime.now(timezone.utc)) == "duplicate"              # 봇이 같은 커밋을 다시 접수시키지 않는다


def test_a_repo_that_turned_private_is_hidden_even_if_the_check_fails(store, source):
    connect, _ = connected(store, source, {B: RuntimeError("x")})
    source.private, source.head = True, B
    with pytest.raises(cn.ConnectError):
        press(connect, store, source)
    assert row(store)["is_public"] == 0 and store.public_active() == []


def test_a_404_reported_while_analysing_is_not_overwritten(store, source):
    from datetime import datetime, timezone

    connect, _ = connected(store, source)
    watch, source.head = row(store)["watch_id"], B

    def slow(repo, sha, *, token):
        assert store.report_head(watch, None, datetime.now(timezone.utc)) == "accepted"
        return port(9000)

    connect.analyzer = slow
    press(connect, store, source)
    assert row(store)["state"] == "unreachable" and store.public_active() == []


# --- 배포한 커밋의 분석이 일부 실패로 남은 경우 ---

PARTIAL = {**record(port=f("unknown")), "run_status": "partial_failure"}


def test_a_partly_failed_baseline_is_filled_from_the_deployed_commit_without_a_notice(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL})
    with pytest.raises(cn.ConnectError) as err:                       # 다시 분석했지만 또 일부 실패 — 「변화 없음」으로 답하지 않는다
        press(connect, store, source)
    assert err.value.status == 502
    analyzer.table[A] = record()
    assert press(connect, store, source) == {"kind": "unchanged", "head_sha": A, "analyzed": True}
    assert store.view("plan-1")["notices"] == [] and row(store)["baseline_sha"] == A
    press(connect, store, source)
    assert analyzer.seen == [A, A, A]                                 # 채운 뒤에는 다시 분석하지 않는다
    source.head = B
    press(connect, store, source)
    changes = store.view("plan-1")["changes"]
    assert [c["field"] for c in changes] == ["port"] and changes[0]["before"]         # 채운 값과 비교한다


def test_a_partly_failed_baseline_is_filled_before_a_new_commit_is_compared(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL, B: record()})
    analyzer.table[A], source.head = record(), B
    assert press(connect, store, source)["analyzed"] is True
    assert analyzer.seen == [A, A, B] and store.view("plan-1")["notices"] == []       # 포트는 바뀌지 않았다


def test_a_baseline_that_cannot_be_read_again_does_not_block_new_commits(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL})
    analyzer.table[A] = RuntimeError("x")
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    assert err.value.status == 502                                    # 코드가 그대로면 실패를 「변화 없음」으로 답하지 않는다
    source.head = B
    assert press(connect, store, source)["analyzed"] is True
    assert row(store)["last_seen_sha"] == A                           # 배포한 커밋을 읽기 전에는 본 커밋을 옮기지 않는다
    assert press(connect, store, source) == {"kind": "code_changed", "head_sha": B, "analyzed": True}


@pytest.mark.parametrize("sent", [False, True])
def test_a_baseline_filled_later_takes_back_the_wrong_notice(store, source, sent):
    connect, analyzer = connected(store, source, {A: PARTIAL, B: record()})
    analyzer.table[A], source.head = RuntimeError("x"), B
    press(connect, store, source)
    wrong = store.view("plan-1")
    assert [(n["kind"], n["fields"]) for n in wrong["notices"]] == [("check_config", ["port"])]
    if sent:
        store.mark_delivered(wrong["notices"][0]["notice_id"])
    analyzer.table[A] = record()
    assert press(connect, store, source)["analyzed"] is True and analyzer.seen == [A, A, B, A, B]
    after = store.view("plan-1")
    assert [n["kind"] for n in after["notices"]] == (["cleared"] if sent else []) and after["changes"] == []
    assert after["watch"]["baseline_sha"] == A
    with pytest.raises(ow.Conflict):                                  # 고치기 전 화면에서 누른 「확인」
        store.acknowledge(wrong["watch"]["watch_id"], B, wrong["watch"]["revision"])
    press(connect, store, source)
    assert analyzer.seen == [A, A, B, A, B] and row(store)["last_seen_sha"] == B      # 채운 뒤에는 다시 하지 않는다


def test_a_repo_is_not_back_while_the_deployed_commit_cannot_be_analysed_again(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL})
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head, source.files = None, B, ["README.md"]
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    assert err.value.status == 502
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("unreachable", A) and store.public_active() == []
    analyzer.table[A] = record()
    assert press(connect, store, source) == {"kind": "docs_only", "head_sha": B, "analyzed": True}
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("active", B)


def test_a_repo_with_an_earlier_comparison_is_not_back_either(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL, B: record()})
    source.head = B
    press(connect, store, source)                                     # A는 또 일부 실패, B는 분석해 비교했다
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head, source.files = None, C, ["README.md"]
    assert press(connect, store, source) == {"kind": "docs_only", "head_sha": C, "analyzed": False}
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("unreachable", A)


def test_the_bot_never_sees_a_cleared_notice_while_a_new_commit_is_still_analysed(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL, B: record(), C: port(9000)})
    analyzer.table[A], source.head = RuntimeError("x"), B
    press(connect, store, source)                                     # 포트는 그대로인데 「설정 확인」이 나갔다
    store.mark_delivered(store.view("plan-1")["notices"][0]["notice_id"])
    analyzer.table[A], source.head = record(), C                      # C에서는 포트가 정말 바뀌었다
    during = []

    def watching(repo, sha, *, token):
        during.append((sha, [n["kind"] for n in store.bot_notices()[0]], row(store)["baseline_result"]))
        return analyzer(repo, sha, token=token)

    connect.analyzer = watching
    partial = row(store)["baseline_result"]
    press(connect, store, source)
    assert [(sha, kinds, base == partial) for sha, kinds, base in during] == [(A, [], True), (C, [], True)]
    assert [n["kind"] for n in store.bot_notices()[0]] == ["check_config"] and row(store)["baseline_result"] != partial
    with store._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM ops_notices WHERE kind='cleared'").fetchone()[0] == 0


def test_a_filled_baseline_is_not_kept_when_the_new_commit_could_not_be_analysed(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL, B: record(), C: RuntimeError("x")})
    analyzer.table[A], source.head = RuntimeError("x"), B
    press(connect, store, source)
    before = store.view("plan-1")
    analyzer.table[A], source.head = record(), C
    with pytest.raises(cn.ConnectError):
        press(connect, store, source)
    assert store.view("plan-1") == {**before, "watch": {**before["watch"], "last_checked_at": store.view("plan-1")["watch"]["last_checked_at"]}}
    analyzer.table[C] = port(9000)
    press(connect, store, source)
    assert [(n["kind"], n["fields"]) for n in store.view("plan-1")["notices"]] == [("check_config", ["port"])]
    assert analyzer.seen[-4:] == [A, C, A, C]


def test_a_repo_with_new_code_is_not_back_until_the_deployed_commit_is_read_again(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL, B: record()})
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head = None, B
    assert press(connect, store, source)["analyzed"] is True          # 비교와 알림은 한다
    assert [n["kind"] for n in store.view("plan-1")["notices"]] == ["check_config"]
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("unreachable", A) and store.public_active() == []
    analyzer.table[A] = record()
    press(connect, store, source)
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("active", B) and store.view("plan-1")["notices"] == []


def test_confirming_lets_a_repo_back_when_the_deployed_commit_is_never_read(store, source):
    connect, _ = connected(store, source, {A: PARTIAL, B: record()})
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head = None, B
    press(connect, store, source)
    watch = store.view("plan-1")["watch"]
    store.acknowledge(watch["watch_id"], B, watch["revision"])
    press(connect, store, source)
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("active", B)


def test_a_repo_is_not_back_when_there_is_no_analyzer_for_its_new_commit(store, source):
    connected(store, source)
    source.error = wg.RepoError(404, "x")
    press(cn.OpsConnect(), store, source)
    source.error, source.head = None, B
    press(cn.OpsConnect(), store, source)
    assert (row(store)["state"], row(store)["last_seen_sha"]) == ("unreachable", A) and store.public_active() == []
    source.head = A                                                   # 분석할 것이 없으면 다시 연다
    press(cn.OpsConnect(), store, source)
    assert row(store)["state"] == "active"


def held_back_on_b(store, source):
    """A의 분석이 일부 실패인 채 B를 분석해 비교했다 — 본 커밋은 A에 남는다."""
    connect, analyzer = connected(store, source, {A: PARTIAL, B: port(9000)})
    analyzer.table[A] = RuntimeError("x")
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, source.head = None, B
    press(connect, store, source)
    assert [n["kind"] for n in store.view("plan-1")["notices"]] == ["check_config"]
    return connect, analyzer


def test_a_branch_back_on_the_deployed_commit_does_not_send_the_change_it_left(store, source):
    connect, analyzer = held_back_on_b(store, source)
    analyzer.table[A], source.head, source.status = record(), A, "behind"
    assert press(connect, store, source) == {"kind": "unchanged", "head_sha": A, "analyzed": True}
    assert store.bot_notices()[0] == [] and analyzer.seen[-1] == A and analyzer.seen.count(B) == 1
    assert (row(store)["state"], row(store)["latest_sha"]) == ("active", A)
    calls = len(analyzer.seen)
    press(connect, store, source)
    assert len(analyzer.seen) == calls


def test_a_change_back_after_a_confirm_is_noticed(store, source):
    connect, analyzer = held_back_on_b(store, source)
    watch = store.view("plan-1")["watch"]
    store.acknowledge(watch["watch_id"], B, watch["revision"])
    analyzer.table[A], source.head, source.status = record(), A, "behind"
    assert press(connect, store, source)["analyzed"] is True
    assert [(n["kind"], n["fields"]) for n in store.view("plan-1")["notices"]] == [("check_config", ["port"])]
    assert (row(store)["baseline_sha"], row(store)["latest_sha"], row(store)["last_seen_sha"]) == (B, A, A)


def test_a_commit_seen_as_documents_only_is_not_compared_again(store, source):
    connect, analyzer = connected(store, source)
    source.head = B
    press(connect, store, source)
    before = store.view("plan-1")
    source.head, source.files = C, ["README.md"]
    press(connect, store, source)
    after = store.view("plan-1")
    assert {k: v for k, v in after.items() if k != "watch"} == {k: v for k, v in before.items() if k != "watch"}
    assert (after["watch"]["latest_sha"], row(store)["last_seen_sha"], after["watch"]["revision"]) == (C, C, before["watch"]["revision"])
    source.error = wg.RepoError(404, "x")
    press(connect, store, source)
    source.error, compared = None, []

    def failing(*args, **kwargs):
        compared.append(args)
        raise wg.RepoError(502, "x")

    source.changed_files = failing
    assert press(connect, store, source) == {"kind": "unchanged", "head_sha": C, "analyzed": False}
    assert row(store)["state"] == "active" and [n["kind"] for n in store.bot_notices()[0]] == ["check_config"]
    assert compared == [] and analyzer.seen == [A, B]
    with pytest.raises(ow.Conflict):                                  # 문서 커밋을 확인하기 전의 화면
        store.acknowledge(before["watch"]["watch_id"], B, before["watch"]["revision"])
    store.acknowledge(after["watch"]["watch_id"], C, after["watch"]["revision"])
    assert store.view("plan-1")["notices"] == [] and row(store)["baseline_sha"] == C


def test_documents_only_without_a_comparison_leaves_no_analysed_commit(store, source):
    connect, _ = connected(store, source)
    source.head, source.files = B, ["README.md"]
    press(connect, store, source)
    assert (row(store)["last_seen_sha"], row(store)["latest_sha"], row(store)["latest_result"]) == (B, None, None)


def test_only_documents_between_the_analysed_commit_and_now_are_not_analysed_again(store, source):
    connect, analyzer = held_back_on_b(store, source)
    watch = store.view("plan-1")["watch"]
    store.acknowledge(watch["watch_id"], B, watch["revision"])
    before, source.head = len(analyzer.seen), C
    source.changed_files = lambda _, base, head, *, token: wg.Comparison(["README.md"] if base == B else ["app.py", "README.md"], False, "ahead")
    analyzer.table[C] = port(9000)
    press(connect, store, source)                                     # 본 커밋 A와는 코드가 다르다 — 분석한다
    assert analyzer.seen[before:] == [C]


def test_a_baseline_the_user_moved_is_not_filled(store, source):
    connect, analyzer = connected(store, source, {A: PARTIAL})
    analyzer.table[A], source.head = RuntimeError("x"), B
    press(connect, store, source)
    watch = store.view("plan-1")["watch"]
    store.acknowledge(watch["watch_id"], B, watch["revision"])
    before, seen = row(store)["baseline_result"], list(analyzer.seen)
    store.refill_baseline(watch["watch_id"], A, record())             # 분석하는 사이에 「확인」을 눌렀다
    press(connect, store, source)
    assert row(store)["baseline_result"] == before and analyzer.seen == [*seen, B] and row(store)["last_seen_sha"] == B      # 배포한 커밋은 다시 읽지 않는다


# --- 등록하지 못한 경우 ---

def test_a_registration_that_failed_after_the_deployment_is_made_by_the_button(store, source):
    source.error = wg.RepoError(502, "x")
    connect, _ = connected(store, source)
    assert store.view("plan-1")["watch"] is None
    source.error, source.head = None, B
    assert press(connect, store, source)["analyzed"] is True and store.view("plan-1")["notices"]


def test_a_failed_analysis_of_the_deployed_commit_is_not_used_as_the_baseline(store, source):
    connect, _ = connected(store, source, {A: {"run_status": "failure", "errors": [], "fields": {}}})
    assert store.view("plan-1")["watch"] is None
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    assert err.value.status == 502


def test_without_an_app_or_an_analyzer_nothing_is_registered(store, source):
    with pytest.raises(cn.ConnectError) as err:
        press(cn.OpsConnect(Analyzer()), store, source, app=None)
    assert err.value.status == 404
    off = cn.OpsConnect()
    off.register_deployed(store, source, "plan-1", "u1", APP, None)
    with pytest.raises(cn.ConnectError) as err:
        press(off, store, source)
    assert err.value.status == 409 and source.calls == 0 and store.view("plan-1")["watch"] is None


def test_without_an_analyzer_a_new_commit_is_reported_but_stays_unseen(store, source):
    connected(store, source)
    source.head = B
    assert press(cn.OpsConnect(), store, source) == {"kind": "code_changed", "head_sha": B, "analyzed": False}
    assert row(store)["last_seen_sha"] == A


def test_two_checks_of_one_plan_do_not_overlap(store, source):
    connect, analyzer = connected(store, source)
    source.head = B
    entered, release, out = threading.Event(), threading.Event(), []

    def slow(repo, sha, *, token):
        entered.set()
        assert release.wait(10)
        return port(9000)

    connect.analyzer = slow
    first = threading.Thread(target=lambda: out.append(press(connect, store, source)))
    first.start()
    assert entered.wait(10)
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    release.set()
    first.join(10)
    assert err.value.status == 409 and out[0]["analyzed"] is True
    assert press(connect, store, source)["kind"] == "unchanged"      # 끝나면 다시 받는다


# --- 기다리던 커밋 ---

@pytest.mark.parametrize("files", [["app.py"], ["README.md"]])
def test_a_waiting_commit_is_cleared_so_that_going_back_to_it_is_new_again(store, source, files):
    from datetime import datetime, timezone

    connect, _ = connected(store, source)
    watch = row(store)["watch_id"]
    assert store.report_head(watch, B, datetime.now(timezone.utc)) == "accepted"
    source.head, source.files = C, files
    press(connect, store, source)
    assert (row(store)["pending_sha"], row(store)["pending_since"]) == (None, None)
    assert store.report_head(watch, B, datetime.now(timezone.utc)) == "accepted"      # 브랜치가 B로 되돌아갔다


# --- 모의 분석 파일 ---

def test_the_mock_file_answers_by_commit_and_then_by_default(tmp_path):
    path = tmp_path / "mock.json"
    path.write_text(json.dumps({"default": record(), B: port(9000)}), encoding="utf-8")
    analyze = cn.mock_analyzer(path)
    assert analyze("o/r", B, token=None) == port(9000) and analyze("o/r", A, token=None) == record()


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"default": {}}', '{"main": {"run_status": "success", "fields": {}}}',
                                  '{"default": {"run_status": "success", "fields": {"port": 1}}}'])
def test_a_malformed_mock_file_stops_the_server(tmp_path, monkeypatch, text):
    path = tmp_path / "mock.json"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv(cn.ENV_MOCK_ANALYSIS, str(path))
    with pytest.raises(ValueError):
        cn.OpsConnect.from_env()


def test_mock_analysis_is_off_unless_a_file_is_given(monkeypatch):
    monkeypatch.delenv(cn.ENV_MOCK_ANALYSIS, raising=False)
    assert (cn.OpsConnect.from_env().analyzer, cn.OpsConnect.from_env().analysis) == (None, "off")


# --- 배포부터 버튼까지(API) ---

ARN = "arn:aws:iam::123456789012:role/x"


@pytest.fixture
def web(monkeypatch, store, source):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from server_guard import api, web_auth as wa, web_backend as wb

    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: "engine"}))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    monkeypatch.setattr(api, "OPS_WATCH", store)
    monkeypatch.setattr(api, "REPOS", source)
    monkeypatch.setattr(api, "INSTALL_RESOLVER", lambda *_a: "npm-ci")
    monkeypatch.setattr(api, "OPS_CONNECT", cn.OpsConnect(Analyzer(), analysis=cn.MOCK))
    return TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})


def deploy(c, app=True):
    files = [("files", ("shop/package.json", b'{"dependencies":{"express":"^5"}}', "text/plain")),
             ("files", ("shop/server.js", b"require('express')().listen(4000)\n", "text/plain"))]
    a = c.post("/api/analyze/upload", files=files).json()
    body = {"profile": a["profile"], "design_text": a["design_text"]}
    if app:
        body.update(app_source=APP["source"], app_commit=A)
    d = c.post("/api/design/prepare", json=body).json()
    b = c.get("/api/backend").json()
    c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": ARN})
    out = c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                      "expected_mode": b["mode"], "server_instance": b["instance"]})
    assert out.status_code == 200 and out.json()["status"] == "created"
    return d["plan_id"]


def test_deploying_an_app_connects_its_repo_and_the_button_brings_the_notice(web, source):
    plan = deploy(web)
    seen = web.get("/api/ops/changes", params={"plan_id": plan}).json()
    assert (seen["watch"]["repo"], seen["watch"]["baseline_sha"], seen["analysis"]) == ("owner/name", A, "mock")
    source.head = B
    body = web.post("/api/ops/changes/check", json={"plan_id": plan}).json()
    assert body["check"] == {"kind": "code_changed", "head_sha": B, "analyzed": True}
    assert [n["kind"] for n in body["notices"]] == ["check_config"] and body["analysis"] == "mock"


def test_a_github_outage_does_not_change_the_deployment_result(web, source):
    source.error = wg.RepoError(502, "x")
    plan = deploy(web)
    assert web.get("/api/ops/changes", params={"plan_id": plan}).json()["watch"] is None
    r = web.post("/api/ops/changes/check", json={"plan_id": plan})
    assert r.status_code == 502
    source.error = None
    assert web.post("/api/ops/changes/check", json={"plan_id": plan}).json()["watch"]["baseline_sha"] == A


def test_a_server_without_an_app_has_no_repo_to_check(web, source):
    plan = deploy(web, app=False)
    assert source.calls == 0
    assert web.post("/api/ops/changes/check", json={"plan_id": plan}).status_code == 404


def test_only_a_whole_deployment_that_still_exists_has_a_deployed_app(web):
    from server_guard import api

    plan = deploy(web)
    state = api.BACKEND.deploy._state[plan]
    assert api.BACKEND.deploy.deployed_app(plan)["commit"] == A
    created = state["created"]
    state["created"] = created[:-1]
    assert api.BACKEND.deploy.deployed_app(plan) is None
    state["created"], state["teardown"] = created, {"status": "done"}
    assert api.BACKEND.deploy.deployed_app(plan) is None


def test_someone_elses_plan_is_refused_before_github_is_asked(web, source, monkeypatch):
    from fastapi import HTTPException

    from server_guard import api

    plan, calls = deploy(web), source.calls

    def refuse(_request, _plan_id):
        raise HTTPException(404, "이 계정의 계획이 아니에요.")

    monkeypatch.setattr(api, "_own", refuse)
    assert web.post("/api/ops/changes/check", json={"plan_id": plan}).status_code == 404 and source.calls == calls


def test_a_signed_in_user_without_a_github_token_is_asked_to_sign_in_again(web, source, store, monkeypatch):
    """토큰 없이 물으면 비공개 저장소가 404로 보여 「볼 수 없음」으로 바뀐다."""
    from server_guard import api

    plan, calls = deploy(web), source.calls

    class NoToken:
        enabled = True

        def github_token_for(self, _cookie):
            return None

    monkeypatch.setattr(api, "AUTH", NoToken())
    request = type("R", (), {"cookies": {}, "state": type("S", (), {})()})()
    with pytest.raises(api.HTTPException) as err:
        api._check_repo_now(request, store, plan)
    assert err.value.status_code == 401 and source.calls == calls and row(store, plan)["state"] == "active"


def test_the_button_shares_the_github_request_limit():
    from server_guard.web_limits import category

    assert category("/api/ops/changes/check") == "github"


# --- 배포를 되돌린 뒤 ---

def test_a_closed_watch_leaves_the_bots_lists_and_is_not_opened_again(store, source):
    connect, analyzer = connected(store, source)
    source.head = B
    press(connect, store, source)
    before = store.view("plan-1")
    assert store.bot_notices()[0]
    store.close("plan-1")
    assert store.public_active() == [] and store.bot_notices()[0] == []
    calls = source.calls
    with pytest.raises(cn.ConnectError) as err:
        press(connect, store, source)
    assert err.value.status == 409 and source.calls == calls and analyzer.seen == [A, B]
    watch = before["watch"]["watch_id"]
    store.record_repo(watch, public=True)                     # 확인하는 사이에 되돌리기가 끝난 경우
    store.record_repo(watch, public=None)
    connect.register_deployed(store, source, "plan-1", "u1", APP, None)
    after = store.view("plan-1")
    assert after["watch"]["state"] == "closed"
    assert (after["notices"], after["history"]) == (before["notices"], before["history"])      # 기록은 남긴다


def test_an_unwatchable_notice_of_a_removed_server_is_not_sent(store, source):
    connect, _ = connected(store, source)
    source.head = B
    press(connect, store, source)
    with store._connect() as db:
        db.execute("UPDATE ops_notices SET kind='unwatchable'")
        db.execute("UPDATE ops_watches SET state='unreachable'")
    assert len(store.bot_notices()[0]) == 1
    store.close("plan-1")
    assert store.bot_notices()[0] == []


def teardown(c, plan):
    b = c.get("/api/backend").json()
    r = c.post("/api/deploy/teardown", json={"plan_id": plan, "expected_mode": b["mode"], "server_instance": b["instance"]})
    assert r.status_code == 200
    for t in threading.enumerate():
        if t.name == f"teardown-{plan}":
            t.join(30)
    assert c.get("/api/deploy/teardown", params={"plan_id": plan}).json()["status"] == "done"


def test_undoing_the_deployment_stops_watching_only_that_plan(web, store, source):
    from server_guard import api

    api.BACKEND.deploy.follow_removals(api._close_watch)      # 서버는 시작할 때 연결한다(여기서는 백엔드를 바꿔 끼웠다)
    first, second = deploy(web), deploy(web)
    teardown(web, first)
    assert (row(store, first)["state"], row(store, second)["state"]) == ("closed", "active")
    assert web.post("/api/ops/changes/check", json={"plan_id": first}).status_code == 409


def test_a_removal_that_ended_before_the_connection_or_the_registration_is_not_missed(web, store):
    from server_guard import api

    plan = deploy(web)
    teardown(web, plan)
    assert row(store, plan)["state"] == "active"              # 아직 연결하지 않았다
    api.BACKEND.deploy.follow_removals(api._close_watch)
    assert row(store, plan)["state"] == "closed"
    with store._connect() as db:
        db.execute("UPDATE ops_watches SET state='active'")
    api._close_if_removed(plan)
    assert row(store, plan)["state"] == "closed"


def test_a_failure_to_stop_watching_is_retried_without_changing_the_removal(web, store, monkeypatch):
    import sqlite3

    from server_guard import api

    waiting, left = [], [2]
    monkeypatch.setattr(api.BACKEND.deploy, "_schedule", lambda delay, fn: waiting.append((delay, fn)))

    def locked_twice(plan_id):
        if left[0]:
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        api._close_watch(plan_id)

    api.BACKEND.deploy.follow_removals(locked_twice)
    plan = deploy(web)
    waiting.clear()
    teardown(web, plan)
    for _ in range(2):                                        # 사용자가 아무것도 누르지 않아도 다시 한다
        assert row(store, plan)["state"] == "active" and len(waiting) == 1
        delay, again = waiting.pop()
        assert delay == 60
        again()
    assert store.public_active() == [] and row(store, plan)["state"] == "closed" and waiting == []
    failed = [e for e in api.BACKEND.deploy.audit.entries
              if (e.get("code") if isinstance(e, dict) else getattr(e, "code", "")) == "deploy_removed_notify_failed"]
    assert len(failed) == 1


def test_a_registration_later_than_the_removal_is_also_retried(web, store, monkeypatch):
    from server_guard import api

    plan, waiting = deploy(web), []
    teardown(web, plan)
    monkeypatch.setattr(api.BACKEND.deploy, "_schedule", lambda _delay, fn: waiting.append(fn))
    broken = [True]

    def close(plan_id):
        if broken[0]:
            raise RuntimeError("저장소 고장")
        api._close_watch(plan_id)

    monkeypatch.setattr(api.BACKEND.deploy, "_on_removed", close)
    api._close_if_removed(plan)
    broken[0] = False
    waiting.pop()()
    assert row(store, plan)["state"] == "closed"


def test_restarting_the_virtual_server_stops_the_watches_of_its_lost_servers(web, store, source, monkeypatch):
    from server_guard import api, web_backend as wb

    removed, alive = deploy(web), deploy(web)
    virtual, real, unknown = "plan-start-check-shop-202612270000", "plan-start-check-shop-202612270001", "plan-old"
    connected(store, source, plan=virtual, backend="engine")  # engine에서 프로젝트 이름이 `start-check-shop`이면 실제 배포와 같은 모양이다
    connected(store, source, plan=real, backend="aws-start")
    connected(store, source, plan=unknown)
    assert row(store, alive)["backend"] == "engine"

    def broken(_plan_id):
        raise RuntimeError("저장소 고장")

    monkeypatch.setattr(api.BACKEND.deploy, "_schedule", lambda *_a: None)
    api.BACKEND.deploy.follow_removals(broken)
    teardown(web, removed)
    assert row(store, removed)["state"] == "active"
    monkeypatch.setattr(api, "BACKEND", wb.WebBackend("mock"))
    api._close_lost_watches()
    assert row(store, alive)["state"] == "active"             # 가상 환경이 아니면 건드리지 않는다
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: "engine"}))
    api._close_lost_watches()
    assert [row(store, p)["state"] for p in (removed, alive, virtual, real, unknown)] == ["closed", "closed", "closed", "active", "active"]
    assert web.post("/api/ops/changes/check", json={"plan_id": alive}).status_code == 409
