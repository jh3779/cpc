"""NCP 스냅샷 — 상태 판정, 멈춘 뒤에 뜬 백업의 증명(설명 필드), 서버 중지 기록(`stop_events`).

실호출은 하지 않는다(가짜 전송). 문서 근거(2026-12-22): 스냅샷 만들기 `createBlockStorageSnapshotInstance`(원본 번호 필수, 이름 3~30자, 설명 0~1000바이트, 태그 파라미터 없음),
상태 `INIT`→`CREAT`(+작업 `NULL`이 완료, `TERMT`는 삭제 중). 스냅샷의 Resource Manager 태그 지원은 문서에 없다 — 증명 정보는 설명 필드에 싣는다."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.model import Instance
from server_guard.ncp_cloud import NcpCloud, NotSent, Rejected, config_from_env
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable
from server_guard.stop_proof import INSTANCE_TAG, STARTED_TAG, backup_after_stop_hold
from test_ncp_cloud import SimulatedCloud, CLOCK, ENV, FakeNcp, Time, mutated, snapshot, storage
from test_ncp_signals import PagedAT, cloud_with, ev

T0 = datetime.fromtimestamp(CLOCK, tz=timezone.utc)
STARTED = T0 - timedelta(hours=3)
PROOF = {INSTANCE_TAG: "1", STARTED_TAG: STARTED.isoformat()}


def desc(tags: dict) -> str:
    return json.dumps({"cpc-proof": 1, "tags": tags}, separators=(",", ":"), sort_keys=True)


class SnapNcp(FakeNcp):
    """`FakeNcp`에 스냅샷 만들기를 더한다. 만든 스냅샷은 `INIT`+`CREAT`(만드는 중)으로 시작한다(문서 예시)."""

    def __init__(self):
        super().__init__()
        self.creates: list[dict[str, str]] = []
        self.next_no = 700
        self.reply: dict | None = None                    # 응답을 통째로 바꾼다

    def __call__(self, method, url, headers, timeout, body=None):
        if "/createBlockStorageSnapshotInstance" in url:
            self.mutations.append(("createBlockStorageSnapshotInstance", {}))
        return super().__call__(method, url, headers, timeout, body)

    def _createBlockStorageSnapshotInstance(self, p):
        self.creates.append(dict(p))
        if self.reply is not None:
            return self.reply
        no = str(self.next_no)
        self.next_no += 1
        row = {**snapshot(no, name=p.get("blockStorageSnapshotName", "auto"), status="INIT", op="CREAT", volume=p["originalBlockStorageInstanceNo"]),
               "blockStorageSnapshotDescription": p.get("blockStorageSnapshotDescription", "")}
        self.snaps[no] = row
        return {"createBlockStorageSnapshotInstanceResponse": {"totalRows": 1, "blockStorageSnapshotInstanceList": [row], "requestId": "r",
                                                               "returnCode": "0", "returnMessage": "success"}}


def make(**kw):
    fake = SnapNcp()
    tm = Time()
    c = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, sleep=tm.sleep, monotonic=tm.now, **kw)
    return c, fake


# ================================ ① 상태 판정 ===============================================================
@pytest.mark.parametrize("status, op, state", [
    ("CREAT", "NULL", "completed"),                       # 완료 예시(문서)
    ("INIT", "CREAT", "pending"),                         # 생성 직후 예시
    ("CREAT", "TERMT", "pending"),                        # 삭제 중 — 「사용 가능」이 아니다
    ("CREAT", "CREAT", "pending"),                        # 작업이 끝나지 않았다
    ("CREAT", "", "pending"),                             # 작업 상태가 없다 — 완료로 읽지 않는다
    ("CREAT", "WEIRD", "pending"),
    ("WEIRD", "NULL", "error"),
    ("", "NULL", "error"),
])
def test_only_an_available_snapshot_with_no_operation_running_counts_as_completed(status, op, state):
    c, fake = make()
    row = snapshot(900, volume=6, status=status, op=op or "NULL")
    if not op:
        del row["blockStorageSnapshotInstanceOperation"]
    fake.snaps["900"] = row
    assert [s.state for s in c.list_snapshots("6")] == [state]


def test_a_snapshot_being_deleted_is_not_a_backup_the_verifier_would_pick():
    c, fake = make()
    fake.snaps["900"] = snapshot(900, volume=6, status="CREAT", op="TERMT")
    from server_guard.backup import BackupVerifier
    assert BackupVerifier(c, lambda: T0).status("6") is None


# ================================ ② 설명 필드의 증명 읽기 ====================================================
def read_tags(description):
    c, fake = make()
    row = snapshot(900, volume=6)
    if description is not None:
        row["blockStorageSnapshotDescription"] = description
    fake.snaps["900"] = row
    return c.list_snapshots("6")[0].tags


def test_the_proof_in_the_description_becomes_the_snapshots_tags():
    assert read_tags(desc({**PROOF, "cleanup-request-id": "req-1"})) == {**PROOF, "cleanup-request-id": "req-1"}


def test_only_the_proof_keys_are_read_so_a_description_cannot_claim_a_scope_or_keep_tag():
    got = read_tags(desc({**PROOF, "env": "test", "keep": "true", "other": "x"}))
    assert got == PROOF                                                                  # 범위 키·보존 표시는 설명으로 주장할 수 없다


@pytest.mark.parametrize("bad", [
    None, "", "plain text", "{", "[]", "null", "5", json.dumps({"cpc-proof": 2, "tags": PROOF}), json.dumps({"tags": PROOF}),
    json.dumps({"cpc-proof": 1}), json.dumps({"cpc-proof": 1, "tags": "x"}), json.dumps({"cpc-proof": 1, "tags": [PROOF]}),
])
def test_anything_that_is_not_our_proof_reads_as_no_tags(bad):
    assert read_tags(bad) == {}


def test_values_that_are_not_short_printable_strings_are_dropped():
    got = read_tags(desc({INSTANCE_TAG: 1, STARTED_TAG: "x" * 300, "cleanup-request-id": "a\nb"}))
    assert got == {}
    assert read_tags(desc({INSTANCE_TAG: "1", STARTED_TAG: 5})) == {INSTANCE_TAG: "1"}


def test_a_description_that_is_not_a_string_reads_as_no_tags():
    assert read_tags(["x"]) == {} and read_tags({"a": 1}) == {}


def test_the_proof_never_reaches_scope_decisions_even_when_no_tag_source_is_given():
    c, fake = make()
    row = snapshot(900, volume=6)
    row["blockStorageSnapshotDescription"] = desc({**PROOF, "env": "test"})
    fake.snaps["900"] = row
    assert c.get("900", "snapshot").tags == {}                                           # `get`·목록의 스냅샷 태그는 예전처럼 비어 있다(범위 밖 = 닫힌 쪽)
    assert [r.tags for r in c.list_inventory(["snapshot"])] == [{}]


# ================================ ③ 스냅샷 만들기 ============================================================
def vol_world(name="sg-disk", op="NULL", attached="1"):
    c, fake = make()
    fake.storages["6"] = storage(6, name=name, status="ATTAC", op=op)
    if attached:
        fake.attached["6"] = attached
    return c, fake


def test_a_snapshot_is_created_with_the_exact_request_and_the_proof_in_the_description():
    c, fake = vol_world()
    sid = c.create_snapshot("6", {**PROOF, "env": "test", "cleanup-request-id": "req-1"})
    assert sid == "700" and len(fake.creates) == 1
    q = fake.creates[0]
    assert q["originalBlockStorageInstanceNo"] == "6" and "snapshotTypeCode" not in q
    name = q["blockStorageSnapshotName"]
    assert name.startswith("sg-bk-") and 3 <= len(name) <= 30 and name[0].isalpha() and name[-1].isalnum()    # 문서의 이름 규칙
    assert json.loads(q["blockStorageSnapshotDescription"]) == {"cpc-proof": 1, "tags": {**PROOF, "env": "test", "cleanup-request-id": "req-1"}}
    assert len(q["blockStorageSnapshotDescription"].encode()) <= 1000                       # 문서: 0~1000바이트
    assert mutated(fake) == ["createBlockStorageSnapshotInstance"]


def test_the_created_snapshot_reads_back_pending_with_its_proof_and_the_idempotency_tag():
    c, fake = vol_world()
    c.create_snapshot("6", {**PROOF, "env": "test", "cleanup-request-id": "req-1"})
    got = c.list_snapshots("6")
    assert [(s.id, s.state, s.volume_id) for s in got] == [("700", "pending", "6")]
    assert got[0].tags == {**PROOF, "cleanup-request-id": "req-1"}                          # 코어의 `ensure_snapshot`이 요청 태그로 중복을 막는다


def test_without_tags_no_description_is_sent():
    c, fake = vol_world()
    c.create_snapshot("6")
    c.create_snapshot("6", {})
    assert all("blockStorageSnapshotDescription" not in q for q in fake.creates)


def test_the_name_is_short_enough_for_any_volume_number_and_does_not_repeat_within_a_second_only_by_accident():
    c, fake = make()
    fake.storages["123456789012345"] = storage(123456789012345, name="sg-disk")
    c.create_snapshot("123456789012345")
    name = fake.creates[0]["blockStorageSnapshotName"]
    assert len(name) <= 30 and name[-1].isalnum()


@pytest.mark.parametrize("setup", [
    lambda c, fake: fake.storages.pop("6"),                                           # 볼륨이 없다
    lambda c, fake: fake.storages["6"].update(blockStorageName="prod-disk"),         # 이름 가드(`sg-`)
    lambda c, fake: fake.storages["6"].update(blockStorageInstanceOperation={"code": "OPTMZ"}),   # 볼륨 작업 중(문서: 조작 불가)
    lambda c, fake: fake.storages["6"].pop("blockStorageInstanceOperation"),          # 작업 상태를 모른다
])
def test_a_snapshot_is_not_requested_when_the_volume_is_missing_foreign_or_busy(setup):
    c, fake = vol_world()
    setup(c, fake)
    with pytest.raises(AccessDenied):                                                   # 호출 전 거절(`NotSent`·이름 가드 모두 `AccessDenied` 계열) — 실행기가 승인을 풀 수 있다
        c.create_snapshot("6", {"cleanup-request-id": "r"})
    assert mutated(fake) == [] and fake.creates == []


@pytest.mark.parametrize("volume_id", ["", "abc", "6; drop", "1" * 21, None])
def test_a_bad_volume_id_is_refused_before_any_call(volume_id):
    c, fake = vol_world()
    with pytest.raises((NotSent, CloudUnavailable)):
        c.create_snapshot(volume_id)
    assert fake.calls == [] and fake.creates == []                                   # 조회도 나가기 전에 거절한다(잘못된 번호를 서비스에 보내지 않는다)


@pytest.mark.parametrize("tags", [["a"], {"k": 1}, {1: "v"}, {"k": "x" * 2000}, {"k": "a\nb"}, "text"])
def test_bad_tags_are_refused_before_any_call(tags):
    c, fake = vol_world()
    with pytest.raises(NotSent):
        c.create_snapshot("6", tags)
    assert fake.creates == [] and mutated(fake) == []


def test_tags_that_do_not_fit_the_description_limit_are_refused_whole_not_cut():
    c, fake = vol_world()
    many = {f"k{i}": "v" * 100 for i in range(12)}                                   # 값은 각각 짧지만 합치면 문서 한도(1000바이트)를 넘는다
    with pytest.raises(NotSent):
        c.create_snapshot("6", many)
    assert fake.creates == [] and mutated(fake) == []
    fits = {f"k{i}": "v" * 20 for i in range(5)}
    c.create_snapshot("6", fits)
    assert json.loads(fake.creates[0]["blockStorageSnapshotDescription"])["tags"] == fits


def test_a_service_rejection_is_a_plain_refusal_and_an_unclear_answer_is_an_unknown_outcome():
    c, fake = vol_world()
    fake.fail["createBlockStorageSnapshotInstance"] = (400, {"responseError": {"returnCode": "1100001"}})
    with pytest.raises(Rejected):
        c.create_snapshot("6", PROOF)
    for status in (500, 429):
        c2, fake2 = vol_world()
        fake2.fail["createBlockStorageSnapshotInstance"] = (status, {})
        with pytest.raises(CloudTimeout):                                             # 나갔을 수 있다 — 다시 시도하는 쪽(`ensure_snapshot`)이 요청 태그로 재조회한다
            c2.create_snapshot("6", PROOF)
    c3, fake3 = vol_world()
    fake3.net_error.add("createBlockStorageSnapshotInstance")
    with pytest.raises(CloudTimeout):
        c3.create_snapshot("6", PROOF)


@pytest.mark.parametrize("reply", [
    {},                                                                               # 본문 없음
    {"createBlockStorageSnapshotInstanceResponse": {"returnCode": "0", "blockStorageSnapshotInstanceList": []}},
    {"createBlockStorageSnapshotInstanceResponse": {"returnCode": "0", "blockStorageSnapshotInstanceList": [{"x": 1}]}},
    {"createBlockStorageSnapshotInstanceResponse": {"returnCode": "0", "blockStorageSnapshotInstanceList": [
        {"blockStorageSnapshotInstanceNo": "abc", "originalBlockStorageInstanceNo": "6"}]}},                # 번호가 숫자가 아니다
    {"createBlockStorageSnapshotInstanceResponse": {"returnCode": "0", "blockStorageSnapshotInstanceList": [
        {"blockStorageSnapshotInstanceNo": "701", "originalBlockStorageInstanceNo": "999"}]}},              # 다른 볼륨의 스냅샷이다
    {"createBlockStorageSnapshotInstanceResponse": {"returnCode": "0", "blockStorageSnapshotInstanceList": [
        {"blockStorageSnapshotInstanceNo": "701", "originalBlockStorageInstanceNo": "6"},
        {"blockStorageSnapshotInstanceNo": "702", "originalBlockStorageInstanceNo": "6"}]}},                # 하나여야 한다
])
def test_an_accepted_call_whose_answer_does_not_name_exactly_our_snapshot_is_an_unknown_outcome(reply):
    c, fake = vol_world()
    fake.reply = reply
    with pytest.raises(CloudTimeout):                                                 # 접수됐을 수 있다 — 성공으로도 「호출 없음」으로도 읽지 않는다
        c.create_snapshot("6", PROOF)
    assert len(fake.creates) == 1


def test_a_snapshot_row_without_an_original_volume_number_is_accepted_by_its_own_number():
    c, fake = vol_world()
    fake.reply = {"createBlockStorageSnapshotInstanceResponse": {"returnCode": "0", "blockStorageSnapshotInstanceList": [
        {"blockStorageSnapshotInstanceNo": "701"}]}}
    assert c.create_snapshot("6", PROOF) == "701"


def test_creating_a_snapshot_never_touches_other_resources():
    c, fake = vol_world()
    c.create_snapshot("6", PROOF)
    assert {op for op, _ in fake.calls} <= {"getBlockStorageInstanceList", "createBlockStorageSnapshotInstance", "getBlockStorageSnapshotInstanceList"}
    assert mutated(fake) == ["createBlockStorageSnapshotInstance"]


def test_the_stop_proof_tags_round_trip_through_the_description_exactly():
    c, fake = vol_world()
    c.create_snapshot("6", PROOF)
    assert c.list_snapshots("6")[0].tags == PROOF


# ================================ ④ 서버 중지 기록(`stop_events`) ============================================
STOP = "Shutdown Server Instance"


def at_cloud(rows):
    return cloud_with(PagedAT(rows))[0]


def test_stop_events_are_the_successful_shutdown_records_after_the_start_oldest_first():
    c = at_cloud([ev(1, STARTED + timedelta(minutes=50), name=STOP, source="API", user="SUB", result="SUCCESS"),
                  ev(1, STARTED + timedelta(minutes=10), name=STOP, source="CONSOLE", result="SUCCESS")])
    got = c.stop_events("1", STARTED)
    assert [(e.name, e.resource_id) for e in got] == [(STOP, "1"), (STOP, "1")]
    assert got[0].time < got[1].time


def test_other_events_failed_shutdowns_and_earlier_ones_are_not_stop_records():
    c = at_cloud([ev(1, STARTED + timedelta(minutes=5), name="Start Server Instance", source="API"),
                  ev(1, STARTED + timedelta(minutes=6), name="Access Server Connect Console", source="CONSOLE"),
                  ev(1, STARTED + timedelta(minutes=7), name=STOP, result="FAIL"),
                  ev(1, STARTED + timedelta(minutes=8), name=STOP, result=None),
                  ev(1, STARTED - timedelta(minutes=8), name=STOP, result="SUCCESS")])
    assert c.stop_events("1", STARTED) == []                                         # 성공이라고 읽을 수 있는 중지 기록만 센다(닫힌 쪽)


def test_a_system_shutdown_is_still_a_shutdown_record():
    c = at_cloud([ev(1, STARTED + timedelta(minutes=5), name=STOP, source="SYSTEM", user="SYSTEM", result="SUCCESS")])
    assert len(c.stop_events("1", STARTED)) == 1                                     # 접속 신호와 달리 「멈췄다」는 증거이므로 출처를 가리지 않는다


def test_stop_events_fail_closed_like_access_events():
    with pytest.raises(CloudUnavailable, match="activity_source_missing"):
        cloud_with(None)[0].stop_events("1", STARTED)
    at = PagedAT([ev(2, STARTED + timedelta(minutes=5), name=STOP)])
    at.ignore_filter = True
    with pytest.raises(CloudUnavailable, match="filter_ignored"):
        cloud_with(at)[0].stop_events("1", STARTED)
    with pytest.raises(CloudUnavailable, match="history_window"):
        at_cloud([]).stop_events("1", T0 - timedelta(days=120))
    with pytest.raises(CloudUnavailable, match="bad_time"):
        at_cloud([]).stop_events("1", datetime(2026, 1, 1))
    with pytest.raises(CloudUnavailable, match="bad_id"):
        at_cloud([]).stop_events("x", STARTED)


# ================================ ⑤ 멈춘 뒤에 뜬 백업의 증명(게이트 쪽 규칙과 맞춘다) ==============================
def stopped_instance():
    return Instance(id="1", tags={}, created_at=T0 - timedelta(days=1), state="stopped", last_started_at=STARTED, volume_ids=["6"])


def proof_world(*, snapshot_at, stop_at=STARTED + timedelta(minutes=30), tags=None, with_stop=True):
    rows = [ev(1, stop_at, name=STOP, source="API", user="SUB", result="SUCCESS")] if with_stop else []
    fake = SnapNcp()
    c, _, _ = cloud_with(PagedAT(rows), fake=fake)
    fake.snaps["900"] = {**snapshot(900, volume=6, created=snapshot_at.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S+0900")),
                                 "blockStorageSnapshotDescription": desc(PROOF if tags is None else tags)}
    return c


def test_a_backup_taken_after_the_recorded_stop_with_matching_tags_is_proven():
    c = proof_world(snapshot_at=STARTED + timedelta(minutes=45))
    assert backup_after_stop_hold(c, stopped_instance(), {"6": "900"}) is None


def test_a_backup_taken_before_the_stop_is_not_proven():
    c = proof_world(snapshot_at=STARTED + timedelta(minutes=10))
    assert backup_after_stop_hold(c, stopped_instance(), {"6": "900"}) == "backup_not_after_stop"


@pytest.mark.parametrize("tags", [{}, {INSTANCE_TAG: "1"}, {INSTANCE_TAG: "2", STARTED_TAG: STARTED.isoformat()},
                                  {INSTANCE_TAG: "1", STARTED_TAG: (STARTED + timedelta(hours=1)).isoformat()}])
def test_a_backup_without_the_matching_proof_tags_is_not_proven(tags):
    c = proof_world(snapshot_at=STARTED + timedelta(minutes=45), tags=tags)
    assert backup_after_stop_hold(c, stopped_instance(), {"6": "900"}) == "backup_not_after_stop"


def test_without_a_stop_record_the_backup_is_held():
    c = proof_world(snapshot_at=STARTED + timedelta(minutes=45), with_stop=False)
    assert backup_after_stop_hold(c, stopped_instance(), {"6": "900"}) == "stop_record_missing"


@pytest.mark.parametrize("status", [404, 408, 429, 500])
def test_timeout_never_creates_a_second_snapshot(status):
    c, fake = vol_world()
    op = "createBlockStorageSnapshotInstance"
    fake.fail[op] = (status, {"responseError": {"returnCode": "400"}})
    with pytest.raises(CloudTimeout):
        c.create_snapshot("6", PROOF)
    fake.fail.clear()
    with pytest.raises(CloudTimeout):
        c.create_snapshot("6", PROOF)
    assert sum(o == op for o, _ in fake.mutations) == 1


def test_real_transport_refuses_unverified_account_before_network(monkeypatch):
    from server_guard import ncp_cloud as ncp
    monkeypatch.setattr(ncp._OPENER, "open", lambda *a, **kw: pytest.fail("network"))
    c = NcpCloud(config_from_env(ENV))
    with pytest.raises(ncp.NotSent):
        c.probe("stopServerInstances")
    with pytest.raises(ncp.NotSent):
        ncp.http_transport("POST", ncp.RM_HOST + ncp.RM_TAGS, {}, 1)
    with pytest.raises(ncp.NotSent):
        ncp.http_transport("GET", ncp.HOST + ncp.VSERVER + "/createBlockStorageInstance", {}, 1)


def test_executor_reconciles_a_late_snapshot_after_408_without_resending():
    from server_guard.executor import ensure_snapshot

    class DelayedSnapshot(SnapNcp):
        reads_after_create = 0

        def __call__(self, method, url, headers, timeout, body=None):
            status, data = super().__call__(method, url, headers, timeout, body)
            if "/createBlockStorageSnapshotInstance" in url and len(self.creates) == 1:
                return 408, {}
            if "/getBlockStorageSnapshotInstanceList" in url and self.creates:
                self.reads_after_create += 1
                if self.reads_after_create == 1:
                    return 200, {"getBlockStorageSnapshotInstanceListResponse": {
                        "returnCode": "0", "totalRows": 0, "blockStorageSnapshotInstanceList": []}}
            return status, data

    fake = DelayedSnapshot()
    fake.storages["6"] = storage(6, name="sg-disk")
    cloud = SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK)
    assert ensure_snapshot(cloud, "6", "req-late") == "700"
    assert fake.reads_after_create >= 2
    assert len(fake.creates) == 1

    assert ensure_snapshot(cloud, "6", "req-late") == "700"
    assert ensure_snapshot(cloud, "6", "req-next") == "701"
    assert len(fake.creates) == 2


@pytest.mark.parametrize("evidence", ["missing", "wrong_request", "wrong_volume", "ambiguous", "no_request"])
def test_unknown_create_still_blocks_new_request_without_unique_evidence(evidence):
    cloud, fake = vol_world()
    op = "createBlockStorageSnapshotInstance"
    fake.fail[op] = (408, {})
    with pytest.raises(CloudTimeout):
        cloud.create_snapshot("6", {} if evidence == "no_request" else {"cleanup-request-id": "first"})
    fake.fail.clear()
    if evidence != "missing":
        for no in ([700, 701] if evidence == "ambiguous" else [700]):
            req = "other" if evidence == "wrong_request" else "first"
            row = snapshot(no, volume=7 if evidence == "wrong_volume" else 6)
            row["blockStorageSnapshotDescription"] = json.dumps({"cpc-proof": 1, "tags": {"cleanup-request-id": req}})
            fake.snaps[str(no)] = row
    with pytest.raises(CloudTimeout, match="previous_create_unknown"):
        cloud.create_snapshot("6", {"cleanup-request-id": "next"})
    assert sum(o == op for o, _ in fake.mutations) == 1


def test_concurrent_reconciliation_allows_only_one_new_create(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    cloud, fake = vol_world()
    op = "createBlockStorageSnapshotInstance"
    fake.fail[op] = (408, {})
    with pytest.raises(CloudTimeout):
        cloud.create_snapshot("6", {"cleanup-request-id": "first"})
    fake.fail.clear()
    row = snapshot(699, volume=6)
    row["blockStorageSnapshotDescription"] = json.dumps({"cpc-proof": 1, "tags": {"cleanup-request-id": "first"}})
    fake.snaps["699"] = row
    original = cloud.list_snapshots
    barrier = Barrier(2, timeout=5)

    def same_evidence(volume_id):
        rows = original(volume_id)
        barrier.wait()
        return rows

    def attempt(request):
        try:
            return cloud.create_snapshot("6", {"cleanup-request-id": request})
        except CloudTimeout as exc:
            return str(exc)

    monkeypatch.setattr(cloud, "list_snapshots", same_evidence)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["next-a", "next-b"]))
    assert sorted(results) == ["700", "previous_create_unknown"]
    assert len(fake.creates) == 1


@pytest.mark.parametrize("result", ["timeout", "success", "lost"])
def test_persistent_snapshot_claim_survives_a_new_adapter(tmp_path, result):
    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "journal"
    _, fake = vol_world()

    def reopen(run):
        journal = SnapshotJournal(path, run=run, plan="p")
        return SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK, snapshot_journal=journal)

    op = "createBlockStorageSnapshotInstance"
    cloud = reopen("one")
    proof = {"cleanup-request-id": "r"}
    if result == "success":
        assert cloud.create_snapshot("6", proof) == "700"
    else:
        if result == "timeout":
            fake.fail[op] = (408, {})
        else:
            fake.reply = {}
        with pytest.raises(CloudTimeout):
            cloud.create_snapshot("6", proof)
        fake.fail.clear()
        fake.reply = None
        with pytest.raises(CloudTimeout):
            reopen("other").create_snapshot("6", {"cleanup-request-id": "another"})
    with pytest.raises(CloudTimeout):
        reopen("one").create_snapshot("6", proof)
    assert sum(o == op for o, _ in fake.mutations) == 1


def test_foreign_run_cannot_release_a_snapshot_claim(tmp_path):
    from server_guard.snapshot_journal import SnapshotJournal
    first = SnapshotJournal(tmp_path / "log", run="one", plan="a")
    first.reserve("v", "req")
    second = SnapshotJournal(tmp_path / "log", run="two", plan="a")
    with pytest.raises(CloudTimeout):
        second.finish("v", "req", receipt="fake")
    with pytest.raises(CloudTimeout):
        second.reserve("v", "next")


# ================================ 저널 경로: 거절 뒤 재시도 · 영수증 · 요청 ID ================================================
# 불변 조건 — ① 한 볼륨의 미확정 선점은 하나다 ② 미확정이거나 접수된 요청 ID는 다시 보내지 않는다 ③ 선점은 잡은 실행·계획만 푼다
# ④ 공급자가 명시적으로 거절한 요청은 아무것도 만들지 않았으므로, 같은 볼륨·같은 계획이 같은 요청 ID로 다시 선점할 수 있다(#455 리뷰).
SNAPSHOT_OP = "createBlockStorageSnapshotInstance"
REFUSED = (400, {"responseError": {"returnCode": "1100001"}})


def journal_world(tmp_path):
    """같은 저널 파일을 여는 어댑터를 필요한 만큼 새로 만든다(재시작한 프로세스를 흉내 낸다)."""
    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "journal"
    _, fake = vol_world()

    def reopen(run="one", plan="p"):
        return SimulatedCloud(config_from_env(ENV), transport=fake, clock=lambda: CLOCK,
                              snapshot_journal=SnapshotJournal(path, run=run, plan=plan))
    return reopen, fake, path


def journal_rows(path) -> dict[str, tuple]:
    """요청 ID → (볼륨, 실행, 계획, 상태, 영수증). 저널 파일에 남은 그대로 읽는다."""
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(path)) as db:
        return {row[0]: row[1:] for row in db.execute("SELECT request, volume, run, plan, state, receipt FROM snapshot_calls")}


def sent(fake) -> int:
    return sum(op == SNAPSHOT_OP for op, _ in fake.mutations)


@pytest.mark.parametrize("retry_run", ["one", "two"])        # 같은 실행의 재시도 · 재시작한 뒤의 새 실행
def test_journal_refused_request_is_sent_again_with_the_same_request_id(tmp_path, retry_run):
    reopen, fake, path = journal_world(tmp_path)
    proof = {"cleanup-request-id": "r"}
    fake.fail[SNAPSHOT_OP] = REFUSED
    with pytest.raises(Rejected):
        reopen("one").create_snapshot("6", proof)
    assert journal_rows(path) == {"r": ("6", "one", "p", "rejected", None)}
    fake.fail.clear()                                         # 거절 원인(권한 등)을 고친 뒤
    assert reopen(retry_run).create_snapshot("6", proof) == "700"
    assert journal_rows(path) == {"r": ("6", retry_run, "p", "accepted", "700")}
    with pytest.raises(CloudTimeout):                         # 접수된 요청 ID는 다시 보내지 않는다
        reopen(retry_run).create_snapshot("6", proof)
    assert sent(fake) == 2 and len(fake.creates) == 1


def test_journal_refusal_releases_the_volume_for_another_request(tmp_path):
    reopen, fake, path = journal_world(tmp_path)
    fake.fail[SNAPSHOT_OP] = REFUSED
    with pytest.raises(Rejected):
        reopen().create_snapshot("6", {"cleanup-request-id": "first"})
    fake.fail.clear()
    assert reopen("two").create_snapshot("6", {"cleanup-request-id": "next"}) == "700"   # 거절은 선점을 남기지 않는다
    assert journal_rows(path) == {"first": ("6", "one", "p", "rejected", None), "next": ("6", "two", "p", "accepted", "700")}


def test_journal_success_records_the_receipt_and_releases_the_volume(tmp_path):
    reopen, fake, path = journal_world(tmp_path)
    assert reopen().create_snapshot("6", {"cleanup-request-id": "first"}) == "700"
    assert journal_rows(path) == {"first": ("6", "one", "p", "accepted", "700")}          # 영수증 = 공급자가 준 스냅샷 번호
    assert reopen("two").create_snapshot("6", {"cleanup-request-id": "next"}) == "701"    # 접수가 확인되면 다음 요청을 막지 않는다
    assert sent(fake) == 2


def test_journal_refused_then_lost_retry_keeps_blocking(tmp_path):
    reopen, fake, path = journal_world(tmp_path)
    proof = {"cleanup-request-id": "r"}
    fake.fail[SNAPSHOT_OP] = REFUSED
    with pytest.raises(Rejected):
        reopen().create_snapshot("6", proof)
    fake.fail[SNAPSHOT_OP] = (408, {})                        # 다시 보낸 요청의 응답이 없다
    with pytest.raises(CloudTimeout):
        reopen().create_snapshot("6", proof)
    fake.fail.clear()
    for again in (proof, {"cleanup-request-id": "next"}):     # 다시 잡은 선점도 처음 잡은 선점과 똑같이 닫힌다
        with pytest.raises(CloudTimeout):
            reopen("two").create_snapshot("6", again)
    assert journal_rows(path) == {"r": ("6", "one", "p", "unconfirmed", None)} and sent(fake) == 2


@pytest.mark.parametrize("tags", [None, {}, {"env": "test"}])
def test_journal_path_refuses_a_snapshot_without_a_request_id_before_sending(tmp_path, tags):
    reopen, fake, path = journal_world(tmp_path)
    with pytest.raises(CloudTimeout, match="snapshot_request_required"):
        reopen().create_snapshot("6", tags)
    assert sent(fake) == 0 and journal_rows(path) == {}        # 대조할 요청 ID 없이는 보내지도, 선점하지도 않는다


@pytest.mark.parametrize("request_id", [None, "", "  ", 7, b"r"])
def test_journal_reserve_requires_a_text_request_id(tmp_path, request_id):
    from server_guard.snapshot_journal import SnapshotJournal
    journal = SnapshotJournal(tmp_path / "log", run="one", plan="a")
    with pytest.raises(CloudTimeout, match="snapshot_request_required"):
        journal.reserve("v", request_id)
    assert journal_rows(tmp_path / "log") == {}


@pytest.mark.parametrize("other", ["volume", "plan"])
def test_refused_request_is_not_reclaimed_for_another_volume_or_plan(tmp_path, other):
    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "log"
    first = SnapshotJournal(path, run="one", plan="a")
    first.reserve("v", "req")
    first.finish("v", "req")
    claimant = SnapshotJournal(path, run="one", plan="b" if other == "plan" else "a")
    with pytest.raises(CloudTimeout):
        claimant.reserve("w" if other == "volume" else "v", "req")
    assert journal_rows(path) == {"req": ("v", "one", "a", "rejected", None)}             # 거절 기록을 다른 묶음으로 바꾸지 않는다


def test_reclaiming_a_refused_request_moves_the_claim_to_the_new_run(tmp_path):
    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "log"
    first = SnapshotJournal(path, run="one", plan="a")
    first.reserve("v", "req")
    first.finish("v", "req")
    second = SnapshotJournal(path, run="two", plan="a")
    second.reserve("v", "req")
    assert journal_rows(path) == {"req": ("v", "two", "a", "unconfirmed", None)}
    with pytest.raises(CloudTimeout, match="snapshot_binding_changed"):                   # 앞선 실행은 새 선점을 풀지 못한다
        first.finish("v", "req", receipt="fake")
    with pytest.raises(CloudTimeout):                                                     # 다시 잡은 동안 그 볼륨은 닫혀 있다
        first.reserve("v", "next")
    second.finish("v", "req", receipt="700")
    assert journal_rows(path) == {"req": ("v", "two", "a", "accepted", "700")}


@pytest.mark.parametrize("state", ["unconfirmed", "accepted"])
def test_unconfirmed_or_accepted_request_is_never_reclaimed(tmp_path, state):
    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "log"
    journal = SnapshotJournal(path, run="one", plan="a")
    journal.reserve("v", "req")
    if state == "accepted":
        journal.finish("v", "req", receipt="700")
    before = journal_rows(path)
    for claimant in (journal, SnapshotJournal(path, run="two", plan="a")):
        with pytest.raises(CloudTimeout):
            claimant.reserve("v", "req")
    assert journal_rows(path) == before == {"req": ("v", "one", "a", state, "700" if state == "accepted" else None)}


def test_refused_request_is_not_reclaimed_while_another_request_holds_the_volume(tmp_path):
    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "log"
    journal = SnapshotJournal(path, run="one", plan="a")
    journal.reserve("v", "refused")
    journal.finish("v", "refused")
    journal.reserve("v", "holder")                                                        # 결과를 모르는 다른 요청이 볼륨을 잡고 있다
    with pytest.raises(CloudTimeout, match="previous_create_unknown"):
        journal.reserve("v", "refused")
    assert journal_rows(path) == {"refused": ("v", "one", "a", "rejected", None), "holder": ("v", "one", "a", "unconfirmed", None)}
    journal.finish("v", "holder", receipt="700")
    journal.reserve("v", "refused")                                                       # 앞 요청의 결과가 확인된 뒤에는 다시 잡을 수 있다
    assert journal_rows(path)["refused"] == ("v", "one", "a", "unconfirmed", None)


def test_concurrent_reclaims_of_one_refused_request_leave_a_single_claim(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from server_guard.snapshot_journal import SnapshotJournal
    path = tmp_path / "log"
    first = SnapshotJournal(path, run="zero", plan="a")
    first.reserve("v", "req")
    first.finish("v", "req")
    runs = ["one", "two", "three", "four"]
    journals = {run: SnapshotJournal(path, run=run, plan="a") for run in runs}
    barrier = Barrier(len(runs), timeout=5)

    def attempt(run):
        barrier.wait()
        try:
            journals[run].reserve("v", "req")
            return run
        except CloudTimeout as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=len(runs)) as pool:
        results = list(pool.map(attempt, runs))
    winners = [r for r in results if r in runs]
    assert len(winners) == 1 and results.count("previous_create_unknown") == len(runs) - 1
    assert journal_rows(path) == {"req": ("v", winners[0], "a", "unconfirmed", None)}


def test_journal_path_does_not_release_a_lost_request_even_with_unique_evidence(tmp_path):
    """저널 경로에는 목록 대조로 미확정 요청을 푸는 길이 없다(기본 메모리 경로와 다르다 — `test_executor_reconciles_a_late_snapshot_after_408_without_resending`).
    응답이 없던 요청은 그 스냅샷이 하나로 보여도 다음 요청을 계속 막는다. 알려진 한계 목록 3절과 NCP 실행 시험 기록의 대역 시험 보충에 적은 동작이다."""
    reopen, fake, path = journal_world(tmp_path)
    fake.fail[SNAPSHOT_OP] = (408, {})
    with pytest.raises(CloudTimeout):
        reopen().create_snapshot("6", {"cleanup-request-id": "first"})
    fake.fail.clear()
    row = snapshot(699, volume=6)
    row["blockStorageSnapshotDescription"] = json.dumps({"cpc-proof": 1, "tags": {"cleanup-request-id": "first"}})
    fake.snaps["699"] = row                                                               # 그 요청의 스냅샷이 정확히 하나 보인다
    with pytest.raises(CloudTimeout, match="previous_create_unknown"):
        reopen("two").create_snapshot("6", {"cleanup-request-id": "next"})
    assert journal_rows(path) == {"first": ("6", "one", "p", "unconfirmed", None)} and sent(fake) == 1
