"""K-79 acceptance tests for the existing aws-start FakeCloud fixtures.

These tests require the original modules to be on the pytest import path.
Recovery must not issue a second cloud request.

D-123 ⑩ ㉢(원장 쓰기가 실패하면 클라우드 호출 0회)의 시험은 이 되돌리기 경로를 다루지 않는다.
이 경로는 예외다(K-79 ④): 감사 원장 쓰기가 실패해도 이 계획이 만든 자원을 지우고,
빠진 기록은 시도 ID로 나중에 한 번만 채운다. 아래 시험은 그 예외의 조건을 고정한다.
"""
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
pytest.importorskip("fastapi")
from server_guard.fake_cloud import FakeCloud
from test_web_aws_start import conn_check, fixed_commit, no_real_profiles  # noqa: F401
from test_web_aws_start import _deployed, World, wait_teardown, state_file, mine


def _results(backend, plan):
    return [e for e in backend.deploy.audit.entries
            if e.get("resource_id") == plan and e.get("code") == "deploy_teardown_done"]


def _exercise(tmp_path, fault="none", *, automatic=False):
    world, plan = _deployed(tmp_path)
    assert isinstance(world.fake, FakeCloud)
    record = json.loads(state_file(tmp_path).read_text())["plans"][plan]
    # The default inventory intentionally omits access resources.
    # The attached volume comes from the plan inventory, not the create receipt.
    targets = set(record["created"]) | {item.id for item in mine(world.fake, plan)}
    assert all(world.fake.get(rid).tags.get("provision-id") == plan for rid in targets)
    assert targets, "fixture must deploy something"
    deploy = world.backend.deploy
    used = deploy.run_ledger.used()
    deleted, before, errors, order = [], [], [], []
    original = world.fake.delete

    def snapshot():
        return json.loads(state_file(tmp_path).read_text())["plans"][plan]["teardown"]

    def delete(resource_id, kind=None):
        if not deleted:
            before.append(snapshot())
        order.append("delete")
        deleted.append(resource_id)
        return original(resource_id, kind)

    def intercept(method):
        def call(event, **kwargs):
            code = kwargs.get("code")
            order.append(code)
            if fault == "all" or (fault == "result" and code == "deploy_teardown_done"):
                raise OSError("test-only audit outage")
            return method(event, **kwargs)
        return call

    def observe_error(args):
        if args.thread.name == f"teardown-{plan}":
            errors.append(args.exc_type.__name__)
        else:
            prior_hook(args)

    prior_hook = threading.excepthook
    with (patch.object(world.fake, "delete", side_effect=delete),
          patch.object(threading, "excepthook", observe_error)):
        with (patch.object(deploy.audit, "append", side_effect=intercept(deploy.audit.append)),
              patch.object(deploy.audit, "append_once", side_effect=intercept(deploy.audit.append_once))):
            if automatic:
                try:
                    world.timers.fire()
                except OSError:
                    pytest.fail("audit I/O error escaped the auto-teardown callback")
            else:
                deploy.teardown(plan)
            status = wait_teardown(world.backend, plan)
        assert status["status"] == "done"
        assert deleted and not mine(world.fake, plan)
        assert set(deleted) == targets and len(set(deleted)) == len(deleted)
        stop_count = len(deleted)
        persisted = snapshot()
        results = []
        for _ in range(2):
            fresh = World(tmp_path, fake=world.fake)
            assert fresh.prompt.calls == 0, "journal-only recovery must not request MFA"
            assert fresh.backend.deploy.run_ledger.used() == used
            assert not fresh.backend.deploy.pending_teardowns()
            assert len(deleted) == stop_count, "journal replay repeated deletion"
            results.append(_results(fresh.backend, plan))
        return SimpleNamespace(order=order, before=before[0], persisted=persisted, status=status,
                               errors=errors, results=results, final=snapshot())


def test_healthy_control_keeps_one_result_after_two_restarts(tmp_path):
    run = _exercise(tmp_path)
    assert not run.errors
    assert [len(a) for a in run.results] == [1, 1]
    assert not run.final.get("ledger_pending")


@pytest.mark.parametrize("automatic", [False, True], ids=["manual", "timer"])
def test_intent_is_attempted_before_first_delete(tmp_path, automatic):
    run = _exercise(tmp_path, automatic=automatic)
    assert "deploy_teardown_intent" in run.order[:run.order.index("delete")]


def test_replay_identity_is_durable_before_the_first_delete(tmp_path):
    run = _exercise(tmp_path)
    attempt_id = run.before.get("attempt_id")
    assert attempt_id and any(x["id"] == attempt_id for x in run.before.get("ledger_pending", []))
    assert run.results[0][0]["request_id"] == "teardown/" + attempt_id


def test_auto_teardown_survives_audit_outage(tmp_path):
    run = _exercise(tmp_path, "all", automatic=True)
    assert not run.errors
    assert [len(a) for a in run.results] == [1, 1]


