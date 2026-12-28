"""D-123 ⑩ ㉢ — 원장(감사 기록) 쓰기가 실패하면 클라우드 변경 호출이 0회다(D-123 ④ 「실행 전 기록은 쓰기 성공을 확인한 뒤에만 클라우드를 부른다」).

지금 원장 자리에는 `AuditLog`(실제 실행은 즉시 저장하는 `FileAuditLog`)가 있고, 저장하지 못하면 예외를 올린다. 앞으로 원장이 Object Storage로 바뀌어도
`append`가 「저장을 확인하지 못하면 예외」라는 같은 약속을 지키는 한 이 시험이 그대로 계약이 된다. 서버형 DB로 옮기는 PR(D-131 ①)도 이 시험을 통과해야 한다.

모델: 원장이 어느 순간부터 쓰이지 않는다(그 뒤의 쓰기는 모두 실패한다). 흐름마다 실패가 시작되는 지점 k를 **처음부터 끝까지 전부** 바꿔 가며 돌리고 세 가지를 본다.
  (A) 실패한 쓰기 뒤에는 변경 호출이 한 번도 없다 — 예외를 삼키고 다음 자원으로 넘어가는 경로가 없다.
  (B) 원장이 처음부터 쓰이지 않으면 변경 호출이 0회다 — 기록보다 호출이 먼저인 경로가 없다.
  (C) 실패가 없는 실행에서, 모든 변경 호출 바로 전의 「그 대상에 대한 마지막 기록」은 호출 전 기록(승인 발급·허용 판정·의도)이다 —
      호출 뒤에 프로세스가 죽어도 원장에는 무엇을 부르려 했는지가 남는다(D-123 ④가 막으려는 「실행은 됐는데 실행 전 기록이 없는」 틈).

변경 호출은 `CloudPort`에서 상태를 바꾸는 메서드 전부다(아래 `CHANGES`). 읽기 호출은 세지 않는다.
**SQLite·메모리 기록만으로 통과한 이 시험은 D-123 ⑩의 완료 조건을 채우지 않는다** — 실제 원장(Object Storage)에서의 확인은 OCI 승인 뒤의 일이다(DEC-006).
MCP 판 흐름은 `tests/test_ledger_write_failure_mcp.py`(mcp가 있는 환경에서만 돈다). LangGraph 판은 감사 기록을 체크포인트 상태 안에 두고
(`graph.py`의 `hydrate`·`dehydrate`) 따로 쓰는 원장이 없어 다루지 않는다 — 백업·중지·삭제는 이 파일이 시험하는 파이프라인 도우미와 실행기를 그대로 쓴다.
배포 되돌리기(aws-start의 `teardown`)는 원장에 기록을 남기지 않는 경로라 이 시험의 대상이 아니다(후속 결정 ⬜).
"""
from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

import pytest

import server_guard
from server_guard.backup import BackupVerifier
from server_guard.demo import build_world, script_for
from server_guard.gate import Approval
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.port import METHODS
from server_guard.provision import ProvisionPolicy, ProvisionRequest, build_plan, execute_provision, plan_digest

from conftest import World
from ledger_harness import CHANGES, LedgerDown, Run, Trace, Traced, attempt, is_pre_record, sweep, weaker_calls


def test_the_change_list_is_every_state_changing_cloud_method():
    """새 변경 메서드가 생기면 이 목록부터 늘린다 — 목록 밖의 메서드는 아래 시험이 세지 않는다."""
    reads = {"list_inventory", "get", "lookup_events", "list_snapshots", "restore_check_status", "list_db_snapshots",
             "db_restore_check_status", "oldest_log_event", "snapshot_lock"}
    assert set(CHANGES) | reads == set(METHODS) and not set(CHANGES) & reads


# ---------------------------------------------------------------- 시험 도구
def _newer_snapshot_on_restore_intent(audit: LedgerDown, fake: Any) -> None:
    """복원 검사 의도가 저장된 **직후** 같은 볼륨에 더 새 완료 스냅샷이 생긴다(다른 실행·사람이 뜬 백업) — 기록한 대상과 호출 대상이 갈라질 수 있는 순간."""
    def hook(event: str, kw: dict[str, Any]) -> None:
        if event == "intent" and kw.get("code") == "backup_restore_check":
            vol = fake._resources[kw["resource_id"]].volume_id
            fake.clock.advance(timedelta(seconds=1))
            fake.seed_snapshot(vol, age=timedelta(0), tags={"env": "test"})
    audit.after_record = hook


