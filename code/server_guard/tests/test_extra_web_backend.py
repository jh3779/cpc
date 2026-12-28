"""추가 자원 확인을 웹 정리 세션에 연결한 것(`CleanupBackend(extras=True)`) 시험 — 기능명세서(#330) 5절·7절.

불변 조건:
1. **CPC가 만든 표시가 없는 자원은 소유자가 자원마다 「정리」를 확인하기 전에는 삭제·중지 후보가 아니다**(규칙 제안자가 이 자원을 후보로 올려도 세션 목록에서 빠진다).
2. 확인은 화면에 보여 준 지문과 지금 지문이 같을 때만 저장된다(그 사이 태그가 바뀌면 409).
3. 확인 뒤 태그가 바뀌면 다시 묻는다. 승인 뒤 삭제 전에 바뀌어도 게이트가 거부한다.
4. 풀어야 할 추가 자원(미확인·변경됨·읽지 못함)이 있으면 백업을 만들지 않는다. 목록이 바뀌면 백업 상태를 처음으로 되돌린다.
5. 실행 중인 서버를 「정리」로 골라도 자동으로 멈추지 않는다.

실제 AWS를 부르지 않는다(`FakeCloud`)."""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.clock import SimClock
from server_guard.demo import MANIFEST
from server_guard.extra_resources import EXTRA_KIND_UNREADABLE, EXTRA_UNREADABLE
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import Item
from server_guard.port import AccessDenied, NotFound
from server_guard.web_backend import CleanupBackend, WebActionError
from server_guard.wrappers import Policy, PolicyEnforcedCloud

D = timedelta
CPC_TAGS = {"env": "test", "created-by": "agent", "provision-id": "plan-1"}
HUMAN_TAGS = {"env": "test", "owner": "kim"}


class DenyKinds:
    """지정한 종류를 읽을 때만 접근 거부를 내는 클라우드 덮개(나머지는 그대로 넘긴다)."""

    def __init__(self, inner, kinds):
        self._inner, self._kinds = inner, set(kinds)

    def list_inventory(self, kinds=None):
        if kinds is not None and self._kinds & set(kinds):
            raise AccessDenied("denied")
        return self._inner.list_inventory(kinds) if kinds is not None else self._inner.list_inventory()

    def __getattr__(self, name):
        return getattr(self._inner, name)


def make(*, human_volume=True, cpc_volume=True, human_server=False, deny=()):
    box: dict = {}

    def world_for(pid):
        if pid in box:
            return box[pid]
        clock = SimClock()
        fake = FakeCloud(clock)
        fake.add_recycle_rule()
        if cpc_volume:
            box["cpc_volume"] = fake.add_volume(tags=dict(CPC_TAGS), age=D(days=12), data_manifest=MANIFEST)
        if human_volume:
            box["human_volume"] = fake.add_volume(tags=dict(HUMAN_TAGS), age=D(days=15), data_manifest=MANIFEST)
        if human_server:
            box["human_server"] = fake.add_instance(tags=dict(HUMAN_TAGS), last_activity_ago=D(days=3))
        cloud = PolicyEnforcedCloud(fake, Policy.sandbox())
        box[pid] = (DenyKinds(cloud, deny) if deny else cloud, clock)
        box["fake"] = fake
        return box[pid]

    return CleanupBackend(world_for, extras=True), box


def row(status, rid):
    return next(r for r in status.rows if r.resource_id == rid)


def delete_ids(cb, plan="p"):
    return {it.resource_id for it in cb.deletes(cb.session(plan))}


# ── 1. 확인하기 전에는 후보가 아니다 ──
def test_an_unconfirmed_extra_is_not_a_delete_candidate_but_a_cpc_made_resource_is():
    cb, box = make()
    cb.session("p")
    assert box["cpc_volume"] in delete_ids(cb)
    assert box["human_volume"] not in delete_ids(cb)
    st = cb.extra_status("p")
    assert row(st, box["human_volume"]).status == "unconfirmed" and row(st, box["human_volume"]).decision is None


def test_without_the_extras_flow_the_rule_proposer_would_have_proposed_it_so_the_filter_is_what_protects():
    """대조군: 연결하지 않은 세션은 같은 자원을 삭제 후보로 올린다 — 시험이 필터를 실제로 검사한다는 증거."""
    cb, box = make()
    plain = CleanupBackend(lambda pid: cb._world_for(pid))
    plain.session("q")
    assert box["human_volume"] in {it.resource_id for it in plain.deletes(plain.session("q"))}


def test_a_kept_extra_stays_out_of_the_candidates():
    cb, box = make()
    cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "keep", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    assert box["human_volume"] not in delete_ids(cb)
    assert row(cb.extra_status("p"), box["human_volume"]).status == "kept"


