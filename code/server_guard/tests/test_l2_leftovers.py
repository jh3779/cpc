"""l2_leftovers의 보존 기간 설정(run_retention) 시험 — 가짜 로그 클라이언트·채널만 쓴다. 자동 리뷰: 이미 보존 기간이 있는 그룹을 줄이던 문제, 실패가 완료로 표시되던 문제."""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from server_guard import l2_leftovers, l2_run_all
from server_guard.audit import AuditLog
from server_guard.l2_leftovers import LeftoversIncompleteError, run_retention


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "PutRetentionPolicy")


class Clock:
    def now(self):
        return datetime(2026, 11, 26, 12, 0)


class Chan:
    def __init__(self):
        self.script, self.asked = {}, []

    def ask(self, req):
        self.asked.append(req.resource_id)

    def answer(self, request_id):
        return (0, "owner", "approve")


class Logs:
    """로그 그룹의 **현재 상태**를 가진 가짜. put은 상태를 바꾸고(after로 put 뒤 값을 다르게 할 수 있음), describe는 접두어가 맞는 그룹을 모두 돌려준다(실제 API처럼)."""
    def __init__(self, after=None, put_error=None, current=None, describe_error=None, streams=None, streams_error=None, page_size=50):
        self.put_calls, self.after, self.put_error = [], after or {}, put_error or {}
        self.state, self.describe_error = dict(current or {}), describe_error
        self.streams, self.streams_error, self.page_size, self.stream_calls = dict(streams or {}), streams_error, page_size, 0       # 그룹 이름 → 스트림 목록(없으면 기록 없음)

    def describe_log_streams(self, logGroupName, limit=50, nextToken=None):
        self.stream_calls += 1
        if self.streams_error:
            raise self.streams_error
        items = self.streams.get(logGroupName, [])
        start = int(nextToken or 0)
        page = items[start:start + self.page_size]
        out = {"logStreams": page}
        if start + self.page_size < len(items):
            out["nextToken"] = str(start + self.page_size)
        return out

    def put_retention_policy(self, logGroupName, retentionInDays):
        if logGroupName in self.put_error:
            raise self.put_error[logGroupName]
        self.put_calls.append((logGroupName, retentionInDays))
        self.state[logGroupName] = self.after.get(logGroupName, retentionInDays)

    def describe_log_groups(self, logGroupNamePrefix):
        if self.describe_error:
            raise self.describe_error
        return {"logGroups": [{"logGroupName": n, **({"retentionInDays": v} if v is not None else {})}
                              for n, v in self.state.items() if n.startswith(logGroupNamePrefix)]}


def lg(name, days=None):
    return NS(id=name, retention_days=days)


def run(groups, logs):
    for g in groups:
        logs.state.setdefault(g.id, g.retention_days)               # 수집 시점의 값이 현재 값이라고 가정(경합 시험은 current로 따로 지정)
    audit, chan = AuditLog(Clock().now), Chan()
    lines, problems = run_retention(groups, logs, chan, audit, Clock())
    return lines, problems, audit, chan


def test_only_groups_without_a_retention_period_are_changed_and_existing_ones_are_kept():
    logs = Logs()
    lines, problems, audit, chan = run([lg("/a", None), lg("/b", 30), lg("/c", 3), lg("/d", 7)], logs)
    assert logs.put_calls == [("/a", 7)] and problems == []                                        # 30일·3일·7일 그룹은 건드리지 않는다
    assert chan.asked == ["/a"]                                                                     # 변경하지 않는 그룹은 승인도 묻지 않는다
    assert any("/b: 보존 기간 30일이 이미 있어 변경하지 않음" in l for l in lines) and any("/c: 보존 기간 3일" in l for l in lines)
    assert [e["code"] for e in audit.entries if e["event"] == "executed"] == ["retention_7d"]


