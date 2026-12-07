"""D-100 S2b — `Boto3Cloud`의 복원 검사에 `block_integrity`를 **켜는 옵션**(기본 꺼짐). 실제 AWS를 부르지 않는다(DEC-006): 얕은 검사는 moto, 블록 읽기는 대역.

지키는 것: ① 기본은 지금과 같다(켜지 않으면 블록 호출·원장 기록이 없다) ② 얕은 검사가 실패하면 블록 호출을 하지 않는다 ③ 결과는 **더 깊은 증거를 주장하지 않는다**
(`block_integrity`까지, 읽기 거부는 `shallow`로 되돌림, 상한·원장 오류는 성공이 아닌 상태) ④ 검사 단위는 `<원본 볼륨>:<스냅샷>`이고 원장 기록에 계정·리전·UTC 날짜가 남는다
⑤ 켤 때 읽기 어댑터는 이 모듈이 **총 시도 1회 클라이언트로** 만든다(임의 클라이언트를 받지 않는다 — #312 자동 리뷰) ⑥ 게이트는 이 결과로도 `content`가 없으면 삭제를 보류한다."""
from __future__ import annotations

import base64
import hashlib

import pytest
from moto import mock_aws

from server_guard.block_integrity import BUDGET_EXHAUSTED, BlockRef
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.boto3_ebs import Boto3SnapshotBlockReader
from server_guard.model import restore_depth_ok
from server_guard.port import AccessDenied, CloudTimeout
from server_guard.restore_budget import CALLS_PER_CHECK, InMemoryBudgetLedger

REGION = "ap-northeast-2"
ACCT = "111122223333"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": REGION, "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)


def _b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


class FakeReader:
    def __init__(self, n=3, *, corrupt=(), list_error=None, read_error=None):
        self.data = {i: f"block-{i}".encode() for i in range(n)}
        self.corrupt, self.list_error, self.read_error = set(corrupt), list_error, read_error
        self.calls: list[tuple[str, str]] = []

    def list_blocks(self, snapshot_id, next_token):
        self.calls.append(("list", snapshot_id))
        if self.list_error:
            raise self.list_error
        return [BlockRef(i, f"t{i}") for i in sorted(self.data)], None

    def read_block(self, snapshot_id, ref):
        self.calls.append(("read", snapshot_id))
        if self.read_error:
            raise self.read_error
        d = self.data[ref.index]
        return (b"corrupt" if ref.index in self.corrupt else d), _b64(d), "SHA256"


@pytest.fixture
def world():
    with mock_aws():
        cloud = Boto3Cloud(REGION)
        vol = cloud.ec2.create_volume(AvailabilityZone=f"{REGION}a", Size=8)["VolumeId"]
        snap = cloud.ec2.create_snapshot(VolumeId=vol)["SnapshotId"]
        yield cloud, vol, snap


def _enable(cloud, reader, ledger=None, today="2026-12-07"):
    ledger = ledger or InMemoryBudgetLedger()
    cloud.enable_block_integrity(ledger, ACCT, today=lambda: today)
    cloud._block.reader = reader
    return ledger


def test_off_by_default_the_check_stays_shallow_and_writes_nothing(world):
    cloud, vol, snap = world
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert (check.status, check.level) == ("SUCCEEDED", "shallow")


def test_enabled_a_good_snapshot_reaches_block_integrity_and_not_content(world):
    cloud, vol, snap = world
    reader, ledger = FakeReader(3), InMemoryBudgetLedger()
    _enable(cloud, reader, ledger)
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert (check.status, check.level) == ("SUCCEEDED", "block_integrity") and check.reason == "sampled=3/3"
    assert not restore_depth_ok(check.level, "content")                                      # 게이트의 기본 요구 깊이에는 여전히 못 미친다
    rows = ledger.records()
    assert {r["check_id"] for r in rows} == {f"{vol}:{snap}"}
    assert {(r["account"], r["region"], r["day"]) for r in rows} == {(ACCT, REGION, "2026-12-07")}
    assert [c[1] for c in reader.calls] == [snap] * len(reader.calls) and len(rows) == 1 + 3


def test_a_failed_shallow_check_makes_no_block_call(world, monkeypatch):
    cloud, vol, snap = world
    reader, ledger = FakeReader(3), InMemoryBudgetLedger()
    _enable(cloud, reader, ledger)
    monkeypatch.setattr(cloud.ec2, "describe_volumes", lambda **kw: {"Volumes": [{"State": "error"}]})      # 임시 볼륨이 쓸 수 없는 상태 — 얕은 검사 실패
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert check.status == "FAILED" and check.level == "shallow" and check.reason == "volume_error"
    assert reader.calls == [] and ledger.records() == []


