"""① 판정이 쓰는 JavaScript·TypeScript의 웹 객체 찾기: 어느 이름이 웹 프레임워크나 `http`에서 왔는지, 다른 파일로 내보낸 값은 무엇인지."""
from __future__ import annotations

import os
import re
from collections import deque
from pathlib import Path

from .stack_base import _Files, _held, _table
from .stack_js import (_JS_BEFORE_STEP, _JS_COMMENT, _JS_NAME, _JS_NUMBER_DOT, _JS_QUOTED, _JS_STORES, _js_around, _js_back, _js_before,
                       _js_block, _js_catches, _js_chain, _js_classes, _js_code, _js_control, _js_declaration_commas, _js_functions,
                       _js_keyword, _js_pairs, _js_parameters, _js_stepped, _js_unpacked)
from .start_command import read_service_text

MAX_THEN_FILES = 50                                              # `then`을 직접 정의했는지 살피는 파일 수
_NODE_FRAMEWORKS = {"express": "express", "fastify": "fastify", "koa": "koa", "hono": "hono", "@nestjs/core": "nestjs",
                    "@hapi/hapi": "hapi", "next": "next"}
_HTTP_MODULES = frozenset({"http", "https", "http2", "node:http", "node:https", "node:http2"})
_JS_GLOBALS = ("globalThis", "global", "window", "self")
_JS_GLOBAL = re.compile(rf"(?<![\w$])(?<!(?<!\.\.)\.)(?:{'|'.join(_JS_GLOBALS)})(?![\w$])")
_JS_BINDING = re.compile(rf"""\b(?:const|let|var)\s+({_JS_NAME}|\{{[^{{}}]*\}})\s*=\s*require\s*\(\s*["']([^"'\n]+)["']|"""
                         rf"""\bimport\s+([^"';]+?)\s+from\s*["']([^"'\n]+)["']""")
