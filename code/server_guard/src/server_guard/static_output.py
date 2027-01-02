"""#417 `output_path`: 정적 웹을 빌드한 파일이 나오는 폴더. 저장소 파일만 읽고 빌드하지 않는다.

find_static_output(root, build_command, service_path) -> {"field": {"status", "value", "candidates", "evidence", "reason"}, "errors": [{"code", "path"}]}

- 값은 서비스 폴더 기준이다. 근거에는 `type`과 `key`도 넣는다.
- 보는 도구는 Vite와 Create React App(`react-scripts`)이다. 다른 정적 웹 도구는 `unsupported_command`로 알리고 짐작하지 않는다.
- Vite: 명령의 `--outDir`, 설정 파일의 `build.outDir` 순서로 본다. 둘 다 프로젝트 루트(설정의 `root`, 없으면 서비스 폴더) 기준이고, 적혀 있지 않으면 `dist`다.
  설정 파일이 여러 개면 Vite와 같은 순서로 하나만 읽는다. 바로 내보낸 객체에 글자로 적은 값만 확정하고, 조건이나 변수로 만든 값은 `dynamic_value`로 둔다.
- Create React App: 스크립트에 적은 `BUILD_PATH`, 없으면 `build`다.
- 빌드 명령 가운데 읽지 못한 것이 있으면(`build_command`를 정하지 못함, 없는 스크립트를 부름, 스크립트에 인자를 더함) 다른 명령에서 찾은 폴더는 후보로만 둔다.
- 설정을 읽지 못하면 `root`를 모르므로 `--outDir`의 값도 후보다(`dynamic_value`).
- 적힌 값은 확정, 도구의 기본 폴더를 짐작한 것은 후보(`default_output_path`)다. `.env`는 열지 않고, 플러그인이 바꾸는 값은 알 수 없다.
- 라이브러리나 서버용 빌드(`build.lib`, `build.ssr`)는 정적 웹이 아니므로 `no_static_build`다.
"""
from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .build_rules import script_name
from .entry_port import mask_noise
from .poc_fields import evidence, field
from .start_command import program_argv, read_package, read_service_text, script_line

Item = dict[str, Any]
_VITE_CONFIGS = tuple(f"vite.config.{suffix}" for suffix in ("js", "mjs", "ts", "cjs", "mts", "cts"))      # Vite가 찾는 순서
_VITE_VALUES = frozenset({"-m", "--mode", "--base", "--target", "--assetsDir", "--assetsInlineLimit", "-l", "--logLevel"})
_VITE_FLAGS = frozenset({"--emptyOutDir", "--sourcemap", "--minify", "--manifest", "--clearScreen"})
_OTHER_TOOLS = frozenset({"astro", "ng", "vue-cli-service", "gatsby", "parcel", "webpack", "webpack-cli", "rollup", "rolldown", "nuxt", "nuxi", "next", "vitepress", "vuepress",
                          "docusaurus", "eleventy", "craco", "react-app-rewired", "gulp", "expo", "storybook", "rsbuild", "remix", "react-router", "vinxi", "esbuild"})
_OWN_OUTPUT = frozenset({"@sveltejs/kit", "@remix-run/dev", "@react-router/dev", "@solidjs/start", "@tanstack/react-start", "laravel-vite-plugin"})   # Vite로 빌드하지만 출력 폴더를 스스로 정한다
_RUNNERS = frozenset({"npm", "yarn", "pnpm", "bun", "npx", "bunx", "turbo", "nx", "lerna", "make", "sh", "bash", "node"})     # 그 안에서 무엇을 빌드하는지 여기서는 모른다
_ALL_SHOWN = frozenset({None, "execution_condition_not_selected", "conflicting_evidence", "no_package_manager_evidence"})    # 빌드 명령이 모두 나와 있는 이유
_MOVES = frozenset({"mv", "rm", "rimraf"})
_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)
_PLAIN_PATH = re.compile(r"(?! )[\w.@+/ -]{1,200}(?<! )")
_LITERAL = re.compile(r"""(["'`])(?P<value>[^"'`\\$\n]*)\1""")
_CONFIG_OBJECT = re.compile(r"(?:\bexport\s+default|\bmodule\.exports\s*=)\s*(?:defineConfig\s*\(\s*)?(?:(?:async\s*)?\([^()]*\)\s*=>\s*\(\s*)?(?=\{)")
_NAME = re.compile(r"(?P<name>[\w$]+)\s*")
_QUOTED_KEY = re.compile(r"([\"'])(?P<name>[\w$]+)\1\s*$")
_METHOD = re.compile(r"(?:async\s+)?[\w$]+\s*\(")


