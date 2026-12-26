"""④ 도구의 실제 연결(#417 PoC). B의 빌드 함수는 주입으로 대신한다(인터페이스는 가정, 확인 전)."""
from __future__ import annotations

import pytest

from server_guard.build_run import analyze_build_run, run_part
from server_guard.build_run_mock import mock_analyze_build_run
from server_guard.poc_fields import field

DOCKERFILE = 'FROM python:3.12\nCMD ["uvicorn", "main:app", "--port", "8000"]\n'


def _build(_root):
    return {"fields": {"build_tool": field("confirmed", "pip"), "build_command": field("not_applicable", reason="install_only")}, "errors": []}


def _root(tmp_path):
    (tmp_path / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
    return tmp_path


def test_same_shape_as_the_mock(tmp_path):
    real, mock = analyze_build_run(_root(tmp_path), build=_build), mock_analyze_build_run(".", "success")
    assert set(real) == set(mock) and set(real["fields"]) == set(mock["fields"])
    assert real["run_status"] == "success"


def test_build_failure_keeps_start_command(tmp_path):
    def boom(_root):
        raise ValueError("bad config")

    result = analyze_build_run(_root(tmp_path), build=boom)
    assert result["run_status"] == "partial_failure"
    assert result["fields"]["start_command"]["status"] == "confirmed"
    assert result["fields"]["build_tool"]["status"] == "unknown"
    assert "bad config" not in str(result)          # 예외 문구는 그대로 내보내지 않는다


def test_invalid_root_is_failure(tmp_path):
    result = analyze_build_run(tmp_path / "nope", build=_build)
    assert (result["run_status"], result["fields"]) == ("failure", {})


def test_paths_and_free_text_from_the_build_function_are_not_passed_through(tmp_path):
    def leaky(_root):
        return {"fields": {"build_tool": field("confirmed", "pip", [{"path": "/private/x/requirements.txt", "line_start": 1, "line_end": 1}],
                                               reason="opened /private/x")},
                "errors": [{"code": "Traceback: boom", "path": "/private/x"}]}

    result = analyze_build_run(_root(tmp_path), build=leaky)
    assert "/private/x" not in str(result) and "Traceback" not in str(result)
    assert result["run_status"] == "partial_failure" and result["fields"]["build_command"]["reason"] == "build_analysis_failed"


def _fields(**items):
    def build(_root):
        return {"fields": {"build_tool": field("confirmed", "pip"), "build_command": field("not_applicable"), **items}, "errors": []}
    return build


def test_candidates_are_rebuilt_from_allowed_keys_only(tmp_path):
    proof = [{"path": "/private/x/requirements.txt", "line_start": 1, "line_end": 1},
             {"path": "requirements.txt", "line_start": 1, "line_end": 1, "text": "/private/x"}]
    item = field("candidate", candidates=[{"value": "pip", "evidence": proof, "note": "/private/x"}])
    result = analyze_build_run(_root(tmp_path), build=_fields(build_tool=item))
    assert "/private/x" not in str(result)
    assert result["fields"]["build_tool"]["candidates"] == [
        {"value": "pip", "evidence": [{"path": "requirements.txt", "line_start": 1, "line_end": 1}]}]


@pytest.mark.parametrize("value", [
    "/Users/someone/venv/bin/pip install .", "pip install -r /private/x/requirements.txt", "make -I/home/someone/include",
    "pip install --index-url https://user:Zq9xV2mN7rT4@host/simple", "npm run build\nZq9xV2mN7rT4",
    {"raw": "Zq9xV2mN7rT4"}, ["Zq9xV2mN7rT4"],
])
@pytest.mark.parametrize("as_candidate", [False, True])
def test_an_unsafe_build_value_is_dropped(tmp_path, value, as_candidate):
    item = (field("candidate", candidates=[{"value": value, "evidence": []}]) if as_candidate else field("confirmed", value))
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=item))
    assert "Zq9xV2mN7rT4" not in str(result) and "/private/x" not in str(result) and "someone" not in str(result)
    assert (result["fields"]["build_command"]["status"], result["run_status"]) == ("unknown", "partial_failure")


