"""만료된 환경이 서비스의 정리 흐름(제안 → 승인 → 게이트)으로 이어진다(WBS 3.2, PRD FR-18, D-107 (3)②). 승인 없이는 지우지 않는다.

고치기 전에는 서비스의 정리 세션이 규칙 제안(`RuleProposer`)만 써서(`web_backend.py`의 `_ScopedProposer`), 만료일이 지난 자원이 화면의 정리 후보에 오르지 않았다.
`ExpiryProposer`는 파이프라인을 직접 부르는 시험(`test_provision.py`)에서만 쓰였다.

불변 조건(이 파일이 고정하는 것):
1. 만료된 `env=test` 자원은 정리 후보에 오른다. 범위 밖(`env`가 test가 아님)·`keep=true`·만료 전 자원은 오르지 않는다.
2. 후보는 제안일 뿐이다 — 승인 없이는 아무것도 지워지지 않는다(응답이 없으면 보류).
3. 같은 자원을 규칙 제안과 만료 제안이 모두 올리면 덜 파괴적인 쪽 하나만 남는다(중복 제안·삭제 우선 금지).
4. 실행 중인 만료 서버는 삭제가 아니라 중지부터 제안한다(D-099).
5. 만료된 스냅샷(볼륨·DB)과 DB 서버는 삭제 후보가 아니라 묻는 항목이다 — 정리 흐름에서는 삭제 게이트가 누가 만들었는지와 관계없이 거부한다.
"""
from __future__ import annotations

from datetime import timedelta

from server_guard.clock import SimClock
from server_guard.demo import MANIFEST
from server_guard.fake_cloud import FakeCloud
from server_guard.web_backend import CleanupBackend
from server_guard.wrappers import Policy, PolicyEnforcedCloud

D = timedelta
MADE = {"env": "test", "created-by": "agent"}
YESTERDAY, TOMORROW = "2026-11-23", "2026-11-25"           # SimClock의 시작일은 2026-11-24


def make_world(build):
    """`build(fake)`가 자원을 심는다. 정책 래퍼로 감싼 (cloud, clock)을 돌려준다."""
    worlds = {}

    def world_for(pid):
        clock = SimClock()
        fake = FakeCloud(clock)
        fake.add_recycle_rule()
        ids = build(fake)
        worlds[pid] = (PolicyEnforcedCloud(fake, Policy.sandbox()), clock, ids)
        return worlds[pid][0], clock
    return CleanupBackend(world_for), worlds


def items_of(cb, pid="p1"):
    return {(it.resource_id): it for it in cb.session(pid).items}


def test_the_cleanup_session_proposes_an_expired_test_volume_for_deletion():
    cb, _ = make_world(lambda f: {"vol": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)})
    items = items_of(cb)
    vol = next(iter(items))  # 이 세계에서 후보가 될 수 있는 것은 이 볼륨뿐이다
    it = items[vol]
    assert (it.label, it.action, it.reason) == ("cleanup", "delete", "expired")


