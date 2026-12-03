"""boto3 어댑터의 보존 기간 설정용 두 메서드 — 가장 오래된 기록 읽기(`oldest_log_event`)와 쓰기(`set_log_retention`).
moto 위에서 돌리고, moto가 흉내 내지 못하는 실패(권한 거부·제한·시간 초과)는 클라이언트 메서드를 바꿔 끼워 만든다. 실제 AWS를 쓰지 않는다."""
from __future__ import annotations

import io
import json
import time
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, NoCredentialsError, ReadTimeoutError
from moto import mock_aws

from server_guard import boto3_logs
from server_guard.audit import AuditLog
from server_guard.executor import RETENTION_ACTION, RETENTION_DAYS, IntentLog, RetentionCode, execute_set_retention
from server_guard.gate import Approval
from server_guard.model import FIRST_EVENT_TIME_UNKNOWN, TOO_MANY_STREAMS, OldestLogEvent
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotFound
from test_contract_l0_vs_l1 import MotoBackend

GROUP = "/aws/lambda/guard-test-fn"
DAY_MS = 24 * 3600 * 1000


@pytest.fixture
def cloud(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        c = MotoBackend().cloud
        c.logs.create_log_group(logGroupName=GROUP)
        yield c


def now_ms():
    return int(time.time() * 1000)


def stream(cloud, name, *ages_ms):
    """스트림을 만들고 `ages_ms`(지금으로부터 밀리초 전) 시각의 기록을 넣는다. 비우면 기록 없는 스트림."""
    cloud.logs.create_log_stream(logGroupName=GROUP, logStreamName=name)
    if ages_ms:
        base = now_ms()
        cloud.logs.put_log_events(logGroupName=GROUP, logStreamName=name,
                                  logEvents=[{"timestamp": base - a, "message": "x"} for a in sorted(ages_ms, reverse=True)])
    return base - max(ages_ms) if ages_ms else None


def at(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


# ---- 읽기 ----
def test_a_group_without_streams_has_no_oldest_event_and_is_complete(cloud):
    assert cloud.oldest_log_event(GROUP) == OldestLogEvent()


def test_the_oldest_first_event_is_found_across_streams_on_later_pages(cloud):
    for i in range(55):                                                               # 한 쪽은 50개 — 가장 오래된 기록은 둘째 쪽에 둔다
        stream(cloud, f"s{i:03d}", DAY_MS)
    oldest = stream(cloud, "s999", 4 * DAY_MS)
    assert cloud.oldest_log_event(GROUP) == OldestLogEvent(at(oldest))


def test_a_stream_without_events_makes_the_answer_incomplete(cloud):
    seen = stream(cloud, "a", 2 * DAY_MS)
    stream(cloud, "b")                                                                # 기록이 없으면 firstEventTimestamp가 없다(실제 AWS도 같다)
    assert cloud.oldest_log_event(GROUP) == OldestLogEvent(at(seen), FIRST_EVENT_TIME_UNKNOWN)


def test_reading_stops_after_the_page_limit_and_says_so(cloud, monkeypatch):
    monkeypatch.setattr(boto3_logs, "MAX_STREAM_PAGES", 1)
    for i in range(51):
        stream(cloud, f"s{i:03d}", DAY_MS)
    got = cloud.oldest_log_event(GROUP)
    assert got.incomplete == TOO_MANY_STREAMS and got.at is not None


class Pages:
    """describe_log_streams 대역 — 정해진 쪽을 차례로 돌려주고 호출 인자를 남긴다."""
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, **kw):
        self.calls.append(kw)
        i = int(kw.get("nextToken", 0))
        return {"logStreams": self.pages[i], **({"nextToken": str(i + 1)} if i + 1 < len(self.pages) else {})}


def test_pagination_passes_the_token_and_reads_at_most_the_page_limit(cloud, monkeypatch):
    recent = now_ms() - DAY_MS
    pages = Pages([[{"firstEventTimestamp": recent}]] * (boto3_logs.MAX_STREAM_PAGES + 3))
    monkeypatch.setattr(cloud.logs, "describe_log_streams", pages)
    assert cloud.oldest_log_event(GROUP) == OldestLogEvent(at(recent), TOO_MANY_STREAMS)
    assert len(pages.calls) == boto3_logs.MAX_STREAM_PAGES
    assert [c.get("nextToken") for c in pages.calls] == [None] + [str(i) for i in range(1, boto3_logs.MAX_STREAM_PAGES)]
    assert all(c["logGroupName"] == GROUP for c in pages.calls)


def raises(exc):
    def f(*a, **kw):
        raise exc
    return f


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "DescribeLogStreams")


