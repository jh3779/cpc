"""설계 화면의 「템플릿으로 설정」 — 설계를 준비할 때 시작용 IAM 템플릿을 **만들어** 내려받게 하는 시험(2026-12-04 소유자 지시
「템플릿도 분석과 설계하면서 만들어서 다운할 수 있게 해줘」).

이 기능이 보장하는 것: 설계 준비 응답(`/api/design/prepare`)이 저장소 생성기(`build_cfn_start_template.py`)가 정책 JSON에서 **지금** 만든
템플릿의 지문(SHA-256)·파일 이름·내려받기 주소·콘솔(스택 생성) 주소를 싣고, 내려받기(`/api/design/start-template.json`)는 그 지문과 같은
바이트를 첨부 파일로 준다. 템플릿은 커밋된 템플릿 파일과 같다(낡은 복사본이 아니다).
하지 않는 것: AWS 호출·스택 생성·관리자 자격 받기. 템플릿은 프로젝트마다 다르지 않다 — 실행 권한 범위가 정해져 있다(D-091).
**AWS가 이 템플릿으로 스택을 만들 수 있는지는 이 시험으로 알 수 없다 ⬜**(템플릿 자체의 실제 생성은 2026-11-30 ✅)."""
from __future__ import annotations

import hashlib
import pathlib
import re
import typing

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[3]
COMMITTED = REPO / "docs" / "02_technical-design" / "policies" / "CFN템플릿-시작용-v01.json"
client = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://localhost:5173"})


