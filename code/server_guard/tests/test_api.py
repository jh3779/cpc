"""프론트엔드용 JSON API(`api.py`) 시험 — 분석 → 설계서 거부/허용 → 게이트 판정까지 HTTP로.
로직은 `webapp.py`와 같은 함수를 그대로 쓰므로(`test_webapp.py`에서 이미 시험됨), 여기서는
HTTP 계층(요청·응답 모양, 상태 코드)만 확인한다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import keep_extras  # noqa: E402

pytest.importorskip("fastapi")  # fastapi 미설치 환경에서는 이 파일만 건너뛴다(전체 수집을 깨뜨리지 않음)

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api as api_module  # noqa: E402
from server_guard.api import app  # noqa: E402

client = TestClient(
    app, base_url="http://127.0.0.1", headers={"Origin": "http://localhost:5173"},
)  # Host 검사(api.py)를 통과하는 호스트 + 실제 브라우저가 cross-origin POST에 늘 붙이는 Origin으로 맞춘다


def make_web_project(root, name="shop-app", db=True):
    p = root / name
    p.mkdir()
    (p / "requirements.txt").write_text("flask\n" + ("psycopg2-binary\n" if db else ""), encoding="utf-8")
    (p / "app.py").write_text(
        "from flask import Flask\napp = Flask(__name__)\nif __name__ == '__main__':\n    app.run(port=5000)\n",
        encoding="utf-8",
    )
    return p


@pytest.fixture
def project(tmp_path):
    return make_web_project(tmp_path)


def test_health():
    res = client.get("/api/health")
    assert res.status_code == 200 and res.json() == {"status": "ok"}


# ---- Host·Origin 검사(로컬 전용 서버가 다른 Host·출처의 요청을 처리하지 않게) ----

def test_api_rejects_a_disallowed_host_header():
    res = client.get("/api/health", headers={"Host": "evil.example"})
    assert res.status_code == 403


def test_api_rejects_a_disallowed_origin_on_post(project):
    res = client.post(
        "/api/analyze", json={"folder": str(project)}, headers={"Origin": "http://evil.example"},
    )
    assert res.status_code == 403


def test_api_allows_the_configured_origin_on_post(project):
    res = client.post(
        "/api/analyze", json={"folder": str(project)}, headers={"Origin": "http://localhost:5173"},
    )
    assert res.status_code == 200


def test_api_rejects_a_post_with_no_origin_header(project):
    bare_client = TestClient(app, base_url="http://127.0.0.1")  # 기본 Origin 헤더를 안 붙인 별도 클라이언트
    res = bare_client.post("/api/analyze", json={"folder": str(project)})
    assert res.status_code == 403


def test_analyze_rejects_a_bad_folder():
    res = client.post("/api/analyze", json={"folder": "relative/path"})
    assert res.status_code == 400


def test_analyze_returns_profile_and_a_suggested_design(project):
    res = client.post("/api/analyze", json={"folder": str(project)})
    assert res.status_code == 200
    body = res.json()
    assert body["profile"]["kind"] == "web_app"
    assert body["profile"]["needs"]["db_engine"] == "postgres"
    design = json.loads(body["design_text"])
    assert [r["kind"] for r in design["resources"]] == ["instance", "db_instance", "log_group"]


def test_prepare_allows_a_design_that_follows_the_suggestion(project):
    analyzed = client.post("/api/analyze", json={"folder": str(project)}).json()
    res = client.post("/api/design/prepare", json={
        "profile": analyzed["profile"],
        "design_text": analyzed["design_text"],
        "owner": "owner",
        "purpose": "시험",
    })
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["gate_verdict"] == "ALLOW"
    assert body["plan_id"] and body["digest"] and body["request_text"]
    kinds = [s["kind"] for s in body["specs"]]
    assert {"instance", "db_instance", "log_group"} <= set(kinds)      # access=ssm이 접속용 자원(보안 그룹 등)을 덧붙인다


def test_prepare_rejects_a_design_outside_the_allowed_shape(project):
    analyzed = client.post("/api/analyze", json={"folder": str(project)}).json()
    res = client.post("/api/design/prepare", json={
        "profile": analyzed["profile"],
        "design_text": "{\"not\": \"a design\"}",
        "owner": "owner",
        "purpose": "시험",
    })
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is False and body["code"]


def test_prepare_rejects_malformed_json():
    res = client.post("/api/design/prepare", json={
        "profile": {"project": "x", "kind": "web_app"},
        "design_text": "not json",
    })
    assert res.status_code == 400


# ---- /api/analyze/upload (폴더 드래그&드롭 — 브라우저가 경로를 안 주므로 파일 내용을 올린다) ----
def test_upload_analyzes_files_nested_under_one_dropped_folder():
    files = [
        ("files", ("my-app/requirements.txt", b"flask\npsycopg2-binary\n", "text/plain")),
        ("files", ("my-app/app.py", b"from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n", "text/plain")),
    ]
    res = client.post("/api/analyze/upload", files=files)
    assert res.status_code == 200
    body = res.json()
    assert body["profile"]["project"] == "my-app"
    assert body["profile"]["kind"] == "web_app"
    assert body["profile"]["needs"]["db_engine"] == "postgres"


def test_upload_rejects_no_files():
    res = client.post("/api/analyze/upload", files=[])
    assert res.status_code in (400, 422)


def test_upload_rejects_when_total_size_exceeds_the_cap(monkeypatch):
    monkeypatch.setattr(api_module, "MAX_UPLOAD_TOTAL_BYTES", 10)
    files = [("files", ("my-app/app.py", b"x" * 100, "text/plain"))]
    res = client.post("/api/analyze/upload", files=files)
    assert res.status_code == 413


def test_upload_ignores_path_traversal_in_filenames():
    files = [
        ("files", ("../../etc/passwd", b"evil\n", "text/plain")),
        ("files", ("my-app/requirements.txt", b"flask\n", "text/plain")),
        ("files", ("my-app/app.py", b"from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n", "text/plain")),
    ]
    res = client.post("/api/analyze/upload", files=files)
    assert res.status_code == 200          # 밖으로 못 나간 "../../etc/passwd"는 root/etc/passwd가 돼 분석에 영향 없다
    assert res.json()["profile"]["kind"] == "web_app"


# ---- /api/deploy/* (03 배포 화면 — 스텁, 메모리 상태만) ----

GOOD_ARN = "arn:aws:iam::123456789012:role/CPC-Agent"


def test_deploy_connect_aws_rejects_a_malformed_arn():
    res = client.post("/api/deploy/aws/connect", json={"plan_id": "plan-deploy-01", "role_arn": "not-an-arn"})
    assert res.status_code == 400


def test_deploy_connect_aws_accepts_a_well_formed_arn():
    res = client.post("/api/deploy/aws/connect", json={"plan_id": "plan-deploy-02", "role_arn": GOOD_ARN})
    assert res.status_code == 200 and res.json()["connected"] is True


def test_deploy_connect_aws_rejects_an_arn_with_trailing_junk_after_a_newline():
    res = client.post(
        "/api/deploy/aws/connect",
        json={"plan_id": "plan-deploy-02b", "role_arn": GOOD_ARN + "\njunk-after-newline"},
    )
    assert res.status_code == 400


def test_deploy_approval_requires_aws_connection_first():
    res = client.post(
        "/api/deploy/approval/submit",
        json={"plan_id": "plan-deploy-03", "action": "approve", "digest": "abc123", "fee_confirmed": True},
    )
    assert res.status_code == 400


def test_deploy_approval_requires_a_digest():
    plan_id = "plan-deploy-04"
    client.post("/api/deploy/aws/connect", json={"plan_id": plan_id, "role_arn": GOOD_ARN})
    res = client.post(
        "/api/deploy/approval/submit",
        json={"plan_id": plan_id, "action": "approve", "digest": "", "fee_confirmed": True},
    )
    assert res.status_code == 400


def test_deploy_approval_requires_fee_confirmed():
    plan_id = "plan-deploy-05"
    client.post("/api/deploy/aws/connect", json={"plan_id": plan_id, "role_arn": GOOD_ARN})
    res = client.post(
        "/api/deploy/approval/submit",
        json={"plan_id": plan_id, "action": "approve", "digest": "abc123", "fee_confirmed": False},
    )
    assert res.status_code == 400


def test_deploy_approval_allows_once_connected_digested_and_fee_confirmed():
    plan_id = "plan-deploy-06"
    client.post("/api/deploy/aws/connect", json={"plan_id": plan_id, "role_arn": GOOD_ARN})
    res = client.post(
        "/api/deploy/approval/submit",
        json={"plan_id": plan_id, "action": "approve", "digest": "abc123", "fee_confirmed": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["verdict"] == "ALLOW" and body["held"] is False


def test_deploy_hold_then_resume_round_trips():
    plan_id = "plan-deploy-07"
    held = client.post("/api/deploy/approval/submit", json={"plan_id": plan_id, "action": "hold"})
    assert held.status_code == 200
    body = held.json()
    assert body["held"] is True and body["verdict"] is None

    resumed = client.post("/api/deploy/approval/submit", json={"plan_id": plan_id, "action": "resume"})
    assert resumed.status_code == 200
    assert resumed.json()["held"] is False


def test_deploy_approval_rejects_approve_while_held():
    plan_id = "plan-deploy-07b"
    client.post("/api/deploy/aws/connect", json={"plan_id": plan_id, "role_arn": GOOD_ARN})
    client.post("/api/deploy/approval/submit", json={"plan_id": plan_id, "action": "hold"})
    res = client.post(
        "/api/deploy/approval/submit",
        json={"plan_id": plan_id, "action": "approve", "digest": "abc123", "fee_confirmed": True},
    )
    assert res.status_code == 409


def test_deploy_approval_rejects_an_unknown_action():
    res = client.post("/api/deploy/approval/submit", json={"plan_id": "plan-deploy-08", "action": "delete-everything"})
    assert res.status_code == 400


# `/api/deploy/*`는 모의 응답(ALLOW·연결됨)만 돌려주고 실제 AWS 연결·게이트 실행은 하지 않는다(D-073).
# 프론트엔드에 시험 도구가 없으니, 이 사실을 알리는 문구가 화면 세 자리(AWS 연결됨 · 승인 요청서 ·
# 승인 완료)에 모두 있는지를 여기서 정적으로 고정한다(D-068 2차 리뷰).
FRONTEND_DEPLOY_PAGE = Path(__file__).resolve().parents[3] / "frontend" / "src" / "legacy" / "pages" / "Deploy" / "DeployPage.tsx"


def test_deploy_page_discloses_the_server_mode_in_all_three_spots():
    """D-073 ①의 표기는 이제 화면이 글자를 박아 두지 않고 서버의 실제 모드 표기(`/api/backend`의 label)를 보여 준다.
    mock(기본)일 때 그 표기가 D-073 문구 그대로인지는 `test_backend_mode_*`가, 화면 세 자리(AWS 연결됨 · 승인 요청서 · 승인 완료)가
    그 표기를 그리는지는 여기서 고정한다. 모드 문구를 화면에 다시 박아 두면(서버 모드와 어긋날 수 있으므로) 실패한다."""
    from server_guard.web_backend import MODE_LABELS

    text = FRONTEND_DEPLOY_PAGE.read_text(encoding="utf-8")
    assert "useBackendMode" in text
    connected = text.index("awsStatus === 'connected' && <p className=\"ps-deploy-header-note\">{backend.label}</p>")
    approval_doc = text.index("확인 코드 {data.confirmationCode}")
    assert "{backend.label}" in text[approval_doc:approval_doc + 300]
    approved = text.index("승인을 완료했어요 · 게이트 판정")
    assert "{backend.label}" in text[approved:approved + 300]
    assert connected >= 0
    for label in MODE_LABELS.values():
        assert label not in text


FRONTEND_CLEANUP_PAGE = Path(__file__).resolve().parents[3] / "frontend" / "src" / "legacy" / "pages" / "Cleanup" / "CleanupPage.tsx"
FRONTEND_MODE_HOOK = Path(__file__).resolve().parents[3] / "frontend" / "src" / "hooks" / "useBackendMode.ts"


def test_cleanup_page_takes_its_mode_disclosure_from_the_server():
    from server_guard.web_backend import MODE_LABELS

    text = FRONTEND_CLEANUP_PAGE.read_text(encoding="utf-8")
    assert "useBackendMode" in text and text.count("{backend.label}") + text.count("${backend.label}") >= 3
    assert "모의 응답" not in text                                  # 모드와 무관하게 「모의 응답」이라고 단정하는 글자가 남지 않는다
    for label in MODE_LABELS.values():
        assert label not in text


def test_the_unknown_mode_fallback_does_not_claim_any_mode():
    from server_guard.web_backend import MODE_LABELS

    hook = FRONTEND_MODE_HOOK.read_text(encoding="utf-8")
    fallback = hook.split("BACKEND_MODE_UNKNOWN_LABEL = '", 1)[1].split("'", 1)[0]
    assert "모름" in fallback and fallback not in MODE_LABELS.values()
    for label in MODE_LABELS.values():
        assert label not in hook                                   # 모드 이름은 서버가 준 것만 쓴다


def test_backend_mode_defaults_to_mock_with_the_d073_disclosure():
    res = client.get("/api/backend")
    assert res.status_code == 200
    body = res.json()
    assert (body["mode"], body["label"]) == ("mock", "모의 응답 · 실제 AWS 미연결 · 게이트 미실행")
    assert body["instance"] == api_module.BACKEND.instance and len(body["instance"]) == 16


def test_an_unknown_backend_mode_stops_the_server_from_starting():
    import os
    import subprocess
    import sys

    src = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(src), "SERVER_GUARD_WEB_BACKEND": "prod", "PYTHONDONTWRITEBYTECODE": "1"}
    res = subprocess.run([sys.executable, "-c", "import server_guard.api"], env=env, capture_output=True, text=True, timeout=120)
    assert res.returncode != 0 and "WebBackendConfigError" in res.stderr


def test_the_aws_backend_mode_without_approval_stops_the_server_before_asking_for_mfa(tmp_path):
    import os
    import subprocess
    import sys

    src = Path(__file__).resolve().parents[1] / "src"
    env = {k: v for k, v in os.environ.items() if not k.startswith("SERVER_GUARD_")}
    env.update({"PYTHONPATH": str(src), "SERVER_GUARD_WEB_BACKEND": "aws", "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(tmp_path),
                "SERVER_GUARD_WEB_STATE_DIR": str(tmp_path / "web-state"),
                "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull})
    res = subprocess.run([sys.executable, "-c", "import server_guard.api"], env=env, capture_output=True, text=True, timeout=120,
                         stdin=subprocess.DEVNULL)
    assert res.returncode != 0 and "RealCallNotApproved" in res.stderr and "MFA 코드" not in res.stdout


# ---- engine 모드(가상 환경에서 실제 게이트·파이프라인) — HTTP 계층 ----

@pytest.fixture
def engine_mode(monkeypatch):
    from server_guard.web_backend import make_backend

    backend = make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"})
    monkeypatch.setattr(api_module, "BACKEND", backend)
    return backend


def _guard():
    """화면이 위험 작업 직전에 다시 받는 서버 모드·인스턴스."""
    b = client.get("/api/backend").json()
    return {"expected_mode": b["mode"], "server_instance": b["instance"]}


def _prepare(project):
    analyzed = client.post("/api/analyze", json={"folder": str(project)}).json()
    prepared = client.post("/api/design/prepare", json={"profile": analyzed["profile"], "design_text": analyzed["design_text"]}).json()
    assert prepared["ok"] and prepared["gate_verdict"] == "ALLOW"
    return prepared


def test_engine_mode_reports_its_own_label(engine_mode):
    from server_guard.web_backend import MODE_LABELS

    assert client.get("/api/backend").json() == {"mode": "engine", "label": MODE_LABELS["engine"], "instance": engine_mode.instance,
                                                 "deploy_enabled": True, "deploy_blocked_reason": None,
                                                 "start_role_name": None, "mfa_on_screen": False}


def test_engine_mode_tampered_digest_creates_nothing_and_the_real_digest_runs_the_gate(engine_mode, project):
    prepared = _prepare(project)
    pid, digest = prepared["plan_id"], prepared["digest"]
    assert client.post("/api/deploy/aws/connect", json={"plan_id": pid, "role_arn": "arn:aws:iam::123456789012:role/sg-start-test"}).json() == {
        "connected": True, "mode": "engine", "checks": []}                                  # engine은 실제 AWS를 읽지 않는다(확인 항목 없음)
    bad = client.post("/api/deploy/approval/submit", json={"plan_id": pid, "action": "approve", "digest": digest[:-1] + ("0" if digest[-1] != "0" else "1"),
                                                           "fee_confirmed": True, **_guard()})
    assert bad.status_code == 400
    assert engine_mode.deploy.ledger is not None and engine_mode.deploy.audit.entries == []       # 게이트까지 가지 않았다(감사 기록 0건)
    ok = client.post("/api/deploy/approval/submit", json={"plan_id": pid, "action": "approve", "digest": digest, "fee_confirmed": True, **_guard()})
    body = ok.json()
    assert ok.status_code == 200 and body["verdict"] == "ALLOW" and body["mode"] == "engine"
    assert len(body["created"]) == len(prepared["specs"]) and body["status"] == "created"
    again = client.post("/api/deploy/approval/submit", json={"plan_id": pid, "action": "approve", "digest": digest, "fee_confirmed": True, **_guard()})
    assert again.status_code == 409


@pytest.mark.parametrize("guard", [{}, {"expected_mode": "mock"}, {"expected_mode": "engine", "server_instance": "0" * 16},
                                   {"expected_mode": "mock", "server_instance": None}])
def test_engine_mode_refuses_risky_requests_that_did_not_see_this_server(engine_mode, project, guard):
    """#200 자동 리뷰 ②: 화면이 옛 모드 표기(예: 서버 재시작 전 mock)를 믿고 보낸 승인·백업은 서버가 거부한다."""
    prepared = _prepare(project)
    pid = prepared["plan_id"]
    client.post("/api/deploy/aws/connect", json={"plan_id": pid, "role_arn": "arn:aws:iam::123456789012:role/sg-start-test"})
    deploy = client.post("/api/deploy/approval/submit", json={"plan_id": pid, "action": "approve", "digest": prepared["digest"], "fee_confirmed": True,
                                                              **guard})
    assert deploy.status_code == 409 and engine_mode.deploy.audit.entries == []
    backup = client.post("/api/cleanup/plan-guard-1/backup", json=guard)
    assert backup.status_code == 409 and client.get("/api/cleanup/plan-guard-1").json()["backupState"] == "idle"
    approve = client.post("/api/cleanup/plan-guard-1/approval", json={"action": "approve", "checked": True, **guard})
    assert approve.status_code == 409


