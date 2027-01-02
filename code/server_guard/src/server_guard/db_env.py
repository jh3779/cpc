"""③ DB·환경변수 분석 도구(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_env_db(project_root) -> {"run_status", "fields": {"env_names", "db_candidates"}, "errors": [{"code", "path"}]}

약속:
- 저장소의 파일은 읽기만 한다. `.env*` 같은 비밀 파일은 열지 않는다. 링크·하드링크 파일도 읽지 않는다(`read_safe_bytes`).
- 서비스 루트 자체가 링크(심볼릭 링크·정션)면 `invalid_root`로 거절한다.
- 루트가 허용 범위 안인지(상위 폴더의 링크 포함)는 부르는 쪽이 확인한다. 여기서는 마지막 폴더만 본다.
- 파일·폴더 상한에 걸리면 `explore_limit`, 읽지 못한 폴더는 `unreadable`로 남기고 `partial_failure`로 답한다.
- 오류는 `{"code", "path"}`로 남긴다(가리킬 파일이 없으면 `path`는 `None`). 코드 이름은 도구 공통 규칙 초안(#483, 확정 전)을 따른다.
- 환경변수는 **이름만** 돌려준다. 값과 기본값은 결과 어디에도 넣지 않는다.
- DB는 후보와 근거를 모두 남긴다. 아래 네 가지를 모두 만족할 때만 `db_candidates`를 확정한다. 확정이어도 이름은 `candidates`에 담고 `value`는 비운다.
  - 찾은 DB마다 실제로 연결하는 코드나 설정이 있다(`poc_db_evidence.connects`). 드라이버 선언만 있으면 후보다(`declared_dependency_only`).
  - redis를 뺀 DB가 하나 이하다. 둘 이상이면 후보다(`multiple_datastores`). redis는 다른 DB 옆에 캐시로 함께 쓰는 일이 많아 세지 않는다.
  - DB 종류가 환경변수의 기본값으로만 적힌 것이 아니다(`env_default`). Python에서 환경변수로 갈라지는 `if`나 조건식(`… if … else …`, `and`, `or`) 안에서만 연결해도 같다.
    `DATABASE_URL`처럼 종류를 알 수 없는 주소를 환경변수로 읽는 파일에서는, 글자로 적은 접속 주소를 모두 바뀔 수 있는 값으로 본다. `application-local.yml`이나 `on-profile`처럼 환경을 골라야 쓰는 설정에만 있어도 후보다(`execution_condition_not_selected`).
  - 봐야 할 파일을 모두 읽었다(`incomplete_scan`).
- 탐색이 잘렸거나 환경변수를 볼 폴더·파일을 읽지 못했으면 `env_names`를 확정하지 않는다. 찾은 이름이 있으면 `candidate`, 없으면 `unknown`이고 이유는 `incomplete_scan`이다.
- 이름을 읽을 수 없는 접근(`os.getenv(f"P_{x}")`, `process.env[key]`)이 있으면 `env_names`를 확정하지 않는다. 이유는 `dynamic_name`이다.
- Spring의 `${이름}`은 설정 파일이 값을 줄 수도 있다. 같은 이름이 설정 파일의 `${…}` 밖에도 나오고 코드가 환경변수로 직접 읽지도 않으면 `env_names`를 확정하지 않는다. 이유는 `config_key`다. `application`·`bootstrap`이 아닌 설정 파일이 주는 값은 가리지 못한다.
- YAML 설정에 여러 줄 글(`|`·`>`)이나 한 줄에서 짝이 맞지 않는 따옴표가 있으면 `#` 뒤가 글인지 주석인지 가리지 않는다. `#` 뒤에만 나오는 `${이름}`이 있으면 `env_names`를 확정하지 않는다. 이유는 `dynamic_name`이다. 설정 파일이 값을 주는 이름인지도 `#` 뒤까지 보고 정한다.
- 시작 명령이 가리키는 셸 스크립트가 읽는 환경변수도 넣는다(`start_scripts`). 가리키는 근거가 없는 `.sh`는 읽지 않는다.
  스크립트를 저장소에서 찾지 못했거나 그 스크립트가 다른 스크립트를 부르면 `env_names`를 확정하지 않는다. 이유는 `incomplete_scan`이다.
- 다른 명령의 인자로만 나온 스크립트(`cat info.sh`, `gosu app start.sh`)는 실행되는지 알 수 없다. 거기에만 있는 이름이 있으면 `env_names`를 확정하지 않는다. 이유는 `execution_condition_not_selected`다.
- `Dockerfile.prod`처럼 옆에 있는 `Dockerfile.*`의 시작 스크립트도 본다. 어느 파일로 띄우는지 알 수 없어, 거기에만 있는 이름이 있으면 `env_names`를 확정하지 않는다. 이유는 `execution_condition_not_selected`다.
- 신호가 없으면 `unknown`이다. 못 찾은 것이지 없다고 확인한 것이 아니다.
- `pydantic` 설정 클래스(`BaseSettings`와 그것을 물려받은 클래스)가 있으면 `env_names`를 확정하지 않는다. 필드 이름은 찾지 않으므로 이유만 `settings_class`로 알린다.
- Kotlin(`.kt`)에서는 `System.getenv("이름")`, `System.getenv()["이름"]`·`System.getenv().get("이름")`, `@Value("\\${이름}")`를 읽는다. 주석과 문자열 안은 읽지 않고, 문자열에 끼운 `${…}` 안의 코드는 읽는다.
  `\\`로 막지 않은 `$`가 있는 `@Value`와 이름을 글자로 적지 않은 접근은 이름을 읽을 수 없는 접근이다(`dynamic_name`). 빌드 스크립트(`.kts`)는 읽지 않는다. DB는 Kotlin 코드에서 찾지 않고, 읽지 못한 `.kt`가 있어도 DB의 확정은 막지 않는다.
- 응답 모양은 `build_run_mock`(④)과 같고, 결과 기록 형식(docs/02_technical-design/PoC-결과기록-형식-20261224.md)을 따른다.
- `test`·`build`·`dist`·`target` 같은 폴더는 서비스 실행에 쓰는 코드가 아니라고 보고 건너뛴다(②와 같은 목록).
- 탐색 상한은 이 도구가 읽는 파일 2,000개와 폴더 2,000개다. 이미지·문서와 건너뛰는 폴더는 세지 않는다.
- DB를 놓치는 모양: DB 이름이 없는 연결(`create_engine(url)`), Kotlin 코드, `docker-compose.yml`, `config/config.json`(Sequelize), 직접 만든 연결 함수.
- 시험 파일(`test_*.py`, `*.spec.ts`)과 예제·문서 폴더의 DB는 세지 않는다.
- DB를 잘못 확정할 수 있는 모양: JS·Java에서 환경변수로 갈라지는 `if` 안의 연결 함수, `BaseSettings`를 다른 파일을 거쳐 물려받은 클래스의 기본값, 서비스가 실행하지 않는 보조 스크립트의 연결.
- 확정하지 않는 것: JS 템플릿 문자열 안의 `process.env`.
- 놓치는 모양: `import os as o`의 `o.getenv`, `"X" in os.environ`, `process?.env?.X`, `import.meta.env.X`, `globalThis.process.env.X`(앞에 점이 붙은 `process`는 자체 설정 객체일 수 있어 읽지 않는다).
- Kotlin에서는 `val env = System.getenv()` 뒤의 `env["X"]`(이름은 놓치고, 목록을 확정하지 않는다), Ktor의 `environment.config`, dotenv 같은 라이브러리로 읽는 이름, `@field:[Value(…) …]`처럼 대괄호로 묶은 표기를 놓친다.
- Java에서는 `environment.getProperty("X")`와, 설정 파일에 없이 환경변수로만 주는 점 있는 키(`@Value("${a.b}")`)도 놓친다.
- 환경 전체를 읽는 `os.environ.items()`·`dict(os.environ)`·`Object.keys(process.env)`는 이름을 알 수 없는데도 확정을 막지 않는다.
- 덜 확정하는 모양: 여러 줄 글이나 짝이 맞지 않는 따옴표가 있는 YAML에서 다른 줄의 따옴표 안에 `# ${이름}`이 있으면 `env_names`가 `candidate`로 내려가고, 그 이름은 후보에서도 빠진다.
- 덜 확정하는 모양: YAML의 작은따옴표 안에 `\\u0041`처럼 적은 설정 이름을 `A`로 바꿔 읽어 `env_names`가 `candidate`로 내려갈 수 있다.
"""
from __future__ import annotations

