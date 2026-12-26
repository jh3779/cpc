"""④ 도구의 실제 연결(#417 PoC). B의 빌드 함수는 주입으로 대신한다(인터페이스는 가정, 확인 전)."""
from __future__ import annotations

import re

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


_SCOPED = ["packages/@workspace/home/build.js", "./packages/@workspace/home/build.js", "@workspace/home/build.js",
           "node_modules/@scope/private/cli.js", "apps/@a/@b/root/x.js", "../@shared/home/build.js", "packages/@my-org.web/Users/x.js"]


@pytest.mark.parametrize("path", _SCOPED)
@pytest.mark.parametrize("around", ["node {p}", 'node "{p}"', "node '{p}'", "tool --config={p}", "OUT={p} tool build"])
def test_a_relative_path_under_a_scoped_folder_is_not_a_local_path(tmp_path, around, path):
    """`packages/@workspace/home/…`처럼 `@`로 시작하는 폴더 이름(npm 범위 이름)도 상대 경로의 한 마디다. 값과 근거를 모두 남긴다."""
    value, proof = around.format(p=path), [{"path": path.removeprefix("./").removeprefix("../"), "line_start": 3, "line_end": 3}]
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value, proof)))
    assert result["fields"]["build_command"] == field("confirmed", value, proof) and result["run_status"] == "success"


@pytest.mark.parametrize("value", [
    "tool x@/Users/someone/y", "tool a/x@/Users/someone/y", "tool a/@/Users/someone/y", "tool @/Users/someone/y", "tool @/home/someone/y",
    "tool a@b/home/someone/y", "tool a/b@c/home/someone/y", "tool @@x/home/someone/y", "tool a/@x@/home/someone/y", "tool x@@y/root/someone",
    'tool "x@/private/someone/y"', "OUT=x@/var/folders/someone/y tool", "scp someone@host:/home/someone/y .", "tool -I@x/home/someone/y",
])
def test_an_at_sign_anywhere_but_the_start_of_a_folder_name_does_not_make_a_path_relative(tmp_path, value):
    """`@`를 폴더 이름 맨 앞 한 글자로만 인정한다. `x@/Users/…`·`@/Users/…`는 전처럼 막는다."""
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert "someone" not in str(result) and result["fields"]["build_command"]["status"] == "unknown"


@pytest.mark.parametrize("path", ["x@/home/someone/Dockerfile", "a/x@/home/someone/Dockerfile", "@/home/someone/Dockerfile", "a/@/Users/someone/Dockerfile"])
def test_an_evidence_path_with_a_stray_at_sign_is_still_dropped(tmp_path, path):
    item = field("confirmed", "npm run build", [{"path": path, "line_start": 1, "line_end": 1}])
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=item))
    assert "someone" not in str(result) and result["fields"]["build_command"]["evidence"] == []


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


@pytest.mark.parametrize("value", [
    'cc "-I/home/someone/include" main.c', "cc '-I/home/someone/include' main.c", "CFLAGS=-I/home/someone/include make",
    'cc "-I/opt/someone/include" main.c', "cc '-L/opt/someone/lib' main.c", "CFLAGS=-I/opt/someone make", "cc -I/opt/someone main.c",
    "cc '-isystem/Users/someone/sdk' main.c",
    'tool "--sysroot/Users/someone"', "tool $PREFIX/Users/someone/y", "tool ${PREFIX}/home/someone/y", "tool a,b/home/someone/y",
    "tool -Lapps/home/someone", "tool x:apps/root/someone",
])
def test_a_path_glued_to_a_quoted_or_assigned_option_is_still_a_local_path(tmp_path, value):
    """옵션 앞의 따옴표·대입은 경로를 가리지 못한다. 상대 경로로 볼 수 있는 것은 공백·따옴표·`=` 바로 뒤에서 이름으로 시작하는 것뿐이다."""
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert "someone" not in str(result)
    assert (result["fields"]["build_command"]["status"], result["run_status"]) == ("unknown", "partial_failure")


