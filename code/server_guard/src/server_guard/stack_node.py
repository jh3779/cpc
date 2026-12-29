"""① 판정의 Node.js 부분: 의존성, 가져오기, 선언한 버전, 서버를 띄우는 코드. 확정할지는 필드 모듈이 정한다."""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .analyzer_rules import NODE_WEB_ENTRY_CODE
from .poc_fields import evidence
from .stack_base import Found, Proof, _Files, _Language, _Way, _add, _json_line, _pinned, _table
from .stack_js import _JS_NAME, _js_chain, _js_code, _js_imports, _js_in_template, _js_pairs, _js_reached
from .stack_js_web import _NODE_FRAMEWORKS, _js_fake, _js_is_web, _js_maybe_web, _js_read, _js_rewired, _js_web
from .start_command import dockerfile_readings, program_argv

_OUT_DIR = re.compile(r'^(?:(?!//|/\*).)*?"outDir"\s*:\s*"(?:\./)?([A-Za-z0-9_.-]+)/?"', re.M)
_PRELOAD = re.compile(r"(?:^|[\s\"'=])(?:-r|--require|--import|--loader|--experimental-loader|--env-file|--env-file-if-exists)(?=$|[\s=])")
_ENV_PAIR = re.compile(r"""([^\s"'=]+)=((?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s"'\\])*)""", re.S)


def _node_dependencies(files: _Files, section: str) -> Found:
    package, text = files.json("package.json"), files.text("package.json") or ""
    return {_NODE_FRAMEWORKS[name]: [evidence("package.json", _json_line(text, [section, name]))]
            for name in _table(package, section) if name in _NODE_FRAMEWORKS}


def _node_serve_line(files: _Files, path: str) -> tuple[int | None, bool]:
    """(`.listen(`·`createServer(`를 부르는 줄, 확실한지). 부르는 객체가 웹 프레임워크나 `http`에서 와야 한다.

    `server.setTimeout(1).listen(1)`처럼 그런 객체에서 시작했지만 값을 확인하지 못한 줄은 후보의 근거로 돌려준다.
    `if (0)`·`a || b()`·`throw` 뒤처럼 실행 흐름을 계산해야 아는 것은 보지 않는다. 그런 자리의 줄도 실행된다고 본다."""
    text, code, web, maybe = _js_web(files, path)
    unsure, fake = None, _js_fake(files, path, text, code)
    base, opening = Path(path).parent.as_posix(), {close: start for start, close in _js_pairs(code).items()}
    for match in NODE_WEB_ENTRY_CODE.finditer(code):
        start = match.start()
        while start > 0 and code[start - 1] not in ";{}=" and not (code[start - 1] == "\n" and not re.match(r"\s*\.", code[start:match.end()])):
            start = opening[start - 1] if code[start - 1] in ")]" and start - 1 in opening else start - 1
        head = re.match(rf">?\s*(?:(?:await|return|void|new)\s+)*({_JS_NAME})", code[start:match.end()])
        if head is None:
            continue
        after = start + head.end()
        own = head.group(1) == "createServer" or any(at in (match.start(), match.start() + 1) for at, *_ in _js_chain(code, after)[0])
        if not own:                                              # `app && worker.listen()`은 다른 객체다
            continue
        line = text.count("\n", 0, match.start()) + 1
        if _js_is_web(files, base, text, code, head.group(1), after, web, before=match.start()) and _js_reached(code, match.start(), fake) and not _js_in_template(code, match.start()):
            return line, _js_read(files, path)[2] is None and not _js_rewired(code, web)      # 부르지 않는 함수 안의 줄은 아래에서 후보로 남는다
        if unsure is None and _js_maybe_web(files, base, text, code, head.group(1), after, maybe):
            unsure = line
    return unsure, False


def _node_options(instructions: list[tuple[str, str, int, int]]) -> str:
    """Dockerfile 마지막 단계에 적용되는 `NODE_OPTIONS`. `FROM <앞 단계>`면 그 값을 물려받고, 다시 적으면 나중 것이다."""
    stages: dict[str, str] = {}
    name, value = "", ""
    for instruction, args, _, _ in instructions:
        if instruction == "FROM":
            tokens = [token.lower() for token in args.split() if not token.startswith("--")]
            value = stages.get(tokens[0], "") if tokens else ""
            name = tokens[2] if len(tokens) >= 3 and tokens[1] == "as" else ""
        elif instruction == "ENV":
            first, *rest = args.split(None, 1) or [""]
            pairs = _ENV_PAIR.findall(args) if "=" in first else [(first, "".join(rest))]      # `ENV 이름 값`은 줄 끝까지가 값이다
            value = next((re.sub(r"[\"'\\]", "", given) for key, given in reversed(pairs) if key == "NODE_OPTIONS"), value)
        stages[name] = value
    return value


