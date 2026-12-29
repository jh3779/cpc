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


@pytest.mark.parametrize("blank", ["", "   ", "\t", "\r"])
def test_a_blank_line_inside_a_continued_instruction_does_not_end_it(tmp_path, blank):
    """Docker는 이어진 줄 사이의 빈 줄을 건너뛰고 한 명령으로 읽는다(빌드 검사 `NoEmptyContinuation`의 경고 대상)."""
    text = f"FROM node:20\nCMD node \\\n{blank}\n    server.js\n"
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert (field["status"], field["value"]["argv"]) == ("confirmed", ["node", "server.js"])
    assert field["evidence"] == [{"path": "Dockerfile", "line_start": 2, "line_end": 4}]


def test_a_line_after_a_blank_continuation_belongs_to_the_open_instruction(tmp_path):
    """빈 줄 뒤의 `CMD …`는 새 명령이 아니라 앞 명령의 나머지다. 그 줄을 시작 명령으로 확정하지 않는다."""
    text = 'FROM node:20\nRUN echo \\\n\nCMD ["node", "old.js"]\n'
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert (field["status"], field["value"]) == ("unknown", None)


@pytest.mark.parametrize("tail", ["", "\n", "\n\n   \n", "\n# 끝\n"])
def test_an_instruction_still_open_at_the_end_of_the_file_counts(tmp_path, tail):
    """마지막 줄이 `\\`로 끝나도 Docker는 그 명령을 읽는다. 앞의 CMD를 대신 확정하면 틀린 명령이 된다."""
    text = 'FROM node:20\nCMD ["node", "old.js"]\nCMD node new.js \\' + tail
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert (field["status"], field["value"]["argv"]) == ("confirmed", ["node", "new.js"])
    assert field["evidence"] == [{"path": "Dockerfile", "line_start": 3, "line_end": 3}]


def test_a_lone_backslash_at_the_end_of_the_file_is_not_an_instruction(tmp_path):
    field = _field(_repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "server.js"]\n\\\n'))
    assert field["value"]["argv"] == ["node", "server.js"]


@pytest.mark.parametrize("text", [
    'FROM node:20\nCMD ["node", "ser\\\nver.js"]\n',                      # 낱말 가운데에서 끊음
    'FROM node:20\nCMD ["node", "ser\\\n\nver.js"]\n',                    # 그 사이에 빈 줄
    'FROM node:20\nCMD ["node", "ser\\  \n# 주석\nver.js"]\n',             # `\\` 뒤 공백, 사이에 주석
    'FROM node:20\r\nCMD ["node", "ser\\\r\nver.js"]\r\n',               # CRLF
    'FROM node:20\nCMD node\\\n  server.js\n',                            # 공백은 다음 줄의 들여쓰기에서만 온다
    'FROM node:20\nCMD ["node", \\\n  "server.js"]\n',
])
def test_continued_lines_are_joined_without_adding_a_space(tmp_path, text):
    """Docker는 `\\`와 줄바꿈만 지우고 앞뒤를 그대로 붙인다. 공백을 끼우면 `ser\\`+`ver.js`가 `ser ver.js`로 확정된다."""
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert (field["status"], field["value"]["argv"]) == ("confirmed", ["node", "server.js"])


def test_words_joined_by_a_continuation_are_one_word(tmp_path):
    """`CMD node\\` 다음 줄이 들여쓰기 없이 `server.js`이면 Docker가 실행하는 것은 `nodeserver.js`다. `node server.js`로 읽지 않는다."""
    field = _field(_repo(tmp_path, Dockerfile="FROM node:20\nCMD node\\\nserver.js\n"))
    assert (field["status"], field["value"]["argv"]) == ("confirmed", ["nodeserver.js"])
    assert field["evidence"] == [{"path": "Dockerfile", "line_start": 2, "line_end": 3}]


def test_a_blank_line_between_finished_instructions_still_separates_them(tmp_path):
    text = 'FROM node:20\nRUN npm ci\n\n   \nCMD ["node", "server.js"]\n'
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert field["value"]["argv"] == ["node", "server.js"]
    assert field["evidence"] == [{"path": "Dockerfile", "line_start": 5, "line_end": 5}]


