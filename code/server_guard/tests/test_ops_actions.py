"""운영 화면 조치(D-089) — 정리 검토로 이동(B)·서버 하나 중지(C1)·이 백엔드가 중지한 서버 다시 시작(C2)·로그 그룹 보존 기간 설정(C3, 되돌릴 수 없음).
실제 AWS를 부르지 않는다(engine = `FakeCloud`).

불변 조건
- 조회(`GET /api/ops/{plan}/actions`)는 읽기만 한다. 대상 목록은 서버가 정한다(중지: 이 계획의 정리 제안 중 중지 항목,
  다시 시작: 이 백엔드의 감사 기록이 마지막으로 중지한 서버, 보존 기간: 이 계획의 정리 제안 중 「함수를 지운 뒤 남은 로그 그룹」이면서 지금 보존 기간이 없는 것).
- 보존 기간 설정은 되돌릴 수 없다: 승인 → 실행기(쓰기 직전 재확인 → 요청 ID 선점 → 한 번 쓰기 → 다시 읽어 확인)를 거치고, 같은 요청 ID로 두 번 쓰지 않는다.
- 중지·다시 시작은 그 목록 밖의 ID(삭제 후보·범위 밖·없는 ID·남이 멈춘 서버·다른 계획에서 멈춘 서버)를 받지 않는다.
- 모든 조치는 확인 체크와 지금 이 서버의 모드·인스턴스가 있어야 한다. 모의(mock) 모드는 조치를 성공으로 답하지 않는다.
- 조치는 파이프라인(승인 → 재확인 → 실행기 → 감사)을 거치고, 거부·결과 불명은 코드와 함께 실패로 보인다.
- 운영 화면 조치는 정리 승인 상태를 바꾸지 않고, 뒤이은 정리 승인은 이미 중지한 서버를 다시 다루지 않는다."""
from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_backend as wb  # noqa: E402
from server_guard.audit import FileAuditLog  # noqa: E402
from server_guard.clock import SimClock  # noqa: E402
from server_guard.executor import RETENTION_ACTION, RETENTION_DAYS, RETENTION_SUMMARY, RetentionCode  # noqa: E402
from server_guard.ops_status import FLAG_KO as OPS_FLAG_KO  # noqa: E402
from server_guard.port import CloudUnavailable  # noqa: E402
from conftest import keep_extras  # noqa: E402

ORIGIN = {"origin": "http://localhost:5173"}
PID = "plan-ops-actions"
SRC = Path(__file__).resolve().parents[1] / "src" / "server_guard"


def client(monkeypatch, mode="engine"):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: mode} if mode != "mock" else {}))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def guard() -> dict[str, str]:
    return {"expected_mode": api.BACKEND.mode, "server_instance": api.BACKEND.instance}


def actions(c, pid=PID) -> dict:
    r = c.get(f"/api/ops/{pid}/actions")
    assert r.status_code == 200, r.text
    return r.json()


def act(c, verb, rid, pid=PID, **over):
    return c.post(f"/api/ops/{pid}/{verb}", json={"resource_id": rid, "checked": True, **guard(), **over}, headers=ORIGIN)


def session(pid=PID):
    return api.BACKEND.cleanup.session(pid)


def fake_of(pid=PID):
    return session(pid).cloud._inner                                      # engine_world: PolicyEnforcedCloud(FakeCloud)


def ids(rows) -> set[str]:
    return {r["id"] for r in rows}


def events_for(rid, pid=PID) -> list[tuple[str, str]]:
    return [(e["event"], e["code"]) for e in session(pid).pipeline.audit.entries if e["resource_id"] == rid]


def the_idle_server(c, pid=PID) -> str:
    stoppable = actions(c, pid)["stoppable"]
    assert len(stoppable) == 1, stoppable
    return stoppable[0]["id"]


def no_approval_was_issued(pid=PID) -> bool:
    return not [e for e in session(pid).pipeline.audit.entries if e["event"] == "approval_issued"]


# ---------------------------------------------------------------- B. 정리 검토로 이동
def test_the_actions_come_from_the_cleanup_proposals_of_the_same_plan(monkeypatch):
    c = client(monkeypatch)
    body = actions(c)
    s = session()
    assert body["mode"] == "engine"
    assert ids(body["cleanup_candidates"]) == {it.resource_id for it in s.items if it.label == "cleanup"}
    assert ids(body["stoppable"]) == {it.resource_id for it in s.items if it.label == "cleanup" and it.action == "stop"}
    assert body["stop_blocked_reason"] is None and body["restartable"] == [] and body["start_blocked_reason"] is None
    plan = c.get(f"/api/cleanup/{PID}").json()                            # 정리 화면 행에도 같은 ID가 실려 두 화면을 맞출 수 있다
    assert [r["id"] for r in plan["resources"]] == [it.resource_id for it in s.items]


