"""포트를 정하는 식에서 **환경변수가 없을 때의 값**을 계산한다(#417). 저장소의 코드는 실행하지 않는다.

python_value(식의 ast) -> 값          environment_read(식의 ast) -> 환경변수를 읽는 자리
js_value(가린 식, 원문) -> 값

- 언어의 규칙대로 앞에서부터 계산한다. 파이썬은 `int()`·`or`, 자바스크립트는 `||`·`??`·`Number()`·`parseInt()`·`String()`·앞에 붙은 `+`만 안다.
- 모르는 식을 만나거나 그 자리에서 오류가 나면 `UNKNOWN`이다. 뒤에 숫자가 더 있어도 그것이 쓰이는지 모르므로 내지 않는다.
- 자바스크립트에서 환경변수보다 **앞에** 있는 다른 데서 가져온 값(`config.port || process.env.PORT || 4000`)은 비어 있다고 본다. 그때의 기본값이 이 환경변수의 기본값이다.
- `normalizePort()`는 Express가 만들어 주는 함수로 보고, 숫자로 바꾸기만 한다고 읽는다.
"""
from __future__ import annotations

import ast
import re
from typing import Any

UNKNOWN = object()
_UNDEFINED, _NAN = object(), object()                                # 자바스크립트의 값. null은 None이다
_DEEPEST = 20                                                        # 괄호가 이보다 깊으면 모르는 식으로 둔다
_CALL = re.compile(r"(Number|parseInt|Number\.parseInt|String|normalizePort)\s*\(")
JS_ENVIRONMENT = re.compile(r"""process\.env(?:\??\.([A-Za-z_]\w*)|(?:\?\.)?\[\s*(?:["'`](\w+)["'`]|[A-Za-z_$][\w$]*)\s*\])""")      # 환경변수 읽기와 그 이름
# `config.port`, `args.port`, `config.get("port")`처럼 다른 데서 가져온 값 하나
_ELSEWHERE = re.compile(r"(?!(?:Math|NaN|Infinity|Number|String|parseInt|true|false)\b)[A-Za-z_$][\w$]*(?:\??\.[\w$]+|\[[^\[\]]*\]|\([^()]*\))*")
_CONDITION = re.compile(r"(?<!\?)\?(?!\?|\.(?!\d))")                 # `a ? b : c`의 물음표. `??`와 `?.`은 아니다
_DIGITS = re.compile(r"[ \t\r\n]*([0-9]{1,15})[ \t\r\n]*")                       # 더 긴 수는 자바스크립트에서 값이 달라질 수 있다
_WORD = re.compile(r"\s*(?!Infinity)[A-Za-z_]\w*\s*")


def given(call: ast.Call, position: int, name: str) -> ast.expr | None:
    """함수에 넘긴 값. 순서로 적었든 이름(`name=`)으로 적었든 같다."""
    if len(call.args) > position:
        return call.args[position]
    return next((item.value for item in call.keywords if item.arg == name), None)


def reads_environment(node: ast.expr) -> bool:
    if isinstance(node, ast.Subscript):
        return ast.unparse(node.value) in ("os.environ", "environ")
    return isinstance(node, ast.Call) and ast.unparse(node.func) in ("os.getenv", "getenv", "os.environ.get", "environ.get")


def environment_read(node: ast.expr) -> ast.Call | ast.Subscript | None:
    """식에서 맨 먼저 계산하는 것이 환경변수 읽기면 그 자리."""
    while True:
        if _is_int(node):
            node = node.args[0]
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            node = node.values[0]
        else:
            return node if reads_environment(node) else None


def python_value(node: ast.expr) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if _is_int(node):
        value = python_value(node.args[0])
        ten = len(node.args) == 1 or len(node.args) == 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value == 10 and isinstance(value, str)
        if node.keywords or not ten or type(value) not in (int, str):
            return UNKNOWN
        try:
            return int(value)
        except ValueError:                                           # 서버도 여기서 멈춘다
            return UNKNOWN
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        for part in node.values:
            value = python_value(part)
            if value is UNKNOWN or value:
                break
        return value
    if isinstance(node, ast.Call) and reads_environment(node):
        if not _plain_read(node):
            return UNKNOWN
        default = given(node, 1, "default")
        return None if default is None else python_value(default)
    return UNKNOWN                                                   # `os.environ["PORT"]`는 없으면 오류가 난다


def _plain_read(node: ast.Call) -> bool:
    """이름을 글자나 변수로 적었고, 읽는 함수가 받는 인자만 넘겼는지. 아니면 기본값까지 가기 전에 멈출 수 있다."""
    names = ["key", "default"][:len(node.args)] + [item.arg for item in node.keywords]
    key = given(node, 0, "key")
    literal = isinstance(key, ast.Constant) and isinstance(key.value, str)
    return len(node.args) <= 2 and len(set(names)) == len(names) and set(names) <= {"key", "default"} and (literal or isinstance(key, ast.Name))


