"""④ 빌드 도구·빌드 명령 판정(#417 PoC). 저장소의 명령은 읽기만 하고 실행하지 않는다."""
from __future__ import annotations

import json
import os
import random
import subprocess
from pathlib import Path

import pytest

from server_guard.build_rules import _Broken, _segments, detect_build
from server_guard.build_run_mock import FIXTURES, RESPONSES

CASES = Path(__file__).parent / "data" / "poc"
UVICORN = 'CMD ["uvicorn", "app.main:app"]\n'


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _detect(tmp_path: Path, files: dict[str, str]) -> tuple[dict, dict, list]:
    result = detect_build(_repo(tmp_path, files))
    return result["fields"]["build_tool"], result["fields"]["build_command"], result["errors"]


def _docker(*runs: str, tail: str = UVICORN) -> str:
    return "FROM base\nCOPY . .\n" + "".join(f"RUN {run}\n" for run in runs) + tail


def _pkg(**scripts: str) -> str:
    return json.dumps({"scripts": scripts}, indent=2) + "\n"


def _values(item: dict) -> list[str]:
    return [option["value"] for option in item["candidates"]]


@pytest.mark.parametrize("scenario", list(FIXTURES))
def test_fixtures_give_the_agreed_status_and_value(tmp_path, scenario):
    tool, command, errors = _detect(tmp_path, FIXTURES[scenario])
    expected = RESPONSES[scenario]
    for actual, name in ((tool, "build_tool"), (command, "build_command")):
        wanted = expected["fields"][name]
        assert (actual["status"], actual["value"], actual["reason"]) == (wanted["status"], wanted["value"], wanted["reason"])
    assert errors == expected["errors"]


def test_case_01_matches_the_draft_answer():
    answer = json.loads((CASES / "answers/01.json").read_text(encoding="utf-8"))["fields"]
    fields = detect_build(CASES / "cases/01")["fields"]
    assert fields == {name: answer[name] for name in ("build_tool", "build_command")}


def test_case_04_needs_no_build_and_does_not_guess_npm():
    fields = detect_build(CASES / "cases/04")["fields"]
    assert (fields["build_tool"]["status"], fields["build_tool"]["reason"]) == ("unknown", "no_package_manager_evidence")
    assert (fields["build_command"]["status"], fields["build_command"]["reason"]) == ("not_applicable", "runs_source_directly")


def test_lock_file_and_build_script(tmp_path):
    tool, command, _ = _detect(tmp_path, {"package-lock.json": "{}", "package.json": _pkg(build="tsc", start="node dist/s.js")})
    assert (tool["value"], tool["evidence"]) == ("npm", [{"path": "package-lock.json", "line_start": 1, "line_end": 1}])
    assert (command["value"], command["evidence"]) == ("npm run build", [{"path": "package.json", "line_start": 3, "line_end": 3}])


def test_a_large_lock_file_is_still_evidence(tmp_path):
    tool, _, errors = _detect(tmp_path, {"yarn.lock": "x" * 100_000, "package.json": _pkg(build="tsc")})
    assert tool["value"] == "yarn" and not errors


def test_build_script_without_a_package_manager_is_only_a_candidate(tmp_path):
    tool, command, _ = _detect(tmp_path, {"package.json": _pkg(build="tsc")})
    assert tool["status"] == "unknown"
    assert (command["status"], _values(command), command["reason"]) == ("candidate", ["npm run build"], "no_package_manager_evidence")


def test_docker_command_and_script_are_both_cited(tmp_path):
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(build="tsc"), "Dockerfile": _docker("cd /app && npm run build")})
    assert command["value"] == "npm run build"
    assert [(e["path"], e["line_start"]) for e in command["evidence"]] == [("package.json", 3), ("Dockerfile", 3)]


@pytest.mark.parametrize("run,tool,value", [
    ("./gradlew bootJar", "gradle", "./gradlew bootJar"),
    ("chmod +x gradlew && ./gradlew :app:bootJar -x test --no-daemon", "gradle", "./gradlew :app:bootJar -x test --no-daemon"),
    ("mvn -B package -DskipTests", "maven", "mvn -B package -DskipTests"),
    ("pip install poetry && poetry build", "poetry", "poetry build"),
    ("--mount=type=cache,target=/root/.m2 ./mvnw clean package", "maven", "./mvnw clean package"),
    ('["gradle", "build"]', "gradle", "gradle build"),
])
def test_docker_build_commands(tmp_path, run, tool, value):
    found, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run, tail='CMD ["java", "-jar", "app.jar"]\n')})
    assert (found["status"], found["value"]) == ("confirmed", tool)
    assert (command["status"], command["value"]) == ("confirmed", value)