# ---------------------------------------------------------------- 흐름(제품 실행 경로)
def pipeline_cleanup(k: int | None, once: bool = False, race: bool = False) -> Run:
    """정리 파이프라인 한 바퀴: 승인 중지·무응답 사전 동의 중지·삭제·응답 유실 삭제·백업과 복원 검사 뒤 삭제·복원 실패(`demo` 세계).
    멈추면 같은 파이프라인으로 한 번 더 돌린다(`attempt`)."""
    clock, fake, cloud, names = build_world()
    ids = {v[0]: key for key, v in names.items() if key != "_ids"}
    cloud.inject("delete", "drop_response", resource_id=ids["⑧"])
    trace = Trace()
    audit = LedgerDown(clock.now, trace, once)
    if race:
        _newer_snapshot_on_restore_intent(audit, fake)
    tc = Traced(cloud, trace)
    pl = Pipeline(cloud=tc, clock=clock, channel=ScriptedChannel(clock, script_for(names)), audit=audit,
                  verifier=BackupVerifier(tc, clock.now), auto_stop_on_timeout=True)
    audit.arm(k)
    attempt(pl.run)
    return Run(trace, audit)


class _Fixed:
    def __init__(self, items: list[Item]) -> None:
        self.items = items

    def propose(self, *_a: Any, **_k: Any) -> list[Item]:
        return list(self.items)


def _one_server_pipeline(w: World, trace: Trace, iid: str, audit: LedgerDown) -> Pipeline:
    tc = Traced(w.cloud, trace)
    return Pipeline(cloud=tc, clock=w.clock, channel=ScriptedChannel(w.clock, {iid: (1, "approve", "owner")}), audit=audit,
                    verifier=BackupVerifier(tc, w.clock.now),
                    proposer=_Fixed([Item(iid, "instance", "cleanup", "stop", "idle", (("state", "running"),))]))


def pipeline_restart(k: int | None, once: bool = False) -> Run:
    """되돌리기: 이 기록이 멈춘 서버를 승인 뒤 다시 시작한다(실패는 시작 단계에만 건다)."""
    w = World()
    iid = w.fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    trace = Trace()
    audit = LedgerDown(w.clock.now, trace, once)
    pl = _one_server_pipeline(w, trace, iid, audit)
    pl.run()
    audit.arm(k)
    attempt(lambda: pl.run_start(iid))
    return Run(trace, audit)


def pipeline_retention(k: int | None, once: bool = False) -> Run:
    """로그 그룹 보존 기간 설정(되돌릴 수 없음)."""
    w = World()
    group = "/aws/lambda/ledger-failure-fn"                 # 함수가 남긴 로그 그룹(보존 기간 설정 대상의 조건, `test_ops_retention.py`와 같은 모양)
    w.fake.add_log_group(group, tags={"env": "test"})
    trace = Trace()
    audit = LedgerDown(w.clock.now, trace, once)
    tc = Traced(w.cloud, trace)
    pl = Pipeline(cloud=tc, clock=w.clock, channel=ScriptedChannel(w.clock, {group: (0, "approve", "owner")}), audit=audit,
                  verifier=BackupVerifier(tc, w.clock.now), intents=w.intents)
    audit.arm(k)
    attempt(lambda: pl.run_retention(group))
    return Run(trace, audit)


def provision(k: int | None, once: bool = False) -> Run:
    """승인된 배포 계획의 자원 생성(여러 자원)."""
    w = World()
    plan = build_plan(ProvisionRequest("web_app_server", "ledger-app", owner="a-ssi", purpose="원장 실패 시험", ttl_days=7), w.clock.now())
    approval = Approval(request_id=f"req-{plan.plan_id}", resource_id=plan.plan_id, action="provision", approver="owner",
                        issued_at=w.clock.now(), expires_at=w.clock.now() + timedelta(hours=1), policy_version=w.policy_version,
                        plan_digest=plan_digest(plan))
    trace = Trace()
    audit = LedgerDown(w.clock.now, trace, once)
    audit.arm(k)
    attempt(lambda: execute_provision(cloud=Traced(w.cloud, trace), ledger=w.ledger, audit=audit, approval=approval, plan=plan,
                                   now=w.clock.now(), policy_version=w.policy_version, approvers=w.approvers, policy=ProvisionPolicy()))
    return Run(trace, audit)


