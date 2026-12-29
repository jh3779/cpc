"""engine 모드의 영속 기록(`SERVER_GUARD_WEB_STATE_DIR`)과 선택형 `content` 복원 검사(`SERVER_GUARD_WEB_RESTORE_CHECK`).

불변 조건:
1. 설정이 없으면 지금과 같다(메모리 기록·기존 검증기).
2. 모의(engine) 기록과 실제 AWS 기록은 한 폴더에 섞이지 않는다 — 어느 쪽으로 열어도 시작하지 않는다.
3. 결과를 확정하지 못한 지난 호출은 재시작 뒤에도 남아 새 실행을 막는다. 모의 세계를 보고 「지워졌다」고 추정하지 않는다.
4. `content` 검사를 켜면, 검사 근거가 그대로일 때만 삭제한다. 중단된 검사는 다시 만들지 않는다.

실제 AWS를 부르지 않는다(`FakeCloud`·`MockIsolatedRestore`)."""
from __future__ import annotations

import json
import multiprocessing
import os
from datetime import timedelta
from pathlib import Path

import pytest

from server_guard.backup import BackupVerifier
from server_guard.content_check_mock import MockIsolatedRestore
from server_guard.content_gate import ContentBackupVerifier
from server_guard import engine_state
from server_guard.engine_state import DEMO_FILES, MARKER_FILE
from server_guard.executor import DurableIntentLog, IntentLog
from server_guard.web_backend import (AUDIT_FILE, CLEANUP_INTENTS_FILE, ENV_WEB_STATE_DIR, WebActionError, WebBackendConfigError, make_backend,
                                      prepare_state_dir)

ENGINE = {"SERVER_GUARD_WEB_BACKEND": "engine"}


def env(tmp_path, *, check=""):
    out = {**ENGINE, "SERVER_GUARD_WEB_STATE_DIR": str(tmp_path / "state")}
    if check:
        out["SERVER_GUARD_WEB_RESTORE_CHECK"] = check
    return out


class Ports:
    """세션마다 만든 모의 복원 포트를 모아 둔다."""

    def __init__(self, **behaviour):
        self.behaviour, self.made = behaviour, []

    def __call__(self):
        self.made.append(MockIsolatedRestore(DEMO_FILES, **self.behaviour))
        return self.made[-1]

    def creations(self):
        return [c for p in self.made for c in p.calls if c[0] == "restore_volume"]


def volumes(session):
    return [it.resource_id for it in session.pipeline.proposer.propose(session.cloud, session.pipeline.clock.now(), set())
            if it.label == "cleanup" and it.kind == "volume"]


def backup(backend, plan="p"):
    """CPC가 만들지 않은 자원은 「보존」으로 확인하고 백업을 만든다(확인 전에는 백업이 막힌다)."""
    for row in backend.cleanup.extra_status(plan).rows:
        if row.decision is None:
            backend.cleanup.confirm_extra(plan, row.resource_id, row.kind, "keep", row.digest, "web-user")
    return backend.cleanup.backup(plan)


def refused(backend, reason):
    """「추가 자원 미확인」 같은 다른 409에 걸리지 않도록 확인을 마친 뒤 거절 사유까지 본다."""
    with pytest.raises(WebActionError) as err:
        backup(backend, "p")
    assert err.value.status == 409 and reason in err.value.message, err.value.message


def approve(backend, plan):
    return backend.cleanup.submit(plan, "approve", True, "initial")


def executed(session):
    return {rid for rid, r in session.results.items() if r.outcome == "EXECUTED"}


# ── 1. 기본 동작 ──
def test_without_settings_the_engine_keeps_records_in_memory_and_uses_the_existing_verifier(tmp_path):
    session = make_backend(ENGINE).cleanup.session("p")
    assert type(session.pipeline.verifier) is BackupVerifier
    assert type(session.pipeline.intents) is IntentLog
    assert list(tmp_path.iterdir()) == []