def test_result_failure_is_visible_and_persisted(tmp_path):
    run = _exercise(tmp_path, "result")
    assert run.status.get("ledger_pending") is True
    assert run.persisted.get("ledger_pending")
    assert run.persisted["ledger_pending"][0]["outcome"] == "done"
    assert not run.final.get("ledger_pending")


def test_result_write_error_does_not_escape_the_worker(tmp_path):
    run = _exercise(tmp_path, "result")
    assert not run.errors, "audit failure must be durable and visible, not an unhandled exception"


@pytest.mark.parametrize("fault", ["all", "result"])
def test_missing_results_are_replayed_exactly_once(tmp_path, fault):
    run = _exercise(tmp_path, fault)
    assert [len(a) for a in run.results] == [1, 1]
    assert run.results[0][0]["request_id"] == run.results[1][0]["request_id"]
    assert not run.final.get("ledger_pending")



def test_note_outage_recovers_without_another_delete_or_audit(tmp_path):
    world, plan = _deployed(tmp_path)
    deploy = world.backend.deploy
    with patch.object(deploy.run_ledger, "note_teardown_once", side_effect=OSError):
        deploy.teardown(plan)
        assert wait_teardown(world.backend, plan)["ledger_warning"] == "note_pending"
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        world.timers.fire()
        deploy.replay_teardown_records()
        assert not delete.called
    assert len(_results(world.backend, plan)) == 1
    assert not deploy.teardown_status(plan)["ledger_pending"]
    rows = [json.loads(line) for line in deploy.run_ledger.path.read_text().splitlines()]
    assert sum(row["event"] == "teardown" for row in rows) == 1


def test_post_write_interruption_keeps_a_single_result(tmp_path):
    world, plan = _deployed(tmp_path)
    deploy = world.backend.deploy
    append = deploy.audit.append_once

    def interrupted(event, **kw):
        row = append(event, **kw)
        if kw["code"] == "deploy_teardown_done":
            raise OSError("test only")
        return row

    with patch.object(deploy.audit, "append_once", side_effect=interrupted):
        deploy.teardown(plan)
        assert wait_teardown(world.backend, plan)["ledger_pending"]
    fresh = World(tmp_path, fake=world.fake)
    assert len(_results(fresh.backend, plan)) == 1
    assert not fresh.backend.deploy.teardown_status(plan)["ledger_pending"]


def test_bad_journal_is_not_treated_as_an_empty_history(tmp_path):
    world, plan = _deployed(tmp_path)
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    body["plans"][plan]["teardown"] = {"status": "done", "ledger_pending": [{}]}
    path.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="invalid teardown record"):
        World(tmp_path, fake=world.fake)


@pytest.mark.parametrize("automatic", [False, True])
def test_storage_failure_prevents_delete_until_durable_retry(tmp_path, automatic):
    from server_guard.web_backend import WebActionError

    world, plan = _deployed(tmp_path)
    deploy = world.backend.deploy
    with patch.object(world.fake, "delete", wraps=world.fake.delete) as delete:
        with (patch.object(deploy._store, "save", side_effect=OSError("disk full")),
              patch.object(deploy.audit, "append", side_effect=OSError("offline"))):
            if automatic:
                world.timers.fire()
            else:
                with pytest.raises(WebActionError) as failure:
                    deploy.teardown(plan)
                assert failure.value.status == 503
            assert deploy.teardown_status(plan)["status"] == "failed"
            assert not delete.called and mine(world.fake, plan)
        if automatic:
            world.timers.fire()
        else:
            deploy.teardown(plan)
        assert wait_teardown(world.backend, plan)["status"] == "done"
        assert delete.called and not mine(world.fake, plan)


def test_running_attempt_has_no_false_warning_in_api(tmp_path):
    from server_guard import api
    world, plan = _deployed(tmp_path)
    original = world.fake.delete
    seen = []

    def inspect(resource_id, kind=None):
        status = api._teardown_out(plan)
        seen.append((status.status, status.ledger_pending, status.ledger_warning))
        return original(resource_id, kind)

    with patch.object(api, "BACKEND", world.backend), patch.object(world.fake, "delete", side_effect=inspect):
        world.backend.deploy.teardown(plan)
        assert wait_teardown(world.backend, plan)["status"] == "done"
    assert seen and set(seen) == {("running", False, None)}


