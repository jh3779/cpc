"""실제 AWS 어댑터(L1)가 안전망(D-099 ⑤)에 넘기는 값 — moto 위에서, 응답 모양은 botocore 서비스 모델 그대로.

`ListRules`는 규칙의 적용 범위·상태를 주지 않고 `GetRule`만 준다는 점이 핵심이다 — 그래서 어댑터가 규칙마다 `GetRule`을 부르고, 읽지 못하면 「모름」으로 둔다.
실제 AWS 호출은 하지 않는다.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from server_guard.model import Volume
from server_guard.port import AccessDenied, CloudUnavailable
from server_guard.safety_nets import recycle_bin_hold, rule_covers
from test_contract_l0_vs_l1 import MotoBackend


@pytest.fixture
def moto(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend()


def vol(tags=None, vid="vol-1"):
    return Volume(id=vid, tags=dict(tags or {}), created_at=datetime.now(timezone.utc))


def denied(op):
    return ClientError({"Error": {"Code": "AccessDeniedException"}}, op)


# ---------------------------------------------------------------- Recycle Bin 규칙의 범위·상태
class FakeRbin:
    """`list_rules`·`get_rule` 응답을 botocore 모델의 모양으로 흉내 낸다. ListRules는 범위·상태가 없다."""

    def __init__(self, rules, get_rule=None):
        self.rules, self._get_rule, self.calls = rules, get_rule, []

    def list_rules(self, **kw):
        self.calls.append(("list_rules", kw["ResourceType"]))
        return {"Rules": [{"Identifier": r["id"], "RetentionPeriod": {"RetentionPeriodValue": r["days"], "RetentionPeriodUnit": "DAYS"}}
                          for r in self.rules if r["type"] == kw["ResourceType"]]}

    def get_rule(self, Identifier):
        self.calls.append(("get_rule", Identifier))
        if self._get_rule is not None:
            return self._get_rule(Identifier)
        r = next(x for x in self.rules if x["id"] == Identifier)
        return {"Identifier": Identifier, "ResourceType": r["type"], "Status": r.get("status", "available"),
                "ResourceTags": [{"ResourceTagKey": k, **({"ResourceTagValue": v} if v is not None else {})} for k, v in r.get("tags", [])],
                "ExcludeResourceTags": [{"ResourceTagKey": k, "ResourceTagValue": v} for k, v in r.get("exclude", [])]}


VOLUME_RULE = {"id": "rule-v", "type": "EBS_VOLUME", "days": 7}


def test_volume_rules_carry_status_and_scope_read_with_get_rule(moto, monkeypatch):
    rbin = FakeRbin([VOLUME_RULE | {"tags": [("env", "test")], "exclude": [("keep", "no")]},
                     {"id": "rule-s", "type": "EBS_SNAPSHOT", "days": 30}])
    monkeypatch.setattr(moto.cloud, "rbin", rbin)
    rules = moto.cloud.recycle_bin_rules()
    vol = next(r for r in rules if r["resource_type"] == "EBS_VOLUME")
    assert (vol["id"], vol["status"], vol["tags"], vol["exclude_tags"], vol["retention_days"]) == \
        ("rule-v", "available", [("env", "test")], [("keep", "no")], 7)
    snap = next(r for r in rules if r["resource_type"] == "EBS_SNAPSHOT")
    assert "tags" not in snap and ("get_rule", "rule-s") not in rbin.calls          # 볼륨 아닌 규칙은 범위를 읽지 않는다(권한을 더 쓰지 않는다)


@pytest.mark.parametrize("with_unit", [False, True])
def test_survey_requires_explicit_days_in_list_rules(moto, monkeypatch, with_unit):
    from server_guard.l2_survey import render, summarize

    class SurveyRbin(FakeRbin):
        def list_rules(self, **kw):
            response = super().list_rules(**kw)
            if not with_unit:
                for rule in response["Rules"]:
                    rule["RetentionPeriod"].pop("RetentionPeriodUnit")
            return response

    rbin = SurveyRbin([VOLUME_RULE])
    monkeypatch.setattr(moto.cloud, "rbin", rbin)
    rules = moto.cloud.recycle_bin_rules()
    volume = vol()
    summary = summarize([volume], volume.created_at, rules)
    assert ("get_rule", VOLUME_RULE["id"]) in rbin.calls
    expected = "적용 확인 1개 · 미적용 0개 · 미확인 0개" if with_unit else "적용 확인 0개 · 미적용 0개 · 미확인 1개"
    assert expected in render(summary, volume.created_at)
    assert rules[0]["unit"] == ("DAYS" if with_unit else None)
    assert recycle_bin_hold(moto.cloud, [volume]) == (None if with_unit else "recycle_bin_unknown")


@pytest.mark.parametrize("failure", ["denied", "network", "no_status", "tag_without_key"])
def test_a_rule_whose_scope_cannot_be_read_is_unknown_not_region_wide(moto, monkeypatch, failure):
    def get_rule(identifier):
        if failure == "denied":
            raise denied("GetRule")
        if failure == "network":
            raise EndpointConnectionError(endpoint_url="https://rbin.example")
        if failure == "no_status":
            return {"Identifier": identifier, "ResourceTags": []}
        return {"Identifier": identifier, "Status": "available", "ResourceTags": [{"ResourceTagValue": "x"}]}
    monkeypatch.setattr(moto.cloud, "rbin", FakeRbin([VOLUME_RULE], get_rule))
    [rule] = [r for r in moto.cloud.recycle_bin_rules() if r["resource_type"] == "EBS_VOLUME"]
    assert (rule["status"], rule["tags"], rule["exclude_tags"]) == (None, None, None)
    volume = vol({"env": "test"})
    assert rule_covers(rule, volume) is None and recycle_bin_hold(_Cloud([rule]), [volume]) == "recycle_bin_unknown"


def test_a_tag_pair_without_a_value_keeps_the_scope_unconfirmed(moto, monkeypatch):
    monkeypatch.setattr(moto.cloud, "rbin", FakeRbin([VOLUME_RULE | {"tags": [("env", None)]}]))
    [rule] = [r for r in moto.cloud.recycle_bin_rules() if r["resource_type"] == "EBS_VOLUME"]
    volume = vol({"env": "test"})
    assert rule["tags"] == [("env", None)] and rule_covers(rule, volume) is None


def test_the_rule_list_itself_being_denied_raises_so_the_gate_holds(moto, monkeypatch):
    class Denied:
        def list_rules(self, **kw):
            raise denied("ListRules")
    monkeypatch.setattr(moto.cloud, "rbin", Denied())
    with pytest.raises(AccessDenied):
        moto.cloud.recycle_bin_rules()
    assert recycle_bin_hold(moto.cloud, [vol()]) == "recycle_bin_unknown"


class _Cloud:
    def __init__(self, rules): self._rules = rules
    def recycle_bin_rules(self): return self._rules


# ---------------------------------------------------------------- 붙임·뗌 기록
def attach_record(volume_id, *, name="AttachVolume", at, error=None):
    body = {"requestParameters": {"volumeId": volume_id, "instanceId": "i-x"}, **({"errorCode": error} if error else {})}
    return {"EventName": name, "EventTime": at, "Username": "alice", "CloudTrailEvent": json.dumps(body)}


def test_attach_events_return_successful_calls_for_this_volume_only(moto, monkeypatch):
    now = datetime.now(timezone.utc)
    by_name = {"AttachVolume": [attach_record("vol-other", at=now), attach_record("vol-mine", at=now - timedelta(hours=3), error="Client.VolumeInUse"),
                                attach_record("vol-mine", at=now - timedelta(hours=2))],
               "DetachVolume": [attach_record("vol-mine", name="DetachVolume", at=now - timedelta(hours=1))]}
    calls = []

    def lookup_events(**kw):
        calls.append(kw)
        return {"Events": by_name[kw["LookupAttributes"][0]["AttributeValue"]]}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    events = moto.cloud.attach_events("vol-mine", now - timedelta(days=1))
    assert sorted((e.name, e.resource_id, e.time) for e in events) == [
        ("AttachVolume", "vol-mine", now - timedelta(hours=2)), ("DetachVolume", "vol-mine", now - timedelta(hours=1))]
    assert {c["LookupAttributes"][0]["AttributeValue"] for c in calls} == {"AttachVolume", "DetachVolume"}
    assert all(c["StartTime"] == now - timedelta(days=1) for c in calls)


@pytest.mark.parametrize("failure", ["denied", "network", "not_json", "params_not_object"])
def test_unreadable_attach_records_are_unknown_not_absent(moto, monkeypatch, failure):
    now = datetime.now(timezone.utc)
    bad = {"not_json": "{not json", "params_not_object": '{"requestParameters": "x"}'}

    def lookup_events(**kw):
        if failure == "denied":
            raise denied("LookupEvents")
        if failure == "network":
            raise EndpointConnectionError(endpoint_url="https://cloudtrail.example")
        return {"Events": [{"EventName": "AttachVolume", "EventTime": now, "CloudTrailEvent": bad[failure]}]}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    with pytest.raises(AccessDenied if failure == "denied" else CloudUnavailable):
        moto.cloud.attach_events("vol-mine", now - timedelta(days=1))


# ---------------------------------------------------------------- 서버를 지우면 함께 지워지는 볼륨
class _Pages:
    def __init__(self, volumes): self.volumes = volumes
    def get_paginator(self, name):
        assert name == "describe_volumes"
        return self
    def paginate(self, **kw):
        return [{"Volumes": self.volumes}]


def described(vid, attachments):
    return {"VolumeId": vid, "Tags": [], "CreateTime": datetime.now(timezone.utc), "Size": 8, "State": "in-use" if attachments else "available",
            "AvailabilityZone": "ap-northeast-2a", "Attachments": attachments}


def test_the_adapter_reads_whether_an_attached_volume_goes_with_the_server(moto, monkeypatch):
    monkeypatch.setattr(moto.cloud, "ec2", _Pages([
        described("vol-root", [{"InstanceId": "i-1", "DeleteOnTermination": True}]),
        described("vol-data", [{"InstanceId": "i-1", "DeleteOnTermination": False}]),
        described("vol-unsaid", [{"InstanceId": "i-1"}]),                         # 응답에 값이 없으면 지워지는 것으로 본다(안전망이 더 엄격한 쪽)
        described("vol-free", [])]))
    got = {v.id: v.delete_on_termination for v in moto.cloud._volumes()}
    assert got == {"vol-root": True, "vol-data": False, "vol-unsaid": True, "vol-free": False}


@pytest.mark.parametrize("record", [
    {"EventName": "AttachVolume", "EventTime": "now"},                                                         # CloudTrailEvent 자체가 없음
    {"EventName": "AttachVolume", "EventTime": "now", "CloudTrailEvent": "{}"},                                # 요청 매개변수가 없음
    {"EventName": "AttachVolume", "EventTime": "now", "CloudTrailEvent": '{"requestParameters": {}}'},         # 볼륨 ID가 없음
    {"EventName": "AttachVolume", "EventTime": "now", "CloudTrailEvent": '{"requestParameters": {"volumeId": 7}}'},   # 볼륨 ID가 문자열이 아님
])
def test_an_attach_record_whose_volume_cannot_be_read_is_unknown_not_unrelated(moto, monkeypatch, record):
    """읽지 못한 기록을 「다른 볼륨의 기록」으로 넘기면 백업 뒤 붙임을 놓친다(#292 자동 리뷰)."""
    now = datetime.now(timezone.utc)
    rec = {**record, "EventTime": now}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lambda **kw: {"Events": [rec] if kw["LookupAttributes"][0]["AttributeValue"] == "AttachVolume" else []})
    with pytest.raises(CloudUnavailable):
        moto.cloud.attach_events("vol-mine", now - timedelta(days=1))


@pytest.mark.parametrize("missing", ["unit", "period", "null"])
def test_missing_wire_retention_is_unknown(moto, monkeypatch, missing):
    rbin = FakeRbin([VOLUME_RULE])
    listing = rbin.list_rules

    def without_unit(**kw):
        response = listing(**kw)
        for entry in response["Rules"]:
            if missing == "unit":
                entry["RetentionPeriod"].pop("RetentionPeriodUnit")
            elif missing == "period":
                entry.pop("RetentionPeriod")
            else:
                entry["RetentionPeriod"] = None
        return response

    monkeypatch.setattr(rbin, "list_rules", without_unit)
    monkeypatch.setattr(moto.cloud, "rbin", rbin)
    assert recycle_bin_hold(moto.cloud, [vol()]) == "recycle_bin_unknown"
