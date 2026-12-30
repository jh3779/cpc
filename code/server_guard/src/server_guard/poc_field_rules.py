"""#417 PoC에서 LLM에 주는 필드별 기준. 1안(`poc_runner`)이 묻는 필드의 것만 골라 쓴다(팀 합의 ⬜).

field_rules(names) -> str     상태의 뜻과, 고른 필드의 값 표기·확정 기준

- 방식마다 기준이 다르면 지시문의 차이가 모델의 차이처럼 보인다. 예를 들어 DB를 `PostgreSQL`로 적으면 찾고도 틀린 확정이 된다.
- 상태의 뜻과 ②·④ 필드는 3안의 역할 지시문(`poc_role_prompts`)에서 **꺼내 쓴다**. 그 글을 고치면 여기도 함께 바뀐다.
- ①·③ 필드는 여기에 둔다.
"""
from __future__ import annotations

import re
from collections.abc import Collection

from .poc_fields import FIELD_NAMES
from .poc_role_prompts import ROLE_INSTRUCTIONS

__all__ = ["ENV_DB_DUTY", "STACK_DUTY", "field_rules"]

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

# `- 이름: …`과 그 아래 들여 쓴 줄. 필드 이름이 아닌 `- confirmed: …` 같은 줄은 고를 때 빠진다
_ITEM = re.compile(r"^- (\w+): .*\n(?:[ ]+.*\n)*", re.MULTILINE)


def _status_rules(instructions: str) -> str:
    start, end = instructions.index("\n상태\n"), instructions.index("\n담당 필드\n")
    return instructions[start:end].strip("\n") + "\n"


_STATUS = _status_rules(ROLE_INSTRUCTIONS["entrypoint"])
_RULES = {found[1]: found[0] for duty in (STACK_DUTY, ENV_DB_DUTY, *ROLE_INSTRUCTIONS.values()) for found in _ITEM.finditer(duty)
          if found[1] in FIELD_NAMES}


def field_rules(names: Collection[str]) -> str:
    return _STATUS + "\n필드 기준\n" + "".join(_RULES[name] for name in FIELD_NAMES if name in names)