def test_legacy_state_upgrades_once_and_old_reader_rejects_new_state(tmp_path):
    from server_guard.web_backend import DeployStateStore
    path = tmp_path / "deploy.json"
    legacy = {"version": 1, "plans": {"p": {"teardown": {"status": "done"}}}}
    path.write_text(json.dumps(legacy))
    store = DeployStateStore(path)
    plans = store.load()
    assert plans["p"]["teardown"]["ledger_pending"] == []
    assert json.loads(path.read_text()) == legacy
    store.save(plans)
    persisted = json.loads(path.read_text())
    assert persisted["version"] == 2 and store.load() == plans
    # the v1 reader requires version == 1
    with patch.object(store, "VERSION", 1), pytest.raises(ValueError):
        store.load()
    assert json.loads(path.read_text()) == persisted


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("note_offline", [False, True])
def test_restart_recovers_audited_result_after_all_post_delete_saves_fail(tmp_path, automatic, note_offline):
    world, plan = _deployed(tmp_path)
    deploy = world.backend.deploy
    save, note = deploy._store.save, deploy.run_ledger.note_teardown_once

    def fail_after_delete(plans):
        if plans[plan]["teardown"]["status"] == "done":
            raise OSError("test-only state file outage")
        save(plans)

    with (patch.object(deploy._store, "save", side_effect=fail_after_delete),
          patch.object(deploy.run_ledger, "note_teardown_once", side_effect=OSError if note_offline else note)):
        if automatic:
            world.timers.fire()
        else:
            deploy.teardown(plan)
        assert wait_teardown(world.backend, plan)["status"] == "done"

    path = state_file(tmp_path)
    stale = json.loads(path.read_text())["plans"][plan]["teardown"]
    assert stale["status"] == "running" and stale["ledger_pending"][0]["outcome"] is None
    assert _results(world.backend, plan)[0]["request_id"] == "teardown/" + stale["attempt_id"]
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        for _ in range(2):
            fresh = World(tmp_path, fake=world.fake)
            status = fresh.backend.deploy.teardown_status(plan)
            assert fresh.prompt.calls == 0 and not fresh.boundaries and not fresh.timers.pending
            assert status["status"] == "done" and status["auto"] is automatic
            assert not status["ledger_pending"] and status["ledger_warning"] is None
            assert len(_results(fresh.backend, plan)) == 1
            assert not fresh.backend.deploy.pending_teardowns()
        assert not delete.called
    assert json.loads(path.read_text())["plans"][plan]["teardown"]["status"] == "done"
    notes = [json.loads(line) for line in deploy.run_ledger.path.read_text().splitlines()]
    assert [r["attempt"] for r in notes if r["event"] == "teardown"] == [stale["attempt_id"]]


@pytest.mark.parametrize("fault", ["wrong_plan", "duplicate", "bad_count", "wrong_event", "wrong_auto"])
def test_inconsistent_audit_cannot_close_a_teardown(tmp_path, fault):
    from server_guard.audit import AuditLogCorrupt

    world, plan = _deployed(tmp_path)
    deploy = world.backend.deploy
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    attempt = "a" * 32
    item = dict(id=attempt, outcome=None, left_count=0, intent_written=False,
                auto=False, audit_due=True, note_due=True)
    body["plans"][plan]["teardown"] = dict(status="running", attempt_id=attempt, ledger_pending=[item])
    path.write_text(json.dumps(body))
    for _ in range(2 if fault == "duplicate" else 1):
        deploy.audit.append("held" if fault == "wrong_event" else "executed", request_id="teardown/" + attempt,
                            resource_id="other" if fault == "wrong_plan" else plan, code="deploy_teardown_done",
                            details=dict(left=1 if fault == "bad_count" else 0, auto=fault == "wrong_auto",
                                         intent_written=False))
    with pytest.raises(AuditLogCorrupt):
        World(tmp_path, fake=world.fake)
    assert mine(world.fake, plan)


@pytest.mark.parametrize("outcome,left", [("left", 3), ("failed", 0), (None, 0)])
def test_restart_does_not_treat_a_held_result_or_intent_as_success(tmp_path, outcome, left):
    from server_guard.web_backend import DeployBackend, DeployStateStore

    world, plan = _deployed(tmp_path)
    deploy = world.backend.deploy
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    attempt = "b" * 32
    item = dict(id=attempt, outcome=None, left_count=0, intent_written=False,
                auto=True, audit_due=True, note_due=True)
    body["plans"][plan]["teardown"] = dict(status="running", attempt_id=attempt, ledger_pending=[item], auto=True)
    path.write_text(json.dumps(body))
    deploy.audit.append("intent", request_id="teardown/" + attempt, resource_id=plan,
                        code="deploy_teardown_intent", details={"auto": True})
    if outcome is not None:
        deploy.audit.append("held", request_id="teardown/" + attempt, resource_id=plan,
                            code="deploy_teardown_" + outcome, details=dict(left=left, auto=True, intent_written=True))
    fresh = DeployBackend(None, store=DeployStateStore(path), audit=deploy.audit, ledger=deploy.run_ledger)
    assert fresh.pending_teardowns() == [plan]
    status = fresh.teardown_status(plan)
    assert status["status"] == (outcome or "failed")
    if outcome is None:
        assert status["ledger_warning"] == "reconcile_required"
    else:
        assert not status["ledger_pending"]
        notes = [json.loads(line) for line in deploy.run_ledger.path.read_text().splitlines()]
        assert [(r["outcome"], r["left"]) for r in notes if r["event"] == "teardown"] == [(outcome, left)]


