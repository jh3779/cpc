"""③ 시작 명령이 가리키는 셸 스크립트와, 그 스크립트가 읽는 환경변수(#417 1차 고도화 C-01). 저장소 파일만 읽고 실행하지 않는다.

find_start_scripts(root, read) -> [StartScript]      `Dockerfile`의 ENTRYPOINT·CMD가 가리키는 스크립트
shell_env(text) -> ShellEnv                          스크립트가 밖에서 받아 읽는 환경변수 이름

약속
- **가리키는 근거가 있는 스크립트만 본다.** 저장소에 있을 뿐인 `.sh`는 시험·배포용일 수 있어 읽지 않는다. 어느 파일 몇째 줄이 가리켰는지를 함께 남긴다.
- 컨테이너 경로는 마지막 단계(와 그 단계가 이어받은 단계)의 `WORKDIR`·`COPY`·`ADD`로 저장소의 파일에 잇는다. 잇지 못하면 `path`가 None이다.
  다른 단계에서 가져온 파일(`--from`)과 `RUN`이 만들거나 옮긴 파일은 잇지 않는다. `--from`이 앞에서 넣은 파일을 덮어썼을 수 있으면 앞의 파일로 잇지 않는다. 빌드 폴더는 `Dockerfile`이 있는 폴더라고 본다.
- 실행하는 것이 분명한 스크립트만 `runs`다: 프로그램 자리에 적은 것과, 받은 인자를 `exec "$@"`로 늘 실행하는 시작 스크립트의 첫 인자다.
  그 앞에 받은 인자를 실행하지 않는 다른 명령을 `exec`하는 길이 있으면(`if …; then exec node x.js; fi`) 늘 실행하는 것이 아니다.
  인자를 실행한다고 보는 것은 셸, `gosu`·`su-exec`·`tini`·`dumb-init`과 자기 자신(`"$0" "$@"`)뿐이다. `exec printf '%s' "$@"`는 아니다.
  `sh -n`처럼 실행하지 않을 수도 있는 옵션이 있으면 아니다. 그대로 실행하는 것으로 아는 옵션은 `_RUNS_ON`에 있다.
  `cat info.sh`나 `gosu app start.sh`처럼 다른 명령의 인자로만 나온 것은 실행되는지 알 수 없다. Docker 버전에 따라 다르게 읽히는 `Dockerfile`에서 한쪽에만 나온 것도 같다.
- 확장자가 없는 파일은 첫 줄로 셸 스크립트인지 가린다. 프로그램 자리가 아니면 실행될 수 있는 것만 연다: 경로를 적은 것(`gosu app /app/start`), 시작 스크립트의 첫 인자,
  셸이나 `tini`에 모르는 옵션을 준 명령의 낱말(`bash -o pipefail start`). `npm start`의 `start`는 파일로 보지 않는다.
- 다른 프로그램에 준 파일이 셸 스크립트의 확장자가 아니면(`java -jar /app/app.jar`, `nginx -c /app/nginx.conf`) `peek`으로 연다. 너무 커서 열지 못해도 다 보지 못한 것으로 치지 않기 위해서다.
  프로그램 자리의 파일, 셸이 여는 파일, 확장자가 없는 파일은 `read`로 연다.
- 스크립트 안에서 만든 변수는 뺀다. 값을 주기 전에 읽은 이름(`PORT=${PORT:-8000}`)은 밖에서 받는 것이다.
- 어느 길로 가도 값을 준 이름만 스크립트 안의 변수로 본다(`if`와 `else` 양쪽). 한쪽에서만 값을 준 이름을 뒤에서 읽으면 밖에서 받는지 알 수 없다(`unnamed`).
- 파이프로 이은 명령(`… | read X`, `… | while read X`)이 준 값은 뒤에 남는지 셸마다 달라, 뒤에서 읽으면 알 수 없다(`unnamed`). `&`로 따로 돌린 명령도 같다.
- 함수 안에서만 읽는데 함수 밖이나 다른 함수가 값을 주는 이름도, 부르는 순서에 달려 있어 알 수 없다(`unnamed`).
- 경로 없이 적은 프로그램은 `PATH`의 폴더 순서로 찾고, `sh start.sh`처럼 셸이 여는 파일은 작업 폴더부터 찾는다. `PATH`는 `ENV`의 값만 쓴다. `ARG`가 섞이면 모르는 것이다.
  기본 이미지의 `PATH`는 보통의 폴더들로 보되 순서는 모르는 것으로 두어, 그 폴더들과 `COPY`로 넣은 자리에 이름이 같은 다른 파일이 남으면 모두 `runs`가 아니다.
- 한계: 기본 이미지 안의 파일은 저장소에 없어 알 수 없다. 기본 이미지에 이름이 같은 파일이 있고 그 폴더를 먼저 찾으면, 실행되지 않는 저장소의 파일이 `runs`가 된다.
  `COPY`로 넣은 폴더의 하위 폴더에만 이름이 같은 다른 파일이 있고 기본 이미지의 `PATH`가 그 하위 폴더를 먼저 찾을 때도 같다. 폴더 안을 뒤지지 않기 때문이다.
  다른 프로그램에 준 스크립트의 확장자가 셸의 것이 아니고(`gosu app /app/start.v2`) 읽기 한도보다 크면 놓친다.
  스크립트가 `exec >log node x.js`처럼 출력 설정을 명령 앞에 쓰면 다른 명령을 `exec`하는 것을 놓친다.
- `COPY`가 아주 많아 정한 횟수(`_MOST_MATCHES`) 안에 다 견주지 못하면 `path`가 None이다.
- `eval`·`${!이름}`·`envsubst`와, 새 셸에 넘기는 명령(`sh -c '…$X…'`, `sh -c 'printenv X'`, `sh -c "$X"`, `su … -c`, `trap`)은 이름을 읽을 수 없고(`unnamed`), 다른 스크립트를 부르면 다 보지 못한 것이다(`calls_script`).
- 셸이나 컨테이너가 스스로 주는 이름(`PWD`·`HOME`·`PATH`·`HOSTNAME` 등)은 뺀다.
- 글자 모양으로 읽는 어림이다. `(( ))` 안에 `$` 없이 쓴 이름과, 같은 명령에만 준 값(`A=1 cmd $A`)의 바깥 이름, `[[ -v 이름 ]]`과
  스크립트가 부른 다른 언어의 코드(`python -c "…os.environ['X']…"`)가 읽는 이름은 놓친다.
"""
from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shlex
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from .start_command import dockerfile_exec_form, dockerfile_final_stage, dockerfile_readings