def test_engine_mode_backup_without_a_body_is_refused(engine_mode):
    assert client.post("/api/cleanup/plan-guard-2/backup").status_code == 409


FRONTEND_DEPLOY_ACTIONS = Path(__file__).resolve().parents[3] / "frontend" / "src" / "legacy" / "pages" / "Deploy" / "deployActions.ts"
FRONTEND_CLEANUP_API = Path(__file__).resolve().parents[3] / "frontend" / "src" / "api" / "cleanup.ts"
FRONTEND_OPS_API = Path(__file__).resolve().parents[3] / "frontend" / "src" / "api" / "ops.ts"
FRONTEND_OPS_PANEL = Path(__file__).resolve().parents[3] / "frontend" / "src" / "legacy" / "pages" / "Ops" / "OpsActionPanel.tsx"


def test_the_frontend_rechecks_the_server_mode_right_before_risky_requests():
    """#200 자동 리뷰 ②: 위험 작업 직전에 `/api/backend`를 다시 받아(캐시 아님) 모드·인스턴스를 함께 보내고, 모드를 모르면 버튼을 막는다."""
    hook = FRONTEND_MODE_HOOK.read_text(encoding="utf-8")
    guard_body = hook.split("export async function freshBackendGuard", 1)[1]
    assert "await fetchMode()" in guard_body and "getBackendMode()" in hook.split("async function fetchMode", 1)[1].split("\n}\n", 1)[0]
    assert "cached" not in hook                                         # 성공한 응답을 영구히 붙드는 캐시가 없다
    actions = FRONTEND_DEPLOY_ACTIONS.read_text(encoding="utf-8")
    assert "freshBackendGuard" in actions and "expected_mode" in (Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "serverGuardApi.ts").read_text(encoding="utf-8")
    cleanup_api = FRONTEND_CLEANUP_API.read_text(encoding="utf-8")
    assert cleanup_api.count("freshBackendGuard()") >= 2               # 백업·승인
    ops_api = FRONTEND_OPS_API.read_text(encoding="utf-8")             # 운영 화면 조치(D-089): 서버를 바꾸는 요청은 모두 직전에 모드를 다시 받는다
    assert ops_api.count("apiPost<") == ops_api.count("await freshBackendGuard()") >= 1
    assert "apiPost" not in FRONTEND_OPS_PANEL.read_text(encoding="utf-8")      # 화면은 이 함수를 거쳐서만 조치를 보낸다
    page = FRONTEND_DEPLOY_PAGE.read_text(encoding="utf-8")
    assert "backend.mode === null" in page.split("승인하고 만들기", 1)[0].rsplit("disabled=", 1)[1]
    cpage = FRONTEND_CLEANUP_PAGE.read_text(encoding="utf-8")
    assert cpage.count("backendUnknown") >= 3                         # 백업·승인 버튼이 모드 미확인이면 막힌다