def test_shell_entrypoint_ignores_cmd(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nENTRYPOINT node server.js\nCMD ["--port", "1"]\n')
    assert _field(root)["value"]["argv"] == ["node", "server.js"]


def test_stage_based_on_earlier_stage_inherits_cmd(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20 AS base\nCMD ["node", "server.js"]\nFROM base\nENV A=1\n')
    assert _field(root)["value"]["argv"] == ["node", "server.js"]


def test_secret_looking_argument_is_masked(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "server.js", "--api-key=Zq9xV2mN7rT4"]\n')
    assert "Zq9xV2mN7rT4" not in json.dumps(analyze_start_command(root))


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
    'CMD ["node", "s.js", "--header", "Authorization: Bearer Zq9xV2mN7rT4"]',
    'CMD ["node", "s.js", "--token", "Zq9xV2mN7rT4"]',
    'CMD ["node", "s.js", "--db=postgres://app:Zq9xV2mN7rT4@db/x"]',
    "CMD DB_PASSWORD=Zq9xV2mN7rT4 node s.js",
])
def test_secret_values_in_commands_are_never_returned(tmp_path, command):
    assert "Zq9xV2mN7rT4" not in json.dumps(analyze_start_command(_repo(tmp_path, Dockerfile=f"FROM node:20\n{command}\n")))


DATA = Path(__file__).resolve().parent / "data" / "poc"


@pytest.mark.parametrize("case_id", ["01", "04"])
def test_sample_cases_match_their_answers(case_id):
    answer = json.loads((DATA / "answers" / f"{case_id}.json").read_text(encoding="utf-8"))["fields"]["start_command"]
    got = _field(DATA / "cases" / case_id)
    assert (got["status"], got["value"], got["evidence"]) == (answer["status"], answer["value"], answer["evidence"])


@pytest.mark.parametrize("argv", [
    ["java", "-jar", "a.jar", "--db=jdbc:mysql://db/x?user=app&password=Zq9xV2mN7rT4"],
    ["java", "-Dspring.datasource.url=jdbc:sqlserver://db;password=Zq9xV2mN7rT4", "-jar", "a.jar"],
    ["node", "s.js", "--db=postgres://app:p@Zq9xV2mN7rT4@db/x"],
    ["node", "s.js", "--token", "--password", "Zq9xV2mN7rT4"],
    ["node", "s.js", "Authorization:Zq9xV2mN7rT4"],
    ["node", "s.js", '{"password":"Zq9xV2mN7rT4"}'],
])
def test_secret_parts_inside_an_argument_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    result = analyze_start_command(root)
    assert "Zq9xV2mN7rT4" not in json.dumps(result)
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
    ["dotnet", "a.dll", "--Jwt:Secret", "Zq9xV2mN7rT4"],
    ["dotnet", "a.dll", "--ConnectionStrings:Password", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--password=", "Zq9xV2mN7rT4"],
    ["node", "s.js", "password Zq9xV2mN7rT4: rest"],
    ["node", "s.js", "Bearer Zq9xV2mN7rT4 token=1"],
])
def test_secret_values_next_to_or_before_the_name_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert "Zq9xV2mN7rT4" not in json.dumps(analyze_start_command(root))


