"""만료일 기록과 하루 한 번 읽기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from server_guard import expiry_sweep
from server_guard.expiry_day import KST
from server_guard.expiry_sweep import SWEEP_KINDS, ExpiryRecord, Sweep, record_expiry, sweep_account
from server_guard.model import Resource, Snapshot, Volume
from server_guard.port import AccessDenied
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 11, tzinfo=KST)               # 1월 8일 오전 11시


@pytest.fixture
def seeded(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("users", github_id=1, revoke_epoch=0, link_version=0)
        tx.insert("institutions", institution_id="org")
        for account in ("acc", "other"):
            tx.insert("cloud_accounts", cloud_account_id=account, institution_id="org", connection_version=1,
                      account_ref=account, checked_at=NOW.isoformat(), check_result="passed")
        tx.insert("teams", team_id="t1", institution_id="org", admin_generation=0, approver_set_version=0)
        for plan, account, migrated in (("plan-1", "acc", 0), ("plan-other", "other", 0), ("plan-old", None, 1)):
            tx.insert("plan_owners", plan_id=plan, github_id=1, team_id="t1", cloud_account_id=account, is_migrated=migrated)
    return db


def _tags(expires="2027-01-08", plan="plan-1", **over):
    return {"env": "test", "expires": expires, "provision-id": plan, **over}


def _record(database, tags=None, *, resource_id="i-1", now=NOW):
    return record_expiry(database, cloud_account_id="acc", location="ap-northeast-2", resource_type="instance",
                         resource_id=resource_id, tags=tags or _tags(), now=now)


def _row(database, number):
    with database.transaction() as tx:
        return tx.one("SELECT * FROM resources WHERE resource_no = ?", (number,))


class Cloud:
    """종류별 목록만 돌려준다. `denied`의 종류는 읽을 수 없다."""

    def __init__(self, *resources, denied=()):
        self.resources, self.denied = resources, denied

    def list_inventory(self, kinds=None):
        if set(kinds) & set(self.denied):
            raise AccessDenied("denied")
        return [r for r in self.resources if r.kind in kinds]


def _rows(database):
    with database.transaction() as tx:
        return {row["resource_id"]: row for row in tx.all("SELECT * FROM resources")}


def _resource(resource_id="i-1", kind="instance", tags=None):
    return Resource(resource_id, tags or _tags(), NOW, kind=kind)


def _sweep(database, *resources, now=NOW, denied=()):
    return _sweep_cloud(database, Cloud(*resources, denied=denied), now=now)


def _sweep_cloud(database, cloud, *, now=NOW):
    return sweep_account(database, cloud, cloud_account_id="acc", location="ap-northeast-2", now=now, connection_version=1)


# ---------- 만료일 기록 ----------
def test_a_created_resource_is_recorded_until_the_end_of_its_day(seeded):
    number, result = _record(seeded)
    row = _row(seeded, number)
    assert result is ExpiryRecord.SAME
    assert (row["plan_id"], row["expires_at"], row["kept_at"]) == ("plan-1", "2027-01-08T15:00:00+00:00", None)


def test_a_kept_resource_has_no_expiry(seeded):
    number, result = _record(seeded, _tags("", keep="true"))
    row = _row(seeded, number)
    assert result is ExpiryRecord.SAME and row["expires_at"] is None and row["kept_at"] is not None


@pytest.mark.parametrize("tags", [
    {"env": "prod", "expires": "2027-01-08"}, {"expires": "2027-01-08"}, {"env": "test"}, {"env": "test", "expires": "soon"},
])
def test_tags_outside_the_rule_record_nothing(seeded, tags):
    assert _record(seeded, tags) is None
    with seeded.transaction() as tx:
        assert tx.all("SELECT * FROM resources") == []


@pytest.mark.parametrize("plan", ["plan-unknown", "plan-other", "plan-old", "plan-1 "])
def test_a_plan_the_service_does_not_know_for_that_account_is_not_used(seeded, plan):
    number, _ = _record(seeded, _tags(plan=plan))
    assert _row(seeded, number)["plan_id"] is None


def test_a_date_changed_in_aws_is_followed_until_someone_answers(seeded):
    number, _ = _record(seeded)
    assert _record(seeded, _tags("2027-01-20")) == (number, ExpiryRecord.SAME)
    assert _row(seeded, number)["expires_at"] == "2027-01-20T15:00:00+00:00"
    with seeded.transaction() as tx:                     # 사람이 CPC에서 연장했다
        tx.execute("UPDATE resources SET expires_at = ?, response_gen = 1 WHERE resource_no = ?",
                   ("2027-01-27T15:00:00+00:00", number))
    assert _record(seeded, _tags("2027-01-20")) == (number, ExpiryRecord.DIFFERENT)
    assert _row(seeded, number)["expires_at"] == "2027-01-27T15:00:00+00:00"


def test_the_date_wins_over_a_keep_tag(seeded):
    number, result = _record(seeded, _tags(keep="true"))
    row = _row(seeded, number)
    assert (result, row["expires_at"], row["kept_at"]) == (ExpiryRecord.SAME, "2027-01-08T15:00:00+00:00", None)


def test_a_date_that_replaces_a_keep_tag_is_followed_unless_a_person_kept_it(seeded):
    number, _ = _record(seeded, _tags("", keep="true"))
    assert _record(seeded) == (number, ExpiryRecord.SAME)
    row = _row(seeded, number)
    assert (row["expires_at"], row["kept_at"]) == ("2027-01-08T15:00:00+00:00", None)


def test_a_backup_made_by_cpc_gets_no_expiry(seeded):
    tags = _tags(**{"cleanup-request-id": "bk-1"})
    assert record_expiry(seeded, cloud_account_id="acc", location="ap-northeast-2", resource_type="snapshot", resource_id="snap-1",
                         tags=tags, now=NOW) is None
    assert _record(seeded, tags) is not None             # 스냅샷이 아닌 자원은 같은 태그가 있어도 적는다


def test_a_keep_tag_that_replaced_the_date_is_reported_and_not_recorded(seeded):
    number, _ = _record(seeded)
    assert _record(seeded, _tags("", keep="true")) == (number, ExpiryRecord.DIFFERENT)
    row = _row(seeded, number)
    assert (row["expires_at"], row["kept_at"]) == ("2027-01-08T15:00:00+00:00", None)


def test_an_old_tag_does_not_undo_an_answer(seeded):
    number, _ = _record(seeded)
    with seeded.transaction() as tx:                     # 사람이 「유지」를 골랐다
        tx.execute("UPDATE resources SET expires_at = NULL, kept_at = ?, response_gen = 1 WHERE resource_no = ?",
                   (NOW.isoformat(), number))
    assert _record(seeded) == (number, ExpiryRecord.DIFFERENT)
    assert _row(seeded, number)["expires_at"] is None


# ---------- 하루 한 번 읽기 ----------
def test_the_sweep_finds_a_resource_made_outside_cpc(seeded):
    result = _sweep(seeded, _resource(), _resource("role-1", "role"), _resource("fn", "function"))
    assert (result.unchecked, result.different, result.gone, result.failed, result.without_team) == ((), (), frozenset(), (), ())
    with seeded.transaction() as tx:
        rows = tx.all("SELECT resource_id, location FROM resources ORDER BY resource_id")
    assert {r["resource_id"]: r["location"] for r in rows} == {"i-1": "ap-northeast-2", "role-1": "global", "fn": "ap-northeast-2"}


def test_a_kind_that_cannot_be_read_is_reported_and_not_called_gone(seeded):
    _sweep(seeded, _resource(), _resource("db", "db_instance"))
    result = _sweep(seeded, denied=("db_instance",))
    with seeded.transaction() as tx:
        server = tx.one("SELECT resource_no FROM resources WHERE resource_id = 'i-1'")["resource_no"]
    assert result.unchecked == (("db_instance", "AccessDenied"),) and result.gone == {server}


def test_a_resource_whose_tag_was_removed_is_still_there(seeded):
    _sweep(seeded, _resource())
    assert _sweep(seeded, _resource(tags={"env": "test"})).gone == frozenset()


def test_the_sweep_reports_a_different_tag_and_a_resource_without_a_team(seeded):
    _sweep(seeded, _resource())
    result = _sweep(seeded, _resource(tags=_tags("", keep="true")), _resource("i-2", tags=_tags(plan="plan-unknown")))
    assert len(result.different) == 1 and len(result.without_team) == 1
    assert result.different != result.without_team


# ---------- 알리지 않을 자원과 `keep` 태그 ----------
@pytest.mark.parametrize("tags,answered,silent", [
    ({}, 0, False), ({"env": "prod"}, 0, True), ({"env": "prod"}, 1, True), ({"env": ""}, 1, True),
    ({"expires": ""}, 0, True), ({"expires": "soon"}, 0, True), ({"expires": "", "keep": "true"}, 0, True), ({"expires": ""}, 1, False),
])
def test_the_tags_now_on_a_resource_decide_whether_it_is_silent(seeded, tags, answered, silent):
    _sweep(seeded, _resource())
    with seeded.transaction() as tx:                     # 1이면 사람이 CPC에서 연장한 자원이다
        tx.execute("UPDATE resources SET response_gen = ?", (answered,))
    result, row = _sweep(seeded, _resource(tags=_tags(**tags))), _rows(seeded)["i-1"]
    assert (result.silent == {row["resource_no"]}, bool(result.silent)) == (silent, silent)
    assert row["expires_at"] == "2027-01-08T15:00:00+00:00"                  # DB의 만료일은 지우지 않는다
    assert _sweep(seeded, _resource()).silent == frozenset()                 # 태그가 돌아오면 다시 알린다


def test_a_snapshot_that_became_a_backup_is_silent(seeded):
    _sweep(seeded, _resource("snap-1", "snapshot"))
    result = _sweep(seeded, _resource("snap-1", "snapshot", _tags(**{"cleanup-request-id": "bk-1"})))
    assert result.silent == {_rows(seeded)["snap-1"]["resource_no"]}


def test_a_kind_whose_tags_are_not_read_is_not_called_silent(seeded):
    _sweep(seeded, _resource("fn", "function"))
    assert _sweep(seeded, _resource("fn", "function", {})).silent == frozenset()


def test_a_keep_tag_beside_a_date_is_listed(seeded):
    result = _sweep(seeded, _resource(tags=_tags(keep="true")), _resource("i-2"), _resource("i-3", tags=_tags(keep="true", env="prod")))
    assert result.keep_tagged == {_rows(seeded)["i-1"]["resource_no"]}


def test_a_keep_recorded_while_reading_is_not_undone(seeded):
    class Changing(Cloud):
        def list_inventory(self, kinds=None):
            if SWEEP_KINDS[-1] in kinds:                 # 옛 태그를 읽은 뒤 다른 코드가 「유지」를 적었다
                _record(seeded, _tags("", keep="true"))
            return super().list_inventory(kinds)
    _sweep_cloud(seeded, Changing(_resource()))
    row = _rows(seeded)["i-1"]
    assert row["expires_at"] is None and row["kept_at"] is not None


def test_one_bad_resource_does_not_stop_the_sweep(seeded):
    result = _sweep(seeded, _resource(" i-bad"), _resource("i-2"))
    assert result.failed == ("instance: i-bad",)
    assert _rows(seeded)["i-2"]["expires_at"] == "2027-01-08T15:00:00+00:00"


def test_a_registered_plan_stays_and_the_expiry_is_still_filled(seeded):
    with seeded.transaction() as tx:
        tx.insert("plan_owners", plan_id="plan-2", github_id=1, team_id="t1", cloud_account_id="acc", is_migrated=0)
    _sweep(seeded, _resource(tags={"provision-id": "plan-1"}))
    assert _rows(seeded)["i-1"]["expires_at"] is None
    result = _sweep(seeded, _resource(tags=_tags(plan="plan-2")))
    row = _rows(seeded)["i-1"]
    assert (row["plan_id"], row["expires_at"], result.failed) == ("plan-1", "2027-01-08T15:00:00+00:00", ())


def test_a_resource_registered_during_the_sweep_is_not_gone(seeded):
    class Busy(Cloud):
        def list_inventory(self, kinds=None):
            if "volume" in kinds:                            # 서버 목록을 읽은 뒤 새 서버가 등록된다
                _record(seeded, _tags(plan="plan-unknown"), resource_id="i-new")
            return super().list_inventory(kinds)
    _sweep(seeded, _resource("i-old"))
    result = _sweep_cloud(seeded, Busy())
    rows = _rows(seeded)
    assert result.gone == {rows["i-old"]["resource_no"]}
    assert result.without_team == (rows["i-new"]["resource_no"],)


def test_only_the_kinds_that_were_not_read_are_held(seeded):
    _sweep(seeded, _resource(), _resource("i-prod"), _resource("vol-1", "volume"), _resource("vol-gone", "volume"))
    result = _sweep(seeded, _resource(), _resource("i-prod", tags=_tags(env="prod")), _resource("vol-1", "volume"), denied=("instance",))
    number = {name: row["resource_no"] for name, row in _rows(seeded).items()}
    assert result.unread == {number["i-1"], number["i-prod"]}
    assert result.leave_out == {number["i-1"], number["i-prod"], number["vol-gone"]}
    again = _sweep(seeded, _resource(), _resource("i-prod", tags=_tags(env="prod")), _resource("vol-1", "volume"))
    assert again.unread == frozenset() and again.leave_out == {number["i-prod"], number["vol-gone"]}


def test_an_error_the_adapter_does_not_translate_stops_only_that_kind(seeded):
    class Expired(Cloud):
        def list_inventory(self, kinds=None):
            if "instance" in kinds:
                raise RuntimeError("ExpiredToken")           # `Boto3Cloud`는 변환표에 없는 `ClientError`를 그대로 낸다
            return super().list_inventory(kinds)
    _sweep(seeded, _resource())
    result = _sweep_cloud(seeded, Expired(_resource("vol-1", "volume")))
    assert result.unchecked == (("instance", "RuntimeError"),) and result.gone == frozenset()
    assert _rows(seeded)["vol-1"]["expires_at"] == "2027-01-08T15:00:00+00:00"


@pytest.mark.parametrize("change", ["connection_version = 2", "disconnected_at = '2027-01-08T01:00:00+00:00'", "check_result = NULL"])
def test_nothing_is_written_when_the_connection_changed_while_reading(seeded, change):
    class Changing(Cloud):
        def list_inventory(self, kinds=None):
            if SWEEP_KINDS[-1] in kinds:                     # 마지막 종류를 읽는 동안 연결이 바뀐다
                with seeded.transaction() as tx:
                    tx.execute(f"UPDATE cloud_accounts SET {change} WHERE cloud_account_id = 'acc'")
            return super().list_inventory(kinds)
    _sweep(seeded, _resource())
    before = _rows(seeded)
    changed = Changing(_resource(tags=_tags("2027-01-20")), _resource("i-2"),
                       _resource("vol-1", "volume", {"provision-id": "plan-1"}), denied=("role",))
    result = _sweep_cloud(seeded, changed)
    assert _rows(seeded) == before
    held = frozenset({before["i-1"]["resource_no"]})
    assert result == Sweep(counts=result.counts, unchecked=(("role", "AccessDenied"),), discarded=True, unread=held)
    assert result.leave_out == held                          # 지금 태그를 모르므로 옛 만료일로 알리지 않는다
    assert dict(result.counts) == {kind: {"instance": 2, "volume": 1}.get(kind, 0) for kind in SWEEP_KINDS if kind != "role"}


def test_the_connection_check_and_every_write_share_one_transaction(seeded, monkeypatch):
    opened = []
    real = seeded.transaction
    monkeypatch.setattr(seeded, "transaction", lambda: opened.append(1) or real())
    _sweep(seeded, _resource(), _resource("vol-1", "volume", {"provision-id": "plan-1"}), _resource("role-1", "role"))
    assert len(opened) == 4                                  # 차례 잡기, 읽기 전, 확인과 저장, 차례 놓기


def test_a_slow_sweep_does_not_undo_a_date_recorded_meanwhile(seeded):
    _sweep(seeded, _resource())

    class Slow(Cloud):
        def list_inventory(self, kinds=None):
            if "volume" in kinds:                            # 서버를 읽은 뒤 다른 코드가 새 날짜를 적는다
                for resource_id in ("i-1", "i-new"):
                    _record(seeded, _tags("2027-02-01"), resource_id=resource_id)
            return super().list_inventory(kinds)
    result = _sweep_cloud(seeded, Slow(_resource(), _resource("i-new")))
    rows = _rows(seeded)
    assert [rows[i]["expires_at"] for i in ("i-1", "i-new")] == ["2027-02-01T15:00:00+00:00"] * 2
    assert set(result.different) == {rows["i-1"]["resource_no"], rows["i-new"]["resource_no"]}


class Overlap(Cloud):
    """서버를 읽은 뒤 `during`을 부른다. 같은 계정을 겹쳐 읽는 상황을 만든다."""

    def __init__(self, during, *resources):
        super().__init__(*resources)
        self.during = during

    def list_inventory(self, kinds=None):
        if "volume" in kinds:
            self.during()
        return super().list_inventory(kinds)


@pytest.mark.parametrize("first", ["2027-01-08", "2027-01-20"])
def test_one_account_is_read_by_one_sweep_at_a_time(seeded, first):
    _sweep(seeded, _resource())
    second = []
    _sweep_cloud(seeded, Overlap(lambda: second.append(_sweep(seeded, _resource(tags=_tags("2027-02-01")), _resource("i-2"))),
                                 _resource(tags=_tags(first))))
    held = frozenset({_rows(seeded)["i-1"]["resource_no"]})
    assert second == [Sweep(busy=True, unread=held)] and set(_rows(seeded)) == {"i-1"}
    _sweep(seeded, _resource(tags=_tags("2027-02-01")))      # 앞 실행이 끝나면 바로 읽고, 나중에 읽은 날짜가 남는다
    assert _rows(seeded)["i-1"]["expires_at"] == "2027-02-01T15:00:00+00:00"


@pytest.mark.parametrize("latest", ["2027-01-08", "2027-02-01"])
def test_a_sweep_that_lost_its_turn_writes_nothing(seeded, latest):
    _sweep(seeded, _resource())
    later = NOW + timedelta(minutes=30)
    second = []
    stale = Overlap(lambda: second.append(_sweep(seeded, _resource(tags=_tags(latest)), now=later)),
                    _resource(tags=_tags("2027-01-20")), _resource("i-2"))
    result = _sweep_cloud(seeded, stale)
    held = frozenset({_rows(seeded)["i-1"]["resource_no"]})
    assert result == Sweep(counts=result.counts, discarded=True, unread=held) and not second[0].busy and not second[0].discarded
    assert set(_rows(seeded)) == {"i-1"} and _rows(seeded)["i-1"]["expires_at"] == f"{latest}T15:00:00+00:00"


def test_a_sweep_that_lost_its_turn_does_not_end_the_next_one(seeded):
    def take_over():
        with seeded.transaction() as tx:
            tx.execute("UPDATE bot_lease SET holder_token = 'next'")
    assert _sweep_cloud(seeded, Overlap(take_over, _resource())).discarded
    with seeded.transaction() as tx:
        assert [r["holder_token"] for r in tx.all("SELECT holder_token FROM bot_lease")] == ["next"]
    assert _sweep(seeded, _resource()).busy and _rows(seeded) == {}


def test_a_turn_that_ends_while_it_is_taken_over_is_still_taken(seeded, monkeypatch):
    old = expiry_sweep._take_turn(seeded, "turn", NOW)
    real, opened = seeded.transaction, []

    def transaction():
        opened.append(1)
        if len(opened) == 2:                                 # 행 추가가 실패한 뒤, 주인을 바꾸기 전에 앞 실행이 끝난다
            expiry_sweep._end_turn(SimpleNamespace(transaction=real), "turn", old)
        return real()
    monkeypatch.setattr(seeded, "transaction", transaction)
    assert expiry_sweep._take_turn(seeded, "turn", NOW + timedelta(minutes=30)) not in (None, old)
    assert len(opened) == 2


def test_a_failed_save_gives_the_turn_back(seeded, monkeypatch):
    real = expiry_sweep._write

    def broken(*args):
        raise RuntimeError("deadlock")
    monkeypatch.setattr(expiry_sweep, "_write", broken)
    with pytest.raises(RuntimeError):
        _sweep(seeded, _resource())
    monkeypatch.setattr(expiry_sweep, "_write", real)
    assert not _sweep(seeded, _resource()).busy and set(_rows(seeded)) == {"i-1"}


def test_a_date_without_a_next_day_does_not_stop_the_sweep(seeded):
    result = _sweep(seeded, _resource(tags=_tags("9999-12-31")), _resource("i-2"))
    assert result.failed == ("instance:i-1",)
    rows = _rows(seeded)
    assert rows["i-1"]["expires_at"] is None and rows["i-2"]["expires_at"] == "2027-01-08T15:00:00+00:00"


def test_the_sweep_reads_functions_and_databases():
    assert {"function", "db_instance", "db_snapshot"} <= set(SWEEP_KINDS)


# ---------- 만료일을 모르는 자원의 등록 ----------
def _backup():
    return Snapshot("snap-1", {"env": "test", "cleanup-request-id": "bk-1"}, NOW, volume_id="vol-1")


def test_the_sweep_registers_what_has_no_expiry_with_its_plan(seeded):
    disk = Volume("vol-1", {"env": "test", "provision-id": "plan-1"}, NOW)
    result = _sweep(seeded, _backup(), disk, _resource("role-1", "role", {"provision-id": "plan-1"}), _resource("i-9", tags={"a": "b"}))
    rows = _rows(seeded)
    assert {k: (r["plan_id"], r["location"], r["expires_at"]) for k, r in rows.items()} == {
        "vol-1": ("plan-1", "ap-northeast-2", None), "snap-1": ("plan-1", "ap-northeast-2", None), "role-1": ("plan-1", "global", None)}
    assert set(result.without_expiry) == {("volume", "vol-1"), ("role", "role-1"), ("instance", "i-9")}
    assert result.without_plan == (("instance", "i-9"),)
    assert (result.unregistered, result.without_team, result.gone) == ((), (), frozenset())


def test_a_kind_that_cannot_be_read_does_not_stop_the_registration(seeded):
    result = _sweep(seeded, _resource("vol-1", "volume", {"provision-id": "plan-1"}), denied=("instance", "role"))
    assert [kind for kind, _ in result.unchecked] == ["instance", "role"] and result.unregistered == ()
    assert _rows(seeded)["vol-1"]["plan_id"] == "plan-1"


def test_a_stopped_registration_leaves_the_expiry_and_gone_results(seeded):
    _sweep(seeded, _resource("i-gone"))
    result = _sweep(seeded, _resource(" i-bad", tags={"provision-id": "plan-1"}), _resource("fn", "function"),
                    _resource("role-1", "role", {"provision-id": "plan-1"}))
    rows = _rows(seeded)
    assert result.unregistered == ("ap-northeast-2",)
    assert rows["fn"]["expires_at"] == "2027-01-08T15:00:00+00:00"
    assert result.gone == {rows["i-gone"]["resource_no"]}
    assert rows["role-1"]["plan_id"] == "plan-1" and result.without_expiry == (("role", "role-1"),)     # 다른 위치는 계속한다


def test_a_plan_without_an_account_is_not_joined_by_the_sweep(seeded):
    result = _sweep(seeded, _resource(tags=_tags(plan="plan-old")))
    row = _rows(seeded)["i-1"]
    assert (row["plan_id"], row["expires_at"]) == (None, "2027-01-08T15:00:00+00:00")
    assert result.without_plan == (("instance", "i-1"),) and result.without_team == (row["resource_no"],)
