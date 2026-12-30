"""#417 PoC 2안(에이전트 하나) 실행기.

run_arm2(case_dir, *, case_id, commit, service_root=".", budget, model, synthetic_confirmed, build, inspect_env, inspect_stack, ...) -> record

- 에이전트 하나가 필드 11개를 모두 맡아 분석 도구 네 개와 파일 도구를 쓴다. 답 검사와 멈추는 조건은 `agent_run.run_agent`에 있다.
- `build`·`inspect_env`·`inspect_stack`에는 0안(`run_arm0`)에 넘긴 것과 **같은 함수**를 넘긴다. 그래야 방식끼리 비교할 수 있다.
- 기록은 `docs/02_technical-design/PoC-결과기록-형식-20261224.md`를 따르고 `poc_runner.write_record`로 저장한다. 사례마다 새 프로세스와 새 `budget`으로 부른다.
- 지시문의 순서·오류 안내·상태·②④의 필드 설명은 3안의 역할 지시문(`poc_role_prompts`)을 그대로 쓴다. ①③의 설명은 여기에 있다.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import poc_role_prompts as prompts
from .agent_run import run_agent
from .poc_agent_tools import Part, analysis_tools, file_tools
from .poc_fields import FIELD_NAMES
from .poc_measure import measure
from .service_root import service_root_in

__all__ = ["ENV_DB_DUTY", "INSTRUCTIONS", "STACK_DUTY", "run_arm2"]

STACK_DUTY = """
담당 필드
- is_server: 시작 명령으로 띄우면 요청을 기다리는 서버인지(true/false). 웹 프레임워크를 가져오거나 의존성에 적은 것만으로는 candidate다.
  서버를 띄우는 명령(uvicorn, flask run)이나, 시작 파일에서 실제로 실행되는 서버 시작 코드가 있어야 confirmed다.
- language: python, javascript, typescript, java, kotlin 중 하나. c++와 rust는 confirmed로 적지 않고 candidate로만 적는다. 저장소의 언어가 이 일곱이 아니면 unknown이다.
  시작 명령과 선언 파일이 서로 다른 런타임을 가리키면 candidate다.
  tsconfig.json이 있으면 javascript와 typescript를 candidate로 둔다.
- version: 저장소가 선언한 언어 버전을 적힌 대로 쓴다(.python-version, engines.node, requires-python, Gradle·Maven 설정).
  Docker 이미지 태그만 있거나 선언끼리 어긋나면 candidate다. 프레임워크의 버전이 아니다.
- framework: 시작 파일이 가져오는 웹 프레임워크의 이름(소문자, 예: fastapi, express. Spring Boot는 spring).
  개발 의존성에만 있거나 둘 이상이면 candidate다.
이 네 필드에는 not_applicable을 쓰지 않는다.
"""

ENV_DB_DUTY = """
담당 필드
- env_names: 코드와 설정이 읽는 환경변수의 이름 목록. 값과 기본값은 적지 않는다. candidate면 candidates의 value 하나에 이름 하나를 담는다.
  테스트와 빌드 산출물 폴더의 코드는 세지 않는다. 이름을 알 수 없는 접근(process.env[key])이 있거나 읽지 못한 파일이 있으면 confirmed로 두지 않는다.
  설정 클래스(pydantic BaseSettings나 그것을 물려받은 클래스)의 필드도 환경변수로 센다. 물려받은 필드와 설정은 부모 클래스에서 확인한다.
  이 이름은 env_prefix를 앞에 붙여 대문자로 적는다(env_prefix가 app_이면 port는 APP_PORT). 별칭(alias, validation_alias)이 있으면
  접두사 없이 별칭을 쓴다. 별칭과 case_sensitive=True인 클래스의 이름, 코드가 직접 읽는 이름은 코드에 적힌 대소문자를 그대로 둔다.
  분석 도구나 규칙 결과의 이유가 settings_class면 도구가 필드 이름을 찾지 않은 것이다. 설정 클래스를 읽어 이름을 모두 확인해야 confirmed다.
  이유가 no_signal이고 설정 클래스도 없으면 빈 목록([])으로 confirmed다. 근거에는 확인한 시작 파일의 줄을 적는다.
  이유가 unread_kotlin이면 도구가 .kt 파일을 읽지 않은 것이다. .kt 파일까지 확인해 읽는 이름이 없을 때만 빈 목록으로 confirmed다.