def _prepared(tmp_path):
    p = tmp_path / "shop-app"
    p.mkdir()
    (p / "requirements.txt").write_text("flask\n", encoding="utf-8")
    (p / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n", encoding="utf-8")
    analyzed = client.post("/api/analyze", json={"folder": str(p)}).json()
    res = client.post("/api/design/prepare", json={"profile": analyzed["profile"], "design_text": analyzed["design_text"]})
    assert res.status_code == 200 and res.json()["ok"]
    return res.json()


def test_prepare_makes_the_start_template_and_download_gives_the_same_bytes(tmp_path):
    tpl = _prepared(tmp_path)["start_template"]
    assert tpl["filename"] == "sg-start-permissions-template.json"
    assert tpl["download_path"] == f"/api/design/start-template.json?sha256={tpl['sha256']}"   # 내려받기는 보여 준 지문에 묶인다(#244 리뷰)
    assert tpl["stack_name"] == "sg-start-permissions"
    assert tpl["console_url"] == "https://ap-southeast-2.console.aws.amazon.com/cloudformation/home?region=ap-southeast-2#/stacks/create"
    res = client.get(tpl["download_path"])
    assert res.status_code == 200 and res.headers["content-type"].startswith("application/json")
    assert res.headers["content-disposition"] == 'attachment; filename="sg-start-permissions-template.json"'
    assert res.headers["cache-control"] == "no-store"
    assert hashlib.sha256(res.content).hexdigest() == tpl["sha256"]               # 화면이 보여 준 지문 = 내려받은 파일
    assert res.content.decode("utf-8") == COMMITTED.read_text(encoding="utf-8")   # 생성기가 지금 만든 것 = 커밋된 템플릿(낡지 않음)
    assert not re.search(r"\b\d{12}\b", res.content.decode("utf-8"))              # 계정 번호를 싣지 않는다(${AWS::AccountId})


def test_a_generator_failure_does_not_block_the_design(tmp_path, monkeypatch):
    """템플릿을 못 만들어도 설계 준비는 그대로 — 템플릿 칸만 사유 종류와 함께 비운다(경로·내용은 말하지 않는다)."""
    def broken():
        raise FileNotFoundError("/secret/path")
    monkeypatch.setattr(api, "generate_start_template", broken)
    prepared = _prepared(tmp_path)
    assert prepared["start_template"] is None and prepared["start_template_error"] == "FileNotFoundError"
    res = client.get("/api/design/start-template.json?sha256=" + "0" * 64)
    assert res.status_code == 500 and "FileNotFoundError" in res.json()["detail"] and "/secret" not in res.text


def test_download_is_read_only_and_needs_no_login_state(tmp_path):
    """내려받기는 GET 한 번 — AWS를 부르지 않고 서버 상태를 바꾸지 않는다(같은 요청을 두 번 해도 같은 바이트)."""
    path = _prepared(tmp_path)["start_template"]["download_path"]
    a, b = client.get(path), client.get(path)
    assert a.status_code == b.status_code == 200 and a.content == b.content


def test_download_refuses_bytes_that_differ_from_the_shown_fingerprint(tmp_path, monkeypatch):
    """#244 리뷰(TOCTOU): 설계 준비 뒤 정책이 바뀌어 다시 만든 템플릿이 화면의 지문과 다르면 내려주지 않는다(409 — 설계를 다시 준비)."""
    path = _prepared(tmp_path)["start_template"]["download_path"]
    monkeypatch.setattr(api, "generate_start_template", lambda: '{"changed": true}\n')
    res = client.get(path)
    assert res.status_code == 409 and "다시 준비" in res.json()["detail"]


@pytest.mark.parametrize("query", ["", "?sha256=", "?sha256=abc", "?sha256=" + "G" * 64, "?sha256=" + "A" * 64])
def test_download_needs_the_fingerprint_it_was_shown(query):
    """지문 없이·형식이 틀린 지문으로는 내려주지 않는다(소문자 16진수 64자리만)."""
    res = client.get("/api/design/start-template.json" + query)
    assert res.status_code in (400, 422) and res.headers["content-type"].startswith("application/json")   # 파일을 주지 않는다


def test_the_screen_reads_the_same_start_template_fields_as_the_server():
    """DEC-022: 서버 모델의 필드 이름이 화면 타입과 같고, 화면이 그 필드를 실제로 읽는다 — 어긋나면 버튼이 오류 없이 사라진다."""
    ts = (REPO / "frontend/src/lib/serverGuardApi.ts").read_text(encoding="utf-8")
    block = ts[ts.index("export type StartTemplateOut"):]
    block = block[:block.index("}")]
    assert set(api.StartTemplateOut.model_fields) == set(re.findall(r"^  (\w+)\??:", block, re.M))
    prep = ts[ts.index("export type PrepareResponse"):]
    prep = prep[:prep.index("}")]
    assert "start_template: StartTemplateOut | null" in prep and "start_template_error: string | null" in prep
    assert {"start_template", "start_template_error"} <= set(api.PrepareResponse.model_fields)
    mapper = (REPO / "frontend/src/legacy/pages/Design/mapApiToDesignDocument.ts").read_text(encoding="utf-8")
    for field in ("prepared.start_template", "start_template_error", ".download_path", ".console_url", ".sha256", ".filename", ".stack_name", ".tester_console_url"):
        assert field in mapper, field
    page = (REPO / "frontend/src/legacy/pages/Design/DesignPage.tsx").read_text(encoding="utf-8")
    mock = (REPO / "frontend/src/legacy/pages/Design/designDocument.mock.ts").read_text(encoding="utf-8")
    for text in (page, mapper, mock):                                          # 동작하지 않던 선택 카드(문구·데이터)는 없앤다
        assert "'직접 설정'" not in text and "iamOptions" not in text
    assert "download=" in page and 'target="_blank"' in page and 'rel="noopener noreferrer"' in page
    # #244 리뷰: 템플릿은 sg-tester 사용자·MFA 장치를 만들지 않는다 — 콘솔 링크보다 **먼저** 알린다(없으면 스택이 실패한다)
    setup = page[page.index("function StartTemplateSetup"):page.index("function DesignRail")]
    assert setup.index("sg-tester") < setup.index("AWS 콘솔에서 스택 만들기") and "MFA" in setup[:setup.index("AWS 콘솔에서 스택 만들기")]
    assert "만들지 않아요" in setup and "testerConsoleUrl" in setup
    # #244 리뷰: 서버가 템플릿을 못 만들면 커밋된 옛 파일을 대신 쓰라고 하지 않는다(정책·생성기 불일치일 수 있다)
    assert "대신 쓸 수 있어요" not in setup and "CFN템플릿-시작용-v01.json" not in setup and "스택을 만들지 마세요" in setup


def test_the_decision_is_recorded_in_the_decision_column():
    """#244 리뷰: D-094 ⑥은 표의 「결정」 칸에 있어야 한다(「되돌리는 방법」 칸이 아니라)."""
    row = next(l for l in (REPO / "docs/01_canonical/결정-기록.md").read_text(encoding="utf-8").splitlines() if l.startswith("| D-094 |"))
    cols = row.split(" | ")
    assert "⑥ **보탬 — 설계 화면에서 템플릿 내려받기" in cols[2] and "⑥" not in cols[6]
