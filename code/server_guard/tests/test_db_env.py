"""③ DB·환경변수 분석(`db_env`)이 지켜야 할 약속. 예시 파일은 모두 가짜다."""
from __future__ import annotations

import json
import os

import pytest

from server_guard import db_env
from server_guard.db_env import TOOL, analyze_env_db

def _project(tmp_path, files: dict[str, str]):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _env(response):
    return response["fields"]["env_names"]


def _dbs(response):
    return {c["value"]: c["evidence"] for c in response["fields"]["db_candidates"]["candidates"]}


def test_tool_takes_only_the_project_root():
    assert TOOL["name"] == "analyze_env_db"
    assert TOOL["parameters"]["required"] == ["project_root"]
    assert TOOL["parameters"]["additionalProperties"] is False


def test_a_missing_project_root_fails_without_fields(tmp_path):
    response = analyze_env_db(tmp_path / "없는-폴더")
    assert response == {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}


def test_a_linked_project_root_is_refused(tmp_path):
    outside = _project(tmp_path / "outside", {"app.py": 'import os\nA = os.getenv("OUTSIDE_NAME")\n'})
    link = tmp_path / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("심볼릭 링크를 만들 수 없는 환경")
    response = analyze_env_db(link)
    assert response == {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}


def test_the_directory_limit_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(db_env, "MAX_DIRS", 2)
    root = _project(tmp_path, {"a/one.py": "", "b/two.py": 'import os\nA = os.getenv("NEVER_SEEN")\n'})
    response = analyze_env_db(root)
    assert response["run_status"] == "partial_failure"
    assert response["errors"] == [{"code": "explore_limit", "path": None}]
    assert (_env(response)["status"], _env(response)["reason"]) == ("unknown", "incomplete_scan")


def test_files_the_tool_does_not_read_do_not_use_up_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(db_env, "MAX_READ_FILES", 2)
    root = _project(tmp_path, {**{f"assets/{i}.png": "" for i in range(5)}, **{f"tests/test_{i}.py": "" for i in range(5)},
                               "package.json": '{"dependencies": {"pg": "8"}}', "src/deep/app.js": "const a = process.env.DEEP;\n"})
    response = analyze_env_db(root)
    assert response["run_status"] == "success"                           # 상한과 딱 같으면 잘린 것이 아니다
    assert (_env(response)["status"], _env(response)["value"]) == ("confirmed", ["DEEP"])
    assert set(_dbs(response)) == {"postgres"}


def test_the_file_limit_is_reported_and_names_stay_candidates(tmp_path, monkeypatch):
    monkeypatch.setattr(db_env, "MAX_READ_FILES", 1)
    root = _project(tmp_path, {"a.js": "const a = process.env.SEEN;\n", "b.js": "const b = process.env.NOT_SEEN;\n"})
    response = analyze_env_db(root)
    assert response["errors"] == [{"code": "explore_limit", "path": None}]
    assert (_env(response)["status"], _env(response)["reason"]) == ("candidate", "incomplete_scan")
    assert [c["value"] for c in _env(response)["candidates"]] == ["SEEN"]


def test_secret_names_do_not_use_up_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(db_env, "MAX_READ_FILES", 1)
    root = _project(tmp_path, {".env.local.py": 'SECRET = "fake"\n', "app.py": 'import os\nA = os.getenv("SEEN")\n'})
    response = analyze_env_db(root)
    assert response["errors"] == [] and _env(response)["value"] == ["SEEN"]


def test_more_than_200_source_files_are_read(tmp_path):
    root = _project(tmp_path, {**{f"src/m{i:03d}.py": "" for i in range(250)}, "src/z/last.py": 'import os\nA = os.getenv("LAST")\n'})
    assert _env(analyze_env_db(root))["value"] == ["LAST"]


def test_linked_directories_are_not_followed(tmp_path):
    outside = _project(tmp_path / "outside", {"x.py": 'import os\nA = os.getenv("OUTSIDE_NAME")\n'})
    root = _project(tmp_path / "app", {"app.py": 'import os\nA = os.getenv("INSIDE_NAME")\n'})
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("심볼릭 링크를 만들 수 없는 환경")
    assert _env(analyze_env_db(root))["value"] == ["INSIDE_NAME"]


