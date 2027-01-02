"""① 판정(`stack.py`)의 공통 부품: 파일 읽기, 근거 줄, 확정·후보 만들기, 그리고 언어가 채우는 자리(`_Language`)."""
from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field as field_of
from pathlib import Path
from typing import Any

from .poc_fields import field
from .start_command import JSON_TOKEN, read_service_text

MAX_FOLLOWED_FILES = 10                                          # 가져온 파일을 이어서 따라가는 깊이
_PIN = re.compile(r"\d[0-9A-Za-z.+-]*|lts/[a-z*]+")
Proof = list[dict[str, Any]]
Found = dict[str, Proof]                                         # 값 → 근거 줄


class _Files:
    """루트 안의 파일을 한 번씩 읽고, 있는데 읽지 못한 파일은 errors에 한 번 남긴다."""

    def __init__(self, root: Path, errors: list[dict[str, Any]]) -> None:
        self.root, self.errors = root, errors
        self._texts: dict[str, str | None] = {}
        self.depth, self.cut = 0, False                          # cut: 끝까지 따라가지 못한 파일이 있었는지
        self.web_names: dict[str, tuple[set[str], int]] = {}                 # 파일 → 밖에서 가져다 쓸 수 있는 웹 객체의 이름

    def failed(self, code: str, path: str) -> None:
        if {"code": code, "path": path} not in self.errors:
            self.errors.append({"code": code, "path": path})

    def text(self, name: str) -> str | None:
        if name not in self._texts:
            self._texts[name], problem = read_service_text(self.root, name)
            if problem:
                self.failed(problem, name)
        return self._texts[name]

    def follow(self, path: str, find: Any) -> set[str]:
        """가져온 파일이 내보내는 웹 객체의 이름. 서로 가져오거나 너무 길게 이어지면 거기서 멈추고 없는 것으로 본다."""
        names, known = self.web_names.get(path, (set(), MAX_FOLLOWED_FILES))
        if known <= self.depth:                                  # 끝까지 본 결과(-1)이거나, 더 얕은 자리에서 봐도 마찬가지다
            self.cut = self.cut or known >= 0
            return names
        outer, self.cut = self.cut, False
        self.web_names[path] = (set(), 0)
        self.depth += 1
        try:
            names = find(self, path)
        finally:
            self.depth -= 1
            self.web_names[path] = (names, self.depth if self.cut else -1)
            self.cut = self.cut or outer
        return names

    def first(self, *names: str) -> str | None:
        """실제로 있는 첫 파일. 이름이 너무 길거나 읽을 수 없는 자리는 없는 것으로 본다."""
        for name in names:
            try:
                if (self.root / name).is_file():
                    return name
            except (OSError, ValueError):
                continue
        return None

    def _data(self, name: str, load: Any) -> dict[str, Any]:
        text = self.text(name)
        if text is None:
            return {}
        try:
            data = load(text)
        except (ValueError, RecursionError):
            self.failed("parse_error", name)
            return {}
        return data if isinstance(data, dict) else {}

    def json(self, name: str) -> dict[str, Any]:
        return self._data(name, json.loads)

    def toml(self, name: str) -> dict[str, Any]:
        return self._data(name, tomllib.loads)


def _table(data: Any, *keys: str) -> dict[str, Any]:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def _add(found: Found, value: str, proof: dict[str, Any]) -> None:
    if proof not in found.setdefault(value, []):
        found[value].append(proof)


def _pick(found: Found, reason: str) -> dict[str, Any]:
    """값이 하나면 확정, 둘 이상이면 후보."""
    if len(found) == 1:
        (value, proof), = found.items()
        return field("confirmed", value, proof)
    return _candidates(found, reason)


def _candidates(found: dict[Any, Proof], reason: str) -> dict[str, Any]:
    return field("candidate", candidates=[{"value": v, "evidence": list(p)} for v, p in found.items()], reason=reason)


def _json_line(text: str, wanted: list[str]) -> int:
    """최상위부터 `wanted` 순서로 내려간 키가 있는 줄. 같은 키가 겹치면 JSON 해석과 같이 마지막 것이다."""
    opened: list[str | None] = []
    key: str | None = None
    position = 0
    tokens = list(JSON_TOKEN.finditer(text))
    for index, match in enumerate(tokens):
        token = match.group()
        if token in "{[":
            opened.append(key)
            key = None
        elif token in "}]":
            del opened[-1:]
        elif token == ",":
            key = None
        elif token.startswith('"') and index + 1 < len(tokens) and tokens[index + 1].group() == ":":
            try:
                key = json.loads(token)
            except ValueError:                                   # 깨진 파일의 키(잘못된 이스케이프)
                key = None
            if [*opened[1:], key] == wanted:
                position = match.start()
    return text.count("\n", 0, position) + 1


def _toml_line(text: str, table: str, key: str) -> int:
    """`[table]` 아래에서 `key`를 처음 적은 줄. 배열 안의 문자열(`"fastapi>=0.1"`)도 본다. 이름의 `-`·`_`·`.`는 같다."""
    name = re.sub(r"[-_.]+", "[-_.]+", re.escape(key).replace("\\", ""))
    pattern = re.compile(rf"(?:^\s*|[\"']){name}(?![A-Za-z0-9_.-])", re.I)
    current, table_line = "", 1
    in_dependencies = table != "project"
    for number, line in enumerate(text.split("\n"), 1):
        header = re.match(r"\s*\[([^\[\]]+)\]\s*(?:#.*)?$", line)
        if header:
            current = re.sub(r"[\s\"']", "", header.group(1))
            if current == table:
                table_line = number
            continue
        if current != table or line.lstrip().startswith("#"):
            continue
        in_dependencies = in_dependencies or re.match(r"\s*dependencies\s*=", line) is not None
        if (in_dependencies or key == "requires-python") and pattern.search(line):
            return number
    return table_line