def test_engine_mode_refuses_a_plan_the_server_did_not_prepare(engine_mode, project):
    prepared = _prepare(project)
    client.post("/api/deploy/aws/connect", json={"plan_id": "plan-made-up", "role_arn": "arn:aws:iam::123456789012:role/sg-start-test"})
    res = client.post("/api/deploy/approval/submit", json={"plan_id": "plan-made-up", "action": "approve", "digest": prepared["digest"], "fee_confirmed": True,
                                                           **_guard()})
    assert res.status_code == 404


def test_engine_mode_cleanup_runs_backup_gate_and_confirms_by_rereading(engine_mode):
    pid = "plan-engine-cleanup-1"
    plan = client.get(f"/api/cleanup/{pid}").json()
    assert plan["mode"] == "engine" and plan["backupState"] == "idle" and plan["resources"]
    assert client.post(f"/api/cleanup/{pid}/approval", json={"action": "approve", "checked": True, **_guard()}).status_code == 409   # 백업 전
    assert client.post(f"/api/cleanup/{pid}/approval", json={"action": "approve"}).status_code == 400                    # 체크 없음
    keep_extras(client, pid, _guard())
    after_backup = client.post(f"/api/cleanup/{pid}/backup", json=_guard()).json()
    assert after_backup["backupState"] == "done" and after_backup["backupName"].startswith("snap-")
    approved = client.post(f"/api/cleanup/{pid}/approval", json={"action": "approve", "checked": True, **_guard()})
    assert approved.status_code == 200
    result = client.get(f"/api/cleanup/{pid}/result").json()
    assert result["mode"] == "engine" and result["approverName"] == "owner · 웹 승인"
    statuses = {r["resource"]: r["status"] for r in result["rows"]}
    assert any(s == "삭제 확인 완료" for s in statuses.values())
    assert any(s == "중지됨" for s in statuses.values())
    assert all("예시" not in str(r["detail"]) for r in result["rows"])
    review = client.get(f"/api/cleanup/{pid}/retry-review").json()
    assert all(row["action"] == "다시 승인 요청" for row in review["retryRows"])