def test_a_directory_that_cannot_be_opened_is_reported(tmp_path, monkeypatch):
    root = _project(tmp_path, {"locked/a.py": "", "app.py": ""})
    real = os.scandir

    def scandir(path="."):
        if os.path.basename(os.fspath(path)) == "locked":
            raise PermissionError("locked")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    response = analyze_env_db(root)
    assert response["run_status"] == "partial_failure"
    assert {"code": "unreadable", "path": "locked"} in response["errors"]


@pytest.mark.parametrize("source", [
    'def getenv(name):\n    return name\nA = getenv("COLOR")\n',
    'environ = {}\nA = environ["COLOR"]\nB = environ.get("COLOR")\n',
    'from settings import getenv\nA = getenv("COLOR")\n',
    'from os import getenv\ndef f(getenv):\n    return getenv("COLOR")\n',
    'def f(c):\n    return c.getenv("COLOR"), c.environ["SIZE"], c.environ.get("SHAPE")\n',
])
def test_own_names_are_not_taken_for_os(tmp_path, source):
    assert _env(analyze_env_db(_project(tmp_path, {"app.py": source})))["status"] == "unknown"


def test_names_imported_from_os_are_read(tmp_path):
    root = _project(tmp_path, {"app.py": 'from os import environ, getenv as env\n'
                                         'A = env("A_NAME")\nB = environ["B_NAME"]\n'})
    assert _env(analyze_env_db(root))["value"] == ["A_NAME", "B_NAME"]


# ---- C-02: 환경변수 이름 ----

def test_python_env_names_come_with_line_evidence(tmp_path):
    root = _project(tmp_path, {"app.py": 'import os\n'
                                         'A = os.getenv("DATABASE_URL")\n'
                                         'B = os.environ["REDIS_URL"]\n'
                                         'C = os.environ.get("APP_MODE", "dev")\n'
                                         '# os.getenv("ONLY_IN_COMMENT")\n'})
    field = _env(analyze_env_db(root))
    assert field["status"] == "confirmed"
    assert field["value"] == ["APP_MODE", "DATABASE_URL", "REDIS_URL"]
    assert {(e["path"], e["line_start"]) for e in field["evidence"]} == {("app.py", 2), ("app.py", 3), ("app.py", 4)}


def test_node_env_names(tmp_path):
    root = _project(tmp_path, {"server.js": 'const a = process.env.DATABASE_URL;\n'
                                            'const b = process.env["REDIS_URL"];\n'
                                            '// process.env.ONLY_IN_COMMENT\n'})
    assert _env(analyze_env_db(root))["value"] == ["DATABASE_URL", "REDIS_URL"]


def test_spring_placeholders(tmp_path):
    root = _project(tmp_path, {"src/main/resources/application.properties":
                               "spring.datasource.url=${DATABASE_URL}\nserver.port=${APP_PORT:8080}\n"})
    assert _env(analyze_env_db(root))["value"] == ["APP_PORT", "DATABASE_URL"]


# ---- X-02: 값이 새지 않는다 ----

def test_values_and_defaults_never_reach_the_result(tmp_path):
    root = _project(tmp_path, {
        "app.py": 'import os\nA = os.getenv("DATABASE_URL", "postgresql://u:fake-pass-123@db/app")\n',
        ".env": "SECRET_ONLY_IN_DOTENV=fake-value-456\n",
    })
    text = json.dumps(analyze_env_db(root), ensure_ascii=False)
    assert "DATABASE_URL" in text
    assert "fake-pass-123" not in text
    assert "fake-value-456" not in text and "SECRET_ONLY_IN_DOTENV" not in text


# ---- C-01: DB 후보 ----

def test_every_datastore_is_kept_with_its_evidence(tmp_path):
    root = _project(tmp_path, {"requirements.txt": "flask\npsycopg2-binary\nredis\n"})
    response = analyze_env_db(root)
    field = response["fields"]["db_candidates"]
    assert (field["status"], field["value"], field["reason"]) == ("candidate", None, "multiple_datastores")
    assert _dbs(response) == {
        "postgres": [{"path": "requirements.txt", "line_start": 2, "line_end": 2}],
        "redis": [{"path": "requirements.txt", "line_start": 3, "line_end": 3}],
    }


