"""#417 `start_script`: 시작 명령이 직접 실행하는 스크립트에 실행 권한이 있는지. 저장소 파일만 읽고 실행하지 않는다.

may_be_refused(root, text, script, in_image=…) -> bool      권한이 없어 시작하지 못할 수 있으면 참

- `sh run.sh`처럼 셸이 읽어서 도는 파일은 권한이 필요 없다.
- 이미지에서는 그 자리에 마지막으로 넣은 `COPY`·`ADD`의 `--chmod`(없으면 저장소 파일의 권한)를 쓰고, 뒤의 `RUN chmod`가 바꾼다.
- 누구나 실행할 수 있게 주는 것만 센다(`+x`, `a+x`, `755`). `u+x`나 `744`는 다른 사용자로 켜면 거부될 수 있다.
- `chmod`는 늘 도는 것이 분명한 줄만 본다. `if`나 `||`가 섞인 줄, 변수로 적은 경로, `find … -exec chmod`는 세지 않는다. 모르면 참이다.
"""
from __future__ import annotations

import fnmatch
import posixpath
import re
import shlex
from collections.abc import Iterator
from pathlib import Path

from .start_command import dockerfile_exec_form
# `start_scripts`가 컨테이너의 경로를 저장소의 파일에 잇는 방법을 그대로 쓴다. 그 파일의 구조가 바뀌면 이 import와 `_places`만 고친다
from .start_scripts import _final_instructions, _ImageFiles, _read_dockerfile, _start_words

_MOST_INSTRUCTIONS = 200                                             # 명령마다 앞부분을 다시 읽으므로, 더 길면 모르는 것으로 둔다
_MAY_NOT_RUN = re.compile(r"\|\||(?:^|[\s;])(?:if|for|while|until|case)\s")
_FLAG = re.compile(r"--chmod=(\S+)")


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
    granted = False
    for number, (name, args, _, _) in enumerate(instructions):
        if name in ("COPY", "ADD"):
            files = _ImageFiles(root, [item for item in instructions[:number] if item[0] not in ("COPY", "ADD", "RUN")] + [instructions[number]])
            if files._last_at(place)[0] == script:
                flag = _FLAG.search(args)
                granted = _for_everyone(flag.group(1)) if flag else own
        elif name == "RUN" and "chmod" in args:
            workdir = _ImageFiles(root, [item for item in instructions[:number] if item[0] not in ("COPY", "ADD", "RUN")]).workdir
            for mode in _chmod(args, workdir, place):
                granted = _for_everyone(mode)
    return granted


def _chmod(args: str, folder: str, place: str) -> Iterator[str]:
    """`RUN` 한 줄이 `place`의 권한을 바꾸는 값들."""
    words = dockerfile_exec_form(args)
    if words is None and _MAY_NOT_RUN.search(args):
        return
    for part in [words] if words is not None else map(_words, re.split(r"&&|[;\n]", args)):
        if part[:1] == ["cd"] and len(part) == 2:
            folder = posixpath.join(folder, part[1])
        if not part or part[0].rsplit("/", 1)[-1] != "chmod":
            continue
        options = [word for word in part[1:] if re.fullmatch(r"-[Rcfv]+|--(?:recursive|changes|silent|quiet|verbose)", word)]
        mode, *targets = [word for word in part[1:] if word not in options] or [""]
        deep = any("R" in option or option == "--recursive" for option in options)
        for target in (posixpath.normpath(posixpath.join(folder, target)) for target in targets):
            if (deep and (place == target or place.startswith(target.rstrip("/") + "/"))
                    or posixpath.dirname(target) == posixpath.dirname(place) and fnmatch.fnmatchcase(posixpath.basename(place), posixpath.basename(target))):
                yield mode


def _words(part: str) -> list[str]:
    try:
        return shlex.split(part)
    except ValueError:
        return []


def _for_everyone(mode: str) -> bool:
    if re.fullmatch(r"[0-7]{3,4}", mode):
        return int(mode, 8) & 0o111 == 0o111
    return re.fullmatch(r"(?:a|ugo)?[+=][rwX]*x[rwxX]*", mode) is not None
