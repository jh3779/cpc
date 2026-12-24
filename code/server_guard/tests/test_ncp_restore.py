"""NCP 복원 확인(`start_restore_check`·`restore_check_status`) — 얕은 확인(`shallow`): 스냅샷에서 임시 볼륨을 만들어 보고, 만들어지면 지우고, 사라진 것까지 확인한다.

실호출은 하지 않는다(가짜 전송). 문서 근거(2026-12-22): `createBlockStorageInstance`에 `blockStorageSnapshotInstanceNo`를 주면 스냅샷으로 만든다. KVM은 `zoneCode`·
`blockStorageVolumeTypeCode`가 필수이고, 만들면서 서버에 붙일 수 없고, 크기는 스냅샷 크기 이상(10GB 단위)이다. XEN은 서버 번호가 필수라 붙이지 않는 확인을 할 수 없다.
이 확인이 지키는 불변 조건: ① 생성 응답에서 번호와 이름이 일치한 임시 볼륨만 정리한다 ② 지운 것이 확인되지 않으면 성공이라 하지 않고 번호를 남긴다 ③ 원본 볼륨·스냅샷은 건드리지 않는다
④ 확인할 수 없으면(모르는 것이 있으면) 호출하지 않고 실패로 돌린다."""
from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.backup import BackupVerifier
from server_guard.gate import _check_backup_restore
from server_guard.model import RestoreCheck
from server_guard.ncp_cloud import config_from_env
from server_guard.port import NotFound
from test_ncp_cloud import SimulatedCloud, CLOCK, ENV, FakeNcp, Time, mutated, snapshot, storage

GIB = 1 << 30
NOW = datetime.fromtimestamp(CLOCK, tz=timezone.utc)
CREATE = "createBlockStorageInstance"


def rich_snapshot(no=900, name="sg-bk-00000006-261222", volume=6, size=10 * GIB, vtype="SSD", hyper="KVM", **kw):
    row = snapshot(no, name=name, volume=volume, **kw)
    row["blockStorageSnapshotVolumeSize"] = size
    if vtype is not None:
        row["blockStorageVolumeType"] = {"code": vtype}
    if hyper is not None:
        row["hypervisorType"] = {"code": hyper}
    return row


class RestoreNcp(FakeNcp):
    """`FakeNcp`에 볼륨 만들기를 더한다. 만든 볼륨은 `INIT`+`CREAT`으로 시작해 몇 번 읽은 뒤 `CREAT`+`NULL`이 된다."""

    def __init__(self):
        super().__init__()
        self.creates: list[dict[str, str]] = []
        self.next_no = 8000
        self.mature_after = 2                        # 읽기 몇 번 뒤에 만들어지는가(None = 끝내 안 끝남)
        self.drop_reply = False                      # 만들었는데 응답이 유실된다
        self.delete_sticks = False                   # 지우기를 접수만 하고 끝내 안 지워진다
        self.settle_reads = 0                        # 만들어진 뒤에도 이만큼의 읽기 동안은 작업(`CREAT`)이 남아 있다
        self._maturing: dict[str, int] = {}
        self._settling: dict[str, int] = {}

    def __call__(self, method, url, headers, timeout, body=None):
        if "/" + CREATE in url:
            self.mutations.append((CREATE, dict(urllib.parse.parse_qsl(url.partition("?")[2]))))
        return super().__call__(method, url, headers, timeout, body)

    def _createBlockStorageInstance(self, p):
        self.creates.append(dict(p))
        no = str(self.next_no)
        self.next_no += 1
        row = {**storage(no, name=p.get("blockStorageName", "auto"), status="INIT", op="CREAT", size=int(p.get("blockStorageSize", 10)) * GIB),
               "zoneCode": p.get("zoneCode", "")}
        self.storages[no] = row
        if self.mature_after is not None:
            self._maturing[no] = self.mature_after
        return {"createBlockStorageInstanceResponse": {"totalRows": 1, "blockStorageInstanceList": [row], "requestId": "r", "returnCode": "0",
                                                       "returnMessage": "success"}}

    def _getBlockStorageInstanceList(self, p):
        for no in list(self._maturing):
            self._maturing[no] -= 1
            if self._maturing[no] <= 0 and no in self.storages:
                del self._maturing[no]
                self.storages[no]["blockStorageInstanceStatus"] = {"code": "CREAT"}
                self.storages[no]["blockStorageInstanceOperation"] = {"code": "CREAT" if self.settle_reads else "NULL"}
                if self.settle_reads:
                    self._settling[no] = self.settle_reads
        for no in list(self._settling):
            self._settling[no] -= 1
            if self._settling[no] <= 0 and no in self.storages:
                del self._settling[no]
                self.storages[no]["blockStorageInstanceOperation"] = {"code": "NULL"}
        return super()._getBlockStorageInstanceList(p)

    def _deleteBlockStorageInstances(self, p):
        if self.delete_sticks:
            self.storages[p["blockStorageInstanceNoList.1"]]["blockStorageInstanceOperation"] = {"code": "TERMT"}
            return self._ok("deleteBlockStorageInstances")
        return super()._deleteBlockStorageInstances(p)


