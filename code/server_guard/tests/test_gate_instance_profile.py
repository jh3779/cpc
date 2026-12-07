"""D-101 ④ 인스턴스 프로파일 삭제 게이트 — 붙은 서버가 0일 때만 열리고, 확인하지 못하면 보류한다(2/4, 보안 그룹은 #306).
승인·범위·감사는 다른 종류와 같다(`evaluate_delete`의 앞부분). 종류별 조건만 여기서 본다. 서버 목록은 기존 읽기(`list_inventory(["instance"])`)로 읽어 새 권한이 필요 없다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.executor import execute_delete
from server_guard.gate import Approval, Verdict, evaluate_delete
from server_guard.model import ResourceSpec
from server_guard.port import AccessDenied, CloudUnavailable

from conftest import World
from test_boto3_access_resources import PROFILE, cloud, make_access, spec  # noqa: F401  (moto 시험 환경)
from test_provision import moto_world  # noqa: F401


def run(w, approval, rid):
    from server_guard.gate import evaluate_delete as ev
    return ev(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid))


def profile(w, name="app", tags=None):
    w.fake.create(ResourceSpec("role", f"{name}-role", {"env": "test"}, {"trust_service": "ec2.amazonaws.com"}))
    return w.fake.create(ResourceSpec("instance_profile", name, {"env": "test"} if tags is None else tags, {"role": f"{name}-role"}))


def attach(w, iid, name):
    w.fake._resources[iid].instance_profile = name


def test_unused_instance_profile_in_scope_is_allowed():
    w = World()
    p = profile(w)
    d = run(w, w.approval(p), p)
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("stopped", [False, True])
def test_a_profile_attached_to_a_server_is_held_with_the_server_named(stopped):
    w = World()
    p = profile(w)
    iid = w.fake.add_instance(tags={"env": "test"}, stopped_ago=timedelta(days=2) if stopped else None)
    attach(w, iid, p)
    d = run(w, w.approval(p), p)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "instance_profile_in_use", (f"instance_profile_in_use:server:{iid}",))


def test_only_servers_that_use_this_profile_hold_it():
    w = World()
    p, other = profile(w, "a"), profile(w, "b")
    attach(w, w.fake.add_instance(tags={"env": "test"}), other)
    w.fake.add_instance(tags={"env": "test"})                                          # 프로파일 없는 서버
    assert run(w, w.approval(p), p).verdict is Verdict.ALLOW
    assert run(w, w.approval(other), other).verdict is Verdict.HOLD


def test_several_users_are_all_listed_sorted():
    w = World()
    p = profile(w)
    ids = [w.fake.add_instance(tags={"env": "test"}) for _ in range(2)]
    for i in ids:
        attach(w, i, p)
    d = run(w, w.approval(p), p)
    assert d.reasons == tuple(f"instance_profile_in_use:server:{i}" for i in sorted(ids))


def test_out_of_scope_profile_is_denied_and_default_checks_still_apply():
    w = World()
    p = profile(w, tags={"env": "keep"})
    assert run(w, w.approval(p), p).code == "out_of_scope"
    assert run(w, None, p).code == "no_approval"


@pytest.mark.parametrize("failure", ["denied", "unavailable", "unexpected"])
def test_servers_that_cannot_be_listed_hold_the_profile_not_read_as_unused(monkeypatch, failure):
    w = World()
    p = profile(w)
    err = {"denied": AccessDenied("ec2:DescribeInstances"), "unavailable": CloudUnavailable("x"), "unexpected": RuntimeError("x")}[failure]

    def broken(kinds=None):
        raise err
    monkeypatch.setattr(w.fake, "list_inventory", broken)
    d = run(w, w.approval(p), p)
    assert (d.verdict, d.code) == (Verdict.HOLD, "instance_profile_usage_unknown")


def test_execute_delete_removes_an_unused_profile_and_leaves_a_used_one():
    w = World()
    free, used = profile(w, "free"), profile(w, "used")
    attach(w, w.fake.add_instance(tags={"env": "test"}), used)
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(w.approval(free), free))
    assert r.status == "EXECUTED" and free not in w.fake._resources
    r2 = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(w.approval(used), used))
    assert r2.status == "HELD" and used in w.fake._resources


# ---- 어댑터(L1, moto): 실제 서버에 붙은 프로파일을 읽어 보류한다
def _gate_args(now):
    return dict(verifier=None, db_verifier=None, ledger=__import__("server_guard.gate", fromlist=["Ledger"]).Ledger(), now=now, policy_version="v1",
                approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24))


def _approval(rid, now):
    return Approval(target_started_at=None, request_id=f"req-{rid}", resource_id=rid, action="delete", approver="owner",
                    issued_at=now, expires_at=now + timedelta(hours=1), policy_version="v1")


def test_boto3_gate_holds_a_profile_used_by_a_real_server_and_allows_it_after_the_server_is_gone(cloud):
    _, _, prof = make_access(cloud)
    now = datetime.now(timezone.utc)
    iid = cloud.create(spec("instance", "", instance_type="t3.micro", instance_profile=PROFILE))
    d = evaluate_delete(cloud=cloud, approval=_approval(PROFILE, now), resource_id=PROFILE, action="delete", **_gate_args(now))
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "instance_profile_in_use", (f"instance_profile_in_use:server:{iid}",))
    cloud.delete(iid)                                                                   # 종료된 서버는 읽기 목록에서 빠진다
    d = evaluate_delete(cloud=cloud, approval=_approval(PROFILE, now), resource_id=PROFILE, action="delete", **_gate_args(now))
    assert (d.verdict, d.code) == (Verdict.HOLD, "instance_profile_region_unverified")   # 서버가 없어도 다른 리전의 서버를 배제하지 못하면 보류(#307 자동 리뷰)
    cloud.instance_scope_is_complete = True                                             # 소유자가 「어댑터가 보는 리전이 서버를 두는 모든 리전」이라고 알려 준 경우
    d = evaluate_delete(cloud=cloud, approval=_approval(PROFILE, now), resource_id=PROFILE, action="delete", **_gate_args(now))
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")


# ---- 다른 리전의 서버(#307 자동 리뷰): 프로파일은 계정 전체의 것인데 서버 목록은 어댑터 리전 하나만 읽는다 ----

def test_a_profile_is_held_when_the_adapter_cannot_promise_it_saw_every_region_even_with_no_attached_server():
    w = World()
    p = profile(w)
    w.fake.instance_scope_is_complete = False
    d = run(w, w.approval(p), p)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "instance_profile_region_unverified", ("instance_profile_region_unverified",))


def test_a_visible_attached_server_is_reported_before_the_region_caveat():
    w = World()
    p = profile(w)
    attach(w, w.fake.add_instance(tags={"env": "test"}), p)
    w.fake.instance_scope_is_complete = False
    assert run(w, w.approval(p), p).code == "instance_profile_in_use"


def test_an_unreadable_server_list_is_reported_as_unknown_before_the_region_caveat():
    w = World()
    p = profile(w)
    w.fake.instance_scope_is_complete = False
    real = w.fake.list_inventory

    def boom(kinds=None):
        raise CloudUnavailable("down")
    w.fake.list_inventory = boom
    assert run(w, w.approval(p), p).code == "instance_profile_usage_unknown"
    w.fake.list_inventory = real


def test_a_cloud_that_does_not_declare_its_region_coverage_is_treated_as_not_covering_every_region():
    """어댑터가 `instance_scope_is_complete`를 선언하지 않으면(다른 클라우드·포장 객체) 모든 리전을 봤다고 믿지 않는다."""
    w = World()
    p = profile(w)

    class _NoDeclaration:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            if name == "instance_scope_is_complete":
                raise AttributeError(name)
            return getattr(self._inner, name)
    d = evaluate_delete(cloud=_NoDeclaration(w.fake), ledger=w.ledger, **w.gate(w.approval(p), p))
    assert (d.verdict, d.code) == (Verdict.HOLD, "instance_profile_region_unverified")
