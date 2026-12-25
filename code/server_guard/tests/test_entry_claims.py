"""같은 범위의 웹·명령줄·MCP 삭제는 저장소 하나에서 경쟁한다. 실제 클라우드는 호출하지 않는다."""
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from server_guard import demo, shared_claims as sc
from server_guard.port import CloudUnavailable, NotPermitted
from server_guard.web_backend import _claim_guard
from test_l2_demo_cleanup import Ec2, vol
from test_shared_claims import Cloud, env

TARGET = "/aws/lambda/gone-a"


def configure(values, monkeypatch):
    for k, v in values.items():
        monkeypatch.setenv(k, v)


def approved():
    pytest.importorskip("mcp")
    from server_guard import mcp_server as mcp

    session = mcp.GuardSession()
    mcp._tool_propose_cleanup(session, "")
    req = mcp._tool_request_approval(session, TARGET)["request_id"]
    assert mcp._tool_submit_approval(session, req, "approve", "owner",
                                     session.approver_credentials["owner"])["status"] == "approved"
    return session, lambda: mcp._tool_execute_delete(session, TARGET, req)


def test_cli_then_mcp_and_web_cannot_repeat_delete(env, monkeypatch, tmp_path):
    configure(env, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["demo", "--out", str(tmp_path)])
    demo.main()
    assert sc.open_checked(env).status()["claims"] > 0
    session, execute = approved()
    assert execute()["outcome"] != "EXECUTED"
    assert session.cloud.calls.get("delete", 0) == 0
    assert not session.audit.verify()
    inner = Cloud()
    web = _claim_guard(env, lambda pid: "engine/" + pid)("demo", inner)
    with pytest.raises(NotPermitted):
        web.delete(TARGET)
    assert inner.calls == []


def test_two_mcp_sessions_and_restart_make_one_call(env, monkeypatch):
    configure(env, monkeypatch)
    sessions = [approved(), approved()]
    start = Barrier(2)

    def invoke(pair):
        start.wait(timeout=10)
        return pair[1]()["outcome"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(invoke, sessions)).count("EXECUTED") == 1
    later, retry = approved()
    assert retry()["outcome"] != "EXECUTED"
    assert later.cloud.calls.get("delete", 0) == 0
    assert sum(s.cloud.calls.get("delete", 0) for s, _ in sessions) == 1
    assert all(not s.audit.verify() for s, _ in sessions)


def test_mcp_custom_world_needs_explicit_namespace(env, monkeypatch):
    pytest.importorskip("mcp")
    from server_guard.mcp_server import GuardSession

    configure(env, monkeypatch)
    with pytest.raises(sc.ClaimConfigError):
        GuardSession(world=demo.build_world())
    with pytest.raises(sc.ClaimConfigError):
        GuardSession(world=demo.build_world(), claim_namespace="engine/../demo")


def test_aws_emergency_cleanup_and_web_use_the_same_region(env, monkeypatch):
    from server_guard.l2_demo import cleanup_test_volume

    configure(env, monkeypatch)
    inner, ec2 = Cloud(), Ec2(vol())
    region = "ap-southeast-2"
    _claim_guard(env, lambda _: "aws/" + region)("plan", inner).delete("vol-1")
    note = cleanup_test_volume(ec2, "vol-1", lambda _: None, claims=sc.entry_claims(), region=region)
    assert "선점 거부" in note and not ec2.deleted
    assert inner.calls == ["vol-1"]
    assert not sc.open_checked(env).status()["inflight"]


@pytest.mark.parametrize("name,value", [(sc.ENV_SCOPE, "  "), (sc.ENV_TIMEOUT, "5"), (sc.ENV_DB, "sqlite:///wrong")])
def test_partial_config_stops_cli_before_aws(monkeypatch, name, value):
    from server_guard import l2_demo, l2_leftovers

    for k in (sc.ENV_DB, sc.ENV_SCOPE, sc.ENV_HEAD, sc.ENV_TIMEOUT):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv(name, value)
    for cli in (l2_demo, l2_leftovers):
        with pytest.raises(sc.ClaimConfigError):
            cli.main([], aws=object())


@pytest.mark.parametrize("code", ["UnauthorizedOperation", "AccessDenied", "VolumeInUse"])
def test_emergency_cleanup_releases_confirmed_refusal(env, monkeypatch, code):
    from server_guard.l2_demo import cleanup_test_volume

    configure(env, monkeypatch)
    claims = sc.entry_claims()
    ec2 = Ec2(vol(), delete_error=code)
    options = dict(claims=claims, region="ap-southeast-2")
    msg = cleanup_test_volume(ec2, "vol-1", print, **options)
    assert f"삭제 실패({code})" in msg and not ec2.deleted
    state = claims.status()
    assert state["claims"] == 0 and state["inflight"] == []
    ec2.delete_error = None
    cleanup_test_volume(ec2, "vol-1", print, **options)
    assert ec2.deleted == ["vol-1"] and claims.status()["claims"] == 1