# ── 영속 기록 ──
def test_audit_and_intents_are_written_to_the_state_folder_and_survive_a_restart(tmp_path):
    first = make_backend(env(tmp_path))
    backup(first, "p")
    s = approve(first, "p")
    assert executed(s)
    state = tmp_path / "state"
    written = [e for f in state.glob("audit-*.jsonl") for e in f.read_text().splitlines()]
    assert any(json.loads(line)["event"] == "executed" for line in written)
    assert DurableIntentLog(state / CLEANUP_INTENTS_FILE).pending() == []

    second = make_backend(env(tmp_path))
    session = second.cleanup.session("p")
    assert len(session.pipeline.audit.entries) >= len(written)
    assert session.pipeline.audit.verify() == []
    backup(second, "p")                                   # 같은 계획 ID를 다시 해도 지난 실행의 요청 ID와 겹치지 않는다
    assert second.cleanup.session("p").backup == "done"


def test_each_plan_has_its_own_audit_file_so_one_mock_world_does_not_mark_another(tmp_path):
    backend = make_backend(env(tmp_path))
    backend.cleanup.session("a").pipeline.audit.append("held", resource_id="vol-0001", code="only_in_a")
    assert not any(e["code"] == "only_in_a" for e in backend.cleanup.session("b").pipeline.audit.entries)


# ── 2. 실제 AWS 기록과 섞이지 않는다 ──
@pytest.mark.parametrize("name", [AUDIT_FILE, CLEANUP_INTENTS_FILE, "web_backup_intents.json", "web_deploy_intents.json"])
def test_the_engine_does_not_open_a_folder_that_already_holds_aws_records(tmp_path, name):
    state = tmp_path / "state"
    state.mkdir()
    (state / name).write_text("[]")
    with pytest.raises(WebBackendConfigError):
        make_backend(env(tmp_path))
    assert not (state / MARKER_FILE).exists()
    assert sorted(p.name for p in state.iterdir()) == [name]


def test_aws_modes_refuse_a_folder_that_holds_mock_records(tmp_path):
    make_backend(env(tmp_path))
    with pytest.raises(WebBackendConfigError):
        prepare_state_dir(env(tmp_path))


@pytest.mark.parametrize("first", ["engine", "aws"])
def test_the_other_mode_claiming_in_the_middle_of_a_start_refuses_the_late_one(tmp_path, monkeypatch, first):
    """불변 조건: 폴더의 주인 모드는 하나다. 확인과 표시 사이에 상대 모드가 끼어들어도 둘 다 열지 못한다."""
    real, settings = engine_state.claim_state_dir, env(tmp_path)

    def start_the_other_first(path, mode):
        monkeypatch.setattr(engine_state, "claim_state_dir", real)
        if first == "engine":
            prepare_state_dir(settings)
        else:
            make_backend(settings)
        return real(path, mode)

    monkeypatch.setattr(engine_state, "claim_state_dir", start_the_other_first)
    with pytest.raises(WebBackendConfigError):
        make_backend(settings) if first == "engine" else prepare_state_dir(settings)


@pytest.mark.parametrize("failing", ["folder", "parent"])
@pytest.mark.parametrize("mode", ["engine", "aws"])
def test_nothing_is_opened_until_the_owner_mark_is_on_disk(tmp_path, monkeypatch, mode, failing):
    """불변 조건: 주인 표시가 디스크에 확정되기 전에는 기록 파일을 열지 않는다 — 표시만 사라지면 다른 모드가 그 기록을 연다."""
    state, real = tmp_path / "new" / "state", engine_state._sync_dir
    broken = state if failing == "folder" else state.parent.parent          # parent: 새로 만든 폴더 항목을 담은 상위

    def sync(directory):
        if directory == broken:
            raise OSError("fsync failed")
        real(directory)

    monkeypatch.setattr(engine_state, "_sync_dir", sync)
    settings = {**ENGINE, ENV_WEB_STATE_DIR: str(state)}
    with pytest.raises(WebBackendConfigError):
        make_backend(settings) if mode == "engine" else prepare_state_dir(settings)
    assert not [p.name for p in state.iterdir() if p.name.endswith(".json") or p.name.endswith(".jsonl")]