# ---- 결과를 모르는 채 중단된 시도(reconcile_required)를 닫는 조건 ----
def _interrupted(tmp_path, *, auto=False):
    """지우는 도중 서버가 멈춘 상태를 만든다: 상태 파일은 「지우는 중」, 감사 원장에는 의도 기록만 있다."""
    world, plan = _deployed(tmp_path)
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    first = "c" * 32
    item = dict(id=first, outcome=None, left_count=0, intent_written=False,
                auto=auto, audit_due=True, note_due=True)
    body["plans"][plan]["teardown"] = dict(status="running", attempt_id=first, ledger_pending=[item], auto=auto)
    path.write_text(json.dumps(body))
    world.backend.deploy.audit.append("intent", request_id="teardown/" + first, resource_id=plan,
                                      code="deploy_teardown_intent", details={"auto": auto})
    return world, plan, first


def _rows(deploy, attempt):
    return [(e["event"], e["code"]) for e in deploy.audit.entries if e["request_id"] == "teardown/" + attempt]


def _unconfirmed(deploy, attempt):
    return [e for e in deploy.audit.entries
            if e["request_id"] == "teardown/" + attempt and e["code"] == "deploy_teardown_unconfirmed"]


def test_later_clean_teardown_closes_the_interrupted_attempt_without_calling_it_done(tmp_path):
    world, plan, first = _interrupted(tmp_path)
    fresh = World(tmp_path, fake=world.fake)
    deploy = fresh.backend.deploy
    assert deploy.teardown_status(plan)["ledger_warning"] == "reconcile_required"
    assert mine(world.fake, plan), "fixture must leave resources for the second attempt"

    deploy.teardown(plan)
    status = wait_teardown(fresh.backend, plan)

    assert status["status"] == "done" and not mine(world.fake, plan)
    assert not status["ledger_pending"] and status["ledger_warning"] is None
    second = json.loads(state_file(tmp_path).read_text())["plans"][plan]["teardown"]["attempt_id"]
    assert second != first
    # 중단된 시도는 성공으로 적지 않는다 — 「결과 미확인」 한 건과 그것을 확인해 준 시도만 남긴다.
    assert _rows(deploy, first) == [("intent", "deploy_teardown_intent"), ("held", "deploy_teardown_unconfirmed")]
    closing = _unconfirmed(deploy, first)[0]
    assert closing["resource_id"] == plan and closing["details"] == {"auto": False, "confirmed_by": second}
    order = [e["request_id"] for e in deploy.audit.entries
             if e["code"] in ("deploy_teardown_done", "deploy_teardown_unconfirmed")]
    assert order == ["teardown/" + second, "teardown/" + first], "the confirming result must be in the ledger first"
    # 결과를 모르는 시도는 실행 기록에 결과를 지어내지 않는다.
    notes = [json.loads(line) for line in deploy.run_ledger.path.read_text().splitlines()]
    assert [r["attempt"] for r in notes if r["event"] == "teardown"] == [second]


def test_finished_teardown_never_shows_reconcile_required_for_the_closed_attempt(tmp_path):
    world, plan, first = _interrupted(tmp_path)
    fresh = World(tmp_path, fake=world.fake)
    deploy = fresh.backend.deploy
    persist, seen = deploy._persist, []

    def observe():
        status = deploy.teardown_status(plan)   # 끝난 결과를 저장하는 바로 그 순간에 화면이 보게 될 값
        if status["status"] == "done":
            seen.append(status["ledger_warning"])
        return persist()

    with patch.object(deploy, "_persist", side_effect=observe):
        deploy.teardown(plan)
        assert wait_teardown(fresh.backend, plan)["status"] == "done"
    # 화면은 「대조 필요」에서 조회를 멈춘다 — 끝난 뒤에는 서버가 다시 쓰는 「기록 대기」이거나 표식이 없어야 한다.
    assert seen and "reconcile_required" not in seen
    assert seen[0] == "audit_pending"


def test_closed_attempt_stays_closed_and_single_after_restarts(tmp_path):
    world, plan, first = _interrupted(tmp_path)
    fresh = World(tmp_path, fake=world.fake)
    fresh.backend.deploy.teardown(plan)
    assert wait_teardown(fresh.backend, plan)["status"] == "done"
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        for _ in range(2):
            again = World(tmp_path, fake=world.fake)
            status = again.backend.deploy.teardown_status(plan)
            assert again.prompt.calls == 0 and not again.backend.deploy.pending_teardowns()
            assert not status["ledger_pending"] and status["ledger_warning"] is None
            assert len(_unconfirmed(again.backend.deploy, first)) == 1
        assert not delete.called