def test_a_corrupt_block_fails_the_check(world):
    cloud, vol, snap = world
    _enable(cloud, FakeReader(3, corrupt={1}))
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert check.status == "FAILED" and check.reason == "block_checksum_mismatch"


def test_a_denied_block_read_falls_back_to_shallow_not_to_a_deeper_claim(world):
    cloud, vol, snap = world
    _enable(cloud, FakeReader(3, list_error=AccessDenied("ebs:ListSnapshotBlocks")))
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert (check.status, check.level, check.reason) == ("SUCCEEDED", "shallow", "block_read_denied")


def test_a_provider_timeout_is_a_failure_not_a_pass(world):
    cloud, vol, snap = world
    _enable(cloud, FakeReader(3, read_error=CloudTimeout("read")))
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert check.status == "FAILED" and check.reason.startswith("block_read_failed")


def test_an_exhausted_budget_is_not_a_success_and_makes_no_call(world):
    cloud, vol, snap = world
    reader, ledger = FakeReader(3), InMemoryBudgetLedger()
    for _ in range(CALLS_PER_CHECK):
        ledger.reserve(check_id=f"{vol}:{snap}", api="GetSnapshotBlock", day="2026-12-07", account=ACCT, region=REGION)
    _enable(cloud, reader, ledger)
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert check.status == BUDGET_EXHAUSTED and reader.calls == []


def test_the_utc_day_comes_from_the_injected_clock(world):
    cloud, vol, snap = world
    ledger = InMemoryBudgetLedger()
    _enable(cloud, FakeReader(1), ledger, today="2027-01-02")
    cloud.start_restore_check(snap)
    assert {r["day"] for r in ledger.records()} == {"2027-01-02"}


def test_the_default_clock_is_the_utc_date(world):
    from datetime import datetime, timezone
    cloud, vol, snap = world
    cloud.enable_block_integrity(InMemoryBudgetLedger(), ACCT)
    assert cloud._block.today() == datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_enabling_builds_the_reader_itself_with_a_single_attempt_client(world):
    cloud, vol, snap = world
    cloud.enable_block_integrity(InMemoryBudgetLedger(), ACCT)
    assert isinstance(cloud._block.reader, Boto3SnapshotBlockReader)
    assert cloud._block.reader._ebs.meta.config.retries["total_max_attempts"] == 1


@pytest.mark.parametrize("account", ["", None, "1111"])
def test_enabling_needs_a_twelve_digit_account(world, account):
    cloud, vol, snap = world
    with pytest.raises(ValueError):
        cloud.enable_block_integrity(InMemoryBudgetLedger(), account)


def test_enabling_without_a_ledger_is_refused(world):
    cloud, vol, snap = world
    with pytest.raises(ValueError):
        cloud.enable_block_integrity(None, ACCT)


def test_the_reader_refuses_a_client_that_may_retry():
    import boto3
    with pytest.raises(ValueError):
        Boto3SnapshotBlockReader(boto3.client("ebs", region_name=REGION))                  # 기본 설정은 여러 번 보낸다 — 장부에 없는 호출


def test_a_ledger_that_cannot_save_a_reservation_gives_a_non_success_state_not_an_exception(world):
    cloud, vol, snap = world

    class Broken(InMemoryBudgetLedger):
        def reserve(self, **kw):
            raise OSError("disk full")
    reader = FakeReader(3)
    _enable(cloud, reader, Broken())
    check = cloud.restore_check_status(cloud.start_restore_check(snap))
    assert check.status == "FAILED" and check.reason == "ledger_unavailable" and reader.calls == []


def test_the_clock_is_read_for_every_call_so_a_check_across_midnight_is_not_booked_to_one_day(world):
    cloud, vol, snap = world
    days = iter(["2026-12-07", "2026-12-07", "2026-12-08", "2026-12-08"])
    ledger = InMemoryBudgetLedger()
    cloud.enable_block_integrity(ledger, ACCT, today=lambda: next(days))
    cloud._block.reader = FakeReader(3)
    cloud.start_restore_check(snap)
    assert [r["day"] for r in ledger.records()] == ["2026-12-07", "2026-12-07", "2026-12-08", "2026-12-08"]
