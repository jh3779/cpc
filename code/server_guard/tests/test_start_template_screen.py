"""AWS 연결(시작) 화면 — 시작용 IAM 권한 템플릿을 **만들어 보여 주고 내려받게 하는** `/start-template`·`/start-template.json` 시험.

이 화면이 보장하는 것: 화면이 내려 주는 템플릿은 저장소의 **생성기(`build_cfn_start_template.py`)가 정책 JSON에서 그때그때 만든 것**이고 커밋된 템플릿 파일과 같다(낡은 복사본이 아니다).
이 화면이 하지 않는 것: AWS 호출·스택 생성·관리자 자격 받기 — 읽기 전용이다. **AWS가 이 템플릿으로 실제 스택을 만들 수 있는지는 이 시험으로 알 수 없다 ⬜.**"""
from __future__ import annotations

import http.client
import json
import re
import threading
from pathlib import Path

import pytest

from server_guard import webapp as w

REPO = Path(__file__).resolve().parents[3]
COMMITTED = REPO / "docs" / "02_technical-design" / "policies" / "CFN템플릿-시작용-v01.json"


@pytest.fixture
def server():
    srv, app = w.make_server(0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv, app
    srv.shutdown()
    srv.server_close()


def get(app, path, headers=None):
    conn = http.client.HTTPConnection(w.HOST, app.port, timeout=60)
    conn.request("GET", path, headers={"Host": f"{w.HOST}:{app.port}", **(headers or {})})
    r = conn.getresponse()
    out = (r.status, dict(r.getheaders()), r.read().decode("utf-8"))
    conn.close()
    return out


# ---- 내려받는 템플릿 ----
def test_the_downloaded_template_is_exactly_what_the_generator_builds_from_the_policies_and_matches_the_committed_file(server):
    _, app = server
    status, headers, body = get(app, "/start-template.json")
    assert status == 200 and body == COMMITTED.read_text(encoding="utf-8")                  # 커밋된 템플릿 = 생성기가 지금 만든 것 = 내려 주는 것
    assert headers["Content-Type"].startswith("application/json")
    assert headers["Content-Disposition"] == f'attachment; filename="{w.START_TEMPLATE_FILENAME}"'
    assert w.START_TEMPLATE_FILENAME.isascii()                                              # 헤더에 비ASCII 파일 이름을 넣지 않는다


def test_the_template_has_no_parameters_no_account_number_and_only_iam_resources(server):
    _, app = server
    body = get(app, "/start-template.json")[2]
    t = json.loads(body)
    assert "Parameters" not in t                                                            # 입력받는 값이 없다(테스터 사용자 이름 고정)
    assert not re.search(r"(?<!\d)\d{12}(?!\d)", body)                                      # 계정 번호가 박혀 있지 않다(${AWS::AccountId}로 채운다)
    assert {v["Type"] for v in t["Resources"].values()} <= {"AWS::IAM::ManagedPolicy", "AWS::IAM::Role"}
    assert set(t["Outputs"]) == {"StartRoleArn", "StartBoundaryArn"}


def test_downloads_carry_the_security_headers_too(server):
    _, app = server
    h = get(app, "/start-template.json")[1]
    assert "default-src 'none'" in h["Content-Security-Policy"] and h["X-Content-Type-Options"] == "nosniff"


# ---- 화면 ----
def test_the_page_lists_what_the_template_creates_straight_from_the_template(server):
    _, app = server
    status, _, body = get(app, "/start-template")
    t = json.loads(COMMITTED.read_text(encoding="utf-8"))
    assert status == 200
    for lid, res in t["Resources"].items():
        name = res["Properties"].get("RoleName") or res["Properties"].get("ManagedPolicyName")
        assert lid in body and name in body and res["Type"] in body                         # 논리 이름·실제 이름·종류가 템플릿에서 그대로 나온다
    for out in t["Outputs"]:
        assert out in body
    assert "과금 자원 없음" in body


def test_the_page_gives_the_quick_steps_with_the_admin_approval_left_to_the_person(server):
    _, app = server
    body = get(app, "/start-template")[2]
    assert "/start-template.json" in body                                                   # 내려받는 링크
    assert "--capabilities CAPABILITY_NAMED_IAM" in body and f"--template-body file://{w.START_TEMPLATE_FILENAME}" in body
    assert f"--region {w.START_REGION}" in body and w.START_REGION == "ap-southeast-2"      # D-059: 시드니 한 리전
    assert "<code>sg-tester</code>가 먼저 있어야 합니다" in body                              # 테스터 사용자가 먼저 있어야 한다(없으면 스택 실패) — 제목의 '먼저'가 아니라 이 문장을 본다
    assert "관리자 자격을 받지 않" in body and "IAM 리소스를 만들 수 있음을 승인합니다" in body   # 승인은 계정 관리자가 직접
    assert "수동 절차" in body and "기본" in body                                           # D-055: 수동 절차가 기본, 이 템플릿은 선택 경로


def test_the_page_states_what_is_not_verified_and_offers_no_one_click_link(server):
    _, app = server
    body = get(app, "/start-template")[2]
    assert "⬜" in body and "실제 스택" in body                                              # AWS가 실제로 만들 수 있는지는 미확인
    assert "원클릭" in body and "S3" in body                                                # 원클릭 링크가 없는 이유(S3 위치 미정)
    assert "quickcreate" not in body.lower() and "templateurl" not in body.lower()           # 퀵 생성 링크를 만들어 주지 않는다
    assert "https://" not in body and "http://" not in body.replace(f"http://{w.HOST}", "")


def test_the_page_cannot_change_anything_and_loads_nothing_external(server):
    _, app = server
    low = get(app, "/start-template")[2].lower()
    assert "<form" not in low and "<button" not in low and "<script" not in low and "<input" not in low


def test_both_routes_keep_the_host_check_and_the_main_page_links_to_the_screen(server):
    _, app = server
    for path in ("/start-template", "/start-template.json"):
        assert get(app, path, headers={"Host": "evil.example"})[0] == 403                   # DNS rebinding 방어
    assert "href='/start-template'" in get(app, "/")[2]
    for bad in ("/start-template/", "/start-template.json/x", "/start-template.txt"):
        assert get(app, bad)[0] == 404


def test_when_the_generator_cannot_run_the_page_says_so_without_leaking_paths(server, monkeypatch):
    _, app = server

    def broken():
        raise FileNotFoundError(str(REPO / "secret" / "path"))
    monkeypatch.setattr(w, "generate_start_template", broken)
    for path in ("/start-template", "/start-template.json"):
        status, _, body = get(app, path)
        assert status == 500 and "FileNotFoundError" in body and "secret" not in body       # 종류만 말하고 경로는 말하지 않는다


def test_the_page_follows_the_template_it_is_given_not_fixed_text():
    t = json.loads(COMMITTED.read_text(encoding="utf-8"))
    t["Resources"]["StartRole"]["Properties"]["RoleName"] = "renamed-role-for-test"
    page = w.render_start_template(t)
    assert "<code>renamed-role-for-test</code>" in page and "<code>sg-start-test</code>" not in page      # 템플릿이 바뀌면 화면도 바뀐다(sg-start-tester는 다른 정책 이름이라 셀 단위로 비교)
    t["Resources"]["Extra"] = {"Type": "AWS::EC2::Instance", "Properties": {}}
    assert "과금 자원 없음" not in w.render_start_template(t)                                 # IAM이 아닌 자원이 끼면 '과금 자원 없음'이라고 말하지 않는다
