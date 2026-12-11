"""L1 어댑터의 방치 신호(CloudWatch CPU) — moto 위에서 시험. 신호가 없거나 거부되면 추정하지 않는다."""
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard.detectors import find_idle_instances
from server_guard.port import AccessDenied, CloudUnavailable, NotSupported
from test_contract_l0_vs_l1 import MotoBackend


@pytest.fixture
def moto(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend()


def put_cpu(b, iid, hours_ago, value):
    b.cloud.cw.put_metric_data(Namespace="AWS/EC2", MetricData=[{
        "MetricName": "CPUUtilization", "Dimensions": [{"Name": "InstanceId", "Value": iid}], "Unit": "Percent",
        "Timestamp": datetime.now(timezone.utc) - timedelta(hours=hours_ago), "Value": value}])


def test_last_activity_is_the_latest_hour_with_cpu_above_threshold(moto):
    iid = moto.instance({"env": "test"})
    put_cpu(moto, iid, 30, 40.0); put_cpu(moto, iid, 20, 1.0); put_cpu(moto, iid, 3, 0.5)
    inst = moto.cloud.get(iid)
    age = datetime.now(timezone.utc) - inst.last_activity_at
    assert timedelta(hours=29) < age < timedelta(hours=31)                    # 30시간 전 높은 CPU가 마지막 활동


def test_no_datapoints_means_no_signal_and_detector_does_not_guess(moto):
    iid = moto.instance({"env": "test"})
    assert moto.cloud.get(iid).last_activity_at is None
    assert find_idle_instances(moto.cloud, datetime.now(timezone.utc), timedelta(hours=1)) == []


def test_only_idle_datapoints_falls_back_to_launch_time_not_to_a_made_up_activity(moto):
    iid = moto.instance({"env": "test"})
    put_cpu(moto, iid, 5, 0.5); put_cpu(moto, iid, 2, 0.8)
    inst = moto.cloud.get(iid)
    assert inst.last_activity_at == max(inst.created_at, datetime.now(timezone.utc) - moto.cloud.activity_lookback)


def test_cloudwatch_access_denied_means_no_signal(moto, monkeypatch):
    iid = moto.instance({"env": "test"})
    def deny(**kw):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "GetMetricStatistics")
    monkeypatch.setattr(moto.cloud.cw, "get_metric_statistics", deny)
    assert moto.cloud.get(iid).last_activity_at is None


# ---- 승인 뒤 활동 재개를 실제 AWS 신호 모양으로(#162 자동 리뷰 2차) — 1시간 평균은 승인 직후의 짧은 사용을 묻어 버린다 ----

def put_cpu_every_5min(b, iid, minutes_ago_range, value_at):
    now = datetime.now(timezone.utc)
    for m in minutes_ago_range:
        b.cloud.cw.put_metric_data(Namespace="AWS/EC2", MetricData=[{
            "MetricName": "CPUUtilization", "Dimensions": [{"Name": "InstanceId", "Value": iid}], "Unit": "Percent",
            "Timestamp": now - timedelta(minutes=m), "Value": value_at(m)}])


def quiet_instance(b, key=False, ingress=False):
    """키 페어·인바운드 규칙이 없는(접속이 CloudTrail에 남는 경로뿐인) 서버. `key`·`ingress`로 기록되지 않는 경로를 연다."""
    import uuid
    sg = b.ec2.create_security_group(GroupName=f"quiet-{uuid.uuid4().hex[:8]}", Description="no ingress")["GroupId"]
    if ingress:
        b.ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22,
                                                                          "IpRanges": [{"CidrIp": "10.0.0.0/8"}]}])
    kw = {}
    if key:
        b.ec2.create_key_pair(KeyName="k-" + sg)
        kw["KeyName"] = "k-" + sg
    ami = b.ec2.describe_images()["Images"][0]["ImageId"]
    r = b.ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1, SecurityGroupIds=[sg],
                            TagSpecifications=b._spec("instance", {"env": "test"}), **kw)
    return r["Instances"][0]["InstanceId"]