import ast
import json
import os
import re
import stat
import tomllib
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from .analyzer_llm import UnsafeFile, read_safe_bytes
from .analyzer_rules import (
    C_BLOCK_COMMENT, DB_ENGINE_MARKERS, IGNORED_DIR_NAMES, JAVA_DB_ENGINE_MARKERS, JAVA_DEP_FILES, JAVA_NOSQL_MARKERS,
    MAVEN_NON_PROJECT_BLOCKS, MAX_DIRS, NODE_ONLY_DB_MARKERS, XML_COMMENT, blank_matches,
    is_secret_file, java_runtime_dependencies, mask_js_noncode, package_name, pep621_dependencies, rel,
)
from .poc_db_evidence import connects, without_comments
from .start_scripts import find_start_scripts, shell_env

MAX_READ_FILES = 2000                                                    # 읽을 파일 수 상한. ②의 `MAX_SOURCE_FILES`에 맞췄다
# `IGNORED_DIR_NAMES`(`.git`·`node_modules`·가상환경) 밖에 더 건너뛰는 폴더. #462 `entry_port`의 목록에 맞췄다.
_SKIPPED_DIRS = frozenset({"target", "build", "dist", ".gradle", ".idea", "test", "tests"})
_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
_DB_FILES = ("requirements.txt", "pyproject.toml", "pipfile", "package.json", *JAVA_DEP_FILES)
_JS_ENV = re.compile(r"""(?<![\w$])process\s*\.\s*env(?:\s*\.\s*([A-Za-z_]\w*)|\s*\[\s*(['"])([A-Za-z_]\w*)\2\s*\])""")
_JS_ENV_DESTRUCTURE = re.compile(r"\{([^{}]*)\}\s*=\s*process\s*\.\s*env(?![\w$]|\s*[.\[])")
_JS_ENV_INDEX = re.compile(r"(?<![\w$])process\s*\.\s*env\s*\[")
_JS_ENV_HEAD = re.compile(r"process\s*\.\s*env")                    # 주석·문자열 안이 아닌지 가린 글에서 다시 본다
_JAVA_ENV_CALL = re.compile(r"(?<![\w$])System\s*\.\s*getenv\s*\((?!\s*\))")
_JAVA_ENV_HEAD = re.compile(r"System\s*\.\s*getenv")
_JAVA_ENV = re.compile(r'''(?<![\w$])System\s*\.\s*getenv\s*\(\s*"([A-Za-z_]\w*)"\s*\)''')
# Spring의 `@Value(...)`. 괄호가 없거나 `value` 말고 다른 인자만 있는 것(Lombok의 `@Value`)은 뺀다
_JAVA_VALUE = re.compile(r"@(?:org\.springframework\.beans\.factory\.annotation\.)?Value\s*\((?!\s*(?!value\b)\w+\s*=(?!=))\s*(?:value\s*=\s*)?")
_JAVA_VALUE_TEXT = re.compile(r'"((?:[^"\\\n]|\\.)*)"\s*\)')
_KOTLIN_VALUE_TEXT = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
# Kotlin. `System.getenv()["X"]`·`System.getenv().get("X")`와 `@param:Value`처럼 자리를 적은 표기가 더 있다
_KOTLIN_ENV_MAP = re.compile(r"(?<![\w$])System\s*\.\s*getenv\s*\(\s*\)\s*(?:!!\s*)?(?:\[|\??\.\s*(?:get|getValue|getOrDefault|getOrElse)\s*\()")
# 환경 전체를 받는 `val env = System.getenv()`. 뒤에서 읽는 이름을 알 수 없다
_KOTLIN_ENV_ALL = re.compile(r"(?<![\w$])System\s*\.\s*getenv\s*\(\s*\)(?!\s*(?:!!\s*)?(?:\[|\??\.\s*(?:get|getValue|getOrDefault|getOrElse)\s*\())")
_KOTLIN_ENV_KEY = re.compile(r'\s*"([A-Za-z_]\w*)"')
_KOTLIN_VALUE = re.compile(_JAVA_VALUE.pattern.replace("@", r"@(?:(?:param|field|get|set|property|setparam)\s*:\s*)?", 1))
_KOTLIN_TEMPLATE = re.compile(r"(?<!\\)(?:\\\\)*\$[{A-Za-z_]")                # `\\`로 막지 않은 `$`. 값을 끼워 넣는 자리다
_KOTLIN_CODE = re.compile(r"""//[^\n]*|/\*|\"\"\"|"|'(?:\\u[0-9A-Fa-f]{4}|\\.|[^'\\\n])'|[{}]""")
_SPACES = re.compile(r"\s*")
_KOTLIN_COMMENT = re.compile(r"/\*|\*/")
_KOTLIN_STRING = re.compile(r'"|\$\{|\\.|\n')
_KOTLIN_RAW_STRING = re.compile(r'"""+|\$\{')
_SPRING_CONFIG = re.compile(r"^(?:application|bootstrap)(?:-[\w.-]+)?\.(?:properties|ya?ml)$")
_SPRING_NAME = re.compile(r"\b[A-Z_][A-Z0-9_]*\b")
_SPRING_ESCAPE = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|\n[ \t\f]*)?")          # 다음 줄로 이은 자리, `\u0041`, 그 밖의 역슬래시
_YAML_COMMENT = re.compile(r"""^((?:[^"']|"(?:\\.|[^"\\])*"|'[^']*')*?)(?<!\S)#.*""")       # 따옴표 안의 `#`는 주석이 아니다
# 한 줄 안에서 열고 닫은 따옴표 글
_YAML_QUOTED = re.compile(r"""(?<![^\s\[{,:])(?:"(?:\\.|[^"\\])*"|'(?:[^']|'')*')(?=\s*(?:[,\]}:]|$))""")
_YAML_OPEN = re.compile(r"""["']|(?<!\S)[|>][-+\d]*\s*$""")                  # 짝이 맞지 않는 따옴표나 여러 줄 글의 시작
_YAML_ESCAPE = re.compile(r"\\(?:x([0-9A-Fa-f]{2})|u([0-9A-Fa-f]{4})|U(000[0-9A-Fa-f]{5})|\n[ \t]*)")
_SPRING_PLACEHOLDER = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?=[:}])")     # 점이 있는 이름은 다른 설정 키 참조라 뺀다

_PY_MARKERS = {**{m: e for e, ms in DB_ENGINE_MARKERS.items() for m in ms if m != "mysql2"},
               "redis": "redis", "pymongo": "mongodb", "motor": "mongodb", "aiosqlite": "sqlite"}
_NODE_MARKERS = {**{m: e for e, ms in NODE_ONLY_DB_MARKERS.items() for m in ms},
                 "mysql": "mysql", "mysql2": "mysql", "redis": "redis", "ioredis": "redis",
                 "mongodb": "mongodb", "mongoose": "mongodb", "sqlite3": "sqlite", "better-sqlite3": "sqlite"}
_JAVA_MARKERS = {**{coord: engine for engine, coords in JAVA_DB_ENGINE_MARKERS.items() for coord in coords},
                 **{(group, artifact): "mongodb" if "mongo" in artifact else "redis" for group, artifact in JAVA_NOSQL_MARKERS},
                 ("com.h2database", "h2"): "h2", ("org.xerial", "sqlite-jdbc"): "sqlite"}

