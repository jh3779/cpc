"""④ 빌드·실행 설정 도구의 모의 응답 (#417 PoC, 팀 합의 ⬜). 저장소를 분석하지 않고 정해 둔 값을 돌려준다.

도구를 부르는 쪽(2안·3안)이 실제 함수가 준비되기 전에 연결을 시험할 때 쓴다. 필드 상태 이름·인자 이름·빌드 값은 임시다."""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

TOOL: dict[str, Any] = {
    "name": "analyze_build_run",
    "description": "서비스 루트의 빌드 도구, 빌드 명령, 시작 명령을 근거와 함께 돌려준다. 저장소의 명령은 읽기만 한다.",
    "parameters": {  # 인자 이름은 임시다. 도구 공통 인자 규칙이 정해지면 맞춘다.
        "type": "object",
        "properties": {"project_root": {"type": "string", "description": "허용된 범위 안의 서비스 루트"}},
        "required": ["project_root"],
        "additionalProperties": False,
    },
}

# 근거의 줄 번호를 확인하기 위한 가짜 예시 파일. 본 실험 사례와 무관하다.
FIXTURES: dict[str, dict[str, str]] = {
    "success": {
        "requirements.txt": "fastapi==0.115.0\nuvicorn==0.30.6\n",
        "Dockerfile": 'FROM python:3.12-slim\nCOPY . .\nRUN pip install -r requirements.txt\nEXPOSE 9000\n'
                      'CMD ["uvicorn", "app.main:app", "--port", "9000"]\n',
    },
    "candidate": {
        "package.json": '{\n  "scripts": {\n    "build": "tsc",\n    "start": "node dist/boot.js"\n  }\n}\n',
        "Dockerfile": 'FROM node:20-alpine\nCOPY . .\nRUN npm ci && npm run build\nCMD ["node", "dist/server.js"]\n',
    },
    "insufficient_evidence": {
        "package.json": '{\n  "name": "sample-api",\n  "dependencies": {"express": "^4.19.2"}\n}\n',
    },
    "partial_failure": {
        "package.json": '{\n  "scripts": {"start": "node server.js"},\n}\n',  # 끝의 쉼표 때문에 파싱 실패
        "Dockerfile": 'FROM node:20-alpine\nCOPY . .\nCMD ["node", "server.js"]\n',
    },
    "lock_file": {  # 어느 줄에도 도구 이름이 없다. 잠금 파일이 있다는 것이 근거다
        "package-lock.json": '{\n  "name": "sample-api",\n  "lockfileVersion": 3\n}\n',
        "package.json": '{\n  "scripts": {\n    "build": "tsc",\n    "start": "node dist/server.js"\n  }\n}\n',
    },
}


def _ev(path: str, start: int, end: int | None = None) -> dict[str, Any]:
    return {"path": path, "line_start": start, "line_end": end or start}


def _field(status: str, value: Any = None, evidence: tuple | list = (), candidates: tuple | list = (),
           reason: str | None = None) -> dict[str, Any]:
    return {"status": status, "value": value, "candidates": list(candidates),
            "evidence": list(evidence), "reason": reason}


def _cmd(argv: list[str], condition: str) -> dict[str, Any]:
    """condition: 어떤 실행 방식에서 쓰는 명령인가."""
    return {"argv": argv, "condition": condition}


def _response(run_status: str, fields: dict[str, Any], errors: tuple | list = ()) -> dict[str, Any]:
    return {"run_status": run_status, "fields": fields, "errors": list(errors)}


RESPONSES: dict[str, dict[str, Any]] = {
    # 모두 판정했다. 설치만 있는 Python은 빌드 명령이 「해당 없음」이다(「미확인」과 다르다).
    "success": _response("success", {
        "build_tool": _field("confirmed", "pip", [_ev("requirements.txt", 1, 2), _ev("Dockerfile", 3)]),
        "build_command": _field("not_applicable", evidence=[_ev("Dockerfile", 3)], reason="install_only"),
        "start_command": _field("confirmed", _cmd(["uvicorn", "app.main:app", "--port", "9000"], "docker"),
                                [_ev("Dockerfile", 5)]),
    }),
    # 실행 방식에 따라 시작 명령이 달라 하나를 고르지 않는다. 분석 자체는 성공이다.
    "candidate": _response("success", {
        "build_tool": _field("confirmed", "npm", [_ev("Dockerfile", 3)]),
        "build_command": _field("confirmed", "npm run build", [_ev("package.json", 3), _ev("Dockerfile", 3)]),
        "start_command": _field("candidate", candidates=[
            {**_cmd(["node", "dist/boot.js"], "package_script"), "evidence": [_ev("package.json", 4)]},
            {**_cmd(["node", "dist/server.js"], "docker"), "evidence": [_ev("Dockerfile", 4)]},
        ], reason="execution_condition_not_selected"),
    }),
    # 분석은 성공했지만 확정할 근거가 없다. 실행 오류가 아니며, 「빌드 불필요」가 아니라 「명령 미확인」이다.
    # `package.json`만으로는 npm·Yarn·pnpm을 가르지 못하므로 빌드 도구도 확정하지 않는다.
    "insufficient_evidence": _response("success", {
        "build_tool": _field("unknown", reason="no_package_manager_evidence"),
        "build_command": _field("unknown", reason="no_build_command"),
        "start_command": _field("unknown", reason="no_run_command"),
    }),
    # 설정 파일 하나를 읽지 못해도 읽은 결과는 남긴다(X-03).
    "partial_failure": _response("partial_failure", {
        "build_tool": _field("unknown", reason="parse_error"),
        "build_command": _field("unknown", reason="parse_error"),
        "start_command": _field("confirmed", _cmd(["node", "server.js"], "docker"), [_ev("Dockerfile", 3)]),
    }, errors=[{"code": "parse_error", "path": "package.json"}]),
    # 잠금 파일은 있는 것만으로 빌드 도구의 근거다. 내용을 읽지 않으므로 근거는 1행을 가리키고, 그 줄에 도구 이름이 없어도 된다.
    "lock_file": _response("success", {
        "build_tool": _field("confirmed", "npm", [_ev("package-lock.json", 1)]),
        "build_command": _field("confirmed", "npm run build", [_ev("package.json", 3)]),
        "start_command": _field("confirmed", _cmd(["node", "dist/server.js"], "package_script"), [_ev("package.json", 4)]),
    }),
    # 분석을 하지 못했다. 「근거 부족(unknown)」과 다르며 필드가 비어 있다.
    "failure": _response("failure", {}, errors=[{"code": "invalid_root", "path": None}]),
}


def mock_analyze_build_run(project_root: str, scenario: str = "success") -> dict[str, Any]:
    """정해 둔 응답의 사본을 돌려준다. `project_root`는 실제 함수와 모양을 맞추려고 받으며 읽지 않는다.

    `scenario`는 시험용이므로 에이전트에게 주는 도구 인자(`TOOL`)에는 넣지 않는다. 없는 이름은 `KeyError`다."""
    return deepcopy(RESPONSES[scenario])


if __name__ == "__main__":
    for name in RESPONSES:
        print(name, json.dumps(mock_analyze_build_run(".", name), ensure_ascii=False))
