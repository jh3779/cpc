"""LLM 삭제 제안의 결정적 교차 확인 — 중지 쪽(보안-2, `test_stop_path_security`)과 대칭.

근거 대조(`check_evidence`)는 어긋남 0·일치 1 이상이면 통과라, LLM이 `state=available`처럼 누구에게나 맞는 사실 하나만
인용해도 통과한다. 삭제는 되돌릴 수 없으므로 **규칙 제안자가 쓰는 것과 같은 결정적 판단(`find_leftovers`)이 같은 자원을 삭제 대상으로
볼 때만** 사람에게 묻는다. 아니면 `delete_not_corroborated`로 보류하고, 승인 요청도 백업도 만들지 않는다.
탐지기 조회가 실패하면 통과로 보지 않고 보류한다(fail-closed).
"""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.clock import SimClock
from server_guard.demo import MANIFEST, build_world
from server_guard.detectors import check_evidence
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import Item, Pipeline, RuleProposer, ScriptedChannel
from server_guard.wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud


class _Fixed:
    def __init__(self, items):
        self.items = items

    def propose(self, cloud, now, active):
        return self.items


def _world():
    clock = SimClock()
    fake = FakeCloud(clock)
    fake.add_recycle_rule()                                          # 시험 준비: 볼륨 삭제는 Recycle Bin 보관 규칙이 있어야 한다(D-099 ⑤)
    cloud = FaultInjectingCloud(PolicyEnforcedCloud(fake, Policy.sandbox()))
    return clock, fake, cloud


def _run(clock, cloud, items, script, active_functions=frozenset()):
    chan = ScriptedChannel(clock, script)
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=AuditLog(clock.now), verifier=BackupVerifier(cloud, clock.now),
                  proposer=_Fixed(items), active_functions=set(active_functions))
    return {r.resource_id: (r.outcome, r.code) for r in pl.run()}, pl, chan


def _delete(rid, kind, evidence, proposer="gpt-test"):
    return Item(rid, kind, "cleanup", "delete", "llm_proposed_cleanup", evidence, proposer)


def _asked(pl, rid):
    return [e for e in pl.audit.entries if e["event"] == "owner_asked" and e["resource_id"] == rid]


def test_llm_delete_of_a_real_leftover_volume_is_asked_and_runs_after_approval():
    """(a) 탐지기도 같은 볼륨을 잔존물로 본다 → 백업·복원 검사 → 승인 요청 → 게이트 뒤 삭제(기존 흐름 그대로)."""
    clock, fake, cloud = _world()
    vid = fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=MANIFEST)
    res, pl, chan = _run(clock, cloud, [_delete(vid, "volume", (("state", "available"),))], {vid: (5, "approve", "owner")})
    assert res[vid] == ("EXECUTED", "ok")
    assert _asked(pl, vid) and len(chan.sent) == 1
    assert vid not in {r.id for r in fake.list_inventory(["volume"])}


def _young_volume(fake):
    vid = fake.add_volume(tags={"env": "test"}, age=timedelta(days=1), data_manifest=MANIFEST)   # 나이 기준(7일) 미달
    return vid, "volume", (("state", "available"),), set()


def _role_of_active_function(fake):
    rid = fake.add_role("live-fn-role", tags={"env": "test", "created-for": "live-fn"})
    return rid, "role", (("tags.created-for", "live-fn"),), {"live-fn"}                         # 함수가 살아 있다


def _log_group_of_active_function(fake):
    gid = fake.add_log_group("/aws/lambda/live-fn", tags={"env": "test"})
    return gid, "log_group", (("retention_days", None),), {"live-fn"}


def _orphan_snapshot(fake):
    vid = fake.add_volume(tags={"env": "test"}, age=timedelta(days=12))
    sid = fake.seed_snapshot(vid, age=timedelta(days=1))
    fake.delete(vid)                                                                            # 규칙은 「소유자에게 묻기」만 한다(삭제 후보 아님)
    return sid, "snapshot", (("state", "completed"),), set()


@pytest.mark.parametrize("seed", [_young_volume, _role_of_active_function, _log_group_of_active_function, _orphan_snapshot],
                         ids=["young_volume", "role_of_active_function", "log_group_of_active_function", "orphan_snapshot"])
