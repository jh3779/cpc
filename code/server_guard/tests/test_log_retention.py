"""로그 그룹 보존 기간 설정(되돌릴 수 없음) — 제품 경로의 승인·재확인·실행 시험. 모의 환경(FakeCloud + 권한 래퍼 + 장애 주입)만 쓴다.

지키는 것: 보존 기간을 정하면 AWS가 그보다 오래된 기록을 지운다. 그래서 **보존 기간이 없고**, **기록을 만드는 함수가 없고**, **모든 기록이
(보존 기간 − 하루)보다 새로운** 범위 안 로그 그룹에만, **승인이 맞을 때만**, 요청 ID를 **즉시 저장되는 의도 기록에 선점한 뒤 한 번만** 쓴다.
쓴 뒤 다시 읽어 목표값일 때만 성공이다. 같은 요청 ID는 끝났든 결과를 모르든 다시 쓰지 못한다."""
from __future__ import annotations

import inspect
import threading
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.audit import EVENTS, AuditLog
from server_guard.executor import (
    RETENTION_ACTION, RETENTION_DAYS, RETENTION_SAFE_AGE, RETENTION_SAFETY_MARGIN, RETENTION_SUMMARY, DurableIntentLog, IntentLog,
    RetentionCode, execute_set_retention, resume, retention_data_risk, retention_denial,
)
from server_guard.gate import Ledger, Verdict
from server_guard.model import FIRST_EVENT_TIME_UNKNOWN, TOO_MANY_STREAMS, OldestLogEvent
from server_guard.pipeline import REVERSIBLE_ACTIONS, format_request, retention_request
from server_guard.port import METHODS, AccessDenied, NotSupported
from server_guard.wrappers import Policy, PolicyEnforcedCloud

from conftest import World

GROUP = "/aws/lambda/guard-test-fn"
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)


def world_with_group(retention=None, stream_ages=(DAY,), tags=None, policy=None, name=GROUP):
    w = World(policy)
    w.fake.add_log_group(name, retention_days=retention, tags={"env": "test"} if tags is None else tags)
    for age in stream_ages:
        w.fake.add_log_stream(name, age)
    return w


def run(w, rid=GROUP, approval=None, audit=None, cloud=None, intents=None, **kw):
    return execute_set_retention(cloud or w.cloud, approval=approval or w.approval(rid, action=RETENTION_ACTION), resource_id=rid,
                                 approvers=w.approvers, now=w.clock.now(), policy_version=w.policy_version,
                                 intents=w.intents if intents is None else intents,
                                 audit=AuditLog(w.clock.now) if audit is None else audit, **kw)


def writes(w):
    return w.cloud.calls.get("set_log_retention", 0)


def retention(w, rid=GROUP):
    return w.fake.get(rid).retention_days


# ---- 쓰는 경우: 보존 기간 없음 + 최근 기록만 + 범위 안 + 승인 일치 ----
def test_a_group_without_retention_holding_only_recent_logs_is_set_once_and_confirmed_by_rereading():
    w = world_with_group(stream_ages=(DAY, 2 * DAY))
    audit = AuditLog(w.clock.now)
    res = run(w, audit=audit)
    assert (res.status, res.decision.code) == ("EXECUTED", RetentionCode.SET) and retention(w) == RETENTION_DAYS
    assert writes(w) == 1
    assert [e["event"] for e in audit.entries] == ["intent", "retention_set"] and audit.verify() == []


def test_a_group_with_no_streams_has_nothing_to_delete_and_is_set():
    w = world_with_group(stream_ages=())
    assert run(w).status == "EXECUTED" and retention(w) == RETENTION_DAYS


def test_a_group_already_at_the_target_is_success_without_another_write():
    w = world_with_group(retention=RETENTION_DAYS, stream_ages=(30 * DAY,))       # 이미 7일이면 오래된 기록은 AWS가 이미 지우는 중이다 — 우리가 더할 변경이 없다
    res = run(w)
    assert (res.status, res.decision.code) == ("EXECUTED", RetentionCode.SET) and writes(w) == 0