class DropRestoreNcp(RestoreNcp):
    """볼륨 만들기를 처리한 뒤 응답을 잃는다(500)."""

    def __call__(self, method, url, headers, timeout, body=None):
        status, data = super().__call__(method, url, headers, timeout, body)
        if "/" + CREATE in url and self.drop_reply:
            return 500, {}
        return status, data


def world(cls=RestoreNcp, snap=None, with_volume=True):
    fake = cls()
    fake.snaps["900"] = snap or rich_snapshot()
    if with_volume:
        fake.storages["6"] = storage(6, name="sg-disk", status="ATTAC")
        fake.attached["6"] = "1"
    tm = Time()
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, sleep=tm.sleep, monotonic=tm.now)
    return c, fake


def new_volumes(fake):
    return [n for n in fake.storages if n != "6"]


def deletes(fake):
    return [p["blockStorageInstanceNoList.1"] for op, p in fake.mutations if op == "deleteBlockStorageInstances"]


def run(c):
    tid = c.start_restore_check("900")
    return c.restore_check_status(tid)


# ================================ ① 성공 경로 ================================================================
def test_a_completed_snapshot_is_restored_to_a_temp_volume_and_the_volume_is_removed_again():
    c, fake = world()
    check = run(c)
    assert check == RestoreCheck("SUCCEEDED", "shallow", "")
    assert len(fake.creates) == 1
    q = fake.creates[0]
    assert q["blockStorageSnapshotInstanceNo"] == "900" and q["zoneCode"] == "KR-1" and q["blockStorageVolumeTypeCode"] == "SSD"
    assert q["blockStorageSize"] == "10" and "serverInstanceNo" not in q                       # 문서: KVM은 만들면서 붙일 수 없다
    name = q["blockStorageName"]
    assert name.startswith("sg-rc-") and 3 <= len(name) <= 30 and name[0].isalpha() and name[-1].isalnum()
    assert new_volumes(fake) == [] and deletes(fake) == ["8000"]                                 # 만든 것만 지웠고 흔적이 없다
    assert mutated(fake) == [CREATE, "deleteBlockStorageInstances"]
    assert c.restore_leftovers == []


def test_the_original_volume_and_the_snapshot_are_never_touched():
    c, fake = world()
    run(c)
    assert "6" in fake.storages and "900" in fake.snaps
    assert {op for op, _ in fake.mutations} == {CREATE, "deleteBlockStorageInstances"}
    assert all(p.get("blockStorageInstanceNoList.1") != "6" for _, p in fake.mutations)


@pytest.mark.parametrize("size, want", [(10 * GIB, "10"), (10 * GIB + 1, "20"), (15 * GIB, "20"), (20 * GIB, "20"), (1, "10")])
def test_the_temp_volume_is_at_least_the_snapshot_size_in_ten_gb_steps(size, want):
    c, fake = world(snap=rich_snapshot(size=size))
    assert run(c).status == "SUCCEEDED"
    assert fake.creates[0]["blockStorageSize"] == want