@pytest.mark.parametrize("value", ["npm run build", "./gradlew build -x test", "pip install -r requirements.txt"])
def test_an_ordinary_build_command_is_kept(tmp_path, value):
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert result["fields"]["build_command"]["value"] == value


@pytest.mark.parametrize("value", [
    "vite build --config apps/home/vite.config.ts", "vite build --config=apps/home/vite.config.ts",
    "tsc -p services/root/tsconfig.json", "npm --prefix packages/private/web run build",
    "node tools/Users/build.js", "webpack --config ./apps/home/webpack.config.js", "make -C var/folders/site",
    "node ./home/build.js", "tsc -p ../shared/root/tsconfig.json", "node my-app/private/build.js", "node a_b/home/c.js",
])
def test_a_relative_path_through_a_home_like_folder_is_not_a_local_path(tmp_path, value):
    """`apps/home/…`의 `home`은 저장소 안의 폴더 이름이다. 절대 경로·홈 경로·드라이브 경로만 로컬 경로다."""
    item = field("confirmed", value, [{"path": "apps/home/Dockerfile", "line_start": 3, "line_end": 3}])
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=item))
    assert result["fields"]["build_command"] == field("confirmed", value, [{"path": "apps/home/Dockerfile", "line_start": 3, "line_end": 3}])
    assert result["run_status"] == "success"


@pytest.mark.parametrize("value", [
    "cc -I/home/someone/include main.c", "cc -isystem/Users/someone/sdk main.c", "cc --sysroot/home/someone main.c",
    "make PREFIX=/home/someone", "tool --out /home/someone/out", "tool --out=~/out", "tool a:/root/someone",
    "tool 'C:\\Users\\someone\\out'", "tool --out=C:/Users/someone", "tool -oC:\\someone", "tool \\\\host\\someone",
    "tool x,/private/someone", 'tool "/var/folders/someone"', "cp ~someone/x y",
    "tool x@/Users/someone/y", "tool {/home/someone/y}", "tool [/root/someone/y]", "tool x+/private/someone/y", "tool $(/var/folders/someone/y)",
])
def test_an_absolute_home_or_drive_path_is_still_a_local_path(tmp_path, value):
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert "someone" not in str(result)
    assert (result["fields"]["build_command"]["status"], result["run_status"]) == ("unknown", "partial_failure")


@pytest.mark.parametrize("path", ["/home/someone/Dockerfile", "~/Dockerfile", "C:\\someone\\Dockerfile", "../someone/Dockerfile",
                                  "\\\\host\\someone\\Dockerfile"])
def test_an_evidence_path_outside_the_service_root_is_still_dropped(tmp_path, path):
    item = field("confirmed", "npm run build", [{"path": path, "line_start": 1, "line_end": 1}])
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=item))
    assert "someone" not in str(result) and result["fields"]["build_command"]["evidence"] == []


@pytest.mark.parametrize("value", [
    "npm run build:auth", "npm run build:token", "pnpm run auth:build", "yarn build:oauth", "yarn run build:author",
    "npm --prefix web run build:auth", "npm run build:auth -- --prod", "./gradlew :auth-service:bootJar",
    "gradle :auth:compileJava :auth:bootJar", "./gradlew :auth:bootJar -x test",
    "./gradlew --no-daemon :auth:bootJar", "gradle -q :auth:bootJar --stacktrace :token:test",
])
def test_a_script_or_task_name_that_mentions_secrets_is_kept(tmp_path, value):
    """`build:auth`의 `auth`는 스크립트 이름이지 비밀값이 아니다."""
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert result["fields"]["build_command"]["value"] == value