# ---- 쓰지 않는 경우: 현재 보존 기간이 있다(어떤 값이든) ----
@pytest.mark.parametrize("current", [1, 3, 6, 14, 30, 3653])
def test_a_group_that_already_has_any_other_retention_is_left_alone(current):
    w = world_with_group(retention=current)
    res = run(w)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.ALREADY_SET)
    assert writes(w) == 0 and retention(w) == current


# ---- 쓰지 않는 경우: 지워질 수 있는 기록(경계: 정확히 6일은 안전, 1초라도 넘으면 보류) ----
@pytest.mark.parametrize("age,written", [
    (RETENTION_SAFE_AGE - SECOND, True), (RETENTION_SAFE_AGE, True), (RETENTION_SAFE_AGE + SECOND, False),
    (timedelta(days=RETENTION_DAYS), False), (30 * DAY, False),
])
def test_the_oldest_event_must_be_younger_than_retention_minus_one_day(age, written):
    w = world_with_group(stream_ages=(DAY, age))
    res = run(w)
    assert (writes(w) == 1) is written and (retention(w) == RETENTION_DAYS) is written
    if not written:
        assert (res.status, res.decision.code) == ("HELD", RetentionCode.OLDER_DATA_PROTECTED)


def test_the_safe_age_is_seven_days_minus_a_one_day_margin():
    assert (RETENTION_DAYS, RETENTION_SAFETY_MARGIN, RETENTION_SAFE_AGE) == (7, DAY, 6 * DAY)


@pytest.mark.parametrize("ages", [(None,), (DAY, None), (None, DAY)])
def test_a_stream_whose_first_event_time_is_unknown_blocks_the_write(ages):
    w = world_with_group(stream_ages=ages)
    res = run(w)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.OLDER_DATA_PROTECTED)
    assert FIRST_EVENT_TIME_UNKNOWN in res.decision.reasons and writes(w) == 0 and retention(w) is None


# ---- 쓰지 않는 경우: 범위 밖·로그 그룹이 아님·대상 없음 ----
@pytest.mark.parametrize("tags", [{}, {"env": "prod"}])
def test_a_log_group_outside_the_scope_is_denied(tags):
    w = world_with_group(tags=tags)
    res = run(w)
    assert (res.status, res.decision.code) == ("DENIED", RetentionCode.OUT_OF_SCOPE) and writes(w) == 0


def test_an_untagged_log_group_is_in_scope_only_by_the_configured_name_prefix():
    w = world_with_group(tags={}, policy=Policy(allow_retention=True, log_group_prefixes=("/aws/lambda/guard-test-",)))
    assert run(w, scope_prefixes=("/aws/lambda/other-",)).decision.code == RetentionCode.OUT_OF_SCOPE and writes(w) == 0
    assert run(w, scope_prefixes=("/aws/lambda/guard-test-",)).status == "EXECUTED" and retention(w) == RETENTION_DAYS


def test_the_permission_layer_still_refuses_when_only_the_guard_knows_the_prefix():
    """두 겹: 재확인이 접두어로 범위 안이라고 봐도, 권한(IAM 흉내)이 그 접두어를 모르면 쓰지 못한다."""
    w = world_with_group(tags={})                                                       # 모의 환경 기본 권한(sandbox)은 태그 범위만 안다
    res = run(w, scope_prefixes=("/aws/lambda/guard-test-",))
    assert (res.status, res.decision.code) == ("DENIED", RetentionCode.WRITE_DENIED) and retention(w) is None


def test_a_resource_that_is_not_a_log_group_is_denied_even_in_scope():
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"})
    res = run(w, rid=vid)
    assert (res.status, res.decision.code) == ("DENIED", RetentionCode.NOT_A_LOG_GROUP) and writes(w) == 0