def cloudtrail(monkeypatch, b, events=()):
    """moto는 CloudTrail `lookup_events`를 구현하지 않는다 — 실제 응답 모양(`CloudTrailEvent` JSON 문자열)으로 흉내 낸다."""
    import json
    calls = []

    def lookup_events(**kw):
        calls.append(kw)
        name = kw["LookupAttributes"][0]["AttributeValue"]
        return {"Events": [{"EventName": n, "EventTime": t, "Username": "alice",
                            "CloudTrailEvent": json.dumps({"requestParameters": params})}
                           for n, t, params in events if n == name and t >= kw["StartTime"]]}
    monkeypatch.setattr(b.cloud.ct, "lookup_events", lookup_events)
    return calls


def stop_check(b, iid, monkeypatch, issued_ago):
    """실제 어댑터(`Boto3Cloud.get`)로 중지 직전 재확인을 돈다. moto의 서버는 방금 시작됐으므로 시작 시각만 이틀 전으로 돌린다."""
    from server_guard.executor import stop_denial
    orig = b.cloud._activity
    monkeypatch.setattr(b.cloud, "_activity", lambda i, launch: orig(i, launch - timedelta(days=2)))
    now = datetime.now(timezone.utc)
    return stop_denial(b.cloud, resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid,
                       req_action="stop", issued_at=now - timedelta(minutes=issued_ago), expires_at=now + timedelta(hours=2), now=now)


def test_a_short_burst_right_after_approval_blocks_the_stop_even_when_the_hourly_average_stays_low(moto, monkeypatch):
    iid = quiet_instance(moto)
    cloudtrail(monkeypatch, moto)
    put_cpu_every_5min(moto, iid, range(1, 180, 5), lambda m: 30.0 if m == 31 else 1.0)     # 승인(40분 전) 뒤 31분 전에 한 번 30%
    hourly = moto.cloud.cw.get_metric_statistics(
        Namespace="AWS/EC2", MetricName="CPUUtilization", Dimensions=[{"Name": "InstanceId", "Value": iid}],
        StartTime=datetime.now(timezone.utc) - timedelta(days=1), EndTime=datetime.now(timezone.utc), Period=3600, Statistics=["Average"])
    assert max(p["Average"] for p in hourly["Datapoints"]) < moto.cloud.activity_cpu_threshold   # 1시간 평균만 보면 활동이 없다
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_after_approval"


def test_a_stop_is_held_while_the_metrics_since_approval_have_not_arrived(moto, monkeypatch):
    iid = quiet_instance(moto)
    cloudtrail(monkeypatch, moto)
    put_cpu_every_5min(moto, iid, range(60, 240, 5), lambda m: 1.0)                          # 지표가 1시간 전까지만 들어왔다
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"


def test_a_stop_proceeds_only_for_a_server_whose_every_access_path_is_observed_and_unused(moto, monkeypatch):
    iid = quiet_instance(moto)
    calls = cloudtrail(monkeypatch, moto)
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    assert moto.cloud.get(iid).activity_observable is True
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) is None
    assert {c["LookupAttributes"][0]["AttributeValue"] for c in calls} == {"StartSession", "SendSSHPublicKey", "SendSerialConsoleSSHPublicKey"}


def test_a_gap_in_the_metrics_since_approval_holds_the_stop(moto, monkeypatch):
    iid = quiet_instance(moto)
    cloudtrail(monkeypatch, moto)
    put_cpu_every_5min(moto, iid, [m for m in range(1, 240, 5) if not 20 <= m <= 35], lambda m: 1.0)   # 승인 뒤 구간에 빈틈
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"


# ---- CPU는 「안 썼다」를 증명하지 못한다(#162 자동 리뷰 3차) — 접속 직접 신호와 기록되지 않는 접속 경로 ----