def _preloads(files: _Files, way: _Way) -> bool:
    """Node가 시작 파일보다 먼저 읽는 파일이 있을 수 있는지(`node -r ./x.js`, `--env-file`, `ENV NODE_OPTIONS=--require=./x.js`)."""
    words = program_argv(way.argv)[1:]
    script = next((n for n, word in enumerate(words) if not word.startswith("-") and (n == 0 or not words[n - 1].startswith("-") or "=" in words[n - 1])),
                  len(words))
    from_docker = any(item["path"] == "Dockerfile" for item in way.proof)
    docker = [_node_options(instructions) for instructions in dockerfile_readings(files.text("Dockerfile") or "")] if from_docker else []
    return any("$" in value for value in docker) or any(_PRELOAD.search(item) for item in [*words[:script], *docker])


def _compiled_source(files: _Files, argv: list[str]) -> Proof:
    """`node dist/index.js`를 만든 TypeScript 원본으로 보이는 파일의 서버 코드 줄. 빌드가 어느 설정과 원본을 썼는지는 파일만으로
    확정할 수 없어, 에이전트가 볼 자리로만 쓴다."""
    program, config = program_argv(argv), files.text("tsconfig.json") or ""
    folder = _OUT_DIR.search(config)
    if folder is None or len(program) < 2 or program[0].rsplit("/", 1)[-1] not in ("node", "nodejs"):
        return []
    match = re.search(rf"(?:^|/){re.escape(folder.group(1))}/(.+)$", program[1])
    if match is None or ".." in match.group(1):
        return []
    stem = re.sub(r"\.js$", "", match.group(1))
    found = [path for path in dict.fromkeys((f"src/{stem}.ts", f"{stem}.ts")) if files.first(path)]
    line = _node_serve_line(files, found[0])[0] if len(found) == 1 else None
    return [evidence("tsconfig.json", config.count("\n", 0, folder.start(1)) + 1), evidence(found[0], line)] if line else []


def _node_frameworks(files: _Files) -> tuple[Found, Found]:
    return _node_dependencies(files, "dependencies"), _node_dependencies(files, "devDependencies")


def _node_imported(files: _Files, entries: list[str]) -> tuple[Found, Found]:
    found: Found = {}
    unsure: Found = {}
    for path in entries:
        for target, modules in zip((found, unsure), _js_imports(files.text(path) or "")):
            for module, line in modules:
                if module in _NODE_FRAMEWORKS:
                    _add(target, _NODE_FRAMEWORKS[module], evidence(path, line))
    return found, unsure


def _node_serves(files: _Files, path: str) -> tuple[dict[str, Any] | None, bool]:
    line, known = _node_serve_line(files, path)
    return evidence(path, line) if line else None, known


def _node_guessed(files: _Files, path: str) -> dict[str, Any] | None:
    text = files.text(path) or ""
    match = NODE_WEB_ENTRY_CODE.search(_js_code(text)[1])
    return evidence(path, text.count("\n", 0, match.start()) + 1) if match else None


def _node_versions(files: _Files) -> list[tuple[Any, str, int]]:
    out = _pinned(files, ".nvmrc") + _pinned(files, ".node-version")
    engines = _table(files.json("package.json"), "engines").get("node")
    return [*out, (engines, "package.json", _json_line(files.text("package.json") or "", ["engines", "node"]))]


def _node_dialects(files: _Files, sources: Mapping[str, str], proof: Proof) -> tuple[Found, str | None]:
    """TypeScript의 흔적이 있으면 javascript·typescript 가운데 무엇인지 확정하지 않는다."""
    typed = next((path for suffix, path in sources.items() if suffix in (".ts", ".tsx", ".mts", ".cts")), None)
    package = files.json("package.json")
    section = next((s for s in ("dependencies", "devDependencies") if "typescript" in _table(package, s)), None)
    hint = files.first("tsconfig.json")
    if not (hint or typed or section):
        return {"javascript": proof}, None
    line = (evidence(hint or typed or "", 1) if hint or typed
            else evidence("package.json", _json_line(files.text("package.json") or "", [section or "", "typescript"])))
    return {"javascript": proof, "typescript": [line]}, "tsconfig_present" if hint else "typescript_present"


NODE = _Language(
    name="node",
    manifests=frozenset({"package.json"}),
    suffixes=frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts"}),
    programs=frozenset({"node", "nodejs", "npm", "npx", "yarn", "pnpm", "nodemon", "ts-node", "tsx", "next", "nest", "vite", "pm2", "pm2-runtime"}),
    images=frozenset({"node"}),
    dependencies=_node_frameworks, imports=_node_imported, serves=_node_serves, guessed=_node_guessed, versions=_node_versions,
    conditions=frozenset({"package_script"}),
    runners=(["npx"],),
    server_commands={("next", "start"): "next"},
    dialects=_node_dialects, preloads=_preloads, compiled_source=_compiled_source)
