"""추가 자원 확인 흐름(D-101 ②, A-2 4/4): CPC가 만든 기록이 없는 자원은 태그를 다시 읽어 근거와 함께 보여 주고, **자원마다 소유자가 정리 후보·보존을 확인하기 전에는 아무것도 지우지 않는다.**

확인한 뒤에도 삭제 조건(승인·게이트·D-099·D-100)은 그대로 거친다 — 확인은 후보로 올리는 문턱일 뿐 삭제 승인이 아니다.
"""
import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.extra_resources import (CHOICES, EXTRA_CHANGED, EXTRA_CONFIRMED, EXTRA_KEPT, EXTRA_UNCONFIRMED, EXTRA_UNREADABLE, ExtraDecisions,
                                          ExtraResourceProposer, find_extra)
from server_guard.pipeline import Pipeline, ScriptedChannel
from server_guard.port import CloudTimeout

from conftest import World

OWNER_TAGS = {"env": "test", "owner": "kim", "purpose": "scratch"}


def group(w, name, tags=None, **kw):
    return w.fake.add_log_group(name, tags=dict(OWNER_TAGS) if tags is None else tags, **kw)


def world_with_extras():
    w = World()
    a, b = group(w, "/x/a"), group(w, "/x/b")
    return w, a, b


def proposals(w, decisions):
    return {i.resource_id: i for i in ExtraResourceProposer(decisions).propose(w.cloud, w.clock.now(), set())}


def decisions(w=None, approvers=frozenset({"owner"})):
    audit = AuditLog((w or World()).clock.now)
    return ExtraDecisions(audit=audit, approvers=approvers), audit


def run_pipeline(w, dec, approve):
    audit = AuditLog(w.clock.now)
    channel = ScriptedChannel(w.clock, {r: (1, "approve", "owner") for r in approve})
    return {r.resource_id: (r.action, r.outcome) for r in
            Pipeline(cloud=w.cloud, clock=w.clock, channel=channel, audit=audit, verifier=BackupVerifier(w.cloud, w.clock.now),
                     proposer=ExtraResourceProposer(dec)).run()}


def extra(w, rid):
    return next(e for e in find_extra(w.cloud) if e.resource_id == rid)


# ── 확인 전에는 아무것도 지우지 않는다 ──

def test_unconfirmed_extra_resources_are_only_asked_about_never_proposed_for_deletion():
    w, a, b = world_with_extras()
    dec, _ = decisions(w)
    got = proposals(w, dec)
    assert {(i.label, i.action, i.reason) for i in got.values()} == {("ask_owner", "none", EXTRA_UNCONFIRMED)}, got
    assert set(got) == {a, b}


def test_a_pipeline_run_with_the_channel_approving_everything_still_deletes_nothing_before_confirmation():
    """승인 채널이 모두 승인해도, 확인되지 않은 자원은 삭제 후보가 아니라 질문 항목이라 실행되지 않는다."""
    w, a, b = world_with_extras()
    dec, _ = decisions(w)
    out = run_pipeline(w, dec, [a, b])
    assert all(action == "none" or outcome != "EXECUTED" for action, outcome in out.values()), out
    assert {r.id for r in w.fake.list_inventory(["log_group"])} == {a, b}


def test_the_evidence_shows_the_tags_that_were_read_split_into_recognized_and_unrecognized():
    w = World()
    rid = group(w, "/x/a", tags={**OWNER_TAGS, "team-note": "temp"})
    e = extra(w, rid)
    assert dict(e.recognized) == {"env": "test", "owner": "kim"} and e.unrecognized == ("purpose", "team-note")
    item = proposals(w, decisions(w)[0])[rid]
    assert ("tags.owner", "kim") in item.evidence and ("unrecognized_tags", "purpose,team-note") in item.evidence


# ── 범위: CPC가 만든 자원·범위 밖·보존 표시는 이 흐름의 대상이 아니다 ──