def test_gradle_file_alone_does_not_invent_a_command(tmp_path):
    tool, command, _ = _detect(tmp_path, {"build.gradle": "plugins {}\n"})
    assert tool["value"] == "gradle"
    assert (command["status"], command["reason"]) == ("unknown", "no_build_command")


@pytest.mark.parametrize("run,tool", [
    ("pip install -r requirements.txt", "pip"), ("python -m pip install -r requirements.txt", "pip"),
    ("uv pip install -r requirements.txt", "uv"), ("pip install uv && uv sync", "uv"),
    ("pip install --upgrade pip && pip install poetry==1.8 && poetry install", "poetry"),
])
def test_install_commands_name_the_tool_but_are_not_builds(tmp_path, run, tool):
    found, command, _ = _detect(tmp_path, {"requirements.txt": "fastapi\n", "Dockerfile": _docker(run)})
    assert (found["status"], found["value"]) == ("confirmed", tool)
    assert (command["status"], command["reason"]) == ("not_applicable", "install_only")


def test_requirements_alone_do_not_confirm_pip(tmp_path):
    tool, _, _ = _detect(tmp_path, {"requirements.txt": "fastapi\n"})
    assert (tool["status"], tool["reason"]) == ("unknown", "no_package_manager_evidence")


def test_pyproject_table_alone_is_only_a_candidate(tmp_path):
    tool, _, _ = _detect(tmp_path, {"pyproject.toml": "[tool.poetry]\nname = 'x'\n"})
    assert (tool["status"], _values(tool)) == ("candidate", ["poetry"])


def test_different_tools_are_candidates(tmp_path):
    tool, _, _ = _detect(tmp_path, {"package-lock.json": "{}", "Dockerfile": _docker("yarn install")})
    assert (tool["status"], _values(tool), tool["reason"]) == ("candidate", ["npm", "yarn"], "conflicting_evidence")


def test_different_build_commands_are_candidates(tmp_path):
    _, command, _ = _detect(tmp_path, {"package-lock.json": "{}", "package.json": _pkg(build="tsc"), "Dockerfile": _docker("npx tsc -p .")})
    assert (command["status"], _values(command)) == ("candidate", ["npx tsc -p .", "npm run build"])
    assert command["reason"] == "execution_condition_not_selected"


@pytest.mark.parametrize("run", [
    "make", "bash build.sh", "./gradlew $TASK", "npm run compile", "npm --prefix client run build", "cd client && npm run build", "cd /srv/client && npm run build",
    "(npm run build)", "npm run build > log", "<<EOF\nnpm run build\nEOF", "playwright install", "python manage.py collectstatic",
])
def test_an_unclear_step_is_neither_confirmed_nor_called_unnecessary(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"Dockerfile": "FROM base\nWORKDIR /srv\n" + f"RUN {run}\n" + UVICORN})
    assert (command["status"], command["value"]) == ("unknown", None)


def test_a_build_after_moving_to_another_folder_is_not_confirmed(tmp_path):
    docker = "FROM node:20\nWORKDIR /srv\nRUN npm ci\nWORKDIR /srv/client\nRUN npm run build\n" + UVICORN
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(build="tsc"), "Dockerfile": docker})
    assert (command["status"], command["reason"]) == ("candidate", "dynamic_or_multi_step")


def test_an_assignment_before_the_command_is_kept(tmp_path):
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(build="tsc"), "Dockerfile": _docker("NODE_ENV=production npm run build")})
    assert (command["status"], command["value"]) == ("confirmed", "NODE_ENV=production npm run build")


def test_a_called_script_that_does_not_exist_is_not_confirmed(tmp_path):
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(start="node s.js"), "Dockerfile": _docker("npm run build")})
    assert (command["status"], command["reason"]) == ("candidate", "conflicting_evidence")


@pytest.mark.parametrize("start", ["node dist/server.js", "node server.js", "java -jar app.jar"])
def test_a_start_command_that_needs_a_missing_build_is_unknown(tmp_path, start):
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(start=start)})
    assert (command["status"], command["reason"]) == ("unknown", "no_build_command")


