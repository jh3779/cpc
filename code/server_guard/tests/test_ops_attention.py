"""운영 현황의 「먼저 볼 것(주의)」 목록(읽기 전용, D-049) 시험 — 모의 환경(L0)만, 실제 AWS·LLM 호출 없음.

불변 조건: 클라우드에는 `list_inventory`만 부른다 · 읽지 못한 것은 「주의 없음」이 아니라 「확인하지 못함」이다(fail-closed) ·
같은 입력이면 같은 출력 · 주의 순서는 결정적이다(만료 지남 > 만료 임박 > 방치 후보 > 확인하지 못함 > 보존 기간 미설정).
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard import ops_status as ops
from server_guard.ops_status import AttentionCode, UncheckedCause
from server_guard.port import AccessDenied

from test_ops_status import _DenyKind, _TagsNotRead, _tags

HARMLESS_FLAGS = {"no_expiry_tag", "keep"}          # 주의 목록에 오르지 않아도 되는 표시(태그가 없는 것은 읽기 실패가 아니다)


def _entries_by_target(report):
    return {e.target: e for e in report.attention}


def _codes(entry):
    return [r.code for r in entry.reasons]


def _collect(cloud, world):
    return ops.collect_ops_status(cloud, world.clock.now())


class _RecordingCloud:
    """어떤 메서드가 불렸는지 모두 적는 감싸개 — 읽기 외 호출이 없는지 본다."""

    def __init__(self, inner):
        self._inner = inner
        self.called: list[str] = []

    def __getattr__(self, name):
        value = getattr(self._inner, name)
        if callable(value):
            self.called.append(name)
        return value


# ---- 읽기만 한다 ----
def test_given_a_mixed_world_when_attention_is_built_then_only_list_inventory_is_called(world):
    world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=40))
    world.fake.add_volume(tags=_tags(expires=world.clock.now().date() - timedelta(days=1)))
    world.fake.add_log_group("/aws/lambda/ops-a", tags=_tags())
    cloud = _RecordingCloud(world.cloud)
    report = _collect(cloud, world)
    assert report.attention                                                       # 주의 목록을 실제로 만들었다
    assert set(cloud.called) == {"list_inventory"}


# ---- 경계값 ----
@pytest.mark.parametrize("delta_days,expected", [
    (-1, AttentionCode.EXPIRED),
    (0, AttentionCode.EXPIRING_SOON),          # 만료일 당일은 아직 지나지 않았다
    (2, AttentionCode.EXPIRING_SOON),          # 임박 기준 2일(포함)
    (3, None),
])
def test_given_an_expiry_date_when_attention_is_built_then_the_boundary_decides_the_reason(world, delta_days, expected):
    vid = world.fake.add_volume(tags=_tags(expires=world.clock.now().date() + timedelta(days=delta_days)))
    entry = _entries_by_target(_collect(world.cloud, world)).get(vid)
    if expected is None:
        assert entry is None
    else:
        assert _codes(entry) == [expected] and entry.reasons[0].days_left == delta_days


@pytest.mark.parametrize("ago,idle", [(timedelta(hours=12), True), (timedelta(hours=11, minutes=59), False)])
def test_given_last_activity_when_attention_is_built_then_twelve_hours_exactly_is_an_idle_candidate(world, ago, idle):
    iid = world.fake.add_instance(tags=_tags(expires=world.clock.now().date() + timedelta(days=30)), last_activity_ago=ago)
    entry = _entries_by_target(_collect(world.cloud, world)).get(iid)
    if idle:
        assert _codes(entry) == [AttentionCode.IDLE_CANDIDATE] and entry.reasons[0].idle_hours == 12
    else:
        assert entry is None


def test_given_an_idle_candidate_when_it_is_described_then_the_test_only_threshold_caveat_is_kept(world):
    iid = world.fake.add_instance(tags=_tags(), last_activity_ago=timedelta(hours=30))
    report = _collect(world.cloud, world)
    text = ops.describe_attention(_entries_by_target(report)[iid].reasons[0], report.idle_for)
    assert "30시간" in text and "12시간" in text and "시험용 값" in text


# ---- 확인하지 못함(fail-closed) ----
def test_given_a_kind_listing_that_fails_when_attention_is_built_then_the_whole_kind_is_unchecked_with_the_error(world):
    world.fake.add_volume(tags=_tags())
    report = _collect(_DenyKind(world.cloud, "volume", AccessDenied), world)
    entry = _entries_by_target(report)["volume"]
    assert entry.whole_kind and _codes(entry) == [AttentionCode.UNCHECKED]
    assert entry.reasons[0].cause is UncheckedCause.READ_FAILED and entry.reasons[0].error == "AccessDenied"
    assert "조회 실패" in ops.describe_attention(entry.reasons[0], report.idle_for)


def test_given_a_kind_whose_tags_are_not_read_when_attention_is_built_then_it_is_unchecked_not_silently_dropped(world):
    world.fake.add_log_group("/aws/lambda/ops-b", tags=_tags())
    report = _collect(_TagsNotRead(world.cloud), world)
    entry = _entries_by_target(report)["log_group"]
    assert entry.whole_kind and entry.reasons[0].cause is UncheckedCause.TAGS_NOT_READ
    assert "태그를 읽지 않는 종류" in ops.describe_attention(entry.reasons[0], report.idle_for)


def test_given_a_running_server_without_activity_signal_when_attention_is_built_then_it_is_unchecked_not_fine(world):
    iid = world.fake.add_instance(tags=_tags(expires=world.clock.now().date() + timedelta(days=30)), last_activity_ago=None)
    report = _collect(world.cloud, world)
    reason = _entries_by_target(report)[iid].reasons[0]
    assert reason.code is AttentionCode.UNCHECKED and reason.cause is UncheckedCause.NO_ACTIVITY_SIGNAL
    assert "활동 신호 없음" in ops.describe_attention(reason, report.idle_for)


def test_given_the_idle_check_fails_when_attention_is_built_then_running_servers_are_unchecked_not_fine(world):
    """반례(HEAD): 서버 목록은 읽었는데 방치 판정의 조회만 실패하면, 만료일이 넉넉한 서버는 아무 표시 없이 「이상 없음」으로 보였다."""
    iid = world.fake.add_instance(tags=_tags(expires=world.clock.now().date() + timedelta(days=30)), last_activity_ago=timedelta(hours=99))
    world.cloud.inject("list_inventory", "fail_before", skip=1)                    # 첫 호출(서버 목록)은 통과, 둘째(방치 판정)만 실패
    report = _collect(world.cloud, world)
    assert ("idle_detector", "CloudUnavailable") in report.unchecked
    reason = _entries_by_target(report)[iid].reasons[0]
    assert reason.code is AttentionCode.UNCHECKED and reason.cause is UncheckedCause.READ_FAILED and reason.error == "CloudUnavailable"
    assert "[이상 없음]" not in ops.render_ops_text(report)


def test_given_a_malformed_expiry_tag_when_attention_is_built_then_the_expiry_is_unchecked(world):
    vid = world.fake.add_volume(tags={**_tags(), "expires": "내일"})
    reason = _entries_by_target(_collect(world.cloud, world))[vid].reasons[0]
    assert reason.code is AttentionCode.UNCHECKED and reason.cause is UncheckedCause.BAD_EXPIRY_TAG


def test_given_any_failure_mix_when_attention_is_built_then_nothing_unread_is_left_without_a_reason(world):
    """속성: 주의 목록에 없는 자원은 무해한 표시만 가졌고, 읽지 못한 종류는 모두 주의 목록에 있다."""
    today = world.clock.now().date()
    world.fake.add_instance(tags=_tags(), last_activity_ago=None)
    world.fake.add_instance(tags=_tags(expires=today + timedelta(days=9)), last_activity_ago=timedelta(hours=1))
    world.fake.add_volume(tags={**_tags(), "expires": "??"})
    world.fake.add_volume(tags=_tags())
    world.fake.add_log_group("/aws/lambda/ops-c", tags=_tags(), retention_days=14)
    world.cloud.inject("list_inventory", "fail_before", skip=1)
    report = _collect(_DenyKind(world.cloud, "role"), world)
    listed = _entries_by_target(report)
    for item in report.items:
        assert item.id in listed or set(item.flags) <= HARMLESS_FLAGS, item
    unread_kinds = {kind for kind, _ in report.unchecked if kind in ops.OPS_KINDS}
    assert unread_kinds and unread_kinds <= {e.target for e in report.attention if e.whole_kind}


# ---- 보존 기간 ----
@pytest.mark.parametrize("retention_days,flagged", [(None, True), (14, False)])
def test_given_a_log_group_when_attention_is_built_then_missing_retention_is_reported(world, retention_days, flagged):
    name = world.fake.add_log_group("/aws/lambda/ops-d", tags=_tags(expires=world.clock.now().date() + timedelta(days=30)),
                                    retention_days=retention_days)
    entry = _entries_by_target(_collect(world.cloud, world)).get(name)
    assert (entry is not None and _codes(entry) == [AttentionCode.RETENTION_UNSET]) is flagged


# ---- 순서·결정성 ----
def _seed_one_of_each(world, log_names):
    today = world.clock.now().date()
    for name in log_names:
        world.fake.add_log_group(name, tags=_tags(expires=today + timedelta(days=30)))                            # 보존 기간 미설정
    world.fake.add_instance(tags=_tags(expires=today + timedelta(days=30)), last_activity_ago=None)              # 확인하지 못함
    world.fake.add_instance(tags=_tags(expires=today + timedelta(days=30)), last_activity_ago=timedelta(hours=20))   # 방치 후보
    world.fake.add_volume(tags=_tags(expires=today + timedelta(days=2)))                                          # 만료 임박(2일)
    world.fake.add_volume(tags=_tags(expires=today + timedelta(days=0)))                                          # 만료 임박(0일)
    world.fake.add_volume(tags=_tags(expires=today - timedelta(days=1)))                                          # 만료 지남(1일)
    world.fake.add_volume(tags=_tags(expires=today - timedelta(days=5)))                                          # 만료 지남(5일)


def test_given_one_of_each_reason_when_attention_is_built_then_the_most_urgent_comes_first(world):
    _seed_one_of_each(world, ["/aws/lambda/ops-e"])
    report = _collect(world.cloud, world)
    assert [e.reasons[0].code for e in report.attention] == [
        AttentionCode.EXPIRED, AttentionCode.EXPIRED, AttentionCode.EXPIRING_SOON, AttentionCode.EXPIRING_SOON,
        AttentionCode.IDLE_CANDIDATE, AttentionCode.UNCHECKED, AttentionCode.RETENTION_UNSET]
    assert [e.reasons[0].days_left for e in report.attention[:4]] == [-5, -1, 0, 2]     # 같은 사유 안에서는 더 급한 것이 먼저


def test_given_several_reasons_on_one_resource_when_attention_is_built_then_they_follow_the_same_order(world):
    iid = world.fake.add_instance(tags=_tags(expires=world.clock.now().date() + timedelta(days=1)), last_activity_ago=timedelta(hours=30))
    assert _codes(_entries_by_target(_collect(world.cloud, world))[iid]) == [AttentionCode.EXPIRING_SOON, AttentionCode.IDLE_CANDIDATE]


def test_given_the_same_resources_seeded_in_another_order_when_attention_is_built_then_the_order_is_the_same(world):
    from conftest import World
    other = World()
    names = ["/aws/lambda/ops-z", "/aws/lambda/ops-a", "/aws/lambda/ops-m"]
    _seed_one_of_each(world, names)
    _seed_one_of_each(other, list(reversed(names)))
    targets = [e.target for e in _collect(world.cloud, world).attention if e.reasons[0].code is AttentionCode.RETENTION_UNSET]
    assert targets == sorted(names)
    assert targets == [e.target for e in _collect(other.cloud, other).attention if e.reasons[0].code is AttentionCode.RETENTION_UNSET]


def test_given_the_same_input_when_attention_is_built_twice_then_the_result_is_identical(world):
    _seed_one_of_each(world, ["/aws/lambda/ops-f"])
    assert _collect(world.cloud, world).attention == _collect(world.cloud, world).attention


def test_given_attention_entries_when_counted_then_the_total_and_each_reason_are_reported(world):
    _seed_one_of_each(world, ["/aws/lambda/ops-g"])
    counts = _collect(world.cloud, world).attention_counts()
    assert counts == {"total": 7, "expired": 2, "expiring_soon": 2, "idle_candidate": 1, "unchecked": 1, "retention_unset": 1}


# ---- 문구 ----
def test_given_every_reason_when_described_then_the_wording_has_no_cost_or_alert_language(world):
    _seed_one_of_each(world, ["/aws/lambda/ops-h"])
    report = _collect(_DenyKind(world.cloud, "role"), world)
    texts = [ops.ATTENTION_KO[r.code] + ops.describe_attention(r, report.idle_for) for e in report.attention for r in e.reasons]
    assert set(ops.ATTENTION_KO) == set(AttentionCode)
    assert not [t for t in texts if any(w in t for w in ("비용", "절감", "알림", "Discord"))]