@dataclass(frozen=True)
class _Found:
    """빌드 하나의 결과. `path`가 None이면 `reason`이 모르는 이유다."""
    path: str | None
    proofs: tuple[Item, ...]
    reason: str | None = None                            # 값이 있을 때의 이유는 확정하지 못한 이유다


@dataclass(frozen=True)
class _Setting:
    """설정 객체의 칸 하나."""
    line: int
    start: int                                           # 값이 시작하는 자리
    literal: str | None                                  # 글자로 적은 값이 아니면 None
    written: str                                         # 적힌 그대로의 값


def find_static_output(root: Path, build: Item, service_path: str = ".") -> dict[str, Any]:
    """`root`는 확인하고 푼 서비스 폴더, `build`는 `detect_build`가 낸 `build_command` 칸이다."""
    errors: list[Item] = []
    package, text = read_package(root, errors)
    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    found = [_Found(None, proofs, "dynamic_or_multi_step") if command is None else _from_command(root, command, proofs, package, errors)
             for command, proofs in _commands(build, scripts, text)]
    found = [_inside(item, service_path) for item in found]
    if build["reason"] not in _ALL_SHOWN and any(item.path is not None for item in found):
        found.append(_Found(None, (), "dynamic_or_multi_step"))          # 보이지 않는 빌드가 다른 폴더에 쓸 수 있다
    if not found:                                                        # 도구를 쓰지만 어느 명령으로 빌드하는지 모르면 정적 빌드가 없다고 하지 않는다
        hidden = {"vite", "react-scripts"} & _dependencies(package) and build["evidence"]
        reason = errors[0]["code"] if errors else "dynamic_or_multi_step" if hidden else "no_static_build"
        return {"field": field("unknown", reason=reason), "errors": errors}
    return {"field": _decide(found), "errors": errors}


def _decide(found: list[_Found]) -> Item:
    known: dict[str, list[Item]] = {}
    for item in found:
        if item.path is not None:
            known.setdefault(item.path, []).extend(proof for proof in item.proofs if proof not in known.get(item.path, []))
    unknown = [item for item in found if item.path is None]
    if not known:
        proofs = list({(proof["path"], proof["line_start"], proof["key"]): proof for item in unknown for proof in item.proofs}.values())
        return field("unknown", evidence=proofs, reason=next((item.reason for item in unknown if item.reason != "no_static_build"), "no_static_build"))
    if len(known) == 1 and len(found) == sum(item.reason is None for item in found):
        path, proofs = next(iter(known.items()))
        return field("confirmed", path, proofs)
    reason = "execution_condition_not_selected" if len(known) > 1 or unknown else next(item.reason for item in found if item.reason is not None)
    return field("candidate", candidates=[{"value": path, "evidence": proofs} for path, proofs in known.items()], reason=reason)


def _inside(item: _Found, service_path: str) -> _Found:
    """저장소 밖을 가리키는 값은 내보내지 않는다."""
    if item.path is None or not posixpath.isabs(item.path) and not posixpath.normpath(posixpath.join(service_path, item.path)).startswith(".."):
        return item
    return _Found(None, item.proofs, "outside_root")


# ---- 빌드 명령 ----

def _commands(build: Item, scripts: Item, text: str) -> Iterator[tuple[str | None, tuple[Item, ...]]]:
    """빌드가 실제로 부르는 명령들과 근거. 무엇을 하는지 모르는 명령은 None이다. 빌드 명령을 정하지 못했으면 `scripts.build`를 본다."""
    options = [build] if build["value"] is not None else build["candidates"]
    named = {} if options else {"build": None}
    for option in options:
        argv = program_argv(shlex.split(option["value"]))
        name = script_name(argv)
        if name is None:
            continue
        if argv[-1] == name and script_name(argv[:-1]) != name and isinstance(scripts.get(name), str):     # 끝 낱말을 떼도 이름이 나오면 `-- --outDir build` 같은 인자다
            named[name] = None
        else:                                                                                   # 없는 스크립트를 부르거나, 스크립트에 인자를 더한다
            yield None, tuple({**proof, "type": "build_command", "key": f"scripts.{name}" if proof["path"] == "package.json" else "RUN"} for proof in option["evidence"])
    for name in named:
        command, after = scripts.get(name), scripts.get(f"post{name}")
        if isinstance(command, str) and command.strip():
            whole = f"{command} && {after}" if isinstance(after, str) and after.strip() else command
            yield whole, ({**evidence("package.json", script_line(text, name)), "type": "build_command", "key": f"scripts.{name}"},)
    for option in options:
        if script_name(program_argv(shlex.split(option["value"]))) is None:                     # `RUN npx vite build`
            yield option["value"], tuple({**proof, "type": "build_command", "key": "RUN"} for proof in option["evidence"])