def test_a_failed_change_is_a_problem_not_a_success():
    logs = Logs(put_error={"/a": err("AccessDeniedException")})
    lines, problems, audit, _ = run([lg("/a"), lg("/b")], logs)
    assert logs.put_calls == [("/b", 7)] and problems == ["/a 보존 기간 설정 실패(AccessDeniedException)"]      # 하나가 실패해도 나머지는 계속 처리
    assert any(e["event"] == "denied" and e["resource_id"] == "/a" for e in audit.entries)


def test_a_sdk_error_without_a_response_is_reported_too():
    lines, problems, audit, _ = run([lg("/a")], Logs(put_error={"/a": ReadTimeoutError(endpoint_url="http://x")}))
    assert problems == ["/a 보존 기간 설정 결과 불명(ReadTimeoutError)"] and audit.entries[-1]["code"] == "retention_unknown"


@pytest.mark.parametrize("after", [None, 30, 14, 0])
def test_a_confirmed_value_other_than_seven_is_a_problem_and_is_not_recorded_as_executed(after):
    lines, problems, audit, _ = run([lg("/a")], Logs(after={"/a": after}))
    assert problems and "확인값" in problems[0]
    assert all(e["event"] != "executed" for e in audit.entries) and audit.entries[-1]["code"] == "retention_unconfirmed"


def test_the_leftovers_main_raises_after_writing_the_record_and_the_runner_stops_the_next_step():
    src = inspect.getsource(l2_leftovers.main)
    assert src.index(".write_text(\"\\n\".join(md)") < src.index("raise LeftoversIncompleteError")      # 기록 → 예외
    assert "run_retention(lg_before, logs, chan, audit, clock)" in src
    import re
    assert re.search(r"\n    if problems:[^\n]*\n\s+raise LeftoversIncompleteError", src)                 # 문제가 있을 때만(항상 아님·절대 아님) 예외
    assert issubclass(LeftoversIncompleteError, RuntimeError) and not issubclass(LeftoversIncompleteError, SystemExit)
    import argparse

    class Aws:
        def require_valid(self, margin=timedelta(minutes=5)):
            pass
    funcs = {"leftovers": lambda aws, a: (_ for _ in ()).throw(LeftoversIncompleteError("보존 기간 설정 실패")), "idle": lambda aws, a: None}
    res = l2_run_all.run_steps(("leftovers", "idle"), Aws(), argparse.Namespace(encrypted=False, trail_wait=900, idle_minutes=5), funcs=funcs, confirm=lambda m: True)
    assert [x.status for x in res] == ["실패", "실행 안 함"] and "LeftoversIncompleteError" in res[0].detail


def test_the_confirmation_texts_say_that_only_groups_without_retention_are_changed():
    assert "보존 기간이 없는" in l2_run_all.CHANGES["leftovers"] and "삭제" in l2_run_all.CHANGES["leftovers"] and "건드리지 않음" in l2_run_all.CHANGES["leftovers"]
    assert "보존 기간이 없는(무기한) 로그 그룹만 7일로" in inspect.getsource(l2_leftovers.main)


def test_a_retention_set_by_someone_else_after_collection_is_not_shortened():
    """자동 리뷰: 수집 때는 보존 기간이 없었지만 변경 직전에 다른 주체가 30일로 정했다면 7일로 덮어쓰지 않는다."""
    logs = Logs(current={"/a": 30})
    lines, problems, audit, chan = run([lg("/a", None)], logs)                                      # 수집 시점 값은 None
    assert logs.put_calls == [] and problems == [] and logs.state["/a"] == 30
    assert any("변경 직전 보존 기간 30일이 이미 설정돼 있어 변경하지 않음" in l for l in lines)
    assert [(e["event"], e["code"]) for e in audit.entries][-1] == ("held", "retention_already_set")


