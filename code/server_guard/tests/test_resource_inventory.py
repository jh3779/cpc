"""읽은 자원 목록을 계획과 함께 등록하기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.model import Instance, LogGroup, Snapshot, Volume
from server_guard.resource_inventory import register_inventory
from server_guard.resource_registry import register_resource
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_resource_registry import _rows, seeded  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 10, tzinfo=timezone(timedelta(hours=9)))
SEOUL = "ap-northeast-2"


def _tags(plan="p1", expires="2027-01-20", **more):
    return {"env": "test", "provision-id": plan, "expires": expires, **more}


def _server(resource_id="i-1", tags=None):
    return Instance(resource_id, _tags() if tags is None else tags, NOW)


def _disk(resource_id="vol-1", tags=None):
    return Volume(resource_id, _tags() if tags is None else tags, NOW)


def _backup(resource_id="snap-1", volume_id="vol-1", **more):
    """`executor.ensure_snapshot`이 다는 태그 그대로다: 계획도 만료일도 없다."""
    return Snapshot(resource_id, {"env": "test", "cleanup-request-id": "bk-1", **more}, NOW, volume_id=volume_id)


def _run(database, *found, now=NOW, **over):
    return register_inventory(database, found, **{"cloud_account_id": "acc", "location": SEOUL, "now": now, **over})


def _plans(database):
    return {row["resource_id"]: row["plan_id"] for row in _rows(database)}


def test_a_tagged_resource_is_registered_with_the_owner_and_no_expiry(seeded):  # noqa: F811
    result = _run(seeded, _server())
    row, = _rows(seeded)
    assert (row["cloud_account_id"], row["location"], row["resource_type"], row["resource_id"]) == ("acc", SEOUL, "instance", "i-1")
    assert (row["plan_id"], row["responsible_github_id"]) == ("p1", 1)
    assert (row["expires_at"], row["kept_at"]) == (None, None)            # 만료일은 만료일을 맡은 코드가 채운다
    assert (result.without_expiry, result.without_plan) == ((), ())


def test_a_backup_follows_the_plan_of_its_disk_whatever_the_order(seeded):  # noqa: F811
    result = _run(seeded, _backup(), _disk(tags=_tags("p2")))
    assert _plans(seeded) == {"vol-1": "p2", "snap-1": "p2"}
    assert (result.without_expiry, result.without_plan) == ((), ())       # 백업에 만료일이 없는 것은 정상이다


def test_a_backup_is_registered_after_its_disk_is_deleted(seeded):  # noqa: F811
    _run(seeded, _disk())
    _run(seeded, _backup())
    assert _plans(seeded) == {"vol-1": "p1", "snap-1": "p1"}


@pytest.mark.parametrize("volume_id", ["vol-unknown", ""])
def test_a_backup_of_an_unknown_disk_is_reported(seeded, volume_id):  # noqa: F811
    result = _run(seeded, _disk(), _backup(volume_id=volume_id))
    assert result.without_plan == (("snapshot", "snap-1"),)
    assert _plans(seeded) == {"vol-1": "p1"}


def test_a_disk_of_another_location_or_account_does_not_lend_its_plan(seeded):  # noqa: F811
    _run(seeded, _disk(), location="us-east-1")
    _run(seeded, _disk(tags=_tags("elsewhere")), cloud_account_id="other")
    assert _run(seeded, _backup()).without_plan == (("snapshot", "snap-1"),)


@pytest.mark.parametrize("tags,unknown", [
    ({"provision-id": "p1"}, True), (_tags(expires=""), True), (_tags(expires="soon"), True), (_tags(expires="2027-02-30"), True),
    (_tags(), False), ({"provision-id": "p1", "keep": "true"}, False), (_tags(expires="soon", keep="true"), False),
    ({"provision-id": "p1", "keep": "false"}, True),
])
def test_a_resource_without_a_readable_expiry_is_registered_and_listed(seeded, tags, unknown):  # noqa: F811
    result = _run(seeded, _server(tags=tags))
    assert _plans(seeded) == {"i-1": "p1"}
    assert result.without_expiry == ((("instance", "i-1"),) if unknown else ())


def test_a_snapshot_a_person_made_is_listed_when_it_has_no_expiry(seeded):  # noqa: F811
    result = _run(seeded, _disk(), Snapshot("snap-1", {}, NOW, volume_id="vol-1"))
    assert _plans(seeded)["snap-1"] == "p1"
    assert result.without_expiry == (("snapshot", "snap-1"),)


@pytest.mark.parametrize("tags", [{}, {"env": "test", "expires": "2027-01-20"}, _tags("none"), _tags("elsewhere"), _tags("p1 "), _tags("")])
def test_a_resource_of_no_known_plan_is_reported_and_not_registered(seeded, tags):  # noqa: F811
    result = _run(seeded, _server(tags=tags))
    assert result.without_plan == (("instance", "i-1"),)
    assert result.without_expiry == (() if tags.get("expires") else (("instance", "i-1"),))     # 등록하지 않아도 만료일이 없으면 알린다
    assert _rows(seeded) == []


def test_a_plan_moved_without_an_account_is_not_joined_by_a_tag(seeded):  # noqa: F811
    for account in ("acc", "other"):                     # 두 계정에 같은 옛 계획의 태그가 있다
        assert _run(seeded, _server(tags=_tags("old")), cloud_account_id=account).without_plan == (("instance", "i-1"),)
    assert _rows(seeded) == []
    register_resource(seeded, cloud_account_id="acc", location=SEOUL, resource_type="instance", resource_id="i-1", now=NOW, plan_id="old")
    assert _run(seeded, _server(tags=_tags("old"))).without_plan == ()       # 다른 근거로 이미 이은 것은 그대로 둔다


def test_a_disk_left_by_a_restore_check_is_not_taken_for_a_backup(seeded):  # noqa: F811
    left = _disk("vol-2", {"env": "test", "purpose": "restore-check", "cleanup-request-id": "bk-1"})
    result = _run(seeded, _disk(), _backup(), left)
    assert (result.without_expiry, result.without_plan) == ((("volume", "vol-2"),), (("volume", "vol-2"),))


def test_a_log_group_has_no_tags_to_read(seeded):  # noqa: F811
    group = LogGroup("/app", {}, NOW)
    assert _run(seeded, group).without_plan == (("log_group", "/app"),)
    register_resource(seeded, cloud_account_id="acc", location=SEOUL, resource_type="log_group", resource_id="/app", now=NOW, plan_id="p1")
    assert _run(seeded, group).without_plan == ()        # 만들 때 등록한 것은 계획을 안다


def test_removed_or_changed_tags_do_not_change_what_is_registered(seeded):  # noqa: F811
    register_resource(seeded, cloud_account_id="acc", location=SEOUL, resource_type="instance", resource_id="i-1", now=NOW,
                      plan_id="p1", expires_at=NOW + timedelta(days=3))
    before = _rows(seeded)
    assert _run(seeded, _server(tags={})).without_expiry == (("instance", "i-1"),)
    result = _run(seeded, _server(tags=_tags("p2", expires="2027-03-01")))
    assert (result.without_expiry, result.without_plan) == ((), ())
    assert _rows(seeded) == before


def test_a_registered_resource_without_a_plan_gets_one_when_it_is_known(seeded):  # noqa: F811
    register_resource(seeded, cloud_account_id="acc", location=SEOUL, resource_type="instance", resource_id="i-1", now=NOW)
    assert _run(seeded, _server(tags={})).without_plan == (("instance", "i-1"),)
    assert _run(seeded, _server()).without_plan == ()
    assert _plans(seeded) == {"i-1": "p1"}


def test_reading_the_same_list_again_changes_nothing(seeded):  # noqa: F811
    found = (_server(), _disk(), _backup(), _server("i-2", {}), _server("i-3", {"provision-id": "p1"}))
    first = _run(seeded, *found)
    before = _rows(seeded)
    assert _run(seeded, *found, now=NOW + timedelta(days=1)) == first
    assert _rows(seeded) == before and len(before) == 4
