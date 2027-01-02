"""#417 실행 분석 결과. 시작 명령·진입점·포트·빌드 분석기를 서비스마다 돌리고, 결과를 팀이 정한 모양으로 바꾼다.

analyze_execution(roots, services, analysis_id=…) -> {"schema_version", "analysis_id", "revision", "run_status", "errors", "services", "evidence"}
모양과 이유는 docs/02_technical-design/분석-결과-입출력-형식-20270101.md. 판정은 분석기의 것을 그대로 쓰고 여기서 새로 확정하지 않는다.

바꾸는 것
- 근거: 경로를 저장소 맨 위 기준으로 바꾸고 `type`과 `key`를 붙여 번호로 가리킨다. 분석기는 파일과 줄만 주므로 그 줄을 다시 읽어 정한다.
- 포트: 숫자 하나를 `{default, env_name, effective}`로 나눈다. 환경변수의 기본값만 `default`다.
- 상태: 같은 조건에서 근거가 어긋난 값이 둘 이상이면 `conflict`다. 실행 방법에 따라 다른 것은 `candidate`로 둔다.
- 이유: 시작 명령이 없는 것(`no_start_command`)과 풀지 못한 것(`start_command_unresolved`), 파일이 없는 것(`module_not_found`)과 읽지 못한 것을 나눈다.
- `start_script`와 `output_path`는 `start_script_field`·`static_output`이 정한다. 여기서는 근거에 번호만 붙인다.

서비스 하나가 실패해도 다른 서비스의 결과는 남긴다. 예외 문구와 로컬 경로는 결과에 적지 않는다.
"""
from __future__ import annotations

import logging
import posixpath
import re
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .analysis_evidence import merge_evidence, with_id
from .build_rules import detect_build, script_name
from .entry_port import analyze_entry_port, command_shape, makes_server, port_sources
from .service_root import service_root_in
from .start_command import analyze_start_command, program_argv, read_service_text
from .start_script_field import find_start_script
from .static_output import find_static_output

SCHEMA_VERSION = "phase1-draft-1"
FIELDS = ("entry", "port", "start_command", "build_tool", "build_command", "start_script", "output_path")
_LOCK_FILES = frozenset({"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock"})
_BUILD_FILES = frozenset({"build.gradle", "build.gradle.kts", "pom.xml", "pyproject.toml"})
_CONFIGS = (".properties", ".yml", ".yaml")
_CONTRADICTIONS = frozenset({"conflicting_values", "conflicting_evidence"})
_NO_PORT = frozenset({"port_not_declared", "expose_only"})
_DOCKER_FILES = frozenset({"Dockerfile", ".dockerignore", "Dockerfile.dockerignore"})
_KEY_AT_START = re.compile(r'\s*"([^"\\]+)"\s*:')
_log = logging.getLogger(__name__)

Item = dict[str, Any]


def analyze_execution(roots: Mapping[str, str | Path], services: Iterable[Mapping[str, Any]], *, analysis_id: str, revision: int = 1) -> Item:
    """`roots`는 `source_id`마다 받아 둔 저장소의 폴더다. 서비스에는 `service_id`, `source_id`, `service_path`가 있어야 한다."""
    rows, evidence, errors = [], [], []
    for service in services:
        row, used, failed = _service(roots, service)
        rows.append(row)
        evidence.append(used)
        errors += failed
    states = {row["run_status"] for row in rows}
    return {"schema_version": SCHEMA_VERSION, "analysis_id": analysis_id, "revision": revision,
            "run_status": states.pop() if len(states) == 1 else "partial_failure" if states else "success",
            "errors": errors, "services": rows, "evidence": merge_evidence(*evidence)}


def _service(roots: Mapping[str, str | Path], service: Mapping[str, Any]) -> tuple[Item, list[Item], list[Item]]:
    row = {name: service[name] for name in ("service_id", "source_id", "service_path")}
    try:
        root = service_root_in(roots[row["source_id"]], row["service_path"]) if row["source_id"] in roots else None
        if root is None:
            return _failed(row, "invalid_root", retryable=False)
        made = _Service(root, row["source_id"], row["service_path"])
        fields, found = made.fields()
    except Exception as error:                                    # 문구에는 경로나 파일의 글이 섞일 수 있어 종류만 남긴다
        _log.warning("실행 분석이 실패했다(%s)", type(error).__name__)
        return _failed(row, "analysis_failed", retryable=True)
    errors = [_error(row, error["code"], error["path"] and made.in_source(error["path"]), retryable=False) for error in found]
    return {**row, "run_status": "partial_failure" if errors else "success", "fields": fields}, made.evidence, errors


def _failed(row: Item, code: str, *, retryable: bool) -> tuple[Item, list[Item], list[Item]]:
    fields = {name: _field("unknown", reason=code) for name in FIELDS}
    return {**row, "run_status": "failure", "fields": fields}, [], [_error(row, code, None, retryable=retryable)]


def _error(row: Item, code: str, path: str | None, *, retryable: bool) -> Item:
    return {"module": "execution", "target_type": "service", "target_id": row["service_id"], "path": path, "code": code, "retryable": retryable}