@pytest.mark.parametrize("argv", [
    ["dotnet", "a.dll", "--Secrets:ApiKey", "Zq9xV2mN7rT4"],
    ["dotnet", "a.dll", "--Credentials:Password", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--pass", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--requirepass", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--auth", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--key=Zq9xV2mN7rT4"],
    ["node", "s.js", "-H", "Authorization", "Bearer Zq9xV2mN7rT4"],
    ["node", "s.js", "REDIS_PASS=Zq9xV2mN7rT4"],
])
def test_more_secret_argument_shapes_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert "Zq9xV2mN7rT4" not in json.dumps(analyze_start_command(root))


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
    ["node", "s.js", "--encryptionKey", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--signingKey=Zq9xV2mN7rT4"],
    ["node", "s.js", "--authKey", "Zq9xV2mN7rT4"],
    ["node", "s.js", "AccountKey=Zq9xV2mN7rT4"],
    ["node", "s.js", "--header=Bearer Zq9xV2mN7rT4"],
    ["node", "s.js", "-H", "X: Basic Zq9xV2mN7rT4"],
    ["node", "s.js", "Bearer", "Zq9xV2mN7rT4"],
    ["node", "s.js", "-H", "Authorization", "Zq9xV2mN7rT4"],
    ["node", "s.js", "-H", "Authorization:", "Bearer", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--url=https://Zq9xV2mN7rT4@example.test/x"],
    ["node", "s.js", "--url=https://example.test/x?sig=Zq9xV2mN7rT4"],
    ["node", "s.js", "--session-cookie", "Zq9xV2mN7rT4"],
])
def test_secret_shapes_in_names_headers_and_urls_are_masked(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    assert "Zq9xV2mN7rT4" not in json.dumps(analyze_start_command(root))


@pytest.mark.parametrize("argv", [
    ["node", "s.js", "--dbpass", "Zq9xV2mN7rT4"],
    ["node", "s.js", "PGPASS=Zq9xV2mN7rT4"],
    ["node", "s.js", "DBPass=Zq9xV2mN7rT4"],
    ["node", "s.js", "--proxyauth", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--url=https://Zq9xV2mN7rT4:@host/x"],
    ["node", "s.js", "--url=https://Zq9xV2mN7rT4:x-oauth-basic@host/x"],
    ["node", "s.js", "--header=Bearer", "Zq9xV2mN7rT4"],
    ["node", "s.js", "-H", "Authorization:Bearer", "Zq9xV2mN7rT4"],
    ["node", "s.js", "-H", "Proxy-Authorization", "Zq9xV2mN7rT4"],
    ["node", "s.js", "Set-Cookie", "Zq9xV2mN7rT4"],
    ["node", "s.js", "X-API-Key", "Zq9xV2mN7rT4"],
    ["node", "s.js", "X-Auth-Token", "Zq9xV2mN7rT4"],
    ["node", "s.js", "--header", "My-Session", "Zq9xV2mN7rT4"],
])
def test_a_command_with_any_secret_sign_is_withheld(tmp_path, argv):
    root = _repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {json.dumps(argv)}\n")
    result = analyze_start_command(root)
    assert "Zq9xV2mN7rT4" not in json.dumps(result) and result["field"]["value"] is None


def test_a_secret_in_one_of_two_commands_keeps_only_the_other(tmp_path):
    root = _repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "s.js", "--token", "Zq9xV2mN7rT4"]\n',
                 **{"package.json": _pkg("node s.js")})
    field = _field(root)
    assert (field["status"], field["reason"]) == ("candidate", "secret_like_argument")
    assert [c["condition"] for c in field["candidates"]] == ["package_script"]


@pytest.mark.parametrize("files, argvs", [
    ({"Dockerfile": "FROM node:20\nCMD PORT=8000 node server.js\n"}, [["node", "server.js"]]),
    ({"package.json": _pkg("NODE_ENV=production PORT=3000 node server.js")}, [["node", "server.js"]]),
    ({"package.json": _pkg("NODE_ENV=production exec node server.js")}, [["node", "server.js"]]),
    ({"Dockerfile": "FROM node:20\nCMD NODE_ENV=production npm start\n", "package.json": _pkg("node boot.js")}, [["node", "boot.js"]]),
    ({"Dockerfile": 'FROM node:20\nCMD ["npm", "start"]\n', "package.json": _pkg("NODE_ENV=production node boot.js")}, [["node", "boot.js"]]),
])
def test_an_environment_assignment_is_never_part_of_a_confirmed_command(tmp_path, files, argvs):
    field = _field(_repo(tmp_path, **files))
    assert (field["status"], field["value"], field["reason"]) == ("candidate", None, "environment_assignment")
    assert [c["argv"] for c in field["candidates"]] == argvs