def _web_cleanup_backend(trace: Trace, audit: LedgerDown, race: bool = False):
    wb = pytest.importorskip("server_guard.web_backend")

    def world_for(pid: str):
        cloud, clock = wb.engine_world(pid)
        audit.now = clock.now
        if race:
            _newer_snapshot_on_restore_intent(audit, cloud._inner)       # engine_world: PolicyEnforcedCloud(FakeCloud)
        return Traced(cloud, trace), clock
    return wb, wb.CleanupBackend(world_for, audit=audit)


def web_cleanup(k: int | None, once: bool = False, race: bool = False) -> Run:
    """웹 정리(engine 모드): 백업·복원 검사 → 확인 체크와 승인 → 파이프라인 삭제. 멈추면 화면에서 다시 누르듯 한 번 더 한다."""
    from server_guard.clock import SimClock
    trace = Trace()
    audit = LedgerDown(SimClock().now, trace, once)
    wb, cb = _web_cleanup_backend(trace, audit, race)
    audit.arm(k)

    def backup() -> None:
        s = cb.session("ledger-web")
        cb.backup("ledger-web")
        if s.error == "OSError":                    # 화면이 멈추지 않게 작업 스레드가 예외 종류만 남긴다(`_run`) — 원장 실패면 승인으로 가지 않는다
            raise OSError("ledger unavailable")
    errors = (OSError, wb.WebActionError)            # 웹 계층은 원장 실패를 503 등으로 바꿔 알린다
    attempt(backup, errors)
    attempt(lambda: cb.submit("ledger-web", "approve", True, "initial"), errors)
    return Run(trace, audit)


def web_ops_stop_and_restart(k: int | None, once: bool = False) -> Run:
    """운영 화면 조치(engine 모드): 서버 하나 중지 → 그 서버 다시 시작."""
    from server_guard.clock import SimClock
    trace = Trace()
    audit = LedgerDown(SimClock().now, trace, once)
    wb, cb = _web_cleanup_backend(trace, audit)
    s = cb.session("ledger-ops")
    rid = next(it.resource_id for it in cb.ops_stop_targets(s))
    audit.arm(k)
    errors = (OSError, wb.WebActionError)
    attempt(lambda: cb.ops_stop("ledger-ops", rid), errors)
    attempt(lambda: cb.ops_start("ledger-ops", rid), errors)
    return Run(trace, audit)


def pipeline_cleanup_racing_snapshot(k: int | None, once: bool = False) -> Run:
    """`pipeline_cleanup`에서 복원 검사 의도를 기록한 직후 더 새 스냅샷이 생긴다."""
    return pipeline_cleanup(k, once, race=True)


def web_cleanup_racing_snapshot(k: int | None, once: bool = False) -> Run:
    """`web_cleanup`에서 복원 검사 의도를 기록한 직후 더 새 스냅샷이 생긴다."""
    return web_cleanup(k, once, race=True)


SCENARIOS = [pipeline_cleanup, pipeline_restart, pipeline_retention, provision, web_cleanup, web_ops_stop_and_restart,
             pipeline_cleanup_racing_snapshot, web_cleanup_racing_snapshot]

# 변경 메서드 가운데 제품 실행 경로가 부르지 않는 것 — 감싸기(`wrappers.py`)·실제 어댑터(`boto3_*.py`)만 넘겨 부르고,
# RDS 백업은 게이트가 상태만 읽는다(`DbBackupVerifier.request`를 부르는 곳이 없다). 백업 잠금은 `backup_lock.ensure_locked`를 부르는 곳이 아직 없다.
NO_PRODUCT_CALLER = frozenset({"set_tag", "create_db_snapshot", "start_db_restore_check", "lock_snapshot"})
_PASS_THROUGH = re.compile(r"^(wrappers|backup|backup_lock|boto3_\w+)\.py$")


