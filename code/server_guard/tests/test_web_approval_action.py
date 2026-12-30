"""웹 승인은 화면에 보인 **자원과 조치**에만 쓰인다. 「중지」를 승인했는데 그사이 서버가 멈춰 제안이 「삭제」로 바뀌어도 지우지 않는다(D-099).

만료된 서버는 실행 중이면 중지, 멈춰 있으면 삭제로 제안된다(`provision_expiry._server_item`). 승인 뒤 실행은 제안을 다시 만들므로 조치가 바뀔 수 있다.
"""
from __future__ import annotations

from datetime import timedelta as D

import pytest
from botocore.exceptions import ClientError, ConnectionClosedError

from server_guard import web_backend as wb
from server_guard.demo import MANIFEST
from server_guard.port import AccessDenied, CloudUnavailable, NotFound
from test_expiry_flow import MADE, YESTERDAY, make_world


@pytest.fixture
def world():
    def build(fake):
        disk = fake.add_volume(tags=MADE | {"expires": YESTERDAY, "provision-id": "p1"}, age=D(days=12), data_manifest=MANIFEST)
        return {"disk": disk, "server": fake.add_instance(tags=MADE | {"expires": YESTERDAY, "provision-id": "p1"},
                                                          volume_ids=[disk], last_activity_ago=D(days=3))}
    backend, worlds = make_world(build)
    session = backend.session("p1")
    cloud, clock, ids = worlds["p1"]
    fake, server = cloud._inner, ids["server"]
    assert [(it.resource_id, it.action) for it in session.items if it.label == "cleanup"] == [(server, "stop")]

    def stop_elsewhere():
        fake.stop(server)
        clock.advance(D(minutes=5))                                           # 멈춘 뒤 만든 백업이 되도록 — 게이트가 삭제를 통과시키는 조건이다
    return backend, session, fake, server, stop_elsewhere, clock


def _nothing_deleted(session, fake, server):
    assert server in fake._resources and fake.list_snapshots() == []
    assert not [r for r in session.channel.asked if r.action == "delete"]


def _during_the_run(session, change):
    """승인을 받은 뒤, 실행이 제안을 다시 만들기 직전에 세상이 바뀐다."""
    run = session.pipeline.run

    def changed():
        change()
        return run()
    session.pipeline.run = changed


