"""시작 스크립트의 환경변수(`start_scripts`)가 지켜야 할 약속. 예시 파일은 모두 가짜다."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from server_guard import db_env, start_scripts
from server_guard.analyzer_llm import UnsafeFile
from server_guard.db_env import analyze_env_db
from server_guard.start_scripts import find_start_scripts, shell_env


def _project(tmp_path, files: dict[str, str]):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _scripts(root, dockerfile="Dockerfile"):
    found = find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"), dockerfile)
    return [(script.path and script.path.relative_to(root).as_posix(), script.pointed_by) for script in found]


def _runs(root):
    return [(script.path.relative_to(root).as_posix(), script.runs) for script in find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"))]


def _env(root):
    return analyze_env_db(root)["fields"]["env_names"]


@pytest.mark.parametrize(("text", "names"), [
    ('echo "$PORT" ${HOST:-x}', "PORT HOST"),
    ("PORT=${PORT:-8000}\necho $PORT", "PORT"),                              # 값을 주기 전에 읽은 이름은 밖에서 받는다
    ("A=1\necho $A ${B}", "B"),
    ("A=1 B=$A\necho $B", ""),
    ("A=1 cmd\necho $A", "A"),                                               # 그 명령에만 준 값이다
    ("export A=$B\necho $A", "B"),
    ("awk '{print $NF}' x", ""),
    ("x=\"$(awk '{print $NF}' f) $C\"", "C"),
    ("x=`echo $BT`; echo $x $Z", "BT Z"),
    ("# $NO\necho a#$YES", "YES"),
    ('if [ -z "$P" ]; then P=1; fi\necho $P', "P"),
    ("if true; then v=x; else v=y; fi\necho $v", ""),                         # 어느 길로 가도 값을 준다
    ("if a; then V=1; elif b; then V=2; else V=3; fi\necho $V", ""),
    ("if a; then V=1; else echo no; exit 1; fi\necho $V", ""),               # 멈추는 길은 뒤에 오지 않는다
    ("case $1 in a) V=1;; *) V=2;; esac\necho $V", ""),
    ("x=$(case $1 in a) echo $IN;; esac)\necho $x", "IN"),
    ("if a; then if b; then V=1; else V=2; fi; echo $V; fi", ""),
    ("{ V=1; }\necho $V", ""),
    ("(V=1)\necho $V", "V"),                                                 # `( )` 안에서 준 값은 밖에 남지 않는다
    ("f() { echo $IN; X=${X:-1}; echo $X; }\nf", "IN X"),
    ("f() { local v=$1; echo $v; }\nf", ""),
    ("log() { echo $PORT; }\nPORT=${PORT:-1}\nlog", "PORT"),
    ("for f in $LIST; do echo $f; done", "LIST"),
    ("while read -r line; do echo $line; done < $FILE", "FILE"),
    ('case "$1" in\n start) echo $S1;;\n *) echo $S2;;\nesac', "S1 S2"),
    ("cat <<EOF\n$IN \\$NOT\nEOF\necho $AFTER", "IN AFTER"),
    ("cat <<'EOF'\n$IN\nEOF\necho $AFTER", "AFTER"),
    ("echo hi >&2; echo $Q 2>&1 | tee $R", "Q R"),
    (': "${REQ:?need}"\n: ${DEF:=1}\necho $DEF', "REQ DEF"),
    ('echo $1 $@ $? $$ $# ${1} ${@} $PWD $HOME "$"', ""),
    (". /venv/bin/activate\necho $K", "K"),
    ("[ a ] && (b)\nV=1\necho $V", ""),                                      # 괄호가 끝나면 조건도 끝난다
    ("[ a ] &&\nb\nV=1\necho $V", ""),
    ("x=$(if a; then exit 1; else V=1; fi; echo $V)", ""),                   # 안쪽 셸에서 시작한 갈래는 안쪽에서 끝난다
    ("cmd &> log\nV=1\necho $V", ""),
    ('sh -c "cd /app && node a.js --port $PORT"', "PORT"),                   # 지금 셸이 펼친 뒤에 넘긴다
    ("trap 'exit $?' TERM\ntrap cleanup EXIT\necho $Z", "Z"),
    ("chmod +x a.sh\nexec \"$@\"", ""),
    ('echo "unterminated $U', "U"),
])
def test_names_the_script_takes_from_outside(text, names):
    found = shell_env(text)
    assert list(dict.fromkeys(name for name, _ in found.hits)) == names.split()
    assert not found.unnamed and not found.calls_script


@pytest.mark.parametrize("text", ['eval "$CMD"', "echo ${!X}", "sh -c 'echo $IN'", "envsubst < a > b",
                                  "if true; then MODE=x; fi\necho $MODE",
                                  "if true; then workers=1; fi\necho ${workers:-4}",                       # 소문자여도 같다
                                  "if a; then V=1; elif b; then V=2; fi\necho $V",
                                  "case $1 in a) V=1;; b) V=2;; esac\necho $V",
                                  "[ a ] && V=1\necho $V", "[ a ] && { V=1; }\necho $V",
                                  "for i in 1 2; do V=$i; done\necho $V", "while a; do V=1; done\necho $V",
                                  "log() { echo $PREFIX; }\nPREFIX=app\nlog",
                                  "function log {\n echo $PREFIX\n}\nPREFIX=app\nlog",
                                  "function log\n{ echo $PREFIX; }\nPREFIX=app\nlog",
                                  "log() { echo $PREFIX; }\nset_up() { PREFIX=app; }\nset_up\nlog",
                                  "set_up() { V=1; }\nset_up\necho $V",
                                  "echo 1 | read V\necho $V", "echo 1 |& read V\necho $V", "V=1 | cat\necho $V",       # 파이프 안에서 준 값은 뒤에 남지 않을 수 있다
                                  "cat f | while read V; do :; done\necho $V", "for V in 1; do :; done | cat\necho $V", "{ V=1; } | cat\necho $V",
                                  "V=1 &\necho $V",                                                        # 뒤에서 따로 도는 셸이 준 값이다
                                  "[ a ] &&\nV=1\necho $V", "[ a ] ||  # 설명\n\n  V=1\necho $V", "echo 1 |\nread V\necho $V",       # 줄을 바꿔도 이어지는 명령이다
                                  'if a; then x=$(echo "$T"; exit 0); else V=1; fi\necho $V',               # 안쪽 셸만 끝난다
                                  "if a; then (exit 0); else V=1; fi\necho $V", "if a; then x=`exit 0`; else V=1; fi\necho $V",
                                  'sh -c "echo \\$IN"', 'sh -c "$COMMAND"', "sh -c \"cd /app && $COMMAND\"", "sh -c 'echo '\"$A\"' $IN'",
                                  "exec sh -c 'echo $IN'", "gosu app bash -lc 'echo $IN'", "bash -eo pipefail -c 'echo $IN'",
                                  "su app -c 'echo $IN'", "trap 'echo $IN' EXIT",
                                  "sh -c 'printenv IN'", "sh -c 'cd / && /usr/bin/env | sort'", "sh -c 'envsubst < a > b'"])       # `$` 없이 환경변수를 읽는다
def test_names_that_cannot_be_settled_are_marked(text):
    assert shell_env(text).unnamed


@pytest.mark.parametrize("text", [". ./lib.sh", "source lib.sh", "exec ./run.sh", "bash scripts/run", "exec gosu app ./run.sh", "exec bash scripts/run", "exec sh -c './run.sh'"])
def test_calling_another_script_is_marked(text):
    assert shell_env(text).calls_script


def test_a_word_that_only_looks_like_env_is_not_a_reader():
    assert not shell_env("sh -c 'node --env-file=.env app.js --env dev && cat /app/env/x'").unnamed


@pytest.mark.parametrize(("text", "runs"), [
    ('set -e\nexec "$@"', True), ("exec $@", True), ('A=1 exec "${@}"', True),
    *((f'if a; then exec {again} "$@"; fi\nexec "$@"', True) for again in ('gosu app "$0"', 'su-exec app', '"$0"', 'bash -e "$0"', 'tini --', 'gosu app "$BASH_SOURCE"', "/sbin/tini -g -- gosu app")),
    *((f'{aside}\nexec "$@"', True) for aside in ("(exec printf x)", "x=$(exec date)", "x=`exec date`", "(shift; echo)", "exec printf x | cat", "exec sleep 9 &")),       # 따로 도는 셸만 바뀐다
    ('if a; then exit 1; fi\nexec "$@"', True), ('exec >log 2>&1\nexec 3>&1\nexec "$@"', True),
    ('f() { shift; }\nf 1\nexec "$@"', True),                                 # 함수 안의 `shift`는 함수의 인자만 옮긴다
    ("printf '%s\\n' \"$@\"", False), ('# exec "$@"', False), ("echo 'exec \"$@\"'", False), ("cat <<'E'\nexec \"$@\"\nE", False),
    ('exec gosu app "$@"', False), ("exec '$@'", False),
    ('if a; then exec "$@"; fi', False), ('[ a ] && exec "$@"', False), ('f() { exec "$@"; }', False),       # 늘 실행하는지 알 수 없다
    ('if [ "$1" = /run.sh ]; then exec printf x; fi\nexec "$@"', False), ('[ a ] && exec node x.js\nexec "$@"', False),         # 다른 명령으로 바뀔 수 있다
    *((f'if a; then exec {other} "$@"; fi\nexec "$@"', False) for other in ("printf '%s'", "python manage.py", "gosu app printf", 'printf "$0"', "bash -c 'echo x'")),       # 넘기기만 한다
    *((f'if a; then exec {option} "$@"; fi\nexec "$@"', False) for option in ("sh -n", "gosu app sh -n", "sh -en", "bash -s", "bash --version", "bash -x -n", "tini --version")),       # 실행하지 않는 옵션
    *((f'if a; then exec {option} "$@"; fi\nexec "$@"', True) for option in ("sh", "bash -eu", "bash -l", "bash --login", "bash -x -e --", "tini -g --", "dumb-init -c --")),
    ('(exec printf x)\nif a; then exec node x.js; fi\nexec "$@"', False),
    ('case $1 in a) exec node x.js;; esac\nexec "$@"', False), ('f() { exec node x.js; }\n[ a ] && f\nexec "$@"', False),
    ('set -- node "$@"\nexec "$@"', False), ('shift\nexec "$@"', False), ('[ a ] && set -- node "$@"\nexec "$@"', False),       # 첫 인자가 바뀐다
])
def test_whether_the_script_always_runs_what_it_was_given(text, runs):
    assert shell_env(text).runs_arguments is runs


def test_the_line_of_each_name_is_kept():
    assert shell_env("#!/bin/sh\r\n\r\necho $A\r\necho \\\r\n  $B\r\n").hits == [("A", 3), ("B", 5)]


@pytest.mark.parametrize(("dockerfile", "script"), [
    ('FROM a\nWORKDIR /app\nCOPY docker-entrypoint.sh entrypoint.sh\nENTRYPOINT ["/app/entrypoint.sh"]\n', "docker-entrypoint.sh"),
    ('FROM a\nWORKDIR /app\nCOPY . .\nCMD ["sh", "scripts/start.sh"]\n', "scripts/start.sh"),
    ('FROM a\nENV BASE=/srv\nENV HOME_DIR=$BASE/web\nWORKDIR $HOME_DIR\nCOPY ./scripts/start.sh .\nENTRYPOINT ["/srv/web/start.sh"]\n', "scripts/start.sh"),
    ('FROM a\nCOPY --chmod=755 scripts/*.sh /usr/local/bin/\nENTRYPOINT ["tini", "--", "start.sh"]\n', "scripts/start.sh"),
    ('FROM a\nCOPY scripts /opt\nCMD /opt/start.sh && echo done\n', "scripts/start.sh"),
    ('FROM a AS base\nWORKDIR /app\nCOPY scripts/start.sh ./\nFROM base\nCMD ["./start.sh"]\n', "scripts/start.sh"),
    ('FROM a AS b\nFROM a\nCOPY --from=b /x /x\nCOPY scripts/start.sh /start.sh\nCMD ["/start.sh"]\n', "scripts/start.sh"),       # 다른 자리에 넣은 것은 상관없다
    ('FROM a AS b\nFROM a\nCOPY --from=b /app /app\nCOPY scripts/start.sh /app/\nCMD ["/app/start.sh"]\n', "scripts/start.sh"),       # 뒤에 넣은 것이 남는다
    ('FROM a\nCOPY plain /run-app\nENTRYPOINT ["/run-app"]\n', "plain"),                      # 확장자가 없으면 첫 줄로 가린다
])
def test_a_container_path_is_traced_back_to_the_repository(tmp_path, dockerfile, script):
    root = _project(tmp_path, {"Dockerfile": dockerfile, "docker-entrypoint.sh": "", "scripts/start.sh": "", "plain": "#!/bin/bash\n"})
    assert [path for path, _ in _scripts(root)] == [script]


@pytest.mark.parametrize("dockerfile", [
    'FROM a AS build\nCOPY start.sh /start.sh\nFROM b\nCOPY --from=build /start.sh /start.sh\nCMD ["/start.sh"]\n',
    'FROM a AS build\nFROM b\nCOPY start.sh /start.sh\nCOPY --from=build /start.sh /start.sh\nCMD ["/start.sh"]\n',            # 다른 단계의 파일이 덮어쓴다
    'FROM a AS build\nFROM b\nCOPY start.sh /app/\nCOPY --chmod=755 --from=build /app /app\nCMD ["/app/start.sh"]\n',
    'FROM a\nCOPY start.sh /start.sh\nRUN mv /start.sh /other.sh\nCMD ["/other.sh"]\n',
    'FROM a\nCMD ["/from-the-image.sh"]\n',
    'FROM a\nCOPY ../start.sh /start.sh\nCMD ["/start.sh"]\n',
])
def test_a_script_that_cannot_be_traced_has_no_path(tmp_path, dockerfile):
    root = _project(tmp_path, {"Dockerfile": dockerfile, "start.sh": "echo $HIDDEN\n", "app.py": 'import os\nA = os.getenv("SEEN")\n'})
    assert [path for path, _ in _scripts(root)] == [None]
    assert (_env(root)["status"], _env(root)["reason"]) == ("candidate", "incomplete_scan")


@pytest.mark.parametrize(("lines", "expected"), [
    ('ENV PATH=/usr/local/bin:/usr/bin\nENTRYPOINT ["start.sh"]', "bin.sh"),             # 작업 폴더에 같은 이름이 있어도 PATH에서 찾는다
    ('ENV PATH=/app:$PATH\nENTRYPOINT ["start.sh"]', "app.sh"),
    ('ENV PATH=/usr/bin\nENTRYPOINT ["start.sh"]', None),                               # PATH에 없으면 알 수 없다
    ('ENV PATH=$TOOLS:$PATH\nENTRYPOINT ["start.sh"]', None),
    ('ENV PATH=/usr/local/bin\nARG PATH=/app\nENTRYPOINT ["start.sh"]', "bin.sh"),       # `ARG`는 이미지를 만들 때만 쓴다
    ('ARG DIR=/app\nENV PATH=$DIR:/usr/bin\nENTRYPOINT ["start.sh"]', None), ('ARG PATH=/app\nENV PATH=$PATH:/usr/bin\nENTRYPOINT ["start.sh"]', None),
    ('ARG DIR=/app\nENV TOOLS=$DIR\nENV PATH=$TOOLS\nENTRYPOINT ["start.sh"]', None),
    ('ENV DIR=/usr/local\nENV PATH=${DIR}/bin\nENTRYPOINT ["start.sh"]', "bin.sh"),
    ('ENTRYPOINT ["./start.sh"]', "app.sh"), ('CMD ["sh", "start.sh"]', "app.sh"), ('CMD bash -e start.sh', "app.sh"),
    ('ENV PATH=$TOOLS:$PATH\nENTRYPOINT ["/bin/bash", "start.sh"]', "app.sh"),           # 셸은 PATH를 몰라도 작업 폴더의 파일을 연다
])
def test_a_program_without_a_path_is_looked_up_in_path(tmp_path, lines, expected):
    root = _project(tmp_path, {"Dockerfile": f"FROM a\nWORKDIR /app\nCOPY app.sh /app/start.sh\nCOPY bin.sh /usr/local/bin/start.sh\n{lines}\n", "app.sh": "", "bin.sh": ""})
    assert [path for path, _ in _scripts(root)] == [expected]


@pytest.mark.parametrize("lines", ['ENTRYPOINT ["start.sh"]', 'ENV PATH=$PATH:/app\nENTRYPOINT ["start.sh"]', 'ARG PATH=/app\nENTRYPOINT ["start.sh"]',
                                   'CMD ["sh", "-c", "start.sh"]', 'CMD start.sh'])
def test_a_name_two_copied_files_share_is_not_settled_by_an_unknown_path(tmp_path, lines):
    """기본 이미지의 PATH에 `/app`이 먼저 있을 수도 있다."""
    root = _project(tmp_path, {"Dockerfile": f"FROM a\nWORKDIR /app\nCOPY app.sh /app/start.sh\nCOPY bin.sh /usr/local/bin/start.sh\n{lines}\n",
                               "app.sh": "echo $APP_SETTING\n", "bin.sh": "echo $BIN_SETTING\n"})
    found = find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"))
    assert [(script.path.name, script.runs) for script in found] == [("bin.sh", False), ("app.sh", False)]
    assert (_env(root)["status"], [c["value"] for c in _env(root)["candidates"]]) == ("candidate", ["APP_SETTING", "BIN_SETTING"])


@pytest.mark.parametrize(("copies", "scripts"), [
    ("COPY docker/start.sh /usr/local/bin/", ["docker/start.sh"]),
    ("COPY docker /app\nCOPY docker/start.sh /usr/local/bin/", ["docker/start.sh"]),
    ("COPY web /app\nCOPY docker/start.sh /usr/local/bin/", ["docker/start.sh", "web/start.sh"]),        # 기본 이미지의 `PATH`가 `/app`을 먼저 찾을 수도 있다
    ("COPY web /app\nCOPY docker /app\nCOPY docker/start.sh /usr/local/bin/", ["docker/start.sh"]),        # `/app`에도 같은 파일이 남았다
    ("COPY . /app\nCOPY docker/start.sh /usr/local/bin/", ["docker/start.sh"]),              # 한계: 하위 폴더의 파일은 찾지 않는다
    ("COPY web /app\nCOPY docker/start.sh /usr/local/bin/\nENV PATH=/usr/local/bin:/app", ["docker/start.sh"]),        # 순서를 안다
    ("COPY docker/start.sh /usr/bin/\nCOPY docker/start.sh /usr/local/bin/", ["docker/start.sh"]),       # 같은 파일을 두 자리에 넣었다
    ("COPY docker/*.sh web/*.sh /usr/local/bin/", ["web/start.sh"]),                        # 같은 자리에 넣으면 뒤의 것만 남는다
    ("COPY docker/start.sh /usr/local/bin/\nCOPY web/start.sh /usr/local/bin/", ["web/start.sh"]),
    ("COPY docker/start.sh /usr/bin/\nCOPY web/start.sh /usr/local/bin/", ["web/start.sh", "docker/start.sh"]),
    ("COPY docker/start.sh /usr/local/bin/\nCOPY --from=b /x /usr/sbin/\nCOPY web/start.sh /usr/bin/", ["docker/start.sh", "web/start.sh"]),
])
def test_a_name_is_settled_when_one_file_is_left_in_the_path_folders(tmp_path, copies, scripts):
    root = _project(tmp_path, {"Dockerfile": f'FROM a\n{copies}\nENTRYPOINT ["start.sh"]\n', "docker/start.sh": "", "web/start.sh": ""})
    assert _runs(root) == [(script, len(scripts) == 1) for script in scripts]


def test_finding_a_name_does_not_walk_the_copied_folders(tmp_path, monkeypatch):
    """`COPY .` 아래의 `node_modules`까지 뒤지면 폴더 수의 상한이 소용없다."""
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY . /app\nCOPY start.sh /usr/local/bin/\nENTRYPOINT ["start.sh"]\n', "start.sh": "", "node_modules/x/start.sh": ""})

    def walked(*_args, **_kwargs):
        raise AssertionError("폴더를 뒤졌다")
    for name in ("rglob", "glob", "iterdir"):
        monkeypatch.setattr(Path, name, walked)
    assert _runs(root) == [("start.sh", True)]


@pytest.mark.parametrize(("copies", "most", "expected"), [
    ("COPY plain /x{}\n", 2000, [("start.sh", True)]),                         # 시작 스크립트와 관계없는 `COPY`는 되풀이해 견주지 않는다
    ("COPY web /x{}\n", 2000, [("start.sh", False), ("start.sh", False)]),
    ("COPY web /x{}\nCOPY plain /\n", 2000, [(None, True)]),                   # 다 견주지 못했다
])
def test_many_copies_are_matched_only_so_many_times(tmp_path, monkeypatch, copies, most, expected):
    monkeypatch.setattr(start_scripts, "_MOST_MATCHES", most)
    lines = "".join(copies.format(number) for number in range(600))
    root = _project(tmp_path, {"Dockerfile": f'FROM a\nCOPY start.sh /usr/local/bin/\n{lines}ENTRYPOINT ["start.sh"]\n', "plain": "", "start.sh": "echo $A\n", "web/start.sh": "echo $B\n"})
    found = find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"))
    assert [(script.path and script.path.name, script.runs) for script in found] == expected
    assert _env(root)["status"] == ("confirmed" if expected == [("start.sh", True)] else "candidate" if len(expected) == 2 else "unknown")


def test_the_docker_rules_we_borrow_still_hold(tmp_path):
    """`start_command`의 비공개 함수에 기대는 동작. 그쪽이 바뀌면 여기서 먼저 드러나야 한다."""
    root = _project(tmp_path, {"a.sh": "", "b.sh": "", "Dockerfile": ""})
    for lines, expected in (
        ('ENTRYPOINT ["/a.sh"]\nCMD ["/b.sh"]', ["a.sh", "b.sh"]),            # 배열 ENTRYPOINT에는 CMD가 인자로 붙는다
        ('ENTRYPOINT /a.sh\nCMD ["/b.sh"]', ["a.sh"]),                       # 셸 형식 ENTRYPOINT는 CMD를 무시한다
        ('CMD ["/a.sh"]\nCMD ["/b.sh"]', ["b.sh"]),                          # 마지막 것만 쓴다
        ('CMD ["/a.sh"]\nFROM b\nCOPY . /', []),                             # 앞 단계의 명령은 쓰지 않는다
    ):
        (root / "Dockerfile").write_text(f"FROM a\nCOPY . /\n{lines}\n", encoding="utf-8")
        assert [path for path, _ in _scripts(root)] == expected


@pytest.mark.parametrize(("start", "expected"), [
    ('ENTRYPOINT ["cat"]\nCMD ["/b.sh"]', [("b.sh", False)]),                 # 내용을 출력할 뿐이다
    ('CMD ["gosu", "app", "/b.sh"]', [("b.sh", False)]),                      # 실행해 주지만 그런 명령을 모두 알지는 못한다
    ('ENTRYPOINT ["/a.sh"]\nCMD ["/b.sh"]', [("a.sh", True), ("b.sh", False)]),
    ('ENTRYPOINT ["/passes.sh"]\nCMD ["/b.sh"]', [("passes.sh", True), ("b.sh", True)]),
    ('ENTRYPOINT ["/passes.sh"]\nCMD ["/b.sh", "/a.sh"]', [("passes.sh", True), ("b.sh", True), ("a.sh", False)]),       # 첫 인자만 실행한다
    ('ENTRYPOINT ["/passes.sh"]\nCMD ["bash", "/b.sh", "/a.sh"]', [("passes.sh", True), ("b.sh", True), ("a.sh", False)]),
    ('ENTRYPOINT ["/passes.sh"]\nCMD ["cat", "/b.sh"]', [("passes.sh", True), ("b.sh", False)]),
    ('ENTRYPOINT ["/prints.sh"]\nCMD ["/b.sh"]', [("prints.sh", True), ("b.sh", False)]),
    ('CMD ["tini", "--", "bash", "/b.sh"]', [("b.sh", True)]),
    *((f'CMD [{words}, "/b.sh"]', [("b.sh", True)]) for words in ('"bash", "-eu"', '"bash", "-lc"', '"bash", "--login"', '"tini", "-g", "--"')),
    *((f'CMD [{words}, "/b.sh"]', [("b.sh", False)]) for words in ('"sh", "-n"', '"bash", "-s"', '"bash", "--version"', '"tini", "--version"')),       # 실행하지 않는 옵션
    ('CMD sh -n /b.sh && /b.sh', [("b.sh", True)]),                          # 한 번은 실행한다
    ('ENTRYPOINT ["/passes.sh"]\nCMD ["sh", "-n", "/b.sh"]', [("passes.sh", True), ("b.sh", False)]),
    ('CMD cd / && MODE=1 ./b.sh', [("b.sh", True)]), ('CMD if [ -f /x ]; then ./b.sh; fi', [("b.sh", True)]),
    ('CMD cat /b.sh; /a.sh', [("b.sh", False), ("a.sh", True)]),
])
def test_a_script_that_is_only_an_argument_may_not_run(tmp_path, start, expected):
    root = _project(tmp_path, {"Dockerfile": f"FROM a\nCOPY . /\n{start}\n", "a.sh": "", "b.sh": "", "passes.sh": 'exec "$@"\n',
                               "prints.sh": "printf '%s\\n' \"$@\"\n"})
    found = find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"))
    assert [(script.path.name, script.runs) for script in found] == expected


@pytest.mark.parametrize(("start", "expected"), [
    *((f'CMD ["bash", {options}, "/app/start"]', {"start": True}) for options in ('"--noprofile", "--norc"', '"--posix"', '"--norc", "-e"')),
    ('CMD ["bash", "--noprofile", "start"]', {"start": True}),
    *((f'CMD [{words}, "/app/start"]', {"start": False}) for words in (
        '"bash", "-o", "pipefail"', '"sh", "-n"', '"sh", "--norc"', '"tini", "-p", "SIGTERM", "--"', '"gosu", "app"', '"su-exec", "app", "bash", "--norc"')),
    ('CMD ["bash", "-eo", "pipefail", "start"]', {"start": False}),
    ('ENTRYPOINT ["/app/passes.sh"]\nCMD ["/app/start"]', {"passes.sh": True, "start": True}),
    ('ENTRYPOINT ["/app/passes.sh"]\nCMD ["start"]', {"passes.sh": True, "start": True}),
    ('ENTRYPOINT ["/app/maybe.sh"]\nCMD ["start"]', {"maybe.sh": True, "start": False}),
    ('CMD sh -n start; npm start', {"start": False}),
    *((command, {}) for command in ('CMD ["npm", "start"]', 'CMD ["node", "/app/www"]', 'CMD ["python", "/app/none"]')),      # 셸 스크립트가 아니다
])
def test_a_script_without_a_suffix_is_not_passed_over(tmp_path, start, expected):
    root = _project(tmp_path, {"Dockerfile": f"FROM a\nENV PATH=/app\nWORKDIR /app\nCOPY . /app\n{start}\n", "start": "#!/bin/bash\necho $A\n",
                               "www": "#!/usr/bin/env node\n", "passes.sh": 'exec "$@"\n', "maybe.sh": 'if [ "$X" ]; then exec node a.js; fi\nexec "$@"\n'})
    found = find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"))
    assert {script.path.name: script.runs for script in found} == expected


@pytest.mark.parametrize(("start", "big", "code"), [
    *((f'CMD [{words}, "/app/app.jar"]', "app.jar", None) for words in (
        '"java", "-jar"', '"gosu", "app", "java", "-jar"', '"dumb-init", "java", "-jar"', '"tini", "-p", "SIGTERM", "--", "java", "-jar"')),
    ('CMD java -jar /app/app.jar', "app.jar", None),
    ('ENTRYPOINT ["/app/passes.sh"]\nCMD ["java", "-jar", "/app/app.jar"]', "app.jar", None),
    ('CMD ["nginx", "-c", "/app/nginx.conf"]', "nginx.conf", None),
    ('CMD ["node", "app.js", "--config", "/app/config.json"]', "config.json", None),
    ('CMD ["/app/server"]', "server", "too_large"),                          # 여기부터는 셸 스크립트일 수 있다
    ('CMD ["/app/app.jar"]', "app.jar", "too_large"),
    ('ENTRYPOINT ["/app/passes.sh"]\nCMD ["/app/app.jar"]', "app.jar", "too_large"),
    ('CMD ["gosu", "app", "/app/server"]', "server", "too_large"),
    ('CMD ["gosu", "app", "/app/start.ksh"]', "start.ksh", "too_large"),
    ('CMD ["bash", "/app/start.v2"]', "start.v2", "too_large"),
    ('CMD ["gosu", "app", "sh", "/app/start.v2"]', "start.v2", "too_large"),
    ('CMD ["bash", "-o", "pipefail", "/app/start.v2"]', "start.v2", "too_large"),
    ('CMD ["java", "-jar", "/app/start.sh"]', "start.sh", "too_large"),
])
def test_a_big_file_given_to_another_program_does_not_lower_the_answer(tmp_path, start, big, code):
    root = _project(tmp_path, {
        "Dockerfile": f"FROM a\nWORKDIR /app\nCOPY . /app\n{start}\n", "passes.sh": 'exec "$@"\n', big: "x" * 20_001,
        "src/Main.java": 'class Main { String port = System.getenv("PORT"); }\n',
        "pom.xml": "<project><dependencies><dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency></dependencies></project>",
        "src/main/resources/application.properties": "spring.datasource.url=jdbc:postgresql://db/app\n"})
    answer = analyze_env_db(root)
    assert answer["errors"] == ([] if code is None else [{"code": code, "path": big}])
    expected = "confirmed" if code is None else "candidate"
    assert {name: answer["fields"][name]["status"] for name in ("env_names", "db_candidates")} == {"env_names": expected, "db_candidates": expected}


@pytest.mark.parametrize("words", ['"gosu", "app"', '"tini", "-p", "SIGTERM", "--"', '"env", "A=1"', '"setpriv", "--reuid=1"'])
def test_a_big_script_with_another_suffix_is_not_passed_over(tmp_path, words):
    """첫 줄은 셸 스크립트인데 너무 커서 이름을 다 읽지 못했다."""
    root = _project(tmp_path, {"Dockerfile": f'FROM a\nCOPY . /app\nCMD [{words}, "/app/start.v2"]\n', "app.py": "import os\nos.environ['PORT']\n",
                               "start.v2": "#!/bin/sh\necho $START_SETTING\n" + "# x\n" * 6_000})
    answer = analyze_env_db(root)
    assert answer["errors"] == [{"code": "too_large", "path": "start.v2"}]
    assert (answer["fields"]["env_names"]["status"], answer["fields"]["env_names"]["reason"]) == ("candidate", "incomplete_scan")


@pytest.mark.parametrize("error", [UnsafeFile("file_changed"), OSError()])
def test_a_big_file_whose_first_line_cannot_be_read_is_an_error(tmp_path, monkeypatch, error):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY . /app\nCMD ["java", "-jar", "/app/app.jar"]\n', "app.jar": "x" * 20_001})
    original = db_env.read_safe_bytes

    def head_fails(path, root, **options):
        if options:
            raise error
        return original(path, root)

    monkeypatch.setattr(db_env, "read_safe_bytes", head_fails)
    assert analyze_env_db(root)["errors"] == [{"code": "too_large", "path": "app.jar"}]


def test_a_big_file_swapped_for_a_secret_one_is_not_read(tmp_path, monkeypatch):
    """크기를 본 뒤 첫 부분을 읽기 전에 파일이 비밀 파일의 하드링크로 바뀌는 경우."""
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY . /app\nCMD ["java", "-jar", "/app/app.jar"]\n', "app.jar": "x" * 20_001, ".env": "A=1\n" * 6_000})
    original = db_env.read_safe_bytes

    def swapped(path, root, **options):
        try:
            return original(path, root, **options)
        except UnsafeFile:
            if path.name == "app.jar" and not options:
                path.unlink()
                os.link(root / ".env", path)
            raise

    monkeypatch.setattr(db_env, "read_safe_bytes", swapped)
    assert analyze_env_db(root)["errors"] == [{"code": "too_large", "path": "app.jar"}]


def test_a_small_script_with_another_suffix_is_still_found(tmp_path):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY . /app\nCMD ["gosu", "app", "/app/start.v2"]\n', "start.v2": "#!/bin/sh\necho $A\n"})
    assert (_env(root)["status"], [found["value"] for found in _env(root)["candidates"]]) == ("candidate", ["A"])


@pytest.mark.parametrize(("lines", "expected"), [
    ('CMD ["/a.sh"]\nCOPY in<< <<EOF /tmp/\nCMD ["/b.sh"]\nEOF', {"a.sh": False, "b.sh": False}),
    ('CMD ["/a.sh"]\nCOPY in<< <<EOF /tmp/\nCMD ["/a.sh"]\nEOF', {"a.sh": True}),           # 어느 쪽으로 읽어도 같은 스크립트다
    ('CMD ["/a.sh"]\nCOPY <<EOF /tmp/x\nCMD ["/b.sh"]\nEOF', {"a.sh": True}),               # 한 가지로만 읽힌다
])
def test_a_script_only_one_docker_version_starts_may_not_run(tmp_path, lines, expected):
    root = _project(tmp_path, {"Dockerfile": f"FROM a\nCOPY *.sh /\n{lines}\n", "a.sh": "echo $A\n", "b.sh": "echo $B\n"})
    found = find_start_scripts(root, lambda path: path.read_text(encoding="utf-8"))
    assert {script.path.name: script.runs for script in found} == expected
    assert _env(root)["status"] == ("confirmed" if all(expected.values()) else "candidate")


@pytest.mark.parametrize(("code", "status", "reason"), [("SEEN", "candidate", "execution_condition_not_selected"), ("ONLY", "confirmed", None)])
def test_names_only_an_argument_script_reads_are_not_confirmed(tmp_path, code, status, reason):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY b.sh /b.sh\nENTRYPOINT ["cat"]\nCMD ["/b.sh"]\n', "b.sh": "echo $ONLY\n",
                               "app.py": f'import os\nA = os.getenv("{code}")\n'})
    assert (_env(root)["status"], _env(root)["reason"]) == (status, reason)


def test_the_pointing_line_is_kept(tmp_path):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY a.sh /a.sh\n\nENTRYPOINT ["/a.sh"]\n', "a.sh": ""})
    assert _scripts(root) == [("a.sh", ("Dockerfile", 4, 4))]


def test_a_command_that_is_not_a_script_points_to_nothing(tmp_path):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY . /app\nWORKDIR /app\nCMD ["python", "main.py"]\n', "main.py": "", "x.sh": "echo $X\n"})
    assert _scripts(root) == []


def test_the_start_script_names_are_confirmed_with_the_code_names(tmp_path):
    root = _project(tmp_path, {
        "Dockerfile": 'FROM a\nWORKDIR /app\nCOPY . .\nENTRYPOINT ["/app/entrypoint.sh"]\n',
        "entrypoint.sh": '#!/bin/sh\nif [ "$DATABASE" = "postgres" ]; then nc -z $SQL_HOST 5432; fi\nexec "$@"\n',
        "smoke.sh": "curl $ONLY_FOR_TESTS\n",                                 # 가리키는 근거가 없는 스크립트
        "app.py": 'import os\nA = os.environ["SQL_HOST"]\n',
    })
    env = _env(root)
    assert (env["status"], env["value"]) == ("confirmed", ["DATABASE", "SQL_HOST"])
    assert [(e["path"], e["line_start"]) for e in env["evidence"]] == [("app.py", 2), ("entrypoint.sh", 2)]


@pytest.mark.parametrize(("script", "reason"), [("echo $A\n. ./more.sh\n", "incomplete_scan"), ('echo $A\neval "$A"\n', "dynamic_name")])
def test_a_script_that_was_not_fully_read_lowers_the_answer(tmp_path, script, reason):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY a.sh /a.sh\nCMD ["/a.sh"]\n', "a.sh": script})
    env = _env(root)
    assert (env["status"], env["reason"], [c["value"] for c in env["candidates"]]) == ("candidate", reason, ["A"])


@pytest.mark.parametrize(("prod_script", "status", "reason", "names"), [
    ("echo $A\n", "confirmed", None, ["A", "CODE"]),                                      # 같은 이름만 읽으면 그대로 확정한다
    ("echo $A $CODE\n", "confirmed", None, ["A", "CODE"]),                                # 코드가 이미 읽는 이름도 새 이름이 아니다
    ("echo $A $ONLY_PROD\n", "candidate", "execution_condition_not_selected", ["A", "CODE", "ONLY_PROD"]),
    ("echo $A\n. ./more.sh\n", "candidate", "incomplete_scan", ["A", "CODE"]),
])
def test_names_only_another_dockerfile_leads_to_are_not_confirmed(tmp_path, prod_script, status, reason, names):
    root = _project(tmp_path, {
        "Dockerfile": 'FROM a\nCOPY a.sh /a.sh\nCMD ["/a.sh"]\n', "a.sh": "echo $A\n",
        "Dockerfile.prod": 'FROM a\nCOPY a.prod.sh /a.sh\nCMD ["/a.sh"]\n', "a.prod.sh": prod_script,
        "app.py": 'import os\nC = os.environ["CODE"]\n',
    })
    env = _env(root)
    assert (env["status"], env["reason"]) == (status, reason)
    assert (env["value"] or [candidate["value"] for candidate in env["candidates"]]) == names


def test_only_another_dockerfile_is_not_enough_to_confirm(tmp_path):
    root = _project(tmp_path, {"Dockerfile.prod": 'FROM a\nCOPY a.sh /a.sh\nCMD ["/a.sh"]\n', "a.sh": "echo $A\n"})
    assert (_env(root)["status"], _env(root)["reason"]) == ("candidate", "execution_condition_not_selected")


def test_two_dockerfiles_that_start_the_same_script_confirm_it(tmp_path):
    lines = 'FROM a\nCOPY a.sh /a.sh\nCMD ["/a.sh"]\n'
    root = _project(tmp_path, {"Dockerfile": lines, "Dockerfile.prod": lines, "a.sh": "echo $A\n"})
    assert (_env(root)["status"], _env(root)["value"]) == ("confirmed", ["A"])


def test_deep_nesting_is_an_error_not_a_crash(tmp_path):
    root = _project(tmp_path, {"Dockerfile": 'FROM a\nCOPY a.sh /a.sh\nCMD ["/a.sh"]\n', "a.sh": "$(" * 5000})
    assert analyze_env_db(root)["errors"] == [{"code": "parse_error", "path": "a.sh"}]
