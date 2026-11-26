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
    def __init__(self, after=None, put_error=None, current=None, describe_error=None):
        self.put_calls, self.after, self.put_error = [], after or {}, put_error or {}
        self.state, self.describe_error = dict(current or {}), describe_error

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