@pytest.mark.parametrize("value", [
    'vite build --config "apps/home/vite.config.ts"', "vite build --config 'apps/home/vite.config.ts'",
    "OUT=dist/private/web vite build", "node ../../tools/root/build.js", "node .config/home/build.js",
])
def test_a_quoted_or_assigned_relative_path_is_kept(tmp_path, value):
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert (result["fields"]["build_command"]["value"], result["run_status"]) == (value, "success")


@pytest.mark.parametrize("value", [
    "cc -Isrc/include -Llib/x86 main.c", "cc -isystem third_party/include main.c", "javac -cp lib/app.jar Main.java",
    "cc -Isrc/include main.c", "tool --out-dir/dist build", "make -Csub/dir", 'cc "-Isrc/include" main.c',
])
def test_a_relative_path_glued_to_an_option_is_not_a_local_path(tmp_path, value):
    """옵션에 붙여 쓴 것이 절대 경로일 때만 막는다(`-I/opt/include`). `-Isrc/include`는 저장소 안 경로다."""
    result = analyze_build_run(_root(tmp_path), build=_fields(build_command=field("confirmed", value)))
    assert (result["fields"]["build_command"]["value"], result["run_status"]) == (value, "success")


def test_a_bad_build_field_and_a_bad_error_list_are_reported_once(tmp_path):
    def build(_root):
        return {"fields": {"build_tool": field("confirmed", 5), "build_command": field("confirmed", "npm run build")},
                "errors": [1, None, {"code": "parse_error", "path": "package.json"}]}

    result = analyze_build_run(_root(tmp_path), build=build)
    assert result["errors"].count({"code": "build_analysis_failed", "path": None}) == 1
    assert {"code": "parse_error", "path": "package.json"} in result["errors"]
    assert (result["fields"]["build_tool"]["status"], result["fields"]["build_command"]["value"]) == ("unknown", "npm run build")