def test_the_mock_cleanup_rows_stay_as_they_were_with_an_empty_id(monkeypatch):
    rows = client(monkeypatch, "mock").get(f"/api/cleanup/{PID}").json()["resources"]
    assert rows and all(r["id"] is None for r in rows)


def test_expiring_items_outside_the_cleanup_proposals_get_a_note(monkeypatch):
    assert wb.EXPIRY_FLAGS <= set(OPS_FLAG_KO)                           # 운영 현황의 표시 코드와 같은 이름을 쓴다
    c = client(monkeypatch)
    actions(c)
    fake = fake_of()
    young = fake.add_volume(tags={"env": "test", "provision-id": PID, "expires": "2000-01-01"}, age=timedelta(days=1))   # 만료는 지났지만 정리 규칙(방치 7일)에는 아직 안 걸린다
    proposed = next(t["id"] for t in actions(c)["cleanup_candidates"] if t["id"].startswith("vol-"))
    fake.set_tag(proposed, "expires", "2000-01-01")                       # 정리 후보이면서 만료된 자원은 이미 정리 화면에 나온다 — 안내하지 않는다
    body = actions(c)
    assert ids(body["expiry_not_proposed"]) == {young}


def test_the_actions_view_only_reads(monkeypatch):
    c = client(monkeypatch)
    real = api.BACKEND.cleanup._world_for
    called: list[str] = []

    class ReadsOnly:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            value = getattr(self.inner, name)
            if callable(value):
                called.append(name)
                assert not name.startswith(("stop", "start", "delete", "create", "terminate", "tag", "set", "put")), name
            return value
    api.BACKEND.cleanup._world_for = lambda pid: (lambda cl: (ReadsOnly(cl[0]), cl[1]))(real(pid))
    assert c.get(f"/api/ops/{PID}/actions").status_code == 200 and "list_inventory" in called


def test_the_mock_mode_has_no_ops_actions(monkeypatch):
    r = client(monkeypatch, "mock").get(f"/api/ops/{PID}/actions")
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_MOCK_REFUSAL


@pytest.mark.parametrize("bad", ["a" * 200, "x y", "p;q"])
def test_a_strange_plan_id_is_refused(monkeypatch, bad):
    assert client(monkeypatch).get(f"/api/ops/{bad}/actions").status_code == 400


# ---------------------------------------------------------------- C1. 서버 하나 중지
def test_an_ops_stop_goes_through_the_pipeline_and_reports_the_reread_state(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    r = act(c, "stop", rid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["action"], body["outcome"], body["ok"], body["status"]) == ("stop", "EXECUTED", True, "중지됨")
    assert fake_of().get(rid).state == "stopped"
    assert events_for(rid)[-3:] == [("owner_asked", "stop"), ("approval_issued", "stop"), ("stopped", "EXECUTED")]
    assert [e["details"] for e in session().pipeline.audit.entries if e["event"] == "stopped"] == [{"stop_called": True}]
    assert [e["actor"] for e in session().pipeline.audit.entries if e["event"] == "approval_issued"] == [wb.WEB_APPROVER]   # 로그인을 끈 기본: 소유자 본인
    assert session().pipeline.audit.verify() == []                       # 세션의 감사 체인에 그대로 이어진다
    again = act(c, "stop", rid)
    assert again.status_code == 409 and again.json()["detail"] == wb.OPS_ALREADY_STOPPED


@pytest.mark.parametrize("pick", ["delete_candidate", "out_of_scope", "unknown"])
def test_an_ops_stop_refuses_anything_outside_the_proposed_stop_set(monkeypatch, pick):
    c = client(monkeypatch)
    body = actions(c)
    fake = fake_of()
    rid = {"delete_candidate": next(t["id"] for t in body["cleanup_candidates"] if t["id"] not in ids(body["stoppable"])),
           "out_of_scope": next(r.id for r in fake.list_inventory() if r.tags.get("env") == "prod"),
           "unknown": "i-does-not-exist"}[pick]
    before = {r.id: getattr(r, "state", None) for r in fake.list_inventory()}
    r = act(c, "stop", rid)
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_NOT_STOP_TARGET
    assert {r.id: getattr(r, "state", None) for r in fake.list_inventory()} == before and no_approval_was_issued()


@pytest.mark.parametrize("verb", ["stop", "start"])
@pytest.mark.parametrize("over, status", [
    ({"checked": False}, 400),
    ({"expected_mode": None, "server_instance": None}, 409),
    ({"server_instance": "0" * 16}, 409),
    ({"expected_mode": "mock"}, 409),
])
def test_an_ops_action_needs_the_check_and_this_servers_mode_and_instance(monkeypatch, verb, over, status):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    if verb == "start":
        assert act(c, "stop", rid).json()["ok"]
    state, asked = fake_of().get(rid).state, len(events_for(rid))
    r = act(c, verb, rid, **over)
    assert r.status_code == status and fake_of().get(rid).state == state and len(events_for(rid)) == asked   # 아무것도 묻거나 바꾸지 않았다


@pytest.mark.parametrize("verb", ["stop", "start", "retention"])
@pytest.mark.parametrize("extra", [{"expected_mode": None, "server_instance": None}, {}])
def test_the_mock_mode_never_reports_an_ops_action_as_done(monkeypatch, verb, extra):
    c = client(monkeypatch, "mock")
    r = act(c, verb, "i-0001", **extra)
    assert r.status_code == 409 and r.json() == {"detail": wb.OPS_MOCK_REFUSAL}


def test_an_ops_stop_leaves_the_cleanup_approval_untouched_and_cleanup_still_runs(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    assert act(c, "stop", rid).json()["ok"]
    s = session()
    assert (s.approval, s.results, s.targets, s.channel.approved, s.approved_at) == ("pending", {}, frozenset(), frozenset(), None)
    name = wb.display_name(next(it for it in s.items if it.resource_id == rid))
    section = {line["label"]: line["value"] for line in c.get(f"/api/cleanup/{PID}/approval").json()["deleteSection"]}
    assert name not in section.get("중지", []) and section[wb.ALREADY_STOPPED_LABEL] == [name]
    keep_extras(c, PID, guard(), ORIGIN)
    assert c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN).json()["backupState"] == "done"
    assert c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN).status_code == 200
    assert rid not in s.targets and rid not in s.results                  # 이미 멈춘 서버는 이번 정리 승인 대상에서 뺐다
    assert [e for e in events_for(rid) if e[0] == "owner_asked"] == [("owner_asked", "stop")]     # 두 번 묻지 않았다
    assert any(r.action == "delete" and r.outcome == "EXECUTED" for r in s.results.values())       # 나머지 정리는 그대로 돈다
    result = c.get(f"/api/cleanup/{PID}/result").json()
    rows = {row["resource"]: row for row in result["rows"]}
    assert rows[name]["status"] == "중지됨" and wb.OPS_STOPPED_OUTSIDE_APPROVAL in rows[name]["detail"]
    left = [it for it in s.items if it.label == "cleanup" and it.resource_id != rid
            and not (it.resource_id in s.results and s.results[it.resource_id].outcome == "EXECUTED")]
    assert any(f"정리하지 못한 대상 {len(left)}개" in line for line in result["remainingCostLines"])   # 이미 멈춘 서버를 「남은 대상」으로 세지 않는다


