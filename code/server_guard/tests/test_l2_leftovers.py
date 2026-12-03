"""l2_leftovers의 보존 기간 설정(run_retention) 시험 — 가짜 로그·Lambda 클라이언트를 실제 어댑터(`Boto3Cloud`)에 끼워 쓴다(AWS 호출 없음).
자동 리뷰: 이미 보존 기간이 있는 그룹을 줄이던 문제, 실패가 완료로 표시되던 문제. #220: 시험 도구도 제품 실행기(`execute_set_retention`)를 거친다 —
승인(`Approval`) → 재확인(보존 기간·함수·기록 나이) → 즉시 저장되는 의도 기록에 선점 → 쓰기 → 다시 읽어 확인."""
from __future__ import annotations

import inspect
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from server_guard import executor, l2_leftovers, l2_run_all
from server_guard.audit import AuditLog
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.executor import DurableIntentLog, IntentLog
from server_guard.l2_leftovers import LeftoversIncompleteError, run_retention

UTC = timezone.utc
NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "PutRetentionPolicy")


class Clock:
    def now(self):
        return NOW


class Chan:
    """승인 채널 대역 — `ScriptedChannel`과 같은 모양((결정, 승인자))으로 답한다."""
    def __init__(self, decision="approve"):
        self.script, self.asked, self.decision = {}, [], decision

    def ask(self, req):
        self.asked.append(req.resource_id)

    def answer(self, request_id):
        return (self.decision, "owner")


class Pages:
    def __init__(self, fn):
        self.fn = fn

    def paginate(self, **kw):
        return [self.fn(**kw)]


class Logs:
    """로그 그룹의 **현재 상태**를 가진 가짜. put은 상태를 바꾸고(after로 put 뒤 값을 다르게 할 수 있음), describe는 접두어가 맞는 그룹을 모두 돌려준다(실제 API처럼).
    `calls`에 호출 순서를 남긴다."""
    def __init__(self, after=None, put_error=None, current=None, describe_error=None, streams=None, streams_error=None, page_size=50):
        self.put_calls, self.after, self.put_error = [], after or {}, put_error or {}
        self.state, self.describe_error = dict(current or {}), describe_error
        self.streams, self.streams_error, self.page_size, self.stream_calls = dict(streams or {}), streams_error, page_size, 0       # 그룹 이름 → 스트림 목록(없으면 기록 없음)
        self.calls = []

    def describe_log_streams(self, logGroupName, limit=50, nextToken=None):
        self.calls.append("describe_log_streams")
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
        self.calls.append("put_retention_policy")
        if logGroupName in self.put_error:
            raise self.put_error[logGroupName]
        self.put_calls.append((logGroupName, retentionInDays))
        self.state[logGroupName] = self.after.get(logGroupName, retentionInDays)

    def describe_log_groups(self, logGroupNamePrefix):
        self.calls.append("describe_log_groups")
        if self.describe_error:
            raise self.describe_error
        return {"logGroups": [{"logGroupName": n, "creationTime": 0, **({"retentionInDays": v} if v is not None else {})}
                              for n, v in self.state.items() if n.startswith(logGroupNamePrefix)]}

    def get_paginator(self, name):
        assert name == "describe_log_groups"
        return Pages(self.describe_log_groups)


class Lambda:
    """살아 있는 함수 목록 대역(`list_functions`)."""
    def __init__(self, logs, names=(), error=None):
        self.logs, self.names, self.error = logs, names, error

    def get_paginator(self, name):
        assert name == "list_functions"

        def page():
            self.logs.calls.append("list_functions")
            if self.error:
                raise self.error
            return {"Functions": [{"FunctionName": n} for n in self.names]}
        return NS(paginate=lambda: [page()])


class Session:
    def __init__(self, logs, lam):
        self.logs, self.lam = logs, lam

    def client(self, name, region_name=None):
        return {"logs": self.logs, "lambda": self.lam}.get(name, NS())


def cloud_over(logs, functions=(), functions_error=None):
    return Boto3Cloud(session=Session(logs, Lambda(logs, functions, functions_error)))


def lg(name, days=None):
    return NS(id=name, retention_days=days)


def run(groups, logs, functions=(), functions_error=None, intents=None, chan=None, request_prefix="req-ret"):
    for g in groups:
        logs.state.setdefault(g.id, g.retention_days)               # 수집 시점의 값이 현재 값이라고 가정(경합 시험은 current로 따로 지정)
    audit, chan = AuditLog(Clock().now), chan or Chan()
    lines, problems = run_retention(groups, cloud_over(logs, functions, functions_error), chan, audit,
                                    IntentLog() if intents is None else intents, Clock(), request_prefix=request_prefix)
    return lines, problems, audit, chan