def _segments(command: str) -> list[list[str]] | None:
    """`&&`나 `;`로 이은 명령들. 다른 연산자·변수·치환이 있으면 None이다."""
    if re.search(r"[$`\n\r\\#]", command):
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    parts: list[list[str]] = [[]]
    try:
        for token in lexer:
            if token in ("&&", ";"):
                parts.append([])
            elif re.fullmatch(r"[();<>|&]+", token):
                return None
            else:
                parts[-1].append(token)
    except ValueError:
        return None
    return [part for part in parts if part]


def _program(argv: list[str]) -> tuple[dict[str, str], list[str]]:
    """맨 앞의 `이름=값`과 그것을 대신하는 `cross-env`, `npx`를 벗긴 명령."""
    values: dict[str, str] = {}
    rest = list(argv)
    while rest and (rest[0] in ("cross-env", "npx") or _ASSIGNMENT.fullmatch(rest[0])):
        if match := _ASSIGNMENT.fullmatch(rest[0]):
            values[match[1]] = match[2]
        rest.pop(0)
    return values, rest


def _from_command(root: Path, command: str, proofs: tuple[Item, ...], package: Item, errors: list[Item]) -> _Found:
    unresolved = _Found(None, proofs, "dynamic_or_multi_step")
    segments = _segments(command)
    if segments is None:
        return unresolved
    programs = [_program(segment) for segment in segments]
    builds = [(number, values, argv) for number, (values, argv) in enumerate(programs) if argv and argv[0] in ("vite", "react-scripts")]
    if not builds:
        names = {posixpath.basename(word) for _, argv in programs for word in argv}
        if names & _OTHER_TOOLS:
            return _Found(None, proofs, "unsupported_command")
        hidden = names & {"vite", "react-scripts"} or any(argv and argv[0] in _RUNNERS for _, argv in programs)
        return unresolved if hidden else _Found(None, (), "no_static_build")
    number, values, argv = builds[0]
    moved = any(rest and rest[0] in _MOVES for _, rest in programs[number + 1:])
    if len(builds) > 1 or moved or any(rest[:1] in (["cd"], ["pushd"]) for _, rest in programs[:number]) or argv[1:2] != ["build"]:
        return unresolved
    if argv[0] == "react-scripts":
        written = values.get("BUILD_PATH")
        return _placed("", written, proofs) if written else _Found("build", proofs, "default_output_path")
    if _OWN_OUTPUT & _dependencies(package):
        return _Found(None, proofs, "unsupported_command")
    options = _vite_options(argv[2:])
    return unresolved if options is None else _vite(root, options.get("--outDir"), proofs, errors)


def _dependencies(package: Item) -> set[str]:
    return {name for key in ("dependencies", "devDependencies") if isinstance(package.get(key), dict) for name in package[key]}


def _vite_options(args: list[str]) -> dict[str, str] | None:
    """`vite build` 뒤의 옵션. 다른 루트나 설정 파일을 고르거나 모르는 옵션이 있으면 None이다."""
    found: dict[str, str] = {}
    rest = list(args)
    while rest:
        name, equals, value = rest.pop(0).partition("=")
        if name in _VITE_FLAGS:
            continue
        if name != "--outDir" and name not in _VITE_VALUES or not equals and not rest:
            return None
        found[name] = value if equals else rest.pop(0)
    return found


def _placed(base: str, written: str, proofs: tuple[Item, ...], reason: str | None = None) -> _Found:
    """적힌 폴더를 서비스 폴더 기준으로 바꾼다."""
    if _PLAIN_PATH.fullmatch(written) is None:
        return _Found(None, proofs, "dynamic_value")
    return _Found(posixpath.normpath(posixpath.join(base, written)), proofs, reason)