# ---- 끼운 함수의 결과를 읽는 도중 어디서 예외가 나든 밖으로 나가지 않고, 그 자리(필드 하나·오류 한 건)에서 끝난다 ----
class _Trap(dict):
    """`keys`에 든 키를 읽으면 예외를 내는 사전(`get`과 `[]` 모두). `keys`가 없으면 어느 키든."""

    def __init__(self, data, *keys):
        super().__init__(data)
        self._keys = keys

    def _check(self, key):
        if not self._keys or key in self._keys:
            raise ValueError("opened /private/x")

    def get(self, key, default=None):
        self._check(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self._check(key)
        return super().__getitem__(key)


class _TrapList(list):
    def __iter__(self):
        raise ValueError("opened /private/x")


_PROOF = {"path": "requirements.txt", "line_start": 1, "line_end": 1}
_GOOD = {"code": "parse_error", "path": "a.toml"}, {"code": "too_large", "path": "b.toml"}


def _tool(**changes):
    return {**field("confirmed", "pip", [dict(_PROOF)]), **changes}


def _chosen(**changes):
    return {**field("candidate", None, [], [{"value": "pip", "evidence": [dict(_PROOF)]}], "conflicting_evidence"), **changes}


_FIELD_TRAPS = {
    "taking the field out": lambda fields: _Trap(fields, "build_tool"),
    "any read of the field": lambda fields: {**fields, "build_tool": _Trap(_tool())},
    **{f"reading {key}": (lambda key: lambda fields: {**fields, "build_tool": _Trap(_tool(), key)})(key)
       for key in ("status", "value", "candidates", "evidence", "reason")},
    "walking the evidence": lambda fields: {**fields, "build_tool": _tool(evidence=_TrapList([dict(_PROOF)]))},
    "any read of an evidence entry": lambda fields: {**fields, "build_tool": _tool(evidence=[_Trap(_PROOF)])},
    "reading an evidence line": lambda fields: {**fields, "build_tool": _tool(evidence=[_Trap(_PROOF, "line_end")])},
    "walking the candidates": lambda fields: {**fields, "build_tool": _chosen(candidates=_TrapList([{"value": "pip"}]))},
    "any read of a candidate": lambda fields: {**fields, "build_tool": _chosen(candidates=[_Trap({"value": "pip"})])},
    "walking a candidate's evidence": lambda fields: {**fields, "build_tool": _chosen(
        candidates=[{"value": "pip", "evidence": _TrapList([dict(_PROOF)])}])},
}


@pytest.mark.parametrize("where", _FIELD_TRAPS)
def test_an_exception_while_reading_one_field_stays_in_that_field(tmp_path, where):
    fields = {"build_tool": _tool(), "build_command": field("confirmed", "npm run build")}
    result = analyze_build_run(_root(tmp_path), build=lambda _root: {"fields": _FIELD_TRAPS[where](fields), "errors": [dict(_GOOD[0])]})
    got = result["fields"]
    assert (got["build_tool"]["status"], got["build_tool"]["reason"]) == ("unknown", "build_analysis_failed")
    assert (got["build_command"]["status"], got["build_command"]["value"]) == ("confirmed", "npm run build")
    assert got["start_command"]["status"] == "confirmed" and result["run_status"] == "partial_failure"
    assert result["errors"].count({"code": "build_analysis_failed", "path": None}) == 1 and dict(_GOOD[0]) in result["errors"]
    assert "/private/x" not in str(result)


_ERROR_TRAPS = {
    "any read of an entry": lambda: [dict(_GOOD[0]), _Trap({"code": "io_error", "path": "c.toml"}), dict(_GOOD[1])],
    "reading an entry's code": lambda: [dict(_GOOD[0]), _Trap({"code": "io_error", "path": "c.toml"}, "code"), dict(_GOOD[1])],
    "reading an entry's path": lambda: [dict(_GOOD[0]), _Trap({"code": "io_error", "path": "c.toml"}, "path"), dict(_GOOD[1])],
    "two broken entries": lambda: [_Trap({}), dict(_GOOD[0]), _Trap({"code": "io_error"}, "path"), dict(_GOOD[1])],
}


@pytest.mark.parametrize("where", _ERROR_TRAPS)
def test_an_exception_while_reading_one_error_entry_stays_in_that_entry(tmp_path, where):
    """틀린 항목 하나는 실패 한 건으로 적고, 그 앞뒤의 멀쩡한 항목과 필드 판정은 그대로 남긴다."""
    fields = {"build_tool": _tool(), "build_command": field("confirmed", "npm run build")}
    result = analyze_build_run(_root(tmp_path), build=lambda _root: {"fields": fields, "errors": _ERROR_TRAPS[where]()})
    got = result["fields"]
    assert (got["build_tool"]["value"], got["build_command"]["value"], got["start_command"]["status"]) == ("pip", "npm run build", "confirmed")
    assert [e for e in result["errors"] if e["code"] != "build_analysis_failed"] == [dict(e) for e in _GOOD]
    assert result["errors"].count({"code": "build_analysis_failed", "path": None}) == 1 and result["run_status"] == "partial_failure"
    assert "/private/x" not in str(result) and "io_error" not in str(result)


@pytest.mark.parametrize("errors", [_TrapList([dict(_GOOD[0])]), "unreadable"], ids=["walking the list", "reading the list"])
def test_an_error_list_that_cannot_be_read_keeps_the_fields(tmp_path, errors):
    fields = {"build_tool": _tool(), "build_command": field("confirmed", "npm run build")}
    answer = _Trap({"fields": fields, "errors": []}, "errors") if errors == "unreadable" else {"fields": fields, "errors": errors}
    result = analyze_build_run(_root(tmp_path), build=lambda _root: answer)
    got = result["fields"]
    assert (got["build_tool"]["value"], got["build_command"]["value"], got["start_command"]["status"]) == ("pip", "npm run build", "confirmed")
    assert result["errors"] == [{"code": "build_analysis_failed", "path": None}] and "/private/x" not in str(result)


@pytest.mark.parametrize("answer", [
    _Trap({"fields": {}, "errors": []}), _Trap({"fields": {"build_tool": _tool()}, "errors": []}, "fields"),
    {"fields": _Trap({"build_tool": _tool(), "build_command": field("confirmed", "npm run build")}), "errors": [dict(_GOOD[0])]},
], ids=["any read of the result", "reading the fields", "any read inside the fields"])
def test_a_result_whose_fields_cannot_be_read_still_returns_the_start_command(tmp_path, answer):
    result = analyze_build_run(_root(tmp_path), build=lambda _root: answer)
    got = result["fields"]
    assert got["start_command"]["status"] == "confirmed" and result["run_status"] == "partial_failure"
    assert {got[name]["reason"] for name in ("build_tool", "build_command")} == {"build_analysis_failed"}
    assert result["errors"].count({"code": "build_analysis_failed", "path": None}) == 1 and "/private/x" not in str(result)


# `main`(6e67a950)이 쓰던 판정식. 좁힌 뒤에도 이 식이 막던 절대 경로는 모두 막혀야 한다.
_FORMER_RULE = re.compile(r"(?:^|[=\s\"':,(;|&<>])(?:/|~|\\|[A-Za-z]:[\\/])|/(?:Users|home|root|private|var/folders)/|[A-Za-z]:\\")
_ABSOLUTE = ["/home/someone/x", "/Users/someone/x", "/root/someone", "/private/someone/x", "/var/folders/someone/x",
             "~/someone", "~someone/x", "C:\\someone", "C:/someone", "\\\\host\\someone", "/opt/someone/x"]
_AROUND = ["{p}", "tool {p}", 'tool "{p}"', "tool '{p}'", "tool --o={p}", "tool --o {p}", "tool -I{p}", 'tool "-I{p}"',
           "tool '-I{p}'", "X=-I{p} tool", "tool --long-opt{p}", 'tool "--long-opt{p}"', "tool x@{p}", "tool {{{p}}}", "tool [{p}]",
           "tool $P{p}", "tool ${{P}}{p}", "tool a,{p}", "tool a:{p}", "tool ({p})", "tool <{p}", "tool x+{p}", "tool `{p}`",
           "tool x{p}", "tool x-y{p}", "tool x.y{p}", "tool x_y{p}", "tool 9{p}", "tool --a=b{p}", "tool 'a b'{p}", "tool #{p}", "tool %{p}",
           "tool @x{p}", "tool a/@x{p}", "tool --a=@x{p}", "tool @{p}", "tool a/@{p}", "tool a/x@{p}", "tool a@b{p}", "tool @@x{p}", "tool -I@x{p}"]


# 좁혀서 새로 통과하는 것은 이것뿐이다: 이름 글자 바로 뒤에 붙어 상대 경로의 한 마디가 되는 사용자·시스템 폴더(`x/home/…`).
# 폴더 이름은 `@`로 시작할 수 있다(`@x/home/…`, `a/@x/home/…`). `@`만 있거나 이름 중간·끝에 있으면 아니다.
_NOW_RELATIVE = dict.fromkeys(("tool x{p}", "tool x-y{p}", "tool x.y{p}", "tool x_y{p}", "tool 9{p}", "tool --a=b{p}",
                               "tool @x{p}", "tool a/@x{p}", "tool --a=@x{p}"), _ABSOLUTE[:5])


@pytest.mark.parametrize("around", _AROUND)
def test_narrowing_lets_through_no_absolute_path_the_former_rule_blocked(around):
    from server_guard.build_run import _text

    for path in _ABSOLUTE:
        value = around.format(p=path)
        if path in _NOW_RELATIVE.get(around, ()):
            assert _FORMER_RULE.search(value) and _text(value), value          # 의도한 변화
        elif _FORMER_RULE.search(value):
            assert not _text(value), value


@pytest.mark.parametrize("path", ["/home/someone/Dockerfile", "~/Dockerfile", "C:\\someone\\Dockerfile", "../someone/Dockerfile",
                                  "\\\\host\\someone\\Dockerfile", "x@/home/someone/Dockerfile", "$P/Users/someone/Dockerfile",
                                  "-I/private/someone/Dockerfile"])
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