def events(audit, rid=None):
    return [(e["event"], e["code"]) for e in audit.entries if rid is None or e["resource_id"] == rid]


def test_only_groups_without_a_retention_period_are_changed_and_existing_ones_are_kept():
    logs = Logs()
    lines, problems, audit, chan = run([lg("/aws/lambda/guard-test-a", None), lg("/aws/lambda/guard-test-b", 30), lg("/aws/lambda/guard-test-c", 3), lg("/aws/lambda/guard-test-d", 7)], logs)
    assert logs.put_calls == [("/aws/lambda/guard-test-a", 7)] and problems == []                                        # 30일·3일·7일 그룹은 건드리지 않는다
    assert chan.asked == ["/aws/lambda/guard-test-a"]                                                                     # 변경하지 않는 그룹은 승인도 묻지 않는다
    assert any("/aws/lambda/guard-test-b: 보존 기간 30일이 이미 있어 변경하지 않음" in l for l in lines) and any("/aws/lambda/guard-test-c: 보존 기간 3일" in l for l in lines)
    assert [e["code"] for e in audit.entries if e["event"] == "retention_set"] == ["retention_7d"]


def test_a_failed_change_is_a_problem_not_a_success():
    logs = Logs(put_error={"/aws/lambda/guard-test-a": err("AccessDeniedException")})
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a"), lg("/aws/lambda/guard-test-b")], logs)
    assert logs.put_calls == [("/aws/lambda/guard-test-b", 7)] and problems == ["/aws/lambda/guard-test-a 보존 기간 설정 거부(access_denied)"]      # 하나가 실패해도 나머지는 계속 처리
    assert ("denied", "access_denied") in events(audit, "/aws/lambda/guard-test-a")


def test_a_sdk_error_without_a_response_is_reported_too():
    logs = Logs(put_error={"/aws/lambda/guard-test-a": ReadTimeoutError(endpoint_url="http://x")})
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a")], logs)
    assert problems == ["/aws/lambda/guard-test-a 보존 기간 설정 결과 불명(retention_unknown)"] and audit.entries[-1]["code"] == "retention_unknown"
    assert logs.calls.count("put_retention_policy") == 1                                            # 결과를 몰라도 다시 쓰지 않는다


@pytest.mark.parametrize("after", [None, 30, 14, 0])
def test_a_confirmed_value_other_than_seven_is_a_problem_and_is_not_recorded_as_executed(after):
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a")], Logs(after={"/aws/lambda/guard-test-a": after}))
    assert problems == ["/aws/lambda/guard-test-a 보존 기간 설정 결과 불명(retention_unconfirmed)"] and any("확인값" in l for l in lines)
    assert all(e["event"] != "retention_set" for e in audit.entries) and audit.entries[-1]["code"] == "retention_unconfirmed"


def test_the_leftovers_main_raises_after_writing_the_record_and_the_runner_stops_the_next_step():
    src = inspect.getsource(l2_leftovers.main)
    assert src.index(".write_text(\"\\n\".join(md)") < src.index("raise LeftoversIncompleteError")      # 기록 → 예외
    assert re.search(r"run_retention\(lg_before, cloud, chan, audit, intents, clock", src)
    assert re.search(r"\n    if problems:[^\n]*\n\s+raise LeftoversIncompleteError", src)                 # 문제가 있을 때만(항상 아님·절대 아님) 예외
    assert issubclass(LeftoversIncompleteError, RuntimeError) and not issubclass(LeftoversIncompleteError, SystemExit)
    import argparse

    class Aws:
        def require_valid(self, margin=timedelta(minutes=5)):
            pass
    funcs = {"leftovers": lambda aws, a: (_ for _ in ()).throw(LeftoversIncompleteError("보존 기간 설정 실패")), "idle": lambda aws, a: None}
    res = l2_run_all.run_steps(("leftovers", "idle"), Aws(), argparse.Namespace(encrypted=False, trail_wait=900, idle_minutes=5), funcs=funcs, confirm=lambda m: True)
    assert [x.status for x in res] == ["실패", "실행 안 함"] and "LeftoversIncompleteError" in res[0].detail