@pytest.mark.parametrize("case", ["timeout", "other", "retried"])
def test_emergency_cleanup_keeps_unknown_result(env, monkeypatch, case):
    from botocore.exceptions import ClientError, ReadTimeoutError
    from server_guard.l2_demo import cleanup_test_volume

    configure(env, monkeypatch)
    claims = sc.entry_claims()
    error = {"timeout": ReadTimeoutError(endpoint_url="http://example.invalid"),
             "other": "InternalError",
             "retried": ClientError({"Error": {"Code": "UnauthorizedOperation"},
                                     "ResponseMetadata": {"RetryAttempts": 1}}, "DeleteVolume")}[case]
    ec2 = Ec2(vol(), delete_error=error)
    options = dict(claims=claims, region="ap-southeast-2")
    assert "결과 불명" in cleanup_test_volume(ec2, "vol-1", print, **options)
    state = claims.status()
    assert state["claims"] == 1 and [r["state"] for r in state["inflight"]] == ["unknown"]
    ec2.delete_error = None
    assert "선점 거부" in cleanup_test_volume(ec2, "vol-1", print, **options)
    assert not ec2.deleted


@pytest.mark.parametrize("change, said", [("freeze", "선점 거부"), ("head", "선점 거부"), ("tag", "태그가 달라"),
                                          ("gone", "이미 없음"), ("unreadable", "확인 불가"), ("unverified", "선점 확인 불가")],
                         ids=["freeze", "head", "tag", "gone", "unreadable", "unverified"])
def test_emergency_cleanup_checks_again_after_the_claim_wait(env, monkeypatch, change, said):
    """선점 응답을 기다리는 동안 동결되거나 볼륨이 바뀌면 `DeleteVolume`을 부르지 않는다."""
    from server_guard.l2_demo import cleanup_test_volume

    configure(env, monkeypatch)
    claims = sc.entry_claims()
    ec2 = Ec2(vol())
    acquire = claims.acquire

    def unverified(*_):
        raise CloudUnavailable("claim state unavailable")

    def delayed(key):
        ticket = acquire(key)
        if change == "freeze":
            assert sc.open_checked(env).freeze_for_cutover(1, 0)
        elif change == "head":
            with open(env[sc.ENV_HEAD], "w") as stream:
                stream.write('{"generation":2,"tail":0}')
        elif change == "tag":
            ec2.volume = vol(tags={"env": "test", "purpose": "kept-by-someone"})
        elif change == "gone":
            ec2.describe_error = "InvalidVolume.NotFound"
        elif change == "unreadable":
            ec2.describe_error = "InternalError"
        elif change == "unverified":
            monkeypatch.setattr(claims, "ensure_current", unverified)
        return ticket

    monkeypatch.setattr(claims, "acquire", delayed)
    msg = cleanup_test_volume(ec2, "vol-1", print, claims=claims, region="ap-southeast-2")
    assert said in msg and not ec2.deleted
    state = sc.open_checked(env).status()
    if change == "unverified":                                         # 점유를 확인하지 못하면 풀지 않고 남긴다
        assert state["claims"] == 1 and [r["state"] for r in state["inflight"]] == ["unknown"]
    else:                                                              # 호출 전 거절은 점유를 정리한다
        assert state["claims"] == 0 and state["inflight"] == []


@pytest.mark.parametrize("change", ["freeze", "head"])
def test_a_delete_without_a_recheck_still_checks_the_claim_before_delegating(env, monkeypatch, change):
    """재확인 함수를 받지 못한 삭제(실행기를 거치지 않는 호출)도 선점 응답 뒤의 동결·세대 변경을 본다."""
    configure(env, monkeypatch)
    claims = sc.entry_claims()
    inner = Cloud()
    acquire = claims.acquire

    def delayed(key):
        ticket = acquire(key)
        if change == "freeze":
            assert sc.open_checked(env).freeze_for_cutover(1, 0)
        else:
            with open(env[sc.ENV_HEAD], "w") as stream:
                stream.write('{"generation":2,"tail":0}')
        return ticket

    monkeypatch.setattr(claims, "acquire", delayed)
    with pytest.raises(NotPermitted):
        sc.ClaimingCloud(inner, claims, "aws/ap-southeast-2").delete("vol-1")
    assert inner.calls == []
    state = sc.open_checked(env).status()
    assert state["claims"] == 0 and state["inflight"] == []