def test_a_missing_group_is_denied():
    w = World()
    assert run(w, rid="/aws/lambda/guard-test-gone").decision.code == RetentionCode.TARGET_MISSING and writes(w) == 0


# ---- 쓰지 않는 경우: 승인이 맞지 않음 ----
@pytest.mark.parametrize("override,code", [
    (lambda now: {"approver": "mallory"}, RetentionCode.UNAUTHORIZED_APPROVER),
    (lambda now: {"resource_id": "/aws/lambda/guard-test-other"}, RetentionCode.RESOURCE_MISMATCH),
    (lambda now: {"action": "delete"}, RetentionCode.ACTION_MISMATCH),
    (lambda now: {"action": "set_retention_1d"}, RetentionCode.ACTION_MISMATCH),          # 승인은 7일 설정에 묶인다 — 다른 기간에 쓸 수 없다
    (lambda now: {"policy_version": "v0"}, RetentionCode.POLICY_VERSION_CHANGED),
    (lambda now: {"expires_at": now}, RetentionCode.APPROVAL_EXPIRED),                     # 만료 시각과 같으면 이미 만료(경계)
    (lambda now: {"expires_at": now - SECOND}, RetentionCode.APPROVAL_EXPIRED),
])
def test_a_mismatched_or_expired_approval_is_denied_without_reading_or_writing(override, code):
    w = world_with_group()
    res = run(w, approval=w.approval(GROUP, **{"action": RETENTION_ACTION, **override(w.clock.now())}))
    assert (res.status, res.decision.code) == ("DENIED", code)
    assert writes(w) == 0 and w.cloud.calls.get("oldest_log_event", 0) == 0 and retention(w) is None


# ---- 읽기 실패는 보류·거부(fail-closed) ----
@pytest.mark.parametrize("method,kind", [("oldest_log_event", "fail_before"), ("oldest_log_event", "timeout_before"),
                                         ("get", "fail_before"), ("get", "timeout_before")])
def test_a_failed_read_before_the_write_holds_and_never_writes(method, kind):
    w = world_with_group()
    w.cloud.inject(method, kind)
    res = run(w)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.GUARD_UNKNOWN) and writes(w) == 0


class DeniedOldestRead:
    """조회 권한이 없는 자격 — 스트림을 읽으면 AccessDenied."""
    def __init__(self, inner):
        self.inner = inner

    def oldest_log_event(self, group):
        raise AccessDenied("logs:DescribeLogStreams")

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_a_denied_stream_read_is_denied_and_never_writes():
    w = world_with_group()
    res = run(w, cloud=DeniedOldestRead(w.cloud))
    assert (res.status, res.decision.code) == ("DENIED", RetentionCode.GUARD_DENIED) and writes(w) == 0 and retention(w) is None


# ---- 쓰기: 한 번만, 다시 읽어 확인 ----
def test_a_lost_response_after_the_write_is_confirmed_by_rereading_without_a_second_write():
    w = world_with_group()
    w.cloud.inject("set_log_retention", "drop_response")
    res = run(w)
    assert (res.status, res.decision.code) == ("EXECUTED", RetentionCode.SET) and writes(w) == 1


@pytest.mark.parametrize("kind", ["timeout_before", "fail_before"])
def test_a_write_that_did_not_land_is_unknown_and_is_not_retried(kind):
    w = world_with_group()
    w.cloud.inject("set_log_retention", kind)
    res = run(w)
    assert (res.status, res.decision.code) == ("UNKNOWN", RetentionCode.UNKNOWN)
    assert writes(w) == 1 and retention(w) is None


def test_a_failed_reread_after_the_write_is_unknown_not_success():
    w = world_with_group()
    w.cloud.inject("get", "fail_before", skip=1)                                       # 재확인의 get만 실패(첫 get은 쓰기 전 재확인)
    res = run(w)
    assert (res.status, res.decision.code) == ("UNKNOWN", RetentionCode.UNKNOWN) and writes(w) == 1


