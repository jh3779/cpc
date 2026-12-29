from datetime import timedelta

from server_guard.detectors import (
    Finding, find_idle_instances, find_leftovers, plan_teardown, validate_teardown_order, verify_evidence,
)

from conftest import World


def test_idle_detection_respects_threshold_keep_tag_scope_and_missing_signal(world):
    f = world.fake
    idle = f.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(hours=3))
    f.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(minutes=10))          # 방금까지 씀
    f.add_instance(tags={"env": "test", "keep": "true"}, last_activity_ago=timedelta(days=3))
    f.add_instance(tags={"env": "keep"}, last_activity_ago=timedelta(days=3))              # 범위 밖
    f.add_instance(tags={"env": "test"}, last_activity_ago=None)                          # 활동 신호 없음
    found = find_idle_instances(world.cloud, world.clock.now(), idle_for=timedelta(hours=1))
    assert [x.resource_id for x in found] == [idle]


def test_leftover_log_group_and_role_after_function_deleted(world):
    f = world.fake
    f.add_log_group("/aws/lambda/gone-fn", retention_days=None, stored_bytes=100)
    f.add_log_group("/aws/lambda/live-fn")
    f.add_role("gone-fn-role", tags={"created-for": "gone-fn"})
    f.add_role("live-fn-role", tags={"created-for": "live-fn"})
    found = {x.resource_id: x.reason for x in find_leftovers(world.cloud, world.clock.now(), {"live-fn"})}
    assert found == {"/aws/lambda/gone-fn": "function_gone_log_group_remains",
                     "gone-fn-role": "function_gone_role_remains"}


def test_detached_volume_idle_uses_age_threshold(world):
    old = world.fake.add_volume(age=timedelta(days=10)); world.fake.add_volume(age=timedelta(days=1))
    attached = world.fake.add_volume(age=timedelta(days=30)); world.fake.add_instance(volume_ids=[attached])
    found = find_leftovers(world.cloud, world.clock.now(), set())
    assert [x.resource_id for x in found] == [old]


def test_a_resource_the_owner_keeps_is_not_a_leftover(world):
    f = world.fake
    for keep, suffix in (("true", "kept"), ("false", "left")):
        f.add_volume(tags={"env": "test", "keep": keep, "name": suffix}, age=timedelta(days=10))
        f.add_log_group(f"/aws/lambda/{suffix}", tags={"env": "test", "keep": keep})
        f.add_role(f"{suffix}-role", tags={"env": "test", "created-for": "gone-fn", "keep": keep})
    found = find_leftovers(world.cloud, world.clock.now(), set())
    assert sorted(x.kind for x in found) == ["log_group", "role", "volume"]
    assert all(world.fake.get(x.resource_id).tags["keep"] == "false" for x in found)


def test_evidence_must_match_collected_values(world):
    world.fake.add_log_group("/aws/lambda/gone-fn", retention_days=None)
    finding = find_leftovers(world.cloud, world.clock.now(), set())[0]
    assert verify_evidence(world.cloud, finding)
    forged = Finding(finding.resource_id, finding.kind, finding.reason, (("retention_days", 30),))   # 지어낸 근거
    assert not verify_evidence(world.cloud, forged)


def test_teardown_plan_orders_by_dependency_then_reverse_creation_and_detects_violations(world):
    f = world.fake
    vol = f.add_volume(created_by="me", age=timedelta(hours=5))
    inst = f.add_instance(volume_ids=[vol], created_by="me", age=timedelta(hours=4))
    lg = f.add_log_group("/aws/lambda/x", created_by="me", age=timedelta(hours=3))
    role = f.add_role("x-role", created_by="me", age=timedelta(hours=6))
    other = f.add_volume(created_by="someone-else", age=timedelta(hours=2))
    start = world.clock.now() - timedelta(hours=8)
    order = plan_teardown(world.cloud, start, None, actor="me")
    assert order == [inst, vol, lg, role] and other not in order
    assert validate_teardown_order(world.cloud, order) == []
    assert validate_teardown_order(world.cloud, [vol, inst, lg, role]) == [f"{vol} 는 {inst} 보다 뒤에 지워야 한다"]


