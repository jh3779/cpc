"""④ 시작 명령 판정(#417 PoC). 저장소의 명령은 읽기만 하고 실행하지 않는다."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from server_guard.start_command import analyze_start_command


def _repo(tmp_path: Path, **files: str) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for name, text in files.items():
        path = root / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _pkg(start: str | None) -> str:
    scripts = {} if start is None else {"start": start}
    return json.dumps({"name": "sample", "scripts": scripts}, indent=2) + "\n"


def _field(root: Path) -> dict:
    return analyze_start_command(root)["field"]


def test_docker_exec_form(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM python:3.12\nCMD ["uvicorn", "app.main:app", "--port", "8000"]\n')
    field = _field(root)
    assert field["status"] == "confirmed"
    assert field["value"] == {"argv": ["uvicorn", "app.main:app", "--port", "8000"], "condition": "docker"}
    assert field["evidence"] == [{"path": "Dockerfile", "line_start": 2, "line_end": 2}]


def test_docker_shell_form_is_split(tmp_path):
    root = _repo(tmp_path, Dockerfile="FROM python:3.12\nCMD uvicorn app.main:app --port 9000\n")
    assert _field(root)["value"]["argv"] == ["uvicorn", "app.main:app", "--port", "9000"]


def test_entrypoint_and_cmd_exec_forms_are_joined(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM eclipse-temurin:21\nENTRYPOINT ["java", "-jar"]\nCMD ["app.jar"]\n')
    assert _field(root)["value"]["argv"] == ["java", "-jar", "app.jar"]


def test_only_last_stage_counts(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20 AS build\nCMD ["node", "build.js"]\nFROM node:20\nCMD ["node", "server.js"]\n')
    assert _field(root)["value"]["argv"] == ["node", "server.js"]


def test_package_script(tmp_path):
    root = _repo(tmp_path, **{"package.json": _pkg("node src/server/boot.js")})
    field = _field(root)
    assert field["value"] == {"argv": ["node", "src/server/boot.js"], "condition": "package_script"}
    assert field["evidence"][0]["path"] == "package.json"


def test_docker_npm_start_follows_the_script(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["npm", "start"]\n', **{"package.json": _pkg("node src/boot.js")})
    field = _field(root)
    assert field["status"] == "confirmed"
    assert field["value"] == {"argv": ["node", "src/boot.js"], "condition": "docker"}
    assert [e["path"] for e in field["evidence"]] == ["Dockerfile", "package.json"]


def test_docker_npm_start_without_script_is_unknown(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["npm", "start"]\n', **{"package.json": _pkg(None)})
    assert _field(root)["status"] == "unknown"


def test_two_different_commands_stay_candidates(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "dist/server.js"]\n', **{"package.json": _pkg("node dist/boot.js")})
    field = _field(root)
    assert field["status"] == "candidate" and field["value"] is None
    assert [c["condition"] for c in field["candidates"]] == ["docker", "package_script"]
    assert field["reason"] == "execution_condition_not_selected"


@pytest.mark.parametrize("command", ["npm run migrate && node server.js", "node server.js --port $PORT",
                                     "node a.js; node b.js", "sh ./start.sh", "cat x | node server.js"])
def test_dynamic_or_multi_step_is_not_confirmed(tmp_path, command):
    root = _repo(tmp_path, **{"package.json": _pkg(command)})
    field = _field(root)
    assert field["status"] != "confirmed" and field["reason"] == "dynamic_or_multi_step"


def test_shell_entrypoint_script_is_not_confirmed(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nENTRYPOINT ["/docker-entrypoint.sh"]\n')
    assert _field(root)["status"] != "confirmed"


def test_no_evidence_is_unknown(tmp_path):
    field = _field(_repo(tmp_path, **{"app.py": "print(1)\n"}))
    assert (field["status"], field["value"], field["reason"]) == ("unknown", None, "no_run_command")


def test_broken_package_json_keeps_docker_result(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "server.js"]\n', **{"package.json": '{"scripts": {},}\n'})
    result = analyze_start_command(root)
    assert result["field"]["status"] == "confirmed"
    assert result["errors"] == [{"code": "parse_error", "path": "package.json"}]


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="심볼릭 링크 필요")
def test_symlink_outside_root_is_not_read(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text('CMD ["node", "secret.js"]\n', encoding="utf-8")
    root = _repo(tmp_path, **{"app.py": "print(1)\n"})
    (root / "Dockerfile").symlink_to(outside)
    assert _field(root)["status"] == "unknown"


def test_line_continuation_and_comments(tmp_path):
    text = '# CMD ["node", "old.js"]\nFROM node:20\ncmd ["node", \\\n     "server.js"]\n'
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert field["value"]["argv"] == ["node", "server.js"]
    assert field["evidence"] == [{"path": "Dockerfile", "line_start": 3, "line_end": 4}]


def test_shell_entrypoint_ignores_cmd(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nENTRYPOINT node server.js\nCMD ["--port", "1"]\n')
    assert _field(root)["value"]["argv"] == ["node", "server.js"]


def test_stage_based_on_earlier_stage_inherits_cmd(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20 AS base\nCMD ["node", "server.js"]\nFROM base\nENV A=1\n')
    assert _field(root)["value"]["argv"] == ["node", "server.js"]


def test_secret_looking_argument_is_masked(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "server.js", "--api-key=abc123secretvalue"]\n')
    assert "abc123secretvalue" not in json.dumps(analyze_start_command(root))


def test_missing_root_is_an_error(tmp_path):
    result = analyze_start_command(tmp_path / "nope")
    assert result["field"]["status"] == "unknown"
    assert result["errors"] == [{"code": "invalid_root", "path": None}]


# ---- 확정하면 안 되는 모양(반례) ----
@pytest.mark.parametrize("dockerfile", [
    "FROM node:20\nCMD [\"node\", 'server.js']\n",              # 깨진 exec 형식은 셸 명령으로 읽지 않는다
    "FROM node:20\nCMD node dist/*.js\n",                       # 글롭
    "FROM node:20\nCMD node server.js # old\n",                 # 셸 주석
    'FROM node:20\nENTRYPOINT ["/app/entrypoint"]\n',           # 확장자 없는 진입 스크립트
    'FROM node:20\nENTRYPOINT ["node"]\nCMD server.js\n',       # exec ENTRYPOINT + shell CMD
    'FROM node:20\nCMD ["npm", "run", "serve"]\n',              # 다른 스크립트 호출
])
def test_shapes_that_are_not_statically_known_are_not_confirmed(tmp_path, dockerfile):
    assert _field(_repo(tmp_path, Dockerfile=dockerfile))["status"] != "confirmed"


def test_prestart_makes_the_package_script_multi_step(tmp_path):
    text = json.dumps({"scripts": {"prestart": "node migrate.js", "start": "node server.js"}})
    assert _field(_repo(tmp_path, **{"package.json": text}))["reason"] == "dynamic_or_multi_step"


def test_exec_prefix_in_shell_form_is_dropped(tmp_path):
    assert _field(_repo(tmp_path, Dockerfile="FROM node:20\nCMD exec node server.js\n"))["value"]["argv"] == ["node", "server.js"]


def test_init_wrapper_before_npm_start_still_follows_the_script(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nENTRYPOINT ["tini", "--"]\nCMD ["npm", "start"]\n',
                 **{"package.json": _pkg("node src/boot.js")})
    assert _field(root)["value"] == {"argv": ["node", "src/boot.js"], "condition": "docker"}


def test_new_entrypoint_drops_cmd_inherited_from_an_earlier_stage(tmp_path):
    text = 'FROM node:20 AS base\nCMD ["server.js"]\nFROM base\nENTRYPOINT ["node", "main.js"]\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "main.js"]


def test_heredoc_body_is_not_an_instruction(tmp_path):
    text = 'FROM node:20\nCMD ["node", "server.js"]\nRUN <<EOT\nCMD ["node", "other.js"]\nEOT\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


@pytest.mark.parametrize("command", [
    'CMD ["node", "s.js", "--header", "Authorization: Bearer abc123secretvalue"]',
    'CMD ["node", "s.js", "--token", "abc123secretvalue"]',
    'CMD ["node", "s.js", "--db=postgres://app:abc123secretvalue@db/x"]',
    "CMD DB_PASSWORD=abc123secretvalue node s.js",
])
def test_secret_values_in_commands_are_never_returned(tmp_path, command):
    assert "abc123secretvalue" not in json.dumps(analyze_start_command(_repo(tmp_path, Dockerfile=f"FROM node:20\n{command}\n")))


DATA = Path(__file__).resolve().parent / "data" / "poc"


@pytest.mark.parametrize("case_id", ["01", "04"])
def test_sample_cases_match_their_answers(case_id):
    answer = json.loads((DATA / "answers" / f"{case_id}.json").read_text(encoding="utf-8"))["fields"]["start_command"]
    got = _field(DATA / "cases" / case_id)
    assert (got["status"], got["value"], got["evidence"]) == (answer["status"], answer["value"], answer["evidence"])


@pytest.mark.parametrize("argv", [
    ["java", "-jar", "a.jar", "--db=jdbc:mysql://db/x?user=app&password=abc123secretvalue"],
    ["java", "-Dspring.datasource.url=jdbc:sqlserver://db;password=abc123secretvalue", "-jar", "a.jar"],
    ["node", "s.js", "--db=postgres://app:p@abc123secretvalue@db/x"],
    ["node", "s.js", "--token", "--password", "abc123secretvalue"],
    ["node", "s.js", "Authorization:abc123secretvalue"],
    ["node", "s.js", '{"password":"abc123secretvalue"}'],
])
def test_secret_parts_inside_an_argument_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    result = analyze_start_command(root)
    assert "abc123secretvalue" not in json.dumps(result)
    assert (result["field"]["status"], result["field"]["reason"]) == ("unknown", "secret_like_argument")
    assert result["field"]["evidence"] == [{"path": "Dockerfile", "line_start": 2, "line_end": 2}]


def test_file_names_that_mention_a_secret_word_are_kept(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "src/token.js"]\n')
    assert _field(root)["value"]["argv"] == ["node", "src/token.js"]


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="심볼릭 링크 필요")
def test_a_service_root_that_is_a_link_is_refused(tmp_path):
    outside = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "outside.js"]\n')
    link = tmp_path / "service"
    link.symlink_to(outside, target_is_directory=True)
    result = analyze_start_command(link)
    assert result["field"]["status"] == "unknown" and result["errors"] == [{"code": "invalid_root", "path": None}]


@pytest.mark.parametrize("argv", [
    ["dotnet", "a.dll", "--Jwt:Secret", "abc123secretvalue"],
    ["dotnet", "a.dll", "--ConnectionStrings:Password", "abc123secretvalue"],
    ["node", "s.js", "--password=", "abc123secretvalue"],
    ["node", "s.js", "password abc123secretvalue: rest"],
    ["node", "s.js", "Bearer abc123secretvalue token=1"],
])
def test_secret_values_next_to_or_before_the_name_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert "abc123secretvalue" not in json.dumps(analyze_start_command(root))


@pytest.mark.parametrize("argv", [
    ["dotnet", "a.dll", "--Secrets:ApiKey", "abc123secretvalue"],
    ["dotnet", "a.dll", "--Credentials:Password", "abc123secretvalue"],
    ["node", "s.js", "--pass", "abc123secretvalue"],
    ["node", "s.js", "--requirepass", "abc123secretvalue"],
    ["node", "s.js", "--auth", "abc123secretvalue"],
    ["node", "s.js", "--key=abc123secretvalue"],
    ["node", "s.js", "-H", "Authorization", "Bearer abc123secretvalue"],
    ["node", "s.js", "REDIS_PASS=abc123secretvalue"],
])
def test_more_secret_argument_shapes_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert "abc123secretvalue" not in json.dumps(analyze_start_command(root))


@pytest.mark.parametrize("argv", [
    ["node", "src/auth/keyboard.js"], ["node", "src/passthrough.js"], ["node", "src/token.js"],
    ["uvicorn", "auth.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers"],
    ["gunicorn", "-b", "0.0.0.0:8000", "-k", "uvicorn.workers.UvicornWorker", "session_service.wsgi:application"],
    ["java", "-Dserver.port=8080", "-jar", "app.jar", "--spring.profiles.active=prod"],
])
def test_ordinary_commands_are_still_returned(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert _field(root)["value"]["argv"] == argv


@pytest.mark.parametrize("argv", [
    ["node", "s.js", "--encryptionKey", "abc123secretvalue"],
    ["node", "s.js", "--signingKey=abc123secretvalue"],
    ["node", "s.js", "--authKey", "abc123secretvalue"],
    ["node", "s.js", "AccountKey=abc123secretvalue"],
    ["node", "s.js", "--header=Bearer abc123secretvalue"],
    ["node", "s.js", "-H", "X: Basic abc123secretvalue"],
    ["node", "s.js", "Bearer", "abc123secretvalue"],
    ["node", "s.js", "-H", "Authorization", "abc123secretvalue"],
    ["node", "s.js", "-H", "Authorization:", "Bearer", "abc123secretvalue"],
    ["node", "s.js", "--url=https://abc123secretvalue@example.test/x"],
    ["node", "s.js", "--url=https://example.test/x?sig=abc123secretvalue"],
    ["node", "s.js", "--session-cookie", "abc123secretvalue"],
])
def test_secret_shapes_in_names_headers_and_urls_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert "abc123secretvalue" not in json.dumps(analyze_start_command(root))


@pytest.mark.parametrize("argv", [
    ["node", "s.js", "--dbpass", "abc123secretvalue"],
    ["node", "s.js", "PGPASS=abc123secretvalue"],
    ["node", "s.js", "DBPass=abc123secretvalue"],
    ["node", "s.js", "--proxyauth", "abc123secretvalue"],
    ["node", "s.js", "--url=https://abc123secretvalue:@host/x"],
    ["node", "s.js", "--url=https://abc123secretvalue:x-oauth-basic@host/x"],
    ["node", "s.js", "--header=Bearer", "abc123secretvalue"],
    ["node", "s.js", "-H", "Authorization:Bearer", "abc123secretvalue"],
    ["node", "s.js", "-H", "Proxy-Authorization", "abc123secretvalue"],
    ["node", "s.js", "Set-Cookie", "abc123secretvalue"],
    ["node", "s.js", "X-API-Key", "abc123secretvalue"],
    ["node", "s.js", "X-Auth-Token", "abc123secretvalue"],
    ["node", "s.js", "--header", "My-Session", "abc123secretvalue"],
])
def test_a_command_with_any_secret_sign_is_withheld(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    result = analyze_start_command(root)
    assert "abc123secretvalue" not in json.dumps(result) and result["field"]["value"] is None


def test_a_secret_in_one_of_two_commands_keeps_only_the_other(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "s.js", "--token", "abc123secretvalue"]\n',
                 **{"package.json": _pkg("node s.js")})
    field = _field(root)
    assert (field["status"], field["reason"]) == ("candidate", "secret_like_argument")
    assert [c["condition"] for c in field["candidates"]] == ["package_script"]