def test_a_refused_stop_shows_its_code_and_is_never_reported_as_success(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    fake = fake_of()
    real_get = fake.get

    def unobservable(resource_id, kind=None):
        r = real_get(resource_id, kind)
        if resource_id == rid:
            r.activity_observable = False                                 # 키 페어 SSH처럼 기록되지 않는 접속 경로가 있는 서버
        return r
    fake.get = unobservable
    body = act(c, "stop", rid).json()
    assert (body["ok"], body["outcome"], body["code"]) == (False, "DENIED", "activity_unobservable")
    assert body["status"] == wb.OPS_NOT_DONE_STATUS and body["detail"] == wb.OPS_CODE_KO["activity_unobservable"]
    assert fake.get(rid).state == "running" and rid in ids(actions(c)["stoppable"])
    assert session().ops_results[rid].code == "activity_unobservable"   # 마지막 결과는 서버별로 남는다(정리 승인 상태와 따로)
    assert session().results == {}


def test_an_ops_stop_waits_while_the_cleanup_is_held_running_or_blocked(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "hold"}, headers=ORIGIN)
    assert act(c, "stop", rid).json()["detail"] == wb.OPS_HELD and actions(c)["stop_blocked_reason"] == wb.OPS_HELD
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "resume"}, headers=ORIGIN)
    session().running = True
    assert act(c, "stop", rid).json()["detail"] == wb.OPS_BUSY
    session().running = False
    monkeypatch.setattr(api.BACKEND.cleanup, "blocked_reason", lambda: "결과를 확정하지 못한 삭제 의도가 1건 남아 있어요")
    blocked = act(c, "stop", rid)
    assert blocked.status_code == 409 and "확정하지 못한" in blocked.json()["detail"]
    assert fake_of().get(rid).state == "running" and no_approval_was_issued()


def test_a_server_that_is_no_longer_idle_is_not_stopped(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    fake_of().touch(rid)                                                  # 화면을 연 뒤 누군가 다시 쓰기 시작했다
    r = act(c, "stop", rid)
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_NO_LONGER_PROPOSED
    assert fake_of().get(rid).state == "running" and no_approval_was_issued()


def test_the_request_ids_of_ops_actions_and_cleanup_never_collide(monkeypatch):
    c = client(monkeypatch)
    act(c, "stop", the_idle_server(c))
    keep_extras(c, PID, guard(), ORIGIN)
    c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN)
    asked = [e["request_id"] for e in session().pipeline.audit.entries if e["event"] == "owner_asked" and e["request_id"]]
    assert len(asked) == len(set(asked)) >= 2