def _is_int(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and bool(node.args) and isinstance(node.func, ast.Name) and node.func.id == "int"


def js_value(code: str, text: str) -> Any:
    """`code`는 주석과 문자열의 내용을 공백으로 바꾼 식, `text`는 같은 자리의 원문이다. 숫자나 글자가 아니면 `UNKNOWN`."""
    value = _js_expression(code, text, True, 0)
    return value if type(value) in (int, str) else UNKNOWN


def _js_expression(code: str, text: str, first: bool, depth: int) -> Any:
    """`first`면 아직 환경변수를 읽기 전이다."""
    parts = _split(code, ("||", "??"))
    if parts is None or depth > _DEEPEST or len({joint for joint, _, _ in parts[1:]}) > 1:      # 괄호 없이 `||`와 `??`를 섞으면 문법 오류다
        return UNKNOWN
    value, assumed = _UNDEFINED, False
    for joint, start, end in parts:
        if joint == "||" and _truthy(value) or joint == "??" and value is not _UNDEFINED and value is not None:
            continue                                                 # 앞의 값을 쓰므로 계산하지 않는다
        value = _js_operand(code[start:end], text[start:end], first, depth)
        first = first and "process.env" not in code[start:end]
        if value is UNKNOWN:
            if not first or not _ELSEWHERE.fullmatch(code[start:end].strip()):
                return UNKNOWN
            value, assumed = _UNDEFINED, True
    return UNKNOWN if assumed and first else value


def _js_operand(code: str, text: str, first: bool, depth: int) -> Any:
    text = text[len(code) - len(code.lstrip()):len(code.rstrip())]
    code = code.strip()
    if code.startswith("+") and not code.startswith("++"):
        return _to_number(_js_operand(code[1:], text[1:], first, depth + 1)) if depth < _DEEPEST else UNKNOWN
    call = _CALL.match(code)
    opened = call.end() - 1 if call else 0
    if code[opened:opened + 1] == "(" and _closes(code, opened) == len(code) - 1:
        inner, source = code[opened + 1:-1], text[opened + 1:-1]
        if call is None:
            return _js_expression(inner, source, first, depth + 1)
        arguments = [source_at for source_at in _split(inner, (",",)) or [] if inner[source_at[1]:source_at[2]].strip()]
        ten = len(arguments) == 2 and call.group(1).endswith("parseInt") and inner[arguments[1][1]:arguments[1][2]].strip() == "10"
        if len(arguments) != 1 and not ten:
            return UNKNOWN
        _, start, end = arguments[0]
        value = _js_expression(inner[start:end], source[start:end], first, depth + 1)
        return {"Number": _to_number, "String": _to_string, "normalizePort": _normalized}.get(call.group(1), _parsed)(value)
    if re.fullmatch(r"0|[1-9][0-9]{0,14}", code):
        return int(code)
    if re.fullmatch(r"\"[^\"]*\"|'[^']*'|`[^`]*`", code) and "\\" not in text and "${" not in text:
        return text[1:-1]
    if JS_ENVIRONMENT.fullmatch(text):
        return _UNDEFINED
    return {"undefined": _UNDEFINED, "null": None}.get(code, UNKNOWN)


def _split(code: str, joints: tuple[str, ...]) -> list[tuple[str, int, int]] | None:
    """괄호 밖의 이음표로 나눈 (앞의 이음표, 시작, 끝)들. 조건식이거나 괄호가 맞지 않으면 None."""
    parts, joint, start, at, depth = [], "", 0, 0, 0
    while at < len(code):
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[at], 0)
        if depth < 0:
            return None
        found = next((one for one in joints if depth == 0 and code.startswith(one, at)), None)
        if found:
            parts.append((joint, start, at))
            joint, at = found, at + len(found)
            start = at
            continue
        if depth == 0 and "," not in joints and (code[at] == "," or _CONDITION.match(code, at) or code.startswith("=>", at)):
            return None
        at += 1
    return None if depth else [*parts, (joint, start, len(code))]


def _closes(code: str, opened: int) -> int:
    depth = 0
    for at in range(opened, len(code)):
        depth += {"(": 1, ")": -1}.get(code[at], 0)
        if depth == 0:
            return at
    return -1


def _truthy(value: Any) -> bool:
    return value is not _UNDEFINED and value is not _NAN and bool(value)


def _to_number(value: Any) -> Any:
    if value is None:
        return 0
    if not isinstance(value, str):
        return _NAN if value is _UNDEFINED else value
    digits = _DIGITS.fullmatch(value)
    return int(digits.group(1)) if digits else 0 if not value.strip() else _NAN if _WORD.fullmatch(value) else UNKNOWN


def _parsed(value: Any) -> Any:
    """`parseInt()`. 앞쪽의 숫자만 읽는다."""
    if not isinstance(value, str):
        return _NAN if value is _UNDEFINED or value is None else value
    digits = _DIGITS.match(value)
    if digits and not re.match(r"[0-9xX]", value[digits.end(1):]):
        return int(digits.group(1))
    return _NAN if not value.strip() or re.match(r"[ \t\r\n]*[^\s\ufeff0-9+-]", value) else UNKNOWN          # 숫자로 시작하지 않으면 NaN이다


def _to_string(value: Any) -> Any:
    return {id(_UNDEFINED): "undefined", id(_NAN): "NaN", id(None): "null", id(UNKNOWN): UNKNOWN}.get(id(value), value if isinstance(value, str) else str(value))


def _normalized(value: Any) -> Any:
    number = _parsed(value)
    return value if number is _NAN else number