class WritesOtherValue:
    """쓰기는 성공했다고 답하지만 실제 값이 목표와 다르다(다른 주체가 곧바로 바꿈 등)."""
    def __init__(self, inner, fake, value):
        self.inner, self.fake, self.value, self.writes = inner, fake, value, 0

    def set_log_retention(self, group, days):
        self.writes += 1
        self.fake.set_log_retention(group, self.value)

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.mark.parametrize("value", [1, 14, 30])
def test_a_reread_value_other_than_the_target_is_unconfirmed_not_success(value):
    w = world_with_group()
    cloud = WritesOtherValue(w.cloud, w.fake, value)
    res = run(w, cloud=cloud)
    assert (res.status, res.decision.code) == ("UNKNOWN", RetentionCode.UNCONFIRMED) and cloud.writes == 1


def test_a_policy_without_the_retention_right_denies_the_write_after_the_guard_passes():
    w = world_with_group(policy=Policy.v01())
    res = run(w)
    assert (res.status, res.decision.code) == ("DENIED", RetentionCode.WRITE_DENIED) and retention(w) is None


class Recorder:
    """호출 순서를 기록한다."""
    def __init__(self, inner):
        self.inner, self.order = inner, []

    def __getattr__(self, name):
        target = getattr(self.inner, name)
        if name not in METHODS:
            return target

        def call(*a, **kw):
            self.order.append(name)
            return target(*a, **kw)
        return call


def test_the_write_comes_only_after_all_guard_reads_and_is_followed_by_a_reread():
    w = world_with_group()
    rec = Recorder(w.cloud)
    run(w, cloud=rec)
    assert rec.order == ["get", "list_inventory", "oldest_log_event", "set_log_retention", "get"]   # 대상 → 생산자(함수) → 기록 나이 → 쓰기 → 확인


class FailingAudit(AuditLog):
    """의도 기록을 저장하지 못하는 감사 기록(디스크 오류 등)."""
    def append(self, event, **kw):
        if event == "intent":
            raise OSError("disk full")
        return super().append(event, **kw)


def test_no_write_happens_when_the_intent_cannot_be_recorded_first():
    w = world_with_group()
    with pytest.raises(OSError):
        run(w, audit=FailingAudit(w.clock.now))
    assert writes(w) == 0 and retention(w) is None


# ---- 감사 기록 ----
def test_refusals_and_outcomes_are_audited_with_their_codes():
    w = world_with_group(retention=30, name=GROUP)
    w.fake.add_log_group("/aws/lambda/guard-test-old", tags={"env": "test"})
    w.fake.add_log_stream("/aws/lambda/guard-test-old", 9 * DAY)
    audit = AuditLog(w.clock.now)
    run(w, audit=audit)
    run(w, rid="/aws/lambda/guard-test-old", audit=audit)
    run(w, rid="/aws/lambda/guard-test-old", approval=w.approval("/aws/lambda/guard-test-old", action="delete"), audit=audit)
    assert [(e["event"], e["code"]) for e in audit.entries] == [
        ("held", "retention_already_set"), ("held", "retention_older_data_protected"), ("denied", "action_mismatch")]
    assert audit.entries[1]["details"]["reasons"] == ["retention_older_data_protected", "older_than_6_days"]
    assert all(e["request_id"] for e in audit.entries) and audit.verify() == []


def test_the_success_event_is_a_registered_audit_event():
    assert "retention_set" in EVENTS


# ---- 미리 보기(retention_denial): 쓰지 않는다 ----
def test_the_denial_check_alone_never_writes_and_reports_none_when_safe():
    w = world_with_group()
    kw = dict(resource_id=GROUP, approvers=w.approvers, now=w.clock.now(), policy_version=w.policy_version)
    assert retention_denial(w.cloud, approval=w.approval(GROUP, action=RETENTION_ACTION), **kw) is None
    refusal = retention_denial(w.cloud, approval=w.approval(GROUP, action="stop"), **kw)
    assert (refusal.verdict, refusal.code) == (Verdict.DENY, RetentionCode.ACTION_MISMATCH)
    assert writes(w) == 0