@pytest.mark.parametrize("event, field", [("StartSession", "target"), ("SendSSHPublicKey", "instanceId")])
def test_a_low_cpu_session_after_approval_blocks_the_stop(moto, monkeypatch, event, field):
    """CPU가 계속 1%여도(편집 위주 SSH 등) 승인 뒤 Session Manager·EC2 Instance Connect 접속 기록이 있으면 중지하지 않는다."""
    iid = quiet_instance(moto)
    other = quiet_instance(moto)
    now = datetime.now(timezone.utc)
    cloudtrail(monkeypatch, moto, [(event, now - timedelta(minutes=20), {field: iid}),
                                   (event, now - timedelta(minutes=20), {field: other})])
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_after_approval"


@pytest.mark.parametrize("ago, target", [(50, "self"), (20, "other")])
def test_a_session_before_approval_or_on_another_server_does_not_count(moto, monkeypatch, ago, target):
    iid = quiet_instance(moto)
    other = quiet_instance(moto)
    cloudtrail(monkeypatch, moto, [("StartSession", datetime.now(timezone.utc) - timedelta(minutes=ago),
                                    {"target": iid if target == "self" else other})])
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) is None


@pytest.mark.parametrize("key, ingress", [(True, False), (False, True)])
def test_a_server_with_an_unrecorded_access_path_is_not_stopped_on_cpu_alone(moto, monkeypatch, key, ingress):
    """키 페어 SSH·인바운드 트래픽은 CloudTrail에 남지 않는다 — 그런 경로가 열린 서버는 CPU가 낮아도 「활동 없음」을 확정하지 않는다."""
    iid = quiet_instance(moto, key=key, ingress=ingress)
    cloudtrail(monkeypatch, moto)
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    assert moto.cloud.get(iid).activity_observable is False
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unobservable"


def test_unreadable_security_groups_or_cloudtrail_hold_the_stop(moto, monkeypatch):
    """정리용 정책 v03에는 `ec2:DescribeSecurityGroups`가 없다 — 읽지 못하면 관측 가능 여부를 모르는 것으로 보고 보류한다."""
    iid = quiet_instance(moto)
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)

    def deny(*a, **kw):
        raise ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": "x"}}, "DescribeSecurityGroups")
    cloudtrail(monkeypatch, moto)
    real_paginator = moto.cloud.ec2.get_paginator
    monkeypatch.setattr(moto.cloud.ec2, "get_paginator",
                        lambda op: type("P", (), {"paginate": staticmethod(deny)})() if op == "describe_security_groups" else real_paginator(op))
    assert moto.cloud.get(iid).activity_observable is None
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unobservable"
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lambda **kw: deny())
    monkeypatch.setattr(moto.cloud.ec2, "get_paginator", real_paginator)
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"


@pytest.mark.parametrize("failure", ["network", "not_json", "no_event_time", "params_not_object"])
def test_a_broken_cloudtrail_response_holds_the_stop_instead_of_crashing(moto, monkeypatch, failure):
    """CloudTrail 조회가 연결 오류이거나 응답 모양이 다르면 예외로 실행을 끊지 않고 「모름」으로 보류한다(#162 자동 리뷰 4차)."""
    from botocore.exceptions import EndpointConnectionError
    iid = quiet_instance(moto)
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    now = datetime.now(timezone.utc)
    bad = {"not_json": {"EventTime": now, "CloudTrailEvent": "{not json"},
           "no_event_time": {"CloudTrailEvent": '{"requestParameters": {"target": "%s"}}' % iid},
           "params_not_object": {"EventTime": now, "CloudTrailEvent": '{"requestParameters": "x"}'}}

    def lookup_events(**kw):
        if failure == "network":
            raise EndpointConnectionError(endpoint_url="https://cloudtrail.example")
        return {"Events": [bad[failure]]}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    with pytest.raises(CloudUnavailable):
        moto.cloud.access_events(iid, now - timedelta(minutes=40))
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"