def test_the_volume_type_comes_from_the_snapshot():
    c, fake = world(snap=rich_snapshot(vtype="CB1"))
    run(c)
    assert fake.creates[0]["blockStorageVolumeTypeCode"] == "CB1"


def test_every_check_gets_its_own_task_and_an_unknown_task_is_not_found():
    c, fake = world()
    t1, t2 = c.start_restore_check("900"), c.start_restore_check("900")
    assert t1 != t2 and c.restore_check_status(t1).status == c.restore_check_status(t2).status == "SUCCEEDED"
    assert len(fake.creates) == 2 and new_volumes(fake) == []
    with pytest.raises(NotFound):
        c.restore_check_status("task-nope")


# ================================ ② 확인할 수 없으면 호출하지 않는다 ============================================
@pytest.mark.parametrize("snap, reason", [
    (rich_snapshot(status="INIT", op="CREAT"), "snapshot_not_completed"),
    (rich_snapshot(op="TERMT"), "snapshot_not_completed"),
    (rich_snapshot(status="WEIRD"), "snapshot_not_completed"),
    (rich_snapshot(name="prod-snap"), "snapshot_name_guard"),
    (rich_snapshot(hyper=None), "hypervisor_unsupported"),
    (rich_snapshot(hyper="XEN"), "hypervisor_unsupported"),                     # XEN은 서버 번호가 필수라 붙이지 않는 확인을 못 한다
    (rich_snapshot(vtype=None), "volume_type_unknown"),
    (rich_snapshot(size=None), "size_unknown"),
    (rich_snapshot(size="big"), "size_unknown"),
    (rich_snapshot(size=-5), "size_unknown"),
    (rich_snapshot(size=0), "size_unknown"),
])
def test_a_snapshot_that_cannot_be_checked_safely_fails_without_creating_anything(snap, reason):
    c, fake = world(snap=snap)
    check = run(c)
    assert check.status == "FAILED" and check.level == "shallow" and check.reason == reason
    assert fake.creates == [] and mutated(fake) == []


def test_a_missing_snapshot_fails_without_creating_anything():
    c, fake = world()
    fake.snaps.clear()
    check = c.restore_check_status(c.start_restore_check("900"))
    assert check.status == "FAILED" and check.reason == "snapshot_missing" and fake.creates == []


@pytest.mark.parametrize("bad", ["", "abc", "9; x", "1" * 21])
def test_a_bad_snapshot_id_fails_without_any_call(bad):
    c, fake = world()
    check = c.restore_check_status(c.start_restore_check(bad))
    assert check.status == "FAILED" and check.reason == "snapshot_missing"
    assert fake.calls == [] and fake.creates == []


def test_without_the_original_volume_the_zone_is_unknown_and_nothing_is_created():
    c, fake = world(with_volume=False)
    check = run(c)
    assert check.status == "FAILED" and check.reason == "zone_unknown" and fake.creates == []


def test_an_original_volume_without_a_zone_is_the_same():
    c, fake = world()
    fake.storages["6"]["zoneCode"] = ""
    assert run(c).reason == "zone_unknown" and fake.creates == []


def test_an_unreadable_listing_fails_without_creating_anything():
    c, fake = world()
    fake.fail["getBlockStorageSnapshotInstanceList"] = (500, {})
    check = run(c)
    assert check.status == "FAILED" and check.reason == "snapshot_unreadable" and fake.creates == []


# ================================ ③ 만들기가 안 되는 경로 ======================================================
def test_a_rejected_create_fails_with_nothing_left_behind():
    c, fake = world()
    fake.fail[CREATE] = (400, {"responseError": {"returnCode": "1100001"}})
    check = run(c)
    assert check.status == "FAILED" and check.reason == "create_rejected"
    assert new_volumes(fake) == [] and deletes(fake) == [] and c.restore_leftovers == []