_JS_ASSIGNMENT = re.compile(rf"(?:\b(?:const|let|var)\s+)?(?<![\w$.])({_JS_NAME})\s*=\s*(?:await\s+)?(?:new\s+)?({_JS_NAME})\b")
# 이름을 따라갈 수 없는 값을 담는 자리: `이름 = {…}`(문자열·숫자·괄호도), `const 이름: 형식 =`, `for (const 이름 of …)`, `const { 이름 } = …`
_JS_OTHER_VALUE = re.compile(rf"(?<![\w$.])({_JS_NAME})\s*=(?![=>])(?!\s*(?:[^\W\d]|\$))|\b(?:const|let|var)\s+({_JS_NAME})\s*(?::[^=;]*=|(?:of|in)\b)")
# `then`·`finally`를 직접 정의한 것: `then(f) {`, `then: f`, `x.then = f`, `{ then }`, `"then"`(원문에서 찾는다)
_JS_OWN_THEN = re.compile(r"(?<![\w$.])(?:then|finally)\s*[(:=]|\.\s*(?:then|finally)\s*=(?![=>])|[{,]\s*(?:then|finally)\s*[,}]")
_JS_QUOTED_THEN = re.compile(r"""(["'`])(?:then|finally)\1""")
_JS_LITERAL = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/""", re.S)
# 다른 파일을 가져오는 자리. `require`를 부르지 않고 넘기는 것도 무엇을 가져올지 알 수 없어 함께 본다
_JS_LOAD = re.compile(r"""(?<![\w$.])(?:(?:require|import)\s*\(|(?:from|import)(?=\s*["'`])|require\b(?!\s*\.))\s*|(?<=\.)require\s*\(\s*""")
_JS_FIXED = re.compile(r"""(["'`])([^"'`\n$\\]+)\1\s*""")
_NODE_BUILTINS = frozenset("""assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http
    http2 https inspector module net os path perf_hooks process punycode querystring readline repl stream string_decoder timers tls trace_events tty url util
    v8 vm wasi worker_threads zlib""".split())
_JS_REQUIRED = re.compile(r"""\s*\(\s*["']([^"'\n]+)["']\s*\)""")
_JS_INDEX = r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]"                       # `[key]`, `[keys[0]]`
_JS_FROM_REQUIRE = re.compile(r"\s*=\s*require\s*\(")
_JS_TYPED = (".ts", ".tsx", ".mts", ".cts")
_JS_FUNCTION = re.compile(rf"\bfunction\s+({_JS_NAME})\s*\([^()]*\)[^{{}};]*\{{|\b({_JS_NAME})\s*=\s*(?:async\s*)?\([^()]*\)[^{{}};=]*=>\s*\{{")
_JS_EXPORT_DEFAULT = re.compile(rf"(?:\bmodule\.exports\s*=|\bexport\s+default\b)\s*(?:new\s+)?({_JS_NAME})")
_JS_EXPORT_NAME = re.compile(rf"\bexports\.({_JS_NAME})\s*=\s*(?:new\s+)?({_JS_NAME})")
_JS_EXPORT_WHOLE = re.compile(r"(?<![\w$.])module\.exports\s*=(?![=>])")
_JS_EXPORT_KEY = re.compile(rf"(?<![\w$.])(module\.)?exports\.({_JS_NAME})\s*=(?![=>])\s*(?P<empty>(?:exports\.{_JS_NAME}\s*=\s*)*(?:void\s+0|undefined)\b)?")
_JS_EXPORTS = re.compile(r"(?<![\w$.])(module\s*\.\s*)?exports(?![\w$])")
_JS_EXPORT_LIST = re.compile(r"\bexport\s*\{([^{}]*)\}(?!\s*from\b)|\bmodule\.exports\s*=\s*\{([^{}]*)\}")
_JS_EXPORT_DECLARATION = re.compile(rf"\bexport\s+(?:async\s+)?(?:const|let|var|function)\s+({_JS_NAME})")
# 웹 객체에서 꺼내도 웹 객체인 것. 그 밖의 속성·메서드(`app.worker`, `app.get("worker")`)는 무엇이 들었는지 모른다
_JS_WEB_MEMBERS = frozenset({"createServer", "createSecureServer", "Server", "default", "NestFactory", "Router"})
_JS_WEB_CALLS = _JS_WEB_MEMBERS | {"server", "create", "use", "enable", "disable", "engine", "all", "route", "register", "addHook", "withTypeProvider",
                                   "basePath", "onError", "notFound", "listen", "on", "once"}
_JS_ROUTES = frozenset({"set", "get", "post", "put", "patch", "delete", "options", "head"})      # 인자가 하나면 저장한 값을 꺼낼 수 있다
_JS_ENDS = (".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx", ".mts", ".cts")


def _js_bound(names: str) -> list[tuple[str, str]]:
    """(내보낸 이름, 이 파일에서 쓰는 이름). 통째로 받으면 `default`, `* as 이름`이면 `*`."""
    inside = re.search(r"\{([^{}]*)\}", names)
    out = []
    for part in inside.group(1).split(",") if inside else []:
        match = re.fullmatch(rf"\s*({_JS_NAME})\s*(?:(?::|\bas\b)\s*({_JS_NAME})\s*)?(?:=.*)?", part, re.S)
        if match:                                                # `app: x ? a : b` 같은 식은 무엇인지 모른다
            out.append((match.group(1), match.group(2) or match.group(1)))
    for part in re.sub(r"\{[^{}]*\}", "", names).split(","):
        words = part.split()
        if words:
            out.append(("*" if words[0] == "*" else "default", words[-1]))
    return out


def _js_module_web(files: _Files, base: str, module: str) -> set[str] | None:
    """모듈이 내보내는 웹 객체의 이름. 웹 프레임워크·`http`면 None(모두)."""
    if module in _NODE_FRAMEWORKS or module in _HTTP_MODULES:
        return None
    stem = os.path.normpath(os.path.join(base, module))
    if not module.startswith(".") or stem.startswith(".."):
        return set()
    path = files.first(stem, stem + ".js", stem + ".ts", stem + "/index.js", stem + "/index.ts")
    return files.follow(Path(path).as_posix(), _js_web_names) if path else set()


def _js_maybe_web(files: _Files, base: str, text: str, code: str, name: str, start: int, maybe: set[str]) -> bool:
    """맨 앞의 이름이 웹 객체이거나 웹 객체를 내보내는 모듈에서 온 것인지. 뒤에 이어진 값은 확인하지 않으므로 후보의 근거로만 쓴다."""
    steps = _js_chain(code, start)[0]
    if name == "require":
        match = _JS_REQUIRED.match(text, start)
        theirs = _js_module_web(files, base, match.group(1)) if match else set()
        return theirs is None or "default" in theirs or bool(steps) and steps[0][1] in theirs
    return name in maybe or bool(steps) and f"{name}.{steps[0][1]}" in maybe


def _js_read(files: _Files, path: str) -> tuple[str, str, int | None]:
    return _js_code(files.text(path) or "", path.endswith(_JS_TYPED))


def _js_own_then(files: _Files, path: str) -> bool:
    """이 파일이나 여기서 이어지는 저장소 안의 파일이 `then`·`finally`를 직접 정의하는지. 그러면 `x.then(f)`가 `f`를 부르는지 알 수 없다.

    다 살피지 못해도 True다. 외부 패키지가 돌려준 객체는 Promise의 약속(받은 함수를 부른다)을 지킨다고 본다."""
    waiting, seen, package = deque([path]), {path}, files.json("package.json")
    packages = {name for table in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies") for name, wanted in _table(package, table).items()
                if isinstance(wanted, str) and not re.match(r"(?:file|link|portal|workspace):|[./~]", wanted)}
    while waiting:
        current = waiting.popleft()
        text, problem = read_service_text(files.root, current)   # 서버 판정에 쓰는 파일이 아니라서 못 읽어도 오류로 적지 않는다
        if problem or text is None or len(seen) > MAX_THEN_FILES:
            return True
        text, code, doubt = _js_code(text, current.endswith(_JS_TYPED))
        if doubt is not None:
            return True
        if _JS_OWN_THEN.search(code) or _JS_QUOTED_THEN.search(_JS_LITERAL.sub(lambda match: match.group(1) or " ", text)):
            return True
        for match in _JS_LOAD.finditer(text):
            if code[match.start()].isspace():
                continue
            module = _JS_FIXED.match(text, match.end())
            found = _js_local(files, current, module.group(2), packages) if module else None
            if found is None:
                return True
            if found and found not in seen:
                seen.add(found)
                waiting.append(found)
    return False


def _js_local(files: _Files, current: str, module: str, packages: set[str]) -> str | None:
    """가져온 모듈이 저장소 안의 파일이면 그 경로, 밖에서 온 것이면 빈 문자열. 별칭(`#x`·`@/x`)처럼 어디인지 알 수 없으면 None."""
    if not module.startswith((".", "/")):
        name = "/".join(module.split("/")[:2 if module.startswith("@") else 1])
        return "" if module.startswith("node:") or name in _NODE_BUILTINS or name in packages else None
    stem = os.path.normpath(os.path.join(Path(current).parent.as_posix(), module))
    if module.startswith("/") or stem.startswith(".."):
        return None
    if stem.endswith(".json"):
        return ""
    found = files.first(stem, *(stem + end for end in _JS_ENDS), *(f"{stem}/index{end}" for end in _JS_ENDS),
                        *(re.sub(r"js$", "ts", stem) for _ in range(stem.endswith("js"))))
    return Path(found).as_posix() if found else None


def _js_fake(files: _Files, path: str, text: str, code: str) -> frozenset[str]:
    """받은 함수를 부른다고 볼 수 없는 이름들. 이 파일이나 저장소가 다시 정했을 수 있는 `then`과 타이머다."""
    fake = {name for name in ("setTimeout", "setImmediate", "queueMicrotask", "process")
            if re.search(rf"(?<![\w$.]){name}\b", code) and _js_changed(text, code, name)}
    if re.search(r"\.\s*(?:then|finally)\b", code) and _js_own_then(files, path):
        fake.add("then")
    return frozenset(fake)


def _js_changed(text: str, code: str, name: str) -> bool:
    """이 파일이 타이머 `name`을 바꿨을 수 있는지. 확실히 아닐 때만 False다."""
    # 부르는 것 말고 다르게 쓴 곳이 있으면 이 파일이 다시 정한 이름일 수 있다(`node:timers/promises`의 `setImmediate`는 받은 함수를 부르지 않는다)
    changed = r"|\bprocess\s*\.\s*nextTick\s*=(?!=)" if name == "process" else ""
    if re.search(rf"(?<![\w$.]){name}\b(?!\s*[(.<])|\bfunction\s+{name}\b{changed}", code):
        return True
    if "\\u" in code:                                          # `set\u0049mmediate`처럼 적으면 이름을 글자로 찾을 수 없다
        return True
    return any(not _js_global_kept(text, code, match, name) for match in _JS_GLOBAL.finditer(code))


def _js_global_kept(text: str, code: str, match: re.Match[str], name: str) -> bool:
    """전역 객체를 쓴 이 자리가 타이머 `name`을 바꿀 수 없는 모양인지.

    다른 이름에 담기·함수에 넘기기(`Object`도 이 파일이 다시 정했을 수 있다)·계산한 속성처럼 따라가야 알 수 있는 쓰임은 따라가지 않고 False다."""
    before = _js_before(code, match.start(), 40).rstrip()
    after = code[match.end():match.end() + 200]
    if re.search(r"(?<![\w$.])typeof$", before) or (before.endswith(("{", ",")) and re.match(r"\s*:", after)):
        return True                                             # `typeof window`, 객체의 키 `{ window: 60 }`
    member = re.match(rf"\s*\??\.\s*({_JS_NAME})", after)
    if member:
        if member.group(1) in (name, *_JS_GLOBALS) or member.group(1).startswith("__"):
            return re.compile(r"\s*\(").match(after, member.end()) is not None and member.group(1) == name
        return True
    if not re.match(r"\s*\[", after):
        return False
    start = code.index("[", match.end()) + 1
    key = _JS_FIXED.match(text, re.compile(r"\s*").match(text, start).end())
    return (key is not None and key.group(2) not in (name, *_JS_GLOBALS) and "\\" not in key.group(2)
            and re.compile(r"\s*\]").match(text, key.end()) is not None)


def _js_is_web(files: _Files, base: str, text: str, code: str, name: str, start: int, web: set[str], before: int | None = None) -> bool:
    """`name`과 그 뒤 `start`부터 이어지는 `.set(…)`의 값이 웹 객체인지. `before`를 주면 그 자리 앞까지만 본다."""
    steps = [step for step in _js_chain(code, start)[0] if before is None or step[0] < before]
    if any(first <= start <= last for first, last in _js_parameters(code).get(name, ())):
        return False                                             # 바깥의 같은 이름이 아니라 함수가 받은 값이다
    if name == "require":
        match = _JS_REQUIRED.match(text, start)
        theirs = _js_module_web(files, base, match.group(1)) if match else set()
        if theirs is not None and steps and steps[0][1] in theirs:       # 모듈이 그 이름으로 내보낸 웹 객체
            steps = steps[1:]
        elif theirs is not None and "default" not in theirs:
            return False
    elif steps and f"{name}.{steps[0][1]}" in web:               # `import * as h`의 `h.app`
        steps = steps[1:]
    elif name not in web:
        return False
    return all(member in _JS_WEB_MEMBERS or called is not None and (member in _JS_WEB_CALLS or member in _JS_ROUTES and _js_several(text, code, *called))
               for _, member, called in steps)


def _js_parts(code: str, start: int, end: int) -> list[tuple[int, int]]:
    """`start`~`end`를 가장 바깥의 쉼표로 나눈 (처음, 끝)들. 안쪽 괄호의 쉼표에서는 나누지 않는다."""
    pairs, cuts, index = _js_pairs(code), [start], start
    while index < end:
        if code[index] == ",":
            cuts.append(index + 1)
        index = pairs.get(index, index) + 1
    return [(first, last - 1) for first, last in zip(cuts, [*cuts[1:], end + 1])]


def _js_several(text: str, code: str, start: int, end: int) -> bool:
    """괄호 안 `start`~`end`에 인자가 둘 이상 있는지. 안쪽 괄호와 끝의 쉼표, 주석은 세지 않고, `...목록`이 있으면 모른다."""
    parts = [(code[first:last], _JS_COMMENT.sub("", text[first:last])) for first, last in _js_parts(code, start, end)]
    return sum(bool(shown.strip() or raw.strip()) for shown, raw in parts) > 1 and not any(shown.lstrip().startswith("...") for shown, _ in parts)


def _js_whole(code: str, start: int) -> bool:
    """이름 바로 뒤 `start`에서 식이 끝나는지. `app ? worker : app`처럼 이어지면(다음 줄이어도) 값이 무엇인지 모른다."""
    return _js_ends(code, _js_chain(code, start)[1])


def _js_ends(code: str, end: int) -> bool:
    """`end`에서 식이 끝나는지."""
    after = end + len(re.compile(r"\s*").match(code, end).group())      # type: ignore[union-attr]
    following = code[after:after + 1]
    return (following in ("", ";", "}") or following == "," and after in _js_declaration_commas(code)
            or "\n" in code[end:after] and re.match(r"[\w$@]", following) is not None)


def _js_returns_web(files: _Files, base: str, text: str, code: str, start: int, web: set[str]) -> bool:
    """`{` 다음 자리 `start`부터의 함수 본문이 웹 객체만 돌려주는지. `if` 같은 블록의 `return`도 보고, 안쪽 함수의 것은 뺀다."""
    opened, parens, last, own = [True], [], 0, []                # opened: 이 함수의 코드인지. last: 방금 닫힌 `(`의 자리
    for index in range(start, len(code)):
        char = code[index]
        if char == "(":
            parens.append(index)
        elif char == ")":
            last = parens.pop() if parens else 0
        elif char == "{":
            before = code[max(start, index - 40):index].rstrip()
            control = not before.endswith(")") or re.search(r"\b(?:if|for|while|switch|catch|with|await)\s*$", code[max(start, last - 40):last])
            opened.append(opened[-1] and not before.endswith("=>") and bool(control))
        elif char == "}":
            opened.pop()
            if not opened:
                break
        own.append(char if opened[-1] else " ")
    returned = list(re.finditer(rf"\breturn\b\s*(?:await\s+)?(?:new\s+)?({_JS_NAME})?", "".join(own)))
    return bool(returned) and all(match.group(1) and _js_is_web(files, base, text, code, match.group(1), start + match.end(), web)
                                  and _js_whole(code, start + match.end()) for match in returned)


def _js_web(files: _Files, path: str) -> tuple[str, str, set[str], set[str]]:
    """(본문, 주석·문자열을 가린 본문, 웹 프레임워크나 `http`에서 온 이름, 그런 것과 이어져 있지만 확인하지 못한 이름까지).

    `h.app`처럼 점이 든 이름은 모듈 `h`에서 꺼낸 `app`이다."""
    text, code, _ = _js_read(files, path)
    base = Path(path).parent.as_posix()
    web: set[str] = set()
    maybe: set[str] = set()
    other: set[str] = set()
    whole, unused = code, (char for char in map(chr, range(0xDC00 - 0x800 - 1, 0xAC00, -1)) if char.isidentifier() and char not in text)
    for match in _JS_BINDING.finditer(text):
        closed = re.compile(r"\s*\)").match(whole, match.end()) if match.group(1) else None
        entire = match.group(3) or closed and _js_chain(whole, closed.end())[1] == closed.end() and _js_whole(whole, closed.end())
        if entire and not whole[match.start()].isspace():          # `require("./h").worker`에서 꺼낸 것은 모듈이 내보낸 이름이 아니다
            theirs = _js_module_web(files, base, match.group(2) or match.group(4))
            for name, local in _js_bound(match.group(1) or match.group(3)):
                if theirs is None or name in theirs:
                    web.add(local)
                elif name not in ("*", "default"):               # 웹 객체를 담은 바깥의 같은 이름을 가릴 수 있다
                    around = _js_block(whole, match.start())
                    if around[0] >= 0 and re.match(r"\s*(?:const|let)\b", match.group()):
                        renamed = next(unused) + local[1:]       # 그 블록에서만 쓰는, 길이가 같은 다른 이름으로 바꿔 바깥 이름과 섞이지 않게 한다
                        for use in re.compile(rf"(?<![\w$]){re.escape(local)}(?![\w$])").finditer(code, *around):
                            ahead = code[_js_back(code, use.start()) - 1]
                            if ahead not in ".#" and not (ahead in "{," and re.compile(r"\s*:").match(code, use.end())):      # 속성 이름은 그대로 둔다
                                code = code[:use.start()] + renamed + code[use.end():]
                        maybe.add(renamed)
                    else:
                        other.add(local)
                else:                                            # 통째로 받은 것. `export`한 이름은 `* as h`의 `h.이름`과 같다
                    web |= {f"{local}.{shown[2:]}" for shown in theirs if name == "*" and shown.startswith("*.")}
                    maybe |= {f"{local}.{shown}" for shown in theirs if not shown.startswith("*.")}
    maybe |= web
    other |= {match.group(1) or match.group(2) for match in _JS_OTHER_VALUE.finditer(code)}
    other |= {name for name in re.findall(rf"(?<![\w$.#])class\s+({_JS_NAME})|(?<![\w$.])({_JS_NAME})(?:\s*{_JS_STORES}|[^\S\n]*(?:\+\+|--))|{_JS_BEFORE_STEP}({_JS_NAME})(?!\s*[.\[])|\bfor\s*(?:await\s*)?\(\s*({_JS_NAME})\s+(?:of|in)\b", code) for name in name if name}
    for opened, close, names in _js_unpacked(code):
        required = _js_keyword(code, opened, "const|let|var") and _JS_FROM_REQUIRE.match(code, close + 1)
        other |= names - web if required else names
    for _ in range(2):                                           # 함수가 돌려준 객체를 다시 이름에 담는 것까지
        web = _held({name for name in web if not name.startswith("!") and name.split(".")[0] not in other}, other, False, False)
        for match in _JS_ASSIGNMENT.finditer(code):
            source = _js_is_web(files, base, text, code, match.group(2), match.end(), web) and _js_whole(code, match.end())
            web = {name for name in web if not name.startswith(match.group(1) + ".")}
            web = _held(web, {match.group(1)}, source, match.group(2) in ("null", "undefined"))
            if source or _js_maybe_web(files, base, text, code, match.group(2), match.end(), maybe):
                maybe.add(match.group(1))
        for match in _JS_FUNCTION.finditer(code):
            if _js_returns_web(files, base, text, code, match.end(), web):
                web.add(match.group(1) or match.group(2))
                maybe.add(match.group(1) or match.group(2))
    return text, code, web, maybe


def _js_rewired(code: str, web: set[str]) -> bool:
    """웹 객체의 `listen`을 바꿀 수 있는 코드가 있는지: `app.listen = …`, `app[이름] = …`, `Object.assign(app, …)`."""
    word = "|".join(re.escape(name) for name in sorted(web) if "." not in name and not name.startswith("!")) or "(?!)"
    return re.search(rf"\.\s*(?:listen|createServer)\s*=(?![=>])|(?<![\w$.])(?:{word})\s*{_JS_INDEX}\s*=(?![=>])"
                     rf"|(?<![\w$])(?:assign|definePropert(?:y|ies)|setPrototypeOf)\s*\(\s*(?:{word})\s*,", code) is not None


def _js_surely(text: str, code: str, start: int) -> bool:
    """`start`의 `module.exports… = …`이 파일을 읽을 때 반드시 실행되는 문장인지. 블록·조건·`&&` 안이거나 앞에 함수 밖의 `return`·`throw`가 있으면 모른다."""
    start -= len(re.search(r"(?:(?<![\w$.])exports\s*=\s*)?$", code[max(0, start - 200):start]).group())      # type: ignore[union-attr]
    before = _js_back(code, start)
    ended = code[:before][-1:] in ("", ";", "}")
    if not ended and "\n" in code[before:start]:                 # 세미콜론 없이 줄로 끝난 문장
        opened = {close: first for first, close in _js_pairs(code).items()}
        if _JS_QUOTED in code[before:start]:                     # 문자열로 끝난 줄
            ended = "\n" in code[before:start].rpartition(_JS_QUOTED)[2]
        elif any(match.group(1) and "\n" in code[before + match.end():start] for match in re.finditer(r"//[^\n]*|/\*.*?\*/|(`(?:\\.|[^`\\])*`)", text[before:start], re.S)):
            ended = True                                         # 백틱 문자열로 끝난 줄
        elif code[before - 1] == ")":
            ended = not _js_control(text, code, before - 1, opened)
        else:
            ended = _js_stepped(text, code, before, opened) or _JS_NUMBER_DOT.search(code, max(0, before - 40), before) is not None or re.match(
                r"[\w$\]]", code[before - 1]) is not None and not _js_keyword(code, before, "else|do|typeof|void|delete|new|await|yield|throw|case|in|of|instanceof")
    if not ended or any(_js_around(code, start)):
        return False
    functions = [item for item in _js_functions(code) if not _js_catches(code, item)]      # `catch (e) { throw e; }`는 파일을 읽을 때 실행된다
    leaves = re.finditer(r"(?<![\w$.#])(?:return|throw)(?![\w$])(?!\s*:)", code[:start])     # `{ throw: false }`는 속성 이름이다
    return all(any(item.start <= match.start() <= item.end for item in functions) for match in leaves)


def _js_exports_moved(text: str, code: str) -> set[str] | None:
    """CommonJS로 내보내는 값 가운데 따로 바꾼 이름들. 어느 이름을 바꿨는지 모르면 `None`이다.

    `exports`가 나오는 자리를 모두 보고 아는 모양만 인정한다: `module.exports = 값` 한 번, `exports.이름 = 값`, 읽기만 하는 것, TypeScript가 만드는 것.
    괄호로 감싸거나 `this`로 적어도 같은 자리로 본다."""
    moved: set[str] = set()
    pairs, stores = _js_pairs(code), re.compile(rf"\s*(?:=(?![=>])|{_JS_STORES})|[^\S\n]*(?:\+\+|--)")
    if len(_JS_EXPORT_WHOLE.findall(code)) > 1 or re.search(r"(?<![\w$.])module\s*\[|(?<![=!])=\s*module(?![\w$]|\s*\.)|[(,]\s*module\s*[,)]", code):
        return None
    opening = {close: opened for opened, close in pairs.items()}
    for match in re.finditer(r"(?<![\w$.])this(?![\w$])|" + _JS_EXPORTS.pattern, code):
        bare = match.group() == "this"                           # 함수 밖의 `this`는 `exports`다
        if bare and not (all(item.arrow or _js_catches(code, item) for item in _js_functions(code) if item.start <= match.start() <= item.end)
                         and not any(opened in _js_classes(code) for opened, _ in _js_around(code, match.start()))):
            continue
        after = re.compile(r"\s*").match(code, match.end()).end()
        key = re.compile(rf"\.\s*({_JS_NAME})").match(code, after)
        first, last = match.start(), key.end() if key else pairs.get(after, after) + 1 if code[after:after + 1] == "[" else match.end()
        wrapped = False                                          # `(exports.app)`처럼 감싼 괄호까지가 한 자리다
        while (closed := re.compile(r"\s*\)").match(code, last)) and opening.get(closed.end() - 1) == _js_back(code, first) - 1:
            first, last, wrapped = opening[closed.end() - 1], closed.end(), True
        ahead = _js_before(code, _js_back(code, first), 200)
        if match.group(1) not in (None, "module.") or re.search(
                r"(?:(?<![\w$.])delete|(?<![\w$.])for\s*(?:await\s*)?\()$", ahead) or ahead.endswith(("++", "--")) and not _js_stepped(text, code, _js_back(code, first), opening) or any(
                opened < match.start() < close and not _js_keyword(code, opened, "const|let|var") for opened, close, _ in _js_unpacked(code)):
            return None
        if key or code[after:after + 1] == "[":
            stored = stores.match(code, last)
            if stored and (bare or wrapped or key is None or stored.group().strip() != "=" or key.group() != "." + key.group(1)) or re.search(
                    r"(?<![\w$])(?:assign|definePropert(?:y|ies)|setPrototypeOf|set|deleteProperty)\s*\($", ahead):
                return None
        elif bare:
            if not re.compile(r"\s*&&").match(code, last):       # TypeScript의 `(this && this.__importDefault) || …`
                return None
        elif code[after:after + 1] == "=" and code[after + 1:after + 2] not in ("=", ">"):
            if match.group(1) is None and not re.compile(r"=\s*module\.exports(?![\w$]|\s*[.\[])").match(code, after) and not re.search(r"(?<![\w$.])module\.exports\s*=$", ahead):
                return None
        elif call := re.compile(r"""\s*,\s*["']([\w$]+)["']\s*,""").match(text, match.end()):      # `Object.defineProperty(exports, "__esModule", …)`는 그 이름만 바꾼다
            moved.add(call.group(1))
        elif re.search(r"(?<![\w$.])(?:module\.)?exports\s*=$", ahead):
            if not _js_whole(code, match.end()):                 # `module.exports = exports || {}`
                return None
        elif not re.search(r"(?<![\w$.])(?:typeof|__exportStar\s*\(\s*require\s*\([^()]*\)\s*,)$", ahead):
            return None
    return moved


def _js_web_names(files: _Files, path: str) -> set[str]:
    """다른 파일이 가져다 쓸 수 있는 웹 객체의 이름. `module.exports = 이름`·`export default 이름`은 `default`.
    ES 모듈의 `export`로 내보낸 것은 `*.이름`으로도 적는다(`import * as h`로 받아도 같은 객체다)."""
    text, code, web, _ = _js_web(files, path)
    if _js_read(files, path)[2] is not None or _js_rewired(code, web):      # 내보내는 줄이 코드인지 확실하지 않다
        return set()
    base, out, named, lost = Path(path).parent.as_posix(), set(), set(), set()

    def is_web(match: re.Match[str], name: str) -> bool:
        return _js_is_web(files, base, text, code, name, match.end(), web) and _js_whole(code, match.end())

    for match in _JS_EXPORT_DEFAULT.finditer(code):
        if is_web(match, match.group(1)):
            out |= {"default", "*.default"} if match.group().startswith("export") else {"default"}
    same = re.search(r"(?<![\w$.])module\.exports\s*=\s*exports(?![\w$]|\s*[.\[=])", code)      # 두 이름이 처음부터 같은 객체다
    whole = [match.end() for match in _JS_EXPORT_WHOLE.finditer(code) if not same]
    joined = [match.end() for match in re.finditer(r"(?<![\w$.])exports\s*=(?![=>])", code)]
    apart = whole and not joined                                 # `module.exports = …`가 있으면 `exports.app = …`은 내보내지 않는 객체에 담는다
    surely = whole and _js_surely(text, code, next(match.start() for match in _JS_EXPORT_WHOLE.finditer(code)))
    fresh = apart and surely and re.compile(r"\s*(?:[{\[]|(?:new|function|class)(?![\w$]))").match(code, whole[-1])      # 새로 만든 객체다. `exports.me`에서 꺼낸 값은 원래 객체일 수 있다
    runs = _js_functions(code) if whole else []
    first = re.compile(r"\s*(?=\{)").match(code, whole[-1]) if whole else None      # `{ app }`처럼 이름이 다 적힌 객체인지. 아니면 다른 `app`이 이미 들어 있을 수 있다
    plain = first and "..." not in (body := code[first.end():_js_pairs(code).get(first.end(), first.end()) + 1]) and "[" not in body and _js_ends(code, first.end() + len(body))
    for match in _JS_EXPORT_NAME.finditer(code):
        short = code[match.start() - 1:match.start()] != "."
        if is_web(match, match.group(2)) and not (short and apart) and match.start() > max(whole + (joined if short and whole else []), default=-1) and (      # 통째로 바꾸기 전에 담은 것은 버려진다
                not whole or plain or _js_surely(text, code, match.start() if short else match.start() - len("module."))):
            out.add(match.group(1))
            named.add(match.start())
    for match in _JS_EXPORT_LIST.finditer(code):
        es_module = match.group(1) is not None
        if es_module:
            out |= {shown for local, name in _js_bound("{" + match.group(1) + "}") if local in web for shown in (name, "*." + name)}
            continue
        if not _js_ends(code, match.end()):                      # `module.exports = { app } && other`, `{ app }.saved`
            continue
        listed: dict[str, bool] = {}                             # 적힌 순서대로. 같은 이름은 뒤의 것이다
        for first, last in _js_parts(code, match.start(2), match.end(2)):
            part = re.fullmatch(rf"\s*({_JS_NAME})\s*(?::\s*({_JS_NAME})\s*|(:).*)?", code[first:last], re.S)
            if part and _JS_QUOTED not in code[first:last].partition(":")[0]:
                listed[part.group(1)] = part.group(3) is None and (part.group(2) or part.group(1)) in web
            elif code[first:last].strip():                       # `...other`나 `[key]: 값`은 앞의 이름을 바꿀 수 있다
                listed = dict.fromkeys(listed, False)
        out |= {name for name, is_server in listed.items() if is_server}
        lost |= {name for name, is_server in listed.items() if not is_server}
    for match in _JS_EXPORT_DECLARATION.finditer(code):
        if match.group(1) in web:
            out |= {match.group(1), "*." + match.group(1)}
    moved = _js_exports_moved(text, code)                        # CommonJS는 내보내는 값을 나중에 바꿀 수 있다
    lost |= moved or set()
    for match in _JS_EXPORT_KEY.finditer(code):
        dropped = surely and match.start() < whole[-1] and not any(item.start <= match.start() <= item.end for item in runs)      # 통째로 바꾸기 전에 끝난 대입
        if match.group("empty") is None and not dropped and not (fresh and match.group(1) is None) and match.start() + len(match.group(1) or "") not in named:
            lost.add(match.group(2))
    return {name for name in out if name.startswith("*.") or "*." + name in out or moved is not None and name not in lost}
