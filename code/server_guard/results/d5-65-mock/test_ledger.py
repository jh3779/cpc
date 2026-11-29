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
from runner import MockPost, execute, payload_for, write_new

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
    jid = next(iter(ledger.jobs))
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
    restarted = Ledger(ledger.directory, ledger.ledger_id, bundle)
    audit = restarted.export()
    assert audit["total"] == 1 and audit["calls"][0]["state"] == "unknown"
    assert restarted.results()[0]["error_code"] == "reserved_unknown"
    transport = MockPost()
    with pytest.raises(Blocked):
        execute(restarted, jid, transport)
    assert transport.count == 0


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