@pytest.mark.parametrize("exc,expected", [
    (client_error("AccessDeniedException"), AccessDenied),
    (client_error("ResourceNotFoundException"), NotFound),
    (client_error("ThrottlingException"), CloudUnavailable),
    (client_error("SomethingNewException"), CloudUnavailable),                       # 변환표에 없는 코드도 날것으로 새지 않는다(호출자는 보류로 다룬다)
    (ReadTimeoutError(endpoint_url="x"), CloudUnavailable),
    (ConnectTimeoutError(endpoint_url="x"), CloudUnavailable),
])
def test_every_read_error_becomes_a_port_error(cloud, monkeypatch, exc, expected):
    monkeypatch.setattr(cloud.logs, "describe_log_streams", raises(exc))
    with pytest.raises(expected):
        cloud.oldest_log_event(GROUP)


# ---- 쓰기 ----
def test_set_log_retention_writes_the_value_that_get_reads_back(cloud):
    cloud.set_log_retention(GROUP, RETENTION_DAYS)
    assert cloud.get(GROUP).retention_days == RETENTION_DAYS


@pytest.mark.parametrize("code,expected", [("AccessDeniedException", AccessDenied), ("ResourceNotFoundException", NotFound),
                                           ("ThrottlingException", CloudUnavailable)])
def test_write_errors_are_translated_by_the_port_wrapper(cloud, monkeypatch, code, expected):
    monkeypatch.setattr(cloud.logs, "put_retention_policy", raises(client_error(code)))
    with pytest.raises(expected):
        cloud.set_log_retention(GROUP, RETENTION_DAYS)



@pytest.mark.parametrize("error", [client_error("SomeUnmappedServiceException"), NoCredentialsError()], ids=["client_error", "botocore_error"])
def test_an_unmapped_write_error_is_reported_as_an_unknown_result(cloud, monkeypatch, error):
    """변환표에 없는 SDK 오류도 날것으로 새지 않는다 — 되돌릴 수 없는 쓰기라 「반영됐는지 모름」(CloudTimeout)으로 바꿔 실행기가 다시 읽어 확정하게 한다."""
    monkeypatch.setattr(cloud.logs, "put_retention_policy", raises(error))
    with pytest.raises(CloudTimeout):
        cloud.set_log_retention(GROUP, RETENTION_DAYS)



def test_a_non_sdk_error_in_the_write_is_not_turned_into_an_unknown_result(cloud, monkeypatch):
    """SDK 오류가 아닌 예외(코드 결함 등)는 「결과 모름」으로 삼키지 않고 그대로 낸다."""
    monkeypatch.setattr(cloud.logs, "put_retention_policy", raises(ValueError("bug")))
    with pytest.raises(ValueError):
        cloud.set_log_retention(GROUP, RETENTION_DAYS)

def test_an_unmapped_read_error_elsewhere_is_still_raised_as_is(cloud, monkeypatch):
    """결과 불명 변환은 보존 기간 쓰기에만 한다 — 다른 포트 메서드는 지금처럼 변환표에 없는 오류를 그대로 낸다."""
    monkeypatch.setattr(cloud.logs, "get_paginator", raises(client_error("SomeUnmappedServiceException")))
    with pytest.raises(ClientError):
        cloud.get(GROUP)