# ---------------------------------------------------------------- C2. 이 백엔드가 중지한 서버 다시 시작
def test_only_a_server_this_backend_stopped_is_offered_and_restarted(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    act(c, "stop", rid)
    body = actions(c)
    assert ids(body["restartable"]) == {rid} and rid not in ids(body["stoppable"])
    r = act(c, "start", rid).json()
    assert (r["action"], r["outcome"], r["ok"], r["status"]) == ("start", "EXECUTED", True, "다시 시작됨")
    assert fake_of().get(rid).state == "running"
    assert events_for(rid)[-4:] == [("owner_asked", "start"), ("approval_issued", "start"), ("intent", "start"), ("started", "EXECUTED")]
    after = actions(c)
    assert after["restartable"] == [] and rid in ids(after["stoppable"])  # 되돌린 뒤에는 다시 중지 대상이다
    again = act(c, "start", rid)                                          # 같은 중지 기록으로 두 번 되돌리지 않는다
    assert again.status_code == 409 and again.json()["detail"].startswith(wb.OPS_NOT_RESTART_TARGET)
    s = session()
    assert (s.approval, s.results, s.targets) == ("pending", {}, frozenset())


def test_a_restart_is_not_blocked_by_a_held_cleanup(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    act(c, "stop", rid)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "hold"}, headers=ORIGIN)
    body = actions(c)
    assert body["stop_blocked_reason"] == wb.OPS_HELD and body["start_blocked_reason"] is None   # 보류는 새 중지만 막고 되돌리기는 막지 않는다
    assert act(c, "start", rid).json()["ok"]
    session().running = True
    assert act(c, "start", rid).json()["detail"] == wb.OPS_BUSY


def test_a_server_stopped_by_the_cleanup_approval_can_be_restarted_from_ops(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    keep_extras(c, PID, guard(), ORIGIN)
    c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN)
    assert fake_of().get(rid).state == "stopped" and ids(actions(c)["restartable"]) == {rid}
    assert act(c, "start", rid).json()["ok"]
    name = wb.display_name(next(it for it in session().items if it.resource_id == rid))
    rows = {row["resource"]: row for row in c.get(f"/api/cleanup/{PID}/result").json()["rows"]}
    assert rows[name]["status"] == "다시 시작됨" and wb.OPS_RESTARTED_NOTE in rows[name]["detail"]   # 「중지 확인 중」처럼 진행 중으로 보이지 않는다


def test_a_restart_reports_what_the_cloud_says_now(monkeypatch):
    """실행기가 시작 요청을 받아 줘도(EXECUTED) 화면의 상태는 클라우드를 다시 읽어 정한다 — 실제 AWS의 pending처럼 아직 실행 중이 아니면 완료라고 하지 않는다."""
    c = client(monkeypatch)
    rid = the_idle_server(c)
    act(c, "stop", rid)
    fake = fake_of()
    fake.start = lambda resource_id: setattr(fake._resources[resource_id], "state", "pending")
    body = act(c, "start", rid).json()
    assert (body["ok"], body["status"], body["detail"]) == (True, "시작 확인 중", "상태 pending")


