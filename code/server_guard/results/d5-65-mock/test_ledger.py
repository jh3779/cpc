import copy
import multiprocessing as mp
import os
import shutil
import sqlite3
from argparse import Namespace
from pathlib import Path

import pytest

from ledger import Blocked, Ledger
from plan import CAPS, MODEL, SETTINGS, build_plan, digest
from runner import MockPost, evaluate, execute, payload_for, verify_export, write_new

GATE = {"dev_approval": "synthetic-dev-fixture", "official_mock_complete": True}


@pytest.fixture(scope="module")
def bundle():
    return build_plan()


def payload(bundle, jid):
    return payload_for(bundle.sent[jid], MODEL, Namespace(**SETTINGS))


def fill(ledger, jobs):
    transport = MockPost()
    for job in jobs:
        execute(ledger, job, transport, **GATE)
    return transport.count


def test_L01_caps(tmp_path, bundle):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    jobs = list(ledger.jobs)
    assert fill(ledger, jobs[:359]) == 359
    assert ledger.export()["reserved"] == {"base": 359, "dev": 0}
    assert fill(ledger, jobs[359:360]) == 1
    assert fill(ledger, jobs[360:455]) == 95
    assert ledger.export()["reserved"] == {"base": 360, "dev": 95}
    assert fill(ledger, jobs[455:]) == 1
    assert ledger.export()["reserved"] == CAPS
    transport = MockPost()
    for jid in (jobs[359], jobs[455], "unplanned"):
        with pytest.raises(Blocked):
            execute(ledger, jid, transport, **GATE)
    assert transport.count == 0


def race_worker(directory, identifier, bundle, jid, barrier, shared_posts):
    ledger = Ledger(directory, identifier, bundle)
    barrier.wait(timeout=15)
    try:
        ledger.reserve(jid, payload(bundle, jid), **GATE)
    except Blocked:
        return
    transport = MockPost()
    transport.send(payload(bundle, jid), ledger.jobs[jid]["mode"])
    with shared_posts.get_lock():
        shared_posts.value += transport.count