@pytest.mark.parametrize("dockerfile", [
    'CMD ["PORT=8000", "node", "server.js"]\n',
    "CMD tini -- MODE=x node server.js\n",
    'CMD ["tini", "--", "MODE=x", "node", "server.js"]\n',
    'ENTRYPOINT ["tini", "--"]\nCMD ["MODE=x", "node", "server.js"]\n',
    'ENTRYPOINT ["MODE=x"]\nCMD ["node", "server.js"]\n',
])
def test_an_assignment_outside_a_shell_is_a_program_name_and_is_not_rewritten(tmp_path, dockerfile):
    """배열형과 init 래퍼 뒤의 `이름=값`은 대입이 아니라 실행 파일 이름이다. 지워서 없는 명령을 만들지 않는다."""
    field = _field(_repo(tmp_path, Dockerfile="FROM node:20\n" + dockerfile))
    assert (field["status"], field["value"], field["candidates"]) == ("unknown", None, [])


def test_a_package_script_assignment_after_an_init_wrapper_is_not_rewritten(tmp_path):
    field = _field(_repo(tmp_path, **{"package.json": _pkg("tini -- MODE=x node server.js")}))
    assert (field["status"], field["value"], field["candidates"]) == ("unknown", None, [])


@pytest.mark.parametrize("text, line", [
    ('{\n  "config": {"scripts": {\n    "start": "node wrong.js"}},\n  "scripts": {\n    "start": "node right.js"\n  }\n}\n', 5),
    ('{\n  "scripts": {\n    "x": {"start": "node wrong.js"},\n    "start": "node right.js"\n  },\n  "start": "node wrong.js"\n}\n', 4),
    ('{\n  "scripts": {"start": "node wrong.js"},\n  "scripts": {\n    "start": "node right.js"\n  }\n}\n', 4),
    ('{\n  "description": "\\"scripts\\": {\\"start\\": 1}",\n  "scripts": {\n    "st\\u0061rt": "node right.js"\n  }\n}\n', 4),
])
def test_the_evidence_line_is_the_top_level_start_script(tmp_path, text, line):
    field = _field(_repo(tmp_path, **{"package.json": text}))
    assert field["value"]["argv"] == ["node", "right.js"]
    assert field["evidence"] == [{"path": "package.json", "line_start": line, "line_end": line}]


@pytest.mark.parametrize("body", [
    'RUN <<-EOF\n EOF\n CMD ["node", "fake.js"]\n\tEOF\n',
    'RUN <<EOF\n\tEOF\nCMD ["node", "fake.js"]\nEOF\n',
    'RUN <<EOF\nEOF \nCMD ["node", "fake.js"]\nEOF\n',
])
def test_only_an_exact_terminator_closes_a_heredoc(tmp_path, body):
    field = _field(_repo(tmp_path, Dockerfile='FROM node:20\nCMD ["node", "server.js"]\n' + body))
    assert field["value"]["argv"] == ["node", "server.js"]


def test_tab_indented_terminator_closes_a_dash_heredoc(tmp_path):
    text = 'FROM node:20\nRUN <<-EOF\n\techo hi\n\tEOF\nCMD ["node", "server.js"]\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


@pytest.mark.parametrize("line", [
    'RUN ["echo", "<<EOF"]', 'RUN ["echo", "<<-EOF"]', 'RUN echo "<<EOF"', "RUN echo 'a <<EOF b'", "RUN echo $((1 <<EOF))",
    "RUN cat <<<EOF", "RUN echo a # <<EOF", 'COPY ["a<<EOF", "/x"]',
])
def test_a_heredoc_mark_that_is_never_closed_does_not_hide_the_next_command(tmp_path, line):
    text = f'FROM node:20\n{line}\nCMD ["node", "server.js"]\n'
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert field["value"]["argv"] == ["node", "server.js"] and field["evidence"][0]["line_start"] == 3