# ---- /api/cleanup/* (05 정리 화면 — 스텁, 메모리 상태만) ----

def test_cleanup_plan_starts_idle_and_lists_resources():
    res = client.get("/api/cleanup/plan-cleanup-01")
    assert res.status_code == 200
    body = res.json()
    assert body["backupState"] == "idle"
    assert body["approvalState"] == "pending"
    assert [r["name"] for r in body["resources"]] == [
        "테스트 앱 서버 (EC2)", "프로젝트 DB (RDS)", "연결 디스크 (EBS)", "앱 로그",
    ]


def test_cleanup_plan_reflects_approval_state_after_approving():
    plan_id = "plan-cleanup-09"
    client.post(f"/api/cleanup/{plan_id}/backup")  # idle -> failed
    client.post(f"/api/cleanup/{plan_id}/backup")  # failed -> done
    client.post(f"/api/cleanup/{plan_id}/approval", json={"action": "approve", "checked": True})
    res = client.get(f"/api/cleanup/{plan_id}")
    body = res.json()
    assert body["backupState"] == "done"
    assert body["approvalState"] == "approved"


def test_cleanup_approve_without_checking_the_checklist_is_rejected():
    plan_id = "plan-cleanup-11"
    res = client.post(f"/api/cleanup/{plan_id}/approval", json={"action": "approve"})
    assert res.status_code == 400
    assert client.get(f"/api/cleanup/{plan_id}").json()["approvalState"] == "pending"

    res_explicit_false = client.post(f"/api/cleanup/{plan_id}/approval", json={"action": "approve", "checked": False})
    assert res_explicit_false.status_code == 400


