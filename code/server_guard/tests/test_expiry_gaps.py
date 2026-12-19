"""만료 제안(`provision_expiry.py`)의 빠진 분기를 고정한다 — 변조 시험(`docs/06_qa-release/변조-시험-현황-20261219.md`)에서 기존 시험이 잡지 못한 변조를 잡는다.

기존 `test_expiry_flow.py`는 화면 흐름(`CleanupBackend`) 위에서 「만료된 볼륨은 삭제, 실행 중 서버는 중지」와 합치기(R-1~R-4)를 본다. 이 파일은 그 아래의 규칙을 직접 부른다.
불변 조건:
1. 삭제를 제안하는 것은 범위(`env=test`) 안, `keep`이 없고, 기한이 **지난**(당일 제외) 자원뿐이다. 읽을 수 없는 날짜는 만료가 아니다.
2. 서버는 멈춰 있을 때만 삭제를 제안하고, 실행 중이면 중지, 그 밖의 상태·읽기 실패는 묻는다. 지우지 않는 서버에 붙은 볼륨은 묻는다.
3. 합칠 때 알 수 없는 동작은 가장 파괴적인 것으로 보고, 종류가 다르면 ID가 같아도 다른 자원이다.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.clock import SimClock
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import Item
from server_guard.port import CloudUnavailable
from server_guard.provision_expiry import ExpiryProposer, RuleAndExpiryProposer, find_expired

from conftest import MANIFEST

D = timedelta
MADE = {"env": "test", "created-by": "agent"}
YESTERDAY, TODAY, TOMORROW = "2026-11-23", "2026-11-24", "2026-11-25"      # SimClock의 시작일은 2026-11-24 09:00 UTC


def fake():
    clock = SimClock()
    return FakeCloud(clock), clock


class Reads:
    """FakeCloud를 감싸 ID별 `get` 실패·서버 상태를 시험이 바꾼다(모의 클라우드의 서버 상태는 running·stopped뿐이다)."""

    def __init__(self, inner, *, get_error=(), state=None):
        self.inner, self.get_error, self.state = inner, set(get_error), dict(state or {})

    def list_inventory(self, kinds=None):
        return self.inner.list_inventory(kinds)

    def get(self, rid, kind=None):
        if rid in self.get_error:
            raise CloudUnavailable("읽지 못함")
        res = self.inner.get(rid, kind)
        if rid in self.state:
            res.state = self.state[rid]
        return res


def propose(cloud, clock):
    return {i.resource_id: i for i in ExpiryProposer().propose(cloud, clock.now(), set())}


# ---- 1. 무엇이 만료인가 -----------------------------------------------------------------------------------------------
def test_an_expired_resource_outside_the_scope_is_not_expired():
    f, c = fake()
    f.add_volume(tags={"env": "prod", "expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)
    f.add_volume(tags={"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)                     # env 표시가 없다
    assert find_expired(f, c.now()) == []


def test_the_scope_is_the_argument_not_a_fixed_pair():
    f, c = fake()
    vid = f.add_volume(tags={"env": "dev", "expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)
    f.add_volume(tags={"env": "test", "expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)
    assert [x.resource_id for x in find_expired(f, c.now(), ("env", "dev"))] == [vid]


def test_the_expiry_day_itself_is_not_yet_expired_and_the_next_day_is():
    """「사용 기한(expires 태그, 그날까지 포함)」 — 기한 당일에는 아직 만료가 아니고 하루 지나면 만료다."""
    f, c = fake()
    f.add_volume(tags=MADE | {"expires": TODAY}, age=D(days=1), data_manifest=MANIFEST)
    yesterday = f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)
    assert [x.resource_id for x in find_expired(f, c.now())] == [yesterday]
    c.advance(D(days=1))                                                                                  # 이제 2026-11-25 — 기한이 11-24인 볼륨도 지났다
    assert len(find_expired(f, c.now())) == 2


@pytest.mark.parametrize("raw", ["2026-11-23junk", "2026-11-23T10:00", "11/23/2026", " 2026-11-23", "yesterday"])
def test_an_expires_value_that_is_not_exactly_a_date_is_not_expired(raw):
    f, c = fake()
    f.add_volume(tags=MADE | {"expires": raw}, age=D(days=1), data_manifest=MANIFEST)
    assert find_expired(f, c.now()) == []


# ---- 2. 서버와 볼륨 ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("state", ["pending", "stopping", "shutting-down", "terminated", "unknown"])
def test_a_server_that_is_neither_stopped_nor_running_is_asked_about_not_deleted(state):
    f, c = fake()
    sid = f.add_instance(tags=MADE | {"expires": YESTERDAY}, last_activity_ago=D(days=3))
    it = propose(Reads(f, state={sid: state}), c)[sid]
    assert (it.label, it.action, it.reason) == ("ask_owner", "none", "expired_server_state_unsettled")


def _server_with_volume(f, *, state_stopped):
    vol = f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)
    srv = f.add_instance(tags=MADE | {"expires": YESTERDAY}, volume_ids=[vol], last_activity_ago=D(days=3), stopped_ago=D(days=2) if state_stopped else None)
    return srv, vol


def test_a_volume_on_a_server_that_is_only_stopped_is_asked_about_not_deleted():
    f, c = fake()
    srv, vol = _server_with_volume(f, state_stopped=False)                                                # 실행 중 서버 → 중지만 제안한다
    items = propose(f, c)
    assert items[srv].action == "stop"
    assert (items[vol].label, items[vol].action, items[vol].reason) == ("ask_owner", "none", "expired_volume_attached")


def test_a_volume_on_a_server_that_is_only_asked_about_is_asked_about_too():
    f, c = fake()
    srv, vol = _server_with_volume(f, state_stopped=False)
    items = propose(Reads(f, state={srv: "stopping"}), c)                                                 # 서버는 묻기만 한다(삭제도 중지도 아님)
    assert items[srv].label == "ask_owner"
    assert (items[vol].label, items[vol].action, items[vol].reason) == ("ask_owner", "none", "expired_volume_attached")


def test_a_volume_on_a_server_that_is_deleted_in_the_same_run_is_proposed_for_deletion():
    f, c = fake()
    srv, vol = _server_with_volume(f, state_stopped=True)
    items = propose(f, c)
    assert items[srv].action == "delete" and (items[vol].label, items[vol].action) == ("cleanup", "delete")


@pytest.mark.xfail(strict=True, reason="D-101 ④ 볼륨 조건(붙어 있지 않을 때만 삭제)이 제안자·게이트에 아직 구현되지 않았다 — 지금은 클라우드의 ResourceInUse(executor.py)가 마지막에야 막는다")
def test_a_volume_on_a_server_that_is_not_expired_is_not_proposed_for_deletion():
    """원하는 동작(D-101 ④: 볼륨은 붙어 있지 않을 때만 삭제 조건을 통과한다): 만료되지 않은 서버에 붙은 볼륨은 삭제 후보로 올리지 않고 묻는다.
    현재 동작은 `cleanup/delete`다 — 제안자(`_held_by_a_kept_server`)는 **이번 실행에서 지우지 않는 만료 서버**만 보고 `attached_to` 자체는 보지 않으며,
    삭제 게이트의 볼륨 분기(`gate.py` `isinstance(res, Volume)`)도 붙음 여부를 보지 않는다. 그래서 백업·복원 검사·승인을 거친 뒤 삭제 호출에서야 `ResourceInUse`로 막힌다.
    구현되면 이 시험이 통과해 strict xfail이 실패한다 — 그때 `xfail` 표시를 지운다."""
    f, c = fake()
    vol = f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)
    f.add_instance(tags=MADE | {"expires": TOMORROW}, volume_ids=[vol], last_activity_ago=D(days=3))
    it = propose(f, c)[vol]
    assert (it.label, it.action) == ("ask_owner", "none")


def test_a_volume_that_cannot_be_read_is_left_to_the_pipeline_and_the_gate():
    """읽지 못하면 「붙어 있지 않다」로 둔다(`_held_by_a_kept_server` 문서) — 이 규칙이 삭제를 제안해도 승인·게이트가 다시 막는다."""
    f, c = fake()
    srv, vol = _server_with_volume(f, state_stopped=False)
    it = propose(Reads(f, get_error={vol}), c)[vol]
    assert (it.label, it.action) == ("cleanup", "delete")


# ---- 3. 합치기 ---------------------------------------------------------------------------------------------------------
class Fixed:
    def __init__(self, items, idle_for=None):
        self.items, self.idle_for = items, idle_for

    def propose(self, cloud, now, active):
        return list(self.items)


def _merge(rules, expiry):
    return {(i.kind, i.resource_id): i for i in RuleAndExpiryProposer(Fixed(rules), Fixed(expiry)).propose(None, None, set())}


def test_an_unknown_action_counts_as_the_most_destructive_when_merging():
    rules = [Item("v-1", "volume", "cleanup", "wipe", "idle", ())]                                        # 알 수 없는 동작
    expiry = [Item("v-1", "volume", "cleanup", "delete", "expired", ())]
    assert _merge(rules, expiry)[("volume", "v-1")].action == "delete"                                    # 알 수 없는 것이 이기지 못한다
    assert _merge(expiry, rules)[("volume", "v-1")].action == "delete"


def test_the_destruction_order_is_none_below_stop_below_delete():
    for less, more in [("none", "stop"), ("none", "delete"), ("stop", "delete"), ("start", "stop")]:
        a, b = Item("v", "volume", "cleanup", less, "r", ()), Item("v", "volume", "cleanup", more, "e", ())
        assert _merge([b], [a])[("volume", "v")].action == less
        assert _merge([a], [b])[("volume", "v")].action == less


def test_a_later_proposal_does_not_replace_a_less_destructive_earlier_one():
    rules = [Item("v-1", "volume", "ask_owner", "none", "orphan", ())]
    expiry = [Item("v-1", "volume", "cleanup", "delete", "expired", ())]
    assert _merge(rules, expiry)[("volume", "v-1")].label == "ask_owner"


def test_the_same_id_of_a_different_kind_is_a_different_resource_when_merging():
    rules = [Item("same", "volume", "ask_owner", "none", "orphan", ())]
    expiry = [Item("same", "role", "cleanup", "delete", "expired", ())]
    merged = _merge(rules, expiry)
    assert set(merged) == {("volume", "same"), ("role", "same")} and merged[("role", "same")].action == "delete"