# ---------------------------------------------------------------- 서버 삭제가 읽는 값(D-099): 마지막 기동 시각·중지 기록
def stop_record(iid, *, at, error=None):
    body = {"requestParameters": {"instancesSet": {"items": [{"instanceId": iid}]}}, **({"errorCode": error} if error else {})}
    import json
    return {"EventName": "StopInstances", "EventTime": at, "Username": "alice", "CloudTrailEvent": json.dumps(body)}


def test_the_adapter_reads_the_last_start_time_from_launch_time(moto):
    iid = moto.instance({"env": "test"})
    inst = moto.cloud.get(iid)
    assert inst.last_started_at is not None and inst.last_started_at == inst.created_at


def test_stop_events_returns_successful_stop_calls_for_this_server_only(moto, monkeypatch):
    now = datetime.now(timezone.utc)
    pages = [[stop_record("i-other", at=now), stop_record("i-mine", at=now - timedelta(hours=3), error="Client.UnauthorizedOperation")],
             [stop_record("i-mine", at=now - timedelta(hours=2))]]
    calls = []

    def lookup_events(**kw):
        calls.append(kw)
        n = 1 if kw.get("NextToken") else 0
        return {"Events": pages[n], **({"NextToken": "next"} if n == 0 else {})}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    events = moto.cloud.stop_events("i-mine", now - timedelta(days=1))
    assert [(e.name, e.resource_id, e.time) for e in events] == [("StopInstances", "i-mine", now - timedelta(hours=2))]
    assert len(calls) == 2 and calls[0]["LookupAttributes"] == [{"AttributeKey": "EventName", "AttributeValue": "StopInstances"}]
    assert calls[0]["StartTime"] == now - timedelta(days=1)


@pytest.mark.parametrize("failure", ["denied", "network", "not_json", "params_not_object", "items_not_list"])
def test_unreadable_stop_records_are_unknown_not_absent(moto, monkeypatch, failure):
    from botocore.exceptions import EndpointConnectionError
    now = datetime.now(timezone.utc)
    bad = {"not_json": "{not json", "params_not_object": '{"requestParameters": "x"}',
           "items_not_list": '{"requestParameters": {"instancesSet": {"items": "x"}}}'}

    def lookup_events(**kw):
        if failure == "denied":
            raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "LookupEvents")
        if failure == "network":
            raise EndpointConnectionError(endpoint_url="https://cloudtrail.example")
        return {"Events": [{"EventName": "StopInstances", "EventTime": now, "CloudTrailEvent": bad[failure]}]}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    with pytest.raises(AccessDenied if failure == "denied" else CloudUnavailable):
        moto.cloud.stop_events("i-mine", now - timedelta(days=1))


# ---------------------------------------------------------------- 접속 기록의 대상 필드(#293 자동 리뷰)
@pytest.mark.parametrize("event_name", sorted(__import__("server_guard.model", fromlist=["ACCESS_EVENTS"]).ACCESS_EVENTS))
@pytest.mark.parametrize("record", ["no_params", "empty_params", "other_field_only", "null_value", "number", "list", "errored_without_params"])
def test_an_access_record_whose_target_cannot_be_read_is_unknown_not_unrelated(moto, monkeypatch, event_name, record):
    """대상 필드(`target`·`instanceId`)가 없거나 문자열이 아닌 접속 기록을 「다른 서버의 기록」으로 넘기면 승인 뒤 접속을 놓친다 — 「모름」으로 보류한다."""
    import json
    from server_guard.model import ACCESS_EVENTS
    field = ACCESS_EVENTS[event_name]
    iid = quiet_instance(moto)
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    now = datetime.now(timezone.utc)
    body = {"no_params": {},
            "empty_params": {"requestParameters": {}},
            "other_field_only": {"requestParameters": {"unrelated": iid}},
            "null_value": {"requestParameters": {field: None}},
            "number": {"requestParameters": {field: 7}},
            "list": {"requestParameters": {field: [iid]}},
            "errored_without_params": {"errorCode": "AccessDenied"}}[record]
    rec = {"EventName": event_name, "EventTime": now, "Username": "alice", "CloudTrailEvent": json.dumps(body)}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events",
                        lambda **kw: {"Events": [rec] if kw["LookupAttributes"][0]["AttributeValue"] == event_name else []})
    with pytest.raises(CloudUnavailable):
        moto.cloud.access_events(iid, now - timedelta(minutes=40))
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"