def test_the_confirmation_texts_say_that_only_groups_without_retention_and_without_a_function_are_changed():
    for text in (l2_run_all.CHANGES["leftovers"], inspect.getsource(l2_leftovers.main)):
        assert "보존 기간이 없는(무기한) 로그 그룹" in text and "삭제" in text and "건드리지 않음" in text and "함수가 남아 있는 그룹" in text


def test_a_retention_set_by_someone_else_after_collection_is_not_shortened():
    """자동 리뷰: 수집 때는 보존 기간이 없었지만 변경 직전에 다른 주체가 30일로 정했다면 7일로 덮어쓰지 않는다."""
    logs = Logs(current={"/aws/lambda/guard-test-a": 30})
    lines, problems, audit, chan = run([lg("/aws/lambda/guard-test-a", None)], logs)                                      # 수집 시점 값은 None
    assert logs.put_calls == [] and problems == [] and logs.state["/aws/lambda/guard-test-a"] == 30
    assert any("/aws/lambda/guard-test-a: 변경 직전 보존 기간이 이미 설정돼 있어 변경하지 않음" in l and "30" in l for l in lines)
    assert events(audit)[-1] == ("held", "retention_already_set")


def test_only_the_group_with_exactly_the_same_name_is_judged_not_a_prefix_neighbour():
    """접두어 조회는 비슷한 이름의 다른 그룹도 돌려준다 — 첫 번째 결과를 쓰면 이웃 그룹의 값으로 판정한다."""
    logs = Logs(current={"/aws/lambda/guard-test-a2": 30, "/aws/lambda/guard-test-a": None})                                                     # '/a2'가 먼저 나온다
    lines, problems, _, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [("/aws/lambda/guard-test-a", 7)] and problems == [] and logs.state == {"/aws/lambda/guard-test-a2": 30, "/aws/lambda/guard-test-a": 7}
    logs = Logs(current={"/aws/lambda/guard-test-a2": None, "/aws/lambda/guard-test-a": 14})
    run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [] and logs.state["/aws/lambda/guard-test-a"] == 14


@pytest.mark.parametrize("exc,event,code", [(err("AccessDeniedException"), "denied", "retention_guard_access_denied"),
                                            (ReadTimeoutError(endpoint_url="http://x"), "held", "retention_guard_unknown")])
def test_when_the_current_value_cannot_be_read_nothing_is_changed(exc, event, code):
    logs = Logs(describe_error=exc)
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [] and len(problems) == 1 and code in problems[0] and events(audit)[-1] == (event, code)


# ---- 자동 리뷰(#50 보존 기간 경합) 대응: 변경 직전에 7일보다 오래된 기록이 없는 그룹만 바꾼다 ----
DAY_MS = 24 * 3600 * 1000
NOW_MS = int(NOW.timestamp() * 1000)


def stream(first_ms_ago=None, created_ms_ago=None):
    s = {}
    if first_ms_ago is not None:
        s["firstEventTimestamp"] = NOW_MS - first_ms_ago
    if created_ms_ago is not None:
        s["creationTime"] = NOW_MS - created_ms_ago
    return s


def test_a_group_with_events_older_than_seven_days_is_not_changed_so_nothing_can_be_deleted():
    logs = Logs(streams={"/aws/lambda/guard-test-a": [stream(first_ms_ago=1 * DAY_MS), stream(first_ms_ago=9 * DAY_MS)]})
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [] and problems == [] and logs.state["/aws/lambda/guard-test-a"] is None
    assert any("6일보다 오래된 기록" in l and "변경하지 않음" in l for l in lines)
    assert events(audit)[-1] == ("held", "retention_older_data_protected")


def test_a_group_with_only_recent_events_or_no_streams_is_changed():
    logs = Logs(streams={"/aws/lambda/guard-test-a": [stream(first_ms_ago=2 * DAY_MS), stream(first_ms_ago=6 * DAY_MS)]})                  # /b는 스트림이 없다(기록 없음)
    lines, problems, _, _ = run([lg("/aws/lambda/guard-test-a", None), lg("/aws/lambda/guard-test-b", None)], logs)
    assert logs.put_calls == [("/aws/lambda/guard-test-a", 7), ("/aws/lambda/guard-test-b", 7)] and problems == []