def test_only_the_group_with_exactly_the_same_name_is_judged_not_a_prefix_neighbour():
    """접두어 조회는 비슷한 이름의 다른 그룹도 돌려준다 — 첫 번째 결과를 쓰면 이웃 그룹의 값으로 판정한다."""
    logs = Logs(current={"/a2": 30, "/a": None})                                                     # '/a2'가 먼저 나온다
    lines, problems, _, _ = run([lg("/a", None)], logs)
    assert logs.put_calls == [("/a", 7)] and problems == [] and logs.state == {"/a2": 30, "/a": 7}
    logs = Logs(current={"/a2": None, "/a": 14})
    run([lg("/a", None)], logs)
    assert logs.put_calls == [] and logs.state["/a"] == 14


def test_when_the_current_value_cannot_be_read_nothing_is_changed():
    lines, problems, audit, _ = run([lg("/a", None)], Logs(describe_error=err("AccessDeniedException")))
    assert problems == ["/a 보존 기간 설정 실패(AccessDeniedException)"] and all(e["event"] != "executed" for e in audit.entries)
    logs = Logs(describe_error=ReadTimeoutError(endpoint_url="http://x"))
    lines, problems, _, _ = run([lg("/a", None)], logs)
    assert logs.put_calls == [] and problems == ["/a 보존 기간 설정 결과 불명(ReadTimeoutError)"]    # 읽지 못하면 쓰지 않는다


# ---- 자동 리뷰(#50 보존 기간 경합) 대응: 변경 직전에 7일보다 오래된 기록이 없는 그룹만 바꾼다 ----
DAY_MS = 24 * 3600 * 1000
NOW_MS = int(datetime(2026, 11, 26, 12, 0).replace(tzinfo=__import__("datetime").timezone.utc).timestamp() * 1000)


def stream(first_ms_ago=None, created_ms_ago=None):
    s = {}
    if first_ms_ago is not None:
        s["firstEventTimestamp"] = NOW_MS - first_ms_ago
    if created_ms_ago is not None:
        s["creationTime"] = NOW_MS - created_ms_ago
    return s


def test_a_group_with_events_older_than_seven_days_is_not_changed_so_nothing_can_be_deleted():
    logs = Logs(streams={"/a": [stream(first_ms_ago=1 * DAY_MS), stream(first_ms_ago=9 * DAY_MS)]})
    lines, problems, audit, _ = run([lg("/a", None)], logs)
    assert logs.put_calls == [] and problems == [] and logs.state["/a"] is None
    assert any("7일보다 오래된 기록" in l and "변경하지 않음" in l for l in lines)
    last = audit.entries[-1]
    assert (last["event"], last["code"]) == ("held", "retention_older_data_protected")


def test_a_group_with_only_recent_events_or_no_streams_is_changed():
    logs = Logs(streams={"/a": [stream(first_ms_ago=2 * DAY_MS), stream(first_ms_ago=6 * DAY_MS)]})                  # /b는 스트림이 없다(기록 없음)
    lines, problems, _, _ = run([lg("/a", None), lg("/b", None)], logs)
    assert logs.put_calls == [("/a", 7), ("/b", 7)] and problems == []


def test_the_guard_keeps_a_one_day_margin_so_events_at_the_seven_day_edge_are_not_treated_as_safe():
    """자동 리뷰: 정확히 7일 된 기록은 검사와 쓰기 사이에 시간이 흐르면 7일을 넘어 **정책이 적용되는 순간 삭제 대상**이 된다. 하루 여유를 둔다(6일 이내만 안전)."""
    for ago, expected in ((6 * DAY_MS, [("/a", 7)]), (6 * DAY_MS + 1, []), (7 * DAY_MS, []), (7 * DAY_MS + 1, [])):
        logs = Logs(streams={"/a": [stream(first_ms_ago=ago)]})
        run([lg("/a", None)], logs)
        assert logs.put_calls == expected, ago


def test_a_stream_without_any_timestamp_is_treated_as_unsafe():
    logs = Logs(streams={"/a": [{}]})
    lines, problems, audit, _ = run([lg("/a", None)], logs)
    assert logs.put_calls == [] and problems == [] and audit.entries[-1]["code"] == "retention_older_data_protected"