_SHELLS = frozenset({"sh", "bash", "dash", "ash", "zsh", "ksh"})
_INIT_WRAPPERS = frozenset({"tini", "dumb-init"})
_USER_SWITCHES = frozenset({"gosu", "su-exec"})                    # `gosu 사용자 명령 …`
_ITSELF = frozenset({"$0", "${0}", "$BASH_SOURCE", "${BASH_SOURCE[0]}"})
_SCRIPT_SUFFIXES = (".sh", ".bash")
_SHELL_SHEBANG = re.compile(r"#![^\n]*\b(?:ba|da|a|z|k)?sh\b")
_PROGRAM_DIRS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
_DOCKER_VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")

_NAME = re.compile(r"[A-Za-z_]\w*")
_ASSIGN = re.compile(r"([A-Za-z_]\w*)(?:\[[^\]\n]*\])?\+?=")
_ARGUMENTS = re.compile(r'("?)\$(?:@|\{@\})\1')                    # `"$@"`
_RUNS_ON = {**dict.fromkeys(_SHELLS, re.compile(r"-[celuvx]+|--|--login")),      # 뒤의 파일을 그대로 실행하는 옵션. `sh -n`은 문법만 본다
            "bash": re.compile(r"-[celuvx]+|--|--login|--noprofile|--norc|--posix"),
            **dict.fromkeys(_INIT_WRAPPERS, re.compile(r"-[cgsvw]+|--|--single-child|--verbose"))}
_MOST_MATCHES = 20_000                                               # `COPY`와 견주는 횟수. 넘으면 찾지 못한 것으로 둔다
_TAKES_CODE = re.compile(r"-\w*c")                                 # `sh -c`·`bash -lc`
# 새 셸이 읽을 이름이나, 변수에서 온 명령이나, 환경변수를 읽는 프로그램
_UNREAD_CODE = re.compile(r"\$[A-Za-z_{]|`|(?:^|[;&|(\n])[ \t]*(?:exec[ \t]+)?\0|(?<![\w.-])(?:printenv|env|envsubst)(?![\w./=-])")
_EMPTY_PARENS = re.compile(r"\([ \t]*\)")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|(\\?)([\w.-]+))")
_CLOSES = frozenset({"fi", "done", "esac", "}"})
_LEADS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"})     # 뒤에 명령이 이어지는 말
_DECLARES = frozenset({"export", "readonly", "declare", "typeset", "local"})
_ONLY_NAMES_A_FILE = frozenset({"chmod", "chown", "echo", "printf", "cp", "mv", "ln", "rm", "ls", "cat", "touch", "sed", "test", "[", "[["})
# 셸이나 컨테이너가 스스로 주는 이름
_GIVEN = frozenset({"PWD", "OLDPWD", "IFS", "RANDOM", "SECONDS", "LINENO", "PPID", "UID", "EUID", "OPTARG", "OPTIND", "OPTERR", "REPLY",
                    "HOSTNAME", "HOME", "PATH", "USER", "SHELL", "SHLVL", "FUNCNAME", "PIPESTATUS", "_"})


@dataclass(frozen=True)
class StartScript:
    path: Path | None                                    # 저장소에서 찾지 못했으면 None
    pointed_by: tuple[str, int, int]                     # (파일, 시작 줄, 끝 줄)
    runs: bool                                           # 실행하는 것이 분명한가. 다른 명령의 인자로만 나왔으면 거짓이다


@dataclass
class ShellEnv:
    hits: list[tuple[str, int]] = field(default_factory=list)          # (이름, 줄)
    unnamed: bool = False                                               # 이름을 읽을 수 없거나 밖에서 받는지 알 수 없는 접근
    calls_script: bool = False                                          # 다른 스크립트를 부른다
    runs_arguments: bool = False                                        # 받은 인자를 `exec "$@"`로 늘 실행한다


_Instruction = tuple[str, str, int, int]                 # (명령, 인자, 시작 줄, 끝 줄)


@dataclass(frozen=True)
class _Start:
    """ENTRYPOINT나 CMD 하나."""
    args: str
    items: list[str] | None                              # 배열 형식의 낱말들. 셸 형식이면 None
    start: int
    end: int