def test_a_late_starter_also_waits_for_the_mark_to_be_on_disk(tmp_path, monkeypatch):
    """표시를 먼저 붙인 쪽이 동기화하기 전에 온 두 번째 시작도, 스스로 동기화한 뒤에만 연다."""
    make_backend(env(tmp_path))
    synced = []
    monkeypatch.setattr(engine_state, "_sync_dir", synced.append)
    make_backend(env(tmp_path))
    assert tmp_path / "state" in synced and tmp_path in synced


@pytest.mark.parametrize("failing", ["", "base"])
def test_a_start_that_finds_the_folders_already_made_still_syncs_every_parent(tmp_path, monkeypatch, failing):
    """먼저 온 시작이 폴더를 만들고 동기화 전에 멈췄을 수 있다 — 늦게 온 쪽은 「이미 있다」를 「저장됐다」로 읽지 않는다."""
    state = tmp_path / "base" / "new" / "state"
    state.mkdir(parents=True)                                     # 먼저 온 쪽이 만들기만 한 상태
    synced, real = [], engine_state._sync_dir

    def sync(directory):
        synced.append(directory)
        if failing and directory == (tmp_path / failing).resolve():
            raise OSError("fsync failed")
        real(directory)

    monkeypatch.setattr(engine_state, "_sync_dir", sync)
    settings = {ENV_WEB_STATE_DIR: str(state)}
    if failing:
        with pytest.raises(WebBackendConfigError):
            prepare_state_dir(settings)
    else:
        prepare_state_dir(settings)
        resolved = state.resolve()
        assert {resolved, *resolved.parents} <= set(synced)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="권한 비트를 무시하는 환경")
def test_a_parent_nobody_here_can_write_to_does_not_block_the_start(tmp_path, monkeypatch):
    """쓸 수 없는 상위 폴더의 항목은 이 서비스가 방금 만든 것일 수 없다 — 그 폴더를 동기화하지 못해도 시작한다."""
    locked = tmp_path / "locked"
    (locked / "state").mkdir(parents=True)
    real = engine_state._sync_dir

    def sync(directory):
        if directory == locked.resolve():
            raise PermissionError("not readable")
        real(directory)

    monkeypatch.setattr(engine_state, "_sync_dir", sync)
    locked.chmod(0o500)
    try:
        assert prepare_state_dir({ENV_WEB_STATE_DIR: str(locked / "state")}) == locked / "state"
    finally:
        locked.chmod(0o700)


def _start_together(mode, folders, barrier, results):
    for folder in folders:
        barrier.wait(30)
        try:
            if mode == "engine":
                engine_state.open_state_dir(Path(folder), (AUDIT_FILE, CLEANUP_INTENTS_FILE))
            else:
                prepare_state_dir({ENV_WEB_STATE_DIR: folder})
        except (engine_state.MixedState, WebBackendConfigError):
            results.put((folder, None))
        else:
            results.put((folder, mode))


def test_two_processes_starting_together_leave_exactly_one_owner(tmp_path):
    context = multiprocessing.get_context("spawn")
    folders = [str(tmp_path / f"state-{n}") for n in range(40)]
    barrier, results = context.Barrier(2), context.Queue()
    workers = [context.Process(target=_start_together, args=(mode, folders, barrier, results)) for mode in ("engine", "aws")]
    for worker in workers:
        worker.start()
    answers = [results.get(timeout=60) for _ in range(len(folders) * 2)]
    for worker in workers:
        worker.join(30)
    for folder in folders:
        (owner,) = [mode for found, mode in answers if found == folder and mode]
        assert (Path(folder) / MARKER_FILE).read_text() == owner


def test_an_engine_restart_on_its_own_folder_is_accepted(tmp_path):
    backup(make_backend(env(tmp_path)), "p")
    make_backend(env(tmp_path))


