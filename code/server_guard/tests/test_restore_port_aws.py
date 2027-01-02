"""격리 복원 포트의 AWS 구현(설계 5-4). moto로 돌리고, moto에 없는 토큰 조회·콘솔 출력·호출 기록과 장애는 감싼 클라이언트가 흉내 낸다."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from functools import cache

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ClientError, ReadTimeoutError
from moto import mock_aws

from server_guard.aws_temps import SETTLED_AFTER
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.content_check import InMemoryContentLedger, check_content, recover_content_checks
from server_guard.executor import DurableIntentLog
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotPermitted, NotSupported
from server_guard.restore_journal import CreationJournal
from server_guard.restore_port_aws import AwsIsolatedRestore, CheckerNetwork

RID = "content-check-1"
TAGS = {"env": "test", "purpose": "restore-check", "cleanup-request-id": RID, "content-check": "1"}
GOOD = "files=1;bytes=2;checksum=" + "a" * 64


def _refused(code: str = "UnauthorizedOperation", status: int = 403) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": ""}, "ResponseMetadata": {"HTTPStatusCode": status}}, "op")


class _Ec2:
    """moto 위에 얹은 클라이언트. `hidden`인 동안 조회에 보이지 않고, `lose`에 넣은 호출은 만든 뒤 응답을 잃는다."""

    def __init__(self, real) -> None:
        self.real, self.calls, self.lose, self.fail, self.hidden, self.tokens, self.trail = real, [], set(), {}, False, {}, []
        self.console = GOOD

    def __getattr__(self, name):
        def call(**kw):
            self.calls.append((name, kw))
            if name in self.fail:
                raise self.fail[name]
            if name.startswith("describe_") and self.hidden and ("VolumeIds" in kw or "InstanceIds" in kw):
                raise _refused("InvalidVolume.NotFound", 400)
            out = getattr(self.real, name)(**kw)
            if name in ("create_volume", "run_instances"):
                rid = out.get("VolumeId") or out["Instances"][0]["InstanceId"]
                self.tokens[kw["ClientToken"]] = rid
                if name in self.lose:
                    raise ReadTimeoutError(endpoint_url="x")
            return out
        return call

    def get_paginator(self, name):
        outer = self

        class Pages:
            def paginate(self, Filters=()):
                if outer.hidden:
                    return [{"Volumes": [], "Reservations": []}]
                token = next((f["Values"][0] for f in Filters if f["Name"] == "client-token"), None)
                if token is None:
                    return outer.real.get_paginator(name).paginate(Filters=list(Filters))
                rid = outer.tokens.get(token)
                return [outer.real.describe_instances(InstanceIds=[rid])] if rid else [{"Reservations": []}]
        return Pages()

    def get_console_output(self, InstanceId, Latest):
        assert Latest is True
        script = next(kw["UserData"] for name, kw in self.calls if name == "run_instances")
        nonce = re.search(r"CPC-RESULT ([0-9a-f]{32}) error", script).group(1)
        return {"Output": self.console and f"boot\r\nCPC-RESULT {nonce} {self.console} END\r\n"}


@cache
def _first_image() -> str:
    """moto의 이미지 목록은 크고 늘 같다. 한 번만 받는다."""
    return boto3.client("ec2", region_name="ap-northeast-2").describe_images()["Images"][0]["ImageId"]


class World:
    def __init__(self, tmp_path) -> None:
        self.clock = 0.0
        self.path, self.real = tmp_path, boto3.client("ec2", region_name="ap-northeast-2")
        subnet = self.real.describe_subnets()["Subnets"][0]
        self.group = self.real.create_security_group(GroupName="checker", Description="x", VpcId=subnet["VpcId"])["GroupId"]
        self.real.revoke_security_group_egress(GroupId=self.group, IpPermissions=self.real.describe_security_groups(
            GroupIds=[self.group])["SecurityGroups"][0]["IpPermissionsEgress"])
        self.zone = subnet["AvailabilityZone"]
        self.source = self.real.create_volume(AvailabilityZone=self.zone, Size=1)["VolumeId"]
        self.snapshot = self.real.create_snapshot(VolumeId=self.source)["SnapshotId"]
        self.network = CheckerNetwork(subnet["SubnetId"], self.group, _first_image())
        self.now, self.ec2 = datetime.now(timezone.utc), _Ec2(self.real)
        self.before = {v["VolumeId"] for v in self.real.describe_volumes()["Volumes"]}

    def port(self) -> AwsIsolatedRestore:
        """부를 때마다 새 프로세스다. 디스크의 기록만 이어진다."""
        def trail(name, since, wanted):
            return [{"CloudTrailEvent": json.dumps(b)} for n, b in self.ec2.trail if n == name and wanted(b)]
        session = type("Session", (), {"client": staticmethod(lambda name, config: self.ec2)})()
        cloud = type("Cloud", (), {"ec2": self.ec2, "_trail": staticmethod(trail), "_session": session})()
        return AwsIsolatedRestore(cloud, self.network, CreationJournal(self.path / "journal.json"), plan_id="plan-1", now=lambda: self.now, sleep=lambda s: None)

    def sleep(self, seconds: float) -> None:
        self.clock += seconds

    def intents(self) -> DurableIntentLog:
        return DurableIntentLog(self.path / "intents.json")

    def check(self, port=None):
        return check_content(port or self.port(), InMemoryContentLedger(), self.intents(), volume_id=self.source, snapshot_id=self.snapshot, reference=None,
                             day="2026-12-29", account="acct", region="ap-northeast-2", sleep=self.sleep, monotonic=lambda: self.clock)

    def left(self) -> list[str]:
        """살아 있는 임시 자원. 원본과 처음부터 있던 볼륨은 뺀다."""
        servers = [i for r in self.real.describe_instances()["Reservations"] for i in r["Instances"] if i["State"]["Name"] != "terminated"]
        return [v["VolumeId"] for v in self.real.describe_volumes()["Volumes"] if v["VolumeId"] not in self.before] + [i["InstanceId"] for i in servers]

    def made(self, name: str) -> dict:
        return next(kw for n, kw in self.ec2.calls if n == name)

    def deleted(self) -> list[str]:
        return [kw.get("VolumeId") or kw["InstanceIds"][0] for n, kw in self.ec2.calls if n in ("delete_volume", "terminate_instances")]


@pytest.fixture
def world(tmp_path):
    with mock_aws():
        yield World(tmp_path)


def test_a_check_reads_the_backup_and_leaves_only_the_original(world):
    result = world.check()
    assert (result.check.status, result.check.level) == ("SUCCEEDED", "filesystem_readable")
    assert world.left() == [] and world.source not in world.deleted() and world.intents().pending() == []
    assert world.real.describe_volumes(VolumeIds=[world.source])["Volumes"][0]["State"] == "available"


def test_the_checker_has_no_role_no_address_and_ends_itself(world):
    world.check()
    kw = world.made("run_instances")
    assert "IamInstanceProfile" not in kw and "InstanceInitiatedShutdownBehavior" not in kw and kw["InstanceType"] == "t3.micro"
    assert (kw["MinCount"], kw["MaxCount"], kw["MetadataOptions"]["HttpTokens"]) == (1, 1, "required")
    net, = kw["NetworkInterfaces"]
    assert net["AssociatePublicIpAddress"] is False and net["Groups"] == [world.group]
    root = next(t["Tags"] for t in kw["TagSpecifications"] if t["ResourceType"] == "volume")
    assert "cleanup-request-id" not in {t["Key"] for t in root}               # 붙이면 기록에 없는 임시 볼륨으로 보여 정리가 멈춘다
    assert world.made("create_volume")["AvailabilityZone"] == world.zone


@pytest.mark.parametrize("direction", ["ingress", "egress"])
def test_a_security_group_with_any_rule_is_refused(world, direction):
    getattr(world.real, f"authorize_security_group_{direction}")(GroupId=world.group, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "10.0.0.0/8"}]}])
    assert world.check().check.reason == "launch_failed:NotSupported" and world.left() == []
    assert "run_instances" not in [n for n, _ in world.ec2.calls]


HERE = {"IpProtocol": "-1", "IpRanges": [{"CidrIp": "127.0.0.1/32"}]}


@pytest.mark.parametrize("rule, launched", [
    (HERE, True), ({**HERE, "IpRanges": [*HERE["IpRanges"], {"CidrIp": "10.0.0.0/8"}]}, False), ({**HERE, "Ipv6Ranges": [{"CidrIpv6": "::/0"}]}, False),
    ({**HERE, "PrefixListIds": [{"PrefixListId": "pl-1"}]}, False), ({**HERE, "SomethingNew": [1]}, False), ({"IpProtocol": "-1"}, False)],
    ids=["loopback", "one-more-range", "ipv6", "prefix-list", "unknown-target", "no-target"])
def test_the_only_outbound_rule_allowed_goes_nowhere(world, monkeypatch, rule, launched):
    """CloudFormation은 나가는 규칙이 없는 그룹을 만들지 못해, 템플릿은 127.0.0.1로만 가는 규칙을 둔다."""
    monkeypatch.setattr(world.ec2, "describe_security_groups", lambda **kw: {"SecurityGroups": [{"IpPermissions": [], "IpPermissionsEgress": [rule]}]}, raising=False)
    world.check()
    assert ("run_instances" in [n for n, _ in world.ec2.calls]) is launched and world.left() == []


@pytest.mark.parametrize("change", [{"State": "pending"}, {"Encrypted": True}, {"VolumeSize": 21}])
def test_a_backup_outside_the_first_scope_creates_nothing(world, change):
    snap = world.real.describe_snapshots(SnapshotIds=[world.snapshot])["Snapshots"][0]
    port = world.port()
    port._ec2 = type("E", (), {"describe_snapshots": lambda self, **kw: {"Snapshots": [{**snap, **change}]}})()
    with pytest.raises(NotSupported):
        port.restore_volume(world.snapshot, TAGS)
    assert world.port()._journal.rows() == []


@pytest.mark.parametrize("call", ["create_volume", "run_instances"])
def test_a_lost_response_is_found_again_and_cleaned(world, call):
    world.ec2.lose = {call}
    result = world.check()
    assert result.check.status == "FAILED" and world.left() == [] and world.intents().pending() == []


def test_the_request_is_saved_before_the_call(world):
    def crash(**kw):
        raise KeyboardInterrupt
    port = world.port()
    port._once = type("E", (), {"__getattr__": lambda self, n: crash if n == "create_volume" else getattr(world.ec2, n)})()
    with pytest.raises(KeyboardInterrupt):
        port.restore_volume(world.snapshot, TAGS)
    row, = world.port()._journal.rows(RID)
    assert row["state"] == "requested" and world.port().created_temps(RID) is None


def test_no_call_is_made_when_the_request_cannot_be_saved(world):
    (world.path / "journal.json").write_text("{broken")
    with pytest.raises(CloudUnavailable):
        world.port().restore_volume(world.snapshot, TAGS)
    assert "create_volume" not in [n for n, _ in world.ec2.calls]
    with pytest.raises(CloudUnavailable):
        world.port().created_temps(RID)


@pytest.mark.parametrize("error, known", [(_refused(), frozenset()), (_refused("InternalError", 500), None), (_refused("SomethingNew", 500), None), (_refused("RequestLimitExceeded", 400), None)])
def test_only_a_sure_refusal_means_nothing_was_created(world, error, known):
    world.ec2.fail = {"create_volume": error}
    with pytest.raises((AccessDenied, CloudUnavailable)):
        world.port().restore_volume(world.snapshot, TAGS)
    assert world.port().created_temps(RID) == known


def test_a_volume_that_appears_late_is_still_found_and_deleted(world):
    """응답을 잃은 요청을 20분이 지났다고 닫지 않는다."""
    world.ec2.lose = {"create_volume"}
    world.ec2.hidden = True
    assert world.check().check.reason == "temp_resources_unverified"
    world.now += SETTLED_AFTER * 3
    result, = recover_content_checks(world.port(), world.intents())
    assert result.check.reason == "temp_resources_unverified" and len(world.intents().pending()) == 1 and len(world.left()) == 1
    world.ec2.hidden = False
    result, = recover_content_checks(world.port(), world.intents())
    assert result.check.reason == "recovered_cleaned" and world.left() == [] and world.intents().pending() == []


def test_one_visible_resource_does_not_close_the_other(world):
    world.ec2.lose = {"run_instances"}
    port = world.port()
    volume = port.restore_volume(world.snapshot, TAGS)
    with pytest.raises(CloudTimeout):
        port.launch_checker(volume, TAGS)
    world.ec2.tokens.clear()                                                  # 서버는 아직 토큰 조회에 보이지 않는다
    assert world.port().list_temps(RID) and world.port().created_temps(RID) is None


@pytest.mark.parametrize("late, known", [(False, None), (True, frozenset())])
def test_a_failed_call_record_counts_only_after_records_have_settled(world, late, known):
    world.ec2.fail = {"create_volume": _refused("InternalError", 500)}
    with pytest.raises(CloudUnavailable):
        world.port().restore_volume(world.snapshot, TAGS)
    token = world.port()._journal.rows(RID)[0]["token"]
    world.ec2.trail = [("CreateVolume", {"requestParameters": {"clientToken": token}, "errorCode": "Server.InternalError"})]
    world.now += SETTLED_AFTER if late else timedelta(minutes=1)
    assert world.port().created_temps(RID) == known


def test_a_success_record_gives_the_id_when_the_tag_search_does_not(world):
    world.ec2.lose, world.ec2.hidden = {"create_volume"}, True
    with pytest.raises(CloudTimeout):
        world.port().restore_volume(world.snapshot, TAGS)
    token, volume = next(iter(world.ec2.tokens.items()))
    world.ec2.trail = [("CreateVolume", {"requestParameters": {"clientToken": token}, "responseElements": {"volumeId": volume}}),
                       ("CreateVolume", {"requestParameters": {"clientToken": "other"}, "responseElements": {"volumeId": "vol-other"}}),
                       ("CreateVolume", {"requestParameters": None})]
    assert world.port().created_temps(RID) == {("volume", volume)}


def test_not_visible_yet_is_not_gone(world):
    port = world.port()
    volume = port.restore_volume(world.snapshot, TAGS)
    world.ec2.hidden = True
    assert not port.confirmed_absent("volume", volume) and port.list_temps(RID) == [("volume", volume)]
    assert not port.confirmed_absent("volume", "vol-unknown")
    world.now += SETTLED_AFTER * 9
    assert not port.confirmed_absent("volume", volume)


def test_a_created_volume_that_stays_hidden_keeps_the_check_open(world):
    """ID를 받은 직후 멈췄다. 오래 지났어도 지웠다는 근거가 없으면 닫지 않고, 보이면 지운 뒤에 닫는다."""
    intents = world.intents()
    intents.record(RID, "content_check", world.snapshot, track_creation=True)
    intents.dispatching(RID)
    world.port().restore_volume(world.snapshot, TAGS)
    world.ec2.hidden, world.ec2.fail = True, {"delete_volume": _refused("InvalidVolume.NotFound", 400)}
    world.now += SETTLED_AFTER * 9
    result, = recover_content_checks(world.port(), world.intents())
    assert result.check.reason != "recovered_cleaned" and len(world.intents().pending()) == 1
    world.ec2.hidden, world.ec2.fail = False, {}
    result, = recover_content_checks(world.port(), world.intents())
    assert result.check.reason == "recovered_cleaned" and world.left() == [] and world.intents().pending() == []


@pytest.mark.parametrize("change, gone", [({}, True), ({"errorCode": "Client.InvalidVolume.NotFound"}, False), ({"requestParameters": {"volumeId": "vol-other"}}, False)])
def test_a_delete_that_was_accepted_but_not_saved_is_found_in_the_call_records(world, change, gone):
    volume = world.port().restore_volume(world.snapshot, TAGS)
    world.ec2.hidden = True
    world.ec2.trail = [("DeleteVolume", {"requestParameters": {"volumeId": volume}, **change})]
    assert world.port().confirmed_absent("volume", volume) is gone


@pytest.mark.parametrize("listed, gone", [(True, True), (False, False)])
def test_a_terminated_server_that_left_the_listing_is_found_in_the_call_records(world, listed, gone):
    port = world.port()
    server = port.launch_checker(port.restore_volume(world.snapshot, TAGS), TAGS)
    world.ec2.hidden = True
    world.ec2.trail = [("TerminateInstances", {"requestParameters": {"instancesSet": {"items": [{"instanceId": server if listed else "i-other"}]}}})]
    assert world.port().confirmed_absent("instance", server) is gone


@pytest.mark.parametrize("failed_first", [True, False])
@pytest.mark.parametrize("asked", [{}, {"requestParameters": None}, {"requestParameters": {}}])
def test_someone_elses_failed_termination_does_not_stop_the_cleanup(world, failed_first, asked):
    """종료가 받아들여진 직후 멈췄고 서버는 조회에서 사라졌다. 요청 정보가 없는 남의 실패 기록이 섞여 있다."""
    intents, port = world.intents(), world.port()
    intents.record(RID, "content_check", world.snapshot, track_creation=True)
    intents.dispatching(RID)
    volume = port.restore_volume(world.snapshot, TAGS)
    server = port.launch_checker(volume, TAGS)
    world.real.terminate_instances(InstanceIds=[server])
    world.ec2.fail = {"terminate_instances": _refused("InvalidInstanceID.NotFound", 400)}
    ours = ("TerminateInstances", {"requestParameters": {"instancesSet": {"items": [{"instanceId": server}]}}})
    failed = ("TerminateInstances", {"errorCode": "Client.UnauthorizedOperation", **asked})
    world.ec2.trail = [failed, ours] if failed_first else [ours, failed]
    find = world.real.describe_instances
    world.ec2.describe_instances = lambda **kw: (_ for _ in ()).throw(_refused("InvalidInstanceID.NotFound", 400)) if "InstanceIds" in kw else find(**kw)
    result, = recover_content_checks(world.port(), world.intents())
    assert result.check.reason == "recovered_cleaned" and world.left() == [] and world.intents().pending() == []


@pytest.mark.parametrize("states, closed", [(["refused"], True), (["refused", "requested"], False), ([], False)])
def test_a_crash_right_after_a_saved_refusal_can_be_closed(world, states, closed):
    intents, journal = world.intents(), CreationJournal(world.path / "journal.json")
    intents.record(RID, "content_check", world.snapshot, track_creation=True)
    intents.dispatching(RID)
    for state in states:
        journal.update(journal.request(RID, "volume", world.now), state)
    result, = recover_content_checks(world.port(), world.intents())
    assert (result.check.reason == "recovered_cleaned") is closed and (world.intents().pending() == []) is closed
    assert world.port().nothing_created(RID) is closed


@pytest.mark.parametrize("call", ["CreateVolume", "RunInstances"])
def test_a_creation_is_sent_once_even_when_the_service_fails(world, call):
    """SDK의 자동 재시도는 원장에 없는 유료 호출이 된다."""
    cloud, sent = Boto3Cloud("ap-northeast-2", session=boto3.Session(region_name="ap-northeast-2")), []

    def busy(request, **_):
        sent.append(request)
        return AWSResponse(request.url, 503, {}, type("Raw", (), {"stream": staticmethod(lambda: iter([b"<Response/>"]))})())
    port = AwsIsolatedRestore(cloud, world.network, CreationJournal(world.path / "journal.json"), plan_id="plan-1", sleep=lambda s: None)
    volume = port.restore_volume(world.snapshot, TAGS) if call == "RunInstances" else None
    for client in (port._ec2, port._once):
        client.meta.events.register_first(f"before-send.ec2.{call}", busy)
    with pytest.raises(CloudUnavailable):
        port.launch_checker(volume, TAGS) if volume else port.restore_volume(world.snapshot, TAGS)
    assert len(sent) == 1


def test_only_resources_in_the_journal_are_deleted(world):
    foreign = world.real.create_volume(AvailabilityZone=world.zone, Size=1, TagSpecifications=[
        {"ResourceType": "volume", "Tags": [{"Key": k, "Value": v} for k, v in TAGS.items()]}])["VolumeId"]
    for target in (foreign, world.source):
        with pytest.raises(NotPermitted):
            world.port().delete_temp("volume", target)
    assert world.deleted() == []


@pytest.mark.parametrize("console, reason", [("error:mount_failed", "result_error:mount_failed"), ("", "result_timeout"), ("nonsense", "result_malformed")])
def test_a_bad_result_fails_and_still_cleans_up(world, console, reason):
    world.ec2.console = console
    assert world.check().check.reason == reason and world.left() == []


def test_a_console_error_is_not_a_result(world, monkeypatch):
    port = world.port()
    with pytest.raises(CloudUnavailable):
        port.read_result("i-someone-else")
    monkeypatch.setattr(world.ec2, "get_console_output", lambda **kw: (_ for _ in ()).throw(_refused("InternalError", 500)))
    assert world.check(port).check.reason == "result_unreadable" and world.left() == []


def test_the_volume_waits_until_the_server_is_really_gone(world, monkeypatch):
    """종료 요청은 바로 받아들여지지만 서버가 끝나고 볼륨이 떨어지기까지 시간이 걸린다. 기다리지 않으면 성공한 검사도 「임시 자원이 남음」이 된다."""
    port, polls = world.port(), []
    real = port._state

    def slow(kind, resource_id):
        state = real(kind, resource_id)
        if state == "terminated" and len(polls) < 5:
            polls.append(kind)
            return "shutting-down"
        return state
    monkeypatch.setattr(port, "_state", slow)
    assert world.check(port).check.status == "SUCCEEDED" and len(polls) == 5 and world.left() == []


@pytest.mark.parametrize("step", ["create_volume", "run_instances", "attach_volume", "get_console_output", "terminate_instances", "delete_volume"])
@pytest.mark.parametrize("after", [False, True])
def test_a_crash_at_any_step_is_cleaned_by_the_next_process(world, step, after):
    port = world.port()

    class Crashing:
        def __getattr__(self, name):
            real = getattr(world.ec2, name)
            if name != step:
                return real

            def crash(**kw):
                if after:
                    real(**kw)
                raise KeyboardInterrupt
            return crash
    port._ec2 = port._once = Crashing()
    with pytest.raises(KeyboardInterrupt):
        world.check(port)
    results = recover_content_checks(world.port(), world.intents())
    if step == "delete_volume" and after:                                     # 막 사라진 것과 아직 안 보이는 것을 구분하지 못한다 — 삭제 기록이 보인 뒤에 닫는다
        assert results[0].check.reason == "temp_resources_left" and len(world.intents().pending()) == 1
        volume, = [r["resource_id"] for r in world.port()._journal.rows() if r["kind"] == "volume"]
        world.ec2.trail = [("DeleteVolume", {"requestParameters": {"volumeId": volume}})]
        results = recover_content_checks(world.port(), world.intents())
    if step in ("create_volume", "run_instances") and not after:              # 요청이 나갔는지 알 수 없다 — 만들지 않았다고 말하지 않는다
        assert results[0].check.reason == "temp_resources_unverified" and len(world.intents().pending()) == 1
    else:
        assert results[0].check.reason == "recovered_cleaned" and world.left() == [] and world.intents().pending() == []
    assert world.source not in world.deleted()


def test_a_volume_is_deleted_only_after_it_has_come_off_the_server(world, monkeypatch):
    port = world.port()
    vid = port.restore_volume(world.snapshot, TAGS)
    states = iter(["in-use", "in-use", "available"])
    real, seen = port._state, []
    monkeypatch.setattr(port, "_state", lambda kind, rid: seen.append(next(states, None) or real(kind, rid)) or seen[-1])
    monkeypatch.setattr(world.ec2, "delete_volume", lambda VolumeId: (seen.append("delete"), world.real.delete_volume(VolumeId=VolumeId)), raising=False)
    port.delete_temp("volume", vid)
    assert seen[:4] == ["in-use", "in-use", "available", "delete"]


def test_every_temporary_resource_carries_the_mark_students_cannot_write(world):
    """`provision-id`는 학생 정책이 쓰기를 막는 키다. 검사 역할은 이 값으로만 임시 자원을 알아본다."""
    assert world.check().check.status == "SUCCEEDED"
    specs = [s for name in ("create_volume", "run_instances") for s in world.made(name)["TagSpecifications"]]
    assert [s["ResourceType"] for s in specs] == ["volume", "instance", "volume"]
    assert all({"Key": "provision-id", "Value": "check-of-plan-1"} in s["Tags"] for s in specs)


def test_a_port_without_a_plan_is_refused(world):
    with pytest.raises(ValueError):
        AwsIsolatedRestore(world.port(), world.network, CreationJournal(world.path / "journal.json"), plan_id="")