@dataclass
class _Branches:
    """갈라지는 묶음 하나(`if`·`case`·반복문·함수·`{ }`). 갈래마다 값을 준 이름을 모아, 끝날 때 모든 갈래에 있는 것만 남긴다."""
    kind: str
    before: set[str]                                     # 갈라지기 전에 값을 준 이름
    ends: list[set[str]] = field(default_factory=list)   # 갈래마다 끝났을 때의 이름. `exit`로 끝난 갈래는 넣지 않는다
    covers_all: bool = False                             # `else`나 `*)`가 있어 반드시 한 갈래를 지난다
    stopped: bool = False                                # 지금 갈래가 `exit`로 끝났다
    in_pattern: bool = True                              # `case`에서 갈래의 이름표를 기다린다
    number: int = 0                                      # 함수의 번호. 함수가 아니면 0
    chained: bool = False                                # `&&`·`||`·`|` 뒤에서 시작했다. 준 값이 뒤에 남는지 알 수 없다
    start: frozenset[str] = frozenset()                  # 묶음이 시작할 때 값을 준 이름


# ---- `start_command`에서 빌려 쓰는 부분. 그 파일의 함수가 바뀌면 이 함수와 import만 고친다 ----

def _read_dockerfile(text: str) -> Iterator[tuple[list[_Instruction], _Start | None, _Start | None]]:
    """(명령 목록, 마지막 단계의 ENTRYPOINT, CMD). Docker 버전에 따라 다르게 읽히는 파일이면 둘이다."""
    for instructions in dockerfile_readings(text):
        entrypoint, command = (None if used is None else _Start(used[0], dockerfile_exec_form(used[0]), used[1], used[2]) for used in dockerfile_final_stage(instructions))
        yield instructions, entrypoint, command


# ---- Dockerfile이 가리키는 스크립트 ----

def find_start_scripts(root: Path, read: Callable[[Path], str], dockerfile: str = "Dockerfile",
                       peek: Callable[[Path], str] | None = None) -> list[StartScript]:
    """`dockerfile`의 마지막 단계가 시작할 때 띄우는 셸 스크립트. `read`는 읽지 못하면 빈 글을 돌려주는 안전 읽기 함수다.

    `peek`은 셸 스크립트가 아닐 파일의 첫 줄을 볼 때 쓴다. 주지 않으면 `read`를 쓴다."""
    if not (root / dockerfile).exists():
        return []
    text = read(root / dockerfile).replace("\r\n", "\n")
    readings = [_scripts_in(root, read, peek or read, dockerfile, *reading) for reading in _read_dockerfile(text)]
    sure = set.intersection(*({script.path for script in scripts if script.runs} for scripts in readings))
    out: dict[Path | None, StartScript] = {}
    for script in (script for scripts in readings for script in scripts):
        out.setdefault(script.path, replace(script, runs=script.path in sure))       # 같은 스크립트는 처음 나온 것 하나만 남긴다
    return list(out.values())


def _scripts_in(root: Path, read: Callable[[Path], str], peek: Callable[[Path], str], dockerfile: str, instructions: list[_Instruction],
                entrypoint: _Start | None, command: _Start | None) -> list[StartScript]:
    files = _ImageFiles(root, instructions)
    out: list[StartScript] = []
    passes = script = False                                              # 지금 명령의 프로그램이 받은 인자를 실행하는 스크립트인가, 스크립트이기는 한가
    for args, start, end, program, first, opened, doubtful in _start_words(entrypoint, command):
        named = args.endswith(_SCRIPT_SUFFIXES)
        passes, script = passes and not program, script and not program
        if not (named or program or "/" in args or doubtful or first and script):
            continue
        runs = program or (first and passes)
        paths = files.find(args, by_path=runs and not opened)
        certain = len(paths) < 2
        if not named and files.matches_left:                             # 확장자가 없는 프로그램은 첫 줄로 가린다
            may_run = runs or opened or doubtful in _SHELLS
            paths = [path for path in paths if _SHELL_SHEBANG.match((read if may_run or path.suffix[1:] in ("", *_SHELLS) else peek)(path))]
            if not paths:
                continue
        if program:
            script = bool(paths)
            passes = certain and script and _runs_arguments(read(paths[0]))
        for path in paths or [None]:
            found = StartScript(path, (dockerfile, start, end), runs and certain)
            if found not in out:
                out.append(found)
    return out


def _runs_arguments(text: str) -> bool:
    try:
        return shell_env(text).runs_arguments
    except RecursionError:                                               # 이 오류는 이름을 읽을 때 알린다
        return False