# 아래 두 목록은 BuildKit의 `parser_heredoc_test.go`에 있는 모양을 포함한다
@pytest.mark.parametrize("line, end", [
    ("RUN cat <<BUILD-SCRIPT", "BUILD-SCRIPT"), ("RUN cat <<'BUILD-SCRIPT'", "BUILD-SCRIPT"), ('RUN cat <<-"a.b c"', "\ta.b c"), ("RUN cat <<\\EOF", "EOF"),
    ("RUN 3<<EOF", "EOF"), ("RUN <<끝", "끝"), ("RUN <<EOF;", "EOF;"), ("RUN <<eo'f'", "eof"), ("RUN <<eo\\'f", "eo'f"), ("RUN <<'e'o\\'f", "eo'f"),
    ("RUN <<'one two'", "one two"), ("RUN <<E\\\\\\", "E\\"), ("RUN <<$EOF", "$EOF"), ("COPY <<file.txt /dest", "file.txt"),
    ("RUN --mount=type=cache,target=/foo <<MOUNT", "MOUNT"), ("ONBUILD RUN <<EOF", "EOF"), ("COPY <<A <<B /dest", "A\nCMD x\nB"),
])
def test_a_heredoc_name_is_the_whole_word(tmp_path, line, end):
    text = f'FROM node:20\nCMD ["node", "server.js"]\n{line}\nCMD ["node", "fake.js"]\n{end}\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


@pytest.mark.parametrize("line", [
    'RUN ["echo", "<<EOF"]', 'RUN echo "<<EOF"', "RUN echo '<<EOF'", 'RUN echo "a \\" <<EOF"', "RUN cat <<<EOF", "COPY input<<EOF /tmp/input",
    "ADD a<<EOF b<<EOF /tmp/", 'COPY --chown=1 ["a", "<<EOF"]', "LABEL a=1 <<EOF", "RUN cat <<- EOF", "RUN cat <<''",
])
def test_a_mark_that_is_only_text_is_not_closed_by_a_later_line(tmp_path, line):
    """뒤의 진짜 heredoc 본문에 같은 이름의 줄이 있어도 그 사이의 시작 명령을 지나치지 않는다."""
    text = f'FROM node:20\n{line}\nCMD ["node", "server.js"]\nCOPY <<DATA /tmp/payload\nEOF\nDATA\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


@pytest.mark.parametrize("line, end", [
    ("RUN <<  EOF  > foo", "EOF"), ("COPY in<< <<EOF /tmp/", "EOF"), ("COPY << <<EOF /tmp/", "EOF"), ("COPY <<A in<< <<EOF /tmp/", "A\nCMD x\nEOF"),
])
def test_a_command_that_docker_versions_read_differently_is_not_settled(tmp_path, line, end):
    """`<<` 뒤의 공백을 낱말에 잇는지는 BuildKit 버전마다 다르다. 그래서 달라지는 시작 명령은 고르지 않는다."""
    field = _field(_repo(tmp_path, Dockerfile=f'FROM node:20\nCMD ["node", "server.js"]\n{line}\nCMD ["node", "fake.js"]\n{end}\n'))
    assert (field["status"], field["reason"]) == ("unknown", "dynamic_or_multi_step") and field["evidence"][0]["line_start"] == 2


@pytest.mark.parametrize("start, line", [("ENTRYPOINT node server.js", 2), ('CMD ["node", "server.js"]', 2)])
def test_the_same_command_in_both_readings_is_kept(tmp_path, start, line):
    """본문에서 달라지는 것이 실행할 명령을 바꾸지 않으면 그대로 확정한다. 셸 형식 ENTRYPOINT는 CMD를 쓰지 않는다."""
    body = 'CMD ["node", "worker.js"]' if start.startswith("ENTRYPOINT") else 'CMD ["node", "server.js"]'
    field = _field(_repo(tmp_path, Dockerfile=f"FROM node:20\n{start}\nCOPY in<< <<EOF /tmp/\n{body}\nEOF\n"))
    assert field["value"]["argv"] == ["node", "server.js"] and field["evidence"][0]["line_start"] == line


def test_every_line_that_makes_up_the_command_is_kept_as_evidence(tmp_path):
    """명령은 같아도 어느 줄의 CMD인지는 읽는 규칙마다 다르다. 파일 이름이 적힌 줄이 근거에서 빠지면 안 된다."""
    text = 'FROM node:20\nENTRYPOINT ["node"]\nCMD ["server.js"]\nCOPY in<< <<EOF /tmp/\nCMD ["server.js"]\nEOF\n'
    field = _field(_repo(tmp_path, Dockerfile=text))
    assert field["value"]["argv"] == ["node", "server.js"] and [e["line_start"] for e in field["evidence"]] == [2, 3, 5]