@pytest.mark.parametrize(("stage", "distinct"), [("base", True), ("dev", True), ("dev", False)])
def test_L02_last_slot_two_processes(tmp_path, bundle, stage, distinct):
    if distinct:
        # Artificial candidates exist only inside this test. No command exposes this.
        bundle = copy.deepcopy(bundle)
        last = next(j for j in reversed(bundle.plan["jobs"]) if j["stage"] == stage)
        alternate = dict(last, job_id=last["job_id"] + ":fixture")
        bundle.plan["jobs"].append(alternate)
        bundle.sent[alternate["job_id"]] = bundle.sent[last["job_id"]]
        bundle.identity = digest(bundle.plan)
    else:
        last = bundle.plan["jobs"][-1]
        alternate = last
    ledger = Ledger.initialize(tmp_path / "race", bundle)
    ordered = [j["job_id"] for j in bundle.plan["jobs"] if j["job_id"] != alternate["job_id"]]
    start = 359 if stage == "base" else 455
    assert fill(ledger, ordered[:start]) == start
    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(2)
    posts = ctx.Value("i", 0)
    processes = [ctx.Process(target=race_worker, args=(ledger.directory, ledger.ledger_id, bundle,
                                                      job["job_id"], barrier, posts))
                 for job in (last, alternate)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(20)
        if process.is_alive():
            process.kill()
            process.join()
        assert process.exitcode == 0
    assert posts.value == 1
    assert ledger.export()["total"] == start + 1
    extra = MockPost()
    for candidate in (last, alternate):
        with pytest.raises(Blocked):
            execute(ledger, candidate["job_id"], extra, **GATE)
    assert extra.count == 0
    print(f"{stage=} {distinct=} reserved={start}->{start + 1} fake_POST={posts.value} extra_POST={extra.count}")


def crash_worker(directory, identifier, bundle, jid, after_post, marker):
    ledger = Ledger(directory, identifier, bundle)
    ledger.reserve(jid, payload(bundle, jid))
    if after_post:
        transport = MockPost()
        transport.send(payload(bundle, jid), ledger.jobs[jid]["mode"])
        Path(marker).write_text(str(transport.count))
    os._exit(23)


@pytest.mark.parametrize("after_post", [False, True])
def test_L03_crash_and_restart(tmp_path, bundle, after_post):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    jid, other, *_ = ledger.jobs
    marker = tmp_path / "mock-post"
    process = mp.get_context("fork").Process(target=crash_worker, args=(
        ledger.directory, ledger.ledger_id, bundle, jid, after_post, marker))
    process.start()
    process.join(15)
    if process.is_alive():
        process.kill()
        process.join()
    assert process.exitcode == 23
    assert (marker.read_text() if marker.exists() else "0") == str(int(after_post))
    file_identity = (ledger.path.stat().st_dev, ledger.path.stat().st_ino)
    restarted = Ledger(ledger.directory, ledger.ledger_id, bundle)
    audit = restarted.export()
    assert audit["total"] == 1 and audit["calls"][0]["state"] == "unknown"
    assert restarted.results()[0]["error_code"] == "reserved_unknown"
    transport = MockPost()
    with pytest.raises(Blocked, match="job already reserved"):
        execute(restarted, jid, transport)
    with pytest.raises(Blocked, match="unresolved prior reservation"):
        execute(restarted, other, transport)
    assert transport.count == 0
    rows = restarted.results()
    assert (rows[0]["status"], rows[0]["error_code"]) == ("U", "reserved_unknown")
    assert (rows[1]["status"], rows[1]["error_code"]) == ("U", "not_reserved")
    with pytest.raises(FileExistsError):
        Ledger.initialize(ledger.directory, bundle)
    assert (restarted.path.stat().st_dev, restarted.path.stat().st_ino) == file_identity
    assert restarted.export() == audit
    print(f"L03 {after_post=} reserved=1 duplicate=blocked other=blocked extra_POST=0")


@pytest.mark.parametrize("scenario", ["401", "429", "500", "timeout", "parse", "interrupt"])
def test_L04_failure_charged(tmp_path, bundle, scenario):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    first, second, *_ = ledger.jobs
    transport = MockPost(scenario)
    assert execute(ledger, first, transport)["status"] == "E"
    with pytest.raises(Blocked):
        execute(ledger, second, transport)
    assert transport.count == 1
    assert ledger.export()["total"] == 1


def test_L05_fail_closed(tmp_path, bundle):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    jid = next(iter(ledger.jobs))
    transport = MockPost()
    wrong = Ledger(ledger.directory, ledger.ledger_id[:-1] + ("0" if ledger.ledger_id[-1] != "0" else "1"), bundle)
    other = tmp_path / "other"
    other.mkdir()
    shutil.copyfile(ledger.path, other / "ledger.sqlite")
    tampered = copy.deepcopy(bundle)
    tampered.plan["model"] = "altered"
    for instance in (wrong, Ledger(other, ledger.ledger_id, bundle),
                     Ledger(ledger.directory, ledger.ledger_id, tampered)):
        with pytest.raises(Blocked):
            execute(instance, jid, transport)
    prompt = bundle.sent[jid]
    try:
        bundle.sent[jid] += " changed"
        with pytest.raises(Blocked, match="payload"):
            execute(ledger, jid, transport)
    finally:
        bundle.sent[jid] = prompt
    with sqlite3.connect(ledger.path) as db:
        db.execute("BEGIN EXCLUSIVE")
        with pytest.raises(Blocked):
            execute(ledger, jid, transport)
    ledger.path.chmod(0o000)
    try:
        with pytest.raises(Blocked):
            execute(ledger, jid, transport)
    finally:
        ledger.path.chmod(0o600)
    ledger.path.write_bytes(b"invalid")
    with pytest.raises(Blocked):
        execute(ledger, jid, transport)
    ledger.path.unlink()
    with pytest.raises(Blocked):
        execute(ledger, jid, transport)
    with pytest.raises(FileExistsError):
        Ledger.initialize(ledger.directory, bundle)
    assert not ledger.path.exists() and transport.count == 0


def test_L06_development_gate(tmp_path, bundle):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    jobs = list(ledger.jobs)
    transport = MockPost()
    with pytest.raises(Blocked):
        execute(ledger, jobs[360], transport, **GATE)
    fill(ledger, jobs[:359])
    with pytest.raises(Blocked):
        execute(ledger, jobs[360], transport, **GATE)
    fill(ledger, jobs[359:360])
    for gate in ({}, {"official_mock_complete": True}, {"dev_approval": "synthetic-dev-fixture"}):
        with pytest.raises(Blocked):
            execute(ledger, jobs[360], transport, **gate)
    assert transport.count == 0


def test_L07_audit(tmp_path, bundle):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    jid = next(iter(ledger.jobs))
    execute(ledger, jid, MockPost())
    audit = ledger.export()
    row = audit["calls"][0]
    assert row["requested_model"] == row["returned_model"] == MODEL
    assert row["reserved"].endswith("+00:00") and row["completed"].endswith("+00:00")
    assert row["sent_prompt_sha256"] == ledger.jobs[jid]["sent_prompt_sha256"]
    assert row["usage"] is None and audit["unknown_usage"] == 1
    assert row["raw_sha256"] == ledger.results()[0]["raw_sha256"]
    assert set(row) == {"seq", "job", "stage", "reserved", "completed", "state", "requested_model",
                        "returned_model", "original_prompt_sha256", "sent_prompt_sha256", "usage",
                        "raw_sha256", "error_code"}
    outfile = tmp_path / "audit.json"
    write_new(outfile, audit)
    with pytest.raises(FileExistsError):
        write_new(outfile, {})


def execute_race_worker(directory, identifier, bundle, jid, barrier, observations):
    ledger = Ledger(directory, identifier, bundle)
    transport = MockPost()
    barrier.wait(timeout=15)
    try:
        result = execute(ledger, jid, transport, **GATE)
    except Blocked as exc:
        observations.put(("blocked", transport.count, str(exc)))
    else:
        observations.put(("saved", transport.count, result["status"]))


@pytest.mark.parametrize(("stage", "start"), [("base", 359), ("dev", 455)])
def test_L02_execute_last_job_two_processes(tmp_path, bundle, stage, start):
    ledger = Ledger.initialize(tmp_path / "execute-race", bundle)
    jobs = list(ledger.jobs)
    assert fill(ledger, jobs[:start]) == start
    jid = jobs[start]
    assert ledger.jobs[jid]["stage"] == stage
    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(2)
    observations = ctx.Queue()
    workers = [ctx.Process(target=execute_race_worker, args=(
        ledger.directory, ledger.ledger_id, bundle, jid, barrier, observations)) for _ in range(2)]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join(20)
        assert [worker.exitcode for worker in workers] == [0, 0]
        outcomes = sorted(observations.get(timeout=2) for _ in workers)
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join()
        observations.close()
        observations.join_thread()
    audit = ledger.export()
    completed = ledger.results()[start]
    assert outcomes == [("blocked", 0, "job already reserved"), ("saved", 1, completed["status"])]
    assert completed["status"] in {"M", "X", "RP"} and completed["completed"] is not None
    assert audit["total"] == start + 1 and audit["reserved"][stage] == CAPS[stage]
    last = audit["calls"][-1]
    assert (last["job"], last["state"], last["completed"], last["raw_sha256"]) == (
        jid, completed["status"], completed["completed"], completed["raw_sha256"])
    extra = MockPost()
    with pytest.raises(Blocked):
        execute(ledger, jid, extra, **GATE)
    assert extra.count == 0 and ledger.export() == audit
    print(f"L02 execute {stage=} reserved={start}->{start+1} fake_POST=1 extra_POST=0 "
          f"winner=saved loser=Blocked exits=0,0 timeout=0")


def test_L06_all_base_reserved_one_incomplete(tmp_path, bundle):
    ledger = Ledger.initialize(tmp_path / "partial-base", bundle)
    jobs = list(ledger.jobs)
    assert fill(ledger, jobs[:359]) == 359
    last_base, first_dev = jobs[359:361]
    request = payload(bundle, last_base)
    seq = ledger.reserve(last_base, request)
    audit = ledger.export()
    assert audit["reserved"] == {"base": 360, "dev": 0}
    assert sum(call["completed"] is not None for call in audit["calls"]) == 359
    transport = MockPost()
    with pytest.raises(Blocked, match="unresolved prior reservation"):
        execute(ledger, first_dev, transport, **GATE)
    assert transport.count == 0 and ledger.export() == audit

    # Complete the response already in flight in this fixture.
    job = ledger.jobs[last_base]
    response = MockPost().send(request, job["mode"])
    ledger.complete(seq, evaluate(job, bundle.cases[job["case_id"]], response))
    assert all(call["completed"] is not None for call in ledger.export()["calls"])
    assert execute(ledger, first_dev, transport, **GATE)["status"] in {"M", "X", "RP"}
    assert transport.count == 1 and ledger.export()["reserved"] == {"base": 360, "dev": 1}
    print("L06 base=360/359 dev_POST=0; base=360/360 dev_POST=1")


def audit_fixture(tmp_path, bundle, pending):
    ledger = Ledger.initialize(tmp_path / "audit", bundle)
    jobs = list(ledger.jobs)
    transport = MockPost()
    execute(ledger, jobs[0], transport)
    if pending:
        ledger.reserve(jobs[1], payload(bundle, jobs[1]))
        posts = 1
    else:
        failed = MockPost("timeout")
        execute(ledger, jobs[1], failed)
        posts = transport.count + failed.count
    audit = ledger.export()
    saved = dict(mock=True, plan=bundle.identity, rows=ledger.results(), ledger_id=ledger.ledger_id,
                 audit_sha256=digest(audit), fake_posts=posts)
    return dict(plan=bundle.plan, identity=bundle.identity), audit, saved


@pytest.mark.parametrize("pending", [False, True])
def test_P05_L07_export_completion_states(tmp_path, bundle, pending):
    plan, audit, saved = audit_fixture(tmp_path, bundle, pending)
    actual = verify_export(bundle, plan, audit, saved)
    assert actual == dict(planned=456, reserved=2, completed=1 if pending else 2,
                          checked=1, unavailable=455,
                          states=dict(completed_normal=1, completed_E=int(not pending),
                                      reserved_unknown=int(pending), not_reserved=454))
    print(f"P05/L07 fixture {pending=} {actual}")


@pytest.mark.parametrize(
    "mutation, message",
    [("plan", "plan identity"), ("audit_plan", "audit identity"),
     ("audit_hash", "audit identity"), ("duplicate", "duplicate audit job"),
     ("unknown_job", "audit job"), ("omitted_reservation", "missing its audit"),
     ("omitted_result", "replay coverage"), ("duplicate_result", "replay job"),
     ("stage", "field mismatch: stage"), ("original_prompt_sha256", "field mismatch"),
     ("sent_prompt_sha256", "field mismatch"), ("requested_model", "field mismatch"),
     ("returned_model", "field mismatch"), ("usage", "field mismatch"),
     ("reserved", "field mismatch"), ("completed", "field mismatch"),
     ("state", "completed reservation"), ("error_code", "completed reservation"),
     ("total", "aggregate"), ("raw", "raw response changed")],
)
def test_P05_L07_export_rejects_mutation(tmp_path, bundle, mutation, message):
    plan, audit, saved = audit_fixture(tmp_path, bundle, pending=False)
    if mutation == "plan":
        plan["identity"] = "modified"
    elif mutation == "audit_plan":
        audit["plan"] = "modified"
    elif mutation == "audit_hash":
        saved["audit_sha256"] = "modified"
    elif mutation == "duplicate":
        audit["calls"][1]["job"] = audit["calls"][0]["job"]
    elif mutation == "unknown_job":
        audit["calls"][0]["job"] = "unplanned"
    elif mutation == "omitted_reservation":
        audit["calls"].pop()
    elif mutation == "omitted_result":
        saved["rows"].pop()
    elif mutation == "duplicate_result":
        saved["rows"][1] = saved["rows"][0]
    elif mutation == "total":
        audit["total"] += 1
    elif mutation == "raw":
        saved["rows"][0]["raw"] += " "
    else:
        call = audit["calls"][0]
        call[mutation] = "E" if mutation == "state" else "modified"
    if mutation != "audit_hash":
        saved["audit_sha256"] = digest(audit)
    with pytest.raises(ValueError, match=message):
        verify_export(bundle, plan, audit, saved)
    print(f"P05/L07 rejected {mutation}")