@pytest.mark.parametrize("run", ["npm run build", "./gradlew bootJar", "npm ci"])
def test_an_unreadable_package_json_leaves_the_command_unknown(tmp_path, run):
    tool, command, errors = _detect(tmp_path, {"package.json": "{", "Dockerfile": _docker(run)})
    assert tool["status"] == "confirmed"                        # 도구는 Dockerfile의 명령 줄이 직접 뒷받침한다
    assert (command["status"], command["value"], command["candidates"], command["reason"]) == ("unknown", None, [], "parse_error")
    assert errors == [{"code": "parse_error", "path": "package.json"}]


def test_another_unreadable_file_lowers_the_command_to_a_candidate(tmp_path):
    _, command, errors = _detect(tmp_path, {"pyproject.toml": "[", "Dockerfile": _docker("npx tsc")})
    assert (command["status"], command["reason"], _values(command)) == ("candidate", "parse_error", ["npx tsc"])
    assert errors == [{"code": "parse_error", "path": "pyproject.toml"}]


@pytest.mark.parametrize("run,reason", [
    ("mvn package -Dtoken=Zq9xV2mN7rT4", "secret_like_argument"), ("mvn package -Dcache=/Users/someone/x", "local_path"),
])
def test_unsafe_commands_are_withheld_but_cited(tmp_path, run, reason):
    _, command, errors = _detect(tmp_path, {"Dockerfile": _docker(run)})
    assert (command["status"], command["reason"], command["evidence"][0]["line_start"]) == ("unknown", reason, 3)
    assert "Zq9xV2mN7rT4" not in str(command) and "someone" not in str(command) and not errors


@pytest.mark.parametrize("run", [
    "npm run build:auth", "npm run build:token", "yarn build:oauth", "npm run build:auth -- --prod",
    "./gradlew :auth-service:bootJar", "./gradlew build -x :auth:test",
])
def test_a_script_or_task_name_is_not_a_secret(tmp_path, run):
    package = _pkg(**{"build:auth": "tsc", "build:token": "tsc", "build:oauth": "tsc"})
    _, command, _ = _detect(tmp_path, {"package.json": package, "Dockerfile": _docker(run)})
    assert (command["status"], command["value"]) == ("confirmed", run)


@pytest.mark.parametrize("run", ["npm run build:auth -- --token=Zq9xV2mN7rT4", "./gradlew build --args token:Zq9xV2mN7rT4"])
def test_a_value_after_the_name_is_still_withheld(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(**{"build:auth": "tsc"}), "Dockerfile": _docker(run)})
    assert (command["status"], command["reason"]) == ("unknown", "secret_like_argument")
    assert "Zq9xV2mN7rT4" not in str(command)


@pytest.mark.parametrize("run,reason", [
    ("npm run build:auth --mode=production", "secret_like_argument"), ("npm run build:auth -- --mode=production", "secret_like_argument"),
    ("npm run build:web -- --base=/app/", "local_path"),
])
def test_a_withheld_command_is_not_replaced_by_the_root_script(tmp_path, run, reason):
    package = _pkg(**{"build": "tsc", "build:auth": "tsc", "build:web": "tsc"})
    _, command, _ = _detect(tmp_path, {"package-lock.json": "{}", "package.json": package, "Dockerfile": _docker(run)})
    assert (command["status"], command["value"], command["candidates"], command["reason"]) == ("unknown", None, [], reason)
    assert [(e["path"], e["line_start"]) for e in command["evidence"]] == [("Dockerfile", 3)]


def test_an_unsafe_command_does_not_remove_the_other_candidate(tmp_path):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker("./gradlew build", "mvn package -Dtoken=Zq9xV2mN7rT4")})
    assert (command["status"], _values(command)) == ("candidate", ["./gradlew build"])


def test_links_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("RUN npm run build\n", encoding="utf-8")
    root = _repo(tmp_path, {"README.md": ""})
    (root / "Dockerfile").symlink_to(outside)
    os.link(outside, root / "yarn.lock")
    result = detect_build(root)
    assert [item["status"] for item in result["fields"].values()] == ["unknown", "unknown"]
    assert {(e["code"], e["path"]) for e in result["errors"]} == {("unsafe_file", "Dockerfile"), ("unsafe_file", "yarn.lock")}


