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