def test_the_guard_keeps_a_one_day_margin_so_events_at_the_seven_day_edge_are_not_treated_as_safe():
    """자동 리뷰: 정확히 7일 된 기록은 검사와 쓰기 사이에 시간이 흐르면 7일을 넘어 **정책이 적용되는 순간 삭제 대상**이 된다. 하루 여유를 둔다(6일 이내만 안전)."""
    for ago, expected in ((6 * DAY_MS, [("/aws/lambda/guard-test-a", 7)]), (6 * DAY_MS + 1, []), (7 * DAY_MS, []), (7 * DAY_MS + 1, [])):
        logs = Logs(streams={"/aws/lambda/guard-test-a": [stream(first_ms_ago=ago)]})
        run([lg("/aws/lambda/guard-test-a", None)], logs)
        assert logs.put_calls == expected, ago


def test_a_stream_without_any_timestamp_is_treated_as_unsafe():
    logs = Logs(streams={"/aws/lambda/guard-test-a": [{}]})
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [] and problems == [] and audit.entries[-1]["code"] == "retention_older_data_protected"


def test_a_stream_without_a_first_event_time_is_never_judged_by_its_creation_time():
    """자동 리뷰: 스트림 생성 시각은 그 안에 든 기록의 시각이 아니다(생성은 이틀 전이어도 10일 전 시각의 기록이 들어 있을 수 있다). 모르는 값을 다른 값으로 대체하지 않는다."""
    for ago in (2 * DAY_MS, 8 * DAY_MS):
        logs = Logs(streams={"/aws/lambda/guard-test-a": [stream(created_ms_ago=ago)]})
        lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
        assert logs.put_calls == [] and problems == [], ago
        last = audit.entries[-1]
        assert last["code"] == "retention_older_data_protected" and last["details"]["reasons"] == ["retention_older_data_protected", "first_event_time_unknown"]


@pytest.mark.parametrize("exc,event", [(err("AccessDeniedException"), "denied"), (ReadTimeoutError(endpoint_url="x"), "held")])
def test_when_the_streams_cannot_be_read_nothing_is_changed_and_it_is_reported_as_a_problem(exc, event):
    logs = Logs(streams_error=exc)
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [] and len(problems) == 1 and "retention_guard" in problems[0]
    assert audit.entries[-1]["event"] == event


def test_a_group_with_too_many_streams_to_check_is_left_alone():
    many = [stream(first_ms_ago=DAY_MS)] * 300
    logs = Logs(streams={"/aws/lambda/guard-test-a": many}, page_size=50)
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.put_calls == [] and problems == [] and audit.entries[-1]["code"] == "retention_older_data_protected"
    assert logs.stream_calls <= 10                                                                       # 끝없이 읽지 않는다


def test_the_write_comes_after_every_recheck_and_is_followed_by_a_reread():
    """보호선은 **쓰기 직전에** 모두 다시 본다: 현재 값 → 살아 있는 함수 → 기록 나이 → 쓰기 → 다시 읽기. 어느 경합 순서에서도 쓰기가 앞서지 않는다."""
    logs = Logs(streams={"/aws/lambda/guard-test-a": [stream(first_ms_ago=DAY_MS)]})
    run([lg("/aws/lambda/guard-test-a", None)], logs)
    assert logs.calls == ["describe_log_groups", "list_functions", "describe_log_streams", "put_retention_policy", "describe_log_groups"]


# ---- 정경님 리뷰(#50): 로그 그룹마다 승인 요청 ID가 달라야 승인·감사 기록을 구분할 수 있다 ----
def test_every_log_group_gets_its_own_approval_request_id():
    logs = Logs(streams={})
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a", None), lg("/aws/lambda/guard-test-b", None), lg("/aws/lambda/guard-test-c", None)], logs)
    asked = [e["request_id"] for e in audit.entries if e["event"] == "owner_asked"]
    issued = [e["request_id"] for e in audit.entries if e["event"] == "approval_issued"]
    assert len(asked) == 3 and len(set(asked)) == 3 and asked == issued                       # 한 그룹의 요청·승인·실행 기록이 같은 ID로 묶이고 다른 그룹과 섞이지 않는다
    executed = [e["request_id"] for e in audit.entries if e["event"] == "retention_set"]
    assert sorted(executed) == sorted(asked)


