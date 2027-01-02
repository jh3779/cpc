"""#417 `start_script`: 시작 명령이 직접 실행하는 스크립트에 실행 권한이 있는지. 저장소 파일만 읽고 실행하지 않는다.

may_be_refused(root, text, script, in_image=…) -> bool      권한이 없어 시작하지 못할 수 있으면 참

- `sh run.sh`처럼 셸이 읽어서 도는 파일은 권한이 필요 없다.
- 이미지에서는 그 자리에 마지막으로 넣은 `COPY`·`ADD`의 `--chmod`(없으면 저장소 파일의 권한)를 쓰고, 뒤의 `RUN chmod`가 바꾼다.
- 권한은 비트로 따라가며, 확실한 것만 남긴다. 누구나 읽고 실행할 수 있어야 통과한다. `u+x`나 `744`는 다른 사용자로 켜면 거부될 수 있다.
- 권한을 주는 `chmod`는 늘 도는 것이 분명할 때만 센다: `RUN`의 마지막 `&&` 묶음에서 명령으로 적은 것. 그 묶음이 모두 성공해야 빌드가 이어진다.
- 대상을 적지 않은 `+x`는 모두에게 준 것으로 본다(이미지를 만들 때의 `umask`는 022다). 같은 `RUN`에 `umask`가 있으면 주지 않은 것으로 본다.
- 그 밖의 `chmod`(조건문, `||`, `find … -exec`)는 돌았을 수도 있다고 보고 빼앗을 수 있는 권한만 뺀다. 대상이나 값을 읽지 못하면 이 파일의 것일 수 있다고 본다.
- `chmod`라고 적지 않은 것(`install -m`, 따로 실행한 스크립트)은 보지 않는다.
"""
from __future__ import annotations

import fnmatch
import posixpath
import re
from collections.abc import Iterator
from pathlib import Path

from .start_command import dockerfile_exec_form
# `start_scripts`가 컨테이너의 경로를 저장소의 파일에 잇는 방법을 그대로 쓴다. 그 파일의 구조가 바뀌면 이 import와 `_places`만 고친다
from .start_scripts import _final_instructions, _ImageFiles, _read_dockerfile, _start_words

_MOST_INSTRUCTIONS = 200                                             # 명령마다 앞부분을 다시 읽으므로, 더 길면 모르는 것으로 둔다
_READ_AND_RUN = 0o555                                                # 셸 스크립트는 읽을 수도 있어야 돈다
_FLAG = re.compile(r"--chmod=(\S+)")
_RUN_FLAGS = re.compile(r"(?:--\w+(?:=\S+)?\s+)*")
_OPTION = re.compile(r"-[Rcfv]+|--[a-z]\S*")
_CLAUSE = re.compile(r"([ugoa]*)((?:[-+=][rwxXst]*)+)")
_SHELL = re.compile(r"(?:/usr)?(?:/bin/)?(?:ba|da|a)?sh(?: -(?:[eux]*o pipefail|[eux]+))* -[eux]*c")
_LEAVES = frozenset({"exit", "exec", "return", "break", "continue", "eval", "source"})       # 뒤의 명령을 건너뛸 수 있다
_BEFORE_COMMAND = frozenset({"then", "else", "do", "{", "!"})
# 셸 글의 조각. 따옴표나 역슬래시로 적은 구분자는 낱말의 일부다
_PIECE = re.compile(r"""(?P<space>[^\S\n]+|\\\n|\#[^\n]*)|(?P<redirect>&?[<>][<>&|]*)|(?P<joint>\n|[();|&`]+)|(?P<word>(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s\\'"();|&<>`])+)""", re.S)
_QUOTED = re.compile(r"""'([^']*)'|"((?:\\.|[^"\\])*)"|\\(.)""", re.S)


def may_be_refused(root: Path, text: str, script: Path, *, in_image: bool) -> bool:
    """`text`는 `script`를 띄우는 `Dockerfile`이다. `in_image`가 거짓이면 저장소의 파일을 그 자리에서 실행한다."""
    own = bool(script.stat().st_mode & 0o100)                          # Git은 실행 권한을 있음과 없음으로만 남긴다
    for instructions, entrypoint, command in _read_dockerfile(text):
        places = set(_places(root, instructions, script, entrypoint, command))
        if in_image and "chmod" in text:
            if any(not _granted(root, _final_instructions(instructions), script, place, own) for place in places):
                return True
        elif places and not own:
            return True
    return False