# 연결을 찾아볼 DB와, 파일에 이 가운데 하나라도 있을 때만 자세히 볼 낱말
_DB_WORDS = {"postgres": ("postgres", "pg"), "mysql": ("mysql", "mariadb"), "mongodb": ("mongo", "motor"), "redis": ("redis", "jedis"),
             "sqlite": ("sqlite",), "h2": ("h2",), "oracle": ("oracle",), "sqlserver": ("sqlserver", "mssql")}
# 주소의 앞부분이나 설정값에 적는 이름 → DB
_DB_NAMES = {"postgres": "postgres", "postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "mongodb": "mongodb", "redis": "redis",
             "rediss": "redis", "sqlite": "sqlite", "sqlite3": "sqlite", "h2": "h2", "oracle": "oracle", "sqlserver": "sqlserver", "mssql": "sqlserver"}
_DB_TEXT = re.compile(r"(?:jdbc:|django\.db\.backends\.)?([a-z][a-z0-9]*)(?:\+\w+)*(?::.*)?", re.DOTALL)
_OTHER_SETTING = re.compile(r"user|pass|pw|host|(?<!driver)name", re.IGNORECASE)      # 종류 이름과 같은 글자가 와도 DB의 종류가 아닌 설정
_TEST_FILE = re.compile(r"^(?:test_.*|.*_test|conftest)\.py$|\.(?:spec|test|e2e-spec)\.[cm]?[jt]sx?$|Tests?\.java$")
_EXAMPLE_DIRS = frozenset({"example", "examples", "sample", "samples", "doc", "docs"})
_PROFILE_CONFIG = re.compile(r"^(?:application|bootstrap)-", re.IGNORECASE)     # `application-local.yml`. 환경을 골라야 쓴다
_PROFILE_PART = re.compile(r"^[^#!\n]*\bon-profile\b|^[ \t]+profiles:[ \t]*[\w\"'!]", re.MULTILINE)      # 한 파일 안에서 환경별로 나눈 설정
_ENV_READ = re.compile(r"environ\b|getenv|get_env|process\.env|BaseSettings|(?<![\w.])(?:env|config)\(")
_ANY_DB_ADDRESS = re.compile(r"(?<![A-Za-z])(?:DATABASE|DB|SQL)_?(?:URL|URI|DSN)(?![A-Za-z])", re.IGNORECASE)      # 종류를 알 수 없는 주소의 이름
_ADDRESS_TEXT = re.compile(r"""(?P<quote>["'`])(?P<value>(?:jdbc:)?[A-Za-z][A-Za-z0-9]*(?:\+\w+)*:[^"'`\s]*)(?P=quote)""")
# JS·Java·Spring 설정에서 환경변수가 없을 때 쓰는 값
_TEXT_DEFAULTS = (
    re.compile(r"""process\.env(?:\.\w+|\[[^\]\n]+\])\s*(?:\|\||\?\?)\s*(?P<quote>["'`])(?P<value>[^"'`\n]*)(?P=quote)"""),
    re.compile(r"""process\.env[^;\n?]{0,200}\?(?![?.])[^;\n"'`]{0,200}(?P<quote>["'`])(?P<value>[^"'`\n]*)(?P=quote)"""),
    re.compile(r"""process\.env[^;\n?]{0,200}\?(?![?.])[^;\n]{0,300}:\s{0,9}(?P<quote>["'`])(?P<value>[^"'`\n]*)(?P=quote)"""),
    re.compile(r"""\.default\(\s*(?P<quote>["'`])(?P<value>[^"'`\n]*)(?P=quote)"""),                                  # Joi·zod·convict의 기본값
    re.compile(r"""\.(?:get|getOrDefault|getProperty)\(\s*["'][\w.-]+["']\s*,\s*(?P<quote>["'])(?P<value>[^"'\n]*)(?P=quote)"""),
    re.compile(r"""\$\{[\w.-]+:(?P<value>(?:[^{}\n]|\$\{[^{}\n]{0,200}\}){0,300})\}"""),
)

TOOL: dict[str, Any] = {
    "name": "analyze_env_db",
    "description": "서비스 루트에서 쓰는 환경변수 이름과 DB 후보를 근거와 함께 돌려준다. 환경변수 값은 읽어도 돌려주지 않는다.",
    "parameters": {
        "type": "object",
        "properties": {"project_root": {"type": "string", "description": "허용된 범위 안의 서비스 루트"}},
        "required": ["project_root"],
        "additionalProperties": False,
    },
}


def analyze_env_db(project_root: str | Path) -> dict[str, Any]:
    """`env_names`, `db_candidates` 두 필드를 돌려준다. 서비스 루트가 폴더가 아니거나 링크면 필드 없이 실패로 끝낸다."""
    if not _is_plain_dir(Path(project_root)):
        return _response("failure", {}, [{"code": "invalid_root", "path": None}])
    root = Path(project_root).resolve()

    errors: list[dict[str, Any]] = []
    paths, truncated, unreadable = _collect(root)
    if truncated:                                                        # `.kt`만 상한을 넘었으면 그 파일을 적는다
        errors.append({"code": "explore_limit", "path": truncated if isinstance(truncated, str) else None})
    errors += [{"code": "unreadable", "path": path} for path in unreadable]
    fields = {
        "env_names": _find_env_names(root, paths, errors),
        "db_candidates": _find_db_candidates(root, paths, errors),
    }
    return _response("partial_failure" if errors else "success", fields, errors)


def _is_plain_dir(path: Path) -> bool:
    """링크가 아닌 진짜 폴더인가. `resolve()` 뒤에는 링크였는지 알 수 없어 그 전에 본다."""
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return False
    junction = getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    return stat.S_ISDIR(info.st_mode) and not junction


def _is_wanted(name: str) -> bool:
    """이 도구가 읽는 파일인가(소문자 파일 이름). 탐색 상한은 이 파일들만 센다. 비밀 이름(`.env.local.py`)은 열지 않으므로 뺀다."""
    if is_secret_file(name):
        return False
    return name.endswith((".py", ".java", ".kt", ".prisma", *_JS_SUFFIXES)) or name in _DB_FILES or _SPRING_CONFIG.match(name) is not None


def _collect(root: Path) -> tuple[list[Path], bool | str, list[str]]:
    """(읽을 파일, 상한에 걸렸는지, 열지 못한 폴더). `.kt`는 따로 세고, `.kt`만 넘쳤으면 두 번째 값은 넘친 첫 파일이다. 얕은 폴더부터 보고, 링크 폴더와 건너뛸 폴더에는 들어가지 않는다."""
    found: list[Path] = []
    unreadable: list[str] = []
    queue, seen = [root], 0
    kotlin, over = 0, ""
    while seen < len(queue):
        if seen >= MAX_DIRS:
            return found, True, unreadable
        current = queue[seen]
        seen += 1
        try:
            with os.scandir(current) as entries:
                children = sorted(entries, key=lambda e: e.name.lower())
        except OSError:
            unreadable.append(rel(root, current))
            continue
        for entry in children:
            child = Path(entry.path)
            if _is_plain_dir(child):
                if entry.name not in IGNORED_DIR_NAMES and entry.name not in _SKIPPED_DIRS:
                    queue.append(child)
            elif _is_wanted(entry.name.lower()) and _is_file(entry):
                if entry.name.lower().endswith(".kt"):                   # DB 쪽 파일을 밀어내지 않게 따로 센다
                    if kotlin >= MAX_READ_FILES:
                        over = over or rel(root, child)
                        continue
                    kotlin += 1
                elif len(found) - kotlin >= MAX_READ_FILES:
                    return found, True, unreadable
                found.append(child)
    return found, over or False, unreadable


def _is_file(entry: os.DirEntry[str]) -> bool:
    """파일인가. 링크된 파일도 넣는다(`read_safe_bytes`가 거절하고 이유를 남긴다)."""
    try:
        return entry.is_file()
    except OSError:
        return False