# ---- 판정 규칙(순수 함수) ----
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("oldest,reason", [
    (OldestLogEvent(), None),                                                           # 기록 없음
    (OldestLogEvent(NOW - RETENTION_SAFE_AGE), None),
    (OldestLogEvent(NOW - RETENTION_SAFE_AGE - SECOND), "older_than_6_days"),
    (OldestLogEvent(NOW - DAY, FIRST_EVENT_TIME_UNKNOWN), FIRST_EVENT_TIME_UNKNOWN),       # 확인한 범위가 최근이어도 끝까지 못 봤으면 안전하지 않다
    (OldestLogEvent(None, TOO_MANY_STREAMS), TOO_MANY_STREAMS),
    (OldestLogEvent(NOW - 9 * DAY, TOO_MANY_STREAMS), "older_than_6_days"),               # 오래된 기록을 이미 봤으면 그것이 이유
])
def test_the_data_risk_rule(oldest, reason):
    assert retention_data_risk(oldest, NOW) == reason


# ---- 승인 요청: 되돌릴 수 없다고 표시 ----
def test_the_retention_approval_request_is_marked_irreversible_and_says_why():
    req = retention_request("req-ret-1", GROUP, NOW, timedelta(hours=3), "v1")
    assert (req.action, req.reversible, req.opt_in_stop, req.policy_version) == (RETENTION_ACTION, False, False, "v1")
    assert req.expires_at == NOW + timedelta(hours=3) and RETENTION_ACTION not in REVERSIBLE_ACTIONS and "stop" in REVERSIBLE_ACTIONS
    text = format_request(req)
    assert "되돌릴 수 없습니다" in text and RETENTION_SUMMARY in text and "응답이 없으면 아무것도 하지 않습니다" in text
    assert RETENTION_SUMMARY == ("기록을 만드는 함수가 없고 6일보다 오래된 기록이 없을 때만 실행하는 설정 — 설정 뒤에는 지금 남은 기록도 "
                                 "생긴 지 7일이 지나면 지워지고 백업은 없음(되돌릴 수 없음)")
    # 승인하는 사람이 「지금 기록은 남는다」고 오해하지 않게: 실행 조건만이 아니라 설정 뒤의 효과(지금 기록도 기한이 지나면 삭제·백업 없음)를 말한다(#220 자동 리뷰)
    assert f"{RETENTION_DAYS}일이 지나면 지워" in RETENTION_SUMMARY and "백업은 없음" in RETENTION_SUMMARY


# ---- 모의 환경과 권한 래퍼 ----
def test_the_fake_reports_the_earliest_first_event_and_stops_at_an_unknown_one():
    w = world_with_group(stream_ages=(2 * DAY, 5 * DAY, DAY))
    assert w.fake.oldest_log_event(GROUP) == OldestLogEvent(w.clock.now() - 5 * DAY)
    w.fake.add_log_stream(GROUP, None)
    w.fake.add_log_stream(GROUP, 9 * DAY)                                               # 모르는 스트림 뒤는 읽지 않는다(어댑터와 같다)
    assert w.fake.oldest_log_event(GROUP) == OldestLogEvent(w.clock.now() - 5 * DAY, FIRST_EVENT_TIME_UNKNOWN)


def test_the_fake_refuses_retention_calls_on_other_kinds():
    fake = World().fake
    vid = fake.add_volume(tags={"env": "test"})
    for call in (lambda: fake.oldest_log_event(vid), lambda: fake.set_log_retention(vid, 7)):
        with pytest.raises(NotSupported):
            call()