# ---- 실행기 + 어댑터(moto) ----
def execute(cloud):
    now = datetime.now(timezone.utc)
    approval = Approval("req-ret-1", GROUP, RETENTION_ACTION, "owner", now, now + timedelta(hours=1), "v1")
    return execute_set_retention(cloud, approval=approval, resource_id=GROUP, approvers=frozenset({"owner"}), now=now,
                                 policy_version="v1", scope_prefixes=("/aws/lambda/guard-test-",), intents=IntentLog(),
                                 audit=AuditLog(lambda: now))


def test_end_to_end_a_recent_group_is_set_and_confirmed(cloud):
    stream(cloud, "a", DAY_MS, 3 * DAY_MS)
    res = execute(cloud)
    assert (res.status, res.decision.code) == ("EXECUTED", RetentionCode.SET) and cloud.get(GROUP).retention_days == RETENTION_DAYS


def test_end_to_end_a_group_with_eight_day_old_logs_is_held_and_not_written(cloud):
    stream(cloud, "a", DAY_MS)
    stream(cloud, "b", 8 * DAY_MS)
    res = execute(cloud)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.OLDER_DATA_PROTECTED) and cloud.get(GROUP).retention_days is None


def test_end_to_end_a_denied_stream_read_never_writes(cloud, monkeypatch):
    monkeypatch.setattr(cloud.logs, "describe_log_streams", raises(client_error("AccessDeniedException")))
    put = []
    monkeypatch.setattr(cloud.logs, "put_retention_policy", lambda **kw: put.append(kw))
    res = execute(cloud)
    assert (res.status, res.decision.code) == ("DENIED", RetentionCode.GUARD_DENIED) and put == []



def test_end_to_end_an_unmapped_write_error_ends_unknown_with_an_audit_record(cloud, monkeypatch):
    stream(cloud, "a", DAY_MS)
    monkeypatch.setattr(cloud.logs, "put_retention_policy", raises(client_error("SomeUnmappedServiceException")))
    now = datetime.now(timezone.utc)
    approval = Approval("req-ret-1", GROUP, RETENTION_ACTION, "owner", now, now + timedelta(hours=1), "v1")
    audit = AuditLog(lambda: now)
    res = execute_set_retention(cloud, approval=approval, resource_id=GROUP, approvers=frozenset({"owner"}), now=now,
                                policy_version="v1", scope_prefixes=("/aws/lambda/guard-test-",), intents=IntentLog(), audit=audit)
    assert (res.status, res.decision.code) == ("UNKNOWN", RetentionCode.UNKNOWN)
    assert [e["event"] for e in audit.entries] == ["intent", "unknown"]

def live_function(cloud, name):
    """moto에 같은 이름의 Lambda 함수를 만든다(호출은 하지 않는다)."""
    trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    arn = cloud.iam.create_role(RoleName=f"{name}-role", AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("h.py", "def h(e, c):\n    return 1\n")
    cloud.lam.create_function(FunctionName=name, Runtime="python3.12", Role=arn, Handler="h.h", Code={"ZipFile": buf.getvalue()})


def test_end_to_end_a_group_whose_function_still_exists_is_held_and_not_written(cloud):
    stream(cloud, "a", DAY_MS)
    live_function(cloud, "guard-test-fn")
    res = execute(cloud)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.PRODUCER_ACTIVE) and cloud.get(GROUP).retention_days is None


def test_end_to_end_a_function_list_that_cannot_be_read_holds(cloud, monkeypatch):
    stream(cloud, "a", DAY_MS)
    monkeypatch.setattr(cloud.lam, "get_paginator", raises(client_error("AccessDeniedException")))
    res = execute(cloud)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.PRODUCER_UNKNOWN) and cloud.get(GROUP).retention_days is None