def test_lost_reply_does_not_delete_by_name_or_repeat_create():
    c, fake = world(cls=DropRestoreNcp)
    fake.drop_reply = True
    check = run(c)
    assert check.status == "FAILED" and check.reason == "create_unknown"                       # 만들어졌는지 응답으로는 몰랐다 — 성공으로 읽지 않는다
    assert new_volumes(fake) == ["8000"] and deletes(fake) == []
    assert c.restore_leftovers[0].startswith("name:sg-rc-")
    assert run(c).reason == "create_unknown"
    assert sum(op == CREATE for op, _ in fake.mutations) == 1


def test_a_lost_reply_for_a_volume_that_was_never_made_leaves_nothing_to_delete():
    c, fake = world(cls=DropRestoreNcp)
    fake.fail[CREATE] = (500, {})
    check = run(c)
    assert check.status == "FAILED" and check.reason == "create_unknown" and deletes(fake) == [] and c.restore_leftovers


class ForeignReplyNcp(RestoreNcp):
    """진짜 임시 볼륨을 만들고, 응답은 원본 볼륨을 가리킨다."""

    def _createBlockStorageInstance(self, p):
        super()._createBlockStorageInstance(p)
        return {"createBlockStorageInstanceResponse": {"returnCode": "0", "blockStorageInstanceList": [
            {"blockStorageInstanceNo": "6", "blockStorageName": "sg-disk"}]}}


def test_foreign_reply_never_allows_name_based_deletion():
    c, fake = world(cls=ForeignReplyNcp)
    check = run(c)
    assert check.status == "FAILED" and check.reason == "create_unknown"                        # 응답의 이름이 우리 것이 아니면 응답을 믿지 않는다
    assert "6" in fake.storages and "6" not in deletes(fake)                                     # 원본 볼륨은 건드리지 않았다
    assert deletes(fake) == [] and new_volumes(fake) == ["8000"] and c.restore_leftovers


# ================================ ④ 지우기가 안 되는 경로 — 임시 볼륨을 남기지 않거나 남긴 것을 알린다 ==================
def test_a_volume_that_is_slow_to_appear_is_still_checked_and_removed():
    c, fake = world()
    fake.mature_after = 40                                                                      # 한 번에 안 만들어진다 — 기다린 뒤 확인한다
    check = run(c)
    assert check.status == "SUCCEEDED" and new_volumes(fake) == []


def test_a_volume_whose_operation_is_still_running_is_not_yet_a_finished_restore():
    c, fake = world()
    fake.settle_reads = 5                                                                       # 상태는 `CREAT`인데 작업이 더 남아 있다
    check = run(c)
    assert check == RestoreCheck("SUCCEEDED", "shallow", "")                                    # 작업이 끝난 뒤에 확인하고 지운다(작업 중에 지우기를 보내지 않는다)
    assert new_volumes(fake) == [] and deletes(fake) == ["8000"] and c.restore_leftovers == []


def test_a_volume_that_finishes_only_after_the_wait_is_a_timeout_but_is_still_removed():
    c, fake = world()
    fake.mature_after = 200                                                                     # 첫 대기(300초 = 읽기 150번)를 넘긴 뒤 정리 대기 안에 끝난다
    check = run(c)
    assert check.status == "FAILED" and check.reason == "restore_timeout"                       # 시간 안에 확인하지 못했으니 성공이 아니다
    assert new_volumes(fake) == [] and deletes(fake) == ["8000"] and c.restore_leftovers == []


def test_a_temp_volume_that_vanished_on_its_own_gets_no_delete_call():
    c, fake = world()
    fake.mature_after = None

    orig = fake._getBlockStorageInstanceList

    def vanishing(p):
        fake.storages.pop("8000", None)                                                         # 만든 직후 콘솔에서 지워졌다
        return orig(p)
    fake._getBlockStorageInstanceList = vanishing
    check = run(c)
    assert check.status == "FAILED" and deletes(fake) == [] and c.restore_leftovers == []        # 없는 것은 지우지 않고, 남은 것도 없다