def test_a_driver_declaration_alone_is_only_a_candidate(tmp_path):
    root = _project(tmp_path, {"requirements.txt": "psycopg2-binary\n"})
    response = analyze_env_db(root)
    assert response["fields"]["db_candidates"]["status"] == "candidate"
    assert list(_dbs(response)) == ["postgres"]


# ---- X-03: 파일 하나가 깨져도 나머지는 남긴다 ----

def test_a_broken_config_keeps_the_rest(tmp_path):
    root = _project(tmp_path, {
        "package.json": '{"dependencies": {"pg": "1.0.0"},}',   # 끝의 쉼표 때문에 파싱 실패
        "server.js": "const a = process.env.DATABASE_URL;\n",
    })
    response = analyze_env_db(root)
    assert response["run_status"] == "partial_failure"
    assert [e["code"] for e in response["errors"]] == ["parse_error"]
    assert _env(response)["status"] == "confirmed"      # DB 선언 파일의 오류는 env 확정에 영향이 없다
    assert _env(response)["value"] == ["DATABASE_URL"]


# ---- 신호가 없거나, 읽는 코드가 아닌 경우 ----

def test_no_signal_is_unknown_not_an_empty_confirmation(tmp_path):
    response = analyze_env_db(_project(tmp_path, {"app.py": "print('hello')\n"}))
    for name in ("env_names", "db_candidates"):
        field = response["fields"][name]
        assert (field["status"], field["value"], field["candidates"], field["reason"]) == ("unknown", None, [], "no_signal")


PYDANTIC = "from pydantic_settings import BaseSettings\n"


@pytest.mark.parametrize("files", [
    {"config.py": PYDANTIC + "class Settings(BaseSettings):\n    region: str\n"},
    {"config.py": "import pydantic_settings\nclass Settings(pydantic_settings.BaseSettings):\n    region: str\n"},
    {"config.py": "from pydantic import BaseSettings as Env\nclass Settings(Env):\n    region: str\n"},
    {"base.py": PYDANTIC + "class Shared(BaseSettings):\n    pass\n", "config.py": "from base import Shared as Base\nclass Settings(Base):\n    region: str\n"},
    {"base.py": PYDANTIC + "class BaseSettings(BaseSettings):\n    pass\n", "config.py": "from base import BaseSettings\nclass Settings(BaseSettings):\n    region: str\n"},
    {"compat.py": "class BaseSettings:\n    pass\n", "config.py": PYDANTIC + "class Settings(BaseSettings):\n    region: str\n"},
])
def test_a_settings_class_keeps_the_list_open(tmp_path, files):
    """도구는 설정 클래스의 필드 이름을 찾지 않는다. 직접 읽는 이름만으로 확정하면 그 이름이 빠진다(#417)."""
    root = _project(tmp_path, files)
    field = _env(analyze_env_db(root))
    assert (field["status"], field["candidates"], field["reason"]) == ("unknown", [], "settings_class")
    _project(root, {"main.py": 'import os\nLEVEL = os.getenv("LOG_LEVEL")\n'})
    field = _env(analyze_env_db(root))
    assert (field["status"], [c["value"] for c in field["candidates"]], field["reason"]) == ("candidate", ["LOG_LEVEL"], "settings_class")


@pytest.mark.parametrize("files", [
    {"config.py": "class BaseSettings:\n    pass\nclass Settings(BaseSettings):\n    region: str\n"},
    {"config.py": "from pydantic import BaseModel\nclass Settings(BaseModel):\n    region: str\n"},
    {"tests/config.py": PYDANTIC + "class Settings(BaseSettings):\n    region: str\n"},
])
def test_other_classes_do_not_keep_the_list_open(tmp_path, files):
    root = _project(tmp_path, {**files, "main.py": 'import os\nLEVEL = os.getenv("LOG_LEVEL")\n'})
    assert (_env(analyze_env_db(root))["status"], _env(analyze_env_db(root))["value"]) == ("confirmed", ["LOG_LEVEL"])