def test_a_server_stopped_by_someone_else_cannot_be_restarted(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    fake_of().stop(rid)                                                   # 사람이 콘솔에서 멈췄다(이 백엔드의 기록 없음)
    assert actions(c)["restartable"] == []
    r = act(c, "start", rid)
    assert r.status_code == 409 and wb.OPS_CODE_KO["not_stopped_by_us"] in r.json()["detail"]
    assert fake_of().get(rid).state == "stopped" and no_approval_was_issued()


def test_a_stop_recorded_in_another_plan_does_not_open_a_restart_here(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c, "plan-a")
    act(c, "stop", rid, pid="plan-a")
    other = "plan-b"
    assert actions(c, other)["restartable"] == []                         # 계획마다 다른 가상 환경·다른 기록이다(같은 ID 문자열이어도)
    fake_of(other).stop(rid)
    assert act(c, "start", rid, pid=other).status_code == 409 and fake_of(other).get(rid).state == "stopped"


def test_an_unknown_start_is_not_reported_as_success(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    act(c, "stop", rid)
    fake = fake_of()

    def unavailable(resource_id):
        raise CloudUnavailable("start")
    fake.start = unavailable
    body = act(c, "start", rid).json()
    assert (body["ok"], body["outcome"]) == (False, "UNKNOWN") and body["status"] == wb.OPS_STATUS_NOT_OK["UNKNOWN"]
    assert fake.get(rid).state == "stopped" and actions(c)["restartable"] == []   # 결과를 모르는 시작 뒤의 멈춤은 우리 것이라고 하지 않는다


@pytest.mark.parametrize("fail_on, started", [(("intent", "start"), False), (("started", "EXECUTED"), True)])
def test_an_unsaved_audit_record_is_reported_and_never_reopens_a_restart(monkeypatch, fail_on, started):
    """감사 기록을 저장하지 못하면(aws 모드의 `FileAuditLog`처럼 예외) 결과를 확정했다고 말하지 않는다. 시작 전 기록이 실패하면 시작을 부르지 않고,
    시작 뒤 결과 기록이 실패해도 그 서버는 다시 「우리가 멈춘 서버」가 되지 않는다(#222 자동 리뷰 ①)."""
    c = client(monkeypatch)
    rid = the_idle_server(c)
    act(c, "stop", rid)
    audit = session().pipeline.audit
    real_append = audit.append

    def append(event, **kw):
        if (event, kw.get("code", "")) == fail_on:
            raise OSError("disk full")
        return real_append(event, **kw)
    monkeypatch.setattr(audit, "append", append)
    r = act(c, "start", rid)
    assert r.status_code == 503 and r.json()["detail"] == wb.OPS_AUDIT_UNSAVED
    assert (fake_of().get(rid).state == "running") is started
    fake_of().stop(rid)                                                   # 그 뒤 남이 멈췄다
    assert (actions(c)["restartable"] == []) is started                   # 시작을 부르지 않았으면 근거는 그대로, 불렀으면 근거가 닫힌다


def test_restart_targets_survive_a_server_restart_with_the_durable_audit(tmp_path):
    """aws 모드처럼 감사 기록이 파일이면, 서버를 다시 띄워도(새 인스턴스 태그) 그 파일이 「이 백엔드가 중지한 서버」의 근거다."""
    world = wb.engine_world(PID)

    def backend(state_dir, tag):
        return wb.CleanupBackend(lambda _pid: world, audit=FileAuditLog(state_dir / "web_audit.jsonl", SimClock().now),
                                 intents_path=state_dir / "web_cleanup_intents.json", request_tag=tag, allow=wb.v03_allows)
    first = backend(tmp_path, "srv1")
    rid = next(it.resource_id for it in first.ops_stop_targets(first.session(PID)))
    assert first.ops_stop(PID, rid).ok
    again = backend(tmp_path, "srv2")
    assert again.restart_targets(again.session(PID)) == [rid]
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    stranger = backend(elsewhere, "srv3")                                 # 다른 기록 폴더(다른 백엔드)는 이 중지를 모른다
    assert stranger.restart_targets(stranger.session(PID)) == []
    assert again.ops_start(PID, rid).ok and world[0].get(rid).state == "running"
    assert FileAuditLog(tmp_path / "web_audit.jsonl", SimClock().now).verify() == []


def test_aws_mode_restarts_only_what_the_policy_allows(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    act(c, "stop", rid)
    monkeypatch.setattr(api.BACKEND.cleanup, "allow", lambda item, resource: item.action != "start")   # 정책 문장이 시작을 빼면 되돌리기도 닫힌다
    assert actions(c)["restartable"] == []
    r = act(c, "start", rid)
    assert r.status_code == 409 and wb.OPS_CODE_KO["policy_not_allowed"] in r.json()["detail"] and fake_of().get(rid).state == "stopped"


# ---------------------------------------------------------------- C3. 로그 그룹 보존 기간 설정(되돌릴 수 없음)
def engine_log_group(pid=PID) -> str:
    return f"/aws/lambda/{pid[:40]}-test"                                # engine_world가 만드는 「함수를 지운 뒤 남은」 로그 그룹(env=test)


def the_leftover_log_group(c, pid=PID) -> str:
    targets = actions(c, pid)["retention_targets"]
    assert ids(targets) == {engine_log_group(pid)}, targets
    return targets[0]["id"]


def retention_writes(monkeypatch, pid=PID) -> list[str]:
    """이 계획의 가상 환경에서 보존 기간 쓰기 호출을 센다(권한 래퍼 안쪽 — 실제로 바뀌는 곳)."""
    fake, calls = fake_of(pid), []
    real = fake.set_log_retention

    def counted(group, days):
        calls.append(group)
        return real(group, days)
    monkeypatch.setattr(fake, "set_log_retention", counted)
    return calls


def seeded(monkeypatch, seed) -> TestClient:
    """engine 가상 환경을 만들 때 자원을 더 넣는다 — 세션의 정리 제안은 세션을 처음 열 때 한 번 정해지므로 그 전에 넣어야 한다."""
    c = client(monkeypatch)
    real = api.BACKEND.cleanup._world_for

    def world(pid):
        cloud, clock = real(pid)
        seed(cloud._inner)
        return cloud, clock
    api.BACKEND.cleanup._world_for = world
    return c


def test_a_leftover_log_group_is_set_to_the_retention_once_through_approval_and_the_executor(monkeypatch):
    c = client(monkeypatch)
    body = actions(c)
    assert (body["retention_summary"], body["retention_days"], body["retention_blocked_reason"]) == (RETENTION_SUMMARY, RETENTION_DAYS, None)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    r = act(c, "retention", gid)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["action"], out["outcome"], out["code"], out["ok"]) == (RETENTION_ACTION, "EXECUTED", RetentionCode.SET, True)
    assert out["status"] == f"보존 기간 {RETENTION_DAYS}일" and fake_of().get(gid).retention_days == RETENTION_DAYS
    assert writes == [gid]                                                # 정확히 한 번 썼다
    assert events_for(gid)[-4:] == [("owner_asked", RETENTION_ACTION), ("approval_issued", RETENTION_ACTION),
                                    ("intent", RETENTION_ACTION), ("retention_set", RetentionCode.SET)]
    asked = next(e for e in session().pipeline.audit.entries if e["event"] == "owner_asked" and e["resource_id"] == gid)
    assert asked["details"]["backup"] == RETENTION_SUMMARY                # 승인 요청은 되돌릴 수 없는 설정이라고 말한다
    assert [e["phase"] for e in session().pipeline.intents.to_list() if e["resource_id"] == gid] == ["done"]
    assert session().pipeline.audit.verify() == []
    s = session()
    assert (s.approval, s.results, s.targets) == ("pending", {}, frozenset())   # 정리 승인 상태는 그대로다
    assert actions(c)["retention_targets"] == []                          # 이미 보존 기간이 있으니 다시 보이지 않는다
    again = act(c, "retention", gid)
    assert again.status_code == 409 and again.json()["detail"].startswith(wb.OPS_NOT_RETENTION_TARGET) and writes == [gid]


def _seed_rule_boundaries(fake) -> None:
    fake.add_log_group("/aws/lambda/guard-test-has-30", retention_days=30, tags={"env": "test"})        # 이미 다른 값 — 묻지도 않는다
    fake.add_log_group("/aws/lambda/guard-test-has-7", retention_days=RETENTION_DAYS, tags={"env": "test"})   # 이미 목표값
    fake.add_log_group("/aws/lambda/guard-test-prod", tags={"env": "prod"})                             # 시험 태그 밖
    fake.add_log_group("/aws/lambda/guard-test-untagged")                                               # 태그 없음 — 웹은 이름 접두어로 범위를 넓히지 않는다
    fake.add_log_group("/aws/app/not-a-function", tags={"env": "test"})                                 # 함수가 만드는 그룹 이름이 아니다
    fake.add_log_group("/aws/lambda/edge.replica", tags={"env": "test"})                                # 함수 이름 모양이 아니다(어느 함수의 것인지 모른다)


OUTSIDE_RETENTION = ["/aws/lambda/guard-test-has-30", "/aws/lambda/guard-test-has-7", "/aws/lambda/guard-test-prod",
                     "/aws/lambda/guard-test-untagged", "/aws/app/not-a-function", "/aws/lambda/edge.replica",
                     "idle_server", "delete_volume", "/aws/lambda/never-existed"]


def test_only_leftover_log_groups_without_retention_are_offered_for_retention(monkeypatch):
    c = seeded(monkeypatch, _seed_rule_boundaries)
    assert ids(actions(c)["retention_targets"]) == {engine_log_group()}


@pytest.mark.parametrize("pick", OUTSIDE_RETENTION)
def test_a_retention_request_outside_the_offered_groups_is_refused_without_asking(monkeypatch, pick):
    c = seeded(monkeypatch, _seed_rule_boundaries)
    body = actions(c)
    rid = {"idle_server": next(iter(ids(body["stoppable"])), None),
           "delete_volume": next(t["id"] for t in body["cleanup_candidates"] if t["id"].startswith("vol-"))}.get(pick, pick)
    writes = retention_writes(monkeypatch)
    r = act(c, "retention", rid)
    assert r.status_code == 409 and r.json()["detail"].startswith(wb.OPS_NOT_RETENTION_TARGET)
    assert writes == [] and no_approval_was_issued()


@pytest.mark.parametrize("over, status", [
    ({"checked": False}, 400),
    ({"expected_mode": None, "server_instance": None}, 409),
    ({"server_instance": "0" * 16}, 409),
    ({"expected_mode": "mock"}, 409),
])
def test_a_retention_needs_the_check_and_this_servers_mode_and_instance(monkeypatch, over, status):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    r = act(c, "retention", gid, **over)
    assert r.status_code == status and writes == [] and fake_of().get(gid).retention_days is None and events_for(gid) == []


def test_the_same_retention_request_id_is_never_written_twice(monkeypatch):
    """요청 순번이 겹쳐도(예: 같은 요청 ID가 다시 만들어짐) 실행기의 선점 기록이 막는다 — 되돌릴 수 없는 쓰기를 같은 승인으로 두 번 하지 않는다."""
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    assert act(c, "retention", gid).json()["ok"]
    fake_of()._resources[gid].retention_days = None                      # 누군가 보존 기간을 지워 다시 대상이 됐다
    session().pipeline.request_seq -= 1                                   # 다음 요청이 방금 쓴 요청 ID를 다시 받는다
    out = act(c, "retention", gid).json()
    assert (out["ok"], out["outcome"], out["code"]) == (False, "DENIED", RetentionCode.APPROVAL_REUSED)
    assert out["detail"] == wb.OPS_CODE_KO[RetentionCode.APPROVAL_REUSED] and writes == [gid] and fake_of().get(gid).retention_days is None


@pytest.mark.parametrize("seed, code", [
    (lambda fake, gid: fake.add_function(gid.rsplit("/", 1)[1]), RetentionCode.PRODUCER_ACTIVE),        # 그 그룹에 기록을 쓰는 함수가 다시 있다
    (lambda fake, gid: fake.add_log_stream(gid, timedelta(days=RETENTION_DAYS)), RetentionCode.OLDER_DATA_PROTECTED),   # 지워질 기록이 있다
    (lambda fake, gid: fake.add_log_stream(gid, None), RetentionCode.OLDER_DATA_PROTECTED),             # 첫 기록 시각을 모른다
])
def test_a_group_with_a_live_producer_or_old_events_is_held_and_not_written(monkeypatch, seed, code):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    seed(fake_of(), gid)                                                  # 화면을 연 뒤에 바뀌었다 — 실행 직전 재확인이 본다
    writes = retention_writes(monkeypatch)
    out = act(c, "retention", gid).json()
    assert (out["ok"], out["outcome"], out["code"]) == (False, "HELD", code)
    assert out["status"] == wb.OPS_NOT_DONE_STATUS and out["detail"] == wb.OPS_CODE_KO[code]
    assert writes == [] and fake_of().get(gid).retention_days is None
    assert events_for(gid)[-1] == ("held", code) and not session().pipeline.intents.pending()


def test_an_unknown_retention_write_is_not_success_and_leaves_the_intent_pending(monkeypatch):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    fake = fake_of()

    def lost(group, days):
        raise CloudUnavailable("set_log_retention")                       # 반영됐는지 모르는 실패
    monkeypatch.setattr(fake, "set_log_retention", lost)
    out = act(c, "retention", gid).json()
    assert (out["ok"], out["outcome"], out["code"]) == (False, "UNKNOWN", RetentionCode.UNKNOWN)
    assert out["status"] == wb.OPS_STATUS_NOT_OK["UNKNOWN"] and out["detail"] == wb.OPS_CODE_KO[RetentionCode.UNKNOWN]
    assert [(e["action"], e["resource_id"]) for e in session().pipeline.intents.pending()] == [(RETENTION_ACTION, gid)]


def test_a_retention_waits_while_the_cleanup_is_held_running_or_blocked(monkeypatch):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "hold"}, headers=ORIGIN)
    assert act(c, "retention", gid).json()["detail"] == wb.OPS_HELD and actions(c)["retention_blocked_reason"] == wb.OPS_HELD
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "resume"}, headers=ORIGIN)
    session().running = True
    assert act(c, "retention", gid).json()["detail"] == wb.OPS_BUSY
    session().running = False
    monkeypatch.setattr(api.BACKEND.cleanup, "blocked_reason", lambda: "결과를 확정하지 못한 삭제 의도가 1건 남아 있어요")
    blocked = act(c, "retention", gid)
    assert blocked.status_code == 409 and "확정하지 못한" in blocked.json()["detail"]
    assert writes == [] and no_approval_was_issued()


