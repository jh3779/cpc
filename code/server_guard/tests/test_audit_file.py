"""영속 감사 기록(`FileAuditLog`) 시험 — 자동 리뷰 #53 15차: 메모리 감사는 프로세스가 죽으면 쓰기 전 기록까지 사라진다.

확인하는 것: `append`가 돌아오기 전에 디스크에 있다(새 객체로 다시 열면 보인다 — 새 프로세스를 흉내 낸다), 체인이 이어진다, 두 객체가 번갈아 써도 번호·해시가 이어진다,
쓰다 죽어 마지막 줄이 반쯤 남아도 다음 기록이 이어 쓰고 중간 줄이 깨지면 멈춘다, 저장 실패는 메모리에도 남기지 않는다, 비밀값은 파일에도 가려진다,
그리고 **확정 직후 죽은 실행의 불일치를 다음 실행이 `audit_incomplete`로 찾는다**(리뷰어가 요구한 시험)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import pytest

from conftest import World
from server_guard.audit import AuditLog, AuditLogCorrupt, FileAuditLog
from server_guard.provision import audit_incomplete

NOW = lambda: datetime(2026, 11, 27, 9, 0)   # noqa: E731


def test_an_appended_record_is_on_disk_when_append_returns_and_a_new_object_sees_it(tmp_path):
    path = tmp_path / "audit.jsonl"
    a = FileAuditLog(path, NOW)
    a.append("proposed", resource_id="p1", code="x")
    raw = path.read_text(encoding="utf-8")
    assert raw.endswith("\n") and json.loads(raw.strip())["resource_id"] == "p1"                  # 돌아온 시점에 파일에 있다
    b = FileAuditLog(path, NOW)                                                                   # 새 프로세스를 흉내 낸 객체
    assert [e["resource_id"] for e in b.entries] == ["p1"] and b.verify() == []


def test_the_chain_continues_across_objects_and_interleaved_writers(tmp_path):
    path = tmp_path / "audit.jsonl"
    a, b = FileAuditLog(path, NOW), FileAuditLog(path, NOW)
    a.append("proposed", resource_id="a1")
    b.append("proposed", resource_id="b1")                                                         # 다른 객체가 쓴 것 위에 잇는다
    a.append("proposed", resource_id="a2")
    c = FileAuditLog(path, NOW)
    assert [e["seq"] for e in c.entries] == [1, 2, 3] and [e["resource_id"] for e in c.entries] == ["a1", "b1", "a2"] and c.verify() == []


def test_a_half_written_last_line_is_ignored_and_the_next_record_continues_after_it(tmp_path):
    path = tmp_path / "audit.jsonl"
    a = FileAuditLog(path, NOW)
    a.append("proposed", resource_id="p1")
    with open(path, "ab") as fh:
        fh.write(b'{"seq": 2, "ts": "x", "event": "proposed", "reso')                             # 쓰다 죽음
    b = FileAuditLog(path, NOW)
    assert [e["seq"] for e in b.entries] == [1]                                                    # 완성되지 못한 기록은 기록이 아니다
    b.append("proposed", resource_id="p2")
    c = FileAuditLog(path, NOW)
    assert [(e["seq"], e["resource_id"]) for e in c.entries] == [(1, "p1"), (2, "p2")] and c.verify() == []
    assert path.read_text(encoding="utf-8").count("\n") == 2                                       # 반쯤 남은 조각이 이어 붙지 않았다


def test_a_damaged_middle_line_or_a_broken_chain_stops_instead_of_starting_over(tmp_path):
    path = tmp_path / "audit.jsonl"
    a = FileAuditLog(path, NOW)
    a.append("proposed", resource_id="p1")
    a.append("proposed", resource_id="p2")
    lines = path.read_text(encoding="utf-8").split("\n")
    bad = path.with_name("bad1.jsonl")
    bad.write_text("not json\n" + "\n".join(lines[1:]), encoding="utf-8")
    with pytest.raises(AuditLogCorrupt):
        FileAuditLog(bad, NOW)
    tampered = path.with_name("bad2.jsonl")
    entry = json.loads(lines[0])
    entry["resource_id"] = "forged"
    tampered.write_text(json.dumps(entry) + "\n" + lines[1] + "\n", encoding="utf-8")
    with pytest.raises(AuditLogCorrupt):
        FileAuditLog(tampered, NOW)


def test_a_failed_write_leaves_neither_memory_nor_file_changed(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    a = FileAuditLog(path, NOW)
    a.append("proposed", resource_id="p1")
    before = path.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("디스크 오류")))
    with pytest.raises(OSError):
        a.append("proposed", resource_id="p2")
    monkeypatch.undo()
    assert [e["resource_id"] for e in a.entries] == ["p1"]                                         # 저장하지 못한 기록은 메모리에도 없다
    assert FileAuditLog(path, NOW).verify() == [] and [e["resource_id"] for e in FileAuditLog(path, NOW).entries] == ["p1"]
    assert path.read_bytes().startswith(before)                                                    # 이미 저장된 것은 그대로


def test_secrets_are_scrubbed_before_they_reach_the_file(tmp_path):
    path = tmp_path / "audit.jsonl"
    fake_key = "sk-" + "A" * 24                                                                      # 키 모양의 가짜 값(저장소의 비밀값 검사에 걸리지 않게 조립한다)
    FileAuditLog(path, NOW).append("proposed", resource_id="p1", details={"api_key": fake_key, "note": fake_key, "ok": 1})
    raw = path.read_text(encoding="utf-8")
    assert fake_key not in raw and "<redacted>" in raw and '"ok": 1' in raw


def test_an_unknown_event_is_refused_without_touching_the_file(tmp_path):
    path = tmp_path / "audit.jsonl"
    a = FileAuditLog(path, NOW)
    with pytest.raises(ValueError):
        a.append("not-an-event")
    assert not path.exists() or path.read_text(encoding="utf-8") == ""


def test_it_is_a_drop_in_replacement_for_the_memory_log(tmp_path):
    a = FileAuditLog(tmp_path / "audit.jsonl", NOW)
    assert isinstance(a, AuditLog) and a.for_request("none") == [] and a.to_lines() == []


# ---- 리뷰어가 요구한 시험: 확정 직후 죽은 실행의 불일치를 **다음 실행(새 객체)**이 찾는다 ----
class _DiesAfterStart(FileAuditLog):
    """시작(요청) 기록까지 저장한 뒤 다음 기록에서 프로세스가 죽는 것을 흉내 낸다."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.calls = 0

    def append(self, event, **kw):
        self.calls += 1
        if self.calls == 2:
            raise OSError("프로세스 종료")
        return super().append(event, **kw)


