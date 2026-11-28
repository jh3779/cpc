"""#64 후속: **강제 종료 뒤 재실행**이 이전 실행을 이어받는지(리뷰 지적 — 실행마다 새 의도 기록 파일을 열어 죽은 실행의 자원을 다음 실행이 보지 못하고 새 서버를 만들 수 있었다).

고정하는 것: ① 이전 실행의 기록(공유 파일 + 이전 방식의 실행별 파일)을 새 계획 전에 모두 열어 클라우드와 대조한다 ② 자원이 남아 있거나 생성 여부를 확정하지 못했으면 **막는다** ③ 기록이 깨졌거나
클라우드를 읽지 못하면 정상으로 보지 않는다 ④ 복구 결과는 감사 기록에 남는다 ⑤ 깨끗이 끝난 이전 실행은 막지 않는다."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard import l2_start_check as mod
from server_guard.audit import FileAuditLog
from server_guard.port import CloudUnavailable
from server_guard.provision import DESIGN_KINDS, FileIntentLog, IntentLogCorrupt, ProvisionPolicy
from test_l2_start_check import Clock, FakeSsm, cloud, prepared   # noqa: F401  (cloud: moto 시험 환경)
from test_provision import moto_world  # noqa: F401


def _run(cloud, tmp_path, *, keep: bool, name: str = None, run_id: str = "aaaa1111"):
    """이전 실행 하나를 공유 의도 기록(파일)과 감사 기록(파일)으로 돌린다."""
    now = datetime.now(timezone.utc)
    dep, approval, _ = prepared(now, run_id=run_id)
    audit = FileAuditLog(tmp_path / "audit.jsonl", lambda: now)
    intents = FileIntentLog(tmp_path / (name or f"{mod.INTENTS_STEM}.json"))
    clock = Clock()
    mod.run_check(cloud=cloud, ssm=FakeSsm(), deployment=dep, approval=approval, audit=audit, intents=intents, now=now, policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS),
                  sleep=clock.sleep, monotonic=clock.monotonic, note=lambda m: None, poll=5.0, keep=keep)
    return dep.plan.plan_id, audit


def _inspect(cloud, tmp_path, audit=None, **kw):
    now = datetime.now(timezone.utc)
    audit = audit or FileAuditLog(tmp_path / "audit.jsonl", lambda: now)
    return mod.inspect_previous_runs(cloud, tmp_path, audit=audit, now=now, sleep=lambda s: None, **kw)


def _rewrite(path, plan_id, fn):
    data = json.loads(path.read_text(encoding="utf-8"))
    for e in data:
        if e["plan_id"] == plan_id:
            fn(e)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_previous_run_that_ended_cleanly_does_not_block(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=False)
    runs = _inspect(cloud, tmp_path)
    assert [r.plan_id for r in runs] == [plan_id] and not runs[0].blocking and runs[0].leftovers == []


def test_a_previous_run_that_left_its_resources_blocks_the_next_one_and_names_them(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=True)
    runs = _inspect(cloud, tmp_path)
    assert len(runs) == 1 and runs[0].blocking
    assert any(i.startswith("i-") for i in runs[0].leftovers)
    msg = mod.previous_runs_message(runs)
    assert plan_id in msg and "--cleanup-previous" in msg


def test_a_run_killed_after_creating_the_server_is_recovered_not_forgotten_and_still_blocks(cloud, tmp_path):
    """프로세스 사망을 흉내 낸다: 서버는 만들어져 있고 기록은 '끝나지 않은' 상태다. 다음 실행은 새 서버를 만들기 전에 이것을 확정하고, 남은 자원 때문에 막는다."""
    plan_id, audit = _run(cloud, tmp_path, keep=True)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"

    def die(e):
        e["phase"] = "begin" if e["index"] == -1 else ("created" if e.get("resource_id") else e["phase"])
    _rewrite(log_path, plan_id, die)
    assert FileIntentLog(log_path).unresolved() == [plan_id]                            # 사망 직후: 확정하지 못한 배포가 있다
    runs = _inspect(cloud, tmp_path, audit)
    assert runs[0].status in ("CREATED", "DEVIATION") and runs[0].blocking and runs[0].leftovers
    assert FileIntentLog(log_path).unresolved() == []                                   # 복구가 확정했다(새로 만들지 않았다)
    assert any(e["event"] == "resumed" for e in audit.entries)                          # 복구 결과가 감사 기록에 있다


def test_a_run_whose_creation_cannot_be_confirmed_blocks_until_a_person_confirms(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=False)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"

    def lost(e):
        e["phase"] = "begin" if e["index"] == -1 else "intent"
        e.pop("resource_id", None)
    _rewrite(log_path, plan_id, lost)
    runs = _inspect(cloud, tmp_path)
    assert runs[0].status == "UNKNOWN" and runs[0].blocking
    assert "confirm_not_created" in mod.previous_runs_message(runs)


def test_the_per_run_files_of_the_old_layout_are_also_inspected(cloud, tmp_path):
    plan_id, _ = _run(cloud, tmp_path, keep=True, name=f"{mod.INTENTS_STEM}_deadbeef.json")
    paths = mod.intent_log_paths(tmp_path)
    assert [p.name for p in paths] == [f"{mod.INTENTS_STEM}_deadbeef.json"]
    runs = _inspect(cloud, tmp_path)
    assert runs[0].plan_id == plan_id and runs[0].blocking


def test_an_unreadable_record_stops_instead_of_starting_fresh(cloud, tmp_path):
    (tmp_path / f"{mod.INTENTS_STEM}.json").write_text("not json", encoding="utf-8")
    with pytest.raises(IntentLogCorrupt):
        _inspect(cloud, tmp_path)


def test_when_the_cloud_cannot_be_read_the_leftovers_are_unknown_and_block(cloud, tmp_path, monkeypatch):
    _run(cloud, tmp_path, keep=False)

    def boom(kinds=None):
        raise CloudUnavailable("x")
    monkeypatch.setattr(cloud, "list_inventory", boom)
    notes: list[str] = []
    runs = _inspect(cloud, tmp_path, note=notes.append)
    assert runs[0].leftovers == [mod.UNKNOWN_LEFT_OVER] and runs[0].blocking and notes


def test_without_any_record_there_is_nothing_to_block(cloud, tmp_path):
    assert _inspect(cloud, tmp_path) == []


def test_the_second_run_sharing_the_record_is_held_while_the_first_is_unresolved(cloud, tmp_path):
    """공유 기록의 두 번째 안전망: 검사를 건너뛰어도 `claim`이 확정하지 못한 이전 배포를 보고 새 배포를 보류한다."""
    plan_id, _ = _run(cloud, tmp_path, keep=True)
    log_path = tmp_path / f"{mod.INTENTS_STEM}.json"
    _rewrite(log_path, plan_id, lambda e: e.update(phase="begin") if e["index"] == -1 else None)
    other = FileIntentLog(log_path)
    assert other.claim("another-plan", 1) == "unresolved_deployment"


# ---- main: 이전 실행이 남아 있으면 새 서버를 만들지 않고, 정리 모드는 이전 자원만 지운다 ----
class _Aws:
    region = "ap-southeast-2"

    def __init__(self):
        self.session = self

    def require_valid(self):
        pass

    def client(self, name):
        class Sts:
            def get_caller_identity(self):
                return {"Arn": "arn:aws:sts::123456789012:assumed-role/sg-start-test/s"}
        return Sts()


def _wire_main(monkeypatch, cloud, tmp_path):
    calls: list[dict] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(mod.ENV_START_BOUNDARY, "arn:aws:iam::123456789012:policy/sg-start-boundary")
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: calls.append(k) or _Aws())
    monkeypatch.setattr(mod, "Boto3Cloud", lambda *a, **k: cloud)
    monkeypatch.setattr(mod, "preflight", lambda c: None)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    (tmp_path / "results").mkdir()
    return calls


def test_main_refuses_to_create_a_new_server_while_the_previous_run_left_one(cloud, tmp_path, monkeypatch, capsys):
    calls = _wire_main(monkeypatch, cloud, tmp_path)
    _run(cloud, tmp_path / "results", keep=True)
    before = {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))}
    assert mod.main(["--approve"]) == 2
    assert {r.id for r in cloud.list_inventory(list(mod.RUN_KINDS))} == before          # 아무것도 새로 만들지 않았다
    assert "새 서버를 만들지 않았다" in capsys.readouterr().out
    assert len(calls) == 1 and calls[0]["session_tags"]["provision-id"].startswith("plan-start-check-")      # 이번 계획 ID로 세션 태그를 붙여 역할을 맡는다(이전 계획의 ID가 아니다)


def test_cleanup_previous_removes_only_the_previous_runs_resources_and_creates_nothing(cloud, tmp_path, monkeypatch):
    calls = _wire_main(monkeypatch, cloud, tmp_path)
    plan_id, _ = _run(cloud, tmp_path / "results", keep=True)
    assert mod.main(["--approve", "--cleanup-previous"]) == 0
    assert [c["session_tags"]["provision-id"] for c in calls][1:] == [plan_id]                       # 정리는 **이전 계획의 ID로** 다시 맡은 세션으로 한다(정책 v03은 같은 ID의 자원만 지우게 한다)
    assert [r.id for r in cloud.list_inventory(list(mod.RUN_KINDS)) if r.tags.get("provision-id") == plan_id] == []
    runs = _inspect(cloud, tmp_path / "results")
    assert not any(r.blocking for r in runs)


def test_declining_or_dry_run_writes_no_files(cloud, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(mod.ENV_START_BOUNDARY, "arn:aws:iam::123456789012:policy/sg-start-boundary")
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    monkeypatch.setattr(mod, "create_session", lambda *a, **k: pytest.fail("거절하면 세션을 만들지 않는다"))
    assert mod.main([]) == 1 and mod.main(["--dry-run"]) == 0
    assert list(tmp_path.iterdir()) == []