def test_retention_is_offered_only_where_the_permission_policy_allows_it(monkeypatch):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    monkeypatch.setattr(api.BACKEND.cleanup, "allow", lambda item, resource: item.action != RETENTION_ACTION)   # 삭제는 되고 보존 기간은 안 되는 정책
    assert actions(c)["retention_targets"] == []
    r = act(c, "retention", gid)
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_NOT_RETENTION_TARGET
    assert fake_of().get(gid).retention_days is None


def test_a_group_that_can_no_longer_be_read_is_neither_offered_nor_written(monkeypatch):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    fake_of().human_delete(gid)                                           # 화면을 연 뒤 지워졌다(정리 승인·콘솔 등) — 상태를 모르면 대상이 아니다
    writes = retention_writes(monkeypatch)
    assert actions(c)["retention_targets"] == []
    r = act(c, "retention", gid)
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_NOT_RETENTION_TARGET and writes == [] and no_approval_was_issued()


def test_a_retention_reports_what_the_cloud_says_now(monkeypatch):
    """실행기가 목표값을 확인해도(EXECUTED) 화면의 상태는 클라우드를 다시 읽어 정한다 — 그 사이 누가 바꿨으면 「보존 기간 7일」이라고 하지 않는다."""
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    fake = fake_of()
    real_set, real_get = fake.set_log_retention, fake.get
    reads_after_write: list[int] = []

    def set_log_retention(group, days):
        real_set(group, days)
        reads_after_write.append(0)

    def get(rid, kind=None):
        res = real_get(rid, kind)
        if rid == gid and reads_after_write:
            reads_after_write[0] += 1
            if reads_after_write[0] == 1:                                 # 실행기의 확인 읽기 뒤에 다른 주체가 14일로 바꿨다
                fake._resources[gid].retention_days = 14
        return res
    monkeypatch.setattr(fake, "set_log_retention", set_log_retention)
    monkeypatch.setattr(fake, "get", get)
    body = act(c, "retention", gid).json()
    assert (body["ok"], body["status"], body["detail"]) == (True, wb.OPS_RETENTION_CHECKING, "보존 기간 14")