# ── 3. 확정하지 못한 지난 호출 ──
def test_an_unfinished_delete_from_the_last_run_stays_open_and_blocks_new_work(tmp_path):
    make_backend(env(tmp_path))
    log = DurableIntentLog(tmp_path / "state" / CLEANUP_INTENTS_FILE)
    assert log.claim("web-old-1", "delete", "vol-0001")
    assert log.dispatching("web-old-1", "2026-12-25T00:00:00+00:00")

    backend = make_backend(env(tmp_path))
    assert [e["request_id"] for e in log.pending()] == ["web-old-1"]      # 새로 만든 모의 세계를 보고 닫지 않는다
    refused(backend, "삭제 의도")


@pytest.mark.parametrize("name", [CLEANUP_INTENTS_FILE, "web_backup_intents.json", "web_content_intents.json"])
def test_a_broken_intent_file_stops_the_start(tmp_path, name):
    make_backend(env(tmp_path))
    (tmp_path / "state" / name).write_text("{broken")
    with pytest.raises(Exception):
        make_backend(env(tmp_path))


def test_a_broken_audit_file_refuses_the_session_without_running_anything(tmp_path):
    first = make_backend(env(tmp_path))
    backup(first, "p")
    audit_file = next((tmp_path / "state").glob("audit-*.jsonl"))
    audit_file.write_text("not json\n" + audit_file.read_text())
    with pytest.raises(WebActionError) as err:
        make_backend(env(tmp_path)).cleanup.session("p")
    assert err.value.status == 503


# ── 4. content 복원 검사 ──
@pytest.mark.parametrize("settings", [{**ENGINE, "SERVER_GUARD_WEB_RESTORE_CHECK": "content"},
                                      {**ENGINE, "SERVER_GUARD_WEB_RESTORE_CHECK": "Content", "SERVER_GUARD_WEB_STATE_DIR": "state"},
                                      {"SERVER_GUARD_WEB_BACKEND": "mock", "SERVER_GUARD_WEB_RESTORE_CHECK": "content"}])
def test_the_content_check_needs_a_state_folder_a_known_name_and_the_engine(tmp_path, monkeypatch, settings):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(WebBackendConfigError):
        make_backend(settings)


def test_with_the_content_check_a_delete_follows_an_isolated_restore(tmp_path):
    ports = Ports()
    backend = make_backend(env(tmp_path, check="content"), restore_port_factory=ports)
    backup(backend, "p")
    session = backend.cleanup.session("p")
    assert type(session.pipeline.verifier) is ContentBackupVerifier
    assert session.backup == "done" and ports.creations()
    targets = set(volumes(session))
    approve(backend, "p")
    assert targets and targets <= executed(session)
    ledger = (tmp_path / "state" / "web_content_ledger.json").read_text()
    assert "CreateVolume" in ledger and "RunInstances" in ledger


def test_two_plans_do_not_share_the_per_check_limit(tmp_path):
    backend = make_backend(env(tmp_path, check="content"), restore_port_factory=Ports())
    backup(backend, "a")
    backup(backend, "b")
    assert backend.cleanup.session("a").backup == "done"
    assert backend.cleanup.session("b").backup == "done"


def test_a_new_mock_world_after_a_restart_can_be_checked_again(tmp_path):
    """모의 자원 ID는 재시작하면 같은 번호에서 다시 시작한다 — 지난 실행의 검사별 상한이 새 세계의 검사를 막으면 안 된다."""
    for _ in range(3):
        backend = make_backend(env(tmp_path, check="content"), restore_port_factory=Ports())
        backup(backend, "p")
        assert backend.cleanup.session("p").backup == "done"
    assert (tmp_path / "state" / "web_content_ledger.json").read_text().count('"CreateVolume"') == 3      # 하루 상한은 계속 함께 센다


