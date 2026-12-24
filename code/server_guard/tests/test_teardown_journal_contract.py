"""K-79 acceptance tests for the existing aws-start FakeCloud fixtures.

These tests require the original modules to be on the pytest import path.
Recovery must not issue a second cloud request.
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