def _field(status: str, value: Any = None, candidates: Iterable[Item] = (), refs: Iterable[str] = (), reason: str | None = None) -> Item:
    return {"status": status, "value": value, "candidates": list(candidates), "evidence_refs": list(refs), "reason": reason}


class _Service:
    """서비스 하나의 분석기 결과를 바꾸면서 쓴 근거를 모은다."""

    def __init__(self, root: Path, source_id: str, service_path: str) -> None:
        self.root, self.source_id, self.service_path = root, source_id, service_path
        self.evidence: list[Item] = []
        self._texts: dict[str, str | None] = {}

    def in_source(self, path: str) -> str:
        return posixpath.normpath(posixpath.join(self.service_path, path))

    def fields(self) -> tuple[dict[str, Item], list[Item]]:
        start = analyze_start_command(self.root)
        entry_port, build = analyze_entry_port(self.root, start["field"]), detect_build(self.root)
        script = find_start_script(self.root, start["field"])
        output = find_static_output(self.root, build["fields"]["build_command"], self.service_path)
        errors: list[Item] = []
        for error in (error for result in (start, entry_port, build, script, output) for error in result["errors"]):
            if error not in errors:
                errors.append(error)
        command, entry, port = start["field"], entry_port["fields"]["entry"], entry_port["fields"]["port"]
        fields = {
            "entry": self._convert(entry, self._entry_row, reason=_entry_reason(entry, command, entry_port["errors"])),
            "port": self._convert(self._by_source(port), self._port_row, self._port_value, reason=_port_reason(port, entry, command, entry_port["errors"])),
            "start_command": self._convert(
                {**command, "candidates": [{"value": {"argv": item["argv"], "condition": item["condition"]}, "evidence": item["evidence"]}
                                           for item in command["candidates"]]}, self._start_row),
            "build_tool": self._convert(build["fields"]["build_tool"], _tool_row(build["fields"]["build_command"])),
            "build_command": self._convert(build["fields"]["build_command"], self._build_row(build["fields"]["build_command"]["reason"])),
            "start_script": self._convert(script["field"], self._script_row),
            "output_path": self._convert(output["field"], lambda proof, _value: {"type": proof["type"], "key": proof["key"]}),
        }
        return fields, errors

    def _convert(self, item: Item, row_of: Any, value_of: Any = None, *, reason: str | None = None) -> Item:
        """`row_of(근거, 값)`은 근거의 `type`·`key`(다른 줄을 가리켜야 하면 줄도), `value_of(값, 근거들)`은 새 값이다."""
        def made(value: Any, proofs: list[Item]) -> tuple[Any, list[str]]:
            rows = [{"path": proof["path"], "line_start": proof["line_start"], "line_end": proof["line_end"], **row_of(proof, value)} for proof in proofs]
            new = value if value is None or value_of is None else value_of(value, rows)
            return new, list(dict.fromkeys(self._refer(row) for row in rows))

        value, refs = made(item["value"], item["evidence"])
        candidates = []
        for option in item["candidates"]:
            new, its = made(option["value"], option["evidence"])
            same = next((kept for kept in candidates if kept["value"] == new), None)
            if same is None:
                candidates.append({"value": new, "evidence_refs": its})
            else:
                same["evidence_refs"] = list(dict.fromkeys([*same["evidence_refs"], *its]))
        contradicts = item["status"] == "candidate" and item["reason"] in _CONTRADICTIONS and len(candidates) > 1
        return _field("conflict" if contradicts else item["status"], value, candidates, refs, reason or item["reason"])

    def _refer(self, row: Item) -> str:
        numbered = with_id({**row, "source_id": self.source_id, "path": self.in_source(row["path"])})
        self.evidence.append(numbered)
        return numbered["evidence_id"]

    def _text(self, path: str) -> str:
        if path not in self._texts:
            self._texts[path] = read_service_text(self.root, path)[0]
        return self._texts[path] or ""

    # ---- 근거의 `type`과 `key` ----
    def _start_row(self, proof: Item, _value: Any = None) -> Item:
        return {"type": "run_command", "key": "scripts.start" if proof["path"] == "package.json" else self._instruction(proof)}

    def _instruction(self, proof: Item) -> str | None:
        """Dockerfile에서 그 줄이 시작하는 명령의 이름."""
        line = self._text(proof["path"]).split("\n")[proof["line_start"] - 1:][:1]
        return line[0].split()[0].upper() if line and line[0].split() else None

    def _script_row(self, proof: Item, _value: Any) -> Item:
        row = self._start_row(proof)
        return {**row, "type": "file_copy"} if row["key"] in ("COPY", "ADD") else row

    def _entry_row(self, proof: Item, value: Any) -> Item:
        if proof["path"] in ("Dockerfile", "package.json"):
            return self._start_row(proof)
        named = value.partition(":")[2] if isinstance(value, str) else ""      # `app.main:app`의 `app`
        if not named and proof["path"].endswith((".java", ".kt")):
            return {"type": "server_object", "key": "SpringBootApplication"}
        return {"type": "server_object" if named and makes_server(self._text(proof["path"]), named) else "server_evidence", "key": named or None}

    def _by_source(self, port: Item) -> Item:
        """같은 숫자라도 직접 적은 것과 환경변수마다의 기본값을 다른 후보로 나눈다. 근거에는 무엇이 정했는지(`read`)를 붙인다."""
        def read(proofs: list[Item], number: int | None) -> list[Item]:
            return [{**proof, "read": source} for proof in proofs for source in (
                [None] if proof["path"] in ("Dockerfile", "package.json") else port_sources(self._text(proof["path"]), proof["path"], proof["line_start"], number))]

        candidates = []
        for option in port["candidates"]:
            groups: dict[Any, list[Item]] = {}
            for proof in read(option["evidence"], option["value"]):
                groups.setdefault(proof["read"] and proof["read"][:1], []).append(proof)
            candidates += [{"value": option["value"], "evidence": proofs} for proofs in groups.values()]
        return {**port, "evidence": read(port["evidence"], port["value"]), "candidates": candidates}

    def _port_row(self, proof: Item, _value: Any) -> Item:
        path = proof["path"]
        if path in ("Dockerfile", "package.json"):
            return self._start_row(proof)
        if (read := proof["read"]) is not None:
            return {"type": "environment_reference", "key": read[0], "line_start": read[1], "line_end": read[1]}
        return {"type": "port_setting", "key": "server.port" if path.endswith(_CONFIGS) else "port"}

    @staticmethod
    def _port_value(number: int, rows: list[Item]) -> Item:
        read = next((row for row in rows if row["type"] == "environment_reference"), None)
        return {"default": None, "env_name": None, "effective": number} if read is None else {"default": number, "env_name": read["key"], "effective": None}

    def _build_row(self, reason: str | None) -> Any:
        def row_of(proof: Item, value: Any) -> Item:
            if reason == "runs_source_directly":
                return self._start_row(proof)
            if proof["path"] == "package.json":
                return {"type": "build_command", "key": f"scripts.{self._script(proof, value)}"}
            return {"type": "install_command" if reason == "install_only" else "build_command", "key": "RUN"}
        return row_of

    def _script(self, proof: Item, command: Any) -> str:
        """빌드 명령이 부르는 `package.json`의 스크립트 이름. 명령을 내지 않았으면 근거 줄의 이름을 읽는다."""
        named = script_name(program_argv(shlex.split(command))) if isinstance(command, str) else None
        written = None if named else _KEY_AT_START.match(self._text("package.json").split("\n")[proof["line_start"] - 1])
        return named or (written.group(1) if written else "build")