def test_a_heredoc_with_a_spaced_name_before_the_command_changes_nothing(tmp_path):
    text = 'FROM node:20\nRUN <<  EOF\nCMD ["node", "fake.js"]\nEOF\nCMD ["node", "server.js"]\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


def test_a_literal_mark_before_a_real_heredoc_keeps_both_apart(tmp_path):
    text = 'FROM node:20\nRUN ["echo", "<<A"]\nRUN cat <<B\nCMD ["node", "fake.js"]\nB\nCMD ["node", "server.js"]\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


@pytest.mark.parametrize("head, joined", [
    ("# escape=`\n", False), ("#  Escape = ` \n", False), ("# syntax=docker/dockerfile:1\n# escape=`\n", False), ("\ufeff# escape=`\n", False),
    ("", True), ("# escape=\\\n", True), ("# note\n# escape=`\n", True), ("# note=1\n# escape=`\n", True), ("\n# escape=`\n", True), ("FROM a\n# escape=`\n", True),
])
def test_the_escape_directive_chooses_what_joins_lines(tmp_path, head, joined):
    """지시문은 파일 맨 앞에서만 듣는다. 백틱으로 정하면 줄 끝의 `\\`는 글자라 다음 줄이 따로 읽힌다."""
    field = _field(_repo(tmp_path, Dockerfile=head + 'FROM node:20\nCMD ["node", "server.js"]\nRUN true # \\\n\nCMD ["node", "next.js"]\n'))
    assert field["value"]["argv"] == ["node", "server.js" if joined else "next.js"]


def test_a_backtick_joins_lines_when_the_file_says_so(tmp_path):
    text = '# escape=`\nFROM node:20\nCMD ["node", `\n  "server.js"]\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "server.js"]


def test_a_doubled_escape_does_not_join_lines(tmp_path):
    text = 'FROM node:20\nCMD ["node", "server.js"]\nRUN echo a\\\\\nCMD ["node", "next.js"]\n'
    assert _field(_repo(tmp_path, Dockerfile=text))["value"]["argv"] == ["node", "next.js"]


# ---- 셸 명령은 「대입 → exec(선택) → 프로그램」 순서만 받는다 ----
@pytest.mark.parametrize("command", [
    "exec MODE=x node server.js", "MODE=x exec Y=1 node server.js", "exec exec node server.js", "MODE=x exec",
    "cd app", ". ./env.cfg", "source env.cfg", "export A=1", "umask 022", "! node server.js", "time node server.js",
    "command node server.js", "(node server.js)", "node ~/server.js",
    "read PORT", "readonly A", "wait", "exit 0", "true", "echo ready", "shift", "getopts a opt", "return", "break", "continue",
    "test -f server.js",
])
@pytest.mark.parametrize("where", ["dockerfile", "package_script"])
def test_a_shell_word_that_is_not_the_program_is_never_reported_as_the_command(tmp_path, command, where):
    files = {"Dockerfile": f"FROM node:20\nCMD {command}\n"} if where == "dockerfile" else {"package.json": _pkg(command)}
    field = _field(_repo(tmp_path, **files))
    assert (field["status"], field["value"], field["candidates"]) == ("unknown", None, [])


@pytest.mark.parametrize("command", ['["exec", "node", "server.js"]', '["tini", "--", "exec", "node", "server.js"]'])
def test_exec_is_not_a_program_in_the_array_form(tmp_path, command):
    field = _field(_repo(tmp_path, Dockerfile=f"FROM node:20\nCMD {command}\n"))
    assert (field["status"], field["candidates"]) == ("unknown", [])


@pytest.mark.parametrize("files", [
    {"Dockerfile": "FROM node:20\nCMD exec node server.js\n"},
    {"package.json": _pkg("exec node server.js")},
])
def test_a_leading_exec_is_still_dropped(tmp_path, files):
    field = _field(_repo(tmp_path, **files))
    assert (field["status"], field["value"]["argv"]) == ("confirmed", ["node", "server.js"])