# ── 2. 지문이 맞아야 확인이 저장된다 ──
def test_a_confirmation_with_a_stale_digest_is_refused_and_records_nothing():
    cb, box = make()
    s = cb.session("p")
    digest = row(cb.extra_status("p"), box["human_volume"]).digest
    box["fake"].set_tag(box["human_volume"], "owner", "lee")
    with pytest.raises(WebActionError) as e:
        cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", digest, "owner")
    assert e.value.status == 409
    assert box["human_volume"] not in delete_ids(cb)
    assert [x for x in s.pipeline.audit.entries if x["event"] == "extra_resource_decision"] == []


def test_a_bad_choice_is_a_400_and_a_vanished_resource_is_a_404():
    cb, box = make()
    cb.session("p")
    digest = row(cb.extra_status("p"), box["human_volume"]).digest
    with pytest.raises(WebActionError) as e:
        cb.confirm_extra("p", box["human_volume"], "volume", "delete", digest, "owner")
    assert e.value.status == 400
    with pytest.raises(WebActionError) as e2:
        cb.confirm_extra("p", "vol-nope", "volume", "cleanup", digest, "owner")
    assert e2.value.status == 404


def test_the_confirmation_is_written_to_the_audit_log_with_the_approver():
    cb, box = make()
    s = cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    ev = [x for x in s.pipeline.audit.entries if x["event"] == "extra_resource_decision"]
    assert len(ev) == 1 and ev[0]["actor"] == "owner" and ev[0]["resource_id"] == box["human_volume"]


# ── 3. 정리 확인 → 같은 흐름(백업 → 승인 → 게이트)으로 삭제 ──
def test_a_confirmed_cleanup_joins_the_delete_list_and_goes_through_backup_approval_and_the_gate():
    cb, box = make(cpc_volume=False)
    cb.session("p")
    st = cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    assert row(st, box["human_volume"]).status == "confirmed" and row(st, box["human_volume"]).decision == "cleanup"
    assert box["human_volume"] in delete_ids(cb)
    cb.backup("p")
    s = cb.session("p")
    assert s.backup == "done"
    cb.submit("p", "approve", True, "initial")
    assert s.results[box["human_volume"]].outcome == "EXECUTED"
    with pytest.raises(NotFound):
        cb.session("p").cloud.get(box["human_volume"], "volume")


def test_a_tag_change_after_the_confirmation_asks_again_and_removes_it_from_the_candidates():
    cb, box = make(cpc_volume=False)
    cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    assert box["human_volume"] in delete_ids(cb)
    box["fake"].set_tag(box["human_volume"], "owner", "lee")
    st = cb.extra_status("p")
    assert row(st, box["human_volume"]).status == "changed" and row(st, box["human_volume"]).decision is None
    assert box["human_volume"] not in delete_ids(cb)


def test_a_tag_change_before_the_approval_makes_the_proposer_ask_the_owner_again_and_the_resource_stays():
    """승인을 누르기 **전에** 바뀐 태그는 제안자가 잡는다(게이트가 아니다 — 게이트까지 가지 않는다). 거부한 쪽과 사유 코드를 고정한다."""
    cb, box = make(cpc_volume=False)
    cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    cb.backup("p")
    s = cb.session("p")
    box["fake"].set_tag(box["human_volume"], "owner", "lee")           # 승인을 누르기 전에 바뀜
    cb.submit("p", "approve", True, "initial")
    r = s.results[box["human_volume"]]
    assert (r.outcome, r.code) == ("ASKED_OWNER", "extra_resource_changed_since_confirmation")
    assert cb.session("p").cloud.get(box["human_volume"], "volume")


@pytest.mark.parametrize("whole_kind", [True, False])
def test_a_confirmed_extra_that_cannot_be_read_stops_the_approval(monkeypatch, whole_kind):
    """확인한 추가 자원을 승인 직전에 읽지 못했다 — 사라진 것으로 보고 목록에서 빼지 않고, 승인하지도 않는다."""
    cb, box = make(cpc_volume=False)
    s = cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    cb.backup("p")
    before, propose = list(s.items), s.pipeline.proposer.propose
    unread = (("unchecked:volume", EXTRA_KIND_UNREADABLE) if whole_kind else (box["human_volume"], EXTRA_UNREADABLE))

    def unreadable(*args):
        return [it for it in propose(*args) if it.resource_id != box["human_volume"]] + [Item(unread[0], "volume", "ask_owner", "none", unread[1])]
    monkeypatch.setattr(s.pipeline.proposer, "propose", unreadable)
    with pytest.raises(WebActionError) as refused:
        cb.submit("p", "approve", True, "initial")
    assert refused.value.status == 503 and s.approval == "pending" and s.items == before