def _tool_row(build: Item) -> Any:
    """빌드 도구의 근거. `RUN` 한 줄이 빌드 명령의 근거이기도 하면 같은 번호가 되도록 같은 `type`을 쓴다."""
    proofs = [] if build["status"] == "not_applicable" else [*build["evidence"], *(proof for option in build["candidates"] for proof in option["evidence"])]

    def row_of(proof: Item, value: Any) -> Item:
        name = proof["path"]
        if name in _LOCK_FILES:
            return {"type": "lock_file", "key": None}
        if name in _BUILD_FILES:
            return {"type": "build_setting", "key": f"tool.{value}" if name == "pyproject.toml" else None}
        return {"type": "build_command" if proof in proofs else "install_command", "key": "RUN"}
    return row_of


# ---- 이유 ----
def _start_reason(command: Item) -> str:
    """시작 명령을 몰라 진입점과 포트를 보지 못한 이유."""
    if command["reason"] == "no_run_command":
        return "no_start_command"
    return "start_command_unresolved" if command["evidence"] or command["candidates"] else command["reason"]


def _entry_reason(entry: Item, command: Item, errors: list[Item]) -> str | None:
    if entry["reason"] == "no_start_command":
        return _start_reason(command)
    return _unread(errors) if entry["reason"] == "module_not_found" else None


def _port_reason(port: Item, entry: Item, command: Item, errors: list[Item]) -> str | None:
    """포트를 찾지 못했는데 포트를 적는 파일을 읽지 못했으면 그 이유. `uvicorn app:app`은 코드에서 포트를 읽지 않으므로 그대로 둔다."""
    if port["reason"] == "no_start_command":
        return _start_reason(command)
    if port["reason"] not in _NO_PORT:
        return None
    commands = [command["value"]["argv"]] if command["value"] else [item["argv"] for item in command["candidates"]]
    kinds = {command_shape(argv)[0] for argv in commands}
    if "java" in kinds:
        return next((error["code"] for error in errors if _spring_config(error["path"])), None)
    return _unread(errors) if entry["reason"] == "module_not_found" and kinds & {"node", "python"} else None


def _unread(errors: list[Item]) -> str | None:
    """시작 명령이 가리키는 파일을 읽지 못한 이유. 진입점 분석이 여는 나머지 파일은 `Dockerfile`과 Spring 설정뿐이다."""
    return next((error["code"] for error in errors if error["path"] and error["path"] not in _DOCKER_FILES and not _spring_config(error["path"])), None)


def _spring_config(path: str | None) -> bool:
    return path is not None and posixpath.basename(path).startswith("application") and path.endswith(_CONFIGS)