# ---- 원본 볼륨이 사라진 스냅샷: 찾되 지우지 않고 소유자에게 묻는다(2026-12-04, 도구 비교 시험 ②에서 스냅샷 잔존물을 못 찾은 빈틈) ----
def _orphan_world(world):
    f = world.fake
    gone = f.add_volume(age=timedelta(days=2)); live = f.add_volume(age=timedelta(days=2))
    orphan = f.seed_snapshot(gone, age=timedelta(hours=1))                     # 방금 생긴 잔존물도 찾는다(지우지 않으니 나이 기준을 두지 않는다)
    kept = f.seed_snapshot(gone, age=timedelta(days=3), tags={"keep": "true"})
    has_source = f.seed_snapshot(live, age=timedelta(days=30))
    f.delete(gone)
    return orphan, kept, has_source


def test_orphan_snapshot_is_found_when_its_source_volume_is_gone(world):
    from server_guard.detectors import ORPHAN_SNAPSHOT, find_orphan_snapshots
    orphan, kept, has_source = _orphan_world(world)
    found = find_orphan_snapshots(world.cloud, world.clock.now())
    assert [(x.resource_id, x.kind, x.reason) for x in found] == [(orphan, "snapshot", ORPHAN_SNAPSHOT)]
    assert verify_evidence(world.cloud, found[0])                               # 근거는 수집값과 일치한다(지어낸 값 아님)


def test_snapshot_not_completed_is_not_reported(world):
    from server_guard.detectors import find_orphan_snapshots
    f = world.fake
    gone = f.add_volume(age=timedelta(days=2))
    sid = f.seed_snapshot(gone, age=timedelta(hours=1))
    f.delete(gone)
    f._resources[sid].state = "pending"                                         # 아직 만드는 중인 스냅샷은 잔존물로 단정하지 않는다
    assert find_orphan_snapshots(world.cloud, world.clock.now()) == []


def test_rule_proposer_only_asks_the_owner_about_orphan_snapshots(world):
    """스냅샷은 그 자체가 백업이라 지우면 되돌릴 수 없고, 삭제 게이트도 스냅샷을 다루지 않는다 — 제안은 「소유자에게 묻기」뿐(실행 0)."""
    from server_guard.pipeline import RuleProposer
    from server_guard.detectors import ORPHAN_SNAPSHOT
    orphan, _, _ = _orphan_world(world)
    items = RuleProposer().propose(world.cloud, world.clock.now(), set())
    snaps = [i for i in items if i.kind == "snapshot"]
    assert [(i.resource_id, i.label, i.action, i.reason) for i in snaps] == [(orphan, "ask_owner", "none", ORPHAN_SNAPSHOT)]
    assert not any(i.kind == "snapshot" and i.action != "none" for i in items)


def test_find_leftovers_is_unchanged_by_the_snapshot_rule(world):
    """삭제 후보를 내는 기존 규칙은 그대로다 — 스냅샷은 삭제 후보 목록에 들어가지 않는다."""
    _orphan_world(world)
    assert all(x.kind != "snapshot" for x in find_leftovers(world.cloud, world.clock.now(), set()))


def test_cpc_own_backup_snapshot_is_not_reported(world):
    """CPC가 볼륨을 지우기 전에 만든 백업(`cleanup-request-id` 태그, executor)은 복원용으로 일부러 남긴 것 — 원본이 사라져도 잔존물로 보지 않는다."""
    from server_guard.detectors import find_orphan_snapshots
    f = world.fake
    gone = f.add_volume(age=timedelta(days=2))
    f.seed_snapshot(gone, age=timedelta(hours=1), tags={"env": "test", "cleanup-request-id": "req-1"})
    f.delete(gone)
    assert find_orphan_snapshots(world.cloud, world.clock.now()) == []
