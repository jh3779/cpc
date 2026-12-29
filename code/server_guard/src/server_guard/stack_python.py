"""① 판정의 Python 부분: 의존성, 가져오기, 선언한 버전, 서버를 띄우는 코드. 확정할지는 필드 모듈이 정한다."""
from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .analyzer_rules import PY_WEB_MODULES, PY_WEB_SUBMODULES, package_name
from .poc_fields import evidence
from .stack_base import Found, _Files, _Language, _add, _held, _pinned, _table, _toml_line

_PYTHON_PROGRAM = re.compile(r"python\d*(\.\d+)?")
_FLASK_VALUE_OPTIONS = frozenset({"--app", "-A", "--env-file", "-e"})
_PY_THREADS = frozenset({"threading", "multiprocessing"})
_PY_WEB_MEMBERS = frozenset({"web", "app", "applications", "application", "httpserver", "default_app", "create_app", "get_app"})


def _python_dependencies(files: _Files) -> Found:
    found: Found = {}

    def add(spec: Any, path: str, line: int) -> None:
        name = package_name(spec.split("@", 1)[0]) if isinstance(spec, str) else None          # `flask@git+https://…`
        if name:
            _add(found, re.sub(r"[-_.]+", "-", name), evidence(path, line))

    for number, line in enumerate((files.text("requirements.txt") or "").split("\n"), 1):
        add(line, "requirements.txt", number)
    pyproject, text = files.toml("pyproject.toml"), files.text("pyproject.toml") or ""
    listed = _table(pyproject, "project").get("dependencies")
    for spec in listed if isinstance(listed, list) else []:
        add(spec, "pyproject.toml", _toml_line(text, "project", (package_name(spec) if isinstance(spec, str) else "") or "-"))
    for key, wanted in _table(pyproject, "tool", "poetry", "dependencies").items():
        if isinstance(wanted, dict) and wanted.get("optional") is True:
            continue
        add(key, "pyproject.toml", _toml_line(text, "tool.poetry.dependencies", key))
    for key in _table(files.toml("Pipfile"), "packages"):
        add(key, "Pipfile", _toml_line(files.text("Pipfile") or "", "packages", key))
    return found