def test_cleanup_backup_fails_first_then_succeeds_on_retry():
    plan_id = "plan-cleanup-02"
    first = client.post(f"/api/cleanup/{plan_id}/backup")
    assert first.status_code == 200 and first.json()["backupState"] == "failed"
    second = client.post(f"/api/cleanup/{plan_id}/backup")
    assert second.status_code == 200 and second.json()["backupState"] == "done"
    third = client.post(f"/api/cleanup/{plan_id}/backup")
    assert third.status_code == 200 and third.json()["backupState"] == "done"


def test_cleanup_approval_defaults_to_initial_context_and_not_held():
    res = client.get("/api/cleanup/plan-cleanup-03/approval")
    assert res.status_code == 200
    body = res.json()
    assert body["held"] is False
    assert body["deleteSection"][0]["label"] == "삭제"


def test_cleanup_approval_retry_context_differs_from_initial():
    initial = client.get("/api/cleanup/plan-cleanup-04/approval", params={"context": "initial"}).json()
    retry = client.get("/api/cleanup/plan-cleanup-04/approval", params={"context": "retry"}).json()
    assert initial["deleteSection"][0]["label"] == "삭제"
    assert retry["deleteSection"][0]["label"] == "삭제 재시도"


def test_cleanup_hold_then_resume_round_trips_through_held_flag():
    plan_id = "plan-cleanup-05"
    held = client.post(f"/api/cleanup/{plan_id}/approval", json={"action": "hold"})
    assert held.status_code == 200 and held.json()["held"] is True
    resumed = client.post(f"/api/cleanup/{plan_id}/approval", json={"action": "resume"})
    assert resumed.status_code == 200 and resumed.json()["held"] is False


