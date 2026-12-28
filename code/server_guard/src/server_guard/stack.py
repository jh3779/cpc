"""① 서버 여부·언어·버전·프레임워크 판정(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_stack(project_root) -> {"run_status", "fields": {"is_server", "language", "version", "framework"}, "errors": [{"code", "path"}]}
`errors`가 있으면 run_status는 partial_failure, 서비스 루트가 잘못되면 failure이고 fields는 비어 있다. `run_arm0(..., inspect_stack=analyze_stack)`에 끼운다.

- 언어: 시작 명령의 프로그램과 루트의 선언 파일로 정한다. 다른 런타임의 신호가 섞이면 네 필드를 모두 확정하지 않는다(`mixed_runtimes`).
  `tsconfig.json`이 있으면 javascript·typescript 후보다(`tsconfig_present`). 소스 파일이 없으면 확정하지 않는다.
- 서버 여부: 시작하는 방법이 **모두** 서버를 띄우는 명령(`uvicorn`·`flask run`)이거나, 가리키는 파일에 서버를 띄우는 코드가 있어야 확정한다.
  `node dist/index.js`처럼 빌드 결과를 실행하면 원본으로 보이는 파일을 근거로 단 후보다. 웹 프레임워크를 가져오기만 하거나 의존성만 있으면 후보다. 서버가 아니라고 확정하지는 않는다.
  컨테이너의 그 자리에 다른 파일이 복사될 수 있거나, 명령 앞의 `이름=값`이나 Node가 먼저 읽는 파일(`-r`·`--env-file`)이 있어도 후보다.
  시작 명령이 아예 없으면(`no_run_command`) `app.py` 같은 진입 파일의 코드로 확정한다. 명령이 있는데 해석하지 못했거나(`python a.py && python b.py`·`./start.sh`)
  명령이 적히는 파일을 읽지 못했으면 같은 코드가 있어도 후보다.
- 프레임워크: 진입 파일이 가져오는 것, 없으면 실행 의존성 하나. 개발 의존성만 있거나 둘 이상이면 후보다.
- 버전: 저장소가 선언한 값을 적힌 대로 낸다. 고정한 값과 그것을 받는 범위가 함께 있으면 고정한 값이고, 서로 어긋나면
  후보다. Docker 이미지 태그의 자릿수가 모자라 선언과 맞는지 모르거나(`docker_tag_unverified`) 태그만 있으면 후보다
  (`docker_base_image`, 선언 버전으로 볼지 팀 확정 전 ⬜).

시작 명령은 `start_command`, 진입 파일은 `entry_port`의 판정을 쓴다. 파일은 `read_service_text`로만 읽는다(링크·키 파일 거부, 크기 상한).

확정·후보를 정하는 필드 판정(`stack_fields`)과, 언어마다 근거를 찾는 모듈(`stack_python`·`stack_node`·`stack_java`)로 나눈다.
필드 모듈은 언어 이름을 모르고 `stack_base._Language`의 자리만 부른다.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .analyzer_rules import analyze_rules, is_link_or_reparse_point
from .entry_port import analyze_entry_port
from .poc_fields import SKIPPED_DIRS, field
from .stack_base import _Files, _Way, _candidates
from .stack_fields import _framework, _is_server, _language, _version_field
from .stack_runtime import LANGUAGES, _Runtime
from .start_command import analyze_start_command

__all__ = ["TOOL", "analyze_stack"]

TOOL: dict[str, Any] = {
    "name": "analyze_stack",
    "description": "서비스 루트의 서버 여부·언어·버전·프레임워크를 근거와 함께 돌려준다. 저장소의 명령은 읽기만 한다.",
    "parameters": {
        "type": "object",
        "properties": {"project_root": {"type": "string", "description": "허용된 범위 안의 서비스 루트"}},
        "required": ["project_root"],
        "additionalProperties": False,
    },
}


def _lower(item: dict[str, Any], reason: str) -> dict[str, Any]:
    return item if item["status"] != "confirmed" else _candidates({item["value"]: item["evidence"]}, reason)


def analyze_stack(project_root: str | Path) -> dict[str, Any]:
    """도구 `analyze_stack`의 응답. 루트가 허용 범위 안인지는 부르는 쪽이 확인해야 한다."""
    root = Path(project_root)
    if not root.is_dir() or is_link_or_reparse_point(root.lstat()):
        return {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    root = root.resolve()
    start = analyze_start_command(root)
    errors = list(start["errors"])
    files = _Files(root, errors)
    runtime = _Runtime(files, start)

    language = LANGUAGES.get(runtime.name or "")
    if language is None:
        names = [name for name in runtime.names if name in LANGUAGES]
        reason = "mixed_runtimes" if names else "unsupported_runtime" if runtime.names else "no_runtime_evidence"
        fields = {name: field("unknown", reason=reason) for name in ("is_server", "language", "version", "framework")}
        if names:
            fields["language"] = _language(files, runtime)
        return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}

    ways: list[_Way] = []
    for argv, condition, proof in runtime.commands:              # 방법마다 따로 묻는다. 합친 결과에는 진입점을 못 찾은 명령이 드러나지 않는다
        result = analyze_entry_port(root, field("confirmed", {"argv": argv, "condition": condition}, proof))
        errors += [item for item in result["errors"] if item not in errors]
        ways.append(_Way(argv, proof, result["fields"]["entry"]))
    guessed = static = None
    profile = analyze_rules(root, read_pep621=True, skip_dirs=SKIPPED_DIRS)    # 시작 명령을 모를 때만 흔한 진입 파일 이름으로 찾는다
    if not ways and profile.kind == "web_app" and profile.runtime == runtime.name:
        guessed = profile.entry
    elif profile.kind == "static_site" and profile.entry != "unknown":
        static = profile.entry
    sources = [path for way in ways for path in (way.path or way.module_path,) if path] or ([guessed] if guessed else [])
    framework = _framework(files, language, sources)
    fields = {
        "is_server": _is_server(files, runtime, language, ways, guessed, framework, static),
        "language": _language(files, runtime),
        "version": _version_field(files, language),
        "framework": framework,
    }
    if runtime.lowered:
        fields = {name: _lower(item, runtime.lowered) for name, item in fields.items()}
    return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}