def test_kotlin_files_that_are_not_read_are_told_apart_from_no_signal(tmp_path):
    root = _project(tmp_path, {"src/main/kotlin/App.kt": 'val x = System.getenv("REGION")\n'})
    assert (_env(analyze_env_db(root))["status"], _env(analyze_env_db(root))["reason"]) == ("unknown", "unread_kotlin")


def test_settings_files_follow_the_parents_and_put_the_fields_first(tmp_path):
    root = _project(tmp_path, {
        "a_empty.py": PYDANTIC + "class Unused(BaseSettings):\n    model_config = {}\n", "broken.py": "class (",
        "core/base.py": PYDANTIC + "class Shared(BaseSettings):\n    model_config = {'env_prefix': 'APP_'}\n",
        "core/zapp.py": "from core.base import Shared\nclass Settings(Shared):\n    region: str\n"})
    assert db_env.settings_files(root) == ["core/zapp.py", "core/base.py", "a_empty.py"]


def test_writing_an_env_var_is_not_reading_it(tmp_path):
    root = _project(tmp_path, {"app.py": 'import os\nos.environ["SET_HERE"] = "1"\n',
                               "server.js": 'process.env.ALSO_SET = "1";\n'})
    assert _env(analyze_env_db(root))["status"] == "unknown"


def test_js_destructuring_and_java_getenv(tmp_path):
    root = _project(tmp_path, {"config.ts": "const {\n  DATABASE_URL,\n  APP_PORT: port = 3000,\n} = process.env;\n",
                               "Main.java": 'class Main { String u = System.getenv("JAVA_URL"); // System.getenv("NO")\n}\n'})
    field = _env(analyze_env_db(root))
    assert field["value"] == ["APP_PORT", "DATABASE_URL", "JAVA_URL"]
    assert {"path": "config.ts", "line_start": 3, "line_end": 3} in field["evidence"]


def _java(tmp_path, body):
    return analyze_env_db(_project(tmp_path, {"src/A.java": "class A {\n" + body + "\n}\n"}))


def test_java_value_annotations_are_read_with_getenv(tmp_path):
    field = _env(_java(tmp_path, '@Value("${PAY_KEY}") String k;\nString u = System.getenv("DB_URL");'))
    assert field["status"] == "confirmed" and field["value"] == ["DB_URL", "PAY_KEY"]
    assert {"path": "src/A.java", "line_start": 2, "line_end": 2} in field["evidence"]


def test_a_java_value_default_is_not_kept(tmp_path):
    response = _java(tmp_path, '@Value(value = "${APP_PORT:fake-default-789}") String p;')
    assert _env(response)["value"] == ["APP_PORT"]
    assert "fake-default-789" not in json.dumps(response, ensure_ascii=False)


@pytest.mark.parametrize("line", ['// @Value("${NO}")', '/* @Value("${NO}") */', 'String s = "@Value(\\"${NO}\\")";',
                                  '@Value("${pay.key}") String k;', '@Value(staticConstructor = "of") class B {}',
                                  '@Value( staticConstructor = "of") class B {}'])
def test_java_values_that_are_not_environment_names_change_nothing(tmp_path, line):
    field = _env(_java(tmp_path, line + '\nString u = System.getenv("DB_URL");'))
    assert field["status"] == "confirmed" and field["value"] == ["DB_URL"]


@pytest.mark.parametrize("argument", ["KEY", '"${" + NAME + "}"', "\"#{systemEnvironment['PAY_KEY']}\""])
def test_an_unreadable_java_value_keeps_the_list_open(tmp_path, argument):
    field = _env(_java(tmp_path, f'@Value({argument}) String k;\nString u = System.getenv("DB_URL");'))
    assert field["status"] == "candidate" and field["reason"] == "dynamic_name"
    assert [item["value"] for item in field["candidates"]] == ["DB_URL"]


@pytest.mark.parametrize(("config", "text"), [("application.properties", "APP_MODE=local\n"),
                                              ("application-local.yml", "app:\n  x: 1\n'APP_MODE': local\n"),
                                              ("application.properties", "APP_MODE local\n"),
                                              ("application.yml", "{APP_MODE: local}\n"),
                                              ("application.yml", "!!map {x: 1, APP_MODE: local}\n"),
                                              ("application.properties", "APP_MODE=${APP_MODE:local}\n"),
                                              ("application.properties", "APP_\\\n  MODE=local\n"),
                                              ("application.properties", "x=a\\\nb\nAPP_\\\r\n\tMODE=local\r\n"),
                                              ("application.properties", "\\u0041PP\\_MODE=local\n"),
                                              ("application.yml", "{x: 'a # b', y: \"\\\" # \", APP_MODE: local}\n")])