def _places(root: Path, instructions: list, script: Path, entrypoint: object, command: object) -> Iterator[str]:
    """시작 명령이 `script`를 직접 실행하는 컨테이너 경로들. 셸이 여는 파일은 뺀다."""
    files = _ImageFiles(root, instructions)
    for word, _, _, _, _, opened, _ in _start_words(entrypoint, command):
        if opened or "$" in word:
            continue
        for folder in (".",) if "/" in word else [folder for folder, _ in files.path]:
            place = posixpath.normpath(posixpath.join(files.workdir, folder, word))
            if files._last_at(place)[0] == script:
                yield place
                break


def _granted(root: Path, instructions: list, script: Path, place: str, own: bool) -> bool:
    if len(instructions) > _MOST_INSTRUCTIONS:
        return False
    bits = 0                                                           # 확실히 있는 권한. 모르면 0이다
    for number, (name, args, _, _) in enumerate(instructions):
        before = [item for item in instructions[:number] if item[0] not in ("COPY", "ADD", "RUN")]
        if name in ("COPY", "ADD"):
            if _ImageFiles(root, [*before, instructions[number]])._last_at(place)[0] == script:
                flag = _FLAG.search(args)
                bits = 0o755 if own else 0o644
                bits = _changed(bits, flag.group(1)) if flag else bits
        elif name == "RUN" and ("<<" in args or "chmod" in args and _run_words(args)[1] is None and not _usual_shell(before)):      # 이어지는 줄에 적은 명령과 모르는 셸의 명령은 읽지 않는다
            bits = 0
        elif name == "RUN" and "chmod" in args:
            for sure, mode in _chmods(args, _ImageFiles(root, before).workdir, place):
                after = _changed(bits, mode, masked="umask" in args)
                bits = after if sure else bits & after
    return bits & _READ_AND_RUN == _READ_AND_RUN


def _usual_shell(instructions: list) -> bool:
    """`SHELL`로 바꾼 셸도 명령을 적힌 대로 실행하는지."""
    shell = next((args for name, args, _, _ in reversed(instructions) if name == "SHELL"), None)
    return shell is None or _SHELL.fullmatch(" ".join(dockerfile_exec_form(shell) or [])) is not None


def _run_words(args: str) -> tuple[str, list[str] | None]:
    """`RUN`의 (앞에 붙은 옵션, 셸 없이 바로 실행하는 명령의 낱말들). 셸에 적은 명령이면 낱말은 None이다."""
    flags = _RUN_FLAGS.match(args).group(0)
    return flags, dockerfile_exec_form(args[len(flags):])


def _chmods(args: str, workdir: str, place: str) -> Iterator[tuple[bool, str]]:
    """`RUN` 한 줄에서 `place`의 권한을 바꾸는 (반드시 그렇게 되는지, 값)들. 값을 모르면 비어 있다."""
    flags, words = _run_words(args)
    yield from _in_shell(args[len(flags):], workdir, place, "--mount" not in flags) if words is None else _in_command(words, workdir, place, "--mount" not in flags)


def _in_shell(text: str, folder: str | None, place: str, sure: bool) -> Iterator[tuple[bool, str]]:
    parts = _commands(text)
    if parts is None:
        yield False, ""
        return
    last = max((number for number, (joint, _) in enumerate(parts) if joint != "&&"), default=0)     # 마지막 `&&` 묶음의 첫 명령
    waits = not any(re.search(r"(?<!&)&(?!&)", joint) for joint, _ in parts)        # `&`로 띄운 명령은 나중에 권한을 바꿀 수 있다
    sure = sure and waits and parts[last][0] in ("", ";") and not any(_may_leave(words) for _, words in parts)
    for number, (_, words) in enumerate(parts):
        runs = sure and number >= last
        if words[:1] in (["cd"], ["pushd"], ["popd"]):
            folder = posixpath.join(folder, words[1]) if runs and folder and words[0] == "cd" and len(words) == 2 and _plain(words[1]) and not words[1].startswith("-") else None
        yield from _in_command(words, folder, place, runs)


def _may_leave(words: list[str]) -> bool:
    command = next((word for word in words if word not in _BEFORE_COMMAND), "")
    return command == "." or bool(_LEAVES & set(words))               # `find .`의 점은 폴더다


