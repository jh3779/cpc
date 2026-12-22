"""프로젝트 적용 화면(`webapp.py`) 시험 — 분석 → 설계서 → 계획·게이트 → 모의 실행, 그리고 HTTP 보안(Host·CSRF·출처·XSS·CSP).
**실제 AWS·LLM을 부르지 않는다**: 모의 실행은 moto 안에서만 돈다. 실제 AWS에서의 동작은 이 시험으로 알 수 없다."""
from __future__ import annotations

import http.client
import json
import os
import re
import threading
import urllib.parse
from datetime import datetime, timezone

import pytest

from server_guard import webapp as w

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def make_web_project(root, name="shop-app", db=True):
    p = root / name
    p.mkdir()
    (p / "requirements.txt").write_text("flask\n" + ("psycopg2-binary\n" if db else ""), encoding="utf-8")
    (p / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\nif __name__ == '__main__':\n    app.run(port=5000)\n", encoding="utf-8")
    (p / ".env").write_text("SECRET_TOKEN=never-read-this\n", encoding="utf-8")
    return p


@pytest.fixture
def project(tmp_path):
    return make_web_project(tmp_path)                                    # Flask + postgres 드라이버(DB 있음)


@pytest.fixture
def plain_project(tmp_path):
    return make_web_project(tmp_path, "plain-app", db=False)             # DB 없는 웹 앱


# ---- 폴더 검사 ----
def test_folder_check_accepts_a_real_directory_and_rejects_everything_else(tmp_path, project):
    root, err = w.check_folder(str(project))
    assert root == project.resolve() and err == ""
    for bad in ("", "   ", "relative/path", "\x00", "a" * 2000, str(tmp_path / "missing"), "/"):
        assert w.check_folder(bad)[0] is None, bad
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    assert w.check_folder(str(f))[0] is None                                                    # 폴더가 아니다
    link = tmp_path / "link"
    link.symlink_to(project)
    root, err = w.check_folder(str(link))
    assert root is None and "심볼릭" in err                                                       # 링크 폴더는 받지 않는다


# ---- 설계서 제안 ----
def test_the_suggested_design_follows_the_analysis_and_never_invents_a_db(tmp_path):
    from dataclasses import asdict
    from server_guard.analyzer_rules import analyze_rules
    prof = asdict(analyze_rules(make_web_project(tmp_path, "with-db", db=True)))
    d = w.suggest_design(prof)
    assert d["ttl_days"] == 30
    assert prof["kind"] == "web_app" and [r["kind"] for r in d["resources"]] == ["instance", "db_instance", "log_group"]
    assert d["resources"][1]["params"]["engine"] == prof["needs"]["db_engine"] and d["access"] == "ssm"
    prof2 = asdict(analyze_rules(make_web_project(tmp_path, "no-db", db=False)))
    assert "db_instance" not in [r["kind"] for r in w.suggest_design(prof2)["resources"]]       # DB를 모르면 만들지 않는다
    assert w.suggest_design({"project": "x", "kind": "unknown"}) is None                          # 종류를 모르면 제안하지 않는다
    fn = w.suggest_design({"project": "fn", "kind": "function", "needs": {}})
    assert [r["kind"] for r in fn["resources"]] == ["role", "function", "log_group"] and "access" not in fn          # 함수는 실행 역할이 먼저


# ---- 계획·게이트 ----
def prepared_for(project):
    app = w.WebApp(0)
    app.analyze(str(project))
    app.prepare(app.state.design_text, "owner", "시험")
    return app


def test_a_real_looking_project_goes_from_analysis_to_an_allowed_plan(project):
    app = prepared_for(project)
    st = app.state
    assert st.profile["kind"] == "web_app" and st.profile["project"] == "shop-app", st.profile
    assert st.prepared.ok and st.prepared.gate_verdict == "ALLOW", (st.prepared.code, st.prepared.gate_code)
    assert "SECRET_TOKEN" not in json.dumps(st.profile, ensure_ascii=False) and "never-read-this" not in json.dumps(st.profile)   # 비밀 파일은 열지 않는다
    assert any(e["field"] == "secret_file" for e in st.profile["evidence"])                                                 # 존재했다는 사실만 남는다


def test_an_unknown_kind_creates_no_plan_and_explains_why(tmp_path):
    empty = tmp_path / "empty-app"
    empty.mkdir()
    app = prepared_for(empty)
    assert app.state.profile["kind"] == "unknown"
    assert not app.state.prepared.ok and app.state.prepared.code == "profile_kind_unresolved"
    assert "추측하지 않" in w.explain_rejection("profile_kind_unresolved")


def test_a_design_outside_the_allowed_range_is_refused_and_a_broken_json_is_an_input_error(project):
    app = prepared_for(project)
    d = json.loads(app.state.design_text)
    d["resources"][0]["params"]["instance_type"] = "t3.large"
    app.prepare(json.dumps(d), "owner", "시험")
    assert not app.state.prepared.ok
    app.prepare("{not json", "owner", "시험")
    assert app.state.prepared is None and "JSON" in app.state.message


def test_mock_run_is_only_available_after_the_gate_allows_a_plan(tmp_path):
    app = w.WebApp(0)
    app.mock_run()
    assert app.state.mock is None and "허용한 계획" in app.state.message
    empty = tmp_path / "empty-app"
    empty.mkdir()
    app = prepared_for(empty)
    app.mock_run()
    assert app.state.mock is None


# ---- 모의 실행 ----
def test_mock_run_creates_verifies_and_cleans_everything_in_a_fake_aws(plain_project):
    pytest.importorskip("moto")
    app = prepared_for(plain_project)
    app.mock_run()
    m = app.state.mock
    assert m.error == "" and m.status == "CREATED", (m.status, m.deviations, m.error)
    assert m.created and m.left_over == [] and m.teardown_errors == [] and m.deviations == []


def test_a_design_the_adapter_cannot_build_yet_fails_with_a_reason_and_leaves_nothing_behind(project):
    """DB 생성은 #58이 병합돼야 어댑터가 지원한다 — 그때까지는 사유를 보여 주고, 이미 만든 자원은 정리해 아무것도 남기지 않는다(#58 병합 뒤에는 CREATED가 될 수 있다)."""
    pytest.importorskip("moto")
    app = prepared_for(project)
    assert any(s.kind == "db_instance" for s in app.state.prepared.deployment.plan.specs)
    app.mock_run()
    m = app.state.mock
    assert m.error == "" and m.left_over == [] and m.teardown_errors == []
    assert m.status == "CREATED" or "NotSupported" in m.detail, (m.status, m.detail)


def test_mock_run_never_leaks_fake_credentials_or_hides_real_ones(plain_project, monkeypatch):
    pytest.importorskip("moto")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "my-original-key-id")
    monkeypatch.setenv("AWS_PROFILE", "someone")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    app = prepared_for(plain_project)
    app.mock_run()
    assert os.environ["AWS_ACCESS_KEY_ID"] == "my-original-key-id" and os.environ["AWS_PROFILE"] == "someone"   # 끝나면 원래대로
    assert "AWS_SESSION_TOKEN" not in os.environ