@pytest.mark.parametrize("runs", [
    ["custom-transform && vite build"], ["custom-transform", "vite build"], ["vite build", "custom-transform"],
])
def test_an_unknown_step_next_to_a_build_leaves_the_command_unknown(tmp_path, runs):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(*runs)})
    assert (command["status"], command["value"], command["candidates"], command["reason"]) == ("unknown", None, [], "dynamic_or_multi_step")
    assert {e["line_start"] for e in command["evidence"]} == {3 + i for i in range(len(runs))}     # 모르는 단계의 줄도 남긴다


@pytest.mark.parametrize("run", [
    "npm --prefix client run build", "turbo run build --filter=web", "nx build api", "bun run build",
    "yarn workspace web build", "pnpm --filter web build",
])
def test_a_workspace_build_does_not_confirm_the_root_script(tmp_path, run):
    lock = {"yarn": "yarn.lock", "pnpm": "pnpm-lock.yaml"}.get(run.split()[0], "package-lock.json")
    _, command, _ = _detect(tmp_path, {lock: "", "package.json": _pkg(build="tsc"), "Dockerfile": _docker(run)})
    assert (command["status"], command["value"], command["candidates"]) == ("unknown", None, [])
    assert ("Dockerfile", 3) in [(e["path"], e["line_start"]) for e in command["evidence"]]


@pytest.mark.parametrize("run", ["npm run build && npm prune --omit=dev", "npm -g install pnpm && npm run build", "apt-get update && npm run build"])
def test_a_known_harmless_step_does_not_hide_the_build(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"package-lock.json": "{}", "package.json": _pkg(build="tsc"), "Dockerfile": _docker(run)})
    assert (command["status"], command["value"]) == ("confirmed", "npm run build")


@pytest.mark.parametrize("run,tool", [
    ("poetry --directory build install", "poetry"), ("poetry -C build install", "poetry"), ("uv --directory build sync", "uv"),
    ("yarn --network-timeout 100000", "yarn"), ("pip --no-cache-dir install -r requirements.txt", "pip"),
    ("./gradlew -g build dependencies", "gradle"), ("mvn -P package dependency:go-offline", "maven"),
])
def test_an_option_value_is_not_the_subcommand(tmp_path, run, tool):
    found, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run)})
    assert (found["status"], found["value"]) == ("confirmed", tool)
    assert (command["status"], command["reason"]) == ("not_applicable", "install_only")


@pytest.mark.parametrize("run", [
    "poetry --not-known build install", "uv --not-known sync build", "yarn --not-known build install", "npm run --not-known build compile",
    "./gradlew --not-known build dependencies", "mvn --not-known package validate", "npx -p tsc other", "vite --not-known build preview",
    "poetry --directory client build", "uv build --directory client",
    "yarn -- build", "./gradlew -p client", "./gradlew build -x build",
])
def test_an_option_that_may_take_a_value_is_not_confirmed(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run)})          # 설치로 잘못 읽으면 not_applicable이 된다
    assert (command["status"], command["value"]) == ("unknown", None)


@pytest.mark.parametrize("run", [
    "npm --loglevel warn run build", "npm run --silent build", "yarn --silent build", "npx --yes tsc -p .", "poetry -n build",
    "mvn -B -ntp -DskipTests -s settings.xml clean package", "./gradlew --no-daemon -Pprod --console plain build",
])
def test_known_options_before_the_subcommand_keep_the_build(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"package.json": _pkg(**{"build": "tsc"}) if "npx" not in run else _pkg(), "Dockerfile": _docker(run)})
    assert run in ([command["value"]] + _values(command))


@pytest.mark.parametrize("start", [
    "python generated.py", "python dist/app.py", "python ../app.py", "python " + "a" * 400 + ".py", "node " + "a" * 400 + ".js",
])
def test_a_source_file_that_is_not_there_is_not_run_directly(tmp_path, start):
    files = {"Dockerfile": f"FROM base\nCMD {json.dumps(start.split())}\n", "dist/app.py": "", "requirements.txt": ""}
    _, command, _ = _detect(tmp_path, files)
    assert (command["status"], command["reason"]) == ("unknown", "no_build_command")


def test_an_existing_python_file_is_run_directly(tmp_path):
    _, command, _ = _detect(tmp_path, {"Dockerfile": 'FROM base\nCMD ["python", "app.py"]\n', "app.py": ""})
    assert (command["status"], command["reason"]) == ("not_applicable", "runs_source_directly")