def test_cleanup_approval_rejects_an_unknown_action():
    res = client.post("/api/cleanup/plan-cleanup-06/approval", json={"action": "delete-everything"})
    assert res.status_code == 400


def test_cleanup_result_lists_rows_with_a_failure():
    res = client.get("/api/cleanup/plan-cleanup-07/result")
    assert res.status_code == 200
    statuses = {row["resource"]: row["status"] for row in res.json()["rows"]}
    assert "삭제 실패" in statuses["연결 디스크 (EBS)"]


def test_cleanup_result_rds_confirms_after_enough_polls():
    plan_id = "plan-cleanup-10"

    def rds_status():
        rows = client.get(f"/api/cleanup/{plan_id}/result").json()["rows"]
        return next(r["status"] for r in rows if r["resource"] == "RDS")

    assert rds_status() == "삭제 확인 중"
    assert rds_status() == "삭제 확인 중"
    assert rds_status() == "삭제 확인 완료"


def test_cleanup_retry_review_lists_only_the_failed_resource():
    res = client.get("/api/cleanup/plan-cleanup-08/retry-review")
    assert res.status_code == 200
    body = res.json()
    assert [r["resource"] for r in body["retryRows"]] == ["연결 디스크 (EBS)"]


def test_cleanup_ebs_resolves_only_after_a_retry_approval():
    plan_id = "plan-cleanup-12"

    def ebs_status():
        rows = client.get(f"/api/cleanup/{plan_id}/result").json()["rows"]
        return next(r["status"] for r in rows if r["resource"] == "연결 디스크 (EBS)")

    before = ebs_status()
    assert "삭제 실패" in before

    retry_approve = client.post(
        f"/api/cleanup/{plan_id}/approval", json={"action": "approve", "checked": True}, params={"context": "retry"},
    )
    assert retry_approve.status_code == 200

    after = ebs_status()
    assert after == "삭제 확인 완료"