def test_an_unsaved_retention_intent_record_stops_before_the_write(monkeypatch):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    audit = session().pipeline.audit
    real_append = audit.append

    def append(event, **kw):
        if (event, kw.get("code", "")) == ("intent", RETENTION_ACTION):
            raise OSError("disk full")
        return real_append(event, **kw)
    monkeypatch.setattr(audit, "append", append)
    r = act(c, "retention", gid)
    assert r.status_code == 503 and r.json()["detail"] == wb.OPS_AUDIT_UNSAVED and writes == []


def test_every_retention_code_has_a_screen_text():
    """판정은 실행기가 코드로 하고, 화면 문구는 한 표에서만 고른다 — 새 코드가 「사유 코드 …」 날것으로 보이지 않게."""
    assert {c.value for c in RetentionCode if c is not RetentionCode.SET} <= set(wb.OPS_CODE_KO)


# ---------------------------------------------------------------- 구조: 웹 계층은 클라우드의 변경(중지·시작·보존 기간)을 직접 부르지 않는다
@pytest.mark.parametrize("module", ["api.py", "web_backend.py"])
def test_the_web_layer_never_calls_a_cloud_change_directly(module):
    """중지·시작·보존 기간 설정은 파이프라인과 실행기 뒤에서만 — 재확인과 감사 기록을 건너뛰는 지름길이 생기지 않게 소스에서 막는다
    (스레드의 인자 없는 `.start()`는 클라우드 호출이 아니다)."""
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    direct = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr in ("stop", "start", "set_log_retention") and (n.args or n.keywords)]
    assert direct == []


