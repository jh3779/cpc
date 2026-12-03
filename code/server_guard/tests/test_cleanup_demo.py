"""정리(모의) 화면의 바탕 — `cleanup_demo.run_cleanup_demo()`와 `/cleanup` 화면 시험.

화면의 모든 문장은 **실제 정리 파이프라인(`Pipeline`)이 모의 환경(`FakeCloud`)에서 낸 결과**에서 나와야 한다. 글자를 미리 박아 둔 그림이 되지 않게,
(1) 파이프라인이 낸 판정·감사 기록의 순서를 확인하고 (2) 복원 검사가 실패하는 세계를 따로 돌려 화면이 그 결과를 따르는지 본다.
**실제 AWS는 부르지 않는다** — 모의 환경 결과는 실제 AWS의 동작을 보여 주지 않는다."""
from __future__ import annotations

import http.client
import threading

import pytest

from server_guard import cleanup_demo as cd
from server_guard import webapp as w


def by_label(demo, label):
    return next(i for i in demo.items if i.label == label)


# ---- 파이프라인이 실제로 낸 판정 ----
def test_an_idle_server_is_stopped_not_deleted_and_needs_no_backup():
    d = cd.run_cleanup_demo()
    s = by_label(d, cd.L_SERVER)
    assert (s.action, s.outcome) == ("stop", "EXECUTED") and d.server_state == "stopped"
    assert s.backup_note == ""                                                     # 중지는 되돌릴 수 있어 백업·복원 검증을 거치지 않는다
    assert d.remaining[cd.L_SERVER] == "instance"                                  # 서버는 지워지지 않았다


def test_a_detached_idle_volume_goes_through_backup_restore_check_approval_then_the_gate_before_deletion():
    d = cd.run_cleanup_demo()
    v = by_label(d, cd.L_FREE_VOLUME)
    assert (v.action, v.outcome, v.code) == ("delete", "EXECUTED", "ok")
    events = [e["event"] for e in d.events if e.get("resource_id") == v.resource_id]
    order = ["proposed", "owner_asked", "approval_issued", "gate_decision", "executed"]
    pos = [events.index(x) for x in order]
    assert pos == sorted(pos)                                                      # 제안 → 승인 요청 → 승인 → 게이트 → 실행
    backup_pos = next(i for i, e in enumerate(d.events) if e.get("resource_id") == v.resource_id and e.get("code") == "backup_prepared")
    asked_pos = next(i for i, e in enumerate(d.events) if e.get("resource_id") == v.resource_id and e["event"] == "owner_asked")
    assert backup_pos < asked_pos                                                  # 백업·복원 검사가 승인을 묻기 **전에** 끝난다
    assert "SUCCEEDED" in v.backup_note and d.snapshots >= 1
    assert cd.L_FREE_VOLUME not in d.remaining                                     # 실제로 지워졌다


def test_a_volume_attached_to_the_server_is_not_a_cleanup_candidate_and_stays():
    d = cd.run_cleanup_demo()
    assert all(i.label != cd.L_ATTACHED_VOLUME for i in d.items)                   # 제안 자체가 없다
    assert d.remaining[cd.L_ATTACHED_VOLUME] == "volume"


def test_a_log_group_holding_data_is_held_for_a_human_decision_not_deleted():
    d = cd.run_cleanup_demo()
    g = by_label(d, cd.L_LOG_GROUP)
    assert (g.action, g.outcome, g.code) == ("delete", "HELD", "log_data_needs_decision")
    assert d.remaining[cd.L_LOG_GROUP] == "log_group"


def test_the_demo_never_creates_a_db_and_is_deterministic():
    a, b = cd.run_cleanup_demo(), cd.run_cleanup_demo()
    assert "db_instance" not in set(a.remaining.values())
    assert [(i.label, i.outcome, i.code) for i in a.items] == [(i.label, i.outcome, i.code) for i in b.items]


# ---- 복원 검사가 실패하는 세계: 화면이 글자가 아니라 결과를 따른다는 증거 ----
def test_when_the_restore_check_fails_the_volume_is_denied_without_asking_for_approval_and_stays():
    d = cd.run_cleanup_demo(corrupt_backup=True)
    v = by_label(d, cd.L_FREE_VOLUME)
    assert (v.outcome, v.code) == ("DENIED", "restore_failed")
    assert not any(e["event"] == "owner_asked" and e.get("resource_id") == v.resource_id for e in d.events)   # 승인을 묻지 않는다
    assert d.remaining[cd.L_FREE_VOLUME] == "volume"
    assert by_label(d, cd.L_SERVER).outcome == "EXECUTED"                          # 다른 항목은 영향받지 않는다