def _commands(text: str) -> list[tuple[str, list[str]]] | None:
    """셸에 적은 글을 (앞의 이음표, 낱말들)로 나눈다. 나누지 못하면 None."""
    parts: list[tuple[str, list[str]]] = [("", [])]
    at, skip = 0, False
    while at < len(text):
        piece = _PIECE.match(text, at)
        if piece is None:                                              # 닫지 않은 따옴표
            return None
        at = piece.end()
        if piece.lastgroup == "redirect":
            skip = True                                                # 다음 낱말은 입출력을 돌리는 파일 이름
        elif piece.lastgroup == "joint":
            parts.append((piece.group(0).replace("\n", ";"), []))
            skip = False
        elif piece.lastgroup == "word":
            if not skip:
                parts[-1][1].append(_QUOTED.sub(_unquoted, piece.group(0)))
            skip = False
    while len(parts) > 1 and not parts[-1][1] and parts[-1][0] == ";":
        parts.pop()
    return parts


def _unquoted(quoted: re.Match[str]) -> str:
    single, double, escaped = quoted.groups()
    return single if single is not None else escaped if double is None else re.sub(r'\\([$`"\\])', r"\1", double)


def _in_command(words: list[str], folder: str | None, place: str, sure: bool) -> Iterator[tuple[bool, str]]:
    for number, word in enumerate(words):
        if posixpath.basename(word) != "chmod":
            if "chmod" in word and re.search(r"\s", word):             # `sh -c "chmod …"`
                yield from _in_shell(word, None, place, False)
            continue
        given = [item for item in words[number + 1:] if not _OPTION.fullmatch(item)]
        options = [item for item in words[number + 1:] if _OPTION.fullmatch(item)]
        deep = any("R" in item or item == "--recursive" for item in options)
        if any(item.startswith("--reference") for item in options):
            given.insert(0, "")
        mode, targets = given[0] if given else "", given[1:]
        named = [_names(target, folder, place, deep) for target in targets]
        if sure and number == 0 and True in named:
            yield True, mode
        elif not targets or any(one is not False for one in named):
            yield False, mode


def _plain(target: str) -> bool:
    return not re.search(r"[$`{}~\\]", target)


def _names(target: str, folder: str | None, place: str, deep: bool) -> bool | None:
    """`target`이 `place`를 가리키는지. 알 수 없으면 None."""
    if not _plain(target):
        return None
    if folder is None and not target.startswith("/"):
        return None if deep or ".." in target or fnmatch.fnmatchcase(posixpath.basename(place), posixpath.basename(target)) else False
    wanted, parts = posixpath.normpath(posixpath.join(folder or "/", target)).strip("/").split("/"), place.strip("/").split("/")
    wanted = [part for part in wanted if part]
    if not (len(wanted) <= len(parts) if deep else len(wanted) == len(parts)) or not all(map(fnmatch.fnmatchcase, parts, wanted)):
        return False
    return None if any(part.startswith(".") and not want.startswith(".") for part, want in zip(parts, wanted)) else True     # `*`가 숨은 파일도 가리키는지는 셸 설정(`dotglob`)에 달렸다


def _changed(bits: int, mode: str, masked: bool = False) -> int:
    """`mode`로 바꾼 뒤의 권한. 읽지 못하는 값이면 0이다. `masked`면 `umask`를 바꾼 명령이라, 대상을 적지 않은 `+x`가 누구에게 권한을 주는지 모른다."""
    if re.fullmatch(r"[0-7]{3,4}", mode):
        return int(mode, 8) & 0o777
    for clause in mode.split(","):
        read = _CLAUSE.fullmatch(clause)
        if read is None:
            return 0
        who = sum({"u": 0o700, "g": 0o070, "o": 0o007, "a": 0o777}[one] for one in set(read.group(1))) if "a" not in read.group(1) else 0o777
        known = bool(who) or not masked
        who = who or 0o777
        for sign, letters in re.findall(r"([-+=])([rwxXst]*)", read.group(2)):
            named = (0o444 if "r" in letters else 0) | (0o222 if "w" in letters else 0) | (0o111 if "x" in letters or "X" in letters and bits & 0o111 else 0)
            bits = bits & ~(named & who) if sign == "-" else (bits if sign == "+" else bits & ~who) | (named & who if known else 0)
    return bits