def test_a_linked_source_file_is_not_run_directly(tmp_path):
    root = _repo(tmp_path, {"Dockerfile": 'FROM base\nCMD ["python", "app.py"]\n'})
    (tmp_path / "outside.py").write_text("", encoding="utf-8")
    (root / "app.py").symlink_to(tmp_path / "outside.py")
    assert detect_build(root)["fields"]["build_command"]["status"] == "unknown"


@pytest.mark.parametrize("folder", ["build", "src"])
@pytest.mark.parametrize("start", ["python current/app.py", "node current/app.js"])
def test_a_source_file_behind_a_linked_folder_is_not_run_directly(tmp_path, start, folder):
    docker = f"FROM base\nCMD {json.dumps(start.split())}\n"
    root = _repo(tmp_path, {"Dockerfile": docker, f"{folder}/app.py": "", f"{folder}/app.js": ""})
    (root / "current").symlink_to(folder, target_is_directory=True)          # 이전 빌드의 산출물을 가리킬 수 있다
    command = detect_build(root)["fields"]["build_command"]
    assert (command["status"], command["reason"]) == ("unknown", "no_build_command")


def test_repeated_npx_does_not_stop_the_analysis(tmp_path):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker("npx " * 3000 + "tsc")})
    assert command["status"] == "unknown"


def test_run_status_tells_a_partial_failure(tmp_path):
    root = _repo(tmp_path, {"package.json": _pkg(build="tsc")})
    assert detect_build(root)["run_status"] == "success"
    (root / "package.json").write_text("{", encoding="utf-8")
    assert detect_build(root)["run_status"] == "partial_failure"


def test_a_missing_root_is_a_failure(tmp_path):
    assert detect_build(tmp_path / "nope") == {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}


@pytest.mark.parametrize("blank", ["", "\n", "# 주석\n"])
def test_a_blank_or_comment_line_does_not_end_a_continued_run(tmp_path, blank):
    """Docker는 이어 쓴 줄 사이의 빈 줄을 건너뛰고 한 명령으로 실행한다."""
    run = "npm ci && \\\n" + blank + "    custom-transform"
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run), "package.json": _pkg(build="tsc")})
    assert (command["status"], command["reason"]) == ("unknown", "dynamic_or_multi_step")


@pytest.mark.parametrize("blank", ["", "\n"])
def test_a_build_after_a_blank_continued_line_is_not_missed(tmp_path, blank):
    run = "npm ci && \\\n" + blank + "    npx tsc"
    files = {"Dockerfile": _docker(run, tail='CMD ["node", "server.js"]\n'),
             "package.json": _pkg(start="node server.js"), "server.js": ""}
    _, command, _ = _detect(tmp_path, files)
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


def test_a_run_left_continued_at_the_end_of_the_file_is_still_read(tmp_path):
    _, command, _ = _detect(tmp_path, {"Dockerfile": "FROM base\nRUN npm ci && custom-transform \\",
                                       "package.json": _pkg(build="tsc")})
    assert (command["status"], command["reason"]) == ("unknown", "dynamic_or_multi_step")


def test_a_word_split_over_two_lines_stays_one_word(tmp_path):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker("npx ts\\\nc"), "package.json": _pkg()})
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


def test_a_root_name_that_is_too_long_is_a_failure(tmp_path):
    assert detect_build(tmp_path / ("a" * 400))["run_status"] == "failure"


@pytest.mark.parametrize("flags", ["", "--network=none "])
def test_an_array_run_does_not_open_a_heredoc(tmp_path, flags):
    """이어 붙이면 `<<END`가 되어도 배열 안의 문자열이다. 뒤의 `RUN`을 삼키지 않는다."""
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(flags + '["echo", "<\\\n<END"]', "npx tsc"),
                                       "package.json": _pkg()})
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


@pytest.mark.parametrize("run", ["npx tsc &&", "npx tsc ||", "npx tsc |", "&& npx tsc", "npm ci && ; npx tsc"])
def test_an_operator_without_a_command_is_not_confirmed(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run), "package.json": _pkg()})
    assert (command["status"], command["reason"]) == ("unknown", "dynamic_or_multi_step")


def test_a_command_cut_off_at_the_end_of_the_file_is_not_confirmed(tmp_path):
    _, command, _ = _detect(tmp_path, {"Dockerfile": "FROM base\nRUN npx tsc && \\", "package.json": _pkg()})
    assert (command["status"], command["reason"]) == ("unknown", "dynamic_or_multi_step")


