"""과금 사건 수집(`boto3_usage`·`usage_collect`). 실제 AWS는 부르지 않는다. 호출 기록은 모두 지어낸 응답이고, 자원 조회의 모양은 moto로도 본다."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from server_guard import usage_cost as uc
from server_guard.boto3_usage import AUDIT_CALLS, AwsUsageReader
from server_guard.org_aws import AwsSession, OrgCloudAccount
from server_guard.org_registration import Connection, ConnectionStateError
from server_guard.port import AccessDenied, CloudUnavailable
from server_guard.usage_collect import AUDIT_DELAY, UsageCollector, open_reader
from server_guard.usage_cost import Resource, ResourceKey, usage_cost
from server_guard.usage_event_store import AccountNotConnected, AttachedVolume, UsageEventStore, changed, created_server, created_volume
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_usage_event_store import account

ACCT, NUMBER, REGION = "acc", "1" * 12, "ap-southeast-2"
SERVER, DISK, SNAP = (ResourceKey(ACCT, REGION, k, i) for k, i in ((uc.INSTANCE, "i-1"), (uc.VOLUME, "vol-1"), (uc.SNAPSHOT, "snap-1")))


def at(hour, minute=0, second=0):
    return datetime(2026, 12, 27, hour, minute, second, tzinfo=timezone.utc)


def refused(code):
    return ClientError({"Error": {"Code": code}}, "op")


class Aws:
    """시각을 마음대로 정하는 가짜 AWS. `delay`는 호출 기록이 늦게 보이는 시간이다."""

    def __init__(self):
        self.now, self.delay, self.calls, self.log = at(9), timedelta(0), [], []
        self.servers, self.disks, self.snaps, self.binned = {}, {}, {}, {}
        self.keep_days = 0                                          # 휴지통 보관 기간. 0이면 규칙이 없다
        self.fail = {}                                              # 호출 이름 → 예외
        self.page_size = 50

    # ---- 일어난 일 ----
    def record(self, name, response=None, request=None, **body):
        self.log.append((self.now, name, {"eventSource": "ec2.amazonaws.com", "eventName": name, "awsRegion": REGION,
                                          "recipientAccountId": NUMBER, "requestParameters": request, "responseElements": response, **body}))

    def run(self, disks=(("vol-1", 8, True),), ip="198.51.100.1", kind="t3.micro"):
        self.servers["i-1"] = {"InstanceId": "i-1", "InstanceType": kind, "State": {"Name": "running"}, "LaunchTime": self.now,
                               "BlockDeviceMappings": [{"Ebs": {"VolumeId": v, "AttachTime": self.now, "DeleteOnTermination": gone}}
                                                       for v, _, gone in disks], **({"PublicIpAddress": ip} if ip else {})}
        for volume, size, _ in disks:
            self.disk(volume, size)
        self.record("RunInstances", {"instancesSet": {"items": [{"instanceId": "i-1", "instanceType": kind}]}})

    def disk(self, volume, size):
        self.disks[volume] = {"VolumeId": volume, "Size": size, "VolumeType": "gp3", "State": "in-use", "CreateTime": self.now}

    def switch(self, name, before, after, *, logged=True):
        server = self.servers["i-1"]
        server["State"] = {"Name": after}
        if after == "running":
            server["LaunchTime"], server["PublicIpAddress"] = self.now, "198.51.100.2"
        else:
            server.pop("PublicIpAddress", None)
        if after == "terminated":
            for mapping in server["BlockDeviceMappings"]:
                if mapping["Ebs"]["DeleteOnTermination"]:
                    self.drop(mapping["Ebs"]["VolumeId"])
            server["BlockDeviceMappings"] = []
        if logged:
            self.record(name, {"instancesSet": {"items": [{"instanceId": "i-1", "previousState": {"name": before}}]}})

    def drop(self, volume):
        disk = self.disks.pop(volume)
        if self.keep_days:
            self.binned[volume] = {**disk, "RecycleBinEnterTime": self.now, "RecycleBinExitTime": self.now + timedelta(days=self.keep_days)}

    def _bin(self, name, items, token):
        self.calls.append((name,))
        if name in self.fail:
            raise self.fail[name]
        left = [i for i in items if i["RecycleBinExitTime"] > self.now]
        first = int(token)
        return left[first:first + 1], ({"NextToken": str(first + 1)} if len(left) > first + 1 else {})

    def list_volumes_in_recycle_bin(self, NextToken="0"):
        found, rest = self._bin("volumes_bin", [i for i in self.binned.values() if "VolumeId" in i], NextToken)
        return {"Volumes": found, **rest}

    def list_snapshots_in_recycle_bin(self, NextToken="0"):
        found, rest = self._bin("snapshots_bin", [i for i in self.binned.values() if "SnapshotId" in i], NextToken)
        return {"Snapshots": found, **rest}

    def stop(self, **kw):
        self.switch("StopInstances", "running", "stopped", **kw)

    def start(self):
        self.switch("StartInstances", "stopped", "running")

    def terminate(self, **kw):
        self.switch("TerminateInstances", self.servers["i-1"]["State"]["Name"], "terminated", **kw)

    # ---- boto3 클라이언트 자리 ----
    def lookup_events(self, LookupAttributes, StartTime, EndTime, NextToken="0"):
        name = LookupAttributes[0]["AttributeValue"]
        self.calls.append((name, StartTime, EndTime))
        if name in self.fail:
            raise self.fail[name]
        found = [{"EventTime": when, "CloudTrailEvent": json.dumps(body)} for when, n, body in self.log
                 if n == name and StartTime <= when <= EndTime and when + self.delay <= self.now]
        first = int(NextToken)
        rest = {"NextToken": str(first + self.page_size)} if len(found) > first + self.page_size else {}
        return {"Events": found[first:first + self.page_size], **rest}

    def get_paginator(self, name):
        self.calls.append((name,))
        if name in self.fail:
            raise self.fail[name]
        pages = {"describe_instances": [{"Reservations": [{"OwnerId": NUMBER, "Instances": [s]}]} for s in self.servers.values()],
                 "describe_volumes": [{"Volumes": [d]} for d in self.disks.values()],
                 "describe_snapshots": [{"Snapshots": [s]} for s in self.snaps.values()]}[name]

        class Pages:
            def paginate(self, **kw):
                assert kw == ({"OwnerIds": ["self"]} if name == "describe_snapshots" else {})
                return pages
        return Pages()


@pytest.fixture
def aws():
    return Aws()


@pytest.fixture
def store(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="org")
        account(tx, ACCT, account_ref=NUMBER)
    return UsageEventStore(db)


def reader(aws, sleep=lambda s: None):
    return AwsUsageReader(aws, aws, cloud_account_id=ACCT, account_number=NUMBER, region=REGION, sleep=sleep)


class Run:
    def __init__(self, store, aws):
        self.store, self.aws = store, aws
        self.collector = UsageCollector(store, now=lambda: aws.now)

    def __call__(self, when=None):
        self.aws.now = when or self.aws.now
        return self.collector.collect(ACCT, reader(self.aws))

    def cost(self, when=None):
        when = when or self.aws.now
        events = self.store.load(ACCT)
        result = usage_cost(events, {e.key: Resource(REGION) for e in events}, as_of=when, allowed_lag=timedelta(minutes=30),
                            collected_from={(ACCT, REGION): self.collector.collected_from(ACCT, REGION)},
                            collected_until={(ACCT, REGION): self.collector.collected_until(ACCT, REGION)})
        return result, {r.key: r for r in result.resources}


@pytest.fixture
def run(store, aws):
    return Run(store, aws)


def hours(resource, now):
    return sum(i.seconds(now) for i in resource.intervals) / 3600


def disks_of_the_server(run):
    return {(v.volume_id, v.deleted_with_server) for e in run.store.load(ACCT) for v in e.volumes or ()}


def test_a_whole_life_is_followed_from_creation_to_deletion(run, aws):
    aws.run()
    run(at(9, 10))
    aws.now = at(10)
    aws.stop()
    run(at(10, 10))
    aws.now = at(11)
    aws.start()
    run(at(11, 10))
    aws.now = at(12)
    aws.terminate()
    done = run(at(13))
    result, by_key = run.cost()
    assert (done.collected_until, done.problem) == (at(12, 45), None)
    assert result.confirmed and by_key.keys() == {SERVER, DISK} and not any(r.uncosted for r in result.resources)
    assert (hours(by_key[SERVER], at(13)), hours(by_key[DISK], at(13))) == (2, 3)
    assert by_key[SERVER].public_ipv4 > 0
    assert [e.source for e in run.store.load(ACCT) if e.key == SERVER and e.event_type == uc.CREATED] == [uc.CLOUD_AUDIT]


def test_a_server_gone_before_the_first_round_still_has_its_hours(run, aws):
    aws.run()
    aws.now = at(10)
    aws.terminate()
    aws.servers.clear()
    run(at(12))
    server = run.cost()[1][SERVER]
    assert hours(server, at(12)) == 1 and server.reasons == (uc.DISKS_UNKNOWN,) and server.uncosted == ("public_ip_unknown",)


def test_the_first_round_reads_ninety_days_and_the_next_reads_an_overlap(run, aws):
    aws.run()
    run(at(12))
    assert {c[1:] for c in aws.calls if c[0] in AUDIT_CALLS} == {(at(12) - timedelta(days=90), at(12))}
    aws.calls.clear()
    run(at(12, 10))
    assert [c[0] for c in aws.calls if len(c) == 3] == list(AUDIT_CALLS)
    assert {c[1:] for c in aws.calls if len(c) == 3} == {(at(10, 45), at(12, 10))}


def test_a_record_that_shows_up_late_is_still_read(run, aws):
    aws.delay = timedelta(minutes=14)
    aws.run()
    run(at(9, 30))
    aws.now = at(10)
    aws.stop()
    run(at(10, 5))                                                 # 중지 기록이 아직 안 보인다
    run(at(10, 15))
    run(at(11))
    result, by_key = run.cost()
    assert result.confirmed and hours(by_key[SERVER], at(11)) == 1


def test_a_stop_from_inside_the_server_ends_when_first_seen_and_stays_unconfirmed(run, aws):
    aws.run()
    run(at(9, 10))
    aws.stop(logged=False)
    run(at(10))                                                    # 처음 꺼진 것을 봤다. 호출 기록이 늦는 것일 수 있어 아직 적지 않는다
    assert hours(run.cost()[1][SERVER], at(10)) == 1
    run(at(10, 10))
    run(at(10, 20))
    run(at(15))
    result, by_key = run.cost()
    assert hours(by_key[SERVER], at(15)) == 1 and by_key[SERVER].reasons == (uc.WEAK_SOURCE,)
    assert not result.confirmed


def test_a_server_that_ends_itself_stops_costing_with_its_disk(run, aws):
    """실제 배포 모드의 서버는 스스로 꺼지며 종료된다. 호출 기록이 없다."""
    aws.run()
    run(at(9, 10))
    aws.terminate(logged=False)
    run(at(10))
    aws.servers.clear()                                            # 종료된 서버는 조금 뒤 목록에서도 사라진다
    run(at(10, 30))
    run(at(15))
    result, by_key = run.cost()
    assert (hours(by_key[SERVER], at(15)), hours(by_key[DISK], at(15))) == (1, 1)
    assert not result.confirmed and uc.WEAK_SOURCE in by_key[SERVER].reasons and uc.WEAK_SOURCE in by_key[DISK].reasons
    assert [e.source for e in run.store.load(ACCT) if e.event_type == uc.DELETED] == [uc.CPC_RECORD]   # 디스크는 서버를 따른다


def test_a_disk_that_vanishes_without_a_record_ends_unconfirmed(run, aws):
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    aws.disks["vol-1"]["State"] = "deleting"
    run(at(10))
    aws.disks.clear()
    for when in (at(10, 30), at(12)):
        run(when)
    disk = run.cost()[1][DISK]
    assert hours(disk, at(12)) == 1 and disk.reasons == (uc.WEAK_SOURCE,)


@pytest.mark.parametrize("minutes", [(1, 11, 21, 31), (1, 16, 31)])       # 뒤쪽은 적을 때가 되자마자 도는 회차
def test_an_ending_that_was_only_slow_to_show_leaves_no_trace(run, aws, minutes):
    aws.delay = timedelta(minutes=12)
    aws.run()
    run(at(9, 30))
    aws.now = at(10)
    aws.stop()
    for minute in minutes:
        run(at(10, minute))
    assert {e.source for e in run.store.load(ACCT)} == {uc.CLOUD_AUDIT, uc.RESOURCE_READ}
    assert run.cost()[0].confirmed


def test_an_ending_is_not_written_while_the_audit_cannot_be_read(run, aws):
    aws.run()
    run(at(9, 10))
    aws.stop(logged=False)
    aws.fail["DeleteSnapshot"] = refused("AccessDeniedException")
    for when in (at(10), at(11), at(12)):
        run(when)
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}
    aws.fail.clear()
    run(at(13))
    assert [e.occurred_at for e in run.store.load(ACCT) if e.source == uc.CPC_RECORD] == [at(10)]


@pytest.mark.parametrize("state", ["stopping", "shutting-down"])
def test_a_server_on_its_way_down_is_not_judged_yet(run, aws, state):
    aws.run()
    aws.servers["i-1"]["State"] = {"Name": state}
    for when in (at(10), at(11), at(12)):
        run(when)
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}


def test_the_address_of_a_stopped_server_is_unknown_until_it_runs(run, aws):
    aws.run()
    aws.now = at(10)
    aws.stop()
    run(at(10, 30))
    assert run.cost()[1][SERVER].uncosted == ("public_ip_unknown",)
    aws.start()
    run(at(11))
    assert run.cost()[1][SERVER].uncosted == () and run.cost()[1][SERVER].public_ipv4 > 0


def test_a_server_without_an_address_costs_none(run, aws):
    aws.run(ip=None)
    run(at(10))
    server = run.cost()[1][SERVER]
    assert (server.public_ipv4, server.uncosted) == (0, ())


def test_a_changed_server_type_is_not_costed_at_the_old_price(run, aws):
    aws.run()
    run(at(10))
    assert run.cost()[1][SERVER].server > 0
    aws.servers["i-1"]["InstanceType"] = "t3.small"
    run(at(11))
    assert (run.cost()[1][SERVER].server, run.cost()[1][SERVER].uncosted) == (0, ("no_price",))


def test_a_grown_disk_is_not_costed_at_the_old_size(run, aws):
    aws.run()
    run(at(10))
    aws.disks["vol-1"]["Size"] = 20
    run(at(11))
    assert run.cost()[1][DISK].uncosted == ("bad_size",)


def test_a_disk_of_another_type_is_not_costed_as_gp3(run, aws):
    """부트 디스크의 종류는 이미지가 정한다. gp3가 아니면 그 사실이 결과에 드러나야 한다."""
    aws.run()
    aws.disks["vol-1"]["VolumeType"] = "gp2"
    run(at(10))
    disk = run.cost()[1][DISK]
    assert (disk.storage, disk.uncosted) == (0, ("no_price",))


def test_a_disk_changed_to_another_type_is_not_costed_at_the_old_price(run, aws):
    aws.run()
    aws.disks["vol-1"]["VolumeType"] = "gp2"
    run(at(10))
    aws.disks["vol-1"]["VolumeType"] = "gp3"
    run(at(11))
    disk = run.cost()[1][DISK]
    assert (disk.storage, disk.uncosted) == (0, ("disk_type_unknown",))


@pytest.mark.parametrize("answer,expected", [({"volumeType": "gp2"}, "gp2"), ({"volumeType": ""}, None), ({"volumeType": None}, None), ({}, None)])
def test_the_type_of_a_disk_is_read_from_the_audit(aws, answer, expected):
    aws.record("CreateVolume", {"volumeId": "vol-1", "size": "8", **answer})
    assert [r.event.volume_type for r in reader(aws).audit(at(0), at(23))] == [expected]


def test_a_disk_attached_later_is_not_part_of_the_creation(run, aws):
    aws.run()
    run(at(9, 10))
    aws.now = at(10)
    aws.disk("vol-2", 10)
    aws.record("CreateVolume", {"volumeId": "vol-2", "size": "10", "volumeType": "gp3"})
    aws.servers["i-1"]["BlockDeviceMappings"].append({"Ebs": {"VolumeId": "vol-2", "AttachTime": at(10), "DeleteOnTermination": True}})
    run(at(10, 10))
    assert disks_of_the_server(run) == {("vol-1", True)}
    assert run.cost()[0].confirmed


@pytest.mark.parametrize("change", ["detached", "kept"])
def test_a_disk_changed_after_the_creation_is_unconfirmed_until_its_own_deletion(run, aws, change):
    """만든 뒤 떼어 냈거나 「서버와 함께 삭제」를 끈 디스크. 서버가 지워져도 남으므로 서버 삭제 시각에 끝내지 않는다."""
    aws.run()
    run(at(9, 10))
    mappings = aws.servers["i-1"]["BlockDeviceMappings"]
    if change == "detached":
        mappings.clear()
    else:
        mappings[0]["Ebs"]["DeleteOnTermination"] = False
    run(at(9, 20))
    assert run.cost()[0].confirmed and disks_of_the_server(run) == {("vol-1", None)}
    aws.now = at(10)
    aws.terminate()
    run(at(11))
    disk = run.cost()[1][DISK]
    assert hours(disk, at(11)) == 2 and disk.reasons == (uc.DISK_END_UNKNOWN,)
    aws.now = at(12)
    aws.disks.clear()
    aws.record("DeleteVolume", {"_return": True}, {"volumeId": "vol-1"})
    run(at(13))
    result, by_key = run.cost()
    assert hours(by_key[DISK], at(13)) == 3 and result.confirmed


def test_an_unclear_disk_that_is_gone_ends_when_first_seen_gone(run, aws):
    aws.run()
    run(at(9, 10))
    aws.servers["i-1"]["BlockDeviceMappings"][0]["Ebs"]["DeleteOnTermination"] = False
    run(at(9, 20))
    aws.now = at(10)
    aws.terminate()
    aws.disks.clear()                                              # 디스크의 삭제 기록은 없다
    for when in (at(10, 10), at(10, 30), at(12)):
        run(when)
    disk = run.cost()[1][DISK]
    assert [(i.start, i.end) for i in disk.intervals] == [(at(9), at(10, 10))] and disk.reasons == (uc.WEAK_SOURCE,)


def test_disks_are_not_read_while_the_server_is_still_coming_up(run, aws):
    aws.run()
    mappings, aws.servers["i-1"]["BlockDeviceMappings"] = aws.servers["i-1"]["BlockDeviceMappings"], []
    aws.servers["i-1"]["State"] = {"Name": "pending"}
    run()
    aws.servers["i-1"] |= {"State": {"Name": "running"}, "BlockDeviceMappings": mappings}
    run(at(10))
    assert disks_of_the_server(run) == {("vol-1", True)}


def test_storage_made_and_deleted_between_rounds_is_complete(run, aws):
    aws.record("CreateVolume", {"volumeId": "vol-1", "size": "8", "volumeType": "gp3"})
    aws.record("CreateSnapshot", {"snapshotId": "snap-1", "volumeSize": 8})
    aws.now = at(11)
    aws.record("DeleteVolume", {"_return": True}, {"volumeId": "vol-1"})
    aws.record("DeleteSnapshot", {"_return": True}, {"snapshotId": "snap-1"})
    run(at(12))
    _, by_key = run.cost()
    assert {k: hours(r, at(12)) for k, r in by_key.items()} == {DISK: 2, SNAP: 2}
    assert by_key[DISK].confirmed and by_key[SNAP].confirmed


def test_a_snapshot_is_seen_with_its_size(aws):
    aws.snaps["snap-1"] = {"SnapshotId": "snap-1", "StartTime": at(9), "VolumeSize": 8}
    seen = reader(aws).observe()
    assert seen.storage == {SNAP: seen.records[0].event} and [(r.event.source, r.event.size_gb) for r in seen.records] == [(uc.RESOURCE_READ, 8)]


@pytest.mark.parametrize("name,before", [("StartInstances", "running"), ("StopInstances", "stopped"), ("StopInstances", "stopping"),
                                         ("TerminateInstances", "terminated"), ("TerminateInstances", "shutting-down")])
def test_a_call_that_changed_nothing_is_not_an_event(aws, name, before):
    aws.run()
    aws.log.clear()
    aws.switch(name, before, before)
    assert reader(aws).audit(at(0), at(23)) == []


@pytest.mark.parametrize("extra", [{"errorCode": "Client.DryRunOperation", "responseElements": None},
                                   {"eventSource": "fsx.amazonaws.com", "responseElements": {"volume": {}}}])
def test_refused_calls_and_other_services_are_left_out(aws, extra):
    aws.record("CreateVolume", **{"response": extra.get("responseElements"), **{k: v for k, v in extra.items() if k != "responseElements"}})
    assert reader(aws).audit(at(0), at(23)) == []


ITEM = {"instanceId": "i-1", "instanceType": "t3.micro"}
OTHER = {"instancesSet": {"items": [ITEM]}}


@pytest.mark.parametrize("name,response,body", [
    ("RunInstances", None, {}), ("RunInstances", {"instancesSet": {"items": []}}, {}), ("RunInstances", {"instancesSet": {"items": "x"}}, {}),
    ("RunInstances", {"instancesSet": {"items": [{"instanceId": "i-1"}]}}, {}), ("RunInstances", OTHER, {"recipientAccountId": "2" * 12}),
    ("RunInstances", OTHER, {"awsRegion": "us-east-1"}), ("RunInstances", OTHER, {"errorCode": None}), ("RunInstances", OTHER, {"errorCode": 5}),
    ("StopInstances", {"instancesSet": {"items": [{"instanceId": "i-1"}]}}, {}),
    ("StopInstances", {"instancesSet": {"items": [{"instanceId": "i-1", "previousState": {"name": "paused"}}]}}, {}),
    ("CreateVolume", {"size": "8"}, {}), ("DeleteVolume", None, {}), ("DeleteSnapshot", None, {"requestParameters": {"snapshotId": ""}})])
def test_a_record_that_cannot_be_read_is_not_skipped(run, aws, name, response, body):
    aws.record(name, response, **body) if "requestParameters" not in body else aws.record(name, response, body["requestParameters"])
    with pytest.raises(CloudUnavailable) as caught:
        reader(aws).audit(at(0), at(23))
    assert "i-1" not in str(caught.value) and "2" * 12 not in str(caught.value) and caught.value.__cause__ is None
    assert run(at(10)) .problem == "unavailable" and run.collector.collected_until(ACCT, REGION) is None


@pytest.mark.parametrize("size,expected", [("8", 8), (8, 8), ("0", None), ("", None), ("8.5", None), (True, None), (None, None), ("٨", None)])
def test_only_a_plain_size_is_trusted(aws, size, expected):
    aws.record("CreateVolume", {"volumeId": "vol-1", "size": size, "volumeType": "gp3"})
    assert [r.event.size_gb for r in reader(aws).audit(at(0), at(23))] == [expected]


def test_every_page_is_read_and_calls_are_spaced(aws):
    aws.page_size, pauses = 2, []
    for n in range(5):
        aws.record("DeleteVolume", None, {"volumeId": f"vol-{n}"})
    assert len(reader(aws, pauses.append).audit(at(0), at(23))) == 5
    looked = [c for c in aws.calls if len(c) == 3]
    assert len(looked) == len(AUDIT_CALLS) + 2 and len(pauses) == len(looked) - 1 and min(pauses) > 1


@pytest.mark.parametrize("where,error,problem", [
    ("StopInstances", refused("AccessDeniedException"), "denied"), ("StopInstances", refused("ThrottlingException"), "unavailable"),
    ("StopInstances", EndpointConnectionError(endpoint_url="x"), "unavailable"), ("describe_instances", refused("UnauthorizedOperation"), "denied"),
    ("describe_volumes", refused("RequestLimitExceeded"), "unavailable"), ("describe_snapshots", refused("UnauthorizedOperation"), "denied")])
def test_a_failed_round_is_unconfirmed_and_does_not_move_on(run, aws, where, error, problem):
    aws.run()
    aws.fail[where] = error
    first = run(at(9, 10))
    assert (first.collected_until, first.problem) == (None, problem)
    result, by_key = run.cost()
    assert not result.confirmed and all(uc.NOT_COLLECTED in r.reasons for r in by_key.values())
    aws.fail.clear()
    assert run(at(9, 30)).collected_until == at(9, 15)
    aws.fail[where] = error
    assert run(at(12)).collected_until == at(9, 15)
    assert uc.RECORDS_STALE in run.cost()[1][SERVER].reasons
    aws.fail.clear()
    aws.calls.clear()
    run(at(12, 10))
    assert min(c[1] for c in aws.calls if len(c) == 3) == at(8, 15)      # 실패한 동안을 다시 읽는다


def test_resources_are_kept_even_without_the_audit_permission(run, aws):
    aws.run()
    aws.fail["RunInstances"] = refused("AccessDeniedException")
    run(at(10))
    assert {(e.key, e.event_type) for e in run.store.load(ACCT)} == {(SERVER, uc.STARTED), (DISK, uc.CREATED)}


def test_after_a_restart_everything_is_read_again(run, aws):
    aws.run()
    run(at(10))
    again = Run(run.store, aws)
    assert again.collector.collected_until(ACCT, REGION) is None and not again.cost()[0].confirmed
    aws.calls.clear()
    before = run.store.load(ACCT)
    again(at(10, 10))
    assert min(c[1] for c in aws.calls if len(c) == 3) == at(10, 10) - timedelta(days=90)
    assert run.store.load(ACCT) == before and again.cost()[0].confirmed


def test_an_account_that_is_not_connected_is_never_read(run, aws, db):  # noqa: F811
    with db.transaction() as tx:
        tx.execute("UPDATE cloud_accounts SET disconnected_at = ?", ("2026-12-27T08:00:00+00:00",))
    with pytest.raises(AccountNotConnected):
        run(at(10))
    assert aws.calls == []


def test_another_regions_records_are_not_judged(run, aws):
    aws.run()
    run(at(9, 10))
    empty_region = Aws()
    for when in (at(10), at(11), at(12)):
        empty_region.now = aws.now = when
        elsewhere = AwsUsageReader(empty_region, empty_region, cloud_account_id=ACCT, account_number=NUMBER, region="us-east-1", sleep=lambda s: None)
        run.collector.collect(ACCT, elsewhere)
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}
    assert run.collector.collected_until(ACCT, "us-east-1") == at(12) - AUDIT_DELAY


@mock_aws
def test_the_real_shape_of_the_resource_answers_is_understood(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    ec2 = boto3.client("ec2", region_name=REGION)
    image = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    server = ec2.run_instances(ImageId=image, InstanceType="t3.micro", MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    volume = ec2.describe_volumes()["Volumes"][0]["VolumeId"]
    snap = ec2.create_snapshot(VolumeId=volume)["SnapshotId"]
    make = lambda number: AwsUsageReader(ec2, None, cloud_account_id=ACCT, account_number=number, region=REGION)  # noqa: E731
    seen = make("123456789012").observe()
    (key, found), = seen.servers.items()
    assert (key.resource_id, found.state, found.instance_type) == (server, "running", "t3.micro")
    assert [v.volume_id for _, v in found.volumes] == [volume]
    assert {volume, snap} <= {k.resource_id for k in seen.storage}
    with pytest.raises(CloudUnavailable):
        make(NUMBER).observe()
    ec2.stop_instances(InstanceIds=[server])
    assert make("123456789012").observe().servers[key].public_ip is None


def connection(**changes):
    role = f"arn:aws:iam::{NUMBER}:role/cpc-"
    acct = OrgCloudAccount(org_ref="org_alpha01", account_id=NUMBER, tag_prefix="cpc-", external_id="link-value-alpha-0001",
                           read_role_arn=role + "read", delete_role_arn=role + "delete", tag_role_arn=role + "tag", template_version="org-setup-v06")
    return Connection(**{"connection_id": ACCT, "org_ref": "org_alpha01", "tag_prefix": "cpc-", "template_version": "org-setup-v06",
                         "external_id": "link-value-alpha-0001", "version": 1, "account_id": NUMBER, "account": acct, "region": REGION,
                         "checked_at": at(8), "disconnected_at": None, **changes})


class Sts:
    def __init__(self):
        self.roles = []

    def assume_role(self, **kw):
        self.roles.append(kw["RoleArn"])
        name = kw["RoleArn"].rsplit("/", 1)[-1]
        return {"AssumedRoleUser": {"Arn": f"arn:aws:sts::{NUMBER}:assumed-role/{name}/s1"},
                "Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c", "Expiration": datetime(2099, 1, 1, tzinfo=timezone.utc)}}


class Connections:
    def __init__(self, found):
        self.found = found

    def get(self, org_ref, connection_id):
        assert (org_ref, connection_id) == ("org_alpha01", ACCT)
        return self.found


def test_only_the_read_role_of_a_usable_connection_is_taken():
    sts = Sts()
    made = open_reader("org_alpha01", ACCT, connections=Connections(connection()), sts=sts, session_name="usage")
    assert isinstance(made, AwsUsageReader) and made.region == REGION
    assert sts.roles == [f"arn:aws:iam::{NUMBER}:role/cpc-read"]
    for broken in (connection(disconnected_at=at(9)), connection(account=None)):
        with pytest.raises(ConnectionStateError):
            open_reader("org_alpha01", ACCT, connections=Connections(broken), sts=sts, session_name="usage")
    assert len(sts.roles) == 1


def test_a_lookup_over_the_limit_is_not_retried():
    made = AwsUsageReader.from_session(AwsSession(boto3.Session(aws_access_key_id="a", aws_secret_access_key="b"), REGION),
                                       cloud_account_id=ACCT, account_number=NUMBER)
    assert made._trail.meta.config.retries["total_max_attempts"] == 1


def test_denied_and_unavailable_are_told_apart(aws):
    aws.fail["RunInstances"] = refused("AccessDeniedException")
    with pytest.raises(AccessDenied):
        reader(aws).audit(at(0), at(23))


def keep_the_disk(aws, index=0):
    aws.servers["i-1"]["BlockDeviceMappings"][index]["Ebs"]["DeleteOnTermination"] = False


def test_a_time_before_the_first_read_is_unconfirmed(run, aws):
    """100일 전에 만들고 지운 디스크는 호출 기록에도 자원 목록에도 없다."""
    run(at(12))
    began = at(12) - timedelta(days=90)
    assert run.collector.collected_from(ACCT, REGION) == began
    assert [run.cost(when)[0].confirmed for when in (began - timedelta(days=10), began, at(12))] == [False, True, True]
    run(at(13))
    assert run.collector.collected_from(ACCT, REGION) == began


def test_the_first_read_begins_when_it_succeeds(run, aws):
    aws.fail["StopInstances"] = refused("AccessDenied")
    run(at(9))
    assert run.collector.collected_from(ACCT, REGION) is None
    aws.fail.clear()
    run(at(12))
    assert run.collector.collected_from(ACCT, REGION) == at(12) - timedelta(days=90)


def test_a_disk_still_there_after_its_server_is_gone_keeps_costing(run, aws):
    """수집과 수집 사이에 설정을 끄고 서버를 지웠다. 남은 디스크만 이어지고, 함께 지워진 디스크는 그대로 끝난다."""
    aws.run(disks=(("vol-1", 8, True), ("vol-2", 8, True)))
    run(at(9, 10))
    keep_the_disk(aws)
    aws.now = at(10)
    aws.terminate()
    assert aws.disks.keys() == {"vol-1"}
    run(at(10, 10))
    for when in (at(11), at(12)):
        run(when)
        result, by_key = run.cost()
        gone = by_key[ResourceKey(ACCT, REGION, uc.VOLUME, "vol-2")]
        assert (hours(by_key[DISK], when), by_key[DISK].reasons) == (when.hour - 9, (uc.DISK_END_UNKNOWN,)) and not result.confirmed
        assert hours(gone, when) == 1 and gone.confirmed
    aws.now = at(13)
    aws.disks.clear()
    aws.record("DeleteVolume", {"_return": True}, {"volumeId": "vol-1"})
    run(at(14))
    result, by_key = run.cost()
    assert hours(by_key[DISK], at(14)) == 4 and result.confirmed


def test_a_disk_left_behind_next_to_an_unclear_one_does_not_stop_the_reading(run, aws):
    """첫 디스크의 설정을 끈 것은 읽었고, 둘째는 서버를 지우기 직전에 꺼서 못 읽었다."""
    aws.run(disks=(("vol-1", 8, True), ("vol-2", 8, True), ("vol-3", 8, False)))
    run(at(9, 10))
    keep_the_disk(aws)
    run(at(9, 30))
    assert disks_of_the_server(run) == {("vol-1", None), ("vol-2", True), ("vol-3", False)}
    keep_the_disk(aws, 1)
    aws.now = at(10)
    aws.terminate()
    for minute in (10, 20):
        run(at(10, minute))
        assert run.collector.collected_until(ACCT, REGION) == at(10, minute) - AUDIT_DELAY
        assert disks_of_the_server(run) == {("vol-1", None), ("vol-2", None), ("vol-3", False)}
    by_key = run.cost()[1]
    assert [hours(by_key[replace(DISK, resource_id=f"vol-{n}")], at(10, 20)) for n in (1, 2, 3)] == [pytest.approx(4 / 3)] * 3


@pytest.mark.parametrize("minutes,left", [(5, False), (6, True)])
def test_a_disk_on_its_way_out_is_not_left_behind(run, aws, minutes, left):
    aws.run()
    run(at(9, 10))
    leaving = dict(aws.disks)
    aws.now = at(10)
    aws.terminate()
    aws.disks.update(leaving)
    run(at(10, minutes))
    assert disks_of_the_server(run) == {("vol-1", None if left else True)}


def test_a_stop_seen_before_a_restart_is_kept(run, aws):
    aws.run()
    run(at(9, 30))
    aws.now = at(9, 58)
    aws.stop(logged=False)
    run(at(10))
    aws.now = at(10, 5)
    aws.start()
    for when in (at(10, 10), at(10, 20), at(11)):
        run(when)
    server = run.cost()[1][SERVER]
    assert [(i.start, i.end, i.reasons) for i in server.intervals] == [(at(9), at(10), (uc.WEAK_SOURCE,)), (at(10, 5), None, ())]


def test_two_stops_from_inside_are_each_kept(run, aws):
    aws.run()
    run(at(9, 30))
    aws.stop(logged=False)
    run(at(10))
    aws.now = at(10, 5)
    aws.start()
    aws.now = at(10, 8)
    aws.stop(logged=False)
    for when in (at(10, 10), at(10, 20), at(10, 30), at(12)):
        run(when)
    assert [(i.start, i.end) for i in run.cost()[1][SERVER].intervals] == [(at(9), at(10)), (at(10, 5), at(10, 10))]
    assert len([e for e in run.store.load(ACCT) if e.event_type == uc.STOPPED]) == 2


def test_a_stop_seen_before_the_server_vanishes_is_kept(run, aws):
    aws.run()
    run(at(9, 30))
    aws.stop(logged=False)
    run(at(10))
    aws.now = at(10, 5)
    aws.terminate(logged=False)
    for when in (at(10, 10), at(10, 20), at(10, 30), at(12)):
        run(when)
    server = run.cost()[1][SERVER]
    assert [(i.start, i.end) for i in server.intervals] == [(at(9), at(10))] and uc.WEAK_SOURCE in server.reasons


def test_a_stop_seen_before_a_restart_leaves_no_trace_when_its_record_comes(run, aws):
    aws.delay = timedelta(minutes=12)
    aws.run()
    run(at(9, 30))
    aws.now = at(10)
    aws.stop()
    run(at(10, 1))
    aws.now = at(10, 5)
    aws.start()
    for when in (at(10, 11), at(10, 21), at(11)):
        run(when)
    result, by_key = run.cost()
    assert [(i.start, i.end) for i in by_key[SERVER].intervals] == [(at(9), at(10)), (at(10, 5), None)] and result.confirmed
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}


@pytest.mark.parametrize("stopped_again", [False, True])
def test_a_server_started_while_it_was_being_read_is_not_stopped(run, aws, stopped_again):
    """꺼진 것으로 읽은 직후에 켜졌다. 본 시각(읽기를 마친 시각)이 시작보다 뒤라 새 실행 구간을 끊으면 안 된다."""
    aws.run()
    run(at(9, 30))
    aws.now = at(9, 58)
    aws.stop(logged=False)
    ticks = iter([at(10), at(10, 0, 3), at(10, 0, 4)])
    run.collector._now = lambda: next(ticks)
    run.collector.collect(ACCT, reader(aws))
    run.collector._now = lambda: aws.now
    aws.now = at(10, 0, 1)
    aws.start()
    if stopped_again:
        aws.now = at(10, 8)
        aws.stop()
    for when in (at(10, 20), at(10, 40), at(11)):
        run(when)
    assert [(i.start, i.end) for i in run.cost()[1][SERVER].intervals] == [
        (at(9), at(10, 0, 1)), (at(10, 0, 1), at(10, 8) if stopped_again else None)]


def test_an_explained_stop_is_not_kept_for_a_later_missing_one(run, aws):
    aws.delay = timedelta(minutes=12)
    aws.run()
    run(at(9, 30))
    aws.now = at(9, 58)
    aws.stop()
    run(at(10))
    for minute, act in ((5, aws.start), (6, lambda: aws.stop(logged=False)), (8, aws.start)):
        aws.now = at(10, minute)
        act()
    run(at(10, 21))
    assert [(i.start, i.end) for i in run.cost()[1][SERVER].intervals] == [(at(9), at(9, 58)), (at(10, 5), at(10, 8)), (at(10, 8), None)]
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}


def test_only_the_creation_of_the_ended_server_learns_of_the_disk(run, aws):
    """같은 이름의 앞 서버와 다른 서버의 생성 기록은 건드리지 않고, 출처도 바꾸지 않는다."""
    other = replace(SERVER, resource_id="i-2")
    run.store.save([created_server(SERVER, at(8), uc.CLOUD_AUDIT, instance_type="t3.micro", public_ip=False, volumes=()),
                    changed(SERVER, uc.STARTED, at(8), uc.CLOUD_AUDIT), changed(SERVER, uc.DELETED, at(8, 30), uc.CLOUD_AUDIT),
                    created_server(other, at(9, 5), uc.CLOUD_AUDIT, instance_type="t3.micro", public_ip=False, volumes=())], collected_at=at(9))
    aws.run()
    run(at(9, 10))
    keep_the_disk(aws)
    aws.now = at(10)
    aws.terminate()
    run(at(10, 10))
    made = {(e.key, e.occurred_at): (e.volumes, e.source) for e in run.store.load(ACCT) if e.event_type == uc.CREATED and e.key.kind == uc.INSTANCE}
    assert made == {(SERVER, at(8)): ((), uc.CLOUD_AUDIT), (other, at(9, 5)): ((), uc.CLOUD_AUDIT),
                    (SERVER, at(9)): ((uc.AttachedVolume("vol-1", None),), uc.CLOUD_AUDIT)}


@pytest.mark.parametrize("ending", ["stop", "terminate"])
def test_a_record_later_than_the_wait_replaces_the_time_cpc_wrote(run, aws, ending):
    aws.delay = timedelta(minutes=35)
    aws.run()
    run(at(9, 50))
    aws.now = at(10)
    getattr(aws, ending)()
    for minute in (10, 20, 30):
        run(at(10, minute))
    assert run.cost()[1][SERVER].reasons == (uc.WEAK_SOURCE,)
    for when in (at(10, 40), at(12)):
        run(when)
    result, by_key = run.cost()
    assert hours(by_key[SERVER], at(12)) == 1 and result.confirmed


# ---- 휴지통 ----
def bin_state(run, key=DISK):
    cost = run.cost()[1][key]
    return hours(cost, run.aws.now), cost.bin_unknown, cost.recycle_bin > 0, cost.reasons


def test_a_disk_in_the_recycle_bin_costs_until_it_is_really_gone(run, aws):
    aws.keep_days = 1
    aws.run()
    run(at(9, 10))
    aws.now = at(10)
    aws.terminate()
    run(at(12))
    assert bin_state(run) == (3, False, True, ())                  # 09시~10시 사용, 10시~12시 휴지통
    assert hours(run.cost()[1][SERVER], at(12)) == 1
    aws.servers.clear()
    run(at(10, 30) + timedelta(days=1))
    run(at(9) + timedelta(days=3))
    assert bin_state(run)[:3] == (25, False, True)                 # 영구 삭제 뒤에는 늘지 않는다


def test_a_disk_deleted_without_a_bin_is_known_to_be_gone(run, aws):
    aws.run()
    run(at(9, 10))
    aws.now = at(10)
    aws.terminate()
    run(at(10, 5))
    assert bin_state(run)[1]                                       # 막 지웠으면 아직 휴지통 목록에 안 보일 수 있다
    run(at(11, 20))
    assert bin_state(run)[1]                                       # 다음 회차가 10:05의 기록부터 다시 읽는다
    run(at(11, 21))
    assert bin_state(run) == (1, False, False, ())


def test_an_old_deletion_that_left_the_bin_before_we_looked_stays_unknown(run, aws):
    aws.run()
    run(at(9, 10))
    aws.now = at(10)
    aws.terminate()
    aws.servers.clear()
    run(at(10, 1) + timedelta(days=1))
    run(at(12) + timedelta(days=1))
    assert bin_state(run)[1]


def test_without_the_bin_permission_a_deletion_stays_unknown_but_the_round_completes(run, aws):
    aws.fail["volumes_bin"] = refused("UnauthorizedOperation")
    aws.run()
    run(at(9, 10))
    aws.now = at(10)
    aws.terminate()
    done = run(at(11))
    assert (done.problem, done.recycle_bin_problem, done.collected_until) == (None, "denied", at(10, 45))
    assert bin_state(run)[1]


def test_a_disk_whose_end_was_only_noticed_is_not_said_to_be_unkept(run, aws):
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    aws.disks.clear()
    for when in (at(10), at(10, 30), at(12)):
        run(when)
    assert bin_state(run)[1]


@pytest.mark.parametrize("also_noticed", [False, True])
def test_a_disk_deleted_on_its_own_without_a_bin_is_known_to_be_gone(run, aws, also_noticed):
    """서버와 상관없이 지운 디스크. 같은 시각에 `cpc_record`가 함께 있어도 감사 로그의 삭제로 판단한다."""
    sources = [uc.CLOUD_AUDIT, *([uc.CPC_RECORD] if also_noticed else [])]
    run.store.save([created_volume(DISK, at(9), uc.RESOURCE_READ, size_gb=8, volume_type="gp3"),
                    *(changed(DISK, uc.DELETED, at(12), s) for s in sources)], collected_at=at(12))
    run(at(13))
    run(at(14, 16))
    assert bin_state(run) == (3, False, False, ())


def test_a_disk_that_may_have_ended_earlier_is_not_said_to_be_unkept(run, aws):
    """앞 서버와 함께 지워졌는지 모르는 디스크가 뒤 서버와 함께 끝났다. 언제 지워졌는지 모르므로 그 시각의 삭제로 적지 않는다."""
    first, second = SERVER, replace(SERVER, resource_id="i-2")
    made = [created_server(k, when, uc.CLOUD_AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume("vol-1", gone)])
            for k, when, gone in ((first, at(9), True), (first, at(9), False), (second, at(11), True))]
    run.store.save([*made, created_volume(DISK, at(9), uc.RESOURCE_READ, size_gb=8, volume_type="gp3"),
                    changed(first, uc.DELETED, at(10), uc.CLOUD_AUDIT), changed(second, uc.DELETED, at(12), uc.CLOUD_AUDIT)], collected_at=at(12))
    run(at(13))
    run(at(14, 16))
    assert bin_state(run) == (3, True, False, (uc.DISK_END_UNKNOWN,))


def delete_the_disk(aws):
    disk = aws.disks["vol-1"]
    aws.drop("vol-1")
    aws.record("DeleteVolume", None, {"volumeId": "vol-1"})
    return disk


def deleted_at_ten(run, aws, keep_days=7):
    aws.keep_days = keep_days
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    aws.now = at(10)
    return delete_the_disk(aws)


@pytest.mark.parametrize("before", ["volumes_bin", "describe_volumes"])
def test_a_disk_restored_between_the_two_lists_is_not_said_to_be_unkept(run, aws, monkeypatch, before):
    disk = deleted_at_ten(run, aws)
    lists = {"volumes_bin": "list_volumes_in_recycle_bin", "describe_volumes": "get_paginator"}
    read = getattr(aws, lists[before])

    def restore_first(*args, **kw):
        if aws.now == at(10, 25) and args in ((), ("describe_volumes",)):
            aws.binned.clear()
            aws.disks["vol-1"] = disk
        return read(*args, **kw)
    monkeypatch.setattr(aws, lists[before], restore_first)
    for when in (at(10, 25), at(10, 45), at(12)):
        run(when)
    assert at(10) not in {e.kept_until for e in run.store.load(ACCT)}
    assert uc.WEAK_SOURCE in run.cost()[1][DISK].reasons


def test_a_disk_restored_and_deleted_again_before_we_looked_is_not_said_to_be_unkept(run, aws):
    aws.delay = timedelta(minutes=12)
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    aws.binned.clear()
    aws.now, aws.keep_days = at(10, 20), 0
    delete_the_disk(aws)
    run(at(10, 25))                                                # 둘째 삭제의 호출 기록이 아직 안 보인다
    assert bin_state(run)[1]
    for when in (at(10, 35), at(10, 45), at(12)):
        run(when)
    assert at(10) not in {e.kept_until for e in run.store.load(ACCT)}
    assert bin_state(run) == (pytest.approx(1 + 20 / 60), False, True, (uc.CREATE_MISSING,))


def test_being_nowhere_is_settled_only_after_the_records_up_to_then_are_read(run, aws):
    deleted_at_ten(run, aws, keep_days=0)
    run(at(10, 25))
    run(at(10, 39))
    assert bin_state(run)[1]
    aws.fail["DeleteSnapshot"] = refused("AccessDeniedException")
    run(at(11))
    assert bin_state(run)[1]
    aws.fail.clear()
    run(at(10, 24) + timedelta(days=2))                            # 처음 본 때가 하루 안이면 늦게 확정해도 된다
    assert bin_state(run) == (1, False, False, ())


@pytest.mark.parametrize("seen_alive", [True, False])
def test_a_restored_disk_deleted_again_is_costed_only_until_then(run, aws, seen_alive):
    disk = deleted_at_ten(run, aws)
    run(at(10, 30))
    aws.binned.clear()
    aws.now, aws.disks["vol-1"], aws.keep_days = at(11), disk, 0   # 11시에 되살렸다
    if seen_alive:
        run(at(11))
    aws.now = at(11, 4)
    delete_the_disk(aws)
    for when in (at(11, 10), at(11, 20), at(11, 40), at(13)):
        run(when)
    cost = run.cost()[1][DISK]
    assert hours(cost, at(13)) == pytest.approx(2 + 4 / 60) and not cost.bin_unknown
    assert cost.reasons == ((uc.WEAK_SOURCE,) if seen_alive else (uc.CREATE_MISSING,))
    assert [(e.occurred_at, e.size_gb, e.volume_type) for e in run.store.load(ACCT) if e.source == uc.CPC_RECORD] == (
        [(at(11), 8, "gp3")] if seen_alive else [])


def restored_right_after_the_bin_was_read(run, aws, monkeypatch, shown):
    """10시에 지운 디스크를 10시 4분에 휴지통에서 보았고, 그 직후 되살렸다. `shown`이면 이어서 읽은 자원 목록에도 나온다."""
    disk, read = deleted_at_ten(run, aws), aws.list_volumes_in_recycle_bin

    def then_restore(*args, **kw):
        page = read(*args, **kw)
        if aws.now == at(10, 4) and page["Volumes"]:
            aws.binned.clear()
            aws.disks.update({"vol-1": disk} if shown else {})
        return page
    monkeypatch.setattr(aws, "list_volumes_in_recycle_bin", then_restore)
    run(at(10, 4))
    aws.disks["vol-1"] = disk


@pytest.mark.parametrize("shown", [True, False])
@pytest.mark.parametrize("keep_days, hours_kept", [(0, 0), (7, 3)])
def test_a_disk_restored_and_deleted_again_within_minutes_is_costed_only_until_then(run, aws, monkeypatch, shown, keep_days, hours_kept):
    restored_right_after_the_bin_was_read(run, aws, monkeypatch, shown)
    aws.now, aws.keep_days = at(10, 5), keep_days
    delete_the_disk(aws)
    for when in (at(10, 14), at(10, 24), at(10, 40), at(13, 5)):
        run(when)
    cost = run.cost()[1][DISK]
    assert hours(cost, at(13, 5)) == pytest.approx(1 + 5 / 60 + hours_kept) and not cost.bin_unknown
    assert cost.reasons == ((uc.WEAK_SOURCE,) if shown else (uc.CREATE_MISSING,))
    assert [e.occurred_at for e in run.store.load(ACCT) if e.source == uc.CPC_RECORD] == ([at(10, 4)] if shown else [])
    assert run.collector._unrecorded[ACCT, REGION] == []            # 적은 것을 회차마다 다시 적지 않는다


def test_a_restored_disk_that_is_gone_again_is_kept_even_without_the_bin_permission(run, aws):
    aws.fail["volumes_bin"] = refused("UnauthorizedOperation")
    disk = deleted_at_ten(run, aws)
    run(at(10, 30))
    aws.disks["vol-1"] = disk
    run(at(11))
    aws.now = at(11, 4)
    delete_the_disk(aws)
    for when in (at(11, 10), at(11, 20), at(11, 40)):
        run(when)
    assert [e.occurred_at for e in run.store.load(ACCT) if e.source == uc.CPC_RECORD] == [at(11)]


@pytest.mark.parametrize("shown", [at(10, 4), at(10, 8)])
def test_a_disk_still_shown_after_it_went_into_the_bin_is_not_a_restored_one(run, aws, shown):
    """자원 목록이 늦게 바뀌었다. 다음에 보니 처음 지운 그대로 휴지통에 있다."""
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    run(shown)
    aws.disks.clear()
    for when in (at(10, 14), at(10, 24), at(10, 40), at(13)):
        run(when)
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}
    assert bin_state(run) == (4, False, True, ())


def written(run):
    return [(e.event_type, e.occurred_at) for e in run.store.load(ACCT) if e.source == uc.CPC_RECORD]


def rounds(run, aws, *times, bin_fails=()):
    for when in times:
        aws.fail.update({"volumes_bin": refused("UnauthorizedOperation")} if when in bin_fails else {})
        run(when)
        aws.fail.pop("volumes_bin", None)


@pytest.mark.parametrize("failed", [(at(10, 14),), (at(10, 14), at(10, 24)), (at(10, 14), at(10, 24), at(10, 34), at(12))])
def test_a_bin_that_could_not_be_read_is_not_an_empty_bin(run, aws, failed):
    """10시 4분에 잠깐 보인 것은 목록이 늦은 것이다. 휴지통을 못 읽는 동안 되살린 것으로 적으면 그 뒤 휴지통 요금이 사라진다."""
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    run(at(10, 4))
    aws.disks.clear()
    rounds(run, aws, at(10, 14), at(10, 24), at(10, 34), at(12), bin_fails=failed)
    assert written(run) == [] and hours(run.cost()[1][DISK], at(12)) == 3
    run(at(14))
    assert written(run) == [] and bin_state(run) == (5, False, True, ())
    assert run.collector._unrecorded[ACCT, REGION] == []


def test_a_bin_first_read_after_its_time_ran_out_says_nothing_about_a_restore(run, aws):
    aws.disks["vol-1"] = deleted_at_ten(run, aws, keep_days=1)
    run(at(10, 4))
    aws.disks.clear()
    day = timedelta(days=1)
    rounds(run, aws, at(10, 14), at(9) + day, bin_fails=(at(10, 14), at(9) + day))
    aws.binned.clear()
    run(at(11) + day)
    assert written(run) == [] and bin_state(run) == (25, False, True, ())


@pytest.mark.parametrize("keep_days, hours_kept", [(0, 0), (7, 3)])
def test_a_restore_is_kept_while_the_bin_cannot_be_read_once_a_second_deletion_shows_it(run, aws, monkeypatch, keep_days, hours_kept):
    restored_right_after_the_bin_was_read(run, aws, monkeypatch, True)
    aws.now, aws.keep_days = at(10, 5), keep_days
    delete_the_disk(aws)
    rounds(run, aws, at(10, 14), at(10, 24), at(10, 40), bin_fails=(at(10, 14), at(10, 24), at(10, 40)))
    assert written(run) == [(uc.CREATED, at(10, 4))]
    rounds(run, aws, at(11), at(13, 5))
    assert hours(run.cost()[1][DISK], at(13, 5)) == pytest.approx(1 + 5 / 60 + hours_kept)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("keep_days, hours_kept", [(0, 0), (7, 3)])
def test_a_restore_seen_before_the_first_bin_was_read_is_kept(run, aws, late, keep_days, hours_kept):
    """10시에 지우고 두 목록을 읽기 전에 되살렸다. 휴지통은 비어 있었고 자원 목록에만 보였는데, 10시 5분에 또 지웠다. `late`면 그 기록이 늦다."""
    disk = deleted_at_ten(run, aws)
    aws.binned.clear()
    aws.disks["vol-1"] = disk
    run(at(10, 4))
    aws.now, aws.keep_days = at(10, 5), keep_days
    delete_the_disk(aws)
    second = aws.log.pop()
    rounds(run, aws, *([at(10, 14), at(10, 19)] if late else []))
    assert written(run) == []
    aws.log.append(second)
    rounds(run, aws, at(10, 20), at(10, 30), at(10, 40), at(13, 5))
    cost = run.cost()[1][DISK]
    assert written(run) == [(uc.CREATED, at(10, 4))]
    assert hours(cost, at(13, 5)) == pytest.approx(1 + 5 / 60 + hours_kept) and not cost.confirmed
    assert run.collector._unrecorded[ACCT, REGION] == []


@pytest.mark.parametrize("bin_fails", [(), (at(10, 14), at(10, 24), at(10, 34), at(12))])
def test_a_disk_that_left_the_bin_early_was_restored_even_if_no_record_says_so(run, aws, bin_fails):
    """10시 4분에 두 목록에 모두 있던 디스크가 둘 다에서 없어졌는데 기록이 없다. 휴지통을 다시 읽어 없는 것을 본 뒤에 적는다."""
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    run(at(10, 4))
    aws.disks.clear()
    aws.binned.clear()
    rounds(run, aws, at(10, 14), at(10, 24), at(10, 34), at(12), bin_fails=bin_fails)
    assert ((uc.CREATED, at(10, 4)) in written(run)) == (not bin_fails)
    rounds(run, aws, at(13), at(13, 10), at(13, 20), at(15))
    (_, first), (what, gone) = written(run)
    assert first == at(10, 4) and what == uc.DELETED and not run.cost()[1][DISK].confirmed
    assert hours(run.cost()[1][DISK], at(15)) == (gone - at(9)) / timedelta(hours=1)


def test_a_disk_seen_well_after_its_deletion_was_restored_even_if_it_vanishes_without_a_record(run, aws):
    disk = deleted_at_ten(run, aws, keep_days=0)
    run(at(10, 14))
    aws.disks["vol-1"] = disk
    run(at(10, 24))
    aws.disks.clear()
    rounds(run, aws, at(10, 34), at(10, 44), at(10, 54), at(11, 4), at(12))
    assert written(run)[0] == (uc.CREATED, at(10, 24)) and hours(run.cost()[1][DISK], at(12)) > 1.4


def test_a_sighting_waits_while_the_audit_was_never_read(run, aws):
    """서비스를 다시 켠 뒤 호출 기록을 아직 한 번도 못 읽었다."""
    aws.disks["vol-1"] = deleted_at_ten(run, aws, keep_days=0)
    run(at(10, 1))
    run.collector = UsageCollector(run.store, now=lambda: aws.now)
    aws.fail["DeleteVolume"] = refused("AccessDeniedException")
    run(at(10, 4))
    aws.disks.clear()
    for when in (at(10, 14), at(12)):
        assert run(when).collected_until is None
    assert written(run) == []
    aws.fail.clear()
    run(at(12, 10))
    assert written(run) == [] and run.collector._unrecorded[ACCT, REGION] == []


@pytest.mark.parametrize("seen_after, bin_after", [(0, 0), (0, 2), (1, 0), (1, 2), (3, 2)])
def test_a_disk_shown_while_it_was_going_into_the_bin_is_not_a_restored_one(run, aws, seen_after, bin_after):
    """지우기 시작한 시각, 목록에 아직 보인 시각, 휴지통에 들어간 시각이 몇 초씩 다르다."""
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    aws.binned["vol-1"]["RecycleBinEnterTime"] = at(10, 0, bin_after)
    run(at(10, 0, seen_after))
    aws.disks.clear()
    rounds(run, aws, at(10, 10), at(10, 20), at(10, 30), at(13))
    assert written(run) == [] and bin_state(run) == (4, False, True, ())
    assert run.collector._unrecorded[ACCT, REGION] == []


def test_a_sighting_at_the_moment_of_the_second_deletion_is_kept_once(run, aws):
    disk = deleted_at_ten(run, aws)
    aws.binned.clear()
    aws.now, aws.disks["vol-1"], aws.keep_days = at(10, 4), disk, 0
    aws.disks["vol-1"] = delete_the_disk(aws)
    aws.log[-1], second = aws.log[-2], aws.log[-1]                 # 그 기록은 다음 회차에야 보인다
    run(at(10, 4))
    aws.log[-1] = second
    aws.disks.clear()
    rounds(run, aws, at(10, 14), at(10, 24), at(10, 34), at(12))
    assert written(run) == [(uc.CREATED, at(10, 4))] and hours(run.cost()[1][DISK], at(12)) == pytest.approx(1 + 4 / 60)
    assert run.collector._unrecorded[ACCT, REGION] == []


@pytest.mark.parametrize("shows_up", [at(11, 14), at(11, 16)])
def test_a_sighting_is_kept_as_long_as_a_late_second_deletion_can_still_be_read(run, aws, shows_up):
    """10시에 다시 보인 디스크를 10시 3분에 또 지웠고 그 기록이 한 시간 넘게 늦다. 겹쳐 읽는 동안 오면 본 시각도 남는다."""
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    aws.now = at(9, 59)
    aws.disks["vol-1"] = delete_the_disk(aws)
    run(at(10))
    aws.now = at(10, 3)
    delete_the_disk(aws)
    second = aws.log.pop()
    times = [at(10, 15) + timedelta(minutes=10 * n) for n in range(10)]
    rounds(run, aws, *(t for t in times if t < shows_up))
    aws.log.append(second)
    rounds(run, aws, *(t for t in times if t >= shows_up), at(12, 30))
    assert written(run) == [(uc.CREATED, at(10))] and hours(run.cost()[1][DISK], at(12, 30)) == pytest.approx(1 + 3 / 60)
    assert run.collector._unrecorded[ACCT, REGION] == []


def test_a_second_deletion_the_next_round_still_reads_first_keeps_the_sighting(run, aws):
    """또 지운 때와 없어진 것을 처음 본 때가 같고, 다음 회차가 바로 그 시각부터 다시 읽는다."""
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    aws.now = at(9, 59)
    aws.disks["vol-1"] = delete_the_disk(aws)
    run(at(10))
    aws.now = at(10, 15)
    delete_the_disk(aws)
    second = aws.log.pop()
    rounds(run, aws, at(10, 15), at(10, 45), at(11, 30))
    assert run.cost()[1][DISK].bin_unknown and written(run) == []
    aws.log.append(second)
    rounds(run, aws, at(11, 35), at(12, 30))
    assert written(run) == [(uc.CREATED, at(10))] and hours(run.cost()[1][DISK], at(12, 30)) == pytest.approx(1 + 15 / 60)
    assert run.collector._unrecorded[ACCT, REGION] == []


def test_a_sighting_soon_after_the_second_deletion_is_not_another_restore(run, aws):
    """10시와 10시 4분에 지웠다. 10시 6분에 보인 것은 첫 삭제에서는 5분이 넘었지만 둘째 삭제의 목록이 늦은 것이다."""
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    aws.binned.clear()
    aws.now, aws.keep_days = at(10, 4), 0
    aws.disks["vol-1"] = delete_the_disk(aws)
    run(at(10, 6))
    aws.disks.clear()
    rounds(run, aws, at(10, 16), at(10, 26), at(12))
    assert written(run) == [] and hours(run.cost()[1][DISK], at(12)) == pytest.approx(1 + 4 / 60)


def test_a_disk_that_comes_back_while_its_first_sighting_is_undecided_is_costed_without_a_break(run, aws):
    disk = deleted_at_ten(run, aws)
    aws.disks["vol-1"] = disk
    run(at(10, 4))
    aws.disks.clear()
    late = tuple(at(10, m) for m in (14, 24, 34, 44))
    rounds(run, aws, *late, bin_fails=late)
    aws.binned.clear()
    aws.disks["vol-1"] = disk                                      # 정말 되살렸다
    rounds(run, aws, at(11), at(11, 10), at(11, 20), at(12))
    cost = run.cost()[1][DISK]
    assert hours(cost, at(12)) == 3 and not cost.bin_unknown and cost.intervals[-1].end is None
    assert written(run) == [(uc.CREATED, at(11))]                   # 10시 4분에 보인 것은 늦은 목록이었다


@pytest.mark.parametrize("bin_fails", [False, True])
def test_a_disk_restored_twice_is_followed_the_second_time_too(run, aws, bin_fails):
    """되살린 것을 보고 적기 전에 다시 지우고 또 되살렸다. 앞의 것을 적은 뒤에 지금 있는 디스크도 이어서 센다."""
    times = [at(10, m) for m in range(10, 60, 10)] + [at(11), at(12)]
    disk = deleted_at_ten(run, aws)
    aws.binned.clear()
    aws.disks["vol-1"] = disk
    rounds(run, aws, times[0], bin_fails=times if bin_fails else ())
    aws.now = at(10, 12)
    delete_the_disk(aws)
    aws.binned.clear()
    aws.disks["vol-1"] = disk
    rounds(run, aws, *times[1:], bin_fails=times if bin_fails else ())
    cost = run.cost()[1][DISK]
    assert hours(cost, at(12)) == 3 and not cost.bin_unknown and cost.intervals[-1].end is None
    assert run.collector._unrecorded[ACCT, REGION] == []


def test_a_second_deletion_whose_record_came_late_brings_the_cost_back(run, aws):
    """되살렸다가 10시 20분에 다시 지웠는데 그 기록만 늦다. 겹쳐 읽는 동안 오면 확정하지 않고, 그보다 늦으면(서비스를 다시 켤 때) 확정한 것을 버린다."""
    deleted_at_ten(run, aws)
    aws.binned.clear()
    aws.keep_days = 0
    run(at(10, 25))
    for when in (at(10, 40), at(11, 40)):
        run(when)
        assert bin_state(run)[1]
    run(at(11, 41))
    assert bin_state(run) == (1, False, False, ())                 # 여기까지는 둘째 삭제를 알 길이 없다
    run.store.save([changed(DISK, uc.DELETED, at(10, 20), uc.CLOUD_AUDIT)], collected_at=at(11, 45))
    total, unknown, _, reasons = bin_state(run)
    assert (total, unknown, reasons) == (pytest.approx(1 + 20 / 60), True, (uc.CREATE_MISSING,))
    for when in (at(11, 50), at(13, 6)):
        run(when)
    assert bin_state(run)[:2] == (pytest.approx(1 + 20 / 60), False)


def test_a_disk_still_shown_right_after_its_deletion_is_not_a_restored_one(run, aws):
    disk = deleted_at_ten(run, aws, keep_days=0)
    aws.disks["vol-1"] = disk
    run(at(10, 4))
    aws.disks.clear()
    for when in (at(10, 14), at(10, 24), at(10, 40), at(12)):
        run(when)
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}
    assert bin_state(run) == (1, False, False, ())


def test_a_disk_restored_between_the_lists_and_deleted_again_soon_is_not_said_to_be_unkept(run, aws, monkeypatch):
    """먼저 읽은 목록에 이미 있어야 한다. 순서를 바꾸면 둘째 삭제의 늦은 기록이 오기 전에 잘못 확정한다."""
    aws.delay = timedelta(minutes=14)
    disk, listed = deleted_at_ten(run, aws), []
    lists = {name: getattr(aws, name) for name in ("list_volumes_in_recycle_bin", "get_paginator")}

    def reading(name):
        def read(*args, **kw):
            if aws.now == at(10, 25) and args in ((), ("describe_volumes",)):
                listed.append(name)
                if len(listed) == 2:
                    aws.binned.clear()
                    aws.disks["vol-1"] = disk
            return lists[name](*args, **kw)
        return read
    for name in lists:
        monkeypatch.setattr(aws, name, reading(name))
    run(at(10, 25))
    assert len(listed) == 2
    aws.now, aws.keep_days = at(10, 28), 0
    delete_the_disk(aws)
    for when in (at(10, 40), at(10, 50), at(12)):
        run(when)
    assert at(10) not in {e.kept_until for e in run.store.load(ACCT)}


def test_a_deletion_whose_record_came_late_is_known_to_be_unkept(run, aws):
    """그동안 처음 본 시각으로 적어 둔 `cpc_record`는 둘째 삭제가 아니다."""
    aws.delay = timedelta(minutes=35)
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 50))
    aws.now = at(10)
    delete_the_disk(aws)
    for when in (at(10, 10), at(10, 20), at(10, 30), at(10, 40), at(12)):
        run(when)
    assert (at(10, 10), uc.CPC_RECORD) in {(e.occurred_at, e.source) for e in run.store.load(ACCT)}
    assert bin_state(run) == (1, False, False, ())


def test_a_disk_back_soon_after_its_deletion_is_restored_from_when_it_was_first_seen(run, aws):
    aws.disks["vol-1"] = deleted_at_ten(run, aws)
    aws.binned.clear()
    for when in (at(10, 4), at(10, 14), at(10, 24)):
        run(when)
    assert [e.occurred_at for e in run.store.load(ACCT) if e.source == uc.CPC_RECORD] == [at(10, 4)]


def test_a_disk_missing_from_one_list_only_leaves_no_trace(run, aws):
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    disk = aws.disks.pop("vol-1")
    run(at(10))
    aws.disks["vol-1"] = disk
    for when in (at(10, 10), at(10, 20), at(12)):
        run(when)
    assert uc.CPC_RECORD not in {e.source for e in run.store.load(ACCT)}


@pytest.mark.parametrize("made,together", [(at(9), False), (at(9, 54), False), (at(9, 59), True), (None, True)])
def test_a_disk_made_well_before_the_server_did_not_come_with_it(run, aws, made, together):
    """두 출처의 시각은 5분까지 다를 수 있다. 자원 목록에 없어 만든 시각을 모르는 디스크는 빼지 않는다."""
    if made:
        aws.now = made
        aws.disk("vol-2", 50)
    aws.now = at(10)
    aws.run()
    aws.servers["i-1"]["BlockDeviceMappings"].append({"Ebs": {"VolumeId": "vol-2", "AttachTime": at(10, 1), "DeleteOnTermination": False}})
    run(at(10, 20))
    assert disks_of_the_server(run) == {("vol-1", True), *([("vol-2", False)] if together else [])}


def test_a_restored_disk_is_costed_once_and_without_a_break(run, aws):
    aws.keep_days = 7
    aws.run(disks=(("vol-1", 8, False),))
    run(at(9, 10))
    aws.now = at(10)
    disk = aws.disks["vol-1"]
    aws.drop("vol-1")
    aws.record("DeleteVolume", None, {"volumeId": "vol-1"})
    run(at(10, 30))
    aws.binned.clear()
    aws.disks["vol-1"] = disk                                      # 11시에 되살렸다
    for when in (at(11), at(11, 30), at(13)):
        run(when)
    total_hours, unknown, _, reasons = bin_state(run)
    assert (total_hours, unknown, reasons) == (4, False, (uc.WEAK_SOURCE,)) and run.cost()[1][DISK].uncosted == ()


def test_a_disk_restored_after_its_server_took_it_is_not_left_behind(run, aws):
    """서버와 함께 지워져 휴지통에 있던 것을 되살렸다. 설정을 꺼서 남은 디스크와 달리 앞의 삭제는 그대로 확실하다."""
    aws.keep_days = 7
    aws.run()
    disk = aws.disks["vol-1"]
    run(at(9, 10))
    aws.now = at(10)
    aws.terminate()
    run(at(10, 30))
    aws.binned.clear()
    aws.disks["vol-1"] = disk
    for when in (at(11), at(11, 30), at(13)):
        run(when)
    assert disks_of_the_server(run) == {("vol-1", True)}
    total_hours, unknown, _, reasons = bin_state(run)
    assert (total_hours, unknown, reasons) == (4, False, (uc.WEAK_SOURCE,))


def test_the_deletion_of_another_disk_does_not_hide_the_one_left_behind(run, aws):
    aws.run(disks=(("vol-1", 8, True), ("vol-2", 8, True)))
    run(at(9, 10))
    keep_the_disk(aws)
    keep_the_disk(aws, 1)
    aws.now = at(10)
    aws.terminate()
    aws.now = at(10, 2)
    aws.drop("vol-2")
    aws.record("DeleteVolume", None, {"volumeId": "vol-2"})
    run(at(10, 10))
    assert disks_of_the_server(run) == {("vol-1", None), ("vol-2", True)}
    assert hours(run.cost()[1][DISK], at(11)) == 2


def test_a_disk_left_behind_is_not_written_as_made_again(run, aws):
    """서버가 지워진 직후에는 지워지는 중인지 남은 것인지 모른다. 남은 것으로 밝혀지면 다시 생긴 것으로 적지 않는다."""
    aws.run()
    run(at(9, 10))
    keep_the_disk(aws)
    aws.now = at(10)
    aws.terminate()
    for when in (at(10, 4), at(10, 20), at(11)):
        run(when)
    assert [e.source for e in run.store.load(ACCT) if e.key == DISK and e.event_type == uc.CREATED] == [uc.RESOURCE_READ]
    assert run.cost()[1][DISK].reasons == (uc.DISK_END_UNKNOWN,) and hours(run.cost()[1][DISK], at(11)) == 2


def test_a_restored_disk_keeps_the_type_read_now(run, aws):
    """단가를 받아 둔 종류가 아니다. 되살린 뒤의 구간도 다른 종류의 단가로 계산하지 않는다."""
    aws.keep_days = 7
    aws.run(disks=(("vol-1", 8, False),))
    aws.disks["vol-1"]["VolumeType"] = "io2"
    run(at(9, 10))
    aws.now = at(10)
    disk = aws.disks["vol-1"]
    aws.drop("vol-1")
    aws.record("DeleteVolume", None, {"volumeId": "vol-1"})
    run(at(10, 30))
    aws.binned.clear()
    aws.disks["vol-1"] = disk
    for when in (at(11), at(11, 30)):
        run(when)
    made = [e for e in run.store.load(ACCT) if e.key == DISK and e.event_type == uc.CREATED]
    assert {(e.source, e.size_gb, e.volume_type) for e in made} == {(uc.RESOURCE_READ, 8, "io2"), (uc.CPC_RECORD, 8, "io2")}
    assert (run.cost()[1][DISK].storage, run.cost()[1][DISK].uncosted) == (0, ("no_price",))


def test_a_disk_first_seen_in_the_bin_is_recorded_with_its_size_and_type(aws):
    aws.binned["vol-1"] = {"VolumeId": "vol-1", "Size": 20, "VolumeType": "gp2", "CreateTime": at(8), "RecycleBinEnterTime": at(9), "RecycleBinExitTime": at(23)}
    made, gone = (r.event for r in reader(aws).recycle_bin())
    assert (made.event_type, made.occurred_at, made.size_gb, made.volume_type) == (uc.CREATED, at(8), 20, "gp2")
    assert (gone.event_type, gone.occurred_at, gone.kept_until) == (uc.DELETED, at(9), at(23))


def test_every_page_of_the_bin_is_read(aws):
    for n in range(3):
        aws.binned[f"vol-{n}"] = {"VolumeId": f"vol-{n}", "Size": 8, "VolumeType": "gp3", "CreateTime": at(8), "RecycleBinEnterTime": at(9), "RecycleBinExitTime": at(23)}
        aws.binned[f"snap-{n}"] = {"SnapshotId": f"snap-{n}", "RecycleBinEnterTime": at(9), "RecycleBinExitTime": at(23)}
    found = [r.event for r in reader(aws).recycle_bin() if r.event.event_type == uc.DELETED]
    assert len(found) == 6 and {e.kept_until for e in found} == {at(23)}


@pytest.mark.parametrize("missing", [None, "RecycleBinEnterTime", "RecycleBinExitTime"])
def test_a_bin_answer_without_its_times_is_not_read(aws, missing):
    item = {"VolumeId": "vol-1", "Size": 8, "VolumeType": "gp3", "CreateTime": at(8), "RecycleBinEnterTime": at(9), "RecycleBinExitTime": at(23)}
    item.pop(missing, None)
    aws._bin = lambda name, *_: ([item] if name == "volumes_bin" else [], {})
    if missing is None:
        assert len(reader(aws).recycle_bin()) == 2
        return
    with pytest.raises(CloudUnavailable):
        reader(aws).recycle_bin()