def test_readable_access_records_for_other_servers_are_still_ignored(moto, monkeypatch):
    """필수화가 정상 기록까지 막지 않는다: 읽을 수 있는 다른 서버의 기록은 무시하고 이 서버의 기록만 돌려준다."""
    iid = quiet_instance(moto)
    now = datetime.now(timezone.utc)
    cloudtrail(monkeypatch, moto, events=[("StartSession", now, {"target": "i-someone-else"}),
                                          ("SendSSHPublicKey", now, {"instanceId": "i-someone-else"}),
                                          ("StartSession", now, {"target": iid})])
    got = moto.cloud.access_events(iid, now - timedelta(minutes=40))
    assert [(e.name, e.resource_id) for e in got] == [("StartSession", iid)]


# ---------------------------------------------------------------- 삭제 호출 기록(A-3b): 결과 불명 해제의 증거 검증이 읽는다
def delete_record(name, target, *, at, error=None, field="instance"):
    import json
    params = {"instancesSet": {"items": [{"instanceId": target}]}} if field == "instance" else {"volumeId": target}
    body = {"requestParameters": params, **({"errorCode": error} if error else {})}
    return {"EventName": name, "EventTime": at, "Username": "server-guard-l2", "CloudTrailEvent": json.dumps(body)}


def test_delete_calls_returns_successful_and_failed_calls_for_this_resource_only(moto, monkeypatch):
    now = datetime.now(timezone.utc)
    by_name = {"TerminateInstances": [delete_record("TerminateInstances", "i-mine", at=now - timedelta(minutes=3)),
                                      delete_record("TerminateInstances", "i-mine", at=now - timedelta(minutes=2), error="Client.OperationNotPermitted"),
                                      delete_record("TerminateInstances", "i-other", at=now - timedelta(minutes=1))],
               "DeleteVolume": [delete_record("DeleteVolume", "vol-mine", at=now - timedelta(minutes=1), field="volume"),
                                delete_record("DeleteVolume", "vol-other", at=now, field="volume")]}
    asked = []

    def lookup_events(**kw):
        name = kw["LookupAttributes"][0]["AttributeValue"]
        asked.append(name)
        return {"Events": by_name.get(name, [])}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    got = moto.cloud.delete_calls("i-mine", "instance", now - timedelta(days=1))
    assert [(e.name, e.resource_id, e.error_code) for e in got] == [("TerminateInstances", "i-mine", None), ("TerminateInstances", "i-mine", "Client.OperationNotPermitted")]
    assert [(e.name, e.error_code) for e in moto.cloud.delete_calls("vol-mine", "volume", now - timedelta(days=1))] == [("DeleteVolume", None)]
    assert asked == ["TerminateInstances", "DeleteVolume"]                              # 종류에 맞는 이벤트 이름만 조회한다


@pytest.mark.parametrize("kind", [None, "log_group", "role", "db_instance", "security_group"])
def test_delete_calls_for_kinds_without_a_verified_record_shape_are_not_supported_and_ask_nothing(moto, monkeypatch, kind):
    """CloudTrail 요청 필드를 확인하지 못한 종류는 「기록 없음」으로 읽히지 않게 미지원으로 멈춘다(해제 검증은 닫지 않는다)."""
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lambda **kw: (_ for _ in ()).throw(AssertionError("조회하면 안 된다")))
    with pytest.raises(NotSupported):
        moto.cloud.delete_calls("x-1", kind, datetime.now(timezone.utc) - timedelta(days=1))