- db_candidates: 서비스가 쓰는 DB의 소문자 이름(예: postgres, mysql, mongodb, redis). candidates의 value 하나에 DB 하나를 담는다.
  드라이버를 의존성에 적은 것만으로는 candidate다. 실제로 연결하는 코드나 설정이 있어야 confirmed다.
  PostgreSQL은 postgres로 적는다. 찾지 못했으면 unknown이다.
이 두 필드에는 not_applicable을 쓰지 않는다.
"""


def _instructions() -> str:
    """역할 지시문에서 「한 역할만」과 「분석 도구 하나」를 바꾼 것. 나머지 안내는 3안과 글자까지 같다."""
    duties = (STACK_DUTY, prompts.ENTRY_PORT_DUTY, ENV_DB_DUTY, prompts.BUILD_RUN_DUTY)
    duty = "\n담당 필드" + "".join(part.replace("\n담당 필드", "") for part in duties)
    text = prompts.compose_instructions("analyze_stack", duty)
    for old, new in (
        ("너는 저장소 분석에서 한 역할만 맡는다. 담당 필드만 답하고 다른 필드는 답하지 않는다.",
         f"너는 저장소 분석의 필드 {len(FIELD_NAMES)}개를 모두 맡는다. 아래 담당 필드를 빠짐없이 답한다."),
        ('분석 도구 `analyze_stack`을 {"project_root": "."}로 한 번 부른다.',
         '분석 도구 `analyze_stack`·`analyze_entry_port`·`analyze_env_db`·`analyze_build_run`을 각각 {"project_root": "."}로 한 번씩 부른다.'),
    ):
        if text.count(old) != 1:
            raise ValueError("역할 지시문이 바뀌어 2안의 지시문을 만들 수 없습니다")
        text = text.replace(old, new)
    return text


INSTRUCTIONS = _instructions()


def run_arm2(case_dir: str | Path, *, case_id: str, commit: str, budget: Any, model: str, synthetic_confirmed: bool, service_root: str | Path = ".",
             build: Part | None = None, inspect_env: Part | None = None, inspect_stack: Part | None = None, max_calls: int | None = None,
             audit_path: str | None = None, max_output_tokens: int | None = None) -> dict[str, Any]:
    tools = [*analysis_tools(build=build, inspect_env=inspect_env, inspect_stack=inspect_stack).values(), *file_tools()]
    result, measurements = measure(
        run_agent, None, instructions=INSTRUCTIONS, fields=FIELD_NAMES, tools=tools, service_root=service_root, case_dir=case_dir, budget=budget,
        model=model, synthetic_confirmed=synthetic_confirmed, max_calls=max_calls, audit_path=audit_path, max_output_tokens=max_output_tokens)
    root = service_root_in(case_dir, service_root)
    return {"schema_version": "draft-1", "case_id": case_id, "arm": 2, "commit": commit,
            "service_root": None if root is None else root.relative_to(os.path.realpath(case_dir)).as_posix(), "rule_version": commit,
            "model_config": model, "run_status": result["run_status"], "stop_reason": result["stop_reason"], "errors": result["errors"],
            "fields": result["fields"], "measurements": {**measurements, "modules": result["modules"], "github_api_calls": 0},     # 로컬 폴더만 읽는다
            "usage": _case_usage(result["usage"]), "llm_calls": result["llm_calls"]}


def _case_usage(usage: dict[str, Any]) -> dict[str, Any]:
    """사례 합계. 읽을 수 없는 감사 줄은 어느 호출인지 모르므로 호출 수에 한 번 더하고 토큰·비용은 null로 둔다(#459)."""
    usage = dict(usage)
    bad_lines = usage.pop("unreadable_audit_lines")
    if bad_lines and usage["calls"] is not None:                 # 요청 수를 셀 수 없으면 합계는 이미 모두 null이다
        usage.update(calls=usage["calls"] + bad_lines, unmeasured_calls=usage["unmeasured_calls"] + bad_lines,
                     input_tokens=None, output_tokens=None, cost_usd=None)
    return usage