@pytest.mark.parametrize("verb", ["stop", "start", "retention"])
@pytest.mark.parametrize("tag,value", [("provision-id", "different-plan"), ("env", "prod")])
def test_ops_rechecks_membership_after_listing(monkeypatch, verb, tag, value):
    c = client(monkeypatch)
    if verb == "retention":
        rid = actions(c)["retention_targets"][0]["id"]
    else:
        rid = the_idle_server(c)
        if verb == "start":
            assert act(c, "stop", rid).json()["ok"]
            assert rid in ids(actions(c)["restartable"])
    fake = fake_of()
    fake.set_tag(rid, tag, value)
    before = events_for(rid)
    assert act(c, verb, rid).status_code == 409
    assert events_for(rid) == before
    for field in ("stoppable", "restartable", "retention_targets", "cleanup_candidates"):
        assert rid not in ids(actions(c)[field])


def test_log_group_membership_is_not_disclosed(monkeypatch):
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    fake_of().set_tag(gid, "provision-id", "plan-elsewhere")
    foreign = act(c, "retention", gid)
    fake_of().human_delete(gid)
    missing = act(c, "retention", gid)
    assert foreign.status_code == missing.status_code == 409
    assert foreign.content == missing.content
    assert writes == [] and no_approval_was_issued()


@pytest.mark.parametrize("verb", ["stop", "start"])
def test_ops_rechecks_plan_on_last_power_read(monkeypatch, verb):
    from server_guard import pipeline
    c = client(monkeypatch)
    rid = the_idle_server(c)
    if verb == "start":
        assert act(c, "stop", rid).json()["ok"]
    fake = fake_of()
    before = fake.get(rid).state
    name = "execute_start" if verb == "start" else "execute_stop_traced"
    execute = getattr(pipeline, name)

    def change_plan(*args, **kwargs):
        fake.set_tag(rid, "provision-id", "plan-elsewhere")
        return execute(*args, **kwargs)

    monkeypatch.setattr(pipeline, name, change_plan)
    monkeypatch.setattr(fake, verb, lambda *a, **kw: pytest.fail("plan changed"))
    assert act(c, verb, rid).json()["outcome"] == "DENIED"
    assert fake.get(rid).state == before


def test_retention_rechecks_plan_before_writing(monkeypatch):
    from server_guard import pipeline
    c = client(monkeypatch)
    gid = the_leftover_log_group(c)
    writes = retention_writes(monkeypatch)
    execute = pipeline.execute_set_retention

    def change_plan(*args, **kwargs):
        fake_of().set_tag(gid, "provision-id", "plan-elsewhere")
        return execute(*args, **kwargs)

    monkeypatch.setattr(pipeline, "execute_set_retention", change_plan)
    assert act(c, "retention", gid).json()["outcome"] == "DENIED"
    assert writes == []