@pytest.mark.parametrize("use", ['@Value("${APP_MODE}") String m;', None])
def test_a_name_the_config_file_supplies_is_not_confirmed(tmp_path, config, text, use):
    files = {"src/main/resources/" + config: text}
    if use:
        files["src/A.java"] = "class A {\n" + use + "\n}\n"
    else:                                                        # 설정 파일끼리 가리켜도 같다
        files["src/main/resources/bootstrap.properties"] = "app.mode=${APP_MODE}\n"
    response = analyze_env_db(_project(tmp_path, files))
    field = _env(response)
    assert (field["status"], field["reason"]) == ("candidate", "config_key")
    assert [item["value"] for item in field["candidates"]] == ["APP_MODE"]
    assert "local" not in json.dumps(field["candidates"][0]["value"])


@pytest.mark.parametrize(("config", "java"), [
    ("APP_MODE=local\n", 'String m = System.getenv("APP_MODE");\n@Value("${APP_MODE}") String v;'),   # 코드가 직접 읽는다
    ("APP_\\\n  MODE=local\n", 'String m = System.getenv("APP_MODE");\n@Value("${APP_MODE}") String v;'),
    ("app.mode=${APP_MODE:local}-${x.y:${APP_MODE}}\nmy_APP_MODE_2=x\n", '@Value("${APP_MODE}") String v;'),   # `${…}` 안과 다른 이름의 일부
    ("# APP_MODE=local\nOTHER=x\napp.mode=${APP_MODE}\n", '@Value("${APP_MODE}") String v;'),         # 주석과 쓰지 않는 키
])
def test_config_keys_do_not_hide_real_environment_names(tmp_path, config, java):
    root = _project(tmp_path, {"src/main/resources/application.properties": config, "src/A.java": "class A {\n" + java + "\n}\n"})
    assert (_env(analyze_env_db(root))["status"], _env(analyze_env_db(root))["value"]) == ("confirmed", ["APP_MODE"])


@pytest.mark.parametrize(("config", "text"), [
    ("application.properties", "! APP_MODE is set by deployment\n  # APP_MODE=x ${NOT_READ}\n"),
    ("application.yml", 'mode: "${APP_MODE}" # APP_MODE는 배포 때 넣음 ${NOT_READ}\nurl: http://x/#a # APP_MODE\n# APP_MODE: x\n'),
])
def test_a_name_in_a_config_comment_changes_nothing(tmp_path, config, text):
    root = _project(tmp_path, {"src/main/resources/" + config: text,
                               "src/A.java": 'class A {\n@Value("${APP_MODE}") String v;\nString p = System.getenv("APP_PORT");\n}\n'})
    assert (_env(analyze_env_db(root))["status"], _env(analyze_env_db(root))["value"]) == ("confirmed", ["APP_MODE", "APP_PORT"])


def _yaml(tmp_path, text):
    return _env(analyze_env_db(_project(tmp_path, {
        "application.yml": text, "A.java": 'class A { String p = System.getenv("APP_PORT"); }\n'})))


@pytest.mark.parametrize(("text", "names"), [
    ("note: Build # ${APP_MODE}\n", ["APP_PORT"]),
    ("note: 'it''s' # ${APP_MODE}\n", ["APP_PORT"]),
    ("note: 'a # ${APP_MODE}'\n", ["APP_MODE", "APP_PORT"]),
    ("note: '$\\{APP_MODE}'\n", ["APP_PORT"]),                       # YAML의 역슬래시는 글자 그대로일 수 있다
    ("note: |-\n  Build ${APP_MODE} # 설명\nx: don't\n", ["APP_MODE", "APP_PORT"]),     # `#` 앞에도 있으면 가릴 필요가 없다
])
def test_yaml_text_is_read_by_yaml_rules(tmp_path, text, names):
    field = _yaml(tmp_path, text)
    assert (field["status"], field["value"]) == ("confirmed", names)