def _find_env_names(root: Path, paths: list[Path], errors: list[dict[str, Any]]) -> dict[str, Any]:
    """C-02: `os.getenv`·`os.environ`·`process.env`·`System.getenv`·Java와 Kotlin의 `@Value`·Spring 설정의 `${이름}`·시작 스크립트에서 이름을 모은다."""
    found: list[tuple[str, str, int]] = []                              # (이름, 파일, 줄)
    unnamed = False                                                      # 이름을 읽지 못한 접근이 있었나
    direct: set[str] = set()                                             # 코드가 환경변수로 직접 읽는 이름
    supplied: set[str] = set()                                           # Spring 설정 파일의 `${…}` 밖에 나오는 이름
    classes: list[_Class] = []
    for path in paths:
        name = path.name.lower()
        if name.endswith(".py"):
            scan = _python_env
        elif name.endswith(_JS_SUFFIXES):
            scan = _js_env
        elif name.endswith(".java"):
            scan = _java_env
        elif name.endswith(".kt"):
            scan = _kotlin_env
        elif _SPRING_CONFIG.match(name):
            scan = _spring_env
        else:
            continue
        text = _read(path, root, errors)
        if not text:
            continue
        if scan is _spring_env:
            text, whole = _spring_texts(name, text)
        try:
            hits = scan(text)
            if scan is _python_env:
                classes += _classes(rel(root, path), text)
            if scan is _spring_env:
                supplied |= _spring_names(text) | _spring_names(whole)
                if set(_SPRING_PLACEHOLDER.findall(whole)) - {env for env, _ in hits}:
                    unnamed = True                                       # 나눠 쓴 이름이거나, 주석인지 가릴 수 없는 줄의 이름이다
            else:
                direct |= {env for env, _ in hits if env is not None}
            if scan is _java_env:
                hits += _java_value(text)
            if scan is _kotlin_env:
                hits += _java_value(text, _mask_kotlin(text), _KOTLIN_VALUE)
            unnamed = unnamed or any(env is None for env, _ in hits)
            found += [(env, rel(root, path), line) for env, line in hits if env is not None]
        except (SyntaxError, ValueError, RecursionError):
            errors.append({"code": "parse_error", "path": rel(root, path)})
    started, variants, unread, unnamed_in_script = _script_env(root, errors)
    unnamed = unnamed or unnamed_in_script
    direct |= {env for env, _, _ in started}
    found += started
    known = {env for env, _, _ in found}
    only_in_variants = [hit for hit in variants if hit[0] not in known]
    found += only_in_variants
    incomplete = bool(errors) or unread
    settings = any(not item.alias for item in _settings(classes))
    if not found:       # 못 읽은 곳이 있으면 신호가 없는 것이 아니라 다 보지 못한 것이다
        return _field("unknown", reason="incomplete_scan" if incomplete else "dynamic_name" if unnamed else "settings_class" if settings
                      else "no_signal")
    places = sorted({(path, line) for _, path, line in found})
    names = sorted({env for env, _, _ in found})
    evidence = [_ev(path, line) for path, line in places]
    from_config = bool(supplied.difference(direct).intersection(names))   # 환경변수인지 설정 파일의 값인지 알 수 없는 이름
    if incomplete or unnamed or from_config or settings or only_in_variants:      # 다 보지 못했거나 가릴 수 없다. 확정값은 에이전트가 고칠 수 없어 후보로 남긴다
        candidates = [{"value": name, "evidence": [_ev(path, line) for path, line in
                                                   sorted({(p, n) for env, p, n in found if env == name})]}
                      for name in names]
        return _field("candidate", evidence=evidence, candidates=candidates,
                      reason="incomplete_scan" if incomplete else "dynamic_name" if unnamed else "config_key" if from_config
                      else "settings_class" if settings else "execution_condition_not_selected")
    return _field("confirmed", names, evidence)


def _script_env(root: Path, errors: list[dict[str, Any]]) -> tuple[list[tuple[str, str, int]], list[tuple[str, str, int]], bool, bool]:
    """시작 스크립트가 읽는 이름: (확실히 실행하는 것, `Dockerfile.*`의 것이나 실행되는지 알 수 없는 것, 보지 못한 스크립트가 있는지, 이름을 읽지 못한 접근이 있는지)."""
    started: list[tuple[str, str, int]] = []
    variants: list[tuple[str, str, int]] = []
    unread = unnamed = False
    seen: set[Path] = set()

    def peek(path: Path) -> str:
        """셸 스크립트가 아닐 파일(`app.jar`)의 첫 줄을 본다. 너무 크면 앞부분만 읽고, 그것도 못 읽었을 때만 `too_large`를 남긴다."""
        skipped: list[dict[str, Any]] = []
        text = _read(path, root, skipped)
        if any(error["code"] == "too_large" for error in skipped):
            try:
                text, skipped = read_safe_bytes(path, root, head=256).decode("utf-8-sig", errors="replace"), []
            except (UnsafeFile, OSError):
                pass
        errors.extend(error for error in skipped if error not in errors)
        return text

    others = sorted(path.name for path in root.glob("Dockerfile.*") if path.is_file() and not is_secret_file(path.name.lower()))
    for dockerfile in ("Dockerfile", *others):
        for script in sorted(find_start_scripts(root, lambda path: _read(path, root, errors), dockerfile, peek), key=lambda script: not script.runs):
            if script.path is None:
                unread = True
                continue
            if script.path in seen:                                      # 여러 파일이 같은 스크립트를 가리키면 `Dockerfile`의 것으로 본다
                continue
            seen.add(script.path)
            try:
                shell = shell_env(_read(script.path, root, errors))
            except RecursionError:
                errors.append({"code": "parse_error", "path": rel(root, script.path)})
                continue
            unread, unnamed = unread or shell.calls_script, unnamed or shell.unnamed
            (started if dockerfile == "Dockerfile" and script.runs else variants).extend((env, rel(root, script.path), line) for env, line in shell.hits)
    return started, variants, unread, unnamed


_PYDANTIC = "pydantic.BaseSettings"


class _Class(NamedTuple):
    """파이썬 클래스 하나. `parents`는 `import … as`를 되돌린 부모 이름이고, `fields`는 형을 적은 필드가 있는지다."""
    path: str
    name: str
    parents: tuple[str, ...]
    fields: bool
    alias: bool = False                                              # 클래스가 아니라 `import … as`로 붙인 다른 이름이다


def _classes(path: str, text: str) -> list[_Class]:
    if "class" not in text and not re.search(r"\bas\b", text):
        return []
    nodes = list(ast.walk(ast.parse(text.lstrip("\ufeff"))))
    original: dict[str, str] = {}                                        # 가져온 이름 → 원래 이름. `pydantic`에서 온 것은 구분해 둔다
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            ours = not node.level and (node.module or "").startswith("pydantic")
            original.update({a.asname or a.name: _PYDANTIC if ours and a.name == "BaseSettings" else a.name for a in node.names})

    def parent(node: ast.expr) -> str:
        if isinstance(node, ast.Subscript):                              # `Base[T]`
            node = node.value
        if isinstance(node, ast.Attribute):
            return _PYDANTIC if node.attr == "BaseSettings" and ast.unparse(node.value).startswith("pydantic") else node.attr
        return original.get(node.id, node.id) if isinstance(node, ast.Name) else ""

    def is_field(node: ast.stmt) -> bool:
        return (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and not node.target.id.startswith("_")
                and node.target.id != "model_config" and "ClassVar" not in ast.unparse(node.annotation))

    aliases = [_Class(path, name, (origin,), False, True) for name, origin in original.items() if name != origin.rsplit(".", 1)[-1]]
    return aliases + [_Class(path, node.name, tuple(map(parent, node.bases)), any(map(is_field, node.body)))
                      for node in nodes if isinstance(node, ast.ClassDef)]


