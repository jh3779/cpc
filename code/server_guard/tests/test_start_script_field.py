"""`start_script`: 시작할 때 도는 셸 스크립트 하나와, 그 파일을 이미지에 넣은 줄."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.start_command import analyze_start_command
from server_guard.start_script_field import find_start_script

SCRIPT = '#!/bin/sh\nexec python worker.py\n'
PASSES_ON = '#!/bin/sh\nexec "$@"\n'


def _find(root: Path, files: dict[str, str], executable: bool = True) -> dict:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755 if executable and text.startswith("#!") else 0o644)
    root = root.resolve()
    return find_start_script(root, analyze_start_command(root)["field"])


def _lines(proofs: list[dict]) -> list[tuple]:
    return [(proof["path"], proof["line_start"], proof["line_end"]) for proof in proofs]


def _package(**scripts: str) -> str:
    return json.dumps({"scripts": scripts}, indent=1)


def _docker(*lines: str) -> str:
    return "\n".join(("FROM python:3.12", "WORKDIR /app", *lines)) + "\n"


# ---- Docker ----

@pytest.mark.parametrize("lines, copied", [
    (["COPY . .", 'ENTRYPOINT ["/app/run.sh"]'], 3),
    (["COPY . .", "RUN pip list", "CMD ./run.sh"], 3),
    (["COPY run.sh /usr/local/bin/", "COPY src ./src", 'CMD ["run.sh"]'], 3),
    (["COPY src ./src", "ADD run.sh ./", 'CMD ["sh", "run.sh"]'], 4),
    (["COPY src /app/", "COPY . .", "COPY src ./src", 'ENTRYPOINT ["/app/run.sh"]'], 4)])
def test_a_script_points_at_the_line_that_starts_it_and_the_line_that_copies_it(tmp_path, lines, copied):
    found = _find(tmp_path, {"Dockerfile": _docker(*lines), "run.sh": SCRIPT, "src/a.py": ""})
    field = found["field"]
    assert (field["status"], field["value"], field["reason"]) == ("confirmed", "run.sh", None) and found["errors"] == []
    assert _lines(field["evidence"]) == [("Dockerfile", copied, copied), ("Dockerfile", 2 + len(lines), 2 + len(lines))]


def test_a_copy_written_over_several_lines_is_one_piece_of_evidence(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY a.py \\", "  run.sh \\", "  ./", 'CMD ["./run.sh"]'), "run.sh": SCRIPT, "a.py": ""})["field"]
    assert _lines(field["evidence"]) == [("Dockerfile", 3, 5), ("Dockerfile", 6, 6)]


def test_the_path_starts_at_the_service_folder_not_at_the_container(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY docker/start.sh /start.sh", 'CMD ["/start.sh"]'), "docker/start.sh": SCRIPT})["field"]
    assert field["value"] == "docker/start.sh"


def test_a_script_that_is_not_in_the_repository_is_unknown(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'ENTRYPOINT ["docker-entrypoint.sh"]')})["field"]
    assert (field["status"], field["reason"], _lines(field["evidence"])) == ("unknown", "script_not_found", [("Dockerfile", 4, 4)])


def test_a_missing_script_in_one_way_keeps_the_other_from_being_confirmed(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'ENTRYPOINT ["docker-entrypoint.sh"]'), "package.json": _package(start="sh run.sh"), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("candidate", "start_command_unresolved")


def test_windows_line_endings_do_not_change_the_lines(tmp_path):
    (tmp_path / "Dockerfile").write_bytes(_docker("COPY a.py \\", "  run.sh ./", 'CMD ["./run.sh"]').replace("\n", "\r\n").encode())
    field = _find(tmp_path, {"run.sh": SCRIPT, "a.py": ""})["field"]
    assert _lines(field["evidence"]) == [("Dockerfile", 3, 4), ("Dockerfile", 5, 5)]


def test_two_scripts_that_both_run_are_candidates(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'ENTRYPOINT ["/app/first.sh"]', 'CMD ["/app/second.sh"]'), "first.sh": PASSES_ON, "second.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("candidate", "multiple_scripts")
    assert [option["value"] for option in field["candidates"]] == ["first.sh", "second.sh"]


def test_a_script_given_to_another_program_may_not_run(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["sh", "-n", "run.sh"]'), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("candidate", "start_command_unresolved")
    assert [option["value"] for option in field["candidates"]] == ["run.sh"]


# ---- 스크립트가 아닌 시작 명령 ----

@pytest.mark.parametrize("command", ['["python", "worker.py"]', '["python", "worker.py", "/app/launch"]'])
def test_a_confirmed_command_that_is_not_a_script_is_not_applicable(tmp_path, command):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", f"CMD {command}"), "launch": SCRIPT, "worker.py": ""})["field"]
    assert (field["status"], field["reason"], field["evidence"]) == ("not_applicable", "not_a_script", [])


def test_a_confirmed_program_that_turns_out_to_be_a_script_is_not_hidden(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["/app/launch"]'), "launch": SCRIPT})["field"]
    assert (field["status"], field["value"]) == ("confirmed", "launch")


def test_no_start_command_and_an_unresolved_one_have_different_reasons(tmp_path):
    assert _find(tmp_path / "a", {"Dockerfile": _docker("COPY . .")})["field"]["reason"] == "no_run_command"
    several = _find(tmp_path / "b", {"Dockerfile": _docker("COPY . .", "CMD python a.py && python b.py")})["field"]
    assert (several["status"], several["reason"], _lines(several["evidence"])) == ("unknown", "start_command_unresolved", [("Dockerfile", 4, 4)])


# ---- package.json ----

def test_a_package_script_can_start_a_shell_script(tmp_path):
    field = _find(tmp_path, {"package.json": _package(build="tsc", start="sh ./scripts/run.sh"), "scripts/run.sh": SCRIPT})["field"]
    assert (field["status"], field["value"], _lines(field["evidence"])) == ("confirmed", "scripts/run.sh", [("package.json", 4, 4)])


def test_docker_that_follows_the_package_script_is_not_another_way_to_start(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["npm", "start"]'), "package.json": _package(start="sh run.sh"), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["value"]) == ("confirmed", "run.sh")


def test_docker_that_follows_the_package_script_shows_the_line_that_copies_it(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY package.json ./", "COPY run.sh ./", 'CMD ["npm", "start"]'), "package.json": _package(start="sh run.sh"), "run.sh": SCRIPT})["field"]
    assert (field["status"], _lines(field["evidence"])) == ("confirmed", [("Dockerfile", 4, 4), ("Dockerfile", 5, 5), ("package.json", 3, 3)])


@pytest.mark.parametrize("files", [
    {"Dockerfile": _docker("COPY package.json ./", 'CMD ["npm", "start"]')},
    {"Dockerfile": _docker("COPY package.json ./", 'ENTRYPOINT ["npm"]', 'CMD ["start"]')},
    {"Dockerfile": _docker("COPY . /other", 'CMD ["npm", "start"]')},
    {"Dockerfile": _docker("COPY . .", 'CMD ["npm", "start"]'), ".dockerignore": "*.sh\n"}])
def test_a_script_that_is_not_in_the_image_is_only_a_candidate(tmp_path, files):
    """내 컴퓨터의 `npm start`로는 돌지만 이미지에는 그 파일이 없다."""
    field = _find(tmp_path, {**files, "package.json": _package(start="sh run.sh"), "run.sh": SCRIPT})["field"]
    assert (field["status"], [option["value"] for option in field["candidates"]]) == ("candidate", ["run.sh"])


def test_a_script_that_the_image_may_leave_out_is_only_a_candidate(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["./run.sh"]'), ".dockerignore": "run.sh\n", "run.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("candidate", "container_path_unverified")


@pytest.mark.parametrize("start", ["node server.js", "node a.js && node b.js"])
def test_a_script_that_only_one_way_of_starting_uses_is_a_candidate(tmp_path, start):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["./run.sh"]'), "package.json": _package(start=start), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("candidate", "execution_condition_not_selected")
    assert [option["value"] for option in field["candidates"]] == ["run.sh"]


def test_the_same_script_in_both_ways_is_confirmed_with_both_lines(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["./run.sh"]'), "package.json": _package(start="./run.sh"), "run.sh": SCRIPT})["field"]
    assert field["status"] == "confirmed" and [line[:2] for line in _lines(field["evidence"])] == [("Dockerfile", 3), ("Dockerfile", 4), ("package.json", 3)]


@pytest.mark.parametrize("start", ["cat <<EOF run.sh", '["run.sh"]', "sh run.sh \\", "echo\nCMD ./run.sh"])
def test_text_that_docker_would_read_differently_is_not_guessed(tmp_path, start):
    field = _find(tmp_path, {"package.json": _package(start=start), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("unknown", "start_command_unresolved")


# ---- 실행 권한 ----

@pytest.mark.parametrize("lines", [
    ["COPY . .", 'ENTRYPOINT ["/app/run.sh"]'], ["COPY . .", 'CMD ["tini", "--", "./run.sh"]'], ["COPY . .", "CMD sh -c ./run.sh"], ["COPY run.sh /usr/local/bin/", 'CMD ["run.sh"]'],
    ["RUN chmod +x run.sh", "COPY . .", 'CMD ["./run.sh"]'], ["COPY . .", "RUN chmod +x /other/run.sh", 'CMD ["./run.sh"]'], ["COPY . .", "RUN chmod u+x run.sh", 'CMD ["./run.sh"]'],
    ["COPY . .", "RUN chmod 744 run.sh", 'CMD ["./run.sh"]'], ["COPY . .", "RUN if [ -f x ]; then true; chmod +x run.sh; fi", 'CMD ["./run.sh"]'],
    ["COPY . .", "RUN test -f x || chmod +x run.sh", 'CMD ["./run.sh"]'], ["COPY . .", "RUN chmod +x run.sh", "COPY run.sh ./", 'CMD ["./run.sh"]'],
    ["COPY . .", "RUN cd /tmp && chmod +x run.sh", 'CMD ["./run.sh"]'], ["COPY --chmod=644 . .", 'CMD ["./run.sh"]'], ["COPY . .", "RUN chmod +x run.sh && chmod 600 run.sh", 'CMD ["./run.sh"]']])
def test_a_script_that_may_not_be_allowed_to_run_is_only_a_candidate(tmp_path, lines):
    field = _find(tmp_path, {"Dockerfile": _docker(*lines), "run.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["reason"]) == ("candidate", "exec_permission_unverified")
    assert [option["value"] for option in field["candidates"]] == ["run.sh"] and field["candidates"][0]["evidence"]


@pytest.mark.parametrize("lines", [
    ["COPY . .", 'CMD ["sh", "run.sh"]'], ["COPY . .", "CMD bash ./run.sh"], ["COPY . .", "RUN chmod +x run.sh", 'CMD ["./run.sh"]'],
    ["COPY . .", 'RUN ["chmod", "a+x", "/app/run.sh"]', 'CMD ["./run.sh"]'], ["COPY . .", "RUN pip list && chmod 0755 ./run.sh", 'CMD ["./run.sh"]'],
    ["COPY . .", "RUN chmod +x *.sh", 'CMD ["./run.sh"]'], ["COPY . .", "RUN chmod -R 755 /app", 'CMD ["./run.sh"]'], ["COPY --chmod=755 . .", 'CMD ["./run.sh"]'],
    ["COPY run.sh /usr/local/bin/", "RUN chmod +x /usr/local/bin/run.sh", 'CMD ["run.sh"]'], ["COPY . .", "RUN cd / && chmod +x app/run.sh", 'CMD ["./run.sh"]']])
def test_a_script_that_is_allowed_to_run_is_confirmed(tmp_path, lines):
    field = _find(tmp_path, {"Dockerfile": _docker(*lines), "run.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["value"]) == ("confirmed", "run.sh")


@pytest.mark.parametrize("run", [
    "if [ -f run.sh ]; then chmod 644 run.sh; fi", "test -f x || chmod 644 run.sh", "chmod 644 run.sh; true", "chmod -x run.sh", "chmod a-x run.sh || true",
    "find . -name '*.sh' -exec chmod 644 {} +", "find . -type f | xargs chmod 644", "bash -c 'chmod 644 run.sh'", "chmod $MODE run.sh", "chmod 644 $FILES",
    "for f in *.sh; do chmod 644 $f; done", "cd / && chmod 600 app/run.sh", "chmod -R go-x /app", "chmod u=rwx,go= run.sh", "chmod 711 run.sh",
    "chmod --reference=README.md run.sh", "chmod 644 */run.sh ./run.sh", "<<EOF\nchmod 644 run.sh\nEOF", "if true; then cd /app; chmod 644 run.sh; fi",
    "echo `chmod 644 run.sh`", "echo $(chmod 644 run.sh)", 'echo "$(chmod 644 run.sh)"', 'echo "`chmod 644 run.sh`"'])
def test_a_build_step_that_may_take_the_permission_away_keeps_the_script_a_candidate(tmp_path, run):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=755 . .", "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["reason"]) == ("candidate", "exec_permission_unverified")


@pytest.mark.parametrize("run", [
    "false && chmod +x run.sh; true", "chmod +x run.sh || true", "exit 0; chmod +x run.sh", "(false && chmod +x run.sh); true", "false && cd /tmp; chmod +x run.sh",
    "true || chmod +x run.sh && ls", "sleep 1 & chmod +x other.sh", "echo chmod +x run.sh", "echo 'chmod +x run.sh'", "--mount=type=bind,target=/app chmod +x run.sh",
    "ls # && chmod +x run.sh", "chmod a=x run.sh", "chmod +r run.sh", "chmod 600 run.sh && chmod +x run.sh"])
def test_a_permission_that_may_not_have_been_given_is_not_counted(tmp_path, run):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["reason"]) == ("candidate", "exec_permission_unverified")


@pytest.mark.parametrize("run", [
    "chmod 600 /root/.ssh/id || true", "if [ -f x ]; then chmod 644 other.txt; fi", "chmod g+w run.sh || true", "find . -name '*.sh' -exec chmod +x {} \\;",
    "chmod 700 $HOME/.ssh && chmod 755 run.sh", "chmod -R a+rX .", "ls; chmod 755 run.sh", "chmod 644 a/run.sh", "chmod 755 run.sh 2>/dev/null"])
def test_a_build_step_that_cannot_take_the_permission_away_changes_nothing(tmp_path, run):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=755 . .", "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT})["field"]
    assert (field["status"], field["value"]) == ("confirmed", "run.sh")


@pytest.mark.parametrize("run", [
    "echo ';' chmod +x run.sh", "echo \";\" chmod +x run.sh", "echo \\; chmod +x run.sh", "echo '&&' chmod +x run.sh", "echo a';'b chmod +x run.sh", "echo 'a\" ;' chmod +x run.sh",
    "echo \"it's ;\" chmod +x run.sh", "echo '#' ';' chmod +x run.sh", "echo '>' ';' chmod +x run.sh"])
def test_a_quoted_separator_does_not_start_a_command(tmp_path, run):
    """셸은 따옴표 안의 `;`를 글자로 읽으므로 `chmod`는 돌지 않는다."""
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=644 . .", "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["reason"]) == ("candidate", "exec_permission_unverified")


@pytest.mark.parametrize("run", [
    "umask 077 && chmod +x,u+w run.sh", "umask 077; chmod +x run.sh", "umask 077 && chmod =rx run.sh", "umask 027 && chmod +rx run.sh", "cd - && chmod +x run.sh",
    "pushd /tmp && chmod +x run.sh", ". ./setup.sh; chmod +x run.sh", "eval \"$STEP\"; chmod +x run.sh", "chmod +x 'run.sh", "chmod +x run.sh | cat",
    "if [ -f x ]; then . ./setup.sh; fi; chmod +x run.sh", "echo `true; chmod +x run.sh && ls`", "(sleep 1; chmod 600 run.sh) & ls; chmod +x run.sh"])
def test_a_permission_that_depends_on_something_else_is_not_counted(tmp_path, run):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=444 . .", "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["reason"]) == ("candidate", "exec_permission_unverified")


@pytest.mark.parametrize("run", [
    "echo ready; chmod +x run.sh", "echo 'a;b' && chmod +x run.sh", "echo \"it's\"; chmod +x run.sh", "umask 077 && chmod a+x run.sh", "umask 077 && chmod 755 run.sh",
    "chmod '+x' \"run.sh\"", "pip install 'x[y]' >/dev/null 2>&1 && chmod +x run.sh", "find . -name x -exec ls {} \\; && chmod +x run.sh", "ls;chmod +x run.sh", "chmod +x ru'n.s'h"])
def test_a_permission_given_next_to_quotes_is_still_counted(tmp_path, run):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=644 . .", "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["value"]) == ("confirmed", "run.sh")


@pytest.mark.parametrize("shell, run, status", [
    ('["/bin/bash", "-O", "dotglob", "-c"]', "chmod a-x *", "candidate"), ('["/bin/bash", "-c"]', "shopt -s dotglob; chmod a-x *", "candidate"), ('["/bin/bash", "-c"]', "chmod a-x other", "confirmed"),
    ('["/bin/bash", "-n", "-c"]', "ls", "confirmed"), ('["/bin/bash", "-c"]', "chmod a-x .start.sh", "candidate")])
def test_a_wildcard_may_reach_a_hidden_file_when_it_takes_the_permission(tmp_path, shell, run, status):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=755 . .", "SHELL " + shell, "RUN " + run, 'CMD ["./.start.sh"]'), ".start.sh": SCRIPT})["field"]
    assert field["status"] == status


@pytest.mark.parametrize("shell, status", [
    ('["/bin/bash", "-c"]', "confirmed"), ('["/bin/bash", "-euxo", "pipefail", "-c"]', "confirmed"), ('["/bin/bash", "-o", "pipefail", "-c"]', "confirmed"), ('["/bin/sh", "-ec"]', "confirmed"),
    ('["/bin/bash", "-n", "-c"]', "candidate"), ('["/bin/echo"]', "candidate"), ('["pwsh", "-Command"]', "candidate"), ("bash -c", "candidate")])
def test_a_permission_is_counted_only_in_a_shell_that_runs_it(tmp_path, shell, status):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", "SHELL " + shell, "RUN chmod +x run.sh", 'CMD ["./run.sh"]'), "run.sh": SCRIPT}, executable=False)["field"]
    assert field["status"] == status


@pytest.mark.parametrize("run, status", [
    ('["chmod", "0755", "/app/run.sh"]', "confirmed"), ('["/bin/sh", "-c", "chmod 0755 run.sh"]', "candidate"), ('["chmod", "0644", "run.sh"]', "candidate"), ("chmod 0755 run.sh", "candidate")])
def test_a_command_run_without_the_shell_does_not_depend_on_it(tmp_path, run, status):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=644 . .", 'SHELL ["/bin/bash", "-lc"]', "RUN " + run, 'CMD ["./run.sh"]'), "run.sh": SCRIPT}, executable=False)["field"]
    assert field["status"] == status


@pytest.mark.parametrize("target, status", [("*", "candidate"), ("?start.sh", "candidate"), (".*.sh", "confirmed"), (".start.sh", "confirmed")])
def test_a_wildcard_does_not_reach_a_hidden_file(tmp_path, target, status):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", f"RUN chmod +x {target}", 'CMD ["./.start.sh"]'), ".start.sh": SCRIPT}, executable=False)["field"]
    assert field["status"] == status


def test_an_image_can_take_the_permission_away(tmp_path):
    field = _find(tmp_path, {"Dockerfile": _docker("COPY --chmod=644 run.sh ./", 'CMD ["./run.sh"]'), "run.sh": SCRIPT})["field"]
    assert field["reason"] == "exec_permission_unverified"


@pytest.mark.parametrize("start, status", [("./run.sh", "candidate"), ("sh run.sh", "confirmed")])
def test_a_package_script_needs_the_permission_in_the_repository(tmp_path, start, status):
    assert _find(tmp_path, {"package.json": _package(start=start), "run.sh": SCRIPT}, executable=False)["field"]["status"] == status


def test_a_script_started_by_another_script_needs_the_permission(tmp_path):
    """`exec "$@"`는 받은 파일을 직접 실행한다. 이때는 스크립트가 둘이라 이미 후보다."""
    field = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'ENTRYPOINT ["sh", "first.sh"]', 'CMD ["/app/second.sh"]'), "first.sh": PASSES_ON, "second.sh": SCRIPT}, executable=False)["field"]
    assert (field["status"], field["reason"]) == ("candidate", "multiple_scripts")


def test_many_permission_lines_are_read_quickly(tmp_path):
    lines = ["COPY --chmod=755 a b"] * 800
    assert _find(tmp_path, {"Dockerfile": _docker("COPY . .", *lines, 'CMD ["./run.sh"]'), "run.sh": SCRIPT})["field"]["reason"] == "exec_permission_unverified"


# ---- 읽지 못한 파일 ----

def test_a_start_file_that_was_not_read_gives_its_own_reason(tmp_path):
    found = _find(tmp_path, {"Dockerfile": "#" * 20_001})
    assert found["field"]["reason"] == "too_large" and found["errors"] == [{"code": "too_large", "path": "Dockerfile"}]


def test_a_program_file_that_is_not_a_script_is_not_reported_as_unread(tmp_path):
    found = _find(tmp_path, {"Dockerfile": _docker("COPY . .", 'CMD ["java", "-jar", "/app/app.jar"]'), "app.jar": "x" * 20_001})
    assert (found["field"]["reason"], found["errors"]) == ("not_a_script", [])


def test_many_copies_are_searched_quickly(tmp_path):
    lines = [f"COPY a{number}.py ./" for number in range(400)]
    found = _find(tmp_path, {"Dockerfile": _docker("COPY run.sh ./", *lines, 'CMD ["./run.sh"]'), "run.sh": SCRIPT})
    assert _lines(found["field"]["evidence"])[0] == ("Dockerfile", 3, 3)
