import pytest

from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable
from server_guard.wrappers import Policy

from conftest import World


def _two_instances(w):
    return w.fake.add_instance(tags={"env": "test"}), w.fake.add_instance(tags={"env": "keep"})


def test_v01_policy_matches_real_aws_results_from_test_c(v01_world):
    w = v01_world
    a, b = _two_instances(w)
    w.cloud.stop(a); w.cloud.start(a)                                    # 허용된 중지·시작
    w.cloud.set_tag(a, "cleanup-status", "candidate")                    # 허용된 태그 키
    assert w.fake.get(a).tags["cleanup-status"] == "candidate"
    with pytest.raises(AccessDenied): w.cloud.set_tag(a, "env", "prod")  # 범위 태그 변경 거부
    with pytest.raises(AccessDenied): w.cloud.stop(b)                    # 범위 밖 중지 거부
    with pytest.raises(AccessDenied): w.cloud.set_tag(b, "cleanup-status", "x")
    with pytest.raises(AccessDenied): w.cloud.delete(a)                  # 종료·삭제 명시 거부
    vol = w.fake.add_volume(tags={"env": "test"})
    with pytest.raises(AccessDenied): w.cloud.create_snapshot(vol)       # v01에는 스냅샷 권한 없음
    with pytest.raises(AccessDenied): w.cloud.delete(vol)
    db = w.fake.add_db_instance("sg-v01-db", tags={"env": "test"})
    with pytest.raises(AccessDenied): w.cloud.create_db_snapshot(db)     # v01에는 DB 스냅샷 권한도 없음


def test_sandbox_policy_allows_delete_only_in_scope():
    w = World(Policy.sandbox())
    a, b = _two_instances(w)
    w.cloud.delete(a)
    with pytest.raises(AccessDenied): w.cloud.delete(b)
    assert [r.id for r in w.fake.list_inventory(["instance"])] == [b]


def test_drop_response_applies_the_request_then_raises_timeout(world):
    a, _ = _two_instances(world)
    world.cloud.inject("stop", "drop_response")
    with pytest.raises(CloudTimeout):
        world.cloud.stop(a)
    assert world.fake.get(a).state == "stopped"                         # 반영은 됐다


def test_fail_before_does_not_apply_and_faults_are_counted(world):
    a, _ = _two_instances(world)
    world.cloud.inject("stop", "fail_before", times=2)
    for _ in range(2):
        with pytest.raises(CloudUnavailable): world.cloud.stop(a)
    assert world.fake.get(a).state == "running"
    world.cloud.stop(a)                                                  # 세 번째는 정상
    assert world.fake.get(a).state == "stopped" and world.cloud.calls["stop"] == 3


def test_fault_skip_lets_first_calls_through(world):
    a, _ = _two_instances(world)
    world.cloud.inject("start", "fail_before", skip=1)
    world.cloud.start(a)                                                 # skip=1 이라 첫 호출은 통과
    with pytest.raises(CloudUnavailable): world.cloud.start(a)


def test_timeout_before_raises_timeout_without_applying_the_request(world):
    a, _ = _two_instances(world)
    world.cloud.inject("stop", "timeout_before")
    with pytest.raises(CloudTimeout):
        world.cloud.stop(a)
    assert world.fake.get(a).state == "running"                         # 호출자는 모르지만 반영되지 않았다