@pytest.mark.parametrize("run", ["npx tsc;", "npx tsc ; echo done"])
def test_a_semicolon_may_end_a_command(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run), "package.json": _pkg()})
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


@pytest.mark.parametrize("broken", ["npm ci &&", "npm ci ||", "| tee log", "npm ci ;; echo a", "echo 'a",
                                    "echo '${NAME}' && echo 'ready", "echo '$(date)' \"a", 'echo "${NAME} ready', "echo $(date", "echo ${NAME",
                                    "echo '`' && echo 'a", "echo `date", """echo "`printf '%s' '`'`\"""", "echo `echo 'a`", 'echo "$(( 1 + `printf %s \\"` ))"', 'echo "`printf %s \\"`"', 'echo \\$(date) "a', 'echo "$(printf "a)"'])
def test_a_broken_run_keeps_a_later_build_from_being_offered(tmp_path, broken):
    """셸이 실행하지 못하는 줄이 있으면 뒤의 명령도 고르지 않고, 그 줄을 근거로 남긴다."""
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(broken, "npx tsc"), "package.json": _pkg(build="tsc")})
    assert (command["status"], command["reason"]) == ("unknown", "dynamic_or_multi_step")
    assert command["evidence"] == [{"path": "Dockerfile", "line_start": 3, "line_end": 3}]


@pytest.mark.parametrize("tail", ["'|'", '"&&"', "\\;", "\\|", '"a; b"', "'#'", '"say \\"|\\""'])
def test_a_quoted_operator_is_only_text(tmp_path, tail):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker("npx tsc && echo " + tail), "package.json": _pkg()})
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="셸 문법 대조에는 /bin/sh가 필요하다")
def test_broken_commands_match_the_shell_syntax_check():
    words = ["a", "b", "&&", "||", "|", ";", "'|'", '"&&"', "\\;", "\\|", "'", '"', "# c'"]
    pick = random.Random(417)
    for _ in range(1500):
        line = " ".join(pick.choice(words) for _ in range(pick.randint(1, 6)))
        refused = subprocess.run(["/bin/sh", "-n", "-c", line], capture_output=True).returncode != 0
        try:
            _segments(line)
        except _Broken:
            assert refused, line
        else:
            assert not refused, line


@pytest.mark.parametrize("run", ["npx tsc && echo foo\\|#bar", "npx tsc && echo foo\\ #bar", "npx tsc && echo 'a '#b"])
def test_a_hash_inside_a_word_is_not_a_comment(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run), "package.json": _pkg()})
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


@pytest.mark.parametrize("run", ["""echo "$(printf '%s' '(')\"""", """echo "$(printf '%s' ')')\"""", """echo "$(printf '%s' '$(')\"""", """echo "$(printf '%s' '`')\"""", 'echo "$((1 + 2))"', 'echo "$(( 1 + `echo 2` ))"',
                                 """echo "`printf '%s' '\\`'`\"""", "echo `echo \\`date\\``",
                                 'echo "$(echo `printf %s \\"`)"', 'echo `printf %s \\"`', 'echo "`printf %s \\"a\\"`"'])
def test_a_quoted_mark_inside_a_command_is_only_a_letter(tmp_path, run):
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run, "npx tsc"), "package.json": _pkg()})
    assert (command["status"], command["value"]) == ("confirmed", "npx tsc")


