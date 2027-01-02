"""#417 PoC 0안·1안 실행기. LLM은 가짜 객체로 대신한다(실제 호출 없음)."""
from __future__ import annotations

import contextlib
import copy
import fcntl
import io
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from server_guard import db_env, poc_measure, poc_runner
from server_guard.poc_fields import FIELD_NAMES, SKIPPED_DIRS, field
from server_guard.stack import analyze_stack


class FakeChat:
    model = "fake"

    def __init__(self, reply=None, error: BaseException | None = None) -> None:
        self.prompts: list[str] = []
        self.reply, self.error, self.record = reply or {"fields": {}}, error, []

    def json_call(self, prompt: str, *, strict: bool = False):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.reply


def _case(tmp_path: Path) -> Path:
    root = tmp_path / "case"
    root.mkdir()
    (root / "requirements.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
    (root / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    (root / ".env").write_text("TOKEN=do-not-send\n", encoding="utf-8")
    return root


def test_arm0_has_all_fields_and_no_llm(tmp_path):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000")
    assert tuple(record["fields"]) == FIELD_NAMES
    assert (record["arm"], record["llm_calls"], record["usage"]["calls"]) == (0, [], 0)


def test_arm1_calls_once_and_leaves_arm0_untouched(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    before, chat = copy.deepcopy(base), FakeChat()
    record = poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert base == before and record["arm"] == 1 and len(chat.prompts) == 1
    assert "do-not-send" not in chat.prompts[0]


def test_arm1_failure_keeps_rule_result(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    record = poc_runner.run_arm1(base, root, FakeChat(error=SystemExit("boom")), synthetic_case=True)
    assert record["run_status"] == "partial_failure"            # 규칙이 찾은 필드가 남아 있다
    assert record["fields"] == base["fields"]
    assert record["errors"][-1]["code"] == "llm_call_failed"


def test_arm1_rejects_value_without_real_evidence(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    reply = {"fields": {"version": {"status": "confirmed", "value": "3.12",
                                    "evidence": [{"path": "Dockerfile", "line_start": 1, "line_end": 1}]}}}
    assert poc_runner.run_arm1(base, root, FakeChat(reply), synthetic_case=True)["fields"]["version"] == base["fields"]["version"]


def test_record_is_never_overwritten(tmp_path):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000")
    path = poc_runner.write_record(tmp_path / "out", record)
    assert path.name == "01_arm0.json" and json.loads(path.read_text(encoding="utf-8")) == record
    with pytest.raises(FileExistsError):
        poc_runner.write_record(tmp_path / "out", record)


@pytest.mark.parametrize("line", [
    "spring.datasource.password=Zq9xV2mN7rT4",
    "ENV DB_PASSWORD Zq9xV2mN7rT4",
    '  "apiKey": "Zq9xV2mN7rT4",',
    "signingKey: Zq9xV2mN7rT4",
    "PGPASS=Zq9xV2mN7rT4",
    "mysql --dbpass Zq9xV2mN7rT4",
    "DATABASE_URL=postgres://app:p@Zq9xV2mN7rT4@db/x",
    "GIT=https://Zq9xV2mN7rT4@example.test/x",
    'headers = {"X-A": "Bearer Zq9xV2mN7rT4"}',
])
def test_secret_values_in_files_are_masked_before_sending(tmp_path, line):
    root = _case(tmp_path)
    (root / "Dockerfile").write_text(f"FROM python:3.12\n{line}\n", encoding="utf-8")
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    chat = FakeChat()
    poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert "=== Dockerfile ===" in chat.prompts[0] and "Zq9xV2mN7rT4" not in chat.prompts[0]


def test_accepted_llm_value_needs_evidence_in_a_sent_file(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    proof = [{"path": "requirements.txt", "line_start": 1, "line_end": 1}]
    reply = {"fields": {"version": {"status": "confirmed", "value": "3.12", "evidence": proof},
                        "port": {"status": "confirmed", "value": "8000", "evidence": proof},
                        "language": {"status": "confirmed", "value": "go", "evidence": proof},
                        "build_tool": {"status": "confirmed", "value": "pip", "evidence": [{**proof[0], "line_end": 99}]}}}
    record = poc_runner.run_arm1(base, root, FakeChat(reply), synthetic_case=True)
    assert record["fields"]["version"]["value"] == "3.12" and record["fields"]["version"]["reason"] == "llm"
    assert record["fields"]["language"] == base["fields"]["language"]          # 규칙 확정값은 덮지 않는다
    assert record["fields"]["port"] == base["fields"]["port"] and record["fields"]["build_tool"] == base["fields"]["build_tool"]
    assert sorted(e["field"] for e in record["errors"] if e["code"] == "llm_field_rejected") == ["build_tool", "language", "port"]


def test_no_call_is_made_on_a_server_with_login(tmp_path, monkeypatch):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    monkeypatch.setenv("SERVER_GUARD_WEB_AUTH", "github")
    chat = FakeChat()
    record = poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert not chat.prompts and record["errors"][-1]["code"] == "service_disabled"
    assert (record["run_status"], record["stop_reason"]) == ("partial_failure", "error")


@pytest.mark.parametrize("case_id", ["../x", ".hidden", "a/b", ""])
def test_record_names_cannot_leave_the_output_folder(tmp_path, case_id):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000")
    with pytest.raises(ValueError):
        poc_runner.write_record(tmp_path / "out", {**record, "case_id": case_id})


def test_a_start_command_with_a_secret_sign_from_the_llm_is_rejected(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    reply = {"fields": {"start_command": {"status": "confirmed", "value": {"argv": ["node", "s.js", "--token", "v"], "condition": "docker"},
                                          "evidence": [{"path": "main.py", "line_start": 1, "line_end": 1}]}}}
    assert poc_runner.run_arm1(base, root, FakeChat(reply), synthetic_case=True)["fields"]["start_command"] == base["fields"]["start_command"]


@pytest.mark.parametrize("name, text", [
    ("Dockerfile", 'FROM python:3.12\nos.environ["DB_PASSWORD"] = "Zq9xV2mN7rT4"\n'),
    ("pom.xml", "<server>\n  <password>Zq9xV2mN7rT4</password>\n</server>\n"),
    ("pom.xml", "<server>\n  <password>\n    Zq9xV2mN7rT4\n  </password>\n</server>\n"),
    ("main.py", 'from fastapi import FastAPI\napp = FastAPI()\nlogin(password, "Zq9xV2mN7rT4")\n'),
    ("main.py", 'from fastapi import FastAPI\napp = FastAPI()\nk = os.getenv("API_KEY", "Zq9xV2mN7rT4")\n'),
    ("main.py", 'from fastapi import FastAPI\napp = FastAPI()\nAPI_KEY = (\n    "Zq9xV2mN7rT4"\n)\n'),
    ("src/main/resources/application.yml", "secrets:\n  db:\n    value: Zq9xV2mN7rT4\n"),
    ("package.json", '{\n  "credentials": {\n    "a": "Zq9xV2mN7rT4"\n  }\n}\n'),
    ("main.py", 'from fastapi import FastAPI\napp = FastAPI()\nSECRET_KEY = \"\"\"\nZq9xV2mN7rT4\n\"\"\"\n'),
    ("src/main/resources/application.yml", "api_tokens:\n- Zq9xV2mN7rT4\n"),
    ("src/main/resources/application.yml", "password: |  # multi\n  Zq9xV2mN7rT4\n"),
    ("src/main/resources/application.yml", "- name: DB_PASSWORD\n  value: Zq9xV2mN7rT4\n"),
    ("src/main/resources/application.yml", "- value: Zq9xV2mN7rT4\n  name: DB_PASSWORD\n"),
    ("pom.xml", "<name>db.password</name>\n<value>Zq9xV2mN7rT4</value>\n"),
    ("main.py", 'from fastapi import FastAPI\napp = FastAPI()\npassword = load(1,\n"Zq9xV2mN7rT4")\n'),
    ("server.js", "const password = `\nZq9xV2mN7rT4\n`;\n"),
    ("Dockerfile", "FROM python:3.12\nRUN cat <<EOF > /etc/token\nZq9xV2mN7rT4\nEOF\n"),
    ("src/main/resources/application.yml", "password: # list\n- Zq9xV2mN7rT4\n"),
    ("server.js", "const token = // next line\n\"Zq9xV2mN7rT4\";\n"),
    ("src/main/resources/application.yml", "- name: DB_PASSWORD\n  description: db\n  value: Zq9xV2mN7rT4\n"),
    ("pom.xml", "<name>db.password</name>\n<description>db</description>\n<value>Zq9xV2mN7rT4</value>\n"),
    ("src/main/resources/application.yml", "name: DB_PASSWORD\nvalue: >-\n  Zq9xV2mN7rT4\n"),
])
def test_values_around_a_secret_name_are_not_sent(tmp_path, name, text):
    root = _case(tmp_path)
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    chat = FakeChat()
    poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert chat.prompts and "Zq9xV2mN7rT4" not in chat.prompts[0]


def test_masking_keeps_line_numbers_and_ordinary_lines(tmp_path):
    root = _case(tmp_path)
    (root / "Dockerfile").write_text('FROM python:3.12\nENV TOKEN=x\nEXPOSE 8000\n', encoding="utf-8")
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    chat = FakeChat()
    poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert "1: FROM python:3.12\n2: ENV TOKEN=<redacted>\n3: EXPOSE 8000" in chat.prompts[0]


def test_single_line_secrets_keep_the_rest_of_the_file(tmp_path):
    root = _case(tmp_path)
    (root / "package.json").write_text('{\n  "dependencies": {\n    "passport": "^0.7.0",\n    "express": "^5.0.0"\n  }\n}\n', encoding="utf-8")
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    chat = FakeChat()
    poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert '3:     "passport": "^0.7.0",\n4:     "express": "^5.0.0"' in chat.prompts[0]      # 버전은 비밀값이 아니다


def test_arm1_refuses_a_case_not_declared_synthetic(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    chat = FakeChat()
    for declared in (False, None, 1, "yes"):
        with pytest.raises(ValueError):
            poc_runner.run_arm1(base, root, chat, synthetic_case=declared)
    with pytest.raises(TypeError):
        poc_runner.run_arm1(base, root, chat)
    assert not chat.prompts


# ---- 결과 형식 초안(#459)과 맞추기 ----
def _connected(tmp_path: Path) -> Path:
    """redis 연결이 main.py 1번 줄에 있는 사례. DB를 확정하려면 근거 줄에 연결 코드나 설정이 있어야 한다."""
    root = _case(tmp_path)
    (root / "main.py").write_text('CACHE = "redis://cache:6379"\n', encoding="utf-8")
    return root


def _reply(name: str, item: dict) -> dict:
    return {"fields": {name: {"evidence": [{"path": "requirements.txt", "line_start": 1, "line_end": 1}], **item}}}


def test_arm1_record_uses_the_draft_spelling(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    record = poc_runner.run_arm1(base, root, FakeChat(), synthetic_case=True)
    assert record["model_config"] == "fake"
    failed = poc_runner.run_arm1(base, root, FakeChat(error=SystemExit("boom")), synthetic_case=True)
    assert failed["stop_reason"] == "error" and failed["errors"][-1]["code"] == "llm_call_failed"


@pytest.mark.parametrize("item", [
    {"status": "confirmed", "value": ["postgresql", "redis"]},
    {"status": "candidate", "candidates": [{"value": "postgresql"}, {"value": "redis"}]},
])
def test_arm1_db_answers_go_into_candidates_with_evidence(tmp_path, item):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    got = poc_runner.run_arm1(base, root, FakeChat(_reply("db_candidates", item)), synthetic_case=True)["fields"]["db_candidates"]
    assert (got["status"], got["value"]) == ("candidate", None)               # 의존성 선언 줄로는 확정하지 못한다
    assert [c["value"] for c in got["candidates"]] == ["postgresql", "redis"]
    assert all(c["evidence"] == got["evidence"] for c in got["candidates"])


def test_every_candidate_entry_carries_an_evidence_key(tmp_path):
    root = tmp_path / "case"
    root.mkdir()
    (root / "package.json").write_text(
        '{"name": "a", "scripts": {"start": "node server.js"}, "dependencies": {"express": "4"}}\n', encoding="utf-8")
    (root / "server.js").write_text("require('express')().listen(3000)\n", encoding="utf-8")
    (root / "tsconfig.json").write_text("{}\n", encoding="utf-8")
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    assert base["fields"]["language"]["status"] == "candidate"
    assert all("evidence" in c for f in base["fields"].values() for c in f["candidates"])
    reply = {"fields": {"version": {"status": "candidate", "candidates": [{"value": "20"}],
                                    "evidence": [{"path": "package.json", "line_start": 1, "line_end": 1}]}}}
    record = poc_runner.run_arm1(base, root, FakeChat(reply), synthetic_case=True)
    assert record["fields"]["version"]["candidates"] == [{"value": "20", "evidence": record["fields"]["version"]["evidence"]}]


# ---- 독립 검토에서 재현한 것 ----
def test_arm1_ignores_evidence_whose_path_is_not_a_string(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    reply = {"fields": {"version": {"status": "confirmed", "value": "3.12",
                                    "evidence": [{"path": ["requirements.txt"], "line_start": 1, "line_end": 1}]}}}
    record = poc_runner.run_arm1(base, root, FakeChat(reply), synthetic_case=True)
    assert record["fields"]["version"] == base["fields"]["version"]


def _real_chat(tmp_path, monkeypatch, *codes, max_calls=10):
    """진짜 `llm_arm.Chat`에 가짜 전송만 끼운다(네트워크 없음). `codes`는 앞에서 실패할 HTTP 상태."""
    from server_guard import llm_arm
    remaining = list(codes)

    def fake_open(request, timeout):
        if remaining:
            raise llm_arm.urllib.error.HTTPError("u", remaining.pop(0), "busy", None, io.BytesIO(b"busy"))
        body = {"model": "m-1", "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                "choices": [{"message": {"content": "{\"fields\": {}}"}}]}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(llm_arm, "_open", fake_open)
    monkeypatch.setattr(llm_arm.time, "sleep", lambda seconds: None)
    return llm_arm.Chat("not-a-key", "m", audit_path=str(tmp_path / "audit.jsonl"), max_calls=max_calls)


def test_arm1_counts_every_request_including_retries(tmp_path, monkeypatch):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    record = poc_runner.run_arm1(base, root, _real_chat(tmp_path, monkeypatch, 429, 429, 429), synthetic_case=True)
    assert [call["status"] for call in record["llm_calls"]] == ["error", "error", "error", "ok"]
    assert record["usage"] == {"calls": 4, "input_tokens": None, "output_tokens": None, "cost_usd": None, "unmeasured_calls": 3,
                               "tool_calls": 0, "tool_calls_rejected": 0}
    assert record["run_status"] == "success" and record["stop_reason"] is None


def test_arm1_clean_call_is_fully_measured(tmp_path, monkeypatch):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    record = poc_runner.run_arm1(base, root, _real_chat(tmp_path, monkeypatch), synthetic_case=True)
    assert record["usage"] == {"calls": 1, "input_tokens": 10, "output_tokens": 2, "cost_usd": None, "unmeasured_calls": 0,
                               "tool_calls": 0, "tool_calls_rejected": 0}
    assert [(c["role"], c["status"], c["model_actual"]) for c in record["llm_calls"]] == [(None, "ok", "m-1")]


def test_arm1_call_cap_is_not_counted_as_a_request(tmp_path, monkeypatch):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    record = poc_runner.run_arm1(base, root, _real_chat(tmp_path, monkeypatch, max_calls=0), synthetic_case=True)
    assert (record["stop_reason"], record["usage"]["calls"], record["llm_calls"]) == ("calls", 0, [])


@pytest.mark.parametrize("files", [
    {"build.gradle": "implementation 'org.springframework.boot:spring-boot-starter-web'\n",
     "src/main/java/a/App.java": "@SpringBootApplication\nclass App {}\n", "Dockerfile": "FROM x\nCMD [\"java\", \"-jar\", \"app.jar\"]\n",
     "frontend/package.json": "{\"dependencies\": {\"express\": \"4\"}}\n", "frontend/server.js": "app.listen(3000)\n"},
    {"package.json": "{\"dependencies\": {\"express\": \"4\"}}\n", "server.js": "require('express')().listen(3000)\n",
     "Dockerfile": "FROM x\nCMD [\"java\", \"-jar\", \"app.jar\"]\n"},
])
def test_mixed_runtimes_do_not_confirm_language_or_framework(tmp_path, files):
    root = tmp_path / "case"
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    fields = poc_runner.run_arm0(root, case_id="01", commit="0000000")["fields"]
    assert all(fields[name]["status"] != "confirmed" for name in ("is_server", "language", "framework")), fields


@pytest.mark.parametrize("folder", ["test", "tests"])
def test_a_manifest_in_a_test_folder_is_not_another_runtime(tmp_path, folder):
    root = tmp_path / "case"
    for name, text in {"app/requirements.txt": "fastapi\n", "app/main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
                       f"{folder}/package.json": "{}\n", "Dockerfile": "FROM x\nCMD [\"uvicorn\", \"app.main:app\"]\n"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    fields = poc_runner.run_arm0(root, case_id="01", commit="0000000")["fields"]
    assert (fields["language"]["status"], fields["language"]["value"]) == ("confirmed", "python"), fields["language"]


@pytest.mark.parametrize("folder", sorted(SKIPPED_DIRS))
def test_the_built_in_rules_skip_the_same_folders_as_the_other_analyses(tmp_path, folder):
    root = tmp_path / "case"
    (root / folder).mkdir(parents=True)
    (root / folder / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (root / folder / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    fields = poc_runner.run_arm0(root, case_id="01", commit="0000000")["fields"]
    assert {fields[name]["status"] for name in ("is_server", "language", "framework")} == {"unknown"}, fields


def test_arm0_on_a_linked_root_records_every_field(tmp_path):
    link = tmp_path / "service"
    link.symlink_to(_case(tmp_path), target_is_directory=True)
    record = poc_runner.run_arm0(link, case_id="01", commit="0000000")
    assert {record["fields"][name]["reason"] for name in ("entry", "port")} == {"invalid_root"}
    assert record["run_status"] != "success"


# ---- 서비스 루트(#487 3번, `service_root_in`) ----
def _nested_case(tmp_path):
    """사례 폴더 안의 하위 폴더 서비스. 사례 폴더 바로 아래에는 다른 런타임의 파일이 있다."""
    case = tmp_path / "outer"
    (case / "services").mkdir(parents=True)
    _case(tmp_path).rename(case / "services" / "api")
    (case / "package.json").write_text('{"scripts": {"start": "node s.js"}, "dependencies": {"express": "4"}}\n', encoding="utf-8")
    return case


def test_both_arms_read_only_the_service_folder(tmp_path):
    case, chat = _nested_case(tmp_path), FakeChat(_reply("version", {"status": "confirmed", "value": "3.12"}))
    base = poc_runner.run_arm0(case, case_id="01", commit="0000000", service_root="services/api")
    record = poc_runner.run_arm1(base, case, chat, synthetic_case=True)
    assert (base["service_root"], record["service_root"]) == ("services/api", "services/api")
    assert (base["fields"]["language"]["value"], base["fields"]["framework"]["value"]) == ("python", "fastapi")
    assert record["fields"]["version"]["evidence"] == [{"path": "requirements.txt", "line_start": 1, "line_end": 1}]   # 서비스 루트 기준
    assert "fastapi" in chat.prompts[0] and "express" not in chat.prompts[0]


def test_the_record_never_keeps_the_absolute_path_of_the_service(tmp_path):
    case = _nested_case(tmp_path)
    for wanted, kept in ((case / "services" / "api", "services/api"), ("./services//api/", "services/api"), (case, "."), (".", ".")):
        record = poc_runner.run_arm0(case, case_id="01", commit="0000000", service_root=wanted)
        assert (record["service_root"], record["run_status"]) == (kept, "success")


@pytest.mark.parametrize("wanted", ["..", "../outer", "services/../services/api", "link/api", "none", "package.json", "/"])
def test_a_service_root_outside_the_case_or_behind_a_link_is_not_analyzed(tmp_path, wanted):
    case, chat = _nested_case(tmp_path), FakeChat()
    (case / "link").symlink_to(case / "services", target_is_directory=True)
    base = poc_runner.run_arm0(case, case_id="01", commit="0000000", service_root=wanted)
    record = poc_runner.run_arm1(base, case, chat, synthetic_case=True)
    for got in (base, record):
        assert (got["run_status"], got["stop_reason"], got["errors"]) == ("failure", "error", [{"code": "invalid_root", "path": None}])
        assert got["service_root"] is None                       # 받은 글자는 사례 밖의 경로일 수 있어 남기지 않는다
        assert {item["reason"] for item in got["fields"].values()} == {"invalid_root"}
    assert chat.prompts == []


def test_arm1_sends_nothing_when_the_service_folder_was_replaced_by_a_link(tmp_path):
    case, chat = _nested_case(tmp_path), FakeChat()
    base = poc_runner.run_arm0(case, case_id="01", commit="0000000", service_root="services/api")
    (case / "services" / "api").rename(tmp_path / "moved")
    (case / "services" / "api").symlink_to(tmp_path / "moved", target_is_directory=True)
    record = poc_runner.run_arm1(base, case, chat, synthetic_case=True)
    assert chat.prompts == [] and record["fields"] == base["fields"]
    assert (record["run_status"], record["stop_reason"], record["errors"][-1]["code"]) == ("partial_failure", "error", "invalid_root")


def test_a_case_path_that_goes_up_from_a_link_means_the_folder_the_system_opens(tmp_path):
    """`링크/../case`는 링크가 가리키는 폴더의 부모에서 찾는다. 글자만 줄이면 같은 이름의 다른 폴더를 분석한다."""
    (tmp_path / "far" / "inner").mkdir(parents=True)
    _case(tmp_path).rename(tmp_path / "far" / "case")
    (tmp_path / "case").mkdir()                                  # 글자만 줄였을 때 고르게 되는 폴더
    (tmp_path / "case" / "package.json").write_text('{"dependencies": {"express": "4"}}\n', encoding="utf-8")
    (tmp_path / "link").symlink_to(tmp_path / "far" / "inner", target_is_directory=True)
    given, chat = tmp_path / "link" / ".." / "case", FakeChat()
    base = poc_runner.run_arm0(given, case_id="01", commit="0000000")
    poc_runner.run_arm1(base, given, chat, synthetic_case=True)
    assert (base["run_status"], base["service_root"], base["fields"]["framework"]["value"]) == ("success", ".", "fastapi")
    assert "fastapi" in chat.prompts[0] and "express" not in chat.prompts[0]


def test_arm1_keeps_the_refusal_of_a_record_made_before_the_service_root(tmp_path):
    """예전 0안은 거절한 기록에도 `service_root: "."`, `stop_reason: null`을 남겼다. 그 뒤 폴더가 생겨도 LLM을 부르지 않는다."""
    base, chat = poc_runner.run_arm0(tmp_path / "case", case_id="01", commit="0000000"), FakeChat()
    base.update(service_root=".", stop_reason=None)
    record = poc_runner.run_arm1(base, _case(tmp_path), chat, synthetic_case=True)
    assert chat.prompts == [] and record["errors"] == [{"code": "invalid_root", "path": None}]
    assert (record["run_status"], record["stop_reason"], record["service_root"]) == ("failure", "error", None)


def test_one_analysis_refusing_its_input_does_not_stop_arm1(tmp_path):
    """분석 하나가 낸 `invalid_root`는 0안이 시작을 거절한 것이 아니다. 나머지 필드는 LLM에 묻는다."""
    root = _case(tmp_path)
    refused = {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    base, chat = poc_runner.run_arm0(root, case_id="01", commit="0000000", inspect_env=lambda _: refused), FakeChat()
    assert base["run_status"] == "success" and "invalid_root" in [error["code"] for error in base["errors"]]
    record = poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert len(chat.prompts) == 1 and (record["run_status"], record["service_root"], record["stop_reason"]) == ("success", ".", None)


def test_the_command_line_takes_the_service_folder(tmp_path):
    case, out = _nested_case(tmp_path), tmp_path / "out"
    poc_runner.main(["--case", "01", "--case-root", str(case), "--service-root", "services/api", "--commit", "c", "--out", str(out)])
    poc_runner.main(["--case", "02", "--case-root", str(case), "--commit", "c", "--out", str(out)])
    records = [json.loads((out / f"{case_id}_arm0.json").read_text(encoding="utf-8")) for case_id in ("01", "02")]
    assert [record["service_root"] for record in records] == ["services/api", "."]


def test_arm1_does_not_count_another_runs_requests_in_a_shared_audit_file(tmp_path, monkeypatch):
    from server_guard import llm_arm
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    chat = _real_chat(tmp_path, monkeypatch)
    other = llm_arm.Chat("not-a-key", "m", audit_path=chat.audit_path, max_calls=10)
    send, started = llm_arm._open, []

    def interleaved(request, timeout):
        if not started:                                  # 내 요청이 나가 있는 동안 다른 실행이 같은 프롬프트를 보낸다
            started.append(True)
            other.json_call(json.loads(request.data)["messages"][0]["content"])
        return send(request, timeout)

    monkeypatch.setattr(llm_arm, "_open", interleaved)
    record = poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert (record["usage"]["calls"], record["usage"]["input_tokens"], len(record["llm_calls"])) == (1, 10, 1)


def test_arm1_rejects_a_key_shaped_value_from_the_model(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    token = "AKIA" + "Q7" * 8                             # 키 형식만 흉내 낸 값
    assert poc_runner.valid_value("build_tool", "pip") and not poc_runner.valid_value("build_tool", token)
    assert not poc_runner.valid_value("env_names", [token]) and poc_runner.valid_value("env_names", ["API_TOKEN"])
    assert base["case_id"] == "01"


# ---- ① 스택 분석 함수를 끼우는 자리 ----
def _stack(**items):
    base = {"is_server": field("confirmed", True, [{"path": "main.py", "line_start": 2, "line_end": 2}]),
            "language": field("confirmed", "python", [{"path": "requirements.txt", "line_start": 1, "line_end": 1}]),
            "version": field("confirmed", "3.12", [{"path": "Dockerfile", "line_start": 1, "line_end": 1}]),
            "framework": field("confirmed", "fastapi", [{"path": "requirements.txt", "line_start": 1, "line_end": 1}])}

    def inspect_stack(_root):
        return {"fields": {**base, **items}, "errors": []}
    return inspect_stack


def test_arm0_takes_the_four_stack_fields_from_the_injected_function(tmp_path, monkeypatch):
    def not_called(_root):
        raise AssertionError("the built-in rules must not run when a stack function is given")

    monkeypatch.setattr(poc_runner, "analyze_rules", not_called)
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=_stack())
    assert tuple(record["fields"]) == FIELD_NAMES and record["run_status"] == "success"
    assert {name: record["fields"][name]["value"] for name in poc_runner.STACK_FIELDS} == {
        "is_server": True, "language": "python", "version": "3.12", "framework": "fastapi"}
    assert record["fields"]["version"]["evidence"] == [{"path": "Dockerfile", "line_start": 1, "line_end": 1}]


def test_arm0_without_a_stack_function_keeps_the_built_in_rules(tmp_path):
    fields = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000")["fields"]
    assert (fields["language"]["value"], fields["version"]["reason"]) == ("python", "not_implemented")


@pytest.mark.parametrize("name,item", [
    ("is_server", field("confirmed", False, [{"path": "main.py", "line_start": 1, "line_end": 1}])),
    ("is_server", field("candidate", candidates=[{"value": True, "evidence": []}, {"value": False, "evidence": []}], reason="mixed_runtimes")),
    ("version", field("confirmed", "20.11.1")), ("version", field("confirmed", "17")), ("version", field("confirmed", "21-ea")),
    ("version", field("confirmed", ">=3.11,<3.13")), ("version", field("confirmed", "^20 || ^22")), ("version", field("confirmed", "lts/iron")),
    ("version", field("confirmed", "~=3.12")), ("version", field("confirmed", "~20.11.0")), ("version", field("confirmed", "!=3.9.*,>=3.8")),
    ("version", field("confirmed", "lts/*")), ("version", field("confirmed", "3" * 32)),
    ("version", field("candidate", candidates=[{"value": "3.11", "evidence": []}, {"value": "3.12", "evidence": []}], reason="conflicting_evidence")),
    ("language", field("candidate", candidates=[{"value": "javascript", "evidence": []}, {"value": "typescript", "evidence": []}],
                       reason="tsconfig_present")),
    ("framework", field("not_applicable", reason="no_framework")),
])
def test_arm0_keeps_every_ordinary_stack_value(tmp_path, name, item):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=_stack(**{name: item}))
    assert record["fields"][name] == item and record["run_status"] == "success"


_KEY_SHAPED = "AKIA" + "Q7" * 8                          # 키 형식만 흉내 낸 값(실제 키가 아니다)


@pytest.mark.parametrize("name,value", [
    ("is_server", "true"), ("is_server", 1), ("is_server", 0), ("is_server", "yes"), ("is_server", [True]),
    ("version", 3.12), ("version", 3), ("version", True), ("version", ""), ("version", " "), ("version", "3.12\nextra"),
    ("version", "/usr/local/bin/python3.12"), ("version", "~/.pyenv/versions/3.12"), ("version", "C:\\Python312"),
    ("version", "3" * 33), ("version", "3.12/"), ("version", "a//b"), ("version", "~/3.12"), ("version", "..\\3.12"),
    ("version", "3.12 "), ("version", _KEY_SHAPED), ("version", "3.12; rm -rf x"), ("version", "$(cat x)"), ("version", ["3.12"]),
    ("language", True), ("language", "java script"), ("language", _KEY_SHAPED), ("framework", "/opt/framework"), ("framework", 5),
])
@pytest.mark.parametrize("as_candidate", [False, True])
def test_arm0_drops_a_stack_value_of_the_wrong_shape(tmp_path, name, value, as_candidate):
    item = field("candidate", candidates=[{"value": value, "evidence": []}], reason="x") if as_candidate else field("confirmed", value)
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=_stack(**{name: item}))
    assert (record["fields"][name]["status"], record["fields"][name]["reason"]) == ("unknown", "stack_analysis_failed")
    assert {"code": "stack_analysis_failed", "path": None} in record["errors"] and record["run_status"] == "success"
    assert _KEY_SHAPED not in json.dumps(record)
    untouched = [other for other in poc_runner.STACK_FIELDS if other != name]
    assert all(record["fields"][other]["status"] == "confirmed" for other in untouched)


def test_arm0_keeps_the_other_analyses_when_the_stack_function_fails(tmp_path):
    def boom(_root):
        raise ValueError("opened /private/x")

    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=boom)
    assert all(record["fields"][name]["reason"] == "stack_analysis_failed" for name in poc_runner.STACK_FIELDS)
    assert record["run_status"] == "success" and "/private/x" not in json.dumps(record)
    assert tuple(record["fields"]) == FIELD_NAMES and record["fields"]["env_names"]["reason"] == "not_implemented"


def test_arm0_does_not_add_its_own_rules_on_top_of_the_injected_stack(tmp_path):
    """런타임이 섞인 저장소를 낮추는 규칙과 `tsconfig.json` 후보 규칙은 끼운 함수의 몫이다. 실행기가 그 결과를 다시 고치지 않는다."""
    root = _case(tmp_path)
    (root / "package.json").write_text("{}\n", encoding="utf-8")
    (root / "tsconfig.json").write_text("{}\n", encoding="utf-8")
    assert poc_runner.run_arm0(root, case_id="01", commit="0000000")["fields"]["language"]["status"] == "candidate"
    record = poc_runner.run_arm0(root, case_id="01", commit="0000000", inspect_stack=_stack())
    assert (record["fields"]["language"]["status"], record["fields"]["language"]["value"]) == ("confirmed", "python")


_EV = {"path": "Dockerfile", "line_start": 1, "line_end": 1}
_ODD = [1, 0, "x", 3.5, True, {"path": "main.py"}, [1], [None], [["a"]], [{"path": 5}], [{"line_start": "1"}]]


def _odd_version(where, odd):
    if where == "field":
        return odd
    item = field("confirmed", "3.12", [dict(_EV)])
    if where == "evidence":
        item["evidence"] = odd
    elif where == "candidates":
        item.update(status="candidate", value=None, candidates=odd, reason="conflicting_evidence")
    elif where == "candidate_evidence":
        item.update(status="candidate", value=None, candidates=[{"value": "3.12", "evidence": odd}], reason="conflicting_evidence")
    else:
        item[where] = odd
    return item


@pytest.mark.parametrize("where", ["field", "status", "value", "reason", "evidence", "candidates", "candidate_evidence"])
@pytest.mark.parametrize("odd", _ODD, ids=repr)
def test_a_malformed_stack_field_never_takes_the_other_three_with_it(tmp_path, where, odd):
    """한 필드의 어느 자리가 틀린 모양이어도 영향은 그 필드에서 끝난다. 함수 호출은 성공했으므로 읽은 판정을 버리지 않는다."""
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000",
                                 inspect_stack=_stack(version=_odd_version(where, odd)))
    assert {name: record["fields"][name]["status"] for name in ("is_server", "language", "framework")} == dict.fromkeys(
        ("is_server", "language", "framework"), "confirmed"), record["fields"]
    assert record["fields"]["version"]["status"] in ("confirmed", "candidate", "unknown")
    json.dumps(record)


class _Raising(dict):
    """읽으려 하면 예외를 내는 값. 끼우는 함수는 임의의 코드라서 사전처럼 보이는 다른 객체를 돌려줄 수 있다."""

    def get(self, *_args):
        raise RuntimeError("opened /private/x")


def test_a_field_that_raises_when_read_fails_only_itself(tmp_path):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000",
                                 inspect_stack=_stack(version=_Raising(status="confirmed", value="3.12")))
    assert [name for name in poc_runner.STACK_FIELDS if record["fields"][name]["status"] != "confirmed"] == ["version"]
    assert record["fields"]["version"]["reason"] == "stack_analysis_failed" and "/private/x" not in json.dumps(record)


class _RaisingFor(dict):
    """정한 키를 꺼낼 때만 예외를 내는 사전."""

    def __init__(self, data, key):
        super().__init__(data)
        self._key = key

    def get(self, key, default=None):
        if key == self._key:
            raise ValueError("opened /private/x")
        return super().get(key, default)


def test_arm0_returns_its_record_when_taking_one_stack_field_out_raises(tmp_path):
    """필드 사전에서 버전을 꺼내는 순간 예외가 나도 0안은 결과를 돌려주고, 나머지 판정과 시작 명령 자리는 그대로다."""
    def inspect_stack(root):
        return {"fields": _RaisingFor(_stack()(root)["fields"], "version"), "errors": []}

    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=inspect_stack)
    (tmp_path / "again").mkdir()
    plain = poc_runner.run_arm0(_case(tmp_path / "again"), case_id="01", commit="0000000", inspect_stack=_stack())
    assert [name for name in poc_runner.STACK_FIELDS if record["fields"][name]["status"] != "confirmed"] == ["version"]
    assert record["fields"]["version"]["reason"] == "stack_analysis_failed" and record["run_status"] == "success"
    others = [name for name in FIELD_NAMES if name != "version"]
    assert {name: record["fields"][name] for name in others} == {name: plain["fields"][name] for name in others}
    assert "/private/x" not in json.dumps(record)


def test_arm0_returns_its_record_when_reading_one_error_entry_raises(tmp_path):
    def inspect_stack(root):
        return {"fields": _stack()(root)["fields"],
                "errors": [{"code": "parse_error", "path": "a.toml"}, _RaisingFor({"code": "io_error", "path": "b.toml"}, "path")]}

    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=inspect_stack)
    assert all(record["fields"][name]["status"] == "confirmed" for name in poc_runner.STACK_FIELDS), record["fields"]
    assert {"code": "parse_error", "path": "a.toml"} in record["errors"]
    assert record["errors"].count({"code": "stack_analysis_failed", "path": None}) == 1 and record["run_status"] == "success"
    assert "/private/x" not in json.dumps(record)


@pytest.mark.parametrize("where", ["evidence", "candidate_evidence"])
@pytest.mark.parametrize("odd", [1, "x", 3.5, True, {"path": "main.py"}], ids=repr)
def test_evidence_that_is_not_a_list_fails_that_field(tmp_path, where, odd):
    """근거 자리에 목록이 아닌 것이 오면 「근거 없음」으로 읽지 않는다. 그 필드를 실패로 적는다."""
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000",
                                 inspect_stack=_stack(version=_odd_version(where, odd)))
    assert (record["fields"]["version"]["status"], record["fields"]["version"]["reason"]) == ("unknown", "stack_analysis_failed")
    assert {"code": "stack_analysis_failed", "path": None} in record["errors"] and record["run_status"] == "success"


@pytest.mark.parametrize("errors", [5, "x", [1], [None], [{"code": 5}], [{}], {"code": "parse_error"}], ids=repr)
def test_a_malformed_error_list_does_not_discard_the_stack_fields(tmp_path, errors):
    def inspect_stack(root):
        return {"fields": _stack()(root)["fields"], "errors": errors}

    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=inspect_stack)
    assert all(record["fields"][name]["status"] == "confirmed" for name in poc_runner.STACK_FIELDS), record["fields"]
    assert record["errors"].count({"code": "stack_analysis_failed", "path": None}) == 1 and record["run_status"] == "success"
    json.dumps(record)


def test_a_bad_field_and_a_bad_error_list_are_reported_once(tmp_path):
    def inspect_stack(root):
        return {"fields": _stack(version=field("confirmed", 3.12))(root)["fields"], "errors": [1, None, {"code": "parse_error", "path": "a.toml"}]}

    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=inspect_stack)
    assert record["errors"].count({"code": "stack_analysis_failed", "path": None}) == 1
    assert {"code": "parse_error", "path": "a.toml"} in record["errors"]
    assert [name for name in poc_runner.STACK_FIELDS if record["fields"][name]["status"] != "confirmed"] == ["version"]


@pytest.mark.parametrize("result", [None, 5, [], {"fields": 5}, {"fields": None}, {"errors": []}], ids=repr)
def test_a_result_without_fields_fails_all_four(tmp_path, result):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000", inspect_stack=lambda root: result)
    assert all(record["fields"][name]["reason"] == "stack_analysis_failed" for name in poc_runner.STACK_FIELDS)
    assert record["run_status"] == "success"


# ---- 결과 기록 형식(PoC-결과기록-형식) 1·2절과 맞추기 ----
def _arm1(tmp_path, chat, root=None, **kwargs):
    root = root or _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000", **kwargs)
    return base, poc_runner.run_arm1(base, root, chat, synthetic_case=True)


def _empty_case(tmp_path):
    """규칙이 아무 필드도 정하지 못하지만 보낼 파일은 있는 사례."""
    root = tmp_path / "empty"
    root.mkdir()
    (root / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    return root


def test_arm0_that_ends_normally_is_a_success_even_with_tool_errors(tmp_path):
    root = _case(tmp_path)
    (root / "package.json").write_text("{ broken\n", encoding="utf-8")
    record = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    assert record["errors"] and (record["run_status"], record["stop_reason"]) == ("success", None)


def test_both_arms_report_that_they_use_no_tools(tmp_path):
    for record in _arm1(tmp_path, FakeChat()):
        assert (record["usage"]["tool_calls"], record["usage"]["tool_calls_rejected"]) == (0, 0)


@pytest.mark.parametrize("make_root,expected", [(_case, "partial_failure"), (_empty_case, "failure")])
def test_a_stopped_arm1_is_judged_by_what_is_left(tmp_path, make_root, expected):
    base, record = _arm1(tmp_path, FakeChat(error=SystemExit("boom")), make_root(tmp_path))
    assert record["fields"] == base["fields"]
    assert any(item["status"] != "unknown" for item in base["fields"].values()) is (expected == "partial_failure")
    assert (record["run_status"], record["stop_reason"]) == (expected, "error")


@pytest.mark.parametrize("reply", [[], {"fields": 5}, {"answer": {}}, "x"], ids=repr)
def test_an_answer_of_the_wrong_shape_uses_the_shared_error_code(tmp_path, reply):
    chat = FakeChat()
    chat.reply = reply
    _, record = _arm1(tmp_path, chat)
    assert record["errors"][-1]["code"] == "invalid_answer"
    assert (record["run_status"], record["stop_reason"]) == ("partial_failure", "error")


def _respond(monkeypatch, body: bytes):
    from server_guard import llm_arm
    monkeypatch.setattr(llm_arm, "_open", lambda request, timeout: io.BytesIO(body))


@pytest.mark.parametrize("body,code,billed", [
    (json.dumps({"model": "m-1", "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                 "choices": [{"message": {"content": "not json"}}]}).encode(), "invalid_answer", True),
    (json.dumps({"model": "m-1", "usage": {}, "choices": []}).encode(), "invalid_answer", True),
    (json.dumps({"model": "m-1", "usage": {}, "choices": [{"message": {"content": "[" * 200_000}}]}).encode(), "invalid_answer", True),
    (b"<html>busy</html>", "llm_call_failed", None),              # 서버의 응답 자체를 읽지 못했다
    (b"[" * 200_000, "llm_call_failed", None),
])
def test_an_unreadable_answer_is_told_apart_from_an_unreadable_response(tmp_path, monkeypatch, body, code, billed):
    chat = _real_chat(tmp_path, monkeypatch)
    _respond(monkeypatch, body)
    _, record = _arm1(tmp_path, chat)
    assert record["errors"][-1]["code"] == code and record["stop_reason"] == "error"
    assert [(c["status"], c["billed"]) for c in record["llm_calls"]] == [("error", billed)]


_CALL_KEYS = ["call_id", "role", "status", "billed", "ts", "model_requested", "model_actual", "prompt_sha256", "usage", "elapsed_ms"]


def test_each_request_is_one_entry_with_only_the_agreed_keys(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch, 429)
    _, record = _arm1(tmp_path, chat)
    assert [list(call) for call in record["llm_calls"]] == [_CALL_KEYS] * 2
    assert [call["call_id"] for call in record["llm_calls"]] == chat.call_ids
    assert [(call["status"], call["billed"]) for call in record["llm_calls"]] == [("error", None), ("ok", True)]


def test_the_waiting_time_of_every_request_is_kept(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch, 429)
    _, record = _arm1(tmp_path, chat)
    assert [type(call["elapsed_ms"]) for call in record["llm_calls"]] == [int, int]      # 실패한 요청도 잰다


def test_waiting_for_the_body_of_an_error_is_counted_too(tmp_path, monkeypatch):
    from server_guard import llm_arm
    chat, answer, clock = _real_chat(tmp_path, monkeypatch), llm_arm._open, [0.0]

    class SlowBody(io.BytesIO):
        def read(self, *size):
            clock[0] += 2
            return super().read(*size)

    def busy_once(request, timeout):
        monkeypatch.setattr(llm_arm, "_open", answer)
        clock[0] += 0.125
        raise llm_arm.urllib.error.HTTPError("u", 429, "busy", None, SlowBody(b"busy"))
    monkeypatch.setattr(llm_arm, "_open", busy_once)
    monkeypatch.setattr(llm_arm.time, "perf_counter", lambda: clock[0])
    _, record = _arm1(tmp_path, chat)
    assert [(call["status"], call["elapsed_ms"]) for call in record["llm_calls"]] == [("error", 2125), ("ok", 0)]


def test_the_waiting_time_is_kept_when_there_is_no_audit_file(tmp_path, monkeypatch):
    monkeypatch.delenv("SG_LLM_AUDIT_LOG", raising=False)
    chat = _real_chat(tmp_path, monkeypatch)
    chat.audit_path = chat.max_calls = None
    _, record = _arm1(tmp_path, chat)
    assert [type(call["elapsed_ms"]) for call in record["llm_calls"]] == [int]


@pytest.mark.parametrize("parts, added", [({}, []), ({"build": lambda root: {"fields": {}}}, ["analyze_build_run"]),
                                          ({"inspect_env": lambda root: 1 / 0}, ["analyze_env_db"])])
def test_arm0_and_arm1_say_where_the_time_went(tmp_path, parts, added):
    """연결하지 않은 분석은 돌지 않아 적지 않는다. 연결한 분석은 실패해도 적는다."""
    zero, one = _arm1(tmp_path, FakeChat({"fields": {}}), **parts)
    names = ["analyze_start_command", "analyze_entry_port", "analyze_stack", *added]
    assert [row["module"] for row in zero["measurements"]["modules"]] == names
    assert [(row["module"], row["calls"]) for row in one["measurements"]["modules"]] == [(name, 1) for name in [*names, "llm"]]
    assert one["measurements"]["modules"][:-1] == zero["measurements"]["modules"]


@pytest.mark.parametrize("nothing_to_send, total, modules", [(False, 1111, [("llm", 1000.0)]), (True, 1, [])])
def test_the_total_time_of_arm1_covers_everything_around_the_model_call(tmp_path, monkeypatch, nothing_to_send, total, modules):
    """2안·3안의 전체 시간과 같은 범위다: 파일 고르기, 프롬프트 만들기, 모델 호출, 답 검사. 보낼 파일이 없어 묻지 않아도 쓴 시간은 적는다."""
    clock, chat = [0.0], FakeChat({"fields": {}})

    def slow(fn, seconds):
        def run(*args, **kwargs):
            clock[0] += seconds
            return fn(*args, **kwargs)
        return run
    monkeypatch.setattr(poc_measure, "time", SimpleNamespace(perf_counter=lambda: clock[0], process_time=lambda: 0.0))
    monkeypatch.setattr(poc_runner, "_select", slow((lambda *_: {}) if nothing_to_send else poc_runner._select, 0.001))
    monkeypatch.setattr(poc_runner, "_prompt", slow(poc_runner._prompt, 0.01))
    monkeypatch.setattr(poc_runner, "_shown_lines", slow(poc_runner._shown_lines, 0.1))
    monkeypatch.setattr(chat, "json_call", slow(chat.json_call, 1.0))
    zero, one = _arm1(tmp_path, chat)
    assert (zero["measurements"]["elapsed_ms"], one["measurements"]["elapsed_ms"]) == (0, total)
    assert [(row["module"], row["elapsed_ms"]) for row in one["measurements"]["modules"][len(zero["measurements"]["modules"]):]] == modules


@pytest.mark.parametrize("rules, asking, peak", [(128.0, 64.0, 128.0), (64.0, 128.0, 128.0), (128.0, None, 128.0), (None, 64.0, 64.0), (None, None, None)])
@pytest.mark.parametrize("nothing_to_send", [False, True])
def test_the_peak_memory_of_arm1_is_the_larger_of_its_two_steps(tmp_path, monkeypatch, nothing_to_send, rules, asking, peak):
    """0안의 규칙 분석과 1안의 나머지는 다른 프로세스에서 돈다. 모델에 묻지 않아도 규칙 분석이 쓴 메모리를 잃지 않는다."""
    root = _case(tmp_path)
    zero = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    zero["measurements"]["max_memory_mb"] = rules
    measure = poc_runner.measure
    monkeypatch.setattr(poc_runner, "measure", lambda *args: (lambda got, spent: (got, {**spent, "max_memory_mb": asking}))(*measure(*args)))
    if nothing_to_send:
        monkeypatch.setattr(poc_runner, "_select", lambda *_: {})
    one = poc_runner.run_arm1(zero, root, FakeChat({"fields": {}}), synthetic_case=True)
    assert (one["measurements"]["max_memory_mb"], zero["measurements"]["max_memory_mb"]) == (peak, rules)


def test_arm1_accepts_an_older_record_without_module_times(tmp_path):
    root = _case(tmp_path)
    zero = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    del zero["measurements"]["modules"]
    one = poc_runner.run_arm1(zero, root, FakeChat({"fields": {}}), synthetic_case=True)
    assert [row["module"] for row in one["measurements"]["modules"]] == ["llm"]


def test_a_request_the_server_refused_is_counted_but_not_billed(tmp_path, monkeypatch):
    _, record = _arm1(tmp_path, _real_chat(tmp_path, monkeypatch, 400))
    assert [(call["status"], call["billed"]) for call in record["llm_calls"]] == [("error", False)]
    assert record["usage"]["calls"] == 1


def _tamper(monkeypatch, change):
    """감사 파일에 줄을 쓰는 순간을 바꾼다. `change(f, entry, write)`."""
    from server_guard import llm_arm
    write = llm_arm._append_line
    monkeypatch.setattr(llm_arm, "_append_line", lambda f, entry: change(f, entry, write))


def test_a_request_without_a_completion_line_stays_as_unknown(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch)
    _tamper(monkeypatch, lambda f, entry, write: write(f, entry) if entry["status"] == "reserved" else None)
    _, record = _arm1(tmp_path, chat)
    (call,) = record["llm_calls"]
    assert (call["call_id"], call["status"], call["billed"], call["usage"]) == (chat.call_ids[0], "unknown", None, None)
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"], record["usage"]["input_tokens"]) == (1, 1, None)


@pytest.mark.parametrize("content", ['{"fields": {}}', "not json", "[" * 200_000], ids=["answer", "not_json", "too_deep"])
def test_a_finished_request_whose_last_line_was_not_written_is_an_audit_failure(tmp_path, monkeypatch, content):
    """요청은 끝났는데 완료·오류 줄을 쓰지 못했다. 답이 어땠는지와 상관없이 감사 실패다(공통 실행 함수 명세와 같은 코드)."""
    chat = _real_chat(tmp_path, monkeypatch)
    _respond(monkeypatch, json.dumps({"model": "m-1", "usage": {}, "choices": [{"message": {"content": content}}]}).encode())
    _tamper(monkeypatch, _lose({"ok", "error"}))
    _, record = _arm1(tmp_path, chat)
    assert record["errors"][-1]["code"] == "audit_failed" and record["stop_reason"] == "error"
    assert [call["status"] for call in record["llm_calls"]] == ["unknown"]


@pytest.mark.parametrize("cut", [False, True], ids=["not_written", "cut_off"])
def test_a_retryable_error_is_not_retried_when_its_line_cannot_be_written(tmp_path, monkeypatch, cut):
    chat = _real_chat(tmp_path, monkeypatch, 429)
    _tamper(monkeypatch, _lose({"error"}, cut=cut))
    _, record = _arm1(tmp_path, chat)
    assert len(chat.call_ids) == 1 and [call["status"] for call in record["llm_calls"]] == ["unknown"]
    assert [e["code"] for e in record["errors"]] == ["audit_bad_line"] * cut + ["audit_failed"]
    assert (record["run_status"], record["stop_reason"]) == ("partial_failure", "error")


@pytest.mark.parametrize("max_calls,stop,codes,sent", [
    (10, "error", ["audit_failed"], ["unknown", "ok"]),             # 재시도의 답이 앞 요청의 빠진 기록을 가리지 않는다
    (1, "calls", ["audit_failed", "llm_call_cap"], ["unknown"]),    # 상한에 닿은 사실도 남긴다 — 소유자 승인 뒤에만 다시 실행한다
], ids=["retry_succeeds", "cap_reached"])
def test_a_broken_audit_line_is_reported_next_to_what_else_happened(tmp_path, monkeypatch, max_calls, stop, codes, sent):
    """오류 줄이 오류 없이 깨진 채 남았다. 예약 줄은 있으므로 재시도하고 상한도 맞게 센다."""
    chat = _real_chat(tmp_path, monkeypatch, 429, max_calls=max_calls)
    _tamper(monkeypatch, lambda f, entry, write: _raw(f, b"{broken\n") if entry["status"] == "error" else write(f, entry))
    _, record = _arm1(tmp_path, chat)
    assert [call["status"] for call in record["llm_calls"]] == sent
    assert [e["code"] for e in record["errors"]] == ["audit_bad_line", *codes]
    assert (record["run_status"], record["stop_reason"]) == ("partial_failure", stop)


def _lose(statuses, *, cut=False):
    """이 상태의 줄을 쓰지 못하게 한다. `cut`이면 줄 앞부분만 남고 끊긴다."""
    def change(f, entry, write):
        if entry["status"] in statuses:
            if cut:
                _raw(f, json.dumps(entry).encode()[:20])
            raise OSError("disk full")
        write(f, entry)
    return change


def test_a_start_position_that_could_not_be_read_does_not_blame_this_run(tmp_path, monkeypatch):
    """시작할 때만 감사 파일을 열지 못했다. 앞선 실행의 깨진 줄을 이번 실행의 것으로 세지 않는다."""
    chat = _real_chat(tmp_path, monkeypatch)
    Path(chat.audit_path).write_bytes(b'{"status": "ok", "call_\n[1]\n')
    real, opened = poc_runner._audit_file, []

    def flaky(path):
        opened.append(path)
        if len(opened) == 1:
            raise PermissionError(path)
        return real(path)
    monkeypatch.setattr(poc_runner, "_audit_file", flaky)
    _, record = _arm1(tmp_path, chat)
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"], record["usage"]["input_tokens"]) == (1, 0, 10)
    assert not {"audit_bad_line", "audit_failed"} & {e["code"] for e in record["errors"]}


def test_a_request_whose_lines_are_all_lost_makes_the_count_unknown_even_without_a_start(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch)
    monkeypatch.setattr(poc_runner, "_audit_end", lambda chat: None)
    _tamper(monkeypatch, lambda f, entry, write: _raw(f, b"{broken\n"))
    _, record = _arm1(tmp_path, chat)
    assert record["usage"] == _UNCOUNTED and [call["status"] for call in record["llm_calls"]] == ["unknown"]
    assert record["errors"][-1]["code"] == "audit_failed"


def _raw(f, data: bytes):
    f.flush()
    with open(f.name, "ab") as handle:
        handle.write(data)


@pytest.mark.parametrize("bad", [b'{"status": "ok", "call_\n', b"[1]\n", b"5\n", b'{"status": "ok", "detail": "\xff"}\n'], ids=repr)
def test_each_unreadable_audit_line_of_this_run_is_counted_and_reported_once(tmp_path, monkeypatch, bad):
    def change(f, entry, write):
        write(f, entry)
        if entry["status"] == "ok":
            _raw(f, bad * 2)

    chat = _real_chat(tmp_path, monkeypatch)
    _tamper(monkeypatch, change)
    _, record = _arm1(tmp_path, chat)
    assert len(record["llm_calls"]) == 1
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"], record["usage"]["input_tokens"]) == (3, 2, None)
    assert [e for e in record["errors"] if e["code"] == "audit_bad_line"] == [{"code": "audit_bad_line", "path": None}]
    assert (record["run_status"], record["stop_reason"]) == ("success", None)


@pytest.mark.parametrize("left_by_another_run", [b'{"status": "ok", "call_\n[1]\n', b'{"status": "reserved", "call_'], ids=["lines", "cut_off"])
def test_unreadable_lines_written_before_this_run_are_not_mixed_in(tmp_path, monkeypatch, left_by_another_run):
    chat = _real_chat(tmp_path, monkeypatch)
    Path(chat.audit_path).write_bytes(left_by_another_run)
    _, record = _arm1(tmp_path, chat)
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"], record["usage"]["input_tokens"]) == (1, 0, 10)
    assert "audit_bad_line" not in [e["code"] for e in record["errors"]]


@pytest.mark.parametrize("measure", ["start", "end"])
def test_a_line_another_run_is_still_writing_is_not_counted_as_broken(tmp_path, monkeypatch, measure):
    """다른 실행이 잠금을 쥐고 한 줄을 쓰는 도중에 재도, 다 쓴 뒤의 파일을 본다."""
    chat = _real_chat(tmp_path, monkeypatch)
    path = Path(chat.audit_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    whole = json.dumps({"status": "ok", "call_id": "other", "prompt": "x" * 50}).encode() + b"\n"
    chat.call_ids.append("mine")
    with path.open("ab", buffering=0) as writer, ThreadPoolExecutor(1) as pool:
        fcntl.flock(writer.fileno(), fcntl.LOCK_EX)
        writer.write(whole[:20])
        waiting = pool.submit(poc_runner._audit_end, chat) if measure == "start" else pool.submit(poc_runner._attempts, chat, 0, 0, 0)
        threading.Event().wait(0.2)                              # `_real_chat`이 `time.sleep`을 없앴다
        writer.write(whole[20:])
        fcntl.flock(writer.fileno(), fcntl.LOCK_UN)
        got = waiting.result(timeout=5)
    assert got == (len(whole) if measure == "start" else ([], 0))


def test_a_line_separator_inside_a_prompt_does_not_split_the_audit_line(tmp_path, monkeypatch):
    """감사 기록은 한글을 그대로 적으므로 파일 속 U+2028·U+0085도 줄 안에 그대로 남는다. 줄은 `\\n`으로만 나눈다."""
    root = _case(tmp_path)
    (root / "Dockerfile").write_text("FROM python:3.12\n# a\u2028b\u0085c\n", encoding="utf-8")
    _, record = _arm1(tmp_path, _real_chat(tmp_path, monkeypatch), root)
    assert "audit_bad_line" not in [e["code"] for e in record["errors"]]
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"]) == (1, 0)


def test_a_usage_that_is_not_an_object_is_unmeasured(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch)
    _respond(monkeypatch, json.dumps({"model": "m-1", "usage": [1], "choices": [{"message": {"content": "{\"fields\": {}}"}}]}).encode())
    _, record = _arm1(tmp_path, chat)
    assert record["llm_calls"][0]["usage"] is None and record["usage"]["unmeasured_calls"] == 1


# ---- 1안이 받는 값 ----
_PROOF = [{"path": "requirements.txt", "line_start": 1, "line_end": 1}]
_CONNECTION = [{"path": "main.py", "line_start": 1, "line_end": 1}]                            # `_connected`의 redis 연결


@pytest.mark.parametrize("name", [name for name in FIELD_NAMES if name not in ("is_server", "language", "framework")])
def test_not_applicable_is_taken_only_for_the_build_command(tmp_path, name):
    chat = FakeChat(_reply(name, {"status": "not_applicable"}))
    base, record = _arm1(tmp_path, chat)
    assert base["fields"][name]["status"] in ("unknown", "candidate")
    if name == "build_command":
        assert (record["fields"][name]["status"], record["fields"][name]["reason"]) == ("not_applicable", "llm")
    else:
        assert record["fields"][name] == base["fields"][name]
        assert {"code": "llm_field_rejected", "path": None, "field": name} in record["errors"]


def test_a_record_that_utf8_cannot_hold_is_still_saved(tmp_path):
    record = poc_runner.run_arm0(_case(tmp_path), case_id="01", commit="0000000") | {"commit": "끝\ud800"}
    assert json.loads(poc_runner.write_record(tmp_path / "out", record).read_text(encoding="utf-8")) == record


def test_the_prompt_explains_only_the_asked_fields(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM python:3.12\nEXPOSE 8000\n", encoding="utf-8")
    base = poc_runner.run_arm0(tmp_path, case_id="x", commit="c")
    base["fields"]["port"] = {"status": "confirmed", "value": 8000, "candidates": [], "evidence": [], "reason": None}
    chat = FakeChat({"fields": {}})
    poc_runner.run_arm1(base, tmp_path, chat, synthetic_case=True)
    rules = chat.prompts[0].split("\n필드 기준\n")[1].split("\n\n=== ")[0]
    assert "- db_candidates: " in rules and "PostgreSQL은 postgres로 적는다" in rules
    assert "- port: " not in rules                                       # 규칙이 확정한 필드는 묻지 않는다


def test_the_prompt_allows_not_applicable_only_for_the_build_command(tmp_path):
    chat = FakeChat()
    _arm1(tmp_path, chat)
    assert "not_applicable은 build_command에만" in chat.prompts[0]


_COMMAND = {"argv": ["node", "server.js"], "condition": "docker"}


@pytest.mark.parametrize("option", [_COMMAND, {"value": _COMMAND}], ids=["flat", "nested"])
def test_start_command_candidates_use_the_tool_shape(tmp_path, option):
    _, record = _arm1(tmp_path, FakeChat(_reply("start_command", {"status": "candidate", "candidates": [option]})))
    assert record["fields"]["start_command"]["candidates"] == [{**_COMMAND, "evidence": _PROOF}]


def _command(*argv):
    return {"status": "confirmed", "value": {"argv": list(argv), "condition": "docker"}}


_NEW_PATHS = [
    ("start_command", _command("node", "C:/work/service/server.js"), False), ("start_command", _command("node", "--config=d:/c.json", "s.js"), False),
    ("start_command", _command("gcc", "-IC:/work/x"), False), ("start_command", _command("node", "s.js", "--api=http://127.0.0.1:80/x"), True),
    ("start_command", _command("java", "-Dspring.config.location=file:/app/a.yml", "-jar", "a.jar"), True),
    ("entry", {"status": "confirmed", "value": "C:/work/server.js"}, False), ("version", {"status": "confirmed", "value": "C:/Python312"}, False),
    ("build_command", {"status": "confirmed", "value": "make -C D:/work/app"}, False),
    ("start_command", _command("node", "/Users/dev/app/server.js"), False), ("start_command", _command("node", "/home/node/server.js"), False),
    ("start_command", _command("node", "~/server.js"), False), ("start_command", _command("node", "C:\\app\\server.js"), False),
    ("start_command", _command("node", "--config=/home/dev/c.json", "s.js"), False), ("start_command", _command("gcc", "-I/Users/dev/x"), False),
    ("start_command", _command("node", "/app/server.js"), True), ("start_command", _command("node", "apps/home/server.js"), True),
    ("start_command", _command("java", "-jar", "/opt/app/home/app.jar"), True),
    ("entry", {"status": "confirmed", "value": "/app/server.js"}, False), ("entry", {"status": "confirmed", "value": "src/server.js"}, True),
    ("entry", {"status": "confirmed", "value": "app.main:app"}, True),
    ("build_command", {"status": "confirmed", "value": "make -C /srv/app"}, False), ("build_command", {"status": "confirmed", "value": "npm run build"}, True),
    ("build_tool", {"status": "confirmed", "value": "/usr/bin/npm"}, False),
    ("version", {"status": "confirmed", "value": "/usr/bin/python3.12"}, False), ("version", {"status": "confirmed", "value": "~/.pyenv/3.12"}, False),
    ("version", {"status": "confirmed", "value": "C:\\Python312"}, False),
    ("version", {"status": "confirmed", "value": "~=3.12"}, True), ("version", {"status": "confirmed", "value": "lts/iron"}, True),
    ("env_names", {"status": "confirmed", "value": ["PORT", "/etc/app.env"]}, False), ("env_names", {"status": "confirmed", "value": ["PORT"]}, True),
    ("db_candidates", {"status": "candidate", "candidates": [{"value": "/var/lib/app.db"}]}, False),
]


@pytest.mark.parametrize("name,item,taken", _NEW_PATHS)
def test_a_new_value_from_the_model_may_not_carry_a_local_path(tmp_path, name, item, taken):
    root = tmp_path / "case"
    root.mkdir()
    (root / "requirements.txt").write_text("requests\n", encoding="utf-8")
    base, record = _arm1(tmp_path, FakeChat(_reply(name, item)), root)
    assert base["fields"][name]["status"] == "unknown"
    if taken:
        assert (record["fields"][name]["status"], record["fields"][name]["reason"]) == (item["status"], "llm")
    else:
        assert record["fields"][name] == base["fields"][name]
        assert {"code": "llm_field_rejected", "path": None, "field": name} in record["errors"]


@pytest.mark.parametrize("item", [
    {"status": "confirmed", "value": ["/data/app.db"]}, {"status": "candidate", "candidates": [{"value": "/data/app.db"}]},
])
def test_a_path_already_in_the_rule_candidates_is_kept(tmp_path, item):
    """0안에 있는 후보가 1안에서만 빠지지 않게, 규칙이 낸 후보와 같은 값은 경로를 보지 않는다."""
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    base["fields"]["db_candidates"] = field("candidate", candidates=[{"value": "/data/app.db", "evidence": []}], reason="x")
    record = poc_runner.run_arm1(base, root, FakeChat(_reply("db_candidates", item)), synthetic_case=True)
    assert [c["value"] for c in record["fields"]["db_candidates"]["candidates"]] == ["/data/app.db"]
    assert record["fields"]["db_candidates"]["reason"] == ("x" if item["status"] == "confirmed" else "llm")     # 확정은 후보로 내려간다


def test_a_start_command_candidate_of_the_tool_keeps_its_home_path(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    command = {"argv": ["node", "/home/node/server.js"], "condition": "docker"}
    base["fields"]["start_command"] = field("candidate", candidates=[{**command, "evidence": []}], reason="execution_condition_not_selected")
    record = poc_runner.run_arm1(base, root, FakeChat(_reply("start_command", {"status": "confirmed", "value": command})), synthetic_case=True)
    assert (record["fields"]["start_command"]["status"], record["fields"]["start_command"]["value"]) == ("confirmed", command)


# ---- 1안의 답 검사를 공통 실행 함수 명세(#517) 4절과 맞추기 ----
_BAD_PROOF = [{"path": "requirements.txt", "line_start": 1, "line_end": 99}, {"path": "none.txt", "line_start": 1, "line_end": 1}, 5, {}]


@pytest.mark.parametrize("name,item", [
    ("version", {"status": "confirmed", "value": "3.12"}), ("env_names", {"status": "confirmed", "value": ["PORT"]}),
    ("db_candidates", {"status": "candidate", "candidates": [{"value": "redis"}]}), ("entry", {"status": "candidate", "candidates": [{"value": "main:app"}]}),
    ("build_command", {"status": "not_applicable"}),
])
def test_only_the_wrong_evidence_is_dropped(tmp_path, name, item):
    root = _case(tmp_path)
    base, record = _arm1(tmp_path, FakeChat({"fields": {name: {**item, "evidence": [*_BAD_PROOF, *_PROOF]}}}), root)
    assert (record["fields"][name]["status"], record["fields"][name]["evidence"]) == (item["status"], _PROOF)
    assert all(option["evidence"] == _PROOF for option in record["fields"][name]["candidates"])
    _, record = _arm1(tmp_path, FakeChat({"fields": {name: {**item, "evidence": _BAD_PROOF}}}), root)
    assert record["fields"][name] == base["fields"][name]                    # 맞는 근거가 하나도 없으면 받지 않는다
    assert {"code": "llm_field_rejected", "path": None, "field": name} in record["errors"]


def _values(record, name):
    return [option.get("value", option.get("argv")) for option in record["fields"][name]["candidates"]]


@pytest.mark.parametrize("name,candidates,kept", [
    ("port", [{"value": 8000}, {"value": "8000"}, {"value": 0}, 5, {}], [8000]),
    ("entry", [{"value": "/app/main.py"}, {"value": "app.main:app"}], ["app.main:app"]),
    ("env_names", [{"value": "PORT"}, {"value": ["PORT"]}, {"value": ""}], ["PORT"]),
    ("start_command", [{"argv": ["node", "/Users/dev/s.js"], "condition": "docker"}, {"argv": ["node", "s.js"], "condition": "docker"}], [["node", "s.js"]]),
])
def test_only_the_wrong_candidates_are_dropped(tmp_path, name, candidates, kept):
    _, record = _arm1(tmp_path, FakeChat(_reply(name, {"status": "candidate", "candidates": candidates})))
    assert (record["fields"][name]["status"], _values(record, name)) == ("candidate", kept)


def test_a_confirmed_db_list_loses_only_the_wrong_names(tmp_path):
    answer = {"status": "confirmed", "value": ["redis", "/var/lib/app.db", 5], "evidence": _CONNECTION}
    _, record = _arm1(tmp_path, FakeChat(_reply("db_candidates", answer)), _connected(tmp_path))
    assert (record["fields"]["db_candidates"]["status"], _values(record, "db_candidates")) == ("confirmed", ["redis"])


def test_a_confirmed_db_answer_may_list_candidates_like_the_other_arms(tmp_path):
    """2안·3안의 지시문은 확정한 DB도 `candidates`에 담게 한다. 1안도 그 모양으로 묻고, `value` 목록도 받는다."""
    options = [{"value": "redis", "evidence": _CONNECTION}, {"value": "mysql", "evidence": _BAD_PROOF}]
    chat = FakeChat({"fields": {"db_candidates": {"status": "confirmed", "value": None, "candidates": options}}})
    _, record = _arm1(tmp_path, chat, _connected(tmp_path))
    assert record["fields"]["db_candidates"] == field("confirmed", candidates=[{"value": "redis", "evidence": _CONNECTION}], evidence=_CONNECTION, reason="llm")
    assert "db_candidates는 confirmed여도 value를 비우고 candidates에 하나씩" in chat.prompts[0]
    chat.reply["fields"]["db_candidates"]["value"] = ["postgres"]             # 둘 다 있으면 근거를 따로 적을 수 있는 `candidates`를 쓴다
    record = poc_runner.run_arm1(poc_runner.run_arm0(tmp_path / "case", case_id="01", commit="0000000"), tmp_path / "case", chat, synthetic_case=True)
    assert _values(record, "db_candidates") == ["redis"]


def test_a_candidate_with_its_own_evidence_is_judged_by_it(tmp_path):
    """후보마다 근거를 적어 답하면 그 근거로 본다. 답 전체의 근거가 없어도 받고, 후보의 근거가 틀렸으면 그 후보만 뺀다."""
    options = [{"value": "3.12", "evidence": _PROOF}, {"value": "3.11", "evidence": _BAD_PROOF}]
    _, record = _arm1(tmp_path, FakeChat({"fields": {"version": {"status": "candidate", "candidates": options}}}))
    assert record["fields"]["version"]["candidates"] == [{"value": "3.12", "evidence": _PROOF}]
    assert record["fields"]["version"]["evidence"] == _PROOF


@pytest.mark.parametrize("link", [False, True], ids=["given_path", "real_path"])
def test_a_new_value_may_not_name_the_case_folder(tmp_path, link):
    """사례 폴더는 `/app`과 같은 모양의 경로일 수 있다. 실행한 컴퓨터의 자리라 저장소의 근거로 나올 수 없다."""
    root = _case(tmp_path)
    given = root
    if link:                                                     # macOS의 `/tmp`처럼 위쪽 폴더가 링크다
        (tmp_path / "above").symlink_to(tmp_path, target_is_directory=True)
        given = tmp_path / "above" / "case"
    base = poc_runner.run_arm0(given, case_id="01", commit="0000000")
    options = [{"argv": ["node", f"{path}/boot.js"], "condition": "docker"} for path in {str(given), str(root.resolve())}]
    reply = _reply("start_command", {"status": "candidate", "candidates": [*options, _COMMAND]})
    record = poc_runner.run_arm1(base, given, FakeChat(reply), synthetic_case=True)
    assert _values(record, "start_command") == [_COMMAND["argv"]]
    base["fields"]["start_command"] = field("candidate", candidates=[{**options[0], "evidence": []}], reason="x")
    record = poc_runner.run_arm1(base, given, FakeChat(_reply("start_command", {"status": "confirmed", "value": options[0]})), synthetic_case=True)
    assert record["fields"]["start_command"]["value"] == options[0]          # 규칙이 낸 후보는 경로를 보지 않는다


@pytest.mark.parametrize("argument,taken", [
    ("{case}-data/boot.js", True), ("{case}.old/boot.js", True), ("{case}+data/boot.js", True), ("{case}@2/boot.js", True),
    ("/srv{case}/boot.js", True), ("--dir=/srv{case}", True), ("-C/srv{case}", True), ("$HOME{case}/boot.js", True),
    ("{case}", False), ("{case}/boot.js", False), ("--dir={case}", False), ("-C{case}", False), ("{case}:/app", False),
    ("//{case}/boot.js", False), ("{above}//case/boot.js", False), ("{above}/./case", False), ("{above}/x/../case/boot.js", False),
    ("{case}/../case-data", False), ("//srv{case}/boot.js", True), ("{above}//case+data", True),
    ("https:/{case}/boot.js", True), ("--from=https:/{case}", True), ("https://host{case}/boot.js", True), ("https://[::1]{case}", True),
    ("${{ROOT}}{case}/boot.js", True), ("$(pwd){case}/boot.js", True), ("file://{case}/boot.js", False), ("PATH=/bin:/{case}/bin", False),
    ("case $M in dev){case}/boot.sh;; esac", False), ("case $M in (dev){case}/boot.sh;; esac", False), ("/srv/release(blue){case}/boot.js", True),
    ("case $M in a|b) x;; @(c|d)){case}/boot.sh;; esac", False), ("case $M in\n(dev){case}/boot.sh;; esac", False),
    ("case $M in # a;b\n dev){case}/boot.sh;; esac", False), ("case $M in 'a;b'){case}/boot.sh;; esac", False), ("case $M in \"a)b\"){case}/boot.sh;; esac", False),
    ("sh -c 'case $M in dev){case}/boot.sh;; esac'", False),
    ("case $M in dev) node /srv/release(blue){case}/boot.js;; esac", False), ("$(case $M in dev) echo a;; esac){case}/boot.js", False),   # 셸을 해석하지 않아, 앞에 공백이 있으면 함께 버린다
    ("/srv/in/case(blue){case}/boot.js", True), ("case(in){case}/boot.js", True),
    ("case $M in\n a) x;;\ndev){case}/boot.sh;; esac", False), ("case $M i\\\nn a) x;; dev){case}/boot.sh;; esac", False), ("ca\\\nse $M in dev){case}/boot.sh;; esac", False),
    ("case\t$M\tin\tdev){case}/boot.sh;;esac", False), ("node $(dirname x){case}/boot.js", False), ("-C$(root){case}", True), ("$(-a){case}/boot.js", True),
    ("$((1)){case}/boot.js", True), ("$(case $M in dev){case}/boot.sh;; esac)", False),
    ("file://localhost{case}/boot.js", False), ("--import=FILE://LocalHost{case}/boot.mjs", False), ("file://localhost{case}", False),
    ("file://localhost{case}-old/boot.js", True), ("file://localhost/srv{case}/boot.js", True), ("file://files{case}/boot.js", False), ("http://localhost{case}/boot.js", True),
    ("file://local%68ost{case}/boot.mjs", False), ("--import=file://%6cocalhost{case}/boot.mjs", False), ("file://local%68ost{case}-old/boot.mjs", True),
    ("file://{above}/%63ase/boot.js", False), ("file://{above}/x/%2e%2e/case/boot.js", False), ("file:{above}/%63ase", False),
    ("file://{above}/%63ase-old/boot.js", True), ("file://{case}%2Dold/boot.js", True), ("file://{case}%20old/boot.js", True),
    ("{above}/%63ase/boot.js", True), ("https://local%68ost{case}/boot.js", True), ("file://${{HOST}}{case}/boot.js", True),
    ("cd {case} && node boot.js", False), ("cd '{case}'; node boot.js", False), ("node {case}/*.js", False), ("ls {case}*", False),
])
def test_only_the_case_folder_itself_and_what_is_in_it_are_refused(tmp_path, argument, taken):
    """이름의 앞이나 뒤가 이어진 경로는 컨테이너 안의 다른 폴더다."""
    root = _case(tmp_path)
    option = {"argv": ["run", argument.format(case=root.resolve(), above=root.resolve().parent)], "condition": "docker"}
    reply = _reply("start_command", {"status": "candidate", "candidates": [option]})
    record = poc_runner.run_arm1(poc_runner.run_arm0(root, case_id="01", commit="0000000"), root, FakeChat(reply), synthetic_case=True)
    assert (option["argv"] in _values(record, "start_command")) is taken


@pytest.mark.parametrize("folder, argument, found", [
    ("/tmp/my case", "--import=file:///tmp/my%20case/boot.mjs", True), ("/tmp/my case", "file:///tmp/my%20case-old/boot.mjs", False),
    ("/tmp/my case", "node '/tmp/my case/boot.js'", True), ("/tmp/사례", "file:///tmp/%EC%82%AC%eb%a1%80/boot.mjs", True),
    ("/tmp/a%41", "file:///tmp/a%2541/boot.mjs", True), ("/tmp/a%41", "file:///tmp/a%41/boot.mjs", False),
    ("/tmp/my case", "/tmp/my%20case/boot.mjs", False), ("/tmp/my case", "--dir=/tmp/my%20case", False),      # 일반 경로의 `%20`은 다른 폴더 이름이다
    ("/tmp/my case", "file:///tmp/my case/boot.mjs", True), ("/tmp/my case", "file:///tmp/x/../my%20case/boot.mjs", True),
    ("/tmp/a%20b", "/tmp/a%20b/boot.mjs", True), ("/tmp/a%20b", "file:///tmp/a%2520b/boot.mjs", True), ("/tmp/a%20b", "file:///tmp/a%20b/boot.mjs", False),      # 주소의 `a%20b`는 `a b` 폴더다
    ("/tmp/a%20b", "PATH=file:/tmp/a%20b:/usr/bin node boot.mjs", True), ("/tmp/a%41", "PATH=file:/tmp/a%41:/usr/bin node boot.mjs", True),      # 목록에서는 `file`도 폴더 이름이다
    ("/tmp/a%20b", "NODE_PATH=\"/x y:file:/tmp/a%20b\" node boot.mjs", True), ("/tmp/a%20b", "PATH=\"$PATH\":file:/tmp/a%20b node boot.mjs", True),
    ("/tmp/a%20b", "PATH=/bin node --import=file:///tmp/a%20b/boot.mjs", False), ("/tmp/a%20b", "PATH=/bin node --import=file:///tmp/a%2520b/boot.mjs", True),
    ("/tmp/my case", "PATH=/bin node --import=file:///tmp/my%20case/boot.mjs", True), ("/tmp/my case", "PATH=file:/tmp/my%20case:/bin node boot.mjs", True),
    ("/tmp/a%20b", "PATH=/usr/bin:\"file:/tmp/a%20b\" node boot.mjs", True), ("/tmp/a%20b", "PATH=/usr/bin:'file:/tmp/a%20b' node boot.mjs", True),      # 값의 일부만 감싸도 셸에서는 한 값이다
    ("/tmp/a%20b", "sh -c 'PATH=/bin:\"file:/tmp/a%20b\" node boot.mjs'", True), ("/tmp/a%20b", "sh -c \"PATH=/bin:'file:/tmp/a%20b' node boot.mjs\"", True),
    ("/tmp/a%20b", "env 'PATH=/bin:file:/tmp/a%20b' node boot.mjs", True), ("/tmp/a%20b", "env 'PATH=/bin:'\"file:/tmp/a%20b\" node boot.mjs", True),
    ("/tmp/a%20b", "PATH=$(echo /bin):file:/tmp/a%20b node boot.mjs", True), ("/tmp/my case", "PATH=/bin:\"file:/tmp/my%20case\" node boot.mjs", True),
    ("/tmp/a%20b", "env 'PATH=/bin' node '--import=file:///tmp/a%20b/boot.mjs'", False), ("/tmp/a%20b", "PATH=\"/bin\" node \"--import=file:///tmp/a%20b/boot.mjs\"", False),
    ("/tmp/my case", "env 'PATH=/bin' node '--import=file:///tmp/my%20case/boot.mjs'", True), ("/tmp/my case", "PATH=\"/bin\" node \"--import=file:///tmp/my%20case/boot.mjs\"", True),
    ("/tmp/poc-case", "PATH=$(node --import=file://localhost/tmp/poc-case/setup.mjs -p process.env.PATH) node boot.mjs", True),      # 목록 안의 명령은 따로 실행된다
    ("/tmp/poc-case", "PATH=\"$(node -p 'f()' --import=file://localhost/tmp/poc-case/setup.mjs):/bin\" node boot.mjs", True),
    ("/tmp/poc-case", "PATH=`node --import=file://localhost/tmp/poc-case/setup.mjs` node boot.mjs", True),
    ("/tmp/my case", "PATH=$(node --import=file:///tmp/my%20case/setup.mjs):/bin node boot.mjs", True),
    ("/tmp/poc-case", "PATH=$(node --import=file://localhost/tmp/poc-case-old/setup.mjs) node boot.mjs", False),
    ("/tmp/a%20b", "PATH=$(node --import=file:///srv/setup.mjs):\"file:/tmp/a%20b\" node boot.mjs", True),                       # 명령 밖의 `file:`은 그대로 목록이다
    ("/tmp/my case", "PATH=$(node --import=file:///srv/setup.mjs):\"file:/tmp/my%20case\" node boot.mjs", True),
    ("/tmp/a%20b", "PATH=`node -p 1`:file:/tmp/a%20b node boot.mjs", True), ("/tmp/my case", "PATH=`node -p 1`:file:/tmp/my%20case node boot.mjs", True),
    ("/tmp/poc-case", "PATH=\"$(node -p 'process.env.PATH.replace(/[)]/g, String())' --import=file://localhost/tmp/poc-case/setup.mjs)\" node boot.mjs", True),      # 따옴표나 `\` 뒤의 괄호는 명령의 끝이 아니다
    ("/tmp/poc-case", "PATH=$(node -p \")\" --import=file://localhost/tmp/poc-case/setup.mjs) node boot.mjs", True),
    ("/tmp/poc-case", "PATH=$(echo \\) --import=file://localhost/tmp/poc-case/setup.mjs) node boot.mjs", True),
    ("/tmp/my case", "PATH=$(node -p '(' ):\"file:/tmp/my%20case\" node boot.mjs", True),
    ("/tmp/poc-case", "PATH=\"$(node -p \"$(echo \")\")\" --import=file://localhost/tmp/poc-case/s.mjs)\" node b", True),      # 셸 문법을 해석하지 않아도 찾는다
    ("/tmp/poc-case", "PATH=\"$(case x in x) node --import=file://localhost/tmp/poc-case/s.mjs;; esac)\" node b", True),
    ("/tmp/poc-case", "PATH=\"$(node -p 1 # :)\n node --import=file://localhost/tmp/poc-case/s.mjs)\" node b", True),
    ("/tmp/my case", "CONFIG_PATH=file:///tmp/my%20case/config.json", True),                 # 이름이 비슷해도 목록이 아닌 변수는 주소로 읽는다
])
def test_a_case_folder_with_letters_a_file_url_must_escape_is_found(folder, argument, found):
    assert poc_runner.names_case_folder({"argv": ["node", argument], "condition": "docker"}, {folder}) is found


@pytest.mark.parametrize("value, status", [("typescript", "confirmed"), ("kotlin", "confirmed"), ("go", "unknown"), ("Python", "unknown"),
                                           ("Kotlin", "unknown"), ("C++", "unknown"), ("Rust", "unknown"), ("cpp", "unknown")])
def test_only_a_supported_language_is_taken_from_the_model(tmp_path, value, status):
    """지시문에 적은 언어만 받는다. 후보도 거기에 든 것만 남긴다."""
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000", inspect_stack=_stack(language=field("unknown", reason="no_signal")))
    record = poc_runner.run_arm1(base, root, FakeChat(_reply("language", {"status": "confirmed", "value": value, "evidence": _PROOF})), synthetic_case=True)
    assert record["fields"]["language"]["status"] == status and any(e["code"] == "llm_field_rejected" for e in record["errors"]) is (status == "unknown")
    options = [{"value": name, "evidence": _PROOF} for name in ("java", value)]
    record = poc_runner.run_arm1(base, root, FakeChat(_reply("language", {"status": "candidate", "candidates": options})), synthetic_case=True)
    assert _values(record, "language") == ["java", value][:1 if status == "unknown" else 2]


@pytest.mark.parametrize("value", ["c++", "rust"])
def test_a_candidate_only_language_is_never_confirmed(tmp_path, value):
    """확정으로 답해도 버리지 않고 후보로 낮춘다."""
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000", inspect_stack=_stack(language=field("unknown", reason="no_signal")))
    for item in ({"status": "confirmed", "value": value, "evidence": _PROOF}, {"status": "candidate", "candidates": [{"value": value, "evidence": _PROOF}]}):
        record = poc_runner.run_arm1(base, root, FakeChat(_reply("language", item)), synthetic_case=True)
        assert record["fields"]["language"]["status"] == "candidate" and _values(record, "language") == [value]
        assert "llm_field_rejected" not in [error["code"] for error in record["errors"]]


@pytest.mark.parametrize("value, manifest, text", [("rust", "Cargo.toml", "[package]\nname = 'a'\n"), ("c++", "CMakeLists.txt", "project(a CXX)\n")])
def test_the_model_can_prove_a_candidate_only_language(tmp_path, value, manifest, text):
    """0안이 근거를 내지 못하는 저장소에서도 그 언어의 설정 파일을 보내, 모델이 근거 줄을 댈 수 있게 한다."""
    (tmp_path / manifest).write_text(text, encoding="utf-8")
    base = poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000", inspect_stack=analyze_stack)
    assert base["fields"]["language"]["status"] == "unknown"
    chat = FakeChat(_reply("language", {"status": "candidate", "candidates": [{"value": value}],
                                        "evidence": [{"path": manifest, "line_start": 1, "line_end": 1}]}))
    record = poc_runner.run_arm1(base, tmp_path, chat, synthetic_case=True)
    assert f"=== {manifest} ===" in chat.prompts[0] and _values(record, "language") == [value]


def test_other_languages_the_tool_offered_are_dropped(tmp_path):
    """도구가 `go`를 후보로 내도 0안과 1안의 결과에는 남기지 않는다. 모델이 답하지 않거나 호출이 실패해도 같다."""
    root = _case(tmp_path)
    options = [{"value": name, "evidence": _PROOF} for name in ("go", "python", "rust")]
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000",
                               inspect_stack=_stack(language=field("candidate", candidates=options, reason="mixed_runtimes")))
    assert base["fields"]["language"] == field("candidate", candidates=options[1:], reason="mixed_runtimes")
    chats = [FakeChat(), FakeChat(_reply("language", {"status": "unknown"})), FakeChat(_reply("language", {"status": "candidate", "candidates": options})),
             FakeChat(error=SystemExit("x"))]
    for chat in chats:
        record = poc_runner.run_arm1(base, root, chat, synthetic_case=True)
        assert record["fields"]["language"]["status"] == "candidate" and _values(record, "language") == ["python", "rust"]
    alone = poc_runner.without_other_languages("language", field("candidate", candidates=options[:1], reason="mixed_runtimes"))
    assert alone == field("unknown", reason="mixed_runtimes")


def test_kotlin_the_tool_only_offered_can_be_confirmed(tmp_path):
    """도구는 `java`와 `kotlin`을 후보로만 낸다. 모델은 근거를 들어 그중 하나로 확정할 수 있다."""
    root = _case(tmp_path)
    options = [{"value": name, "evidence": _PROOF} for name in ("java", "kotlin")]
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000",
                               inspect_stack=_stack(language=field("candidate", candidates=options, evidence=_PROOF, reason="kotlin_present")))
    given = options + [{"value": name, "evidence": _PROOF} for name in ("go", "c++")]
    record = poc_runner.run_arm1(base, root, FakeChat(_reply("language", {"status": "candidate", "candidates": given})), synthetic_case=True)
    assert _values(record, "language") == ["java", "kotlin", "c++"] and "llm_field_rejected" not in [error["code"] for error in record["errors"]]
    record = poc_runner.run_arm1(base, root, FakeChat(_reply("language", {"status": "confirmed", "value": "kotlin", "evidence": _PROOF})), synthetic_case=True)
    assert (record["fields"]["language"]["status"], record["fields"]["language"]["value"]) == ("confirmed", "kotlin")
    assert "llm_field_rejected" not in [error["code"] for error in record["errors"]]


# ---- 보낸 요청의 감사 기록이 사라졌을 때 ----
_UNCOUNTED = {"calls": None, "input_tokens": None, "output_tokens": None, "cost_usd": None, "unmeasured_calls": None,
              "tool_calls": 0, "tool_calls_rejected": 0}


def _lose_first_request(monkeypatch):
    """첫 요청의 줄은 예약 줄까지 모두 사라진다."""
    first = []

    def change(f, entry, write):
        first.append(entry["call_id"])
        if entry["call_id"] != first[0]:
            write(f, entry)
    _tamper(monkeypatch, change)


@pytest.mark.parametrize("codes,max_calls", [((), 10), ((429,), 10), ((429,), 1), ((429,), None)],
                         ids=["answered", "retryable", "retryable_at_the_cap", "without_a_cap"])
def test_a_request_that_left_no_audit_line_stops_the_run_with_an_unknown_count(tmp_path, monkeypatch, codes, max_calls):
    """재시도할 수 있는 오류여도 앞 요청의 예약 줄이 없으면 더 보내지 않는다. 파일로 세는 승인 상한을 넘길 수 있다."""
    chat = _real_chat(tmp_path, monkeypatch, *codes, max_calls=max_calls)
    _lose_first_request(monkeypatch)
    base, record = _arm1(tmp_path, chat)
    assert len(chat.call_ids) == 1 and record["usage"] == _UNCOUNTED and record["llm_calls"] == []
    assert ([e["code"] for e in record["errors"]], record["stop_reason"], record["run_status"]) == (["audit_failed"], "error", "partial_failure")
    assert record["fields"] == base["fields"]


def test_broken_lines_do_not_stand_in_for_the_lost_request(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch)
    _tamper(monkeypatch, lambda f, entry, write: _raw(f, b"{broken\n"))
    _, record = _arm1(tmp_path, chat)
    assert record["usage"] == _UNCOUNTED and [e["code"] for e in record["errors"]] == ["audit_bad_line", "audit_failed"]


def test_an_audit_file_that_cannot_be_read_afterwards_is_an_audit_failure(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch)
    send = chat.json_call

    def then_remove(prompt, **options):
        reply = send(prompt, **options)
        Path(chat.audit_path).unlink()
        return reply
    monkeypatch.setattr(chat, "json_call", then_remove)
    _, record = _arm1(tmp_path, chat)
    assert record["usage"] == _UNCOUNTED and [e["code"] for e in record["errors"]] == ["audit_failed"]


def test_a_chat_without_an_audit_file_is_not_an_audit_failure(tmp_path, monkeypatch):
    monkeypatch.delenv("SG_LLM_AUDIT_LOG", raising=False)
    chat = _real_chat(tmp_path, monkeypatch)
    chat.audit_path = chat.max_calls = None                      # 감사 기록이 없으면 상한은 프로세스 전체의 수로 센다
    _, record = _arm1(tmp_path, chat)
    assert record["usage"] == _UNCOUNTED and (record["errors"], record["run_status"]) == ([], "success")


def test_requests_of_an_earlier_run_are_not_counted_as_lost(tmp_path, monkeypatch):
    """`Chat` 하나를 여러 사례에 쓴다. 앞 사례의 요청은 이번 기록에 없는 것이 맞다."""
    chat, root = _real_chat(tmp_path, monkeypatch), _case(tmp_path)
    _arm1(tmp_path, chat, root)
    _, record = _arm1(tmp_path, chat, root)
    assert len(chat.call_ids) == 2 and record["usage"]["calls"] == 1
    assert (record["errors"], record["run_status"]) == ([], "success")


def test_a_reservation_that_cannot_be_written_sends_nothing_and_is_an_audit_failure(tmp_path, monkeypatch):
    chat = _real_chat(tmp_path, monkeypatch)
    _tamper(monkeypatch, _lose({"reserved"}))
    _, record = _arm1(tmp_path, chat)
    assert (chat.call_ids, record["llm_calls"], record["usage"]["calls"]) == ([], [], 0)
    assert ([e["code"] for e in record["errors"]], record["stop_reason"]) == (["audit_failed"], "error")


@pytest.mark.parametrize("status", ["reserved", "error"])
def test_no_request_is_sent_past_the_cap_when_the_file_is_emptied_during_a_retry(tmp_path, monkeypatch, status):
    """승인 2회. 둘째 요청 중에 파일이 비워지면 남은 줄이 하나라 1회로 보인다. 앞 요청이 하나라도 빠졌으면 보내지 않는다."""
    chat = _real_chat(tmp_path, monkeypatch, 429, 429, max_calls=2)

    def change(f, entry, write):
        if len(chat.call_ids) == (1 if status == "reserved" else 2) and entry["status"] == status:
            os.truncate(f.name, 0)
        write(f, entry)
    _tamper(monkeypatch, change)
    _, record = _arm1(tmp_path, chat)
    assert len(chat.call_ids) == 2 and "audit_failed" in [e["code"] for e in record["errors"]]
    assert record["usage"]["calls"] is None


EARLIER = '{"status": "reserved", "call_id": "earlier", "ts": "2026-01-01T00:00:00+00:00", "prompt_sha256": "' + "a" * 64 + '"}\n'     # 이전 실행의 예약 줄


@pytest.mark.parametrize("earlier", [EARLIER, EARLIER.replace('"reserved", "call_id": "earlier"', '"ok"'), "{broken\n"], ids=["reserved", "old_format", "broken"])
def test_calls_of_earlier_runs_may_not_vanish_from_the_file_either(tmp_path, monkeypatch, earlier):
    """승인 2회 중 1회는 이전 실행이 썼다. 그 줄이 이번 첫 요청 중에 사라져도 셋째 요청을 보내지 않는다."""
    chat = _real_chat(tmp_path, monkeypatch, 429, max_calls=2)
    Path(chat.audit_path).write_text(earlier, encoding="utf-8")

    def change(f, entry, write):
        if entry["status"] == "error":
            os.truncate(f.name, 0)
        write(f, entry)
    _tamper(monkeypatch, change)
    _, record = _arm1(tmp_path, chat)
    assert len(chat.call_ids) == 1 and record["errors"][-1]["code"] == "audit_failed"


def test_a_request_known_only_by_its_error_line_still_counts_and_may_be_retried(tmp_path, monkeypatch):
    """예약 줄만 사라졌다. 오류 줄로 그 요청을 셀 수 있으므로 상한 안에서 재시도한다."""
    chat = _real_chat(tmp_path, monkeypatch, 429, max_calls=2)
    _tamper(monkeypatch, lambda f, entry, write: None if entry["status"] == "reserved" and not chat.call_ids else write(f, entry))
    _, record = _arm1(tmp_path, chat)
    assert len(chat.call_ids) == 2 and [call["status"] for call in record["llm_calls"]] == ["error", "ok"]
    assert record["errors"] == []


@pytest.mark.parametrize("linked", [False, True], ids=["same_path", "through_a_link"])
def test_a_new_chat_on_the_same_audit_file_remembers_what_was_sent(tmp_path, monkeypatch, linked):
    """실행기는 반복마다 `Chat`을 새로 만든다. 그 사이에 파일이 비워져도 승인 1회를 다시 쓰지 않는다."""
    from server_guard import llm_arm
    first = _real_chat(tmp_path, monkeypatch, max_calls=1)
    first.json_call("a")
    os.truncate(first.audit_path, 0)
    path = tmp_path / "link.jsonl" if linked else Path(first.audit_path)
    if linked:
        path.symlink_to(first.audit_path)
    second = llm_arm.Chat("not-a-key", "m", audit_path=str(path), max_calls=1)
    with pytest.raises(llm_arm.AuditFailed):
        second.json_call("b")
    assert second.call_ids == [] and path.read_text(encoding="utf-8") == ""


def test_another_audit_file_starts_its_own_count(tmp_path, monkeypatch):
    from server_guard import llm_arm
    _real_chat(tmp_path, monkeypatch, max_calls=1).json_call("a")
    other = llm_arm.Chat("not-a-key", "m", audit_path=str(tmp_path / "other.jsonl"), max_calls=1)
    other.json_call("b")
    assert len(other.call_ids) == 1


@pytest.mark.parametrize("fresh", [False, True], ids=["same_chat", "new_chat"])
def test_an_audit_link_that_moves_to_another_file_stops_the_next_request(tmp_path, monkeypatch, fresh):
    """감사 파일을 가리키는 링크가 빈 파일로 바뀌어도 승인 1회를 다시 쓰지 않는다."""
    from server_guard import llm_arm
    link = tmp_path / "audit.jsonl"
    link.symlink_to(tmp_path / "first.jsonl")
    chat = _real_chat(tmp_path, monkeypatch, max_calls=1)
    chat.json_call("a")
    link.unlink()
    link.symlink_to(tmp_path / "second.jsonl")
    if fresh:
        chat = llm_arm.Chat("not-a-key", "m", audit_path=str(link), max_calls=1)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("b")
    assert len(chat.call_ids) == (0 if fresh else 1)


def test_calls_read_when_the_cap_was_reached_are_remembered_too(tmp_path, monkeypatch):
    """상한에 닿아 멈춘 뒤 이전 실행의 줄이 사라져도 그 자리를 다시 쓰지 않는다."""
    from server_guard import llm_arm
    chat = _real_chat(tmp_path, monkeypatch, max_calls=1)
    Path(chat.audit_path).write_text(EARLIER, encoding="utf-8")
    with pytest.raises(llm_arm.CallCapReached):
        chat.json_call("a")
    os.truncate(chat.audit_path, 0)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("b")


def test_a_relative_audit_path_in_another_folder_is_not_a_fresh_start(tmp_path, monkeypatch):
    """같은 `Chat`이 보낸 요청은 감사 경로가 다른 파일을 가리키게 돼도 잊지 않는다."""
    chat = _real_chat(tmp_path, monkeypatch, max_calls=1)
    chat.audit_path = "audit.jsonl"
    monkeypatch.chdir(tmp_path)
    chat.json_call("a")
    (tmp_path / "other").mkdir()
    monkeypatch.chdir(tmp_path / "other")
    with pytest.raises(SystemExit):
        chat.json_call("b")
    assert len(chat.call_ids) == 1


@pytest.mark.parametrize("how", ["link", "replaced"])
def test_an_audit_file_swapped_between_opening_and_locking_sends_nothing(tmp_path, monkeypatch, how):
    """승인 1회는 이전 실행이 썼다. 파일을 연 직후 같은 경로가 빈 파일을 가리켜도 0회로 세지 않는다."""
    from server_guard import llm_arm
    path, old, new = tmp_path / "audit.jsonl", tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    earlier = EARLIER
    (old if how == "link" else path).write_text(earlier, encoding="utf-8")
    new.touch()
    if how == "link":
        path.symlink_to(old)
    lock = fcntl.flock

    def swap(fd, flag):
        monkeypatch.setattr(llm_arm.fcntl, "flock", lock)
        path.unlink() if how == "link" else path.rename(old)
        path.symlink_to(new) if how == "link" else new.rename(path)
        return lock(fd, flag)

    chat = _real_chat(tmp_path, monkeypatch, max_calls=1)
    monkeypatch.setattr(llm_arm.fcntl, "flock", swap)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("a", strict=True)
    assert (chat.call_ids, old.read_text(encoding="utf-8"), path.read_text(encoding="utf-8")) == ([], earlier, "")


@pytest.mark.parametrize("code,status", [(None, "ok"), (400, "error")], ids=["answered", "refused"])
def test_the_result_is_written_where_the_request_was_reserved(tmp_path, monkeypatch, code, status):
    """요청을 보내는 동안 링크가 다른 파일로 바뀌어도 예약 줄과 결과 줄이 갈라지지 않는다."""
    from server_guard import llm_arm
    link, first, second = tmp_path / "audit.jsonl", tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    link.symlink_to(first)
    chat = _real_chat(tmp_path, monkeypatch, *([code] if code else []))
    send = llm_arm._open

    def move_then_send(request, timeout):
        link.unlink()
        link.symlink_to(second)
        return send(request, timeout)

    monkeypatch.setattr(llm_arm, "_open", move_then_send)
    with pytest.raises(SystemExit) if code else contextlib.nullcontext():
        chat.json_call("a")
    assert [json.loads(line)["status"] for line in first.read_text(encoding="utf-8").splitlines()] == ["reserved", status]
    assert not second.exists()


def test_a_link_moved_between_resolving_and_opening_sends_nothing(tmp_path, monkeypatch):
    from server_guard import llm_arm
    link, first, second = tmp_path / "audit.jsonl", tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    link.symlink_to(first)
    chat, make = _real_chat(tmp_path, monkeypatch), llm_arm.os.makedirs

    def move(*args, **kwargs):
        monkeypatch.setattr(llm_arm.os, "makedirs", make)
        link.unlink()
        link.symlink_to(second)
        second.touch()

    monkeypatch.setattr(llm_arm.os, "makedirs", move)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("a", strict=True)
    assert (chat.call_ids, second.read_text(encoding="utf-8")) == ([], "")


@pytest.mark.parametrize("left", ["empty", "gone"])
def test_a_file_replaced_during_the_request_stops_and_gets_no_result(tmp_path, monkeypatch, left):
    """요청을 보내는 동안 감사 파일이 치워졌으면 결과를 남의 파일에 쓰지 않고 멈춘다."""
    from server_guard import llm_arm
    path, moved = tmp_path / "audit.jsonl", tmp_path / "moved.jsonl"
    chat, send = _real_chat(tmp_path, monkeypatch), llm_arm._open

    def replace_then_send(request, timeout):
        path.rename(moved)
        if left == "empty":
            path.touch()
        return send(request, timeout)

    monkeypatch.setattr(llm_arm, "_open", replace_then_send)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("a", strict=True)
    assert [json.loads(line)["status"] for line in moved.read_text(encoding="utf-8").splitlines()] == ["reserved"]
    assert not path.exists() or path.read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("left", ["empty", "gone"])
def test_a_file_replaced_just_before_the_result_is_written_stops(tmp_path, monkeypatch, left):
    """같은 파일인지 확인하는 일과 쓰는 일 사이에 틈이 있으면 결과가 새 파일에 남고 답은 정상으로 돌아간다."""
    from server_guard import llm_arm
    path, moved = tmp_path / "audit.jsonl", tmp_path / "moved.jsonl"
    chat, append = _real_chat(tmp_path, monkeypatch), llm_arm._append_audit

    def replace_then_append(*args):
        if not moved.exists():
            path.rename(moved)
            if left == "empty":
                path.touch()
        append(*args)

    monkeypatch.setattr(llm_arm, "_append_audit", replace_then_append)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("a", strict=True)
    assert [json.loads(line)["status"] for line in moved.read_text(encoding="utf-8").splitlines()] == ["reserved"]
    assert path.read_text(encoding="utf-8") == "" if left == "empty" else not path.exists()


def test_the_first_arm_is_sent_the_settings_class_and_the_typescript_config(tmp_path):
    """1안은 파일을 찾아볼 수 없다. 지시문이 보라고 한 파일을 실행기가 보내지 않으면 2안·3안만 답할 수 있다."""
    root = _case(tmp_path)
    for name, text in {"app/core/config.py": "from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n    region: str\n",
                       "tests/config.py": "class Fake(BaseSettings):\n    x: str\n", "app/plain.py": "class Plain(Base):\n    pass\n",
                       "tsconfig.json": '{"compilerOptions": {"outDir": "dist"}}\n'}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    base, chat = poc_runner.run_arm0(root, case_id="01", commit="0000000"), FakeChat()
    poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert "=== app/core/config.py ===" in chat.prompts[0] and "region: str" in chat.prompts[0] and "=== tsconfig.json ===" in chat.prompts[0]
    assert "=== tests/config.py ===" not in chat.prompts[0] and "=== app/plain.py ===" not in chat.prompts[0]


def test_the_settings_class_and_the_typescript_config_are_not_pushed_out(tmp_path):
    """0안의 근거 파일만으로 상한(12개, 60,000바이트)이 차도, 필드가 있는 파일과 부모 클래스의 파일은 남는다."""
    root = _case(tmp_path)
    for name, text in {"core/app.py": "from core.base import Shared\nclass Settings(Shared):\n    region: str\n",
                       "core/base.py": "from pydantic_settings import BaseSettings\nclass Shared(BaseSettings):\n    model_config = {}\n",
                       "tsconfig.json": "{}\n", **{f"r{n}.py": "x = 1\n" * (1000 if n < 9 else 1) for n in range(20)}}.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    record = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    proof = [{"path": f"r{n}.py", "line_start": 1, "line_end": 1} for n in range(20)]
    record["fields"]["env_names"], record["fields"]["entry"] = field("unknown", None, proof, reason="settings_class"), field("unknown", reason="no_signal")
    sent = poc_runner._select(record, root)
    assert list(sent)[:3] == ["core/app.py", "core/base.py", "tsconfig.json"] and len(sent) == poc_runner.MAX_SENT_FILES
    assert sum(len(text.encode("utf-8")) for text in sent.values()) <= poc_runner.MAX_SENT_BYTES
    record["fields"]["env_names"] = field("confirmed", ["PORT"], proof)
    assert "core/app.py" not in poc_runner._select(record, root)


def test_arm1_receives_the_prefix_written_beside_another_name_of_the_settings_base(tmp_path):
    root = _case(tmp_path)
    for name, text in {"shared/__init__.py": "from pydantic_settings import BaseSettings as SettingsBase\nPREFIX = 'APP_'\n",
                       "c.py": "from shared import PREFIX, SettingsBase\nclass Settings(SettingsBase):\n    model_config = {'env_prefix': PREFIX}\n    region: str\n"}.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    base, chat = poc_runner.run_arm0(root, case_id="01", commit="0000000"), FakeChat()
    poc_runner.run_arm1(base, root, chat, synthetic_case=True)
    assert "=== shared/__init__.py ===" in chat.prompts[0] and "PREFIX = 'APP_'" in chat.prompts[0]


def test_the_file_with_another_name_does_not_take_the_place_of_a_second_settings_class(tmp_path):
    for name, text in {"shared/__init__.py": "from pydantic_settings import BaseSettings as SettingsBase\nPREFIX = 'APP_'\n",
                       "a_settings.py": "from shared import PREFIX, SettingsBase\nclass Api(SettingsBase):\n    region: str\n",
                       "b_settings.py": "from pydantic_settings import BaseSettings\nclass Queue(BaseSettings):\n    queue_region: str\n"}.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    sent = poc_runner._select(poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000"), tmp_path)
    assert {"a_settings.py", "b_settings.py", "shared/__init__.py"} <= set(sent)


def test_the_file_with_another_name_is_sent_even_when_its_own_settings_class_misses_the_cut(tmp_path):
    shared = "from pydantic_settings import BaseSettings\nfrom pydantic_settings import BaseSettings as SettingsBase\nPREFIX = 'APP_'\nclass Empty(BaseSettings):\n    pass\n"
    for name, text in {"z_shared.py": shared, "a_settings.py": "from z_shared import PREFIX, SettingsBase\nclass Api(SettingsBase):\n    region: str\n",
                       "b_settings.py": "from pydantic_settings import BaseSettings\nclass Queue(BaseSettings):\n    queue_region: str\n"}.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert db_env.settings_files(tmp_path)[0][:2] == ["a_settings.py", "b_settings.py"]        # 공용 파일의 클래스는 두 자리에 들지 못한다
    sent = poc_runner._select(poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000"), tmp_path)
    assert {"a_settings.py", "b_settings.py", "z_shared.py"} <= set(sent)


def test_files_over_the_byte_limit_are_left_out_while_places_remain(tmp_path):
    for n in range(6):
        (tmp_path / f"r{n}.py").write_bytes(b"x = 1\n" * 2000)                                # 한 파일 12,000바이트
    record = poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000")
    proof = [{"path": f"r{n}.py", "line_start": 1, "line_end": 1} for n in range(6)]
    record["fields"]["env_names"], record["fields"]["entry"] = field("unknown", None, proof, reason="no_signal"), field("unknown", reason="no_signal")
    sent = poc_runner._select(record, tmp_path)
    assert list(sent) == [f"r{n}.py" for n in range(poc_runner.MAX_SENT_BYTES // 12_000)] and len(sent) < poc_runner.MAX_SENT_FILES


def test_an_empty_list_of_names_is_accepted_with_a_line_of_the_start_file(tmp_path):
    root = _case(tmp_path)
    base = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    base["fields"]["env_names"] = field("unknown", reason="no_signal")
    for proof, status in (([{"path": "main.py", "line_start": 2, "line_end": 2}], "confirmed"), ([], "unknown")):
        reply = {"fields": {"env_names": {"status": "confirmed", "value": [], "evidence": proof}}}
        assert poc_runner.run_arm1(base, root, FakeChat(reply), synthetic_case=True)["fields"]["env_names"]["status"] == status


@pytest.mark.parametrize("name", ["src/main.ts", "src/index.ts", "src/server.ts"])
def test_arm1_sends_the_usual_typescript_entry_files(tmp_path, name):
    """실행 명령은 빌드 결과만 가리켜 규칙이 원본을 짚지 못한다. 1안은 파일을 찾아볼 수 없어, 흔한 이름의 원본은 있으면 보낸다."""
    (tmp_path / "src").mkdir()
    (tmp_path / name).write_text("import express from 'express'\nexpress().listen(3000)\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"scripts": {"build": "tsc", "start": "node dist/x.js"}}\n', encoding="utf-8")
    record = poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000")
    assert set(poc_runner._select(record, tmp_path)) == {"package.json", name}


@pytest.mark.parametrize(("command", "sent"), [
    ("tsc --project './tsconfig.build.json'", ["tsconfig.build.json"]), ("tsc -p tsconfig.build.json && cp -p a.txt dist", ["tsconfig.build.json"]),
    ('tsc --project="tsconfig.build.json"', ["tsconfig.build.json"]), ("tsc -p config", ["config/tsconfig.json"]), ("tsc -p .", ["tsconfig.json"]),
    ("tsc", []), ("tsc -p missing.json", []), ("tsc -p ../outside.json", []), ("tsc -p config/../../outside.json", []), ("tsc -p OUTSIDE", []), (3, []),
])
def test_arm1_sends_the_config_that_the_build_command_points_to(tmp_path, command, sent):
    """`src`를 빌드한다는 줄이 그 파일에 있을 수 있다. 서비스 폴더 밖을 가리키면 보내지 않고, 다른 파일처럼 비밀값을 가린다."""
    root = tmp_path / "service"
    (root / "config").mkdir(parents=True)
    text = '{"compilerOptions": {"outDir": "dist"},\n "password": "hunter2"}\n'
    for path in (tmp_path / "outside.json", root / "tsconfig.build.json", root / "config/tsconfig.json", root / "tsconfig.json"):
        path.write_text(text, encoding="utf-8")
    command = command.replace("OUTSIDE", (tmp_path / "outside.json").as_posix()) if isinstance(command, str) else command
    (root / "package.json").write_text(json.dumps({"scripts": {"build": command, "start": "node dist/x.js"}}), encoding="utf-8")
    record = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    found = poc_runner._select(record, root)
    assert set(found) == {"package.json", "tsconfig.json", *sent}
    assert "outDir" in found["tsconfig.json"] and not any("hunter2" in given for given in found.values())


def test_a_build_config_that_is_not_there_does_not_take_a_place(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs/release.json").write_text('{"compilerOptions": {"outDir": "../dist"}}\n', encoding="utf-8")
    command = "tsc -p configs/first.json || tsc -p configs/second.json || tsc -p configs/release.json"
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": command, "start": "node dist/x.js"}}), encoding="utf-8")
    record = poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000")
    assert set(poc_runner._select(record, tmp_path)) == {"package.json", "configs/release.json"}


@pytest.mark.parametrize(("command", "sent"), [
    ("cd backend && tsc -p tsconfig.build.json", "backend/tsconfig.build.json"), ("cd backend && tsc", "backend/tsconfig.json"),
    ("cd ./backend; tsc --project=tsconfig.build.json", "backend/tsconfig.build.json"), ("cd .. && tsc -p tsconfig.json", None),
])
def test_arm1_sends_the_config_of_the_folder_the_build_moves_into(tmp_path, command, sent):
    root = tmp_path / "service"
    (root / "backend").mkdir(parents=True)
    for path in (root / "backend/tsconfig.build.json", root / "backend/tsconfig.json", tmp_path / "tsconfig.json"):
        path.write_text("{}\n", encoding="utf-8")
    (root / "package.json").write_text(json.dumps({"scripts": {"build": command, "start": "node dist/x.js"}}), encoding="utf-8")
    record = poc_runner.run_arm0(root, case_id="01", commit="0000000")
    assert set(poc_runner._select(record, root)) == {"package.json"} | ({sent} if sent else set())


def test_the_build_config_is_not_pushed_out_by_other_files(tmp_path):
    for name in ("tsconfig.json", "tsconfig.build.json", *(f"r{n}.ts" for n in range(20))):
        (tmp_path / name).write_text("{}\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"scripts": {"build": "tsc -p tsconfig.build.json"}}\n', encoding="utf-8")
    record = poc_runner.run_arm0(tmp_path, case_id="01", commit="0000000")
    record["fields"]["env_names"] = field("unknown", None, [{"path": f"r{n}.ts", "line_start": 1, "line_end": 1} for n in range(20)], reason="no_signal")
    sent = poc_runner._select(record, tmp_path)
    assert list(sent)[:2] == ["tsconfig.json", "tsconfig.build.json"] and len(sent) == poc_runner.MAX_SENT_FILES
    record["fields"]["entry"] = field("confirmed", "server.js", [{"path": "package.json", "line_start": 1, "line_end": 1}])
    assert "tsconfig.build.json" not in poc_runner._select(record, tmp_path)