def _start_words(entrypoint: _Start | None, command: _Start | None) -> Iterator[tuple[str, int, int, bool, bool, bool, str]]:
    """(낱말, 시작 줄, 끝 줄, 프로그램 자리인지, 그 프로그램의 첫 인자인지, 셸이 여는 파일인지, 앞에서 모르는 옵션을 받은 셸이나 `tini`의 이름).

    셸 형식 ENTRYPOINT는 CMD를 무시한다."""
    used = [item for item in (entrypoint, command) if item is not None]
    if entrypoint is not None and entrypoint.args and entrypoint.items is None:
        used = [entrypoint]
    wrapper = ""                                                         # 바로 앞의 셸이나 `tini`
    doubtful = ""
    program_seen = argument_seen = opens_file = False                    # `opens_file`: `sh start.sh`처럼 셸이 파일을 연다. `PATH`보다 작업 폴더가 먼저다
    for one in used:
        own_command = not program_seen                                    # 앞의 ENTRYPOINT가 프로그램을 정했으면 CMD는 모두 그 인자다
        for item in [one.args] if one.items is None else one.items:
            for number, part in enumerate(re.split(r"[;&|()\n]+", item)):    # `sh -c "./a.sh && ./b.sh"`는 명령 둘이다
                if number and own_command:
                    program_seen = argument_seen = False
                    doubtful = ""
                for word in filter(None, re.split(r"[\s\"']+", part)):
                    base, after_shell = word.rsplit("/", 1)[-1], opens_file
                    wraps = word.startswith("-") or base in _SHELLS or base in _INIT_WRAPPERS or base == "exec" or word in _LEADS or _ASSIGN.match(word) is not None
                    opens_file = base in _SHELLS or (opens_file and wraps and _TAKES_CODE.fullmatch(word) is None)
                    if word.startswith("-"):                             # 실행하지 않을 수도 있는 옵션이면 뒤의 파일은 프로그램도 첫 인자도 아니다
                        if wrapper not in _RUNS_ON or not _RUNS_ON[wrapper].fullmatch(word):
                            program_seen = argument_seen = True
                            doubtful = doubtful or (wrapper if wrapper in _RUNS_ON else "")
                    else:
                        wrapper = base
                    program, first = not wraps and not program_seen, not wraps and program_seen and not argument_seen
                    yield word, one.start, one.end, program, first, after_shell, "" if wraps else doubtful
                    program_seen, argument_seen = program_seen or program, argument_seen or first


class _ImageFiles:
    """마지막 단계의 이미지에 `COPY`·`ADD`로 들어간 파일이 저장소의 어느 파일인지."""

    def __init__(self, root: Path, instructions: list[_Instruction]) -> None:
        self.root = root
        self.workdir = "/"
        self.copies: list[tuple[list[str] | None, str, bool]] = []       # (저장소 경로들, 컨테이너 경로, 폴더로 적었는지). 다른 단계에서 가져왔으면 경로가 None이다
        values: dict[str, str] = {}                                      # 이미지를 만들 때의 값
        running: dict[str, str] = {}                                     # 컨테이너에 남는 값. `ARG`에서 온 자리는 `$?`다
        path = "$PATH"
        for name, args, _, _ in _final_instructions(instructions):
            if name in ("ENV", "ARG"):
                values.update(_docker_values(_filled(args, values)))
                if name == "ENV":
                    running.update(_docker_values(_filled(args, running)))
                    path = running.get("PATH", path)
                else:
                    for given in _docker_values(args):
                        running.setdefault(given, "$?")
            elif name == "WORKDIR":
                self.workdir = posixpath.normpath(posixpath.join(self.workdir, _filled(args, values)))
            elif name in ("COPY", "ADD"):
                self._copy(_filled(args, values))
        folders = path.replace("${PATH}", "$PATH").split(":")
        known = folders.index("$PATH") if "$PATH" in folders else len(folders)
        self.inherits_path = "$PATH" in folders
        self.matches_left = _MOST_MATCHES
        self.path: list[tuple[str, bool]] = []                           # 프로그램을 찾는 폴더들과, 그 앞에 모르는 폴더가 없는지. 값을 모르는 변수가 있으면 비어 있다
        if not any("$" in folder and folder != "$PATH" for folder in folders):
            self.path = [(place, number < known) for number, folder in enumerate(folders) for place in (_PROGRAM_DIRS if folder == "$PATH" else (folder,))]

    def _copy(self, args: str) -> None:
        elsewhere = False
        while args.startswith("--"):
            flag, _, args = args.partition(" ")
            elsewhere = elsewhere or flag.startswith("--from")
            args = args.lstrip()
        try:
            words = json.loads(args) if args.startswith("[") else shlex.split(args)
        except (ValueError, RecursionError):
            return
        if not isinstance(words, list) or len(words) < 2 or not all(isinstance(word, str) for word in words):
            return
        *sources, target = words
        folder = target.endswith(("/", "/.")) or target in (".", "..") or len(sources) > 1
        self.copies.append((None if elsewhere else sources, posixpath.normpath(posixpath.join(self.workdir, target)), folder))

    def find(self, word: str, *, by_path: bool) -> list[Path]:
        """`word`가 가리키는 저장소의 파일. 찾지 못하면 비어 있고, 어느 것인지 알 수 없으면 둘 이상이다.

        `by_path`면 경로 없이 적은 이름을 작업 폴더가 아니라 `PATH`의 폴더 순서로만 찾는다."""
        if "$" in word:
            return []
        named_only = "/" not in word
        folders = [] if named_only and by_path else [(".", True)]
        folders += self.path if named_only else []
        found: list[Path] = []
        for folder, sure in folders:
            path, replaced = self._last_at(posixpath.normpath(posixpath.join(self.workdir, folder, word)))
            if replaced and not found:
                return []
            if path is not None and path not in found:
                found.append(path)
            if path is not None and sure:                                # 앞에 모르는 폴더가 없으면 이 파일이 실행된다. 있으면 뒤의 폴더도 본다
                return found
        if found and named_only and self.inherits_path:                  # 물려받은 `PATH`가 `COPY`로 넣은 자리를 먼저 찾을 수도 있다
            places = {place for sources, target, folder in self.copies for place in (target, posixpath.join(target, word))
                      if posixpath.basename(place) == word and any(self._match(place, source, target, folder) for source in sources or ())}
            found += [path for path, _ in map(self._last_at, sorted(places)) if path is not None]
        return list(dict.fromkeys(found)) if self.matches_left else []

    def _last_at(self, place: str) -> tuple[Path | None, bool]:
        """컨테이너의 `place`에 마지막으로 남은 저장소의 파일과, 다른 단계에서 가져온 파일이 그 자리를 덮었을 수 있는지."""
        for sources, target, folder in reversed(self.copies):             # 같은 자리에 두 번 넣으면 뒤의 것이 남는다
            if place != target and not place.startswith(target.rstrip("/") + "/"):
                continue
            if sources is None:
                return None, True
            for source in reversed(sources):
                if (path := self._match(place, source, target, folder)) is not None:
                    return path, False
        return None, False

    def _match(self, place: str, source: str, target: str, folder: bool) -> Path | None:
        if not self.matches_left:
            return None
        self.matches_left -= 1
        source = posixpath.normpath(source.lstrip("/") or ".")
        if source.startswith(".."):
            return None
        inside = posixpath.relpath(place, target)
        if (self.root / source).is_dir():
            wanted = None if inside.startswith("..") else posixpath.normpath(posixpath.join(source, inside))
        elif place == target and not folder:
            wanted = source
        elif "/" not in inside and fnmatch.fnmatchcase(inside, posixpath.basename(source)):       # 폴더에 넣은 파일. `*.sh`도 여기서 맞춘다
            wanted = posixpath.join(posixpath.dirname(source), inside)
        else:
            return None
        return self.root / wanted if wanted and (self.root / wanted).is_file() else None