def test_resources_cpc_created_out_of_scope_or_marked_keep_are_not_extra():
    w = World()
    mine = group(w, "/x/mine", tags={"env": "test", "created-by": "agent", "provision-id": "plan-1"})
    keep = group(w, "/x/keep", tags={"env": "test", "keep": "true"})
    other_env = group(w, "/x/prod", tags={"env": "prod"})
    untagged = group(w, "/x/none", tags={})
    extra_one = group(w, "/x/extra")
    assert [e.resource_id for e in find_extra(w.cloud)] == [extra_one]
    assert {mine, keep, other_env, untagged}.isdisjoint(proposals(w, decisions(w)[0]))


def test_the_scope_is_judged_on_the_re_read_tags_not_on_the_listing(monkeypatch):
    """목록이 낡은 태그(보존 표시 전)를 돌려줘도, 개별 조회로 다시 읽은 태그가 보존이면 대상이 아니다 — 다시 읽기가 실제로 판정에 쓰인다."""
    w = World()
    a = group(w, "/x/a")
    stale = w.fake.list_inventory()
    w.fake._resources[a].tags["keep"] = "true"
    monkeypatch.setattr(w.fake, "list_inventory", lambda kinds=None: stale)
    assert find_extra(w.cloud) == []


# ── 소유자 확인: 자원마다·사람만·기록과 함께 ──

def test_confirming_cleanup_for_one_resource_proposes_only_that_one_for_deletion():
    w, a, b = world_with_extras()
    dec, audit = decisions(w)
    dec.confirm(extra(w, a), "cleanup", "owner")
    got = proposals(w, dec)
    assert (got[a].label, got[a].action, got[a].reason) == ("cleanup", "delete", EXTRA_CONFIRMED)
    assert ("confirmed_by", "owner") in got[a].evidence
    assert (got[b].label, got[b].reason) == ("ask_owner", EXTRA_UNCONFIRMED)                     # 다른 자원에는 번지지 않는다


def test_a_confirmed_cleanup_goes_through_the_normal_approval_and_is_deleted_only_when_approved():
    w, a, b = world_with_extras()
    dec, _ = decisions(w)
    dec.confirm(extra(w, a), "cleanup", "owner")
    assert run_pipeline(w, dec, [])[a][1] != "EXECUTED"                                          # 확인만으로는 삭제되지 않는다 — 승인이 따로 필요하다
    assert {r.id for r in w.fake.list_inventory(["log_group"])} == {a, b}
    assert run_pipeline(w, dec, [a, b])[a] == ("delete", "EXECUTED")
    assert {r.id for r in w.fake.list_inventory(["log_group"])} == {b}


def test_confirming_keep_keeps_the_resource_and_never_proposes_deletion():
    w, a, b = world_with_extras()
    dec, _ = decisions(w)
    dec.confirm(extra(w, a), "keep", "owner")
    assert (proposals(w, dec)[a].label, proposals(w, dec)[a].reason) == ("keep", EXTRA_KEPT)
    run_pipeline(w, dec, [a, b])
    assert a in {r.id for r in w.fake.list_inventory(["log_group"])}


@pytest.mark.parametrize("choice, who", [("delete", "owner"), ("", "owner"), ("cleanup", ""), ("cleanup", "stranger"), ("cleanup", "Owner")])
def test_an_invalid_choice_or_a_non_approver_records_nothing(choice, who):
    w, a, _ = world_with_extras()
    dec, audit = decisions(w)
    with pytest.raises(ValueError):
        dec.confirm(extra(w, a), choice, who)
    assert dec.get(a) is None and audit.entries == []
    assert proposals(w, dec)[a].reason == EXTRA_UNCONFIRMED


def test_a_confirmation_is_recorded_in_the_audit_log_with_who_what_and_the_tags_it_was_based_on():
    w, a, _ = world_with_extras()
    dec, audit = decisions(w)
    e = extra(w, a)
    dec.confirm(e, "keep", "owner")
    [entry] = audit.entries
    assert (entry["event"], entry["resource_id"], entry["actor"], entry["code"]) == ("extra_resource_decision", a, "owner", "keep")
    assert entry["details"]["digest"] == e.digest and entry["details"]["tags"]["owner"] == "kim"


# ── 확인 뒤 상태가 바뀌면 다시 묻는다 ──