def test_the_scenarios_call_every_change_method_that_a_product_path_calls():
    """위 시나리오가 실제로 부르는 변경 메서드 = 변경 메서드 전체 − 제품 경로가 부르지 않는 것. 제품 코드가 그중 하나를 부르기 시작하면
    아래 두 번째 단언이 실패한다 — 그때 그 경로의 시나리오를 더하고 `NO_PRODUCT_CALLER`에서 뺀다(#404 자동 리뷰 2차 선택 개선)."""
    called = {m for sc in SCENARIOS for m, _ in sc(None).trace.calls()}
    assert called == set(CHANGES) - NO_PRODUCT_CALLER, sorted(called)
    calls_one = re.compile(r"\.(" + "|".join(sorted(NO_PRODUCT_CALLER)) + r")\(|\b(DbBackupVerifier|ensure_locked)\(")
    src = Path(server_guard.__file__).parent
    callers = sorted(p.name for p in src.glob("*.py") if not _PASS_THROUGH.match(p.name) and calls_one.search(p.read_text(encoding="utf-8")))
    assert callers == [], callers


# ---------------------------------------------------------------- 시험
@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__)
def test_no_cloud_change_follows_a_failed_ledger_write(scenario):
    """(A) 원장 쓰기가 한 번 실패하면 그 흐름은 더 이상 클라우드를 바꾸지 않는다 — 모든 실패 지점에서."""
    _, runs = sweep(scenario)
    bad = []
    for k, r in runs:
        rows = r.trace.rows
        first = next((i for i, row in enumerate(rows) if row[0] == "fail"), None)
        if first is not None and r.trace.calls(first + 1):
            bad.append((k, rows[first][1], rows[first][2], r.trace.calls(first + 1)))
    assert bad == [], bad


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__)
def test_a_ledger_that_is_down_from_the_start_means_zero_cloud_changes(scenario):
    """(B) 원장이 처음부터 쓰이지 않으면 클라우드 변경 호출이 0회다(D-123 ⑩ ㉢의 문장 그대로)."""
    _, runs = sweep(scenario)
    k, r = runs[0]
    assert k == 1 and r.trace.calls(r.trace.armed_at) == []


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__)
def test_every_cloud_change_is_preceded_by_its_own_saved_pre_execution_record(scenario):
    """(C) 실패 없는 실행에서, 변경 호출마다 그 대상에 대한 마지막 원장 기록이 호출 전 기록이다.
    호출 뒤에 멈춰도 원장에서 「무엇을 부르려 했는가」를 읽을 수 있어야 복구가 중복 없이 마무리한다(D-123 ④)."""
    clean, _ = sweep(scenario)
    rows = clean.trace.rows
    bad = []
    for i, (kind, method, target, _) in enumerate(rows):
        if kind != "call":
            continue
        last = next((row for row in reversed(rows[:i]) if row[0] == "rec" and row[2] == target), None)
        if not is_pre_record(last):
            bad.append((method, target, last[1:3] if last else None))
    assert bad == [], bad


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__)
def test_a_ledger_write_that_fails_once_never_lets_a_later_retry_skip_a_pre_record(scenario):
    """(D) 원장 쓰기가 **한 번만** 실패하고 회복된 뒤 다시 시도해도, 어떤 변경 호출도 정상 실행보다 적은 호출 전 기록으로 나가지 않는다.
    기록은 실패했는데 승인·선점 같은 상태만 바뀌어 남는 경로를 잡는다(#404 자동 리뷰 ①)."""
    clean, runs = sweep(scenario, once=True)
    bad = [(k, b) for k, r in runs if (b := weaker_calls(clean, r))]
    assert bad == [], bad


def test_backup_pre_records_use_the_same_codes_on_the_pipeline_and_web_paths():
    """백업 호출 전 기록의 코드가 두 경로에서 같다 — 원장을 읽는 복구·화면이 한 이름으로 찾는다."""
    from server_guard.executor import BACKUP_RESTORE_CHECK_CODE, BACKUP_SNAPSHOT_CODE

    def intent_codes(run: Run) -> set[str]:
        return {row[3]["code"] for row in run.trace.rows if row[0] == "rec" and row[1] == "intent" and row[3]["code"].startswith("backup_")}
    want = {BACKUP_SNAPSHOT_CODE, BACKUP_RESTORE_CHECK_CODE}
    assert intent_codes(pipeline_cleanup(None)) == want
    assert intent_codes(web_cleanup(None)) == want