def test_a_volume_that_never_finishes_is_reported_and_its_number_is_kept():
    c, fake = world()
    fake.mature_after = None
    check = run(c)
    assert check.status == "FAILED" and check.reason == "temp_volume_left"
    assert c.restore_leftovers == ["8000"] and deletes(fake) == []                               # 만드는 중에는 지우는 호출을 보내지 않는다


def test_a_delete_that_is_never_confirmed_is_not_a_success_and_the_volume_is_listed():
    c, fake = world()
    fake.delete_sticks = True
    check = run(c)
    assert check.status == "FAILED" and check.reason == "temp_volume_left"
    assert c.restore_leftovers == ["8000"] and deletes(fake) == ["8000"]                         # 지우기는 한 번만 보냈다(다시 보내지 않는다)


def test_a_rejected_delete_is_listed_and_not_retried():
    c, fake = world()
    fake.fail["deleteBlockStorageInstances"] = (400, {"responseError": {"returnCode": "1101007"}})
    check = run(c)
    assert check.status == "FAILED" and check.reason == "temp_volume_left" and c.restore_leftovers == ["8000"]
    assert deletes(fake) == ["8000"]


def test_unresolved_leftover_blocks_another_create_and_results_are_a_copy():
    c, fake = world()
    fake.delete_sticks = True
    run(c)
    assert run(c).reason == "create_unknown"
    assert c.restore_leftovers == ["8000"]
    c.restore_leftovers.append("x")
    assert c.restore_leftovers == ["8000"]


# ================================ ⑤ 코어와의 연결 ===========================================================
def test_the_backup_verifier_drives_a_check_and_reads_it_back():
    c, fake = world()
    v = BackupVerifier(c, lambda: NOW + timedelta(hours=1))
    assert v.request("6") == "900"
    st = v.status("6")
    assert st.snapshot_id == "900" and st.check == RestoreCheck("SUCCEEDED", "shallow", "")


def test_the_gate_accepts_shallow_only_when_shallow_is_enough_and_holds_for_the_default_depth():
    made = (NOW - timedelta(hours=1)).astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S+0900")     # 신선도(24시간)에 걸리지 않게 한다
    c, fake = world(snap=rich_snapshot(created=made))
    v = BackupVerifier(c, lambda: NOW + timedelta(hours=1))
    v.request("6")
    assert _check_backup_restore(v, ["6"], timedelta(hours=24), "shallow").verdict.name == "ALLOW"
    held = _check_backup_restore(v, ["6"], timedelta(hours=24))                                    # 기본 요구는 content(D-067 ②)
    assert held.verdict.name == "HOLD" and held.code == "restore_depth_insufficient" and held.reasons == ("restore_depth_insufficient:6",)


def test_a_failed_check_denies_the_delete():
    c, fake = world(snap=rich_snapshot(hyper="XEN"))
    v = BackupVerifier(c, lambda: NOW + timedelta(hours=1))
    v.request("6")
    assert _check_backup_restore(v, ["6"], timedelta(hours=24), "shallow").verdict.name == "DENY"


def test_the_request_tag_is_not_claimed_because_this_adapter_cannot_tag_the_temp_volume():
    c, _ = world()
    assert getattr(c, "supports_restore_request_tag", False) is False


def test_lost_create_never_deletes_another_volume_with_the_same_name():
    class Collision(DropRestoreNcp):
        def _createBlockStorageInstance(self, p):
            self.storages["7000"] = storage(7000, name=p["blockStorageName"])
            return super()._createBlockStorageInstance(p)

    c, fake = world(cls=Collision)
    fake.drop_reply = True
    assert run(c).reason == "create_unknown"
    assert fake.storages["7000"]["blockStorageName"] == fake.storages["8000"]["blockStorageName"]
    assert deletes(fake) == []