def _settings(classes: list[_Class]) -> list[_Class]:
    """설정 클래스. 부모를 이름으로만 따라가므로, 이름이 같은 다른 클래스를 물려받은 것도 들어올 수 있다(확정을 덜 하는 쪽이다)."""
    names = {_PYDANTIC} if any(c.name == "BaseSettings" and not c.alias for c in classes) else {_PYDANTIC, "BaseSettings"}      # 저장소가 직접 만든 같은 이름의 클래스는 다른 것이다
    found: list[_Class] = []
    while more := [c for c in classes if c not in found and names.intersection(c.parents)]:
        found += more
        names |= {c.name for c in more}
    return found


def settings_files(root: Path) -> tuple[list[str], list[str]]:
    """설정 클래스가 있는 파일과, 부모를 다른 이름으로 내보낸 파일. 앞의 것은 필드가 있는 파일과 그 부모 클래스의 파일(접두사가 적혀 있을 수 있다)이 먼저다.

    뒤의 것에도 접두사가 적혀 있을 수 있다. 설정 클래스 파일의 자리를 빼앗지 않도록 따로 돌려준다.
    다른 설정 클래스가 함께 있는 파일은 두 목록에 다 들어간다. 앞에서 뽑히지 않을 수 있어 부르는 쪽이 겹친 것을 거른다."""
    classes: list[_Class] = []
    for path in _collect(root)[0]:
        if path.name.lower().endswith(".py"):
            try:
                classes += _classes(rel(root, path), _read(path, root, []))
            except (SyntaxError, ValueError, RecursionError):
                continue
    every = _settings(classes)                                           # 다른 이름(alias)도 남겨야 그 이름을 거친 부모를 따라간다
    order: list[_Class] = []
    renamed: list[_Class] = []
    names = {c.name for c in every}
    # 같은 조건이면 저장소 안의 부모가 있는 클래스가 먼저다. 부모 파일까지 함께 가야 해서, 뒤에 놓으면 상한에 밀린다
    for start in sorted((c for c in every if not c.alias), key=lambda c: (not c.fields, not names.intersection(c.parents))):
        line = [start]
        for item in line:                                                # 부모를 차례로 덧붙이며 위로 올라간다
            line += [c for c in every if c.name in item.parents and c not in line]
        order += [c for c in line if not c.alias]
        renamed += [c for c in line if c.alias]
    files = list(dict.fromkeys(item.path for item in order))
    return files, list(dict.fromkeys(item.path for item in renamed))


def _names_from_os(tree: ast.AST) -> dict[str, str]:
    """`from os import environ, getenv`로 들여온 이름만 인정한다. 같은 파일에서 다시 정의한 이름은 뺀다(모르면 unknown)."""
    imported: dict[str, str] = {}
    rebound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os" and not node.level:
            imported.update({a.asname or a.name: a.name for a in node.names if a.name in ("environ", "getenv")})
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            rebound.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            rebound.add(node.name)
        elif isinstance(node, ast.arg):
            rebound.add(node.arg)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            rebound.add(node.id)
    return {name: origin for name, origin in imported.items() if name not in rebound}


def _python_env(text: str) -> list[tuple[str | None, int]]:
    """구문 트리로 읽어 주석과 문자열 속 코드는 걸리지 않는다. 환경변수에 **쓰는** 코드는 읽는 것이 아니라 뺀다.

    이름을 읽을 수 없는 접근은 이름 자리에 None을 넣는다(`_js_env`·`_java_env`도 같다).
    """
    tree = ast.parse(text.lstrip("\ufeff"))
    from_os = _names_from_os(tree)

    def is_environ(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return from_os.get(node.id) == "environ"
        return isinstance(node, ast.Attribute) and node.attr == "environ" and getattr(node.value, "id", None) == "os"

    out: list[tuple[str | None, int]] = []
    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and is_environ(node.value):
            key = node.slice
        elif isinstance(node, ast.Call):
            func = node.func
            getenv = (isinstance(func, ast.Name) and from_os.get(func.id) == "getenv") or (
                isinstance(func, ast.Attribute) and func.attr == "getenv" and getattr(func.value, "id", None) == "os")
            method = isinstance(func, ast.Attribute) and func.attr in ("get", "pop", "setdefault") and is_environ(func.value)
            if getenv or method:
                key = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "key"), None)
        if key is not None:
            named = isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.isidentifier()
            out.append((key.value if named else None, node.lineno))
    return out


def _js_env(text: str) -> list[tuple[str | None, int]]:
    """주석·문자열을 가린 글에서 코드인지 확인하고, 이름은 원문에서 읽는다. 템플릿 문자열 안의 `${process.env.X}`는 놓친다."""
    code = mask_js_noncode(text)
    out: list[tuple[str | None, int]] = []
    for m in _JS_ENV_INDEX.finditer(code):
        if _is_member(code, m.start()):
            continue
        if not _JS_ENV.match(text, m.start()) and not _assigned_after_bracket(code, m.end()):
            out.append((None, _line_of(text, m.start())))
    for m in _JS_ENV.finditer(text):
        if _is_member(code, m.start()):
            continue
        if _JS_ENV_HEAD.match(code, m.start()) and not re.match(r"\s*=(?!=)", text[m.end():]):
            out.append((m.group(1) or m.group(3), _line_of(text, m.start())))
    for m in _JS_ENV_DESTRUCTURE.finditer(code):
        offset = m.start(1)
        for part in m.group(1).split(","):
            name = re.match(r"\s*([A-Za-z_]\w*)", part)
            if name:
                out.append((name.group(1), _line_of(text, offset + name.start(1))))
            offset += len(part) + 1
    return out


def _is_member(code: str, start: int) -> bool:
    """`settings.process.env`처럼 앞의 점(사이에 공백·줄바꿈이 있어도)에 붙은 `process`는 Node의 `process`가 아니다. 값을 펼치는 `...process.env`는 Node의 것이다."""
    before = code[:start].rstrip()
    return before.endswith(".") and not before.endswith("...")


def _assigned_after_bracket(code: str, start: int) -> bool:
    """`[` 다음 위치에서 짝이 되는 `]`를 찾아, 그 뒤가 대입(`=`)인지 본다."""
    depth = 1
    for position in range(start, len(code)):
        depth += {"[": 1, "]": -1}.get(code[position], 0)
        if not depth:
            return bool(re.match(r"\s*=(?!=)", code[position + 1:position + 80]))
    return False


def _java_env(text: str, code: str | None = None) -> list[tuple[str | None, int]]:
    code = mask_js_noncode(text) if code is None else code             # Java의 주석·문자열 표기는 JS와 같다
    out: list[tuple[str | None, int]] = []
    for m in _JAVA_ENV_CALL.finditer(text):
        if _JAVA_ENV_HEAD.match(code, m.start()):
            named = _JAVA_ENV.match(text, m.start())
            out.append((named.group(1) if named else None, _line_of(text, m.start())))
    return out


def _java_value(text: str, code: str | None = None, pattern: re.Pattern[str] = _JAVA_VALUE) -> list[tuple[str | None, int]]:
    """`@Value("${이름}")`. Kotlin은 가린 글과 표기를 따로 받는다. Kotlin의 글에서는 `\\$`만 글자 `$`이고, 막지 않은 `$`는 값을 끼워 넣는 자리다."""
    kotlin = pattern is _KOTLIN_VALUE
    code = mask_js_noncode(text) if code is None else code
    out: list[tuple[str | None, int]] = []
    for m in pattern.finditer(code if kotlin else text):
        if not code.startswith("@", m.start()):                        # 주석·문자열 안
            continue
        literal = (_KOTLIN_VALUE_TEXT if kotlin else _JAVA_VALUE_TEXT).match(text, m.end())
        if kotlin and literal and not code.startswith(")", _SPACES.match(code, literal.end()).end()):
            literal = None                                             # 닫는 괄호는 주석을 가린 글에서 본다
        if literal is None or "systemEnvironment" in literal.group(1) or kotlin and _KOTLIN_TEMPLATE.search(literal.group(1)):
            out.append((None, _line_of(text, m.start())))               # 상수·이어 붙인 글·SpEL·끼워 넣은 값은 이름을 읽지 못한다
        else:                                                          # 이름 규칙은 설정 파일과 같다. 기본값은 담지 않는다
            written = literal.group(1).replace("\\$", "$") if kotlin else literal.group(1)
            out += [(name.group(1), _line_of(text, m.start())) for name in _SPRING_PLACEHOLDER.finditer(written)]
    return out


