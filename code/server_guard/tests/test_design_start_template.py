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
    assert tpl["download_path"] == "/api/design/start-template.json"
    assert tpl["stack_name"] == "sg-start-permissions"
    assert tpl["console_url"] == "https://ap-southeast-2.console.aws.amazon.com/cloudformation/home?region=ap-southeast-2#/stacks/create"
    res = client.get(tpl["download_path"])
    assert res.status_code == 200 and res.headers["content-type"].startswith("application/json")
    assert res.headers["content-disposition"] == 'attachment; filename="sg-start-permissions-template.json"'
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
    res = client.get("/api/design/start-template.json")
    assert res.status_code == 500 and "FileNotFoundError" in res.json()["detail"] and "/secret" not in res.text


def test_download_is_read_only_and_needs_no_login_state():
    """내려받기는 GET 한 번 — AWS를 부르지 않고 서버 상태를 바꾸지 않는다(같은 요청을 두 번 해도 같은 바이트)."""
    a, b = client.get("/api/design/start-template.json"), client.get("/api/design/start-template.json")
    assert a.status_code == b.status_code == 200 and a.content == b.content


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
    mapper = (REPO / "frontend/src/pages/Design/mapApiToDesignDocument.ts").read_text(encoding="utf-8")
    for field in ("prepared.start_template", "start_template_error", ".download_path", ".console_url", ".sha256", ".filename", ".stack_name"):
        assert field in mapper, field
    page = (REPO / "frontend/src/pages/Design/DesignPage.tsx").read_text(encoding="utf-8")
    mock = (REPO / "frontend/src/pages/Design/designDocument.mock.ts").read_text(encoding="utf-8")
    for text in (page, mapper, mock):                                          # 동작하지 않던 선택 카드(문구·데이터)는 없앤다
        assert "'직접 설정'" not in text and "iamOptions" not in text
    assert "download=" in page and 'target="_blank"' in page and 'rel="noopener noreferrer"' in page