# ---- HTTP ----
@pytest.fixture
def server():
    srv, app = w.make_server(0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv, app
    srv.shutdown()
    srv.server_close()


def req(app, method, path, body=None, headers=None):
    # 대기 한도 10초는 CPU가 붐비는 전체 병렬 실행에서 /mock-run(요청 안에서 moto로 모의 배포)이 넘기곤 했다(11-29(일), Moreumi 님 보고 #68). 시험이 재려는 것은 속도가 아니라 흐름이라 넉넉히 둔다.
    conn = http.client.HTTPConnection(w.HOST, app.port, timeout=120)
    h = {"Host": f"{w.HOST}:{app.port}", **(headers or {})}
    if body is not None:
        body = urllib.parse.urlencode(body)
        h["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read().decode("utf-8")
    out = (r.status, dict(r.getheaders()), data)
    conn.close()
    return out


def test_the_server_only_binds_to_loopback():
    with pytest.raises(ValueError):
        w.make_server(0, host="0.0.0.0")


def test_pages_carry_security_headers_and_no_scripts_or_external_resources(server):
    srv, app = server
    status, headers, body = req(app, "GET", "/")
    assert status == 200
    assert "default-src 'none'" in headers["Content-Security-Policy"] and headers["X-Content-Type-Options"] == "nosniff"
    assert "<script" not in body.lower() and "http://" not in body.replace(f"http://{w.HOST}", "") and "https://" not in body


def test_a_foreign_host_header_is_refused_dns_rebinding(server):
    srv, app = server
    assert req(app, "GET", "/", headers={"Host": "evil.example"})[0] == 403
    assert req(app, "POST", "/reset", {"token": app.token}, headers={"Host": "evil.example"})[0] == 403


def test_posts_without_the_page_token_or_from_another_origin_are_refused(server):
    srv, app = server
    assert req(app, "POST", "/reset", {})[0] == 403
    assert req(app, "POST", "/reset", {"token": "wrong"})[0] == 403
    assert req(app, "POST", "/reset", {"token": app.token}, headers={"Origin": "http://evil.example"})[0] == 403
    assert req(app, "POST", "/reset", {"token": app.token})[0] == 303


def test_a_post_from_the_page_itself_is_accepted_with_the_origin_a_browser_sends(server):
    # 2026-11-30(월) 실제 Chrome에서 이 화면의 버튼(POST)이 모두 "같은 출처의 요청만 받습니다"(403)로 거부되는 것을 재현했다.
    # 원인: 응답 헤더 `Referrer-Policy: no-referrer`이면 Chrome이 폼 POST의 `Origin`을 **'null'로 보낸다**(같은 조건에서 정책이 없으면 실제 출처를 보낸다).
    # 위의 시험은 `Origin`을 직접 적어 보내서 이 상호작용을 한 번도 재현하지 못했다. 브라우저는 응답 헤더가 정한 모양으로 `Origin`을 보내므로,
    # (1) 응답의 정책이 브라우저가 실제 출처를 보내게 하는 값이고 (2) 그 실제 출처의 POST는 통과하는지를 함께 본다.
    srv, app = server
    _, headers, _ = req(app, "GET", "/")
    assert headers["Referrer-Policy"] == "same-origin", headers["Referrer-Policy"]     # no-referrer면 Chrome이 Origin: null을 보낸다 → 모든 버튼이 막힌다
    real_origin = f"http://{w.HOST}:{app.port}"
    assert req(app, "POST", "/reset", {"token": app.token}, headers={"Origin": real_origin})[0] == 303


def test_an_opaque_null_origin_is_still_refused(server):
    # 위 수정은 헤더를 고친 것이지 출처 검사를 느슨하게 한 것이 아니다 — 'null' 출처(샌드박스 iframe·다른 출처에서 넘어온 요청 등)는 여전히 거부한다.
    srv, app = server
    assert req(app, "POST", "/reset", {"token": app.token}, headers={"Origin": "null"})[0] == 403
    assert req(app, "POST", "/analyze", {"token": app.token, "folder": "/tmp"}, headers={"Origin": "null"})[0] == 403


def test_oversized_bodies_and_unknown_routes_are_refused(server):
    srv, app = server
    assert req(app, "POST", "/analyze", {"token": app.token, "folder": "a" * (w.MAX_BODY + 10)})[0] == 413
    assert req(app, "GET", "/etc/passwd")[0] == 404
    assert req(app, "POST", "/unknown", {"token": app.token})[0] == 404


def test_user_supplied_text_is_escaped_in_the_page(server):
    srv, app = server
    evil = "<script>alert(1)</script>"
    req(app, "POST", "/analyze", {"token": app.token, "folder": evil})
    status, _, body = req(app, "GET", "/")
    assert status == 200 and "<script>alert(1)</script>" not in body and "&lt;script&gt;" in body


def test_the_whole_flow_works_over_http(server, plain_project):
    pytest.importorskip("moto")
    srv, app = server
    tok = app.token
    req(app, "POST", "/analyze", {"token": tok, "folder": str(plain_project)})
    _, _, page = req(app, "GET", "/")
    assert "2. 분석 결과" in page and "웹 앱" in page and "plain-app" in page and "never-read-this" not in page
    design = html_unescape(re.search(r"<textarea[^>]*>(.*?)</textarea>", page, re.S).group(1))
    req(app, "POST", "/prepare", {"token": tok, "design": design, "owner": "owner", "purpose": "시험"})
    _, _, page = req(app, "GET", "/")
    assert "4. 계획과 승인 요청문" in page and "ALLOW" in page and "모의 환경에서 실행" in page
    req(app, "POST", "/mock-run", {"token": tok})
    _, _, page = req(app, "GET", "/")
    assert "5. 모의 실행 결과" in page and "CREATED" in page and "0개" in page


def html_unescape(s):
    import html
    return html.unescape(s)


# ---- 자동 리뷰 #72: 제안한 설계서가 그대로 계획으로 이어지는가 ----
@pytest.mark.parametrize("profile", [
    {"project": "web-db", "kind": "web_app", "needs": {"db": "sql", "db_engine": "postgres", "storage": "none"}},
    {"project": "web-nodb", "kind": "web_app", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}},
    {"project": "static-one", "kind": "static_site", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}},
    {"project": "fn-app", "kind": "function", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}},
], ids=["web_app+db", "web_app", "static_site", "function"])
def test_the_suggested_design_of_every_kind_becomes_an_allowed_plan_without_edits(profile):
    """제안만 검사하면 함수 프로젝트의 기본 제안이 계획 단계에서 항상 거부되는 결함(`function_requires_role`)을 놓친다 — 제안 → 계획 → 게이트까지 이어서 본다."""
    design = w.suggest_design(profile)
    prepared, err = w.prepare_preview(profile, json.dumps(design), owner="o", purpose="p", now=NOW)
    assert err == "" and prepared.ok, (profile["kind"], prepared.code)
    assert prepared.gate_verdict == "ALLOW", (profile["kind"], prepared.gate_code, prepared.gate_reasons)