@pytest.mark.parametrize("outcome", ["left", "failed"])
def test_interrupted_attempt_stays_open_until_a_later_attempt_is_clean(tmp_path, outcome):
    world, plan, first = _interrupted(tmp_path)
    fresh = World(tmp_path, fake=world.fake)
    deploy = fresh.backend.deploy
    if outcome == "left":
        fault = patch.object(world.fake, "delete", side_effect=lambda *a, **k: None)   # 지웠다고 답하지만 그대로 남는다
    else:
        fault = patch.object(deploy, "_cloud_for", side_effect=RuntimeError("test-only session failure"))
    with fault:
        deploy.teardown(plan)
        status = wait_teardown(fresh.backend, plan)
    assert status["status"] == outcome
    assert status["ledger_pending"] and status["ledger_warning"] == "reconcile_required"
    assert not _unconfirmed(deploy, first)
    again = World(tmp_path, fake=world.fake)
    assert again.backend.deploy.teardown_status(plan)["ledger_warning"] == "reconcile_required"
    assert not _unconfirmed(again.backend.deploy, first)
    # 잔여가 남았거나 실패한 시도는 근거가 아니지만, 그 때문에 앞 시도가 닫을 수 없는 항목으로 굳지도 않는다.
    again.backend.deploy.teardown(plan)
    status = wait_teardown(again.backend, plan)
    assert status["status"] == "done" and not status["ledger_pending"] and not mine(world.fake, plan)
    third = json.loads(state_file(tmp_path).read_text())["plans"][plan]["teardown"]["attempt_id"]
    closing, = _unconfirmed(again.backend.deploy, first)
    assert closing["details"] == {"auto": False, "confirmed_by": third}


def test_closing_waits_for_the_confirming_result_to_reach_the_ledger(tmp_path):
    world, plan, first = _interrupted(tmp_path)
    fresh = World(tmp_path, fake=world.fake)
    deploy = fresh.backend.deploy
    append = deploy.audit.append_once

    def result_offline(event, **kw):
        if kw.get("code") == "deploy_teardown_done":
            raise OSError("test-only audit outage")
        return append(event, **kw)

    with patch.object(deploy.audit, "append_once", side_effect=result_offline):
        deploy.teardown(plan)
        status = wait_teardown(fresh.backend, plan)
        # 지우기는 끝났고 남은 것은 기록뿐이다 — 「대조 필요」가 아니라 서버가 다시 쓰는 「기록 대기」로 보인다.
        assert status["status"] == "done" and status["ledger_warning"] == "audit_pending"
        assert not _unconfirmed(deploy, first), "must not close against a result the ledger does not hold"
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        fresh.timers.fire()
        deploy.replay_teardown_records()
        assert not delete.called
    assert not deploy.teardown_status(plan)["ledger_pending"]
    assert len(_unconfirmed(deploy, first)) == 1


def test_closing_record_written_before_a_crash_is_recognized_on_restart(tmp_path):
    world, plan, first = _interrupted(tmp_path)
    fresh = World(tmp_path, fake=world.fake)
    deploy = fresh.backend.deploy
    deploy.teardown(plan)
    assert wait_teardown(fresh.backend, plan)["status"] == "done"
    assert len(_unconfirmed(deploy, first)) == 1
    # 원장에는 닫는 기록이 있는데 상태 파일에는 반영되기 전에 멈춘 경우를 만든다.
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    td = body["plans"][plan]["teardown"]
    td["ledger_pending"] = [dict(id=first, outcome=None, left_count=0, intent_written=False,
                                 auto=False, audit_due=True, note_due=True)]
    path.write_text(json.dumps(body))
    again = World(tmp_path, fake=world.fake)
    status = again.backend.deploy.teardown_status(plan)
    assert status["status"] == "done" and not status["ledger_pending"]
    assert len(_unconfirmed(again.backend.deploy, first)) == 1


def test_closing_record_cannot_stand_in_for_the_current_attempt(tmp_path):
    from server_guard.audit import AuditLogCorrupt

    world, plan, first = _interrupted(tmp_path)
    world.backend.deploy.audit.append("held", request_id="teardown/" + first, resource_id=plan,
                                      code="deploy_teardown_unconfirmed",
                                      details={"auto": False, "confirmed_by": "d" * 32})
    # 지금 시도 자체를 「결과 미확인」으로 닫을 수는 없다 — 남은 자원을 확인해 준 뒤 시도가 없다.
    with pytest.raises(AuditLogCorrupt):
        World(tmp_path, fake=world.fake)
    assert mine(world.fake, plan)