# ---- 제품 경로(executor.execute_set_retention)와 같은 기준: 되돌릴 수 없는 설정, 같은 상수 ----
def test_the_retention_request_is_marked_irreversible_and_shares_the_product_constants():
    class RecordingChan(Chan):
        def ask(self, req):
            self.asked.append(req)

    logs, chan = Logs(current={"/aws/lambda/guard-test-a": None}), RecordingChan()
    run_retention([lg("/aws/lambda/guard-test-a")], cloud_over(logs), chan, AuditLog(Clock().now), IntentLog(), Clock())
    assert [(r.action, r.reversible) for r in chan.asked] == [("set_retention_7d", False)]                # 예전에는 되돌릴 수 있다고 표시했다
    assert l2_leftovers.RETENTION_DAYS is executor.RETENTION_DAYS and logs.put_calls == [("/aws/lambda/guard-test-a", executor.RETENTION_DAYS)]


# ---- 자동 리뷰 #220: 시험 도구도 제품 실행기를 거친다(생산자 확인·요청 ID 선점·승인 응답 확인) ----
def test_a_group_whose_function_still_exists_is_left_alone():
    logs = Logs(streams={"/aws/lambda/guard-test-fn": [stream(first_ms_ago=DAY_MS)]})
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-fn")], logs, functions=("guard-test-fn",))
    assert logs.put_calls == [] and problems == [] and events(audit)[-1] == ("held", "retention_producer_active")
    assert "describe_log_streams" not in logs.calls


def test_a_function_list_that_cannot_be_read_is_a_problem_and_nothing_is_changed():
    logs = Logs()
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-fn")], logs, functions_error=err("AccessDeniedException"))
    assert logs.put_calls == [] and problems == ["/aws/lambda/guard-test-fn 확인하지 못해 보류(retention_producer_unknown)"]


def test_the_same_request_ids_cannot_change_anything_again_on_a_durable_intent_file(tmp_path):
    path = tmp_path / "intents.json"
    logs = Logs()
    run([lg("/aws/lambda/guard-test-a")], logs, intents=DurableIntentLog(path))
    logs.state["/aws/lambda/guard-test-a"] = None                                                                          # 누군가 보존 기간을 지웠다
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a")], logs, intents=DurableIntentLog(path))
    assert logs.put_calls == [("/aws/lambda/guard-test-a", 7)] and problems == ["/aws/lambda/guard-test-a 보존 기간 설정 거부(approval_reused)"]
    run([lg("/aws/lambda/guard-test-a")], logs, intents=DurableIntentLog(path), request_prefix="req-next")                  # 새 승인(새 요청 ID)이면 다시 판단한다
    assert logs.put_calls == [("/aws/lambda/guard-test-a", 7), ("/aws/lambda/guard-test-a", 7)]


@pytest.mark.parametrize("decision", ["hold", "deny"])
def test_nothing_is_changed_unless_the_owner_approves(decision):
    logs = Logs()
    lines, problems, audit, _ = run([lg("/aws/lambda/guard-test-a")], logs, chan=Chan(decision))
    assert logs.put_calls == [] and problems == [] and events(audit)[-1] == ("held" if decision == "hold" else "denied", f"owner_{decision}")


def test_the_real_aws_run_keeps_intents_and_audit_on_disk_and_recovers_first():
    src = inspect.getsource(l2_leftovers.main)
    assert "DurableIntentLog(" in src and "FileAuditLog(" in src and "audit = AuditLog(" not in src
    assert src.index("resume(") < src.index("pl.run()") < src.index("run_retention(")                 # 지난 실행이 남긴 의도를 먼저 확정한다


# ---- 자동 리뷰 #220 2차: 결과를 모르는 지난 의도가 있으면 새 실제 변경을 하지 않는다 ----
@pytest.mark.parametrize("outcome", [{"req-old": "UNKNOWN"}, {"req-a": "RECOVERED_EXECUTED", "req-b": "UNKNOWN"}])
def test_an_unresolved_previous_intent_stops_the_run_before_any_new_change(outcome):
    with pytest.raises(l2_leftovers.LeftoversIncompleteError, match="req-"):
        l2_leftovers.stop_if_unresolved(outcome)


@pytest.mark.parametrize("outcome", [{}, {"req-a": "RECOVERED_EXECUTED"}, {"req-a": "NEW_APPROVAL_REQUIRED"}])
def test_resolved_previous_intents_let_the_run_continue(outcome):
    l2_leftovers.stop_if_unresolved(outcome)


def test_the_real_aws_run_checks_unresolved_intents_before_the_pipeline_and_the_retention_writes():
    src = inspect.getsource(l2_leftovers.main)
    assert src.index("resume(") < src.index("stop_if_unresolved(") < src.index("pl.run()") < src.index("run_retention(")