# ---- Vite 설정 ----

def _vite(root: Path, option: str | None, proofs: tuple[Item, ...], errors: list[Item]) -> _Found:
    name = next((name for name in _VITE_CONFIGS if (root / name).exists() or (root / name).is_symlink()), None)
    if name is None:
        return _Found("dist", proofs, "default_output_path") if option is None else _placed("", option, proofs)
    text, problem = read_service_text(root, name)
    if text is None:
        errors.append({"code": problem or "unreadable", "path": name})
        return _Found(None, proofs, problem or "unreadable")
    code = mask_noise(text)

    def proof(setting: _Setting, key: str) -> Item:
        return {**evidence(name, setting.line), "type": "build_setting", "key": key}

    whole = _CONFIG_OBJECT.search(code)
    settings = _settings(text, code, whole.end()) if whole else None
    base, used = "", ()
    if settings is None or "root" not in settings:
        if settings is None and re.search(r"\broot\s*[:,}]", code):
            return _Found(None, proofs, "dynamic_value")
    else:
        used = (proof(settings["root"], "root"),)
        if settings["root"].literal is None or _PLAIN_PATH.fullmatch(settings["root"].literal) is None:
            return _Found(None, used, "dynamic_value")
        base = settings["root"].literal
    section = settings.get("build") if settings else None
    inner = _settings(text, code, section.start) if section and code[section.start] == "{" else None
    for key in ("lib", "ssr"):
        if inner and key in inner and inner[key].written != "false":
            return _Found(None, (proof(inner[key], f"build.{key}"),), "no_static_build")
    if option is not None:                                               # 명령의 값이 설정보다 먼저다
        return _placed(base, option, (*proofs, *used), "dynamic_value" if settings is None else None)
    if inner and "outDir" in inner:
        written = inner["outDir"]
        own = (proof(written, "build.outDir"), *used)
        return _Found(None, own, "dynamic_value") if written.literal is None else _placed(base, written.literal, own)
    if re.search(r"\boutDir\b", code) or section is not None and inner is None:
        return _Found(None, proofs, "dynamic_value")                     # 어딘가에서 정하지만 어느 값이 쓰이는지 모른다
    return _placed(base, "dist", (*proofs, *used), "default_output_path")


def _settings(text: str, code: str, opened: int) -> dict[str, _Setting] | None:
    """`opened`의 `{`로 시작하는 객체의 칸들. 펼침(`...`)처럼 읽지 못한 칸이 있거나 객체 뒤에 식이 이어지면 None이다. `code`는 주석과 문자열을 지운 글이다."""
    members, closed = _members(code, opened)
    if closed is None or re.match(r"\s*[?|&.\[(]", code[closed + 1:]):
        return None
    found: dict[str, _Setting] = {}
    for start, end in members:
        begin = next((at for at in range(start, end) if not code[at].isspace()), None)
        if begin is None or _METHOD.match(code, begin, end):                 # 마지막 쉼표 뒤나 주석뿐인 자리, 메서드
            continue
        colon = code.find(":", begin, end)
        name = _QUOTED_KEY.search(text[start:begin]) if colon == begin else _NAME.fullmatch(code, begin, end if colon < 0 else colon)
        if name is None:
            return None
        place = colon + 1 if colon >= 0 else begin                           # `outDir,`처럼 줄여 적은 칸은 값을 모른다
        place += len(text[place:end]) - len(text[place:end].lstrip())
        literal = _LITERAL.match(text, place, end) if colon >= 0 else None
        whole = literal is not None and not code[literal.end():end].strip()
        found[name["name"]] = _Setting(text.count("\n", 0, begin) + 1, place, literal["value"] if whole else None, text[place:end].strip())
    return found


def _members(code: str, opened: int) -> tuple[list[tuple[int, int]], int | None]:
    """객체 안에서 맨 바깥의 쉼표로 나눈 자리들과 닫는 자리. 닫히지 않으면 None이다."""
    depth, start, out = 0, opened + 1, []
    for at in range(opened, len(code)):
        if code[at] in "([{":
            depth += 1
        elif code[at] in ")]}":
            depth -= 1
            if depth == 0:
                return [*out, (start, at)], at
        elif code[at] == "," and depth == 1:
            out.append((start, at))
            start = at + 1
    return out, None