# ---- 닫는 근거는 「같은 계획의 그 시도가 잔여 0으로 끝났다」는 감사 기록 한 건이다(쓸 때도, 다시 읽을 때도) ----
_BASES = {                                            # 뒤 시도의 결과 기록들: (event, code, 다른 계획인가, 잔여 수)
    "same_plan_clean": [("executed", "deploy_teardown_done", False, 0)],
    "other_plan": [("executed", "deploy_teardown_done", True, 0)],
    "left_over": [("held", "deploy_teardown_left", False, 1)],
    "failed": [("held", "deploy_teardown_failed", False, 0)],
    "done_with_leftovers": [("executed", "deploy_teardown_done", False, 2)],
    "two_results": [("executed", "deploy_teardown_done", False, 0), ("held", "deploy_teardown_failed", False, 0)],
    "missing": [],
}


def _closing_case(tmp_path, basis, *, closing_row):
    """앞 시도(first)는 결과를 모르고, 상태 파일은 뒤 시도(second)가 끝났다고 적혀 있다.

    closing_row=False: 닫는 기록을 아직 쓰지 않았다(상태 파일의 항목이 「결과 미확인」으로 올라 있다).
    closing_row=True: 원장에는 닫는 기록이 있고 상태 파일에는 반영되기 전이다."""
    world, plan = _deployed(tmp_path)
    audit = world.backend.deploy.audit
    first, second = "c" * 32, "d" * 32
    audit.append("intent", request_id="teardown/" + first, resource_id=plan, code="deploy_teardown_intent",
                 details={"auto": False})
    for event, code, elsewhere, left in _BASES[basis]:
        audit.append(event, request_id="teardown/" + second, resource_id="another-plan" if elsewhere else plan, code=code,
                     details={"left": left, "intent_written": True, "auto": False})
    item = dict(id=first, outcome=None, left_count=0, intent_written=False, auto=False, audit_due=True, note_due=True)
    if closing_row:
        audit.append("held", request_id="teardown/" + first, resource_id=plan, code="deploy_teardown_unconfirmed",
                     details={"auto": False, "confirmed_by": second})
    else:
        item.update(outcome="unconfirmed", confirmed_by=second, note_due=False)
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    body["plans"][plan]["teardown"] = dict(status="done", attempt_id=second, ledger_pending=[item], auto=False,
                                           left=[], errors=[])
    path.write_text(json.dumps(body))
    return world, plan, first


def _journal(tmp_path, plan):
    return json.loads(state_file(tmp_path).read_text())["plans"][plan]["teardown"]["ledger_pending"]


@pytest.mark.parametrize("closing_row", [False, True], ids=["writing", "rereading"])
def test_the_interrupted_attempt_closes_on_the_same_plans_clean_result(tmp_path, closing_row):
    world, plan, first = _closing_case(tmp_path, "same_plan_clean", closing_row=closing_row)
    fresh = World(tmp_path, fake=world.fake)
    assert not fresh.backend.deploy.teardown_status(plan)["ledger_pending"]
    assert len(_unconfirmed(fresh.backend.deploy, first)) == 1 and _journal(tmp_path, plan) == []


@pytest.mark.parametrize("closing_row", [False, True], ids=["writing", "rereading"])
@pytest.mark.parametrize("basis", ["other_plan", "left_over", "failed", "done_with_leftovers", "two_results"])
def test_a_result_that_is_not_this_plans_clean_finish_closes_nothing(tmp_path, basis, closing_row):
    """다른 계획의 완료나 잔여가 남은 결과를 근거로 닫지 않는다. 대기 표시를 지우지 않고 대조 대상으로 남긴다."""
    world, plan, first = _closing_case(tmp_path, basis, closing_row=closing_row)
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        for _ in range(2):                              # 다시 켜도, 기록 재생을 다시 돌려도 같다
            fresh = World(tmp_path, fake=world.fake)
            deploy = fresh.backend.deploy
            fresh.timers.fire()
            deploy.replay_teardown_records()
            status = deploy.teardown_status(plan)
            assert (status["status"], status["ledger_pending"], status["ledger_warning"]) == ("done", True, "reconcile_required")
            assert len(_unconfirmed(deploy, first)) == int(closing_row), "no closing record may be added"
            item, = _journal(tmp_path, plan)
            assert item["id"] == first and item["outcome"] is None and "confirmed_by" not in item
        assert not delete.called


def test_a_closing_record_without_its_confirming_result_releases_nothing(tmp_path):
    """원장에 닫는 기록만 있고 그것이 가리키는 완료 기록이 없다. 그 기록만 믿고 대기를 풀지 않는다."""
    world, plan, first = _closing_case(tmp_path, "missing", closing_row=True)
    for _ in range(2):
        fresh = World(tmp_path, fake=world.fake)
        fresh.timers.fire()
        fresh.backend.deploy.replay_teardown_records()
        status = fresh.backend.deploy.teardown_status(plan)
        assert (status["ledger_pending"], status["ledger_warning"]) == (True, "reconcile_required")
        assert len(_unconfirmed(fresh.backend.deploy, first)) == 1