def test_a_stop_approval_is_refused_when_the_server_now_needs_deleting(world):
    backend, session, fake, server, stop_elsewhere, _ = world
    stop_elsewhere()
    with pytest.raises(wb.WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == 409 and session.approval == "pending" and session.results == {}
    assert [(it.label, it.action, it.reason) for it in session.items if it.resource_id == server] == [("ask_owner", "none", wb.ACTION_CHANGED)]
    _nothing_deleted(session, fake, server)


def test_an_old_screen_can_never_approve_the_new_action(world):
    """「중지」를 보던 화면이 새로 고치지 않고 같은 승인을 다시 보내도, 다른 화면에서 백업을 끝냈어도 지우지 않는다."""
    backend, session, fake, server, stop_elsewhere, clock = world
    stop_elsewhere()
    with pytest.raises(wb.WebActionError, match="바뀐"):
        backend.submit("p1", "approve", True, "initial")
    backend.backup("p1")
    clock.advance(D(minutes=1))
    backend.submit("p1", "approve", True, "initial")
    assert backend.deletes(session) == [] and session.targets == frozenset()
    _nothing_deleted(session, fake, server)


def test_a_server_that_stops_after_the_approval_is_held(world):
    backend, session, fake, server, stop_elsewhere, _ = world
    _during_the_run(session, stop_elsewhere)
    backend.submit("p1", "approve", True, "initial")
    assert (session.results[server].outcome, session.results[server].code) == ("ASKED_OWNER", wb.ACTION_CHANGED)
    assert next(r for r in backend.result_rows(session) if server in r["resource"])["status"] == "보류 · 실행 안 함"
    _nothing_deleted(session, fake, server)


@pytest.mark.parametrize("again", [1, 3])
def test_retrying_a_failed_stop_never_deletes(world, monkeypatch, again):
    backend, session, fake, server, _, clock = world
    stop = fake.stop

    def refuse(resource_id):
        raise AccessDenied(resource_id)
    monkeypatch.setattr(fake, "stop", refuse)
    backend.submit("p1", "approve", True, "initial")
    assert (session.results[server].action, session.results[server].outcome) == ("stop", "DENIED")
    monkeypatch.setattr(fake, "stop", stop)
    assert backend.ops_stop("p1", server).ok
    for _ in range(again):
        clock.advance(D(minutes=1))
        backend.submit("p1", "approve", True, "retry")
    _nothing_deleted(session, fake, server)


def test_retrying_a_failed_stop_still_stops(world, monkeypatch):
    backend, session, fake, server, _, _ = world
    stop = fake.stop

    def refuse(resource_id):
        raise AccessDenied(resource_id)
    monkeypatch.setattr(fake, "stop", refuse)
    backend.submit("p1", "approve", True, "initial")
    monkeypatch.setattr(fake, "stop", stop)
    backend.submit("p1", "approve", True, "retry")
    assert (session.results[server].action, session.results[server].outcome) == ("stop", "EXECUTED")


def test_the_operations_stop_button_never_deletes(world):
    backend, session, fake, server, stop_elsewhere, _ = world
    stop_elsewhere()
    outcome = backend.ops_stop("p1", server)
    assert not outcome.ok and outcome.code == wb.ACTION_CHANGED
    _nothing_deleted(session, fake, server)


def test_an_unreadable_list_stops_the_approval(world, monkeypatch):
    backend, session, fake, server, _, _ = world

    def unreadable(*_):
        raise CloudUnavailable("list")
    monkeypatch.setattr(session.pipeline.proposer, "propose", unreadable)
    with pytest.raises(wb.WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == 503 and session.approval == "pending"


def test_the_other_targets_can_still_be_approved_after_one_changed():
    """조치가 바뀐 서버만 빠지고, 화면에 보였고 백업도 끝난 디스크는 다시 승인하면 그대로 지운다."""
    def build(fake):
        disk = fake.add_volume(tags=MADE | {"expires": YESTERDAY, "provision-id": "p1"}, age=D(days=12), data_manifest=MANIFEST)
        loose = fake.add_volume(tags=MADE | {"expires": YESTERDAY, "provision-id": "p1"}, age=D(days=12), data_manifest=MANIFEST)
        return {"loose": loose, "server": fake.add_instance(tags=MADE | {"expires": YESTERDAY, "provision-id": "p1"},
                                                            volume_ids=[disk], last_activity_ago=D(days=3))}
    backend, worlds = make_world(build)
    session = backend.session("p1")
    cloud, clock, ids = worlds["p1"]
    backend.backup("p1")
    assert session.backup == "done"
    cloud._inner.stop(ids["server"])
    clock.advance(D(minutes=5))
    with pytest.raises(wb.WebActionError, match="바뀐"):
        backend.submit("p1", "approve", True, "initial")
    backend.submit("p1", "approve", True, "initial")
    assert {rid: r.outcome for rid, r in session.results.items()} == {ids["loose"]: "EXECUTED"}
    assert ids["server"] in cloud._inner._resources


def test_an_unshown_resource_with_the_same_id_is_not_covered():
    """이름이 곧 ID인 종류(역할·DB)는 종류가 달라도 ID가 같을 수 있다 — 화면에 보인 종류만 넘긴다."""
    from server_guard.pipeline import Item

    class Both:
        def propose(self, cloud, now, active):
            return [Item("app", kind, "cleanup", "delete", "expired") for kind in ("role", "db_instance")]
    passed = wb._OnlyTargets(Both(), {("app", "role"): "delete"}).propose(None, None, set())
    assert [it.kind for it in passed] == ["role"]


def _failing_get(monkeypatch, session, server, error, times=None):
    """`server`를 읽는 조회만 실패시킨다(`times`를 주면 처음 몇 번만). 되돌리는 함수를 준다."""
    get, left = session.cloud.get, [times]

    def broken(resource_id, *args):
        if resource_id == server and left[0] != 0:
            left[0] = None if left[0] is None else left[0] - 1
            raise error
        return get(resource_id, *args)
    monkeypatch.setattr(session.cloud, "get", broken)
    return lambda: monkeypatch.setattr(session.cloud, "get", get)


@pytest.mark.parametrize("times", [None, 1], ids=["always", "first_read_only"])
@pytest.mark.parametrize("error", [CloudUnavailable("get"), AccessDenied("get")])
def test_one_unreadable_target_stops_the_approval(world, monkeypatch, error, times):
    """목록은 읽었는데 대상 하나를 (한 번이라도) 읽지 못했다 — 승인 완료로 남기지 않는다."""
    backend, session, fake, server, _, _ = world
    before = list(session.items)
    restore = _failing_get(monkeypatch, session, server, error, times)
    with pytest.raises(wb.WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == 503 and session.approval == "pending" and session.results == {}
    assert session.items == before and fake.get(server).state == "running"                  # 목록은 그대로 — 읽히면 다시 승인할 수 있다
    restore()
    backend.submit("p1", "approve", True, "initial")
    assert session.results[server].outcome == "EXECUTED"


def _failing_list(monkeypatch, session, kinds):
    """`kinds`를 묻는 목록 조회만 실패시킨다. 되돌리는 함수를 준다."""
    listed = session.cloud.list_inventory

    def broken(wanted=None):
        if wanted is not None and set(wanted) & set(kinds):
            raise AccessDenied("list")
        return listed(wanted)
    monkeypatch.setattr(session.cloud, "list_inventory", broken)
    return lambda: monkeypatch.setattr(session.cloud, "list_inventory", listed)


@pytest.mark.parametrize("failed, status", [("instance", 503), ("db_instance", 409)])
def test_a_missing_target_is_dropped_only_when_its_own_kind_was_listed(world, monkeypatch, failed, status):
    """대상이 제안에서 빠졌다. 그 종류의 목록을 읽지 못했으면 사라진 것으로 보지 않고, 다른 종류의 실패(RDS 읽기 권한 없음)는 이유로 삼지 않는다."""
    backend, session, fake, server, _, _ = world
    before, propose = list(session.items), session.pipeline.proposer.propose

    def partial(cloud, *args):
        with pytest.raises(AccessDenied):
            cloud.list_inventory([failed])
        return [it for it in propose(session.cloud._inner, *args) if it.resource_id != server]
    _failing_list(monkeypatch, session, [failed])
    monkeypatch.setattr(session.pipeline.proposer, "propose", partial)
    with pytest.raises(wb.WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == status and session.approval == "pending"
    assert (session.items == before) == (status == 503) and (server in [it.resource_id for it in session.items]) == (status == 503)


def test_a_denied_database_list_does_not_block_the_remaining_server(monkeypatch):
    """정리용 권한에는 RDS 조회가 없다. 서버 두 대 중 한 대가 다른 곳에서 멈춰도 남은 서버는 승인해 중지할 수 있다."""
    def build(fake):
        return {name: fake.add_instance(tags=MADE | {"expires": YESTERDAY, "provision-id": "p1"}, last_activity_ago=D(days=3)) for name in ("one", "two")}
    backend, worlds = make_world(build)
    session = backend.session("p1")
    cloud, _, ids = worlds["p1"]
    session.pipeline.proposer.allow, session.pipeline.proposer.extra = (lambda it, r: it.action == "stop"), None        # aws 모드처럼 중지만 허용한다
    _failing_list(monkeypatch, session, ["db_instance"])
    cloud._inner.stop(ids["one"])
    with pytest.raises(wb.WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == 409
    backend.submit("p1", "approve", True, "initial")
    assert session.results[ids["two"]].outcome == "EXECUTED" and ids["one"] not in session.results


def test_a_list_that_fails_during_the_run_can_be_retried(world, monkeypatch):
    backend, session, fake, server, _, _ = world
    undo = []
    _during_the_run(session, lambda: undo or undo.append(_failing_list(monkeypatch, session, ["instance"])))
    backend.submit("p1", "approve", True, "initial")
    assert session.results[server].code == "target_unavailable" and fake.get(server).state == "running"
    assert "실패" in next(r for r in backend.result_rows(session) if server in r["resource"])["status"]
    undo[0]()
    backend.submit("p1", "approve", True, "retry")
    assert (session.results[server].action, session.results[server].outcome) == ("stop", "EXECUTED")


@pytest.mark.parametrize("error", [ConnectionClosedError(endpoint_url="https://ec2.example"),
                                   ClientError({"Error": {"Code": "SomethingNew"}}, "DescribeInstances"), RuntimeError("bug")],
                         ids=["closed", "unmapped", "defect"])
def test_any_failure_while_proposing_leaves_a_result_that_can_be_retried(world, monkeypatch, error):
    """승인 뒤 제안을 다시 만들다가 `CloudError`가 아닌 예외로 끝났다. 아직 아무것도 실행하지 않았으므로 대상마다 「읽지 못함」을 남기고, 오류 종류도 보인다."""
    backend, session, fake, server, _, _ = world
    listed, broken = session.cloud.list_inventory, []

    def fail(kinds=None):
        raise error
    _during_the_run(session, lambda: broken or (broken.append(1), monkeypatch.setattr(session.cloud, "list_inventory", fail)))
    backend.submit("p1", "approve", True, "initial")
    assert session.results[server].code == "target_unavailable" and fake.get(server).state == "running"
    rows = backend.result_rows(session)
    assert "실패" in next(r for r in rows if server in r["resource"])["status"]
    assert type(error).__name__ in next(r for r in rows if r["resource"] == "실행 오류")["detail"]
    monkeypatch.setattr(session.cloud, "list_inventory", listed)
    backend.submit("p1", "approve", True, "retry")
    assert (session.results[server].action, session.results[server].outcome, session.error) == ("stop", "EXECUTED", None)


def test_an_ops_action_does_not_hide_a_defect_while_proposing(world, monkeypatch):
    """운영 화면 조치에는 오류 종류를 보일 행이 없다. 예외를 「읽지 못함」으로 바꿔 삼키지 않는다."""
    backend, session, fake, server, _, _ = world

    def fail(*_):
        raise RuntimeError("bug")
    monkeypatch.setattr(session.pipeline.proposer, "propose", fail)
    with pytest.raises(RuntimeError):
        backend.ops_stop("p1", server)
    assert fake.get(server).state == "running" and server not in session.ops_results


@pytest.mark.parametrize("failed, reasons", [("db_instance", ["target_unavailable"]), ("volume", [])])
def test_a_target_missing_from_the_run_because_its_list_failed_is_unavailable(failed, reasons):
    """제안자가 목록 실패를 삼키고 나머지만 돌려준다(만료 판정의 DB 조회)."""
    class Cloud:
        def list_inventory(self, kinds=None):
            raise AccessDenied("list")

    class Partial:
        def propose(self, cloud, now, active):
            with pytest.raises(AccessDenied):
                cloud.list_inventory([failed])
            return []
    items = wb._OnlyTargets(Partial(), {("app", "db_instance"): "delete"}).propose(Cloud(), None, set())
    assert [it.reason for it in items] == reasons and all(it.label == "ask_owner" for it in items)


def test_results_before_an_unexpected_stop_are_kept(world):
    """실행 도중 예외로 끝나도 이미 처리한 대상의 결과는 남는다 — 「실행 전」으로 보이지 않는다."""
    backend, session, fake, server, _, _ = world
    run = session.pipeline.run

    def interrupted():
        run()
        raise OSError("disk")
    session.pipeline.run = interrupted
    backend.submit("p1", "approve", True, "initial")
    assert session.error == "OSError" and session.results[server].outcome == "EXECUTED"


def test_a_target_that_is_gone_is_a_changed_list(world, monkeypatch):
    backend, session, fake, server, _, _ = world
    _failing_get(monkeypatch, session, server, NotFound(server))
    with pytest.raises(wb.WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == 409 and session.approval == "pending"
    assert server not in [it.resource_id for it in session.items]


@pytest.mark.parametrize("times", [None, 1], ids=["always", "first_read_only"])
def test_a_target_that_becomes_unreadable_during_the_run_can_be_retried(world, monkeypatch, times):
    backend, session, fake, server, _, _ = world
    undo = []
    _during_the_run(session, lambda: undo or undo.append(_failing_get(monkeypatch, session, server, CloudUnavailable("get"), times)))
    backend.submit("p1", "approve", True, "initial")
    assert session.results[server].code == "target_unavailable" and fake.get(server).state == "running"
    row = next(r for r in backend.result_rows(session) if server in r["resource"])
    assert "실패" in row["status"]                                              # 화면은 이 글자로 재검토 버튼을 보인다(`CleanupPage.tsx`)
    undo[0]()
    backend.submit("p1", "approve", True, "retry")
    assert (session.results[server].action, session.results[server].outcome) == ("stop", "EXECUTED")


def test_a_target_that_disappears_during_the_run_keeps_a_result(world, monkeypatch):
    backend, session, fake, server, _, _ = world
    _during_the_run(session, lambda: _failing_get(monkeypatch, session, server, NotFound(server)))
    backend.submit("p1", "approve", True, "initial")
    assert (session.results[server].outcome, session.results[server].code) == ("HELD", wb.NO_LONGER_PROPOSED)