@pytest.mark.parametrize("policy,tags,allowed", [
    (Policy.sandbox(), {"env": "test"}, True),
    (Policy(allow_retention=True, log_group_prefixes=("/aws/lambda/guard-test-",)), {}, True),
    (Policy(allow_retention=True, log_group_prefixes=("/aws/lambda/other-",)), {}, False),
    (Policy.sandbox(), {"env": "prod"}, False),
    (Policy.v01(), {"env": "test"}, False),                                             # 실측 v01 권한에는 보존 기간 설정이 없다
])
def test_the_policy_wrapper_allows_retention_only_on_in_scope_log_groups(policy, tags, allowed):
    w = World()
    w.fake.add_log_group(GROUP, tags=tags)
    cloud = PolicyEnforcedCloud(w.fake, policy)
    if allowed:
        cloud.set_log_retention(GROUP, RETENTION_DAYS)
        assert w.fake.get(GROUP).retention_days == RETENTION_DAYS
    else:
        with pytest.raises(AccessDenied):
            cloud.set_log_retention(GROUP, RETENTION_DAYS)
        assert w.fake.get(GROUP).retention_days is None


def test_the_policy_wrapper_refuses_retention_on_a_non_log_group():
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"})
    with pytest.raises(AccessDenied):
        PolicyEnforcedCloud(w.fake, Policy.sandbox()).set_log_retention(vid, RETENTION_DAYS)


def test_both_new_port_methods_are_in_the_method_list_so_faults_and_error_translation_apply():
    assert {"oldest_log_event", "set_log_retention"} <= set(METHODS)


# ---- 자동 리뷰 #220 ①: 감사·의도 기록은 필수, 의도는 쓰기 전에 디스크에 ----
@pytest.mark.parametrize("name", ["audit", "intents"])
def test_the_audit_log_and_the_intent_store_are_required_arguments(name):
    assert inspect.signature(execute_set_retention).parameters[name].default is inspect.Parameter.empty


class ChecksDiskBeforeWrite:
    """쓰기 순간에 의도 파일을 **새로 열어** 이 요청의 의도가 이미 디스크에 있는지 본다."""
    def __init__(self, inner, path, request_id):
        self.inner, self.path, self.request_id, self.seen = inner, path, request_id, None

    def set_log_retention(self, group, days):
        self.seen = [e["phase"] for e in DurableIntentLog(self.path).to_list() if e["request_id"] == self.request_id]
        return self.inner.set_log_retention(group, days)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_the_intent_is_on_disk_before_the_write_and_marked_done_after_confirmation(tmp_path):
    w = world_with_group()
    path = tmp_path / "intents.json"
    approval = w.approval(GROUP, action=RETENTION_ACTION)
    cloud = ChecksDiskBeforeWrite(w.cloud, path, approval.request_id)
    assert run(w, cloud=cloud, approval=approval, intents=DurableIntentLog(path)).status == "EXECUTED"
    assert cloud.seen == ["intent"]
    assert [(e["action"], e["phase"]) for e in DurableIntentLog(path).to_list()] == [(RETENTION_ACTION, "done")]


# ---- 자동 리뷰 #220 ②: 같은 승인(요청 ID)은 한 번만 ----
@pytest.mark.parametrize("first_outcome", ["EXECUTED", "UNKNOWN", "EXECUTED_WITHOUT_WRITE"])
def test_the_same_request_id_cannot_be_used_again_after_success_or_an_unknown_result(first_outcome):
    w = world_with_group(retention=RETENTION_DAYS if first_outcome == "EXECUTED_WITHOUT_WRITE" else None)
    if first_outcome == "UNKNOWN":
        w.cloud.inject("set_log_retention", "timeout_before")
    approval = w.approval(GROUP, action=RETENTION_ACTION)
    assert run(w, approval=approval).status == first_outcome.split("_")[0]
    before = writes(w)
    again = run(w, approval=approval)
    assert (again.status, again.decision.code) == ("DENIED", RetentionCode.APPROVAL_REUSED) and writes(w) == before