@pytest.mark.parametrize("head, run, status", [
    ('FROM base\nSHELL ["/bin/bash", "-c"]\n', 'echo "$(( 1 + `printf 2 \\"` ))"', "candidate"), ('FROM base AS a\nSHELL ["bash", "-c"]\nFROM a\n', 'echo "$(( 1 + `printf 2 \\"` ))"', "candidate"),
    ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "$(( 1 + `printf 2 \\"` ))" &&', "unknown"), ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "$(( 1 + `printf 2 \\"` ))" | | cat', "unknown"),
    ('ARG BASE=a\nFROM base AS a\nSHELL ["bash", "-c"]\nFROM ${BASE}\n', 'echo "$(( 1 + `printf 2 \\"` ))"', "candidate"), ("ARG BASE=x\nFROM $BASE\n", 'echo "a', "unknown"),
    ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "$(( 1 + `printf 2 \\"` ))" && echo "$(printf "%s" "a | | b")"', "candidate"), ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "$(( 1 + `printf 2 \\"` ))" > /dev/null', "candidate"),
    ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "$(( 1 + `printf 2 \\"` ))" > /dev/null &&', "unknown"), ("FROM base\n", "echo a > /dev/null &&", "unknown"), ("FROM base\n", "echo a 2>&1 | | cat", "unknown"),
    ("FROM base\n", "echo a > && echo b", "unknown"), ("FROM base\n", 'echo "$(printf "%s" "a | | b")" | | cat', "unknown"), ("FROM base\n", 'echo "$(printf "%s" "a | | b")"', "candidate"),
    ("FROM base\n", "echo a 2>&1 | cat > /dev/null", "candidate"),
    ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'ready' &&", "unknown"),
    ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'ready' ||", "unknown"),
    ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'ready' |", "unknown"),
    ("FROM base\n", "echo $'ready' &&", "unknown"),
    ("FROM base\n", "echo $'ready' ||", "unknown"),
    ("FROM base\n", "echo $'ready' |", "unknown"),
    ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'ready'", "confirmed"), ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'it\\'s' &&", "unknown"), ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'a | | b' && echo b", "confirmed"), ("FROM base\n", "echo a && !", "unknown"), ("FROM base\n", "! echo a", "unknown"),
    ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'it\\'s && b'", "candidate"),
    ('FROM base\nSHELL ["bash", "-c"]\n', "echo $'it\\' && node --version", "unknown"), ("FROM base\n", "echo $'it\\' && node --version", "candidate"), ('FROM base\nSHELL ["zsh", "-c"]\n', "echo $'it\\' && node --version", "candidate"),
    ("FROM base\n", 'echo "$(( 1 + `printf %s \\"` ))"', "unknown"), ('FROM base AS a\nSHELL ["bash", "-c"]\nFROM base\n', 'echo "$(( 1 + `printf %s \\"` ))"', "unknown"),
    ('FROM base\nSHELL ["/bin/sh", "-c"]\n', 'echo "$(( 1 + `printf %s \\"` ))"', "unknown"), ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "a', "unknown"),
    ('FROM base\nSHELL ["bash", "-c"]\n', 'echo "$((1 + 2))"', "confirmed")])
def test_a_quote_that_shells_read_differently_is_only_unclear(tmp_path, head, run, status):
    """`SHELL`로 Bash를 쓰면 `"$((…`\\"`…))"`가 정상일 수 있어 뒤의 빌드 명령을 지우지 않는다."""
    _, command, _ = _detect(tmp_path, {"Dockerfile": f"{head}COPY . .\nRUN {run}\nRUN npx tsc\n" + UVICORN, "package.json": _pkg()})
    assert (command["status"], _values(command) if status == "candidate" else command["value"]) == \
        (status, ["npx tsc"] if status == "candidate" else "npx tsc" if status == "confirmed" else None)


BROKEN = "RUN echo 'a\n"