def test_writing_still_waits_while_the_confirming_result_is_not_in_the_ledger_yet(tmp_path):
    """뒤 시도의 결과 기록이 아직 없을 뿐이면 닫지도, 대조 대상으로 돌리지도 않고 기다린다."""
    world, plan, first = _closing_case(tmp_path, "missing", closing_row=False)
    fresh = World(tmp_path, fake=world.fake)
    deploy = fresh.backend.deploy
    status = deploy.teardown_status(plan)
    assert (status["ledger_pending"], status["ledger_warning"]) == (True, "audit_pending")
    assert not _unconfirmed(deploy, first)
    deploy.audit.append("executed", request_id="teardown/" + "d" * 32, resource_id=plan, code="deploy_teardown_done",
                        details={"left": 0, "intent_written": True, "auto": False})
    deploy.replay_teardown_records()
    assert not deploy.teardown_status(plan)["ledger_pending"] and len(_unconfirmed(deploy, first)) == 1


def test_writing_waits_when_the_ledger_cannot_be_read(tmp_path):
    """원장을 읽지 못한 것은 「근거가 못 된다」가 아니다. 대조 대상으로 돌리지 않고 다음 재생에서 다시 본다."""
    world, plan, first = _closing_case(tmp_path, "same_plan_clean", closing_row=False)
    with patch("server_guard.audit.FileAuditLog.has_event", side_effect=OSError("test-only audit outage")):
        fresh = World(tmp_path, fake=world.fake)
        deploy = fresh.backend.deploy
        status = deploy.teardown_status(plan)
        assert (status["ledger_pending"], status["ledger_warning"]) == (True, "audit_pending")
        item, = _journal(tmp_path, plan)
        assert (item["outcome"], item["confirmed_by"]) == ("unconfirmed", "d" * 32)
    deploy.replay_teardown_records()
    assert not deploy.teardown_status(plan)["ledger_pending"] and len(_unconfirmed(deploy, first)) == 1


# ---- 이미 쓴 닫는 기록을 다시 읽는 순간에만 근거 조회가 실패한 경우: 읽지 못한 것과 근거가 없는 것을 가른다 ----
def _basis_unreadable(read):
    """뒤 시도(d…)의 결과를 읽는 호출만 실패시킨다. 앞 시도의 닫는 기록을 읽는 호출은 그대로 둔다."""
    from server_guard.audit import FileAuditLog
    original = getattr(FileAuditLog, read)

    def failing(self, *args, **kw):
        if "teardown/" + "d" * 32 in (*args, kw.get("request_id")):
            raise OSError("test-only audit outage")
        return original(self, *args, **kw)

    return patch.object(FileAuditLog, read, failing)


def _waiting(deploy, tmp_path, plan, first):
    status = deploy.teardown_status(plan)
    assert (status["status"], status["ledger_pending"], status["ledger_warning"]) == ("done", True, "audit_pending"), status
    item, = _journal(tmp_path, plan)
    assert (item["id"], item["outcome"], item["confirmed_by"], item["audit_due"]) == (first, "unconfirmed", "d" * 32, True)
    assert len(_unconfirmed(deploy, first)) == 1, "the closing record is neither removed nor repeated"


@pytest.mark.parametrize("read", ["has_event", "for_request"])
def test_a_read_failure_while_rereading_the_closing_record_is_checked_again_without_a_restart(tmp_path, read):
    """닫는 기록과 그 근거가 원장에 모두 있다. 다시 켤 때 근거를 한 번 못 읽었다고 사람의 대조로 넘기지 않는다."""
    world, plan, first = _closing_case(tmp_path, "same_plan_clean", closing_row=True)
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        with _basis_unreadable(read):
            fresh = World(tmp_path, fake=world.fake)
            deploy = fresh.backend.deploy
            _waiting(deploy, tmp_path, plan, first)
            deploy.replay_teardown_records()                # 못 읽는 동안에는 몇 번을 다시 봐도 그대로 기다린다
            _waiting(deploy, tmp_path, plan, first)
        deploy.replay_teardown_records()                    # 원장이 다시 읽힌다 — 다시 켜지도, 다시 지우지도 않는다
        assert not deploy.teardown_status(plan)["ledger_pending"] and _journal(tmp_path, plan) == []
        assert len(_unconfirmed(deploy, first)) == 1
        assert not delete.called


def test_the_retry_after_a_read_failure_is_scheduled_by_the_server_itself(tmp_path):
    """사람이 재생을 부르지 않아도 예약된 재시도가 근거를 다시 읽어 닫는다."""
    world, plan, first = _closing_case(tmp_path, "same_plan_clean", closing_row=True)
    with _basis_unreadable("has_event"):
        fresh = World(tmp_path, fake=world.fake)
        _waiting(fresh.backend.deploy, tmp_path, plan, first)
    fresh.timers.fire()
    assert not fresh.backend.deploy.teardown_status(plan)["ledger_pending"]
    assert len(_unconfirmed(fresh.backend.deploy, first)) == 1