def _python_imports(text: str) -> list[tuple[str, int]]:
    """(가져온 모듈, 줄). 상대 가져오기와 문법 오류는 근거가 아니다."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out += [(node.module, node.lineno)] + [(f"{node.module}.{alias.name}", node.lineno) for alias in node.names]
    return out


def _python_file(files: _Files, base: str, module: str) -> str | None:
    stem = (Path(base) / Path(*module.split("."))).as_posix()
    return files.first(f"{stem}.py", f"{stem}/__init__.py")


def _is_web(module: str) -> bool:
    return module.split(".", 1)[0] in PY_WEB_MODULES or any(module == name or module.startswith(name + ".") for name in PY_WEB_SUBMODULES)


def _own_nodes(function: ast.AST) -> list[ast.AST]:
    """함수 안의 노드. 안쪽 함수·클래스의 것은 뺀다."""
    out, waiting = [], list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        out.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            waiting += ast.iter_child_nodes(node)
    return out


def _in_order(nodes: Any) -> list[Any]:
    return sorted((node for node in nodes if hasattr(node, "lineno")), key=lambda node: (node.lineno, node.col_offset))


def _assigned(node: ast.AST, web: set[str]) -> set[str]:
    """대입 하나를 지난 뒤의 웹 이름."""
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = {target.id for target in targets if isinstance(target, ast.Name)}
        return _held(web, names, _web_value(node.value, web), isinstance(node.value, ast.Constant))
    return web


def _python_web(files: _Files, path: str) -> tuple[list[Any], set[str]]:
    """(코드 순서의 노드, 웹 프레임워크에서 온 이름). 저장소의 다른 파일에서 가져온 이름은 그 파일에서도 웹 객체일 때만 센다."""
    try:
        tree = ast.parse(files.text(path) or "")
    except (SyntaxError, ValueError, RecursionError):
        return [], set()
    nodes, base = _in_order(ast.walk(tree)), Path(path).parent.as_posix()
    web: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            web |= {alias.asname or alias.name.split(".", 1)[0] for alias in node.names if _is_web(alias.name)}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            local = _python_file(files, base, node.module) or _python_file(files, ".", node.module)
            theirs = files.follow(local, _python_web_names) if local else set()
            web |= {alias.asname or alias.name for alias in node.names if (alias.name in theirs if local else _is_web(f"{node.module}.{alias.name}"))}
    top = set(web)
    for node in _in_order(_own_nodes(tree)):
        top = _assigned(node, top)
    for function in (node for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        inside, returned = set(top), []
        for node in _in_order(_own_nodes(function)):
            inside = _assigned(node, inside)
            if isinstance(node, ast.Return) and node.value is not None:
                returned.append(_web_value(node.value, inside))
        if returned and all(returned):                           # `create_app()`처럼 웹 객체를 돌려주는 함수
            web.add(function.name)
            top.add(function.name)
    return nodes, web


def _python_web_names(files: _Files, path: str) -> set[str]:
    nodes, web = _python_web(files, path)
    inner = {id(item) for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for item in _own_nodes(node)}
    for node in nodes:
        if id(node) not in inner:
            web = _assigned(node, web)
    return web


def _python_reached(nodes: list[Any]) -> Callable[[ast.AST], bool]:
    """받은 줄을 품은 함수가 모두 이 파일에서 불리는지 답하는 함수. `def main(): app.run()`만 있고 `main`을 부르지 않으면 서버가 뜨지 않는다.

    `register(main)`처럼 넘기기만 한 함수는 부르는지 알 수 없다. 표준 라이브러리의 `Thread(target=main)`은 `.start()`가 있으면 부르는 것으로 본다."""
    functions = {id(item): item for item in nodes if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
    holders: dict[int, list[Any]] = {}
    for function in functions.values():
        for inner in ast.walk(function):
            if inner is not function:
                holders.setdefault(id(inner), []).append(function)
    uses: dict[str, list[ast.AST]] = {}
    target = _python_threads(nodes)
    for node in nodes:
        used = _python_called(node, target) if isinstance(node, ast.Call) else None
        if used is not None:
            uses.setdefault(used, []).append(node)
    reached: set[int] = set()                                    # 불리는 함수. 더 늘지 않을 때까지 넓힌다
    while True:
        more = {key for key, function in functions.items() if key not in reached and (
            function.name.startswith("__") or any(
                all(id(holder) in reached for holder in holders.get(id(use), ())) for use in uses.get(function.name, ())))}
        if not more:
            return lambda call: all(id(holder) in reached for holder in holders.get(id(call), ()))
        reached |= more


def _python_threads(nodes: list[Any]) -> Callable[[ast.expr], ast.expr | None]:
    """`.start()` 앞의 식이 표준 라이브러리의 `Thread`·`Process`면 거기 넘긴 `target`을 답하는 함수.

    변수는 같은 함수 안(또는 파일 바깥쪽)에서 `.start()`보다 앞서 대입했고, 그 이름이 파일에서 한 번만 정해질 때 따라간다."""
    modules, makers = set(), set()
    names = Counter(node.arg if isinstance(node, ast.arg) else node.id if isinstance(node, ast.Name) else node.name for node in nodes
                    if isinstance(node, (ast.arg, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    or isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load))
    names.update(item.asname or item.name.split(".")[0] for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom)) for item in node.names
                 if not (item.name in _PY_THREADS if isinstance(node, ast.Import) else node.module in _PY_THREADS and not node.level))
    scopes: dict[int, list[int]] = {}
    for node in nodes:
        for inner in ast.walk(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) else ():
            scopes.setdefault(id(inner), []).append(id(node))
    for node in nodes:
        if isinstance(node, ast.Import):
            modules |= {item.asname or item.name for item in node.names if item.name in _PY_THREADS and not names[item.asname or item.name]}
        elif isinstance(node, ast.ImportFrom) and node.module in _PY_THREADS and not node.level:
            makers |= {item.asname or item.name for item in node.names if item.name in ("Thread", "Process") and not names[item.asname or item.name]}

    def made(value: ast.expr | None) -> ast.expr | None:
        if not isinstance(value, ast.Call):
            return None
        maker = value.func
        if not (isinstance(maker, ast.Name) and maker.id in makers or isinstance(maker, ast.Attribute) and maker.attr in ("Thread", "Process")
                and isinstance(maker.value, ast.Name) and maker.value.id in modules):
            return None
        return next((item.value for item in value.keywords if item.arg == "target"), None)

    held = {}
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            place = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else getattr(node, "target", None)
            if isinstance(place, ast.Name) and names[place.id] == 1:
                held[place.id] = (node.lineno, scopes.get(id(place)), made(node.value))

    def target(value: ast.expr) -> ast.expr | None:
        if not isinstance(value, ast.Name):
            return made(value)
        line, scope, given = held.get(value.id, (0, None, None))
        return given if line < value.lineno and scope == scopes.get(id(value)) else None

    return target


def _python_called(call: ast.Call, thread: Callable[[ast.expr], ast.expr | None]) -> str | None:
    """이 호출이 부르는 함수의 이름. `Thread(target=main).start()`면 `main`이다."""
    target: ast.expr = call.func
    if isinstance(target, ast.Attribute) and target.attr == "start":
        target = thread(target.value) or target
    return target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else None


def _python_serve_line(files: _Files, path: str) -> tuple[int | None, bool]:
    """(줄, 확실한지). 서버를 띄우는 호출의 줄: `uvicorn.run()`·`web.run_app()`·`….serve_forever()`, 그리고 웹 프레임워크에서 온 객체의 `run()`·`listen()`.

    터미널·데스크톱 화면 앱이나 일회성 작업도 `run()`을 쓰므로, 객체가 웹 프레임워크에서 왔는지 본다."""
    nodes, web = _python_web(files, path)
    lines: list[tuple[int, bool]] = []
    reached = None                                               # 함수 관계는 파일마다 한 번만 계산한다
    for node in nodes:
        web = _assigned(node, web)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner, name = _root_name(node.func.value), node.func.attr
            if (name in ("serve_forever", "run_app", "run_simple") or name in ("run", "listen") and _web_value(node.func.value, web)
                    or (owner, name) in (("uvicorn", "run"), ("waitress", "serve"), ("socketio", "run"))):
                reached = reached or _python_reached(nodes)
                lines.append((node.lineno, reached(node)))
    return min((item for item in lines if item[1]), default=min(lines, default=(None, False)))


def _web_value(node: ast.expr, web: set[str]) -> bool:
    """식의 값이 웹 객체인지: 웹 이름, 그것을 부른 결과, 모듈 안의 클래스(`flask.Flask`). `app.worker`는 무엇이 들었는지 모른다."""
    while not isinstance(node, ast.Name):
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute) and (node.attr[:1].isupper() or node.attr in _PY_WEB_MEMBERS):
            node = node.value
        else:
            return False
    return node.id in web


def _root_name(node: ast.expr) -> str | None:
    """`http.create(app).run`에서 맨 앞의 이름 `http`."""
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _python_frameworks(files: _Files) -> tuple[Found, Found]:
    return {name: proof for name, proof in _python_dependencies(files).items() if name in PY_WEB_MODULES}, {}


def _python_imported(files: _Files, entries: list[str]) -> tuple[Found, Found]:
    found: Found = {}
    for path in entries:
        text = files.text(path) or ""
        for module, line in _python_imports(text) if path.endswith(".py") else ():
            if module.split(".", 1)[0] in PY_WEB_MODULES:
                _add(found, module.split(".", 1)[0], evidence(path, line))
    return found, {}


def _python_serves(files: _Files, path: str) -> tuple[dict[str, Any] | None, bool]:
    line, known = _python_serve_line(files, path)
    return evidence(path, line) if line else None, known


def _python_guessed(files: _Files, path: str) -> dict[str, Any] | None:
    line = next((line for module, line in _python_imports(files.text(path) or "") if _is_web(module)), None)
    return evidence(path, line) if line else None


def _python_versions(files: _Files) -> list[tuple[Any, str, int]]:
    out = _pinned(files, ".python-version") + _pinned(files, "runtime.txt", "python-")
    pyproject, text = files.toml("pyproject.toml"), files.text("pyproject.toml") or ""
    out.append((_table(pyproject, "project").get("requires-python"), "pyproject.toml", _toml_line(text, "project", "requires-python")))
    poetry = _table(pyproject, "tool", "poetry", "dependencies").get("python")
    out.append((poetry, "pyproject.toml", _toml_line(text, "tool.poetry.dependencies", "python")))
    requires = _table(files.toml("Pipfile"), "requires")
    for key in ("python_full_version", "python_version"):
        if key in requires:
            out.append((requires[key], "Pipfile", _toml_line(files.text("Pipfile") or "", "requires", key)))
            break
    return out


def _python_command(words: list[str]) -> list[str]:
    """`python -m flask --app x run`에서 `flask run`. 스크립트 실행(`python job.py flask run`)은 서버 명령이 아니라 비운다."""
    if words and _PYTHON_PROGRAM.fullmatch(words[0].rsplit("/", 1)[-1]):
        words = words[1:]
        while words[:1] and words[0] in ("-u", "-B", "-O", "-OO", "-I", "-E"):
            words = words[1:]
        if words[:1] == ["-m"]:
            words = words[1:]
        elif not words or words[0].rsplit("/", 1)[-1] != "manage.py":
            return []
    while len(words) > 1 and words[0].rsplit("/", 1)[-1] == "flask" and words[1].startswith("-"):
        words = words[:1] + (words[3:] if words[1] in _FLASK_VALUE_OPTIONS else words[2:])
    return words


PYTHON = _Language(
    name="python",
    manifests=frozenset({"requirements.txt", "pyproject.toml", "setup.py", "Pipfile"}),
    suffixes=frozenset({".py"}),
    programs=frozenset({"python", "uvicorn", "gunicorn", "hypercorn", "daphne", "waitress-serve", "flask", "fastapi", "streamlit", "celery",
                        "poetry", "uv", "pipenv"}),
    images=frozenset({"python"}),
    dependencies=_python_frameworks, imports=_python_imported, serves=_python_serves, guessed=_python_guessed, versions=_python_versions,
    program=_PYTHON_PROGRAM,
    runners=(["uv", "run"], ["poetry", "run"], ["pipenv", "run"]),
    command_words=_python_command,
    server_commands={("flask", "run"): "flask", ("fastapi", "run"): "fastapi", ("manage.py", "runserver"): "django", ("streamlit", "run"): "streamlit"})