def test_a_tag_change_while_the_approval_is_pending_is_refused_by_the_gate_and_the_resource_stays():
    """제안자를 지난 **뒤**(승인 요청을 받아 사람이 답하는 동안) 바뀐 태그는 최종 게이트가 거부한다(`tags_changed_after_approval`, 명세 7절 5번)."""
    cb, box = make(cpc_volume=False)
    cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    cb.backup("p")
    s = cb.session("p")
    ask = s.channel.ask

    def ask_then_change(req):
        ask(req)
        box["fake"].set_tag(box["human_volume"], "owner", "lee")       # 승인 요청이 나간 뒤에 바뀜
    s.channel.ask = ask_then_change
    cb.submit("p", "approve", True, "initial")
    r = s.results[box["human_volume"]]
    assert (r.outcome, r.code) == ("DENIED", "tags_changed_after_approval")
    assert cb.session("p").cloud.get(box["human_volume"], "volume")
    gate = [e for e in s.pipeline.audit.entries if e["event"] == "gate_decision" and e["resource_id"] == box["human_volume"]]
    assert [e["code"] for e in gate] == ["tags_changed_after_approval"]            # 거부한 곳이 게이트다(제안자가 아니다)
    assert not any(e["event"] == "executed" and e["code"] == "ok" for e in s.pipeline.audit.entries)    # 삭제는 실행되지 않았다(백업 단계의 executed는 backup_* 코드)


def test_changing_the_candidate_list_resets_a_finished_backup():
    cb, box = make()                                                       # CPC 볼륨이 이미 후보 → 백업을 먼저 끝낸다
    cb.session("p")
    st = cb.extra_status("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "keep", row(st, box["human_volume"]).digest, "owner")
    cb.backup("p")
    assert cb.session("p").backup == "done"
    st = cb.extra_status("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(st, box["human_volume"]).digest, "owner")      # 후보가 늘었다
    assert cb.session("p").backup == "idle"


# ── 4. 풀지 않은 추가 자원이 있으면 백업을 막는다 ──
def test_backup_is_refused_while_an_extra_is_unconfirmed_and_allowed_after_it_is_resolved():
    cb, box = make()
    cb.session("p")
    assert cb.extra_status("p").backup_blocked is True
    with pytest.raises(WebActionError) as e:
        cb.backup("p")
    assert e.value.status == 409 and cb.session("p").backup == "idle"
    cb.confirm_extra("p", box["human_volume"], "volume", "keep", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    assert cb.extra_status("p").backup_blocked is False
    cb.backup("p")
    assert cb.session("p").backup == "done"


def test_backup_is_refused_when_a_kind_could_not_be_read_even_if_no_extra_is_listed():
    cb, _ = make(human_volume=False, deny=("db_instance",))
    cb.session("p")
    st = cb.extra_status("p")
    assert st.unreadable_kinds == ["db_instance"] and st.backup_blocked is True
    with pytest.raises(WebActionError) as e:
        cb.backup("p")
    assert e.value.status == 409


def test_no_extras_means_an_empty_list_and_a_free_backup():
    cb, _ = make(human_volume=False)
    cb.session("p")
    st = cb.extra_status("p")
    assert st.rows == [] and st.unreadable_kinds == [] and st.backup_blocked is False
    cb.backup("p")
    assert cb.session("p").backup == "done"


# ── 5. 실행 중인 서버 ──
def test_a_running_server_chosen_for_cleanup_is_not_stopped_and_does_not_block_the_backup():
    cb, box = make(human_volume=False, human_server=True)
    cb.session("p")
    sid = box["human_server"]
    cb.confirm_extra("p", sid, "instance", "cleanup", row(cb.extra_status("p"), sid).digest, "owner")
    st = cb.extra_status("p")
    assert row(st, sid).status == "server_running" and st.backup_blocked is False
    assert sid not in delete_ids(cb)
    assert not [it for it in cb.stops(cb.session("p")) if it.resource_id == sid]
    cb.backup("p")
    cb.submit("p", "approve", True, "initial")
    assert cb.session("p").cloud.get(sid).state == "running"


# ── 6. 승인·실행 중에는 확인을 바꾸지 못한다 ──
def test_a_confirmation_after_the_approval_is_refused():
    cb, box = make(cpc_volume=False)
    cb.session("p")
    cb.confirm_extra("p", box["human_volume"], "volume", "keep", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    cb.backup("p")
    cb.submit("p", "approve", True, "initial")
    with pytest.raises(WebActionError) as e:
        cb.confirm_extra("p", box["human_volume"], "volume", "cleanup", row(cb.extra_status("p"), box["human_volume"]).digest, "owner")
    assert e.value.status == 409


# ── 7. 구성 ──
def test_extras_and_a_permission_filter_cannot_be_combined():
    with pytest.raises(ValueError):
        CleanupBackend(lambda pid: None, extras=True, allow=lambda it, r: True)


def test_a_backend_without_extras_refuses_the_extra_calls():
    plain = CleanupBackend(lambda pid: (FakeCloud(SimClock()), SimClock()))
    with pytest.raises(WebActionError) as e:
        plain.extra_status("p")
    assert e.value.status == 409