@pytest.mark.parametrize("failure", ["denied", "network", "not_json", "params_null_on_a_failed_call", "items_not_list"])
def test_unreadable_delete_records_are_unknown_not_absent(moto, monkeypatch, failure):
    from botocore.exceptions import EndpointConnectionError
    now = datetime.now(timezone.utc)
    bad = {"not_json": "{not json", "params_null_on_a_failed_call": '{"requestParameters": null, "errorCode": "AccessDenied"}',
           "items_not_list": '{"requestParameters": {"instancesSet": {"items": "x"}}}'}

    def lookup_events(**kw):
        if failure == "denied":
            raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "LookupEvents")
        if failure == "network":
            raise EndpointConnectionError(endpoint_url="https://cloudtrail.example")
        return {"Events": [{"EventName": "TerminateInstances", "EventTime": now, "CloudTrailEvent": bad[failure]}]}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lookup_events)
    with pytest.raises(AccessDenied if failure == "denied" else CloudUnavailable):
        moto.cloud.delete_calls("i-mine", "instance", now - timedelta(days=1))


@pytest.mark.parametrize("error_code", [123, {"a": 1}, "", None, ["x"], True])
def test_a_malformed_error_code_is_unreadable_not_a_failed_call(moto, monkeypatch, error_code):
    """`errorCode`는 키가 없으면 성공, 비어 있지 않은 문자열이면 실패다 — 그 밖의 값을 실패 증거로 읽지 않는다(#305 자동 리뷰)."""
    import json
    now = datetime.now(timezone.utc)
    body = {"requestParameters": {"instancesSet": {"items": [{"instanceId": "i-mine"}]}}, "errorCode": error_code}
    rec = {"EventName": "TerminateInstances", "EventTime": now, "EventId": "e-1", "CloudTrailEvent": json.dumps(body)}
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lambda **kw: {"Events": [rec]})
    with pytest.raises(CloudUnavailable):
        moto.cloud.delete_calls("i-mine", "instance", now - timedelta(days=1))


def test_delete_calls_carry_the_cloudtrail_request_id_and_distinguish_absent_from_present_error_codes(moto, monkeypatch):
    import json
    now = datetime.now(timezone.utc)
    ok = {"requestParameters": {"instancesSet": {"items": [{"instanceId": "i-mine"}]}}, "requestID": "r-ok"}
    bad = {**ok, "errorCode": "Client.OperationNotPermitted", "requestID": "r-bad"}
    recs = [{"EventName": "TerminateInstances", "EventTime": now, "EventId": "e-ok", "CloudTrailEvent": json.dumps(ok)},
            {"EventName": "TerminateInstances", "EventTime": now, "EventId": "e-bad", "CloudTrailEvent": json.dumps(bad)}]
    monkeypatch.setattr(moto.cloud.ct, "lookup_events", lambda **kw: {"Events": recs})
    got = moto.cloud.delete_calls("i-mine", "instance", now - timedelta(days=1))
    assert [(c.request_id, c.error_code) for c in got] == [("r-ok", None), ("r-bad", "Client.OperationNotPermitted")]


def test_translate_keeps_the_request_id_of_an_error_response_and_none_without_a_response():
    from botocore.exceptions import ReadTimeoutError
    from server_guard.boto3_cloud import _translate
    m = _translate(ClientError({"Error": {"Code": "RequestLimitExceeded"}, "ResponseMetadata": {"RequestId": "abc-123"}}, "TerminateInstances"))
    assert isinstance(m, CloudUnavailable) and m.request_id == "abc-123"
    no_id = _translate(ClientError({"Error": {"Code": "RequestLimitExceeded"}}, "TerminateInstances"))
    assert isinstance(no_id, CloudUnavailable) and getattr(no_id, "request_id", None) is None
    assert getattr(_translate(ReadTimeoutError(endpoint_url="https://ec2.example")), "request_id", None) is None