@pytest.mark.parametrize("text", [
    "note: |-\n  Build # ${APP_MODE}\n",                               # 글이다
    "note: |-\n    Build\n  # ${APP_MODE}\n",                          # 주석이다
    "a:\n  - >2-  # 설명\n      Build\n    # ${APP_MODE}\n",
    "note: \"a\n  # ${APP_MODE}\"\n",
    "note: don't # ${APP_MODE}\n",
])
def test_yaml_text_that_may_be_a_comment_keeps_the_list_open(tmp_path, text):
    field = _yaml(tmp_path, text)
    assert (field["status"], field["reason"]) == ("candidate", "dynamic_name")
    assert [item["value"] for item in field["candidates"]] == ["APP_PORT"]


@pytest.mark.parametrize("key", ['"\\u0041PP_MODE"', '"\\x41PP_MODE"', '"\\U00000041PP_MODE"', '"APP_\\\n  MODE"'])
def test_an_escaped_yaml_key_supplies_the_name(tmp_path, key):
    field = _yaml(tmp_path, "mode: ${APP_MODE}\n? " + key + "\n: local\n")
    assert (field["status"], field["reason"]) == ("candidate", "config_key")


@pytest.mark.parametrize(("config", "text"), [("application.properties", "url=${KNOWN}\napp.mode=${APP_\\\n  MODE}\n"),
                                              ("application.yml", 'url: ${KNOWN}\nmode: "${APP_\\\n  MODE}"\n')])
def test_a_placeholder_split_over_lines_keeps_the_list_open(tmp_path, config, text):
    root = _project(tmp_path, {config: text})
    field = _env(analyze_env_db(root))
    assert (field["status"], field["reason"], [item["value"] for item in field["candidates"]]) == ("candidate", "dynamic_name", ["KNOWN"])


def test_evidence_points_into_dependencies_not_other_sections(tmp_path):
    root = _project(tmp_path, {"package.json": '{\n "scripts": {\n  "redis": "docker run redis",\n  "pg": "psql {x}"\n },\n'
                                               ' "dependencies": {\n  "pg": "^8",\n  "redis": "^4"\n }\n}\n'})
    assert _dbs(analyze_env_db(root)) == {"postgres": [{"path": "package.json", "line_start": 7, "line_end": 7}],
                                          "redis": [{"path": "package.json", "line_start": 8, "line_end": 8}]}


def test_a_line_that_cannot_be_found_is_not_made_up(tmp_path, monkeypatch):
    monkeypatch.setattr(db_env, "pep621_dependencies", lambda text: ["asyncpg>=0.29"])
    root = _project(tmp_path, {"pyproject.toml": "[project]\nname = 'x'\n"})
    assert _dbs(analyze_env_db(root)) == {"postgres": []}


@pytest.mark.parametrize("name, source", [
    ("app.py", 'import os\nA = os.getenv("KNOWN")\nB = os.getenv(f"PREFIX_{A}")\n'),
    ("app.py", 'import os\nA = os.environ["KNOWN"]\nB = os.environ[A]\n'),
    ("app.py", 'import os\nA = os.getenv(key="KNOWN")\nB = os.environ.get(A)\n'),
    ("server.js", "const a = process.env.KNOWN;\nconst b = process.env[a];\n"),
    ("Main.java", 'class Main { String a = System.getenv("KNOWN"); String b = System.getenv(a); }\n'),
    ("server.js", "const a = process.env.KNOWN;\nconst b = process.env [a];\n"),
    ("server.js", "const a = process.env.KNOWN;\nconst b = process.env\n  [a];\n"),
    ("Main.java", 'class Main { String a = System.getenv("KNOWN"); String b = System.getenv (a); }\n'),
    ("server.js", "const a = process.env.KNOWN;\nconst b = process . env [a];\n"),
    ("Main.java", 'class Main { String a = System.getenv("KNOWN"); String b = System . getenv (a); }\n'),
])
def test_an_unreadable_name_keeps_the_list_open(tmp_path, name, source):
    field = _env(analyze_env_db(_project(tmp_path, {name: source})))
    assert (field["status"], field["value"], field["reason"]) == ("candidate", None, "dynamic_name")
    assert [c["value"] for c in field["candidates"]] == ["KNOWN"]