# ---- 화면 ----
@pytest.fixture
def server():
    srv, app = w.make_server(0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv, app
    srv.shutdown()
    srv.server_close()


def get(app, path, headers=None):
    conn = http.client.HTTPConnection(w.HOST, app.port, timeout=120)
    conn.request("GET", path, headers={"Host": f"{w.HOST}:{app.port}", **(headers or {})})
    r = conn.getresponse()
    out = (r.status, dict(r.getheaders()), r.read().decode("utf-8"))
    conn.close()
    return out


def test_the_cleanup_page_shows_the_real_outcomes_and_says_it_is_a_read_only_simulation(server):
    _, app = server
    status, headers, body = get(app, "/cleanup")
    assert status == 200 and "default-src 'none'" in headers["Content-Security-Policy"]
    assert "모의 환경" in body and "실제 AWS" in body and "읽기 전용" in body
    assert "중지됨" in body and "삭제됨" in body and "log_data_needs_decision" in body       # 서버는 중지, 볼륨은 삭제, 로그 그룹은 보류
    assert "restore_failed" in body                                                       # 복원 실패 시나리오도 보인다
    assert "SUCCEEDED" in body                                                            # 백업·복원 검사 결과가 그대로 보인다


def test_the_cleanup_page_cannot_change_anything_and_loads_nothing_external(server):
    _, app = server
    body = get(app, "/cleanup")[2]
    low = body.lower()
    assert "<form" not in low and "<button" not in low and "<script" not in low and "<input" not in low   # 누르거나 보낼 곳이 없다
    assert "https://" not in body and "http://" not in body.replace(f"http://{w.HOST}", "")


def test_the_cleanup_page_keeps_the_host_check_and_the_main_page_links_to_it(server):
    _, app = server
    assert get(app, "/cleanup", headers={"Host": "evil.example"})[0] == 403                # DNS rebinding 방어는 이 경로에도 적용
    assert "href='/cleanup'" in get(app, "/")[2]                                          # 처음 화면에서 들어갈 수 있다
    assert get(app, "/cleanup/extra")[0] == 404 and get(app, "/nope")[0] == 404           # 다른 경로는 그대로 없는 주소


def test_the_page_is_built_from_the_pipeline_result_not_from_fixed_text():
    d_ok, d_bad = cd.run_cleanup_demo(), cd.run_cleanup_demo(corrupt_backup=True)
    page_ok, page_bad = w.render_cleanup(d_ok, d_bad), w.render_cleanup(d_bad, d_bad)
    assert page_ok != page_bad                                                             # 결과가 다르면 화면도 달라진다


def _row(page: str, label: str, needle: str) -> str:
    """label과 needle을 모두 담은 표의 행(<tr>…</tr>)을 돌려준다. 없으면 빈 문자열."""
    return next((r for r in page.split("<tr>") if label in r and needle in r), "")


def test_every_result_row_says_what_the_pipeline_did_to_that_resource():
    ok, bad = cd.run_cleanup_demo(), cd.run_cleanup_demo(corrupt_backup=True)
    page = w.render_cleanup(ok, bad)
    assert _row(page, cd.L_SERVER, "중지됨")                                              # 서버: 삭제가 아니라 중지
    assert _row(page, cd.L_FREE_VOLUME, "삭제됨")                                         # 방치 볼륨: 백업·승인·게이트 뒤 삭제
    assert _row(page, cd.L_LOG_GROUP, "보류(실행하지 않음)")                                # 데이터가 있는 로그 그룹: 보류
    assert not _row(page, cd.L_SERVER, "삭제됨") and not _row(page, cd.L_LOG_GROUP, "삭제됨")
    assert _row(page, cd.L_FREE_VOLUME, "거부(실행하지 않음)")                              # 5절: 복원 검사가 실패한 세계의 같은 볼륨
    assert "이 볼륨은 남아 있습니다" in page and "이 볼륨은 지워졌습니다" not in page


def test_the_approval_section_shows_not_asked_for_a_volume_the_restore_check_already_denied():
    bad = cd.run_cleanup_demo(corrupt_backup=True)
    page = w.render_cleanup(bad, bad)                                                     # 3절은 첫 인자의 결과를 따른다
    row = _row(page, cd.L_FREE_VOLUME, "묻지 않음")
    assert row and "승인 없음" in row                                                     # 승인을 묻지 않았고 응답도 없다
    assert _row(w.render_cleanup(cd.run_cleanup_demo(), bad), cd.L_FREE_VOLUME, "승인됨(시연용 가짜 응답)")   # 정상 세계에서는 승인됨