@pytest.mark.parametrize("docker, offered", [
    ("FROM a AS debug\n" + BROKEN + "FROM a AS production\nRUN npx tsc\n", True),                       # 최종 이미지가 `debug`를 쓰지 않는다
    ('FROM a AS debug\nSHELL ["/bin/bash", "-c"]\nRUN echo $\'it\\\' && node -v\nFROM a\nRUN npx tsc\n', True),
    ("FROM a AS Debug\n" + BROKEN + "FROM debug\nRUN npx tsc\n", False), ("FROM a AS debug\n" + BROKEN + "FROM a\nCOPY --from=debug /x /x\nRUN npx tsc\n", False),
    ("FROM a\n" + BROKEN + "FROM a\nCOPY --chown=node --from=0 /x /x\nRUN npx tsc\n", False), ("FROM a\n" + BROKEN + "FROM a\nFROM a\nCOPY --from=1 /x /x\nRUN npx tsc\n", True),
    ("FROM a AS debug\n" + BROKEN + "FROM a\nRUN --mount=type=bind,from=debug,target=/x npx tsc\n", False),
    ("FROM a AS x\n" + BROKEN + "FROM a AS y\nCOPY --from=x /x /x\nFROM y\nRUN npx tsc\n", False),                 # 한 단계 건너 쓴다
    ("ARG BASE=debug\nFROM a AS debug\n" + BROKEN + "FROM ${BASE}\nRUN npx tsc\n", False),                       # 어느 단계인지 모르면 쓰는 것으로 본다
    ("FROM a AS debug\nRUN npx tsc\nFROM a\n" + BROKEN, False),
    # 단계를 가리키는 것은 `COPY --from`과 `RUN --mount`의 `from`뿐이다
    *[("FROM a AS debug\n" + BROKEN + f"FROM a\n{line}\nRUN npx tsc\n", True) for line in (
        "LABEL note=from=debug", "LABEL note=from=$X", "ENV X=from=debug", "RUN echo from=debug", "RUN echo --mount=from=debug", "COPY a --from=debug /x",
        "LABEL note=from=" + "9" * 4500, "COPY --from=" + "9" * 4500 + " /x /x", "COPY --from=\u0660 /x /x", "RUN --mount=type=bind,source=from=debug,target=/x echo a")],
    *[("FROM a AS debug\n" + BROKEN + f"FROM a\n{line}\nRUN npx tsc\n", False) for line in (
        "COPY --chown=a --from=$X /x /x", "COPY --from=000 /x /x", 'RUN --mount="type=bind,from=debug,target=/x y" echo a',
        "RUN --network=none --mount=type=cache,target=/c,from=debug echo a", "ONBUILD COPY --from=debug /x /x",
        "COPY --exclude=team\\'s --from=debug /src /app", 'COPY --exclude="a\\"b" --from=debug /src /app', "COPY --exclude=a\\ b --from=debug /src /app",
        "COPY --exclude=it's --from=debug /src /app", "COPY --exclude=a\t--from=debug /src /app")],
    ("FROM a\nRUN --mount=type=bind,source=team\\'s,target=/x npx tsc\n" + "FROM a AS debug\n" + BROKEN + "FROM a\nRUN npx tsc\n", True),
    # 만들 수 없는 단계의 모르는 명령은 최종 빌드와 무관하다. 다른 단계의 것은 그대로 보수적으로 본다
    ("FROM a AS debug\nRUN curl --version\n" + BROKEN + "FROM a\nRUN npx tsc\n", True),
    ("FROM a AS debug\n" + BROKEN + "FROM debug AS more\nRUN curl --version\nFROM a\nRUN npx tsc\n", True),
    ("FROM a AS debug\n" + BROKEN + "FROM a\nRUN curl --version\nRUN npx tsc\n", False),
])
def test_only_a_broken_run_that_the_image_needs_hides_the_build(tmp_path, docker, offered):
    _, command, _ = _detect(tmp_path, {"Dockerfile": docker, "package.json": _pkg()})
    assert (command["status"], _values(command)) == (("candidate", ["npx tsc"]) if offered else ("unknown", []))


@pytest.mark.parametrize("option, status", [('--network="none', "unknown"), ("--network='none", "unknown"), ('--network=none"', "unknown"), ("--mount=type=cache,target=/it's", "unknown"),
                                            ('--network="none"', "confirmed"), ("--mount=type=cache,target=/it\\'s", "confirmed"), ("--network=none --security=sandbox", "confirmed")])
def test_an_option_with_an_open_quote_breaks_the_run(tmp_path, option, status):
    _, command, _ = _detect(tmp_path, {"Dockerfile": f"FROM a\nRUN {option} npx tsc\n", "package.json": _pkg()})
    assert command["status"] == status


def test_a_build_in_a_stage_that_cannot_be_built_is_not_offered(tmp_path):
    docker = "FROM a AS debug\nRUN npx vite build\n" + BROKEN + "FROM debug AS more\nRUN npx webpack\nFROM a\nRUN npx tsc\n"
    _, command, _ = _detect(tmp_path, {"Dockerfile": docker, "package.json": _pkg()})
    assert (command["status"], _values(command)) == ("candidate", ["npx tsc"])


@pytest.mark.parametrize("run", ['echo "$(printf "%s" "it\'s ready")"', 'echo "`printf "%s" "it\'s"`"',
                                 "echo $'it\\'s'", 'echo "${NAME:-"it\'s"}"',
                                 """echo "`printf '%s' '\"'`\"""", """echo "$(echo "${NAME:-it's}" '(')\""""])
def test_syntax_that_cannot_be_read_is_only_unclear(tmp_path, run):
    """셸은 실행하는 줄이므로 다른 줄의 빌드 명령을 지우지 않는다."""
    _, command, _ = _detect(tmp_path, {"Dockerfile": _docker(run, "npx tsc"), "package.json": _pkg()})
    assert (command["status"], _values(command)) == ("candidate", ["npx tsc"])