def test_spaces_before_the_bracket_or_paren_still_read_the_name(tmp_path):
    root = _project(tmp_path, {"server.js": 'const a = process.env ["SPACED_JS"];\n',
                               "Main.java": 'class Main { String a = System.getenv ( "SPACED_JAVA" ); }\n'})
    field = _env(analyze_env_db(root))
    assert (field["status"], sorted(field["value"])) == ("confirmed", ["SPACED_JAVA", "SPACED_JS"])


def test_spaces_around_the_dots_still_read_the_name(tmp_path):
    root = _project(tmp_path, {
        "server.js": 'const a = process . env . THIRD;\nconst b = process.env\n  .OTHER;\nconst { DESTR } = process . env;\n',
        "Main.java": 'class Main { String a = System . getenv("JAVA_THIRD"); String b = System.getenv\n  ("JAVA_OTHER"); }\n'})
    field = _env(analyze_env_db(root))
    assert (field["status"], sorted(field["value"])) == (
        "confirmed", ["DESTR", "JAVA_OTHER", "JAVA_THIRD", "OTHER", "THIRD"])


def test_a_same_name_in_a_later_section_is_not_the_evidence(tmp_path):
    root = _project(tmp_path, {"package.json": '{\n "dependencies": {\n  "pg": "^8"\n },\n'
                                               ' "scripts": {\n  "pg": "psql",\n  "redis": "docker run redis"\n }\n}\n'})
    assert _dbs(analyze_env_db(root)) == {"postgres": [{"path": "package.json", "line_start": 3, "line_end": 3}]}


def test_a_process_after_a_dot_is_not_node_process(tmp_path):
    root = _project(tmp_path, {"server.js": "const a = process.env.KNOWN;\n"
                                            'const b = settings.process.env ["THEME"];\n'
                                            "const c = settings.process.env.THEME2;\n"
                                            "const d = settings\n  .process.env.THEME3;\n"
                                            "const e = settings.process.env [key];\n"})
    field = _env(analyze_env_db(root))
    assert (field["status"], field["value"]) == ("confirmed", ["KNOWN"])


def test_a_spread_before_process_env_is_still_node_process(tmp_path):
    fixed = _project(tmp_path / "fixed", {"server.js": "const chars = [...process.env.ALLOWED_CHARS];\nconst a = process.env.KNOWN;\n"})
    field = _env(analyze_env_db(fixed))
    assert (field["status"], field["value"]) == ("confirmed", ["ALLOWED_CHARS", "KNOWN"])
    dynamic = _project(tmp_path / "dynamic", {"server.js": "const a = process.env.KNOWN;\nconst chars = [...process.env[key]];\n"})
    field = _env(analyze_env_db(dynamic))
    assert (field["status"], field["reason"]) == ("candidate", "dynamic_name")
    assert [c["value"] for c in field["candidates"]] == ["KNOWN"]


def test_names_that_only_end_like_process_env_or_system_are_not_read(tmp_path):
    root = _project(tmp_path, {
        "server.js": "const a = process.env.KNOWN;\nconst b = myprocess.env[key];\nconst c = myprocess.env.FAKE;\n",
        "Main.java": 'class Main { String a = FakeSystem.getenv(key); String b = FakeSystem.getenv("FAKE_JAVA"); }\n'})
    field = _env(analyze_env_db(root))
    assert (field["status"], field["value"]) == ("confirmed", ["KNOWN"])


def test_only_unreadable_names_are_unknown_and_writes_do_not_count(tmp_path):
    only = _project(tmp_path / "only", {"server.js": "const b = process.env[name];\n"})
    assert (_env(analyze_env_db(only))["status"], _env(analyze_env_db(only))["reason"]) == ("unknown", "dynamic_name")
    writes = _project(tmp_path / "writes", {"server.js": "process.env[name] = 1;\nconst a = process.env.KNOWN;\n",
                                            "Main.java": "class Main { Object all = System.getenv(); }\n"})
    assert _env(analyze_env_db(writes))["status"] == "confirmed"