def test_a_confirmation_that_died_after_the_start_record_is_found_by_the_next_run(world: World, tmp_path):
    from server_guard.deployer import confirm_not_created
    from test_deployer import Crash, CrashingCloud, _file_log, _prepared, _run
    intents, audit_path = tmp_path / "intents.json", tmp_path / "audit.jsonl"
    dep, appr = _prepared(world)
    with pytest.raises(Crash):
        _run(world, dep, appr, CrashingCloud(world.cloud, at=1, mode="before"), _file_log(intents))
    with pytest.raises(OSError):
        confirm_not_created(_file_log(intents), plan_id=dep.plan.plan_id, confirmed_by="jh3779", audit=_DiesAfterStart(audit_path, world.clock.now))
    assert any(e["phase"] == "failed" for e in json.loads(intents.read_text(encoding="utf-8")) if e["plan_id"] == dep.plan.plan_id)      # 확정은 저장됐다
    next_run = FileAuditLog(audit_path, world.clock.now)                                           # 새 프로세스: 메모리 감사였다면 여기서 아무것도 없다
    assert [e["code"] for e in next_run.entries] == ["confirm_not_created:requested"] and audit_incomplete(next_run) == [dep.plan.plan_id]


def test_a_recovery_that_died_after_the_start_record_is_found_by_the_next_run(world: World, tmp_path):
    from server_guard.deployer import resume_deployment
    from test_deployer import _crashed_after_the_request_landed, _file_log
    intents, audit_path = tmp_path / "intents.json", tmp_path / "audit.jsonl"
    dep = _crashed_after_the_request_landed(world, intents)
    with pytest.raises(OSError):
        resume_deployment(dep.plan.plan_id, cloud=world.cloud, intents=_file_log(intents), audit=_DiesAfterStart(audit_path, world.clock.now),
                          now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None)
    assert audit_incomplete(FileAuditLog(audit_path, world.clock.now)) == [dep.plan.plan_id]


def test_a_completed_run_through_the_file_log_leaves_nothing_incomplete(world: World, tmp_path):
    from server_guard.deployer import recover_deployments
    from test_deployer import _crashed_after_the_request_landed, _file_log
    intents, audit_path = tmp_path / "intents.json", tmp_path / "audit.jsonl"
    dep = _crashed_after_the_request_landed(world, intents)
    recover_deployments(_file_log(intents), cloud=world.cloud, audit=FileAuditLog(audit_path, world.clock.now), now=world.clock.now() + timedelta(minutes=1), sleep=lambda s: None)
    reopened = FileAuditLog(audit_path, world.clock.now)
    assert [e["code"].split(":")[0] for e in reopened.entries][:1] == ["resume"] and audit_incomplete(reopened) == [] and reopened.verify() == []