def test_a_restart_during_the_read_failure_keeps_waiting(tmp_path):
    world, plan, first = _closing_case(tmp_path, "same_plan_clean", closing_row=True)
    with _basis_unreadable("has_event"):
        for _ in range(2):
            fresh = World(tmp_path, fake=world.fake)
            _waiting(fresh.backend.deploy, tmp_path, plan, first)
    again = World(tmp_path, fake=world.fake)
    assert not again.backend.deploy.teardown_status(plan)["ledger_pending"]
    assert len(_unconfirmed(again.backend.deploy, first)) == 1


@pytest.mark.parametrize("restart", [False, True], ids=["replay", "restart"])
@pytest.mark.parametrize("basis", ["other_plan", "left_over", "failed", "done_with_leftovers", "two_results", "missing"])
def test_a_read_failure_does_not_turn_a_bad_basis_into_a_good_one_or_an_endless_wait(tmp_path, basis, restart):
    """못 읽는 동안에는 기다리고, 다시 읽혔을 때 근거가 못 되거나 없으면 대조 대상으로 남긴다.

    닫는 기록이 이미 원장에 있는데 그것이 가리키는 결과가 없으면(`missing`) 기다려도 오지 않는다 — 「기록 대기」로 두지 않는다."""
    world, plan, first = _closing_case(tmp_path, basis, closing_row=True)
    with patch.object(world.fake, "delete", side_effect=AssertionError) as delete:
        with _basis_unreadable("has_event"):
            fresh = World(tmp_path, fake=world.fake)
            _waiting(fresh.backend.deploy, tmp_path, plan, first)
        for _ in range(2):
            if restart:
                fresh = World(tmp_path, fake=world.fake)
            deploy = fresh.backend.deploy
            deploy.replay_teardown_records()
            status = deploy.teardown_status(plan)
            assert (status["status"], status["ledger_pending"], status["ledger_warning"]) == ("done", True, "reconcile_required"), status
            item, = _journal(tmp_path, plan)
            assert item["id"] == first and item["outcome"] is None and "confirmed_by" not in item and item["audit_due"] is False
            assert len(_unconfirmed(deploy, first)) == 1, "no closing record may be added"
        assert not delete.called


def test_a_corrupt_read_of_the_basis_is_not_taken_as_no_basis(tmp_path):
    from server_guard.audit import AuditLogCorrupt, FileAuditLog

    world, plan, first = _closing_case(tmp_path, "same_plan_clean", closing_row=True)
    with patch.object(FileAuditLog, "has_event", side_effect=AuditLogCorrupt("test-only")):
        fresh = World(tmp_path, fake=world.fake)
        _waiting(fresh.backend.deploy, tmp_path, plan, first)
    fresh.backend.deploy.replay_teardown_records()
    assert not fresh.backend.deploy.teardown_status(plan)["ledger_pending"]


def test_an_attempt_left_for_reconciliation_is_not_raised_again_by_a_later_replay(tmp_path):
    """대조 대상으로 남긴 항목을 기록 재생이 다시 「결과 미확인」으로 올리면 재생 때마다 표시가 바뀌고 상태 파일을 다시 쓴다."""
    world, plan, first = _closing_case(tmp_path, "other_plan", closing_row=False)
    fresh = World(tmp_path, fake=world.fake)
    deploy, seen = fresh.backend.deploy, []
    persist = deploy._persist

    def watch():
        seen.append(deploy.teardown_status(plan)["ledger_warning"])
        return persist()

    with patch.object(deploy, "_persist", side_effect=watch):
        for _ in range(3):
            deploy.replay_teardown_records()
    assert seen == [], "a replay has nothing left to write for it"
    assert deploy.teardown_status(plan)["ledger_warning"] == "reconcile_required"


@pytest.mark.parametrize("fault", ["no_confirmer", "self_confirmed", "extra_left"])
def test_bad_unconfirmed_journal_entry_is_rejected(tmp_path, fault):
    world, plan = _deployed(tmp_path)
    path = state_file(tmp_path)
    body = json.loads(path.read_text())
    first, second = "c" * 32, "d" * 32
    item = dict(id=first, outcome="unconfirmed", left_count=1 if fault == "extra_left" else 0, intent_written=False,
                auto=False, audit_due=True, note_due=False, confirmed_by=second)
    if fault == "no_confirmer":
        del item["confirmed_by"]
    if fault == "self_confirmed":
        item["confirmed_by"] = first
    body["plans"][plan]["teardown"] = dict(status="done", attempt_id=second, ledger_pending=[item], auto=False,
                                           left=[], errors=[])
    path.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="invalid teardown record"):
        World(tmp_path, fake=world.fake)