def test_resources_that_are_out_of_scope_kept_or_not_yet_expired_are_not_proposed():
    def build(f):
        return {
            "prod": f.add_volume(tags={"env": "prod", "expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST),
            "kept": f.add_volume(tags=MADE | {"expires": YESTERDAY, "keep": "true"}, age=D(days=1), data_manifest=MANIFEST),
            "later": f.add_volume(tags=MADE | {"expires": TOMORROW}, age=D(days=1), data_manifest=MANIFEST),
            "garbled": f.add_volume(tags=MADE | {"expires": "someday"}, age=D(days=1), data_manifest=MANIFEST),
        }
    cb, worlds = make_world(build)
    items = items_of(cb)
    ids = worlds["p1"][2]
    assert not ({ids["prod"], ids["kept"], ids["later"], ids["garbled"]} & set(items)), items


def test_an_expired_running_server_gets_a_stop_proposal_not_a_delete():
    cb, worlds = make_world(lambda f: {"srv": f.add_instance(tags=MADE | {"expires": YESTERDAY}, last_activity_ago=D(hours=1))})
    items = items_of(cb)
    ids = worlds["p1"][2]
    assert (items[ids["srv"]].action, items[ids["srv"]].reason) == ("stop", "expired")


def test_an_expired_proposal_deletes_nothing_without_an_approval():
    cb, worlds = make_world(lambda f: {"vol": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)})
    cb.session("p1")                                                                   # 제안만 만들었다 — 승인을 주지 않았다
    cloud, _, ids = worlds["p1"]
    assert ids["vol"] in {r.id for r in cloud.list_inventory(["volume"])}


def test_the_same_resource_proposed_by_both_rules_and_expiry_appears_once_with_the_less_destructive_action():
    from server_guard.pipeline import Item, RuleProposer
    from server_guard.provision_expiry import RuleAndExpiryProposer

    class Rules:
        idle_for = D(days=7)

        def propose(self, cloud, now, active):
            return [Item("r-1", "volume", "ask_owner", "none", "orphan", ()), Item("r-2", "volume", "cleanup", "delete", "idle", ()),
                    Item("r-4", "volume", "cleanup", "delete", "idle", ())]

    class Expiry:
        def propose(self, cloud, now, active):
            return [Item("r-1", "volume", "cleanup", "delete", "expired", ()), Item("r-2", "volume", "cleanup", "stop", "expired", ()),
                    Item("r-3", "volume", "cleanup", "delete", "expired", ()), Item("r-4", "volume", "cleanup", "delete", "expired", ())]

    merged = RuleAndExpiryProposer(Rules(), Expiry()).propose(None, None, set())
    by = {i.resource_id: (i.action, i.reason) for i in merged}
    assert [i.resource_id for i in merged] == ["r-1", "r-2", "r-4", "r-3"]                      # 규칙 제안의 순서, 만료에만 있는 자원은 뒤
    assert by == {"r-1": ("none", "orphan"), "r-2": ("stop", "expired"), "r-3": ("delete", "expired"), "r-4": ("delete", "idle")}   # r-4: 같은 파괴 정도면 규칙 제안
    assert RuleAndExpiryProposer(Rules(), Expiry()).idle_for == D(days=7)
    assert isinstance(RuleProposer().idle_for, timedelta)


def test_after_the_backup_and_an_approval_the_expired_volume_is_deleted_and_the_others_stay():
    def build(f):
        return {
            "expired": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST),
            "kept": f.add_volume(tags=MADE | {"expires": YESTERDAY, "keep": "true"}, age=D(days=1), data_manifest=MANIFEST),
            "later": f.add_volume(tags=MADE | {"expires": TOMORROW}, age=D(days=1), data_manifest=MANIFEST),
        }
    cb, worlds = make_world(build)
    cb.backup("p1")
    cb.submit("p1", "approve", True, "initial")
    s = cb.session("p1")
    cloud, _, ids = worlds["p1"]
    done = {r.resource_id: r.outcome for r in s.results.values()}
    assert done.get(ids["expired"]) == "EXECUTED", done
    remaining = {r.id for r in cloud.list_inventory(["volume"])}
    assert ids["expired"] not in remaining and {ids["kept"], ids["later"]} <= remaining


def test_an_expired_volume_is_not_deleted_while_the_cleanup_is_on_hold():
    cb, worlds = make_world(lambda f: {"vol": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)})
    cb.backup("p1")
    cb.submit("p1", "hold", False, "initial")
    cloud, _, ids = worlds["p1"]
    assert ids["vol"] in {r.id for r in cloud.list_inventory(["volume"])}


# ---- 후보를 만든 뒤 보존 표시(`keep=true`)가 붙은 경우 (자동 리뷰 #374 1차)
class _KeepAfterProposal:
    """제안자가 후보를 돌려준 **직후** 사람이 보존 표시를 붙이는 경쟁을 만든다 — 후보 계산과 실행 사이의 틈."""

    def __init__(self, inner, cloud, value="true"):
        self.inner, self.cloud, self.value = inner, cloud, value
        self.idle_for = getattr(inner, "idle_for", None)

    def propose(self, cloud, now, active):
        items = self.inner.propose(cloud, now, active)
        for it in items:
            self.cloud.set_tag(it.resource_id, "keep", self.value)
        return items