def _kotlin_env(text: str) -> list[tuple[str | None, int]]:
    """`System.getenv("X")`는 Java와 같이 읽고, `System.getenv()["X"]`·`.get("X")`를 더 읽는다. 키를 글자로 적지 않았으면 이름 자리에 None을 넣는다."""
    code = _mask_kotlin(text)
    out: list[tuple[str | None, int]] = []
    for pattern in (_JAVA_ENV_CALL, _KOTLIN_ENV_MAP):                 # 호출은 주석을 가린 글에서 찾고, 키는 같은 자리의 원문에서 읽는다
        for m in pattern.finditer(code):
            named = _KOTLIN_ENV_KEY.match(text, _SPACES.match(code, m.end()).end())
            closed = named and code.startswith(("]", ",", ")"), _SPACES.match(code, named.end()).end())
            out.append((named.group(1) if closed else None, _line_of(text, m.start())))
    out += [(None, _line_of(text, m.start())) for m in _KOTLIN_ENV_ALL.finditer(code)]
    return out


@lru_cache(maxsize=1)
def _mask_kotlin(text: str) -> str:
    """Kotlin의 주석과 문자열 안을 같은 길이의 빈칸으로 바꾼다(줄바꿈은 남긴다). 문자열에 끼운 `${…}` 안은 코드라 남긴다.

    주석은 겹쳐 쓸 수 있고(`/* /* */ */`), `\"\"\"` 문자열은 여러 줄에 걸치며 그 안의 `\\`는 글자다. 닫히지 않은 한 줄 문자열은 그 줄에서 끝난 것으로 본다."""
    if "getenv" not in text and "Value" not in text:                    # 읽을 것이 없는 파일
        return text
    spans: list[tuple[int, int]] = []                                    # 빈칸으로 바꿀 자리
    strings: list[str] = []                                              # 열려 있는 문자열의 닫는 표시. 바깥 것부터
    depths: list[int] = []                                               # 문자열에 끼운 `${`마다, 그 안에서 연 중괄호 수
    inside = False                                                       # 지금 문자열의 글 안인가
    at, end = 0, len(text)
    while at < end:
        if inside:
            raw = strings[-1] == '"""'
            m = (_KOTLIN_RAW_STRING if raw else _KOTLIN_STRING).search(text, at)
            if m is None:
                spans.append((at, end))
                break
            spans.append((at, m.start()))
            at = m.end()
            if m.group() == "${":
                depths.append(0)
                inside = False
            elif m.group().startswith("\\"):
                spans.append(m.span())
            else:                                                        # 닫는 따옴표나 줄 끝. `\"\"\"\"`처럼 더 붙은 앞의 따옴표는 글자다
                spans.append((m.start(), m.end() - 3 if raw else m.start()))
                strings.pop()
                inside = False
            continue
        m = _KOTLIN_CODE.search(text, at)
        if m is None:
            break
        token, at = m.group(), m.end()
        if token.startswith("//"):
            spans.append(m.span())
        elif token == "/*":
            level = 1
            while level and (edge := _KOTLIN_COMMENT.search(text, at)):
                level += 1 if edge.group() == "/*" else -1
                at = edge.end()
            at = end if level else at
            spans.append((m.start(), at))
        elif token.startswith('"'):
            strings.append(token)
            inside = True
        elif token.startswith("'"):
            spans.append((m.start() + 1, m.end() - 1))
        elif depths and token == "{":
            depths[-1] += 1
        elif depths and depths[-1]:
            depths[-1] -= 1
        elif depths:                                                     # `${`를 닫는 `}`. 바깥 문자열로 돌아간다
            depths.pop()
            inside = True
    parts, last = [], 0
    for start, stop in spans:
        parts += [text[last:start], re.sub(r"[^\n]", " ", text[start:stop])]
        last = stop
    return "".join([*parts, text[last:]])


