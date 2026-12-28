"""웹 승인은 화면에 보인 **자원과 조치**에만 쓰인다. 「중지」를 승인했는데 그사이 서버가 멈춰 제안이 「삭제」로 바뀌어도 지우지 않는다(D-099).

만료된 서버는 실행 중이면 중지, 멈춰 있으면 삭제로 제안된다(`provision_expiry._server_item`). 승인 뒤 실행은 제안을 다시 만들므로 조치가 바뀔 수 있다.
"""
from __future__ import annotations

from datetime import timedelta as D

import pytest

from server_guard import web_backend as wb
from server_guard.demo import MANIFEST
from server_guard.port import AccessDenied, CloudUnavailable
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
    assert [it.resource_id for it in backend.deletes(session)] == [server]     # 새 목록에는 삭제로 보인다
    _nothing_deleted(session, fake, server)


def test_the_new_action_needs_its_own_backup_and_approval(world):
    backend, session, fake, server, stop_elsewhere, clock = world
    stop_elsewhere()
    for reason in ("바뀐", "백업"):                                               # 첫 번째는 목록이 바뀌어서, 두 번째는 백업이 없어서
        with pytest.raises(wb.WebActionError, match=reason):
            backend.submit("p1", "approve", True, "initial")
    backend.backup("p1")
    assert session.backup == "done"
    clock.advance(D(minutes=1))
    backend.submit("p1", "approve", True, "initial")
    assert (session.results[server].action, session.results[server].outcome) == ("delete", "EXECUTED")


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


def test_a_backup_made_for_the_old_list_does_not_cover_the_new_deletion():
    """다른 디스크의 백업이 끝난 뒤 서버가 삭제 대상으로 바뀌었다. 끝난 백업을 새 삭제까지 덮는 것으로 보지 않는다."""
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
    assert session.backup == "idle" and {it.resource_id for it in backend.deletes(session)} == {ids["loose"], ids["server"]}


def test_an_unshown_resource_with_the_same_id_is_not_covered():
    """이름이 곧 ID인 종류(역할·DB)는 종류가 달라도 ID가 같을 수 있다 — 화면에 보인 종류만 넘긴다."""
    from server_guard.pipeline import Item

    class Both:
        def propose(self, cloud, now, active):
            return [Item("app", kind, "cleanup", "delete", "expired") for kind in ("role", "db_instance")]
    passed = wb._OnlyTargets(Both(), {("app", "role"): "delete"}).propose(None, None, set())
    assert [it.kind for it in passed] == ["role"]
