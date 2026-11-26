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
    """put 뒤 describe가 돌려줄 값을 그룹별로 정한다(기본 7)."""
    def __init__(self, after=None, put_error=None):
        self.put_calls, self.after, self.put_error = [], after or {}, put_error or {}

    def put_retention_policy(self, logGroupName, retentionInDays):
        if logGroupName in self.put_error:
            raise self.put_error[logGroupName]
        self.put_calls.append((logGroupName, retentionInDays))

    def describe_log_groups(self, logGroupNamePrefix):
        v = self.after.get(logGroupNamePrefix, 7)
        return {"logGroups": [{"retentionInDays": v} if v is not None else {}]}


def lg(name, days=None):
    return NS(id=name, retention_days=days)


def run(groups, logs):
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