def test_a_write_refused_by_permission_releases_the_claim_because_nothing_was_written():
    w = world_with_group(policy=Policy.v01())
    approval = w.approval(GROUP, action=RETENTION_ACTION)
    assert run(w, approval=approval).decision.code == RetentionCode.WRITE_DENIED and w.intents.entries == []
    assert run(w, approval=approval).decision.code == RetentionCode.WRITE_DENIED      # 쓰이지 않았으므로 같은 승인은 아직 쓰지 않은 것이다(삭제 경로 D-071과 같다)


class GuardBarrier:
    """두 실행이 모두 재확인을 통과한 뒤에야 선점으로 넘어가게 붙잡는다(가장 나쁜 경합 순서를 만든다)."""
    def __init__(self, inner, barrier):
        self.inner, self.barrier = inner, barrier

    def oldest_log_event(self, group):
        out = self.inner.oldest_log_event(group)
        self.barrier.wait(timeout=10)
        return out

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_two_parallel_runs_with_the_same_approval_write_only_once(tmp_path):
    w = world_with_group()
    approval, path, barrier, results = w.approval(GROUP, action=RETENTION_ACTION), tmp_path / "intents.json", threading.Barrier(2), []

    def one():
        results.append(run(w, cloud=GuardBarrier(w.cloud, barrier), approval=approval, intents=DurableIntentLog(path)))
    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert sorted((r.status, r.decision.code) for r in results) == [("DENIED", RetentionCode.APPROVAL_REUSED), ("EXECUTED", RetentionCode.SET)]
    assert writes(w) == 1


# ---- 자동 리뷰 #220 ①: 재시작 복구 — 남은 보존 기간 의도는 상태만 읽어 확정 ----
def pending_retention(approval, tmp_path):
    """쓰기 직후 프로세스가 죽은 것처럼: 의도는 디스크에 있고 끝 기록이 없다."""
    path = tmp_path / "intents.json"
    DurableIntentLog(path).claim(approval.request_id, RETENTION_ACTION, GROUP)
    return path


@pytest.mark.parametrize("state,outcome,phase", [(RETENTION_DAYS, "RECOVERED_EXECUTED", "done"), (None, "NEW_APPROVAL_REQUIRED", "closed"),
                                                 (14, "NEW_APPROVAL_REQUIRED", "closed")])
def test_restart_confirms_a_leftover_retention_intent_only_by_reading_the_state(tmp_path, state, outcome, phase):
    w = world_with_group(retention=state)
    approval = w.approval(GROUP, action=RETENTION_ACTION)
    path = pending_retention(approval, tmp_path)
    audit = AuditLog(w.clock.now)
    assert resume(w.cloud, Ledger(), DurableIntentLog(path), audit=audit) == {approval.request_id: outcome}
    assert [e["phase"] for e in DurableIntentLog(path).to_list()] == [phase] and writes(w) == 0       # 복구는 쓰지 않는다
    assert [(e["event"], e["code"]) for e in audit.entries] == [("resumed", outcome)]
    again = run(w, approval=approval, intents=DurableIntentLog(path))
    assert again.decision.code == RetentionCode.APPROVAL_REUSED and writes(w) == 0                    # 복구 뒤에도 같은 승인은 다시 못 쓴다


def test_restart_leaves_the_intent_pending_when_the_state_cannot_be_read(tmp_path):
    w = world_with_group()
    approval = w.approval(GROUP, action=RETENTION_ACTION)
    path = pending_retention(approval, tmp_path)
    w.cloud.inject("get", "fail_before")
    assert resume(w.cloud, Ledger(), DurableIntentLog(path)) == {approval.request_id: "UNKNOWN"}
    assert [e["phase"] for e in DurableIntentLog(path).to_list()] == ["intent"]