def test_a_function_design_lists_its_role_before_the_function():
    kinds = [r["kind"] for r in w.suggest_design({"project": "fn", "kind": "function", "needs": {}})["resources"]]
    assert kinds.index("role") < kinds.index("function")


def test_every_rejection_a_user_can_reach_by_editing_the_design_has_a_korean_explanation():
    from server_guard.designer import design_to_plan
    prof = {"project": "x", "kind": "function", "needs": {"db": "none", "db_engine": "unknown"}}
    base = {"project": "x", "ttl_days": 7, "resources": [{"kind": "function", "params": {"url_auth": "AWS_IAM"}}]}
    r = design_to_plan(prof, base, now=NOW.replace(tzinfo=None), owner="o", purpose="p")
    assert r.code == "function_requires_role" and r.code in w.REJECT_KO                        # 역할 없는 함수
    for code in ("duplicate_resource", "bad_param_type", "bad_param_range", "public_exposure"):
        assert code in w.REJECT_KO, code


# ---- 자동 리뷰 #72: 읽지 못한 태그를 '다른 점 없음'으로 보이게 하지 않는다 ----
def test_the_mock_result_says_which_kinds_tags_were_not_verified(plain_project):
    pytest.importorskip("moto")
    app = prepared_for(plain_project)
    assert any(s.kind == "log_group" for s in app.state.prepared.deployment.plan.specs)           # 기본 설계에는 로그 그룹이 들어 있다
    app.mock_run()
    m = app.state.mock
    assert m.status == "CREATED" and m.unverified_tags == ["log_group"], (m.status, m.unverified_tags)
    page = w.render_page(app.state, app.token)
    assert "태그를 확인하지 못한 종류" in page and "log_group" in page
    assert "계획과 다른 점" in page and "없음(단," in page                                         # '없음'만 보이지 않는다