@pytest.mark.parametrize("value", [
    "npm run set-token Zq9xV2mN7rT4", "npm run token:set Zq9xV2mN7rT4", "npm run token -- Zq9xV2mN7rT4",
    "yarn auth:login Zq9xV2mN7rT4", "./gradlew :token:set Zq9xV2mN7rT4", "npm run db:pass -pZq9xV2mN7rT4",
    "npm run build:auth -- --token=Zq9xV2mN7rT4", "npm run build -- --api-key Zq9xV2mN7rT4",
    "npm run token=Zq9xV2mN7rT4", "gradle -Pauth.password=Zq9xV2mN7rT4 :auth:bootJar",
    "yarn config set npmAuthToken:Zq9xV2mN7rT4", "echo build:token:Zq9xV2mN7rT4",
    "./gradlew :token:set -x -pZq9xV2mN7rT4", "gradle token:set -x --value=Zq9xV2mN7rT4",
    "./gradlew build:auth --args token:Zq9xV2mN7rT4", "./gradlew --args token:Zq9xV2mN7rT4",
    "gradle -p token:Zq9xV2mN7rT4 build", "gradle :auth:bootRun --project-prop token:Zq9xV2mN7rT4",
])
def test_a_value_next_to_a_secret_name_is_still_dropped(tmp_path, value):
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert "Zq9xV2mN7rT4" not in str(result)
    assert result["fields"]["build_command"]["status"] == "unknown"


def test_a_key_shaped_script_name_is_still_dropped(tmp_path):
    key = "AKIA" + "Q" * 16
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", f"npm run {key}")))
    assert key not in str(result)


def test_environment_names_that_mention_secrets_are_kept_but_values_are_not(tmp_path):
    def inspect(_root):
        return {"fields": {"env_names": field("confirmed", ["DB_PASSWORD", "API_TOKEN"]),
                           "db_candidates": field("confirmed", candidates=[{"value": "mysql", "evidence": []}])}, "errors": []}

    fields, errors = run_part(inspect, _root(tmp_path), ("env_names", "db_candidates"), "env_analysis_failed")
    assert fields["env_names"]["value"] == ["DB_PASSWORD", "API_TOKEN"] and not errors
    assert [c["value"] for c in fields["db_candidates"]["candidates"]] == ["mysql"]

    def leaky(_root):
        return {"fields": {"env_names": field("confirmed", ["DB_PASSWORD=Zq9xV2mN7rT4"]),
                           "db_candidates": field("candidate", candidates=[{"value": "mysql://u:Zq9xV2mN7rT4@h/d"}])}}

    fields, errors = run_part(leaky, _root(tmp_path), ("env_names", "db_candidates"), "env_analysis_failed")
    assert "Zq9xV2mN7rT4" not in str(fields) and errors


_TOKEN_SHAPED = "AKIA" + "Q7" * 8                        # 키 형식만 흉내 낸 값(실제 키가 아니다)


@pytest.mark.parametrize("name,item", [
    ("build_tool", field("confirmed", _TOKEN_SHAPED)),
    ("build_tool", field("candidate", candidates=[{"value": _TOKEN_SHAPED, "evidence": []}])),
])
def test_a_key_shaped_name_is_not_passed_through(tmp_path, name, item):
    result = analyze_build_run(_root(tmp_path), build=_fields(**{name: item}))
    assert _TOKEN_SHAPED not in str(result) and result["fields"][name]["status"] == "unknown"


def test_a_key_shaped_environment_or_database_name_is_not_passed_through(tmp_path):
    def inspect(_root):
        return {"fields": {"env_names": field("confirmed", [_TOKEN_SHAPED]),
                           "db_candidates": field("candidate", candidates=[{"value": _TOKEN_SHAPED, "evidence": []}])}}

    fields, errors = run_part(inspect, _root(tmp_path), ("env_names", "db_candidates"), "env_analysis_failed")
    assert _TOKEN_SHAPED not in str(fields) and errors