def test_llm_delete_citing_true_but_insufficient_facts_is_held_without_asking_or_backup(seed):
    """(b) 근거는 수집값과 맞지만(대조 통과) 규칙은 삭제 대상으로 보지 않는다 → 보류. 승인 요청·백업 스냅샷을 만들지 않는다."""
    clock, fake, cloud = _world()
    rid, kind, evidence, active = seed(fake)
    snaps_before = {s.id for s in fake.list_snapshots()}
    it = _delete(rid, kind, evidence)
    assert check_evidence(cloud, rid, evidence)[0]                                              # 근거 대조만으로는 통과한다
    res, pl, chan = _run(clock, cloud, [it], {rid: (5, "approve", "owner")}, active)
    assert res[rid] == ("EVIDENCE_MISMATCH", "delete_not_corroborated")
    assert not _asked(pl, rid) and chan.sent == []                                              # 사람에게 묻지도 않았다
    assert {s.id for s in fake.list_snapshots()} == snaps_before                                # 백업도 만들지 않았다
    assert rid in {r.id for r in fake.list_inventory()}
    held = [e for e in pl.audit.entries if e["event"] == "held" and e["resource_id"] == rid]
    assert [e["code"] for e in held] == ["delete_not_corroborated"] and held[0]["details"] == {"proposer": "gpt-test"}


@pytest.mark.parametrize("action", ["delete", "stop"])
def test_a_failed_detector_lookup_holds_instead_of_passing(action):
    """(c) 교차 확인용 조회가 실패하면 통과로 보지 않고 보류한다. 예외로 실행 전체가 끊기지도 않는다(다음 항목은 처리된다)."""
    clock, fake, cloud = _world()
    if action == "delete":
        rid = fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=MANIFEST)
        it = _delete(rid, "volume", (("state", "available"),))
    else:
        rid = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
        it = Item(rid, "instance", "cleanup", "stop", "llm_proposed_cleanup", (("state", "running"), ("tags.env", "test")), "gpt-test")
    other = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(minutes=5))
    cloud.inject("list_inventory", "fail_before")                                                # 교차 확인의 첫 조회가 실패
    snaps_before = {s.id for s in fake.list_snapshots()}
    res, pl, chan = _run(clock, cloud, [it, Item(other, "instance", "keep", "none", "active")], {rid: (5, "approve", "owner")})
    assert res[rid] == ("HELD", f"{action}_not_corroborated") and res[other] == ("KEPT", "")
    assert not _asked(pl, rid) and chan.sent == []
    assert {s.id for s in fake.list_snapshots()} == snaps_before
    held = [e for e in pl.audit.entries if e["event"] == "held" and e["resource_id"] == rid]
    assert held[0]["code"] == f"{action}_not_corroborated" and held[0]["details"]["lookup_error"] == "CloudUnavailable"


def test_rule_delete_proposals_are_not_cross_checked_again():
    """(d) 규칙 제안은 탐지기 자체이므로 교차 확인 없이 기존대로 승인까지 간다 — 탐지기가 지금은 대상으로 보지 않는 자원이어도
    (규칙 제안은 다시 묻지 않는다), 교차 확인용 조회가 실패하는 상황이어도 그렇다."""
    clock, fake, cloud = _world()
    vid, kind, evidence, _ = _young_volume(fake)
    cloud.inject("list_inventory", "fail_before")
    res, pl, chan = _run(clock, cloud, [_delete(vid, kind, evidence, "rule")], {vid: (5, "approve", "owner")})
    assert res[vid][0] == "EXECUTED" and _asked(pl, vid) and len(chan.sent) == 1
    assert not [e for e in pl.audit.entries if str(e.get("code", "")).endswith("_not_corroborated")]


def test_rule_proposer_and_llm_cross_check_agree_on_every_delete_target():
    """규칙 제안자의 삭제 후보는 그대로 LLM 제안이 되어도 모두 교차 확인을 통과한다(같은 판단 — `active_functions`·나이 기준 포함)."""
    clock, fake, cloud, names = build_world()
    active = {"live-fn"}
    fake.add_log_group("/aws/lambda/live-fn", tags={"env": "test"})
    rule = [i for i in RuleProposer().propose(cloud, clock.now(), active) if i.action == "delete"]
    assert rule
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {}), audit=AuditLog(clock.now),
                  verifier=BackupVerifier(cloud, clock.now), active_functions=active)
    assert all(pl._corroboration_hold(replace(i, proposer="gpt-test")) is None for i in rule)
    assert "/aws/lambda/live-fn" not in {i.resource_id for i in rule}


def test_langgraph_path_holds_an_uncorroborated_llm_delete(tmp_path):
    """LangGraph 판 흐름도 같은 도우미로 보류한다(승인 interrupt 없음)."""
    pytest.importorskip("langgraph")
    from server_guard.graph import GuardRuntime, run_to_completion

    clock, fake, cloud = _world()
    rid, kind, evidence, active = _young_volume(fake)
    rt = GuardRuntime(cloud, clock, ScriptedChannel(clock, {rid: (5, "approve", "owner")}), proposer=_Fixed([_delete(rid, kind, evidence)]),
                      active_functions=active)
    out = run_to_completion(rt, tmp_path / "ckpt.pkl")
    assert out["payloads"] == []
    assert [(r["resource_id"], r["outcome"], r["code"]) for r in out["state"]["results"]] == [(rid, "EVIDENCE_MISMATCH", "delete_not_corroborated")]
    assert rid in {r.id for r in fake.list_inventory()}
