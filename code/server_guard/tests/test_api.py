"""프론트엔드용 JSON API(`api.py`) 시험 — 분석 → 설계서 거부/허용 → 게이트 판정까지 HTTP로.
로직은 `webapp.py`와 같은 함수를 그대로 쓰므로(`test_webapp.py`에서 이미 시험됨), 여기서는
HTTP 계층(요청·응답 모양, 상태 코드)만 확인한다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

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
FRONTEND_DEPLOY_PAGE = Path(__file__).resolve().parents[3] / "frontend" / "src" / "pages" / "Deploy" / "DeployPage.tsx"


def test_deploy_page_discloses_the_mock_response_in_all_three_spots():
    text = FRONTEND_DEPLOY_PAGE.read_text(encoding="utf-8")
    disclosure = "모의 응답 · 실제 AWS 미연결 · 게이트 미실행"
    assert text.count(disclosure) >= 3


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

    page = Path(__file__).resolve().parents[3] / "frontend" / "src" / "pages" / "Cleanup" / "CleanupPage.tsx"
    assert phrase not in page.read_text(encoding="utf-8")