@pytest.mark.parametrize("change", [{"owner": "park"}, {"purpose": None}, {"team-note": "x"}])
def test_a_tag_change_after_confirmation_invalidates_it_and_asks_again(change):
    w = World()
    a = group(w, "/x/a")
    dec, _ = decisions(w)
    dec.confirm(extra(w, a), "cleanup", "owner")
    for k, v in change.items():
        if v is None:
            w.fake._resources[a].tags.pop(k)
        else:
            w.fake._resources[a].tags[k] = v
    got = proposals(w, dec)[a]
    assert (got.label, got.action, got.reason) == ("ask_owner", "none", EXTRA_CHANGED)


@pytest.mark.parametrize("change", [{"keep": "true"}, {"env": "prod"}])
def test_a_change_that_takes_the_resource_out_of_scope_after_confirmation_removes_it_from_the_proposals(change):
    w = World()
    a = group(w, "/x/a")
    dec, _ = decisions(w)
    dec.confirm(extra(w, a), "cleanup", "owner")
    w.fake._resources[a].tags.update(change)
    assert a not in proposals(w, dec)
    assert run_pipeline(w, dec, [a]) == {}                                                       # 승인 채널이 승인해도 후보가 아니다


def test_a_confirmed_keep_is_also_invalidated_by_a_tag_change():
    w = World()
    a = group(w, "/x/a")
    dec, _ = decisions(w)
    dec.confirm(extra(w, a), "keep", "owner")
    w.fake._resources[a].tags["owner"] = "park"
    assert proposals(w, dec)[a].reason == EXTRA_CHANGED


def test_the_digest_covers_the_kind_and_every_tag_not_just_the_recognized_ones():
    w = World()
    a = group(w, "/x/a")
    d1 = extra(w, a).digest
    w.fake._resources[a].tags["team-note"] = "x"
    assert extra(w, a).digest != d1


# ── 읽지 못하면 조용히 빼지 않는다 ──

def test_a_resource_whose_tags_cannot_be_re_read_is_asked_about_not_silently_dropped(monkeypatch):
    w, a, b = world_with_extras()
    dec, _ = decisions(w)
    dec.confirm(extra(w, a), "cleanup", "owner")
    real = w.fake.get

    def flaky(rid, *args, **kw):
        if rid == a:
            raise CloudTimeout(rid)
        return real(rid, *args, **kw)
    monkeypatch.setattr(w.fake, "get", flaky)
    got = proposals(w, dec)
    assert (got[a].label, got[a].action, got[a].reason) == ("ask_owner", "none", EXTRA_UNREADABLE)   # 확인해 둔 자원이라도 읽지 못한 동안은 삭제로 올리지 않는다
    assert got[b].reason == EXTRA_UNCONFIRMED


# ── 종류별 ──

def test_a_confirmed_running_server_is_asked_again_not_stopped_and_a_stopped_one_is_proposed_for_deletion():
    w = World()
    running, _ = w.instance_with_volume(tags=dict(OWNER_TAGS), stopped_ago=None)
    stopped, _ = w.instance_with_volume(tags=dict(OWNER_TAGS))
    dec, _ = decisions(w)
    for rid in (running, stopped):
        dec.confirm(extra(w, rid), "cleanup", "owner")
    got = proposals(w, dec)
    assert (got[running].label, got[running].action, got[running].reason) == ("ask_owner", "none", "extra_server_running")   # 실행 중이면 자동으로 멈추지 않는다
    assert (got[stopped].label, got[stopped].action) == ("cleanup", "delete")


def test_a_confirmed_function_is_still_asked_manually_because_the_gate_does_not_cover_it():
    w = World()
    fn = w.fake.add_function("fn-a", tags=dict(OWNER_TAGS))
    dec, _ = decisions(w)
    dec.confirm(extra(w, fn), "cleanup", "owner")
    got = proposals(w, dec)[fn]
    assert (got.label, got.action) == ("ask_owner", "none")                                      # 게이트가 아직 다루지 않는 종류는 확인해도 사람에게 묻는다


def test_choices_are_exactly_cleanup_and_keep():
    assert CHOICES == ("cleanup", "keep")