def test_changed_backup_evidence_holds_the_delete(tmp_path):
    backend = make_backend(env(tmp_path, check="content"), restore_port_factory=Ports())
    backup(backend, "p")
    session = backend.cleanup.session("p")
    targets = set(volumes(session))
    for vid in targets:
        changed = [r for r in session.cloud._inner._resources.values() if getattr(r, "volume_id", None) == vid and hasattr(r, "reference")]
        assert changed                                               # 조회는 사본을 주므로 모의 클라우드의 원본을 바꾼다
        for snap in changed:
            snap.reference = {**snap.reference, "checksum": "0" * 64}
    approve(backend, "p")
    assert targets and not (targets & executed(session))
    for vid in targets:
        assert session.cloud.get(vid) is not None


def test_a_failed_restore_never_reaches_approval(tmp_path):
    backend = make_backend(env(tmp_path, check="content"), restore_port_factory=Ports(raw_result="files=1;bytes=1;checksum=" + "0" * 64))
    backup(backend, "p")
    assert backend.cleanup.session("p").backup == "failed"


class Killed(BaseException):
    """프로세스가 죽은 것을 흉내 낸다(정리 코드도 돌지 않는다)."""


def test_a_restore_cut_off_by_a_restart_is_not_created_again(tmp_path):
    ports = Ports(crash_after_launch=Killed)
    backend = make_backend(env(tmp_path, check="content"), restore_port_factory=ports)
    with pytest.raises(Killed):
        backup(backend, "p")
    assert len(ports.creations()) == 1

    after = Ports()
    restarted = make_backend(env(tmp_path, check="content"), restore_port_factory=after)
    refused(restarted, "남아 있어요")                          # 백업 호출 의도와 검사 의도가 둘 다 열려 있다
    assert after.creations() == []
    content = DurableIntentLog(tmp_path / "state" / "web_content_intents.json")
    assert [e["action"] for e in content.pending()] == ["content_check"]


def test_a_check_interrupted_before_anything_was_created_is_closed_at_start(tmp_path):
    make_backend(env(tmp_path, check="content"), restore_port_factory=Ports())
    content = DurableIntentLog(tmp_path / "state" / "web_content_intents.json")
    content.record("cc-never-started", "content_check", "snap-0001", track_creation=True)
    ports = Ports()
    make_backend(env(tmp_path, check="content"), restore_port_factory=ports)
    assert content.pending() == []
    assert ports.creations() == []


def test_open_content_intents_block_even_when_the_check_is_turned_off_afterwards(tmp_path):
    make_backend(env(tmp_path, check="content"), restore_port_factory=Ports())
    content = DurableIntentLog(tmp_path / "state" / "web_content_intents.json")
    content.record("cc-open", "content_check", "snap-0001")
    refused(make_backend(env(tmp_path)), "복원 검사")


# ── 백업이 오래된 뒤의 승인 ──
@pytest.mark.parametrize("check", ["", "content"])
def test_an_approval_after_the_backup_went_stale_holds_until_a_new_backup_and_a_new_approval(tmp_path, check):
    """승인한 뒤에 백업을 바꾸지 않는다. 검토를 다시 열어 백업을 새로 만들고 다시 승인해야 지운다."""
    backend = make_backend(env(tmp_path, check=check), restore_port_factory=Ports())
    session = backup(backend)
    (vid,) = [it.resource_id for it in backend.cleanup.deletes(session) if it.kind == "volume"]
    old = {s.id for s in session.cloud.list_snapshots(vid)}
    session.pipeline.clock.advance(timedelta(hours=25))
    approve(backend, "p")
    backend.cleanup.submit("p", "approve", True, "retry")
    assert session.results[vid].outcome == "HELD", session.results
    assert {s.id for s in session.cloud.list_snapshots(vid)} == old
    backend.cleanup.submit("p", "resume", True, "initial")
    assert backup(backend).backup == "done"
    approve(backend, "p")
    assert vid in executed(session), session.results
    assert len({s.id for s in session.cloud.list_snapshots(vid)} - old) == 1