def _final_instructions(instructions: list[_Instruction]) -> list[_Instruction]:
    """마지막 단계의 명령. `FROM <앞 단계>`로 이어받았으면 그 단계의 명령을 앞에 붙인다."""
    stages: dict[str, list[_Instruction]] = {}
    current: list[_Instruction] = []
    alias = None
    for item in instructions:
        if item[0] == "FROM":
            if alias:
                stages[alias] = current
            tokens = [token for token in item[1].split() if not token.startswith("--")]
            current = list(stages.get(tokens[0].lower() if tokens else "", []))
            alias = tokens[2].lower() if len(tokens) >= 3 and tokens[1].upper() == "AS" else None
        else:
            current.append(item)
    return current


def _docker_values(args: str) -> dict[str, str]:
    try:
        words = shlex.split(args)
    except ValueError:
        return {}
    if words and "=" not in words[0]:                                      # 옛 표기 `ENV 이름 값`
        return {words[0]: " ".join(words[1:])} if len(words) > 1 else {}
    return dict(word.split("=", 1) for word in words if "=" in word)


def _filled(text: str, values: dict[str, str]) -> str:
    return _DOCKER_VARIABLE.sub(lambda m: values.get(m.group(1) or m.group(2), m.group(0)), text)


# ---- 스크립트가 읽는 환경변수 ----

def shell_env(text: str) -> ShellEnv:
    scanner = _Shell(text.lstrip("\ufeff").replace("\r\n", "\n"))
    scanner.commands("")
    return scanner.out


def _code_for_a_shell(words: list[str], raw: list[str]) -> str | None:
    """새 셸(`sh -c`·`su -c`)이나 나중의 셸(`trap`)이 실행할 글. 지금 셸이 펼치는 `$`와 `` ` ``는 `\\0`으로 바꾼다. 그런 명령이 아니면 None."""
    at = 1 if words[0] == "trap" else None
    for number, word in enumerate(words):
        base, option = word.rsplit("/", 1)[-1], number + 1
        while at is None and option < len(words) and (base in _SHELLS and words[option][:1] in ("-", "+") or base in ("su", "runuser")):
            if _TAKES_CODE.fullmatch(words[option]):
                at = option + 1
            option += 2 if re.fullmatch(r"[-+]\w*[oO]", words[option]) else 1          # `-o pipefail`
    if at is None or at >= len(raw):
        return None
    out, quoted, place, code = "", False, 0, raw[at]
    while place < len(code):
        char = code[place]
        if char == "'" and not quoted:
            end = code.find("'", place + 1)
            end = len(code) if end < 0 else end
            out, place = out + code[place + 1:end], end + 1
        elif char == "\\":
            out, place = out + code[place + 1:place + 2], place + 2
        else:
            quoted = quoted != (char == '"')
            out, place = out + ("" if char == '"' else "\0" if char in "$`" else char), place + 1
    return out


def _runs_what_it_was_given(words: list[str], raw: list[str]) -> bool:
    """`exec` 뒤의 명령이 받은 인자(`"$@"`)를 첫 인자부터 실행하는지. 다른 프로그램에 넘기기만 하면 실행하는지 알 수 없다."""
    at = next((number for number, word in enumerate(raw) if _ARGUMENTS.fullmatch(word)), None)
    if at is None:
        return False
    before = words[:at - 1] if at and words[at - 1] in _ITSELF else words[:at]
    while before:
        program = before[0].rsplit("/", 1)[-1]
        if program in _USER_SWITCHES:
            before = before[2:]
        elif program in _RUNS_ON:
            before = before[1:]
            while before and _RUNS_ON[program].fullmatch(before[0]):
                before = before[1:]
        else:
            return False
    return True