def _spring_texts(name: str, text: str) -> tuple[str, str]:
    """(주석이 아닌 것이 분명한 글, 빠뜨린 이름이 없는지 볼 글). 앞의 것만 줄 번호가 원문과 같아 근거로 쓴다.

    뒤의 것은 이은 줄을 붙이고 `\\u0041` 같은 표기를 글자로 바꾼 것이다. `.properties`는 `#`·`!`로 시작하는 줄이 주석이다.
    YAML은 `#`부터 줄 끝까지가 주석이지만 여러 줄에 걸친 글 안에서는 아니다. 그런 글이 있으면 가리지 않고 `#` 뒤도 뒤의 글에 남긴다.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if name.endswith(".properties"):
        sure = "\n".join("" if line.lstrip().startswith(("#", "!")) else line for line in lines)
        return sure, _SPRING_ESCAPE.sub(_escaped_char, sure)
    kept = [_YAML_COMMENT.sub(r"\1", line) for line in lines]
    if any(_YAML_OPEN.search(_YAML_QUOTED.sub("", line)) for line in kept):
        return "\n".join(re.sub(r"(?<!\S)#.*", "", line) for line in lines), _YAML_ESCAPE.sub(_escaped_char, text)
    sure = "\n".join(kept)
    return sure, _YAML_ESCAPE.sub(_escaped_char, sure)


def _escaped_char(m: re.Match[str]) -> str:
    code = next(filter(None, m.groups()), None)
    return chr(int(code, 16)) if code else ""


def _spring_env(text: str) -> list[tuple[str | None, int]]:
    return [(m.group(1), number) for number, line in enumerate(text.split("\n"), 1) for m in _SPRING_PLACEHOLDER.finditer(line)]


def _spring_names(text: str) -> set[str]:
    """`${…}` 밖에 나오는 대문자 이름. 값을 주는 모양(`A=x`·`A x`·`{A: x}`)이 여럿이라 가리지 않고 나오는지만 본다."""
    return set(_SPRING_NAME.findall(_SPRING_PLACEHOLDER.sub(" ", text)))


def _find_db_candidates(root: Path, paths: list[Path], errors: list[dict[str, Any]]) -> dict[str, Any]:
    """C-01: 실행 의존성 선언과 연결 코드·설정에서 DB를 근거와 함께 모은다. 확정 조건은 파일 맨 위에 있다."""
    found: dict[str, list[dict[str, Any]]] = {}
    connected: set[str] = set()                                          # 연결하는 줄이 있는 DB
    weak: dict[str, str] = {}                                            # 기본값이나 환경별 설정에만 있는 DB와 그 이유
    for path in paths:
        name = path.name.lower()
        if name.endswith(".kt") or _TEST_FILE.search(path.name) or _EXAMPLE_DIRS.intersection(path.relative_to(root).parts[:-1]) or not (text := _read(path, root, errors)):
            continue
        place = rel(root, path)
        try:
            if name in _DB_FILES:
                hits, sure, weakly = _declared_db(text, name), [], []
            else:
                sure, weakly = _connections(place, text)
                hits = sorted({*sure, *weakly}, key=lambda hit: hit[1])
        except (SyntaxError, ValueError, RecursionError):
            error = {"code": "parse_error", "path": place}
            if error not in errors:
                errors.append(error)
            continue
        by_profile = _profile_lines(name, text)
        connected |= {engine for engine, line in sure if line not in by_profile}
        weak.update({engine: "env_default" for engine, _ in weakly})
        weak.update({engine: "execution_condition_not_selected" for engine, line in hits if line in by_profile})
        for engine, line in hits:
            places = found.setdefault(engine, [])
            if line is not None and (evidence := _ev(place, line)) not in places:   # 줄을 못 찾으면 근거를 만들지 않는다
                places.append(evidence)
    if not found:
        return _field("unknown", reason="no_signal")
    candidates = [{"value": engine, "evidence": found[engine]} for engine in sorted(found)]
    several = len(found.keys() - {"redis"}) > 1
    if not several and connected.issuperset(found):
        unread = [error for error in errors if not str(error["path"]).lower().endswith(".kt")]      # DB는 Kotlin 코드에서 찾지 않아, 읽지 못한 `.kt`와는 상관없다
        return _field("candidate", candidates=candidates, reason="incomplete_scan") if unread else _field("confirmed", candidates=candidates)
    why = [] if several else [weak[engine] for engine in sorted(weak) if engine not in connected]        # redis가 옆에 있어도 막은 이유를 적는다
    return _field("candidate", candidates=candidates,
                  reason=why[0] if why else "multiple_datastores" if len(found) > 1 else "declared_dependency_only")


def _profile_lines(name: str, text: str) -> set[int]:
    """Spring 설정에서 환경을 골라야 쓰는 줄. `application-local.yml`은 전부, `---`로 나눈 YAML은 `on-profile`이 있는 구역이다."""
    if not _SPRING_CONFIG.match(name):
        return set()
    lines, found, start = text.split("\n"), set(), 0
    mark = "#---" if name.endswith(".properties") else "---"
    for end in [*(number for number, line in enumerate(lines) if line.startswith(mark)), len(lines)]:
        if _PROFILE_CONFIG.match(name) or _PROFILE_PART.search("\n".join(lines[start:end])):
            found.update(range(start + 1, end + 1))
        start = end
    return found


def _declared_db(text: str, name: str) -> list[tuple[str, int | None]]:
    if name == "package.json":
        return _node_db(text)
    return _java_db(text, xml=name == "pom.xml") if name in JAVA_DEP_FILES else _python_db(text, name)


def _connections(place: str, text: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """(연결하는 줄, 환경변수가 없을 때만 쓰는 기본값의 줄). 기본값을 비운 글에서도 연결로 보이는 줄만 앞의 것이다.

    주석은 먼저 지운다. `os.getenv("REDIS_URL", "redis://…")`는 이름이 DB를 정하므로 앞의 것, `os.getenv("DB_URL", "mysql://…")`는 뒤의 것이다.
    """
    text = without_comments(place, text.replace("\r\n", "\n").replace("\r", "\n"))
    written = text.split("\n")
    sure: list[tuple[str, int]] = []
    by_env: set[int] = set()
    parts: list[ast.expr] = []
    if place.endswith(".py"):
        text, defaults, sure, by_env, parts = _python_defaults(text)
    else:
        text, defaults = _text_defaults(text)
    settled = _without(text, parts)                                       # 조건식 안의 호출을 비운 글. 여기서도 연결하면 늘 연결하는 것이다
    if _ENV_READ.search(text) and _ANY_DB_ADDRESS.search(text):
        text, addresses = _text_defaults(text, (_ADDRESS_TEXT,))
        settled = _text_defaults(settled, (_ADDRESS_TEXT,))[0]
        defaults += addresses
    weakly = [(engine, line) for value, line in defaults if (engine := _db_of(value))
              and (":" in value or "." in value or not _OTHER_SETTING.search(written[line - 1]))]
    lowered = text.lower()
    always = [line for line in range(1, len(written) + 1) if line not in by_env]
    by_env = by_env.union(line for part in parts for line in range(part.lineno, (part.end_lineno or part.lineno) + 1))
    for engine, words in _DB_WORDS.items():
        if any(word in lowered for word in words):
            sure += _connecting_line(engine, place, settled, always)
            weakly += _connecting_line(engine, place, text, sorted(by_env))
    return sure, weakly


def _without(text: str, parts: list[ast.expr]) -> str:
    """`parts`의 자리를 빈칸으로 바꾼 글. 줄 수는 그대로다. 구문 트리의 자리는 UTF-8 바이트로 센다."""
    lines = [line.encode() for line in text.split("\n")] if parts else []
    for part in parts:
        for number in range(part.lineno, (part.end_lineno or part.lineno) + 1):
            line = lines[number - 1]
            start = part.col_offset if number == part.lineno else 0
            end = part.end_col_offset or len(line) if number == part.end_lineno else len(line)
            lines[number - 1] = line[:start] + b" " * (end - start) + line[end:]
    return b"\n".join(lines).decode() if parts else text


def _connecting_line(engine: str, place: str, text: str, lines: list[int]) -> list[tuple[str, int]]:
    """`lines` 가운데 처음으로 연결하는 줄. `connects`는 줄 묶음에 답 하나를 주므로 반씩 나눠 찾는다."""
    if not lines or not connects(engine, place, text, lines):
        return []
    while len(lines) > 1:
        half = lines[:len(lines) // 2]
        lines = half if connects(engine, place, text, half) else lines[len(half):]
    return [(engine, lines[0])]


def _db_of(value: str) -> str | None:
    """접속 주소(`mysql+pymysql://…`)나 종류 이름(`mysql`)이 가리키는 DB."""
    named = _DB_TEXT.fullmatch(value.strip().lower())
    return _DB_NAMES.get(named.group(1)) if named else None


def _text_defaults(text: str, patterns: Iterable[re.Pattern[str]] = _TEXT_DEFAULTS) -> tuple[str, list[tuple[str, int]]]:
    """(기본값을 비운 글, 기본값과 줄). 줄 번호는 그대로다."""
    defaults: list[tuple[str, int]] = []

    def blank(found: re.Match[str]) -> str:
        defaults.append((found["value"], _line_of(found.string, found.start("value"))))
        whole, start = found[0], found.start("value") - found.start()
        return whole[:start] + whole[start + len(found["value"]):]

    for pattern in patterns:
        text = pattern.sub(blank, text)
    return text, defaults


def _python_defaults(text: str) -> tuple[str, list[tuple[str, int]], list[tuple[str, int]], set[int], list[ast.expr]]:
    """(기본값을 비운 글, 기본값과 줄, `URL.create("postgresql", …)`로 종류를 정한 줄, 환경변수로 갈라지는 `if` 안의 줄, 환경변수로 갈라지는 조건식 안의 호출).

    기본값으로 보는 것: 환경변수를 읽는 호출의 나머지 인수, `os.getenv(…) or "…"`, 환경변수로 갈라지는 `if` 안의 글,
    환경변수를 담는 이름에 넣는 글, `BaseSettings` 클래스의 필드 값.
    """
    tree = ast.parse(text)
    from_env = {target.id for node in ast.walk(tree) if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value and _reads_env(node.value)
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]) if isinstance(target, ast.Name)}

    def by_env(node: ast.AST) -> bool:
        return _reads_env(node) or any(isinstance(part, ast.Name) and part.id in from_env for part in ast.walk(node))

    optional: list[ast.AST] = []
    chosen: list[tuple[str, ast.Constant]] = []
    branches: set[int] = set()
    parts: list[ast.expr] = []
    names: set[tuple[int, int]] = set()                                  # 환경변수의 이름을 적은 자리. 기본값이 아니다
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _reads_env(node.value):
            names.add((node.slice.lineno, node.slice.col_offset))
        if isinstance(node, ast.Call):
            if _is_env_call(node):
                names.update((given.lineno, given.col_offset) for given in node.args[:1])
                optional += [*node.args[1:], *(word.value for word in node.keywords if word.arg != "key")]
            elif _dotted(node.func).split(".")[-2:] in (["URL", "create"], ["URL"]):
                driver = node.args[0] if node.args else next((word.value for word in node.keywords if word.arg == "drivername"), None)
                if isinstance(driver, ast.Constant) and isinstance(driver.value, str) and (engine := _db_of(driver.value)):
                    chosen.append((engine, driver))
        elif isinstance(node, ast.BoolOp):
            asked = next((number for number, value in enumerate(node.values, 1) if by_env(value)), len(node.values))
            parts += node.values[asked:]                                  # 환경변수를 본 뒤의 것은 그 값에 따라 실행된다
            optional += node.values[1:] if isinstance(node.op, ast.Or) and asked == 1 else []
        elif isinstance(node, ast.IfExp) and by_env(node.test):
            parts += [node.body, node.orelse]
            optional += [node.body, node.orelse]
        elif isinstance(node, ast.If) and by_env(node.test):
            optional += [*node.body, *node.orelse]
            branches.update(range(node.body[0].lineno, (node.end_lineno or node.lineno) + 1))
        elif isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id in from_env for target in node.targets):
            optional.append(node.value)
        elif isinstance(node, ast.ClassDef) and any(_dotted(base).split(".")[-1] == "BaseSettings" for base in node.bases):
            optional += [part.value for part in node.body if isinstance(part, (ast.Assign, ast.AnnAssign)) and part.value]
    inside = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in ast.walk(node) if part is not node}
    texts = {(part.lineno, part.col_offset): part for node in optional for part in ast.walk(node)
             if isinstance(part, (ast.Constant, ast.JoinedStr)) and isinstance(getattr(part, "value", ""), str) and id(part) not in inside}
    lines = [line.encode() for line in text.split("\n")]                  # 구문 트리의 자리는 UTF-8 바이트로 센다
    defaults: list[tuple[str, int]] = []
    for (line, start), part in sorted(texts.items(), reverse=True):
        if (line, start) in names or part.end_lineno != line:             # 여러 줄에 걸친 글은 접속 주소로 보지 않는다
            continue
        head = part.values[0] if isinstance(part, ast.JoinedStr) and part.values else part
        if isinstance(head, ast.Constant) and isinstance(head.value, str):
            defaults.append((head.value, line))
        lines[line - 1] = lines[line - 1][:start] + b'""' + b" " * (part.end_col_offset - start - 2) + lines[line - 1][part.end_col_offset:]
    unset = branches.union(line for _, line in defaults)
    parts = [part for part in parts if any(isinstance(inner, ast.Call) and not _is_env_call(inner) for inner in ast.walk(part))]
    within = {id(inner) for part in parts for inner in ast.walk(part)}
    return b"\n".join(lines).decode(), defaults, [(engine, at.lineno) for engine, at in chosen if at.lineno not in unset and id(at) not in within], branches, parts


def _dotted(node: ast.AST) -> str:
    """`os.environ.get`처럼 점으로 이은 이름. 다른 모양이 섞였으면 읽은 뒷부분만 준다."""
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}".lstrip(".")
    return node.id if isinstance(node, ast.Name) else ""


def _is_env_call(node: ast.Call) -> bool:
    """환경변수를 읽는 호출인가. `django-environ`의 `env(…)`·`env.str(…)`와 `python-decouple`의 `config(…)`도 넣는다."""
    name = _dotted(node.func)
    return name.split(".")[-1] == "getenv" or re.search(r"(?:^|\.)environ\.(?:get|pop|setdefault)$", name) is not None or (
        re.fullmatch(r"env(?:\.\w+)?|config", name) is not None)


def _reads_env(node: ast.AST) -> bool:
    return any(isinstance(part, ast.Call) and _is_env_call(part)
               or isinstance(part, (ast.Attribute, ast.Name)) and _dotted(part).split(".")[-1] == "environ" for part in ast.walk(node))


def _dependency_positions(text: str) -> dict[str, int]:
    """최상위 `dependencies` 안의 키 위치. `scripts`처럼 다른 구역의 같은 이름은 근거가 아니다."""
    depth, section, out = 0, None, {}
    for m in re.finditer(r'"(?:\\.|[^"\\])*"(\s*:)?|[{}\[\]]', text):
        token = m.group(0)
        if token in ("{", "["):
            depth += 1
        elif token in ("}", "]"):
            depth -= 1
        elif m.group(1):
            name = json.loads(token[:m.start(1) - m.start()])
            if depth == 1:
                section = name
            elif depth == 2 and section == "dependencies":
                out[name] = m.start()
    return out


def _node_db(text: str) -> list[tuple[str, int | None]]:
    data = json.loads(text.lstrip("\ufeff"))
    deps = data.get("dependencies") if isinstance(data, dict) else None
    out: list[tuple[str, int | None]] = []
    at = _dependency_positions(text)
    for package in deps if isinstance(deps, dict) else {}:
        if package in _NODE_MARKERS:
            out.append((_NODE_MARKERS[package], _line_of(text, at[package]) if package in at else None))
    return out


def _python_db(text: str, name: str) -> list[tuple[str, int | None]]:
    """requirements.txt는 모든 줄을, Pipfile·pyproject.toml은 실행 의존성 구역만 본다(개발 의존성은 근거가 아니다)."""
    lines = text.lstrip("\ufeff").split("\n")
    wanted = {"requirements.txt": None, "pipfile": "packages", "pyproject.toml": "tool.poetry.dependencies"}[name]
    out: list[tuple[str, int | None]] = []
    if name != "requirements.txt":
        tomllib.loads(text.lstrip("\ufeff"))                                # 깨진 파일은 오류로 남긴다
    section = None
    for number, line in enumerate(lines, 1):
        if wanted and line.strip().startswith("["):
            section = line.strip().strip("[]").strip()
            continue
        if section == wanted and (engine := _PY_MARKERS.get(package_name(line) or "")):
            out.append((engine, number))
    if name == "pyproject.toml":
        for spec in pep621_dependencies(text):
            if engine := _PY_MARKERS.get(package_name(spec) or ""):
                out.append((engine, next((n for n, line in enumerate(lines, 1) if spec in line), None)))
    return out


def _java_db(text: str, *, xml: bool) -> list[tuple[str, int | None]]:
    visible = blank_matches(text, XML_COMMENT if xml else C_BLOCK_COMMENT)   # 근거 줄은 주석 밖에서 찾는다
    if xml:
        visible = blank_matches(visible, MAVEN_NON_PROJECT_BLOCKS)
    numbered = [line.strip() for line in visible.split("\n")]
    return [(_JAVA_MARKERS[(group, artifact)], next((n for n, seen in enumerate(numbered, 1) if seen == line), None))
            for group, artifact, line in java_runtime_dependencies(text, xml=xml) if (group, artifact) in _JAVA_MARKERS]


def _read(path: Path, root: Path, errors: list[dict[str, Any]]) -> str:
    """안전 읽기 함수로 읽는다. 읽지 않은 파일은 이유를 남기되, 비밀 이름의 파일은 처음부터 대상이 아니라 조용히 건너뛴다."""
    try:
        return read_safe_bytes(path, root).decode("utf-8-sig", errors="replace")
    except UnsafeFile as exc:
        reason = str(exc)
        if reason == "secret_file":
            return ""
        code = {"file_too_large": "too_large", "file_changed": "unreadable"}.get(reason, "unsafe_file")
    except OSError:
        code = "unreadable"
    error = {"code": code, "path": rel(root, path)}
    if error not in errors:
        errors.append(error)
    return ""


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _ev(path: str, line: int) -> dict[str, Any]:
    return {"path": path, "line_start": line, "line_end": line}


def _field(status: str, value: Any = None, evidence: tuple | list = (), candidates: tuple | list = (),
           reason: str | None = None) -> dict[str, Any]:
    return {"status": status, "value": value, "candidates": list(candidates),
            "evidence": list(evidence), "reason": reason}


def _response(run_status: str, fields: dict[str, Any], errors: tuple | list = ()) -> dict[str, Any]:
    return {"run_status": run_status, "fields": fields, "errors": list(errors)}