def test_cleanup_retry_context_text_reflects_rds_confirmation():
    plan_id = "plan-cleanup-13"
    before = client.get(f"/api/cleanup/{plan_id}/approval", params={"context": "retry"}).json()
    excluded = next(line["value"] for line in before["deleteSection"] if line["label"] == "재시도 제외")
    assert "RDS 확인 중" in excluded

    for _ in range(3):
        client.get(f"/api/cleanup/{plan_id}/result")

    after = client.get(f"/api/cleanup/{plan_id}/approval", params={"context": "retry"}).json()
    excluded_after = next(line["value"] for line in after["deleteSection"] if line["label"] == "재시도 제외")
    assert "RDS 삭제 확인 완료" in excluded_after

    review = client.get(f"/api/cleanup/{plan_id}/retry-review").json()
    assert "RDS는 삭제 확인 완료라" in review["preserveNoteLines"][-1]


# `/api/cleanup/*`는 모의 응답만 돌려주고 실제 삭제·삭제 확인은 하지 않는다(D-069 ①). 화면 문구가 스텁 응답을
# 실제 처리처럼 읽히게 하지 않도록, 금지된 표현이 정리 화면 소스에 다시 들어오지 않는지 정적으로 고정한다.
@pytest.mark.parametrize("phrase", ["실제 삭제 확인", "삭제가 실제로 끝났는지"])
def test_cleanup_page_does_not_present_the_stub_as_a_real_deletion_check(phrase):
    from pathlib import Path

    page = Path(__file__).resolve().parents[3] / "frontend" / "src" / "legacy" / "pages" / "Cleanup" / "CleanupPage.tsx"
    assert phrase not in page.read_text(encoding="utf-8")


# ---- #200 2차 자동 리뷰 ②: 비동기 정리의 「실행 중」을 화면이 끝까지 다시 묻는다 ----

def test_the_cleanup_result_carries_an_explicit_running_flag(engine_mode):
    pid = "plan-running-1"
    client.get(f"/api/cleanup/{pid}")
    assert client.get(f"/api/cleanup/{pid}/result").json()["running"] is False
    s = engine_mode.cleanup.session(pid)
    s.running = True                                                  # 백그라운드 실행 중인 상태
    try:
        body = client.get(f"/api/cleanup/{pid}/result").json()
        assert body["running"] is True and any(r["status"] == "실행 중" for r in body["rows"])
    finally:
        s.running = False


FRONTEND_USE_CLEANUP = Path(__file__).resolve().parents[3] / "frontend" / "src" / "hooks" / "useCleanup.ts"


def test_the_cleanup_screen_keeps_polling_while_running_or_backing_up():
    text = FRONTEND_USE_CLEANUP.read_text(encoding="utf-8")
    result_poll = text.split("}, RESULT_POLL_INTERVAL_MS)", 1)[0].rsplit("useEffect(", 1)[1]
    assert "resultData.running" in result_poll and "'실행 중'" in result_poll and "'확인 중'" in result_poll
    assert "backupState !== 'loading'" in text and text.count("}, RESULT_POLL_INTERVAL_MS)") >= 2   # 백업 진행 중에도 계획을 다시 묻는다


# ---- #200 3차 자동 리뷰 ③·④·⑤: 실행 중 배너·조회 실패 뒤 재시도·배포 차단 계약 ----

def test_a_failed_poll_schedules_another_try():
    """조회가 한 번 실패해도 다음 조회를 예약한다 — 상태가 안 바뀌어 effect가 다시 돌지 않는 문제(#200 3차 ④)."""
    text = FRONTEND_USE_CLEANUP.read_text(encoding="utf-8")
    polls = [chunk.rsplit("useEffect(", 1)[1] for chunk in text.split("}, RESULT_POLL_INTERVAL_MS)")[:-1]]
    assert len(polls) >= 2
    for body in polls:
        catch = body.split(".catch(", 1)[1].split("\n", 1)[0]
        assert "setPollRetry" in catch, catch
    assert "pollRetry" in text.split("}, RESULT_POLL_INTERVAL_MS)")[1].split("]", 2)[0] + text.split("}, RESULT_POLL_INTERVAL_MS)")[1]