def test_a_restart_that_succeeds_after_an_unknown_one_still_records_the_success(tmp_path):
    """첫 재시작이 상태를 못 읽어 `resumed/UNKNOWN`만 남긴 뒤, 같은 감사 기록으로 다음 재시작이 목표값을 확인하면 성공(`RECOVERED_EXECUTED`)도 남는다 —
    결과 불명 기록을 「이미 성공을 적었다」로 읽어 최종 결과를 빠뜨리지 않는다(#220 자동 리뷰)."""
    w = world_with_group(retention=RETENTION_DAYS)
    approval = w.approval(GROUP, action=RETENTION_ACTION)
    path = pending_retention(approval, tmp_path)
    audit = AuditLog(w.clock.now)
    w.cloud.inject("get", "fail_before")
    assert resume(w.cloud, Ledger(), DurableIntentLog(path), audit=audit) == {approval.request_id: "UNKNOWN"}
    assert resume(w.cloud, Ledger(), DurableIntentLog(path), audit=audit) == {approval.request_id: "RECOVERED_EXECUTED"}
    assert [(e["event"], e["code"]) for e in audit.entries] == [("resumed", "UNKNOWN"), ("resumed", "RECOVERED_EXECUTED")]
    assert [e["phase"] for e in DurableIntentLog(path).to_list()] == ["done"]

def test_restart_still_confirms_delete_intents_the_old_way_next_to_retention_intents(tmp_path):
    w = world_with_group(retention=RETENTION_DAYS)
    vid = w.fake.add_volume(tags={"env": "test"})
    intents = IntentLog()
    intents.claim("req-del", "delete", vid)
    intents.claim("req-ret", RETENTION_ACTION, GROUP)
    w.fake.human_delete(vid)
    assert resume(w.cloud, Ledger(), intents) == {"req-del": "RECOVERED_EXECUTED", "req-ret": "RECOVERED_EXECUTED"}


# ---- 자동 리뷰 #220 ③: 기록을 만드는 쪽(생산자)이 없는 로그 그룹만 ----
def test_a_group_whose_function_still_exists_is_held_without_reading_or_writing():
    w = world_with_group()
    w.fake.add_function("guard-test-fn")
    res = run(w)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.PRODUCER_ACTIVE)
    assert writes(w) == 0 and w.cloud.calls.get("oldest_log_event", 0) == 0


def test_a_function_of_a_similar_name_is_not_mistaken_for_the_producer():
    w = world_with_group()
    w.fake.add_function("guard-test-fn2")
    assert run(w).status == "EXECUTED"


@pytest.mark.parametrize("name", ["/sg/todo-app/app", "/aws/lambda/a/b", "/aws/lambda/us-east-1.guard-test-fn", "/aws/lambda/", "/custom/group"])
def test_a_group_whose_producer_cannot_be_named_is_held(name):
    w = world_with_group(name=name)
    res = run(w, rid=name)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.PRODUCER_UNKNOWN) and writes(w) == 0


@pytest.mark.parametrize("kind", ["fail_before", "timeout_before"])
def test_a_function_list_that_cannot_be_read_holds(kind):
    w = world_with_group()
    w.cloud.inject("list_inventory", kind)
    res = run(w)
    assert (res.status, res.decision.code) == ("HELD", RetentionCode.PRODUCER_UNKNOWN) and writes(w) == 0


def test_the_producer_check_is_part_of_the_recheck_right_before_the_write():
    w = world_with_group()
    kw = dict(resource_id=GROUP, approvers=w.approvers, now=w.clock.now(), policy_version=w.policy_version)
    assert retention_denial(w.cloud, approval=w.approval(GROUP, action=RETENTION_ACTION), **kw) is None
    w.fake.add_function("guard-test-fn")                                                          # 미리 보기 뒤에 함수가 다시 생겼다
    assert run(w).decision.code == RetentionCode.PRODUCER_ACTIVE and writes(w) == 0