class _Way:
    """시작하는 방법 하나: 명령과 그 명령이 띄우는 파일."""

    def __init__(self, argv: list[str], proof: Proof, entry: dict[str, Any]) -> None:
        self.argv, self.proof = argv, list(proof)
        sure = entry["status"] == "confirmed"
        self.replaced = entry["reason"] == "container_path_unverified"      # 컨테이너의 그 자리에 다른 파일이 있을 수 있다
        self.module = entry["status"] != "unknown" and any(":" in item["value"] for item in [entry, *entry["candidates"]] if item["value"])
        self.sure_module = sure and self.module
        self.path = entry["value"] if sure and not self.module else None
        used = entry if sure else (entry["candidates"] or [entry])[0]
        if entry["reason"] == "compiled_output":                          # 원본은 몰라도 실행하는 파일(첫 후보)은 확실하다
            self.path = used["value"]
        self.module_path = used["evidence"][-1]["path"] if self.sure_module else None
        self.lines = [item for item in used["evidence"] if item not in self.proof]


def _held(web: set[str], names: set[str], is_web: bool, empty: bool) -> set[str]:
    """이름에 새 값을 담은 뒤의 웹 이름. 다른 객체를 한 번이라도 담은 이름(`!이름`으로 표시)은 조건에 따라 달라질 수 있어 세지 않는다."""
    if is_web:
        return web | {name for name in names if "!" + name not in web}
    return web - names | (set() if empty else {"!" + name for name in names})


def _pinned(files: _Files, path: str, prefix: str = "") -> list[tuple[Any, str, int]]:
    """버전 하나만 적는 파일(`.python-version`·`.nvmrc`)의 (값, 파일, 줄)."""
    for number, line in enumerate((files.text(path) or "").split("\n"), 1):
        value = line.split("#", 1)[0].strip()
        if value:
            value = value.removeprefix(prefix) if value.startswith(prefix) else ""
            value = re.sub(r"^[vV](?=\d)", "", value)
            return [(value, path, number)] if _PIN.fullmatch(value) else []      # 가상환경 이름(`myenv`)은 버전이 아니다
    return []


@dataclass(frozen=True)
class _Language:
    """언어 하나가 필드 판정에 내놓는 것. 필드 모듈은 언어 이름을 모르고 이 자리만 부른다. 확정·후보는 필드 모듈이 정한다."""

    name: str
    manifests: frozenset[str]                                    # 선언 파일의 이름
    suffixes: frozenset[str]                                     # 소스 파일의 확장자
    programs: frozenset[str]                                     # 시작 명령의 프로그램
    images: frozenset[str]                                       # Docker 공식 이미지의 이름
    dependencies: Callable[[_Files], tuple[Found, Found]]        # 선언한 프레임워크: (실행 의존성, 개발 의존성)
    imports: Callable[[_Files, list[str]], tuple[Found, Found]]  # 진입 파일이 가져온 프레임워크: (확실한 것, 확실하지 않은 것)
    serves: Callable[[_Files, str], tuple[dict[str, Any] | None, bool]]      # 이 파일을 실행하면 서버가 뜬다는 (근거 줄, 확실한지)
    guessed: Callable[[_Files, str], dict[str, Any] | None]      # 시작 명령을 모를 때 진입 파일로 짐작한 근거 줄(D-132와 같은 기준)
    versions: Callable[[_Files], list[tuple[Any, str, int]]]     # 선언한 버전: (적힌 값, 파일, 줄)
    # 아래는 그 언어에만 있는 것이라 없으면 비워 둔다
    program: re.Pattern[str] | None = None                       # 버전이 붙은 프로그램 이름(`python3.12`)
    conditions: frozenset[str] = frozenset()                     # 프로그램을 몰라도 이 언어로 보는 시작 명령의 출처
    runners: tuple[list[str], ...] = ()                          # 다른 명령을 대신 실행하는 명령(`uv run`)
    command_words: Callable[[list[str]], list[str]] = lambda words: words      # 실행기의 옵션을 뺀 명령
    server_commands: Mapping[tuple[str, str], str] = field_of(default_factory=dict)      # 그 자체가 서버를 띄우는 명령: (프로그램, 하위 명령) → 있어야 하는 프레임워크
    dialects: Callable[[_Files, Mapping[str, str], Proof], tuple[Found, str | None]] | None = None      # 한 런타임의 여러 언어: ({언어: 근거}, 확정하지 않는 까닭)
    preloads: Callable[[_Files, _Way], bool] = lambda files, way: False        # 시작 파일보다 먼저 읽는 파일이 있을 수 있는지
    compiled_source: Callable[[_Files, list[str]], Proof] = lambda files, argv: []      # 빌드 결과를 실행할 때 원본으로 보이는 파일의 서버 코드 줄
    newer_runs: Callable[[str, str], bool] | None = None         # 더 높은 버전이 낮은 버전의 코드를 실행하는 언어: (선언, 이미지) → 실행하는지