def test_a_function_run_that_stops_at_the_function_lists_neither_the_function_nor_the_log_group():
    pytest.importorskip("moto")
    prof = {"project": "fn-app", "kind": "function", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
    prepared, err = w.prepare_preview(prof, json.dumps(w.suggest_design(prof)), owner="o", purpose="p", now=NOW)
    assert err == "" and prepared.ok
    kinds = [s.kind for s in prepared.deployment.plan.specs]
    assert kinds.index("function") < kinds.index("log_group")
    m = w.run_mock(prepared.deployment, NOW)
    assert m.status != "CREATED" and m.unverified_tags == [], (m.status, m.created, m.unverified_tags)


def test_every_rejection_code_the_designer_can_return_has_a_korean_explanation():
    """설계 변환기 소스에서 거부 코드를 직접 모아 대조한다(손으로 고른 목록이 아니다 — 자동 리뷰 #72가 `instance_type_not_allowed` 누락을 찾아냈다)."""
    import re
    from pathlib import Path
    src = (Path(w.__file__).parent / "designer.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'_reject\("([a-z_]+)"', src)) | set(re.findall(r'"([a-z_]+)"\)\s*$', "\n".join(l for l in src.splitlines() if "_int_param" in l)))
    codes |= set(re.findall(r'_int_param\([^)]*"([a-z_]+)"\)', src))
    assert {"instance_type_not_allowed", "db_multi_az", "bad_identifier", "ttl_too_long"} <= codes
    missing = sorted(c for c in codes if c not in w.REJECT_KO)
    assert missing == [], missing
    assert all(not v.startswith("거부 사유 코드") for v in w.REJECT_KO.values())