def test_the_result_banner_is_not_final_while_running():
    page = FRONTEND_CLEANUP_PAGE.read_text(encoding="utf-8")
    pending = page.split("const isPending =", 1)[1].split("\n  const", 1)[0]
    assert "data.running" in pending and "'실행 중'" in pending and "'확인 중'" in pending
    banner = page.split("const bannerTitle =", 1)[1].split("\n\n", 1)[0]
    assert banner.index("isRunning") < banner.index("정리를 마쳤어요")     # 실행 중이면 완료 문구보다 먼저 걸린다


def test_the_plan_screen_shows_a_backup_in_progress_and_blocks_another_click():
    """같은 계열 점검: 서버가 백그라운드로 백업 중(`backupState: loading`)인데 화면이 「백업 만들기」를 다시 누르게 두면 상태 표시가 어긋난다."""
    page = FRONTEND_CLEANUP_PAGE.read_text(encoding="utf-8")
    assert "backupState === 'loading' &&" in page
    busy = page.split("const isBusy =", 1)[1].split("\n", 1)[0]
    assert "backupState === 'loading'" in busy


def test_backend_reports_the_deploy_contract(monkeypatch):
    body = client.get("/api/backend").json()
    assert body["deploy_enabled"] is True and body["deploy_blocked_reason"] is None
    from server_guard.web_backend import DeployBackend, WebBackend
    monkeypatch.setattr(api_module, "BACKEND", WebBackend("aws", DeployBackend(None, disabled_reason="aws 모드 배포는 닫혀 있어요 — 복구 역할 준비 전")))
    body = client.get("/api/backend").json()
    assert body["deploy_enabled"] is False and "복구" in body["deploy_blocked_reason"]


def test_the_deploy_screen_follows_the_deploy_contract():
    page = FRONTEND_DEPLOY_PAGE.read_text(encoding="utf-8")
    approve_disabled = page.split("승인하고 만들기", 1)[0].rsplit("disabled=", 1)[1]
    assert "!backend.deployEnabled" in approve_disabled
    connect_disabled = page.split("onClick={onConnect}", 1)[0].rsplit("disabled=", 1)[1]
    assert "!backend.deployEnabled" in connect_disabled
    assert "승인하면 실제 AWS에 만들어요" not in page or "deployEnabled" in page.split("승인하면 실제 AWS에 만들어요", 1)[0].rsplit("{", 2)[-2]
    readiness = page.split('className="ps-deploy-readiness-title"', 1)[1].split('className="ps-deploy-readiness-stats"', 1)[0]
    assert "backend.deployBlockedReason &&" in readiness                 # 첫 화면(준비 상태)에서 닫힌 이유를 보인다


def test_analyze_reads_standard_pyproject_dependencies(tmp_path):
    root = tmp_path / "svc"
    root.mkdir()
    (root / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "svc"\nversion = "0"\ndependencies = ["fastapi>=0.1", "psycopg[binary]>=3"]\n', encoding="utf-8")
    body = client.post("/api/analyze", json={"folder": str(root)}).json()
    assert (body["profile"]["framework"], body["profile"]["needs"]["db_engine"]) == ("fastapi", "postgres")
    assert "db_instance" in [r["kind"] for r in json.loads(body["design_text"])["resources"]]


def test_analyze_reads_pyproject_next_to_requirements(tmp_path):
    root = tmp_path / "svc"
    root.mkdir()
    (root / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    (root / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "svc"\nversion = "0"\ndependencies = ["fastapi>=0.1", "psycopg[binary]>=3"]\n', encoding="utf-8")
    body = client.post("/api/analyze", json={"folder": str(root)}).json()
    assert (body["profile"]["framework"], body["profile"]["needs"]["db_engine"]) == ("fastapi", "postgres")


# ---- 설계 준비 응답의 예상 비용(D-121 ②, PR 2) ----
def test_prepare_returns_the_estimate_for_the_design_and_shows_it_in_the_request_text(project):
    analyzed = client.post("/api/analyze", json={"folder": str(project)}).json()
    design = json.loads(analyzed["design_text"])
    design["ttl_days"] = 5
    body = client.post("/api/design/prepare", json={"profile": analyzed["profile"], "design_text": json.dumps(design), "owner": "owner", "purpose": "시험"}).json()
    assert body["ok"] is True
    est = body["estimate"]
    assert est["region"] == "ap-southeast-2" and est["days"] == 5
    assert est["items"] and all(set(i) == {"kind", "label", "amount_usd"} for i in est["items"])
    assert isinstance(est["complete"], bool) and est["assumptions"]
    assert est["uncosted"] and "계산된 항목 소계 " in body["request_text"] and "계산 못 한 항목: DB" in body["request_text"]        # 이 설계에는 DB가 있어 단가가 없는 항목이 남는다
    assert "5일 계속 운영" in body["request_text"] and "예상 비용: 확인 전(⬜)" not in body["request_text"]