class _Shell:
    """셸 글을 앞에서부터 한 번 읽는다. 따옴표·주석·`$( )`·here-doc을 구분해, 셸이 펼치는 자리의 `$이름`만 본다."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0
        self.out = ShellEnv()
        self.own: set[str] = set()                       # 여기까지 어느 길로 와도 스크립트가 값을 준 이름
        self.perhaps: set[str] = set()                   # 어떤 길에서만 값을 준 이름
        self.outside: set[str] = set()                   # 밖에서 받는 이름
        self.pending: list[str] = []                     # 지금 명령 앞에 적은 대입
        self.blocks: list[_Branches] = []
        self.outer = 0                                   # 지금 셸 밖에서 시작한 묶음의 수. `$( )` 안의 `exit`는 그 묶음을 끝내지 않는다
        self.moved = False                               # `set --`나 `shift`로 받은 인자를 바꾸거나, 다른 명령을 `exec`하는 길이 있다
        self.functions = 0
        self.defining = False                            # `이름()` 뒤라서 다음 `{`가 함수의 몸이다
        self.given_in: dict[str, set[int]] = {}          # 이름마다 값을 준 함수(함수 밖이면 0)
        self.read_in: dict[str, set[int]] = {}           # 이름마다 읽은 함수(함수 밖이면 0)
        self.heredocs: list[tuple[bool, bool, str]] = [] # (앞 탭을 빼는지, 글자 그대로인지, 끝 표시)

    # -- 명령

    def commands(self, closer: str) -> None:
        """`closer`(`)`나 `` ` ``)가 나오거나 글이 끝날 때까지 명령을 읽는다."""
        words: list[str] = []
        saved, self.pending = self.pending, []
        own, blocks, self.blocks = set(self.own), self.blocks, list(self.blocks)
        outer, self.outer = self.outer, len(blocks)
        moved = self.moved
        chained = False                                  # `&&`·`||`·`|` 뒤의 명령인지
        while self.at < len(self.text):
            char = self.text[self.at]
            if char == closer and not (char == ")" and self._before_pattern(words, len(blocks))):
                self.at += 1
                break
            if char in " \t":
                self.at += 1
            elif self.text.startswith("\\\n", self.at):
                self.at += 2
            elif char == "#":
                self.at = self._line_end()
            elif char == "\n":
                self.at += 1
                self._finish(words, chained)
                words, chained = [], chained and not words   # `&&` 바로 뒤의 줄바꿈은 명령을 끝내지 않는다
                self._skip_heredocs()
            elif char == ")":
                self.at += 1
                self._pattern(words)
                words, chained = [], False
            elif char in ";&|":
                pair = self.text[self.at:self.at + 2]
                piped = char == "|" and pair != "||"
                self._finish(words, chained, aside=piped or (char == "&" and pair not in ("&&", "&>")))
                if pair in (";;", ";&"):
                    self._next_branch(pattern=True)
                words, chained = [], piped or pair in ("&&", "||")
                self.at += 2 if pair in ("&&", "||", ";;", ";&", "|&") else 1
            elif char == "(" and words and (empty := _EMPTY_PARENS.match(self.text, self.at)):
                self.at = empty.end()
                words, self.defining = [], True
            elif char == "(":
                self.at += 1
                self._finish(words, chained)
                self.commands(")")
                words, chained = [], False
            elif char in "<>":
                self._redirect()
                if words[:1] == ["exec"] and all(map(str.isdigit, words[1:])):      # `exec 2>&1`은 다른 명령으로 바뀌지 않는다
                    words = [":"]
            else:
                word = self._word()
                if word == "{" and words[:1] == ["function"]:
                    words, self.defining = [], True
                if not words and word in _LEADS:          # 뒤의 명령을 읽기 전에 알아야 그 안에서 읽는 이름의 자리를 안다
                    self._lead(word, chained)
                    chained = False
                    continue
                words.append(word)
                assigned = _ASSIGN.match(word)
                if assigned and all(map(_ASSIGN.match, words)):
                    self.pending.append(assigned.group(1))
        self._finish(words, chained)
        self.pending, self.outer = saved, outer
        if closer:                                       # `( )`와 `$( )` 안에서 준 값은 밖에 남지 않는다
            self.own, self.blocks, self.moved = own, blocks, moved
        else:
            self._settle_functions()

    _in_backticks = False

    def _word(self) -> str:
        start = self.at
        while self.at < len(self.text):
            char = self.text[self.at]
            if char in " \t\n;&|()<>":
                if char == "(" and _ASSIGN.fullmatch(self.text, start, self.at):       # 배열 `A=(…)`
                    self.at += 1
                    self.commands(")")
                    continue
                break
            if char == "`" and self.at > start and self.text[start] != "`" and self._in_backticks:
                break
            self._piece(char)
        if self.at == start:                              # 어떤 글자든 한 칸은 나아간다
            self.at += 1
        return self.text[start:self.at]

    def _piece(self, char: str) -> None:
        """낱말 안의 한 조각을 지나간다."""
        if char == "\\":
            self.at += 2
        elif char == "'":
            self._single()
        elif char == '"':
            self.at += 1
            self._double('"')
        elif char == "$":
            self._dollar(quoted=False)
        elif char == "`":
            self._backticks()
        else:
            self.at += 1

    def _finish(self, words: list[str], chained: bool, aside: bool = False) -> None:
        """명령 하나가 끝났다. 값을 준 이름과 다른 스크립트를 부르는지를 적는다. `aside`는 뒤가 `|`나 `&`라 다른 셸에서 도는지다."""
        self.pending = []
        if not words:
            return
        first = words[0]
        if first in _CLOSES:
            self._close(aside)
            return
        if first == "function":                           # 몸이 다음 줄에서 시작한다
            self.defining = True
            return
        if first in ("for", "select", "case"):
            self.blocks.append(self._block(first, chained))
            if first != "case" and len(words) > 1:
                self._give(words[1], sure=True)
            return
        sure = not chained and not aside
        given = []
        while words and (assigned := _ASSIGN.match(words[0])):
            given.append(assigned.group(1))
            words = words[1:]
        if not words:                                     # 뒤에 명령이 있으면 그 명령에만 주는 값이다
            for name in given:
                self._give(name, sure)
            return
        moved = self.moved
        self._command([word.strip("\"'") for word in words], words, sure)
        if aside:                                         # 따로 도는 셸의 `exec`와 `shift`는 지금 셸을 바꾸지 않는다
            self.moved = moved

    def _command(self, words: list[str], raw: list[str], sure: bool) -> None:
        if words[0] == "exec" and len(words) > 1:
            words, raw = words[1:], raw[1:]
            if _ARGUMENTS.fullmatch(raw[0]) and sure and not self.blocks and not self.moved:
                self.out.runs_arguments = True
            elif not _runs_what_it_was_given(words, raw):
                self.moved = True
        program, args = words[0].rsplit("/", 1)[-1], words[1:]
        if (program == "shift" or program == "set" and "--" in args) and not self._function():
            self.moved = True
        plain = [arg for arg in args if not arg.startswith("-")]
        if program == "exit" and sure and len(self.blocks) > self.outer:
            self.blocks[-1].stopped = True
        elif program in _DECLARES:
            for arg in raw[1:]:
                if assigned := _ASSIGN.match(arg):
                    self._give(assigned.group(1), sure)
        elif program in ("read", "unset"):
            for name in plain:
                self._give(name, sure)
        elif program == "getopts":
            self._give(plain[1] if len(plain) > 1 else "", sure)
        elif program in ("eval", "envsubst"):
            self.out.unnamed = True
        elif program == "printenv":
            for name in plain:
                self._read(name, self.at - 1)
        elif program in (".", "source"):                  # 가상환경을 켜는 `activate`는 앱의 설정을 읽지 않는다
            self.out.calls_script = self.out.calls_script or not plain or plain[0].rsplit("/", 1)[-1] != "activate"
        elif program not in _ONLY_NAMES_A_FILE and (code := _code_for_a_shell(words, raw)) is not None:
            self.out.unnamed = self.out.unnamed or _UNREAD_CODE.search(code) is not None
            self.out.calls_script = self.out.calls_script or ".sh" in code
        elif program not in _ONLY_NAMES_A_FILE and ((program in _SHELLS and plain) or any(word.endswith(_SCRIPT_SUFFIXES) for word in words)):
            self.out.calls_script = True

    def _give(self, name: str, sure: bool) -> None:
        if _NAME.fullmatch(name):
            (self.own if sure else self.perhaps).add(name)
            self.given_in.setdefault(name, set()).add(self._function())

    # -- 갈라지는 묶음

    def _block(self, kind: str, chained: bool, number: int = 0) -> _Branches:
        return _Branches(kind, set(self.own), number=number, chained=chained, start=frozenset(self.own))

    def _lead(self, word: str, chained: bool) -> None:
        block = self.blocks[-1] if self.blocks else None
        if word in ("if", "while", "until"):
            self.blocks.append(self._block(word, chained))
        elif word == "{":
            kind = "function" if self.defining else "chained" if chained else "group"
            self.functions += self.defining
            self.blocks.append(self._block(kind, chained, number=self.functions if self.defining else 0))
            self.defining = False
        elif block is None:
            return
        elif word == "then" and block.kind == "if" and not block.ends or word == "do" and block.kind in ("while", "until"):
            block.before = set(self.own)                  # 첫 조건은 반드시 한 번 지난다
        elif word in ("elif", "else") and block.kind == "if":
            self._next_branch()
            block.covers_all = word == "else"

    def _next_branch(self, *, pattern: bool = False) -> None:
        if not self.blocks:
            return
        block = self.blocks[-1]
        if not block.stopped:
            block.ends.append(self.own)
        self.perhaps |= self.own - block.before
        self.own, block.stopped, block.in_pattern = set(block.before), False, pattern

    def _before_pattern(self, words: list[str], outer: int) -> bool:
        """`$( )` 안의 `)`가 닫는 괄호가 아니라 `case`의 이름표 끝인지. `outer`는 `$( )` 밖의 묶음 수다."""
        if words[:1] in (["case"], ["esac"]):
            return words[0] == "case"
        return len(self.blocks) > outer and self.blocks[-1].kind == "case" and self.blocks[-1].in_pattern

    def _pattern(self, words: list[str]) -> None:
        """`case`의 이름표 `값)`. 첫 이름표는 `case … in 값)`처럼 같은 줄에 올 수 있다."""
        if words[:1] == ["case"]:
            self._finish(words, False)
        if self.blocks and self.blocks[-1].kind == "case":
            self.blocks[-1].in_pattern = False
            self.blocks[-1].covers_all = self.blocks[-1].covers_all or words[-1:] == ["*"]

    def _close(self, aside: bool) -> None:
        if not self.blocks:
            return
        block = self.blocks.pop()
        self._join(block)
        if aside or block.chained:
            self.perhaps |= self.own - block.start
            self.own &= block.start

    def _join(self, block: _Branches) -> None:
        """묶음이 끝났다. 어느 갈래로 와도 값을 준 이름만 남긴다."""
        if block.kind == "group":
            return
        if not block.stopped and not (block.kind == "case" and block.in_pattern):
            block.ends.append(self.own)
        self.perhaps |= self.own - block.before
        ends = block.ends if block.covers_all else [*block.ends, block.before]
        self.own = set.intersection(*ends) if ends else set(block.before)

    def _function(self) -> int:
        """지금 읽는 자리가 들어 있는 함수. 함수 밖이면 0."""
        return next((block.number for block in reversed(self.blocks) if block.number), 0)

    def _settle_functions(self) -> None:
        for name, readers in self.read_in.items():
            if 0 not in readers and self.given_in.get(name, set()) - readers:
                self.out.unnamed = True

    # -- 펼치는 자리

    def _read(self, name: str, position: int) -> None:
        if not _NAME.fullmatch(name) or name in self.own or name in self.pending or name in _GIVEN or name.startswith("BASH"):
            return
        if name in self.perhaps and name not in self.outside:
            self.out.unnamed = True
        self.outside.add(name)
        self.read_in.setdefault(name, set()).add(self._function())
        self.out.hits.append((name, self.text.count("\n", 0, position) + 1))

    def _dollar(self, *, quoted: bool) -> None:
        start = self.at
        following = self.text[start + 1:start + 2]
        if following == "(":
            self.at += 2
            self.commands(")")
        elif following == "{":
            self._braces()
        elif following == "'" and not quoted:
            self.at += 1
            self._single(escapes=True)
        elif name := _NAME.match(self.text, start + 1):
            self.at = name.end()
            self._read(name.group(), start)
        else:
            self.at += 1 if following in ("", '"') else 2                # `$1`·`$@`·`$?`

    def _braces(self) -> None:
        """`${이름…}`. 뒤에 적은 기본값 안의 이름도 읽는다."""
        start = self.at
        self.at += 2
        mark = self.text[self.at:self.at + 1]
        if mark in ("!", "#") and _NAME.match(self.text, self.at + 1):
            self.at += 1
        name = _NAME.match(self.text, self.at)
        if name is not None:
            self.at = name.end()
            if mark == "!":
                self.out.unnamed = True
            self._read(name.group(), start)
        gives = re.compile(r":?=").match(self.text, self.at)
        self._double("}")
        if name is not None and gives:
            self._give(name.group(), sure=True)

    def _double(self, closer: str) -> None:
        """큰따옴표 안이나 `${ }` 안. `$`와 `` ` ``만 펼친다."""
        while self.at < len(self.text):
            char = self.text[self.at]
            if char == closer:
                self.at += 1
                return
            if char == "\\":
                self.at += 2
            elif char == "$":
                self._dollar(quoted=True)
            elif char == "`":
                self._backticks()
            elif char == '"':                             # `${A:-"…"}`
                self.at += 1
                self._double('"')
            else:
                self.at += 1

    def _backticks(self) -> None:
        self.at += 1
        if self._in_backticks:                            # 닫는 자리
            return
        self._in_backticks = True
        self.commands("`")
        self._in_backticks = False

    def _single(self, *, escapes: bool = False) -> None:
        self.at += 1
        while self.at < len(self.text) and self.text[self.at] != "'":
            self.at += 2 if escapes and self.text[self.at] == "\\" else 1
        self.at += 1

    # -- 줄 단위

    def _line_end(self) -> int:
        end = self.text.find("\n", self.at)
        return len(self.text) if end < 0 else end

    def _redirect(self) -> None:
        if self.text.startswith("<<<", self.at):
            self.at += 3
        elif here := _HEREDOC.match(self.text, self.at):
            self.at = here.end()
            literal = here.group(2) or here.group(3)
            self.heredocs.append((bool(here.group(1)), bool(literal or here.group(4)), literal or here.group(5)))
        else:                                             # `>&2`의 `&`는 명령을 끊지 않는다
            self.at += 2 if self.text[self.at + 1:self.at + 2] == "&" else 1

    def _skip_heredocs(self) -> None:
        """here-doc 본문. 끝 표시를 따옴표로 감싸지 않았으면 셸이 `$이름`을 펼친다."""
        waiting, self.heredocs = self.heredocs, []
        for tabbed, literal, ending in waiting:
            start = self.at
            while self.at < len(self.text):
                end = self._line_end()
                line = self.text[self.at:end]
                body_end, self.at = self.at, end + 1
                if (line.lstrip("\t") if tabbed else line) == ending:
                    break
            else:
                body_end = len(self.text)
            after = self.at
            if not literal:
                whole, self.text, self.at = self.text, self.text[:body_end], start
                self._double("")
                self.text = whole
            self.at = min(after, len(self.text))