def test_a_stream_without_a_first_event_time_is_never_judged_by_its_creation_time():
    """자동 리뷰: 스트림 생성 시각은 그 안에 든 기록의 시각이 아니다(생성은 이틀 전이어도 10일 전 시각의 기록이 들어 있을 수 있다). 모르는 값을 다른 값으로 대체하지 않는다."""
    for ago in (2 * DAY_MS, 8 * DAY_MS):
        logs = Logs(streams={"/a": [stream(created_ms_ago=ago)]})
        lines, problems, audit, _ = run([lg("/a", None)], logs)
        assert logs.put_calls == [] and problems == [], ago
        assert audit.entries[-1]["code"] == "retention_older_data_protected" and audit.entries[-1]["details"]["reason"] == "first_event_time_unknown"


def _put_calls(logs):
    run([lg("/a", None)], logs)
    return logs.put_calls


def test_when_the_streams_cannot_be_read_nothing_is_changed_and_it_is_reported_as_a_problem():
    for exc, code in ((err("AccessDeniedException"), "denied"), (ReadTimeoutError(endpoint_url="x"), "held")):
        logs = Logs(streams_error=exc)
        lines, problems, audit, _ = run([lg("/a", None)], logs)
        assert logs.put_calls == [] and len(problems) == 1 and "기록 확인" in problems[0], code
        assert audit.entries[-1]["event"] == code


def test_a_group_with_too_many_streams_to_check_is_left_alone():
    many = [stream(first_ms_ago=DAY_MS)] * 300
    logs = Logs(streams={"/a": many}, page_size=50)
    lines, problems, audit, _ = run([lg("/a", None)], logs)
    assert logs.put_calls == [] and problems == [] and audit.entries[-1]["code"] == "retention_older_data_protected"
    assert logs.stream_calls <= 10                                                                       # 끝없이 읽지 않는다


def test_the_old_data_is_checked_after_the_last_retention_reread_so_a_race_cannot_delete_it():
    """보호선은 **쓰기 직전**에 확인한다: 오래된 기록이 있는 그룹은 어느 경합 순서에서도 put 호출 자체가 없다."""
    src = inspect.getsource(l2_leftovers.run_retention)
    assert src.index("_retention_of(logs, r.id)") < src.index("_holds_only_recent_data") < src.index("put_retention_policy")


# ---- 정경님 리뷰(#50): 로그 그룹마다 승인 요청 ID가 달라야 승인·감사 기록을 구분할 수 있다 ----
def test_every_log_group_gets_its_own_approval_request_id():
    logs = Logs(streams={})
    lines, problems, audit, _ = run([lg("/a", None), lg("/b", None), lg("/c", None)], logs)
    asked = [e["request_id"] for e in audit.entries if e["event"] == "owner_asked"]
    issued = [e["request_id"] for e in audit.entries if e["event"] == "approval_issued"]
    assert len(asked) == 3 and len(set(asked)) == 3 and asked == issued                       # 한 그룹의 요청·승인·실행 기록이 같은 ID로 묶이고 다른 그룹과 섞이지 않는다
    executed = [e["request_id"] for e in audit.entries if e["event"] == "executed"]
    assert sorted(executed) == sorted(asked)


# ---- 제품 경로(executor.execute_set_retention)와 같은 기준: 되돌릴 수 없는 설정, 같은 상수 ----
def test_the_retention_request_is_marked_irreversible_and_shares_the_product_constants():
    from server_guard import executor

    class RecordingChan(Chan):
        def ask(self, req):
            self.asked.append(req)

    logs, chan = Logs(current={"/a": None}), RecordingChan()
    run_retention([lg("/a")], logs, chan, AuditLog(Clock().now), Clock())
    assert [(r.action, r.reversible) for r in chan.asked] == [("set_retention_7d", False)]                # 예전에는 되돌릴 수 있다고 표시했다
    assert l2_leftovers.RETENTION_DAYS is executor.RETENTION_DAYS and logs.put_calls == [("/a", executor.RETENTION_DAYS)]