def approve_with_keep_added_after_the_proposal(build, add_keep):
    cb, worlds = make_world(build)
    cb.backup("p1")
    s = cb.session("p1")
    cloud, _, ids = worlds["p1"]
    if add_keep:
        run = s.pipeline.run

        def run_with_keep():                       # 승인 직전의 확인이 아니라 **실행**이 다시 제안한 뒤에 붙인다
            s.pipeline.proposer = _KeepAfterProposal(s.pipeline.proposer, cloud._inner, "true" if add_keep is True else add_keep)  # 사람이 콘솔에서 붙이는 것이라 정책 래퍼 밖(FakeCloud)에 직접 붙인다
            return run()
        s.pipeline.run = run_with_keep
    cb.submit("p1", "approve", True, "initial")
    return cb.session("p1"), cloud, ids


def test_an_expired_running_server_is_stopped_after_approval_when_nothing_changed():
    """대조군: 경쟁이 없으면 중지가 실행된다 — 아래 시험이 이 경로를 막아서 통과하는 것이 아님을 보인다."""
    s, cloud, ids = approve_with_keep_added_after_the_proposal(
        lambda f: {"srv": f.add_instance(tags=MADE | {"expires": YESTERDAY}, last_activity_ago=D(days=3))}, add_keep=False)
    assert s.results[ids["srv"]].outcome == "EXECUTED" and cloud.get(ids["srv"]).state == "stopped", {k: v.outcome for k, v in s.results.items()}


def test_a_keep_tag_added_after_the_proposal_blocks_the_stop():
    s, cloud, ids = approve_with_keep_added_after_the_proposal(
        lambda f: {"srv": f.add_instance(tags=MADE | {"expires": YESTERDAY}, last_activity_ago=D(days=3))}, add_keep=True)
    r = s.results[ids["srv"]]
    assert (r.outcome, r.code) == ("DENIED", "kept_by_owner") and cloud.get(ids["srv"]).state == "running"


def test_a_keep_tag_added_after_the_proposal_blocks_the_deletion():
    s, cloud, ids = approve_with_keep_added_after_the_proposal(
        lambda f: {"vol": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)}, add_keep=True)
    r = s.results[ids["vol"]]
    assert (r.outcome, r.code) == ("DENIED", "kept_by_owner") and ids["vol"] in {x.id for x in cloud.list_inventory(["volume"])}


def test_only_keep_true_blocks_the_execution():
    """`keep=false` 같은 다른 값은 막지 않는다 — 제안자의 판정(`keep == "true"`)과 같은 기준이다."""
    s, cloud, ids = approve_with_keep_added_after_the_proposal(
        lambda f: {"vol": f.add_volume(tags=MADE | {"expires": YESTERDAY}, age=D(days=1), data_manifest=MANIFEST)}, add_keep="false")
    assert s.results[ids["vol"]].outcome == "EXECUTED"


def test_an_expired_db_server_is_asked_about_and_never_offered_for_deletion():
    """삭제 게이트는 DB 백업 검사기를 받아야 DB 서버를 허용하는데 정리 흐름은 그것을 넘기지 않는다. 승인해도 거부될 후보를 올리지 않는다."""
    ids = {}

    def build(f):
        ids["db"] = f.add_db_instance("db-a", tags=MADE | {"expires": YESTERDAY})
        return ids
    cb, _ = make_world(build)
    item = items_of(cb)[ids["db"]]
    assert (item.label, item.action, item.reason) == ("ask_owner", "none", "expired_db_instance_manual")


def test_expired_snapshots_are_asked_about_and_never_offered_for_deletion():
    """원본이 남아 있는 스냅샷도 마찬가지다. 원본이 사라진 스냅샷은 규칙 제안이 이미 묻는다."""
    ids = {}

    def build(f):
        vol = f.add_volume(tags=MADE | {"expires": TOMORROW}, age=D(days=1), data_manifest=MANIFEST)
        db = f.add_db_instance("db-a", tags=MADE | {"expires": TOMORROW})
        ids["snap"] = f.seed_snapshot(vol, D(days=3), tags=MADE | {"expires": YESTERDAY})
        ids["db_snap"] = f.seed_db_snapshot(db, D(days=3), tags=MADE | {"expires": YESTERDAY})
        return ids
    cb, _ = make_world(build)
    items = items_of(cb)
    got = {name: (items[rid].label, items[rid].action, items[rid].reason) for name, rid in ids.items()}
    assert got == {"snap": ("ask_owner", "none", "expired_snapshot_manual"), "db_snap": ("ask_owner", "none", "expired_db_snapshot_manual")}