def test_development_dependencies_are_not_evidence(tmp_path):
    root = _project(tmp_path, {
        "package.json": '{\n "dependencies": {"ioredis": "5"},\n "devDependencies": {"pg": "8"}\n}\n',
        "build.gradle": "dependencies {\n  runtimeOnly 'org.postgresql:postgresql'\n  testImplementation 'com.mysql:mysql-connector-j'\n}\n",
    })
    assert _dbs(analyze_env_db(root)) == {
        "postgres": [{"path": "build.gradle", "line_start": 2, "line_end": 2}],
        "redis": [{"path": "package.json", "line_start": 2, "line_end": 2}],
    }


def test_pyproject_runtime_dependencies_only(tmp_path):
    root = _project(tmp_path, {"pyproject.toml": '[project]\ndependencies = [\n  "asyncpg>=0.29",\n]\n'
                                                 '[tool.poetry.group.dev.dependencies]\nredis = "*"\n'})
    assert _dbs(analyze_env_db(root)) == {"postgres": [{"path": "pyproject.toml", "line_start": 3, "line_end": 3}]}


def test_an_unreadable_source_file_is_reported(tmp_path):
    root = _project(tmp_path, {"bad.py": "def (:\n", "app.py": 'import os\nos.getenv("APP_MODE")\n'})
    response = analyze_env_db(root)
    assert response["errors"] == [{"code": "parse_error", "path": "bad.py"}]
    field = _env(response)
    assert field["status"] == "candidate" and field["value"] is None and field["reason"] == "incomplete_scan"
    assert field["candidates"] == [{"value": "APP_MODE",
                                    "evidence": [{"path": "app.py", "line_start": 2, "line_end": 2}]}]


# ---- 읽지 않는 파일 (#483 초안의 오류 코드) ----

def test_a_hardlink_is_not_read(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text('import os\nos.getenv("FROM_OUTSIDE")\n', encoding="utf-8")
    root = tmp_path / "service"
    root.mkdir()
    os.link(outside, root / "app.py")
    response = analyze_env_db(root)
    assert response["errors"] == [{"code": "unsafe_file", "path": "app.py"}]
    assert "FROM_OUTSIDE" not in json.dumps(response)


def test_a_link_to_a_secret_file_is_not_read(tmp_path):
    root = _project(tmp_path, {".env": "A=fake-value-789\n"})
    try:
        os.symlink(root / ".env", root / "application.properties")
    except OSError:
        pytest.skip("심볼릭 링크를 만들 수 없는 환경")
    response = analyze_env_db(root)
    assert response["errors"] == [{"code": "unsafe_file", "path": "application.properties"}]
    assert "fake-value-789" not in json.dumps(response)


def test_a_large_file_is_reported_and_skipped(tmp_path):
    root = _project(tmp_path, {"big.py": "#" * 30_000 + "\n"})
    assert analyze_env_db(root)["errors"] == [{"code": "too_large", "path": "big.py"}]


def test_test_and_build_output_folders_are_not_read(tmp_path):
    root = _project(tmp_path, {
        "app.py": 'import os\nos.getenv("DATABASE_URL")\n',
        "test/test_app.py": 'import os\nos.getenv("TEST_DB_URL")\n',
        "dist/bundle.js": "process.env.OLD_NAME;\n",
        "test/requirements.txt": "redis\n",
    })
    response = analyze_env_db(root)
    assert _env(response)["value"] == ["DATABASE_URL"]
    assert _dbs(response) == {}


def test_node_fallback_values_never_reach_the_result(tmp_path):
    root = _project(tmp_path, {"server.js": 'const p = process.env.DB_PASSWORD || "fake-node-pass-123";\n'})
    text = json.dumps(analyze_env_db(root), ensure_ascii=False)
    assert "DB_PASSWORD" in text
    assert "fake-node-pass-123" not in text


def test_spring_default_values_never_reach_the_result(tmp_path):
    root = _project(tmp_path, {
        "src/main/resources/application.properties": "spring.datasource.password=${DB_PASSWORD:fake-spring-pass-123}\n",
    })
    text = json.dumps(analyze_env_db(root), ensure_ascii=False)
    assert "DB_PASSWORD" in text
    assert "fake-spring-pass-123" not in text
