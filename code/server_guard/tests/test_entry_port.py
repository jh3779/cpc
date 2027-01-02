"""② 진입점·내부 포트(#417 PoC). ④가 뽑은 시작 명령을 입력으로 받는다. EXPOSE만으로는 확정하지 않는다."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from server_guard.entry_port import analyze_entry_port, port_sources
from server_guard.poc_fields import field


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _start(*argv: str, condition: str = "docker") -> dict:
    return field("confirmed", {"argv": list(argv), "condition": condition})


def _run(root: Path, start: dict) -> tuple[dict, dict]:
    fields = analyze_entry_port(root, start)["fields"]
    return fields["entry"], fields["port"]


def test_uvicorn_module_and_port_argument(tmp_path):
    root = _repo(tmp_path, {"app/main.py": "app = FastAPI()\n"})
    entry, port = _run(root, _start("uvicorn", "app.main:app", "--port", "9000"))
    assert (entry["status"], entry["value"]) == ("confirmed", "app.main:app")
    assert (port["status"], port["value"]) == ("confirmed", 9000)


def test_node_file_in_sub_path(tmp_path):
    root = _repo(tmp_path, {"src/server/boot.js": "const app = express();\napp.listen(4100);\n"})
    entry, port = _run(root, _start("node", "src/server/boot.js", condition="package_script"))
    assert entry["value"] == "src/server/boot.js"
    assert port["value"] == 4100 and port["evidence"] == [{"path": "src/server/boot.js", "line_start": 2, "line_end": 2}]


def test_environment_default_stays_candidate(tmp_path):
    root = _repo(tmp_path, {"server.js": "app.listen(process.env.PORT || 3000);\n"})
    _, port = _run(root, _start("node", "server.js"))
    assert port["status"] == "candidate" and port["reason"] == "env_default"
    assert [c["value"] for c in port["candidates"]] == [3000]


def test_expose_alone_does_not_confirm(tmp_path):
    root = _repo(tmp_path, {"server.js": "start();\n", "Dockerfile": "FROM node:20\nEXPOSE 3000\n"})
    _, port = _run(root, _start("node", "server.js"))
    assert (port["status"], port["value"], port["reason"]) == ("unknown", None, "expose_only")


def test_framework_default_is_not_guessed(tmp_path):
    root = _repo(tmp_path, {"main.py": "app = FastAPI()\n"})
    _, port = _run(root, _start("uvicorn", "main:app"))
    assert (port["status"], port["reason"]) == ("unknown", "port_not_declared")


def test_spring_boot_class_and_properties_port(tmp_path):
    root = _repo(tmp_path, {
        "src/main/java/demo/DemoApplication.java": "@SpringBootApplication\npublic class DemoApplication {\n  public static void main(String[] a) {}\n}\n",
        "src/main/resources/application.properties": "server.port=8081\n"})
    entry, port = _run(root, _start("java", "-jar", "app.jar"))
    assert entry["value"] == "src/main/java/demo/DemoApplication.java"
    assert port["value"] == 8081


def test_command_line_port_wins_over_properties(tmp_path):
    root = _repo(tmp_path, {"src/main/resources/application.properties": "server.port=8081\n"})
    _, port = _run(root, _start("java", "-jar", "app.jar", "--server.port=9090"))
    assert port["value"] == 9090


@pytest.mark.parametrize("target", ["../outside.js", "/etc/hosts", "missing.js"])
def test_entry_outside_or_missing_is_not_confirmed(tmp_path, target):
    (tmp_path / "outside.js").write_text("app.listen(1);\n", encoding="utf-8")
    entry, port = _run(_repo(tmp_path, {"a.txt": "x\n"}), _start("node", target))
    assert entry["status"] == "unknown" and port["status"] == "unknown"


def test_unknown_start_command_gives_unknown(tmp_path):
    entry, port = _run(_repo(tmp_path, {"app.py": "x = 1\n"}), field("unknown", reason="no_run_command"))
    assert (entry["reason"], port["reason"]) == ("no_start_command", "no_start_command")


# ---- 확정하면 안 되는 모양(반례) ----
@pytest.mark.parametrize("program, name, code, status, value", [
    ("node", "server.js", "app.listen(4000);\n", "confirmed", 4000),
    ("python", "app.py", "app.run(port=4000)\n", "confirmed", 4000),
    ("node", "server.js", "app.listen(process.env.PORT || 4000);\n", "candidate", 4000)])
def test_an_argument_that_the_program_does_not_use_is_not_a_port(tmp_path, program, name, code, status, value):
    """`node server.js --port 9000`의 인자는 프로그램에 넘어갈 뿐이다. 코드가 다른 것으로 포트를 정하면 쓰이지 않는다."""
    _, port = _run(_repo(tmp_path, {name: code}), _start(program, name, "--port", "9000"))
    assert port["status"] == status and (port["value"] or [c["value"] for c in port["candidates"]]) in (value, [value])


@pytest.mark.parametrize("program, name, code, values", [
    ("node", "server.js", "const args = minimist(process.argv.slice(2));\napp.listen(args.port);\n", [9000]),
    ("python", "app.py", "args = argparse.ArgumentParser().parse_args()\napp.run(port=args.port)\n", [9000]),
    ("node", "server.js", "if (process.argv.includes('--verbose')) log();\napp.listen(config.port);\n", [9000]),
    ("node", "server.js", "require('./boot');\n", [9000]),
    ("node", "server.js", "app.listen(Number(process.argv[3] || process.env.PORT || 4000));\n", [9000, 4000]),
    ("node", "server.js", "app.listen(process.env.PORT || process.argv[3] || 4000);\n", [9000]),
    ("python", "app.py", 'app.run(port=int(os.environ.get("PORT", args.port)))\n', [9000]),
    ("python", "app.py", 'app.run(port=int(os.environ.get("PORT") or args.port or 4000))\n', [9000]),
    ("python", "app.py", 'app.run(port=int(os.getenv("PORT", args.port) or 4000))\n', [9000]),
    ("python", "app.py", 'app.run(port=int(os.environ.get("PORT", default=args.port)))\n', [9000]),
    ("python", "app.py", 'PORT = os.getenv("PORT", args.port)\napp.run(port=int(PORT or 4000))\n', [9000]),
    ("node", "server.js", "const PORT = process.env.PORT\n  || args.port;\napp.listen(PORT);\n", [9000]),
    ("node", "server.js", "const PORT = Number(process.env.PORT // 배포할 때\n  || args.port);\napp.listen(PORT);\n", [9000]),
    ("node", "server.js", "app.listen(process.env.PORT /* 배포 */ || args.port);\n", [9000]),
    ("node", "server.js", "app.listen(3000);\nadmin.listen(args.port);\n", [9000, 3000])])
def test_an_argument_that_the_program_may_use_stays_a_candidate(tmp_path, program, name, code, values):
    """인자가 포트까지 이어지는지는 확인하지 않으므로 확정하지 않는다. 쓰일 수 있으면 버리지도 않는다."""
    _, port = _run(_repo(tmp_path, {name: code}), _start(program, name, "--port", "9000"))
    assert (port["status"], port["reason"], [c["value"] for c in port["candidates"]]) == ("candidate", "dynamic_value", values)


@pytest.mark.parametrize("name, code, reason", [
    ("server.js", "const PORT = parseInt(process.env.PORT, 10);\napp.listen(PORT);\n", "env_dynamic"), ("server.js", "app.listen(+process.env['PORT'] || 4000);\n", "env_default"),
    ("server.js", 'app.listen(Number(process.env.PORT ?? "4000"));\n', "env_default"), ("server.js", "app.listen(parseInt(process.env.PORT || '4000', 10));\n", "env_default"),
    ("app.py", 'PORT = int(os.getenv("PORT", "4000"))\napp.run(port=PORT)\n', "env_default"), ("app.py", 'app.run(port=int(os.environ.get("PORT") or 4000))\n', "env_default"),
    ("server.js", "app.listen(Number(process.env.PORT || 4000 /* fallback */));\n", "env_default"), ("server.js", "app.listen(process.env.PORT || /* 기본 */ 4000);\n", "env_default"),
    ("server.js", "app.listen(\n  process.env.PORT || // 기본\n  4000,\n);\n", "env_default"), ("server.js", "const PORT = process.env.PORT\n  || 4000;\napp.listen(PORT);\n", "env_default"),
    ("server.js", "const PORT = process.env.PORT || 4000, HOST = '0.0.0.0';\napp.listen(PORT, HOST);\n", "env_default"),
    ("server.js", "const PORT = process.env.PORT // 기본 없음\napp.listen(PORT);\n", "env_dynamic"),
    ("app.py", 'app.run(port=int(os.getenv("PORT", "4000") or 4000))\n', "env_default"), ("app.py", 'app.run(port=int(os.environ.get("PORT", default=4000)))\n', "env_default"),
    ("app.py", 'app.run(port=os.environ["PORT"])\n', "env_dynamic")])
def test_an_argument_is_dropped_when_the_environment_alone_sets_the_port(tmp_path, name, code, reason):
    _, port = _run(_repo(tmp_path, {name: code}), _start("node" if name.endswith(".js") else "python", name, "--port", "9000"))
    assert port["reason"] == reason and [c["value"] for c in port["candidates"]] == ([4000] if reason == "env_default" else [])


@pytest.mark.parametrize("code", [
    "const PORT = 4000\n++n\napp.listen(PORT)\n", "const PORT = 4000\n--n\napp.listen(PORT)\n", "const PORT = 4000\n!ready && wait()\napp.listen(PORT)\n",
    "const PORT = 4000 // 기본\n\n++n\napp.listen(PORT)\n", "const PORT =\n  4000\napp.listen(PORT)\n"])
def test_a_number_ends_where_the_next_statement_starts(tmp_path, code):
    _, port = _run(_repo(tmp_path, {"server.js": "let n = 0;\n" + code}), _start("node", "server.js"))
    assert (port["status"], port["value"]) == ("confirmed", 4000)


@pytest.mark.parametrize("code", [
    "const PORT = Number(process.env.PORT)\n  || 4000 + 1000;\napp.listen(PORT);\n", "app.listen(process.env.PORT || 4000 + 1000);\n",
    "app.listen(Number(process.env.PORT || 4000) + 1000);\n", "app.listen(1000 + Number(process.env.PORT || 4000));\n", "app.listen(process.env.PORT || 4_000);\n",
    "app.listen(process.env.PORT || 4000 * 2);\n", "app.listen(dev ? process.env.PORT || 4000 : 5000);\n", "app.listen(Math.max(8000, process.env.PORT || 4000));\n",
    "app.listen(-process.env.PORT || 4000 - 1);\n", "const PORT = 4000\n  + 1000;\napp.listen(PORT);\n"])
def test_part_of_a_calculation_is_not_a_default(tmp_path, code):
    _, port = _run(_repo(tmp_path, {"server.js": code}), _start("node", "server.js"))
    assert (port["status"], port["value"], port["candidates"]) == ("unknown", None, [])


@pytest.mark.parametrize("code", [
    "app.listen(normalizePort(process.env.PORT || '4000'));\n", "app.listen(parseInt(process.env.PORT, 10) || 4000);\n",
    "app.listen(config.port || process.env.PORT || 4000);\n", "app.listen(+(process.env.PORT || 4000));\n", "app.listen(parseInt(process.env.PORT ?? '4000', 10));\n"])
def test_a_whole_default_is_still_read(tmp_path, code):
    _, port = _run(_repo(tmp_path, {"server.js": code}), _start("node", "server.js"))
    assert (port["status"], port["reason"], [c["value"] for c in port["candidates"]]) == ("candidate", "env_default", [4000])


@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize("code", [
    "const PORT = process.env.PORT || @4000@\napp.listen(PORT)\n", "const PORT = process.env.PORT ?? @4000@ // 기본\n\napp.listen(PORT)\n",
    "const PORT = process.env.PORT ||\n  @4000@\napp.listen(PORT)\n", "const PORT = process.env.PORT\n  || @4000@\napp.listen(PORT)\n",
    "const PORT = process.env[@PORT@] || @4000@\nconst HOST = @0.0.0.0@\napp.listen(PORT, HOST)\n", "const PORT = process.env.PORT || @4000@, HOST = @x@;\napp.listen(PORT, HOST);\n",
    "app.listen(process.env.PORT || @4000@);\n", "app.listen(process.env.PORT || @4000@, () => log(@up@));\n", "app.listen({ port: process.env.PORT || @4000@, host: @x@ });\n"])
def test_a_quoted_default_ends_where_the_quote_ends(tmp_path, code, quote):
    _, port = _run(_repo(tmp_path, {"server.js": code.replace("@", quote)}), _start("node", "server.js"))
    assert (port["status"], port["reason"], [c["value"] for c in port["candidates"]]) == ("candidate", "env_default", [4000])


@pytest.mark.parametrize("code", [
    "const PORT = process.env.PORT || '4000' + offset\napp.listen(PORT)\n", "const PORT = '1' + (process.env.PORT || '4000')\napp.listen(PORT)\n",
    "app.listen('1' + (process.env.PORT || 4000));\n", "app.listen(process.env.PORT || '4000' + '1');\n", "app.listen(process.env.PORT || 'pipe');\n"])
def test_text_next_to_a_quoted_default_is_not_lost(tmp_path, code):
    _, port = _run(_repo(tmp_path, {"server.js": code}), _start("node", "server.js"))
    assert (port["status"], port["candidates"]) == ("unknown", [])


@pytest.mark.parametrize("name, code", [("server.js", f"app.listen({value});\n") for value in (
    'parseInt(process.env.PORT || "4000", 10) || 3000', "Number(process.env.PORT || 4000) || 3000", "process.env.PORT || 4000 || 3000", "+(process.env.PORT ?? 4000) || config.port",
    "Number(process.env.PORT || 4000 || base + 1) || 3000", "parseInt(process.env.PORT || '4000' || pick(1, 2), 10)", "Number(process.env.PORT || 4000) || (dev ? 1 : 2)",
    "Number(process.env.PORT || 4000) || config?.port")] + [
    ("server.js", "const PORT = parseInt(process.env.PORT || '4000', 10)\n  || 3000\napp.listen(PORT)\n")] + [("app.py", f"app.run(port={value})\n") for value in (
    'int(os.getenv("PORT", "4000")) or 3000', 'int(os.getenv("PORT", "4000") or 3000)', 'int(os.getenv("PORT", 4000) or args.port or 3000)', 'int(os.environ.get("PORT", default="4000")) or 3000',
    'int(os.getenv("PORT", "0")) or 4000', 'int(os.getenv("PORT", "0")) or 4000 or 3000', 'int(os.getenv("PORT") or 0 or 4000 or 3000)', 'int(os.getenv("PORT") or os.getenv("APP_PORT") or 4000)', 'int(os.getenv("PORT", "") or 4000)', 'int(os.getenv("PORT") or "4000")')])
def test_a_later_fallback_does_not_hide_the_default(tmp_path, name, code):
    """환경변수가 없으면 4000이다. 뒤의 값은 환경변수를 숫자로 바꾸지 못할 때만 쓰인다."""
    _, port = _run(_repo(tmp_path, {name: code}), _start("node" if name.endswith(".js") else "python", name))
    assert (port["status"], port["reason"], [c["value"] for c in port["candidates"]]) == ("candidate", "env_default", [4000])


@pytest.mark.parametrize("value", ['int(os.environ["PORT"]) or 3000', 'int(os.environ["PORT"] or 3000)', 'int(os.environ.get("PORT")) or 3000', 'int(os.getenv("PORT", "")) or 3000',
                                   'int(os.getenv("PORT", "x")) or 3000', 'int(os.getenv("PORT") or args.port or 3000)', 'int(os.getenv("PORT", args.port) or 3000)', 'int(os.getenv("PORT", "4000"), 8)',
                                   'int(os.getenv("PORT") or os.getenv(os.environ["PORT_NAME"], "4000"))', 'int(os.getenv(pick(), "4000"))', 'int(os.getenv("PORT", "4000", "x"))', 'int(os.getenv("PORT", fallback="1") or 3000)',
                                   'int(os.getenv(5, "4000"))', 'int(os.getenv("PORT", key="PORT") or 3000)'])
def test_a_fallback_that_is_not_reached_without_the_variable_is_not_a_default(tmp_path, value):
    """환경변수가 없으면 그 자리에서 오류가 나므로 3000을 쓰지 못한다."""
    _, port = _run(_repo(tmp_path, {"app.py": f"app.run(port={value})\n"}), _start("python", "app.py"))
    assert (port["reason"], port["candidates"]) == ("env_dynamic", [])


@pytest.mark.parametrize("value, used", [
    ("(Number(process.env.PORT) ?? 4000) || 3000", 3000), ("+(process.env.PORT ?? 4000) || 3000", 4000), ("Number(process.env.PORT) || Number('') || 3000", 3000), ("process.env.PORT || '' || 3000", 3000),
    ("process.env.PORT || undefined || 3000", 3000), ("process.env.PORT ?? null ?? 3000", 3000), ("parseInt(process.env.PORT || 'x', 10) || 3000", 3000), ("process.env.PORT || `4000`", 4000),
    ("parseInt(process.env.PORT || '4000abc') || 3000", 4000), ("Number(process.env.PORT) ?? 4000", None), ("Number(process.env.PORT || '4000abc')", None), ("String(process.env.PORT) || 3000", None),
    ("process.env.PORT || pick() || 3000", None), ("process.env.PORT ?? '' ?? 3000", None), ("process.env.PORT || 04000", None), ("double(process.env.PORT || 4000)", None),
    ("process.env.PORT || config.port || 3000", None), ("parseInt(process.env.PORT || '4000', 8)", None), ("process.env.PORT || `${base}`", None),
    ("process.env.PORT || (config.port || process.env.ALT || 3000)", None),
    ("parseInt(process.env.PORT || '４０００/tcp', 10) || 3000", 3000), ("Number(process.env.PORT || '４０００')", None), ("process.env.PORT || '４０００'", None), ("parseInt(process.env.PORT || '/4000', 10) || 3000", 3000),
    ("process.env[pick()] || 4000", None), ("process.env[names.web.port] || 4000", None), ("process.env[name] || 4000", 4000), ("process.env?.PORT || 4000", 4000), ("process.env?.['PORT'] || 4000", 4000)])
def test_the_default_is_the_value_the_program_really_uses(tmp_path, value, used):
    _, port = _run(_repo(tmp_path, {"server.js": f"const PORT = {value};\napp.listen(PORT);\n"}), _start("node", "server.js"))
    assert [c["value"] for c in port["candidates"]] == ([] if used is None else [used])


@pytest.mark.parametrize("value, name", [('int(os.getenv("PORT", "4000")) or 3000', "PORT"), ('int(os.getenv("APP_PORT") or 4000)', "APP_PORT")])
def test_the_name_is_read_from_the_same_place_as_the_default(value, name):
    assert port_sources(f"app.run(port={value})\n", "app.py", 1, 4000) == [(name, 1)]


@pytest.mark.parametrize("value", [
    "Number(process.env.PORT || 4000 || 3000) + 1000", "process.env.PORT || 4000 || 3000 ? 80 : 90", "Number(process.env.PORT || 4000) && 3000", "(process.env.PORT || 4000 || 3000) * 2",
    "process.env.PORT || 4000 && 3000", "Number(process.env.PORT || 4000) || 3000 ? 80 : 90", "Math.max(process.env.PORT || 4000 || 1, 8000)"])
def test_a_later_fallback_does_not_hide_a_calculation(tmp_path, value):
    _, port = _run(_repo(tmp_path, {"server.js": f"app.listen({value});\n"}), _start("node", "server.js"))
    assert (port["status"], port["candidates"]) == ("unknown", [])


@pytest.mark.parametrize("read", ['os.getenv("PORT", 4000)', 'os.getenv("PORT", default=4000)', 'os.getenv(key="PORT", default=4000)', 'os.getenv(default=4000, key="PORT")',
                                  'os.environ.get(key="PORT", default="4000")', 'os.getenv(key="PORT") or 4000'])
def test_a_name_given_by_keyword_is_the_same_environment_variable(read):
    text = f"import os\napp.run(port=int({read}))\n"
    assert port_sources(text, "app.py", 2, 4000) == [("PORT", 2)]


def test_port_variable_with_environment_default_stays_candidate(tmp_path):
    root = _repo(tmp_path, {"server.js": "const PORT = process.env.PORT || 3000;\napp.listen(PORT, () => {});\n"})
    _, port = _run(root, _start("node", "server.js"))
    assert (port["status"], port["reason"], port["evidence"]) == ("candidate", "env_default", [])
    assert port["candidates"] == [{"value": 3000, "evidence": [{"path": "server.js", "line_start": 1, "line_end": 1}]}]


def test_commented_out_listen_is_ignored(tmp_path):
    root = _repo(tmp_path, {"server.js": "// app.listen(1111);\nconst s = 'app.listen(2222)';\n"})
    assert _run(root, _start("node", "server.js"))[1]["status"] == "unknown"


def test_server_command_does_not_read_the_port_from_code(tmp_path):
    root = _repo(tmp_path, {"main.py": "app = FastAPI()\nuvicorn.run(app, port=7000)\n"})
    assert _run(root, _start("uvicorn", "main:app"))[1]["reason"] == "port_not_declared"


def test_python_script_reads_its_own_port(tmp_path):
    root = _repo(tmp_path, {"main.py": "import os\nuvicorn.run(app, port=int(os.getenv('PORT', '7000')))\n"})
    entry, port = _run(root, _start("python", "main.py"))
    assert entry["value"] == "main.py" and port["candidates"][0]["value"] == 7000 and port["reason"] == "env_default"


def test_module_without_the_named_object_is_not_confirmed(tmp_path):
    root = _repo(tmp_path, {"main.py": "application = FastAPI()\n"})
    assert _run(root, _start("uvicorn", "main:app"))[0]["reason"] == "app_not_found"


@pytest.mark.parametrize("name, text", [("application.yml", "server:\n  port: ${PORT:8080}\n"),
                                        ("application.properties", "server.port=${PORT:8080}\n")])
def test_spring_placeholder_default_stays_candidate(tmp_path, name, text):
    root = _repo(tmp_path, {f"src/main/resources/{name}": text})
    _, port = _run(root, _start("java", "-jar", "app.jar"))
    assert port["reason"] == "env_default" and port["candidates"][0]["value"] == 8080


def test_nested_yaml_port_of_another_section_is_ignored(tmp_path):
    root = _repo(tmp_path, {"src/main/resources/application.yml": "management:\n  server:\n    port: 9999\nserver:\n  ssl:\n    port: 1\n"})
    assert _run(root, _start("java", "-jar", "app.jar"))[1]["status"] == "unknown"


def test_two_spring_applications_stay_candidates(tmp_path):
    body = "@SpringBootApplication\npublic class {} {{}}\n"
    root = _repo(tmp_path, {"a/src/main/java/A.java": body.format("A"), "b/src/main/java/B.java": body.format("B")})
    entry, _ = _run(root, _start("java", "-jar", "app.jar"))
    assert entry["status"] == "candidate" and len(entry["candidates"]) == 2


def test_one_confirmed_candidate_of_a_dynamic_start_is_not_confirmed(tmp_path):
    root = _repo(tmp_path, {"server.js": "app.listen(3000);\n"})
    start = field("candidate", candidates=[{"argv": ["node", "server.js"], "condition": "docker", "evidence": []}],
                  reason="dynamic_or_multi_step")
    entry, port = _run(root, start)
    assert (entry["status"], port["status"]) == ("candidate", "candidate")


def test_same_answer_from_both_start_candidates_is_confirmed(tmp_path):
    root = _repo(tmp_path, {"server.js": "app.listen(3000);\n"})
    start = field("candidate", candidates=[{"argv": ["node", "server.js"], "condition": "docker", "evidence": []},
                                           {"argv": ["node", "./server.js"], "condition": "package_script", "evidence": []}],
                  reason="execution_condition_not_selected")
    entry, port = _run(root, start)
    assert (entry["value"], port["value"]) == ("server.js", 3000)


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="심볼릭 링크 필요")
def test_linked_entry_file_and_linked_root_are_not_read(tmp_path):
    (tmp_path / "outside.js").write_text("app.listen(1);\n", encoding="utf-8")
    root = _repo(tmp_path, {"a.txt": "x\n"})
    (root / "server.js").symlink_to(tmp_path / "outside.js")
    entry, port = _run(root, _start("node", "server.js"))
    assert (entry["status"], port["status"]) == ("unknown", "unknown")
    link = tmp_path / "service"
    link.symlink_to(root, target_is_directory=True)
    assert analyze_entry_port(link, _start("node", "server.js"))["errors"] == [{"code": "invalid_root", "path": None}]


# ---- 확정하면 안 되는 모양: 값이 바뀔 수 있는 변수 ----
@pytest.mark.parametrize("name, source", [
    ("server.js", "let port = 3000;\nif (process.env.PORT) port = process.env.PORT;\napp.listen(port);\n"),
    ("server.js", "function fixture() {\n  const port = 9999;\n}\nfunction main(port) {\n  app.listen(port);\n}\nmain(process.env.PORT);\n"),
    ("server.js", "function fixture() {\n  const port = 9999;\n}\napp.listen(port);\n"),
    ("server.js", "const port = 3000;\nconst run = port => app.listen(port);\nrun(process.env.PORT);\n"),
    ("server.js", "var port = 3000;\nconst { port } = require('./config');\napp.listen(port);\n"),
    ("server.js", "let port = 3000;\nport++;\napp.listen(port);\n"),
    ("main.py", "import os\nPORT = 8000\nif os.getenv('PROD'):\n    PORT = 80\napp.run(port=PORT)\n"),
    ("main.py", "PORT = 8000\nPORT += 1\napp.run(port=PORT)\n"),
    ("main.py", "def fixture():\n    port = 5555\ndef main(port):\n    app.run(port=port)\n"),
    ("main.py", "def fixture():\n    port = 5555\napp.run(port=port)\n"),
    ("main.py", "from settings import port\ndef fixture():\n    port = 5555\napp.run(port=port)\n"),
])
def test_a_rebindable_port_name_is_not_confirmed(tmp_path, name, source):
    root = _repo(tmp_path, {name: source})
    _, port = _run(root, _start("node" if name.endswith(".js") else "python", name))
    assert port["status"] != "confirmed", port


@pytest.mark.parametrize("name, source, number", [
    ("server.js", "const PORT = 3000;\nif (ready) {\n  app.listen(PORT, () => log(`on ${PORT}`));\n}\n", 3000),
    ("server.js", "var port = 3001;\nserver.listen({ port: port });\n", 3001),
    ("main.py", "PORT = 8000\nif __name__ == '__main__':\n    app.run(port=PORT)\n", 8000),
    ("main.py", "def main():\n    port = 8002\n    app.run(port=port)\n", 8002),
])
def test_a_single_binding_is_still_followed(tmp_path, name, source, number):
    root = _repo(tmp_path, {name: source})
    _, port = _run(root, _start("node" if name.endswith(".js") else "python", name))
    assert (port["status"], port["value"]) == ("confirmed", number)


# ---- 확정하면 안 되는 모양: Spring의 다른 설정 ----
_PROPERTIES = "src/main/resources/application.properties"
_YML = "src/main/resources/application.yml"


@pytest.mark.parametrize("files", [
    {_PROPERTIES: "server.port=8080\n", "Dockerfile": "FROM x\nENV SERVER_PORT=9000\n"},
    {_PROPERTIES: "server.port=8080\n", "Dockerfile": "FROM x\nENV SPRING_PROFILES_ACTIVE prod\n",
     "src/main/resources/application-prod.properties": "server.port=80\n"},
    {_PROPERTIES: "server.port=8080\n", "Dockerfile": 'FROM x\nENV JAVA_TOOL_OPTIONS="-Dserver.port=9000"\n'},
    {_PROPERTIES: "spring.profiles.active=prod\nserver.port=8080\n",
     "src/main/resources/application-prod.properties": "server.port=80\n"},
    {_PROPERTIES: "server.port=8080\n", "Dockerfile": "FROM x\nCOPY in<< <<EOF /tmp/\nENV SERVER_PORT=9000\nEOF\n"},
    {_YML: "spring:\n  profiles:\n    active: prod\nserver:\n  port: 8080\n"},
    {_YML: "spring:\n  application:\n    name: a\n---\nspring:\n  config:\n    activate:\n      on-profile: local\nserver:\n  port: 9090\n"},
    {_PROPERTIES: "spring.config.import=optional:file:./extra.properties\nserver.port=8080\n"},
])
def test_spring_override_signs_keep_the_port_a_candidate(tmp_path, files):
    root = _repo(tmp_path, files)
    _, port = _run(root, _start("java", "-jar", "app.jar"))
    assert port["status"] != "confirmed", port


def test_a_setting_inside_a_heredoc_body_does_not_override_the_port(tmp_path):
    root = _repo(tmp_path, {_PROPERTIES: "server.port=8080\n", "Dockerfile": "FROM x\nRUN cat <<EOF > /x\nENV SERVER_PORT=9000\nEOF\n"})
    _, port = _run(root, _start("java", "-jar", "app.jar"))
    assert (port["status"], port["value"]) == ("confirmed", 8080)


# ---- 확정하면 안 되는 모양: 컨테이너 안의 경로가 저장소 경로와 다름 ----
_SERVERS = {"server.js": "app.listen(3000);\n", "api/server.js": "app.listen(8080);\n"}


@pytest.mark.parametrize("dockerfile", [
    "FROM node:20\nWORKDIR /app\nCOPY . .\nWORKDIR /app/api\nCMD [\"node\", \"server.js\"]\n",
    "FROM node:20\nWORKDIR /app\nCOPY api/ .\nCMD [\"node\", \"server.js\"]\n",
    "FROM node:20\nWORKDIR /app\nCOPY api/server.js server.js\nCMD [\"node\", \"server.js\"]\n",
    "FROM node:20 AS build\nCOPY . /src\nFROM node:20\nWORKDIR /app\nCOPY --from=build /src/api .\nCMD [\"node\", \"server.js\"]\n",
    "FROM node:20\nWORKDIR /api\nCOPY api/ /api/\nCOPY . /app/\nRUN cat <<EOF > /x\nWORKDIR /app\nEOF\nCMD [\"node\", \"server.js\"]\n",
    "FROM node:20\nWORKDIR /api\nCOPY api/ /api/\nCOPY . /app/\nCOPY in<< <<EOF /tmp/\nWORKDIR /app\nEOF\nCMD [\"node\", \"server.js\"]\n",
])
def test_a_remapped_container_path_is_not_confirmed(tmp_path, dockerfile):
    root = _repo(tmp_path, {**_SERVERS, "Dockerfile": dockerfile})
    entry, port = _run(root, _start("node", "server.js"))
    assert entry["status"] != "confirmed" and port["status"] != "confirmed", (entry, port)


@pytest.mark.parametrize("line, status", [
    ("COPY <<'server.js' ./", "candidate"), ("COPY <<server.js /app/", "candidate"), ("COPY <<server.js /app/server.js", "candidate"),
    ("ADD 3<<server.js .", "candidate"), ("COPY <<server.js /build-data/", "confirmed"),
    ("COPY <<'server.js' /${APP_DIR}/", "candidate"), ("COPY <<server.js $APP_DIR/", "candidate"), ("COPY <<server.js /a$REST/server.js", "candidate"),
    ('COPY <<server.js /"app"/', "candidate"), ("COPY <<server.js /ap\\p/", "candidate"), ("COPY <<server.js /etc/$NAME/", "candidate"), ("COPY <<server.js /etc/$NAME/..", "candidate"), ("RUN cat <<server.js", "confirmed"),
])
def test_a_file_written_by_the_dockerfile_may_replace_the_entry(tmp_path, line, status):
    """`COPY <<이름`은 저장소에 없는 파일을 만든다. 작업 폴더 밖으로 가면 진입 파일은 그대로다. 변수의 값은 `../app`일 수도 있으므로 변수가 든 목적지는 밖이라고 보지 않는다."""
    docker = f"FROM node:20\nWORKDIR /app\nCOPY . .\n{line}\nconsole.log(`\nWORKDIR /ignored\n`)\nserver.js\nCMD [\"node\", \"server.js\"]\n"
    entry, port = _run(_repo(tmp_path, {**_SERVERS, "Dockerfile": docker}), _start("node", "server.js"))
    assert (entry["status"], port["status"]) == (status, status), (entry, port)


@pytest.mark.parametrize("setting, files, argv", [
    ("WORKDIR /app/api", _SERVERS, ("node", "server.js")), ("ENV SERVER_PORT=9000", {_PROPERTIES: "server.port=8080\n"}, ("java", "-jar", "app.jar")),
])
def test_a_setting_after_a_literal_backslash_is_still_read(tmp_path, setting, files, argv):
    docker = f"# escape=`\nFROM x\nWORKDIR /app\nCOPY . .\nRUN true # \\\n\n{setting}\n"
    _, port = _run(_repo(tmp_path, {**files, "Dockerfile": docker}), _start(*argv))
    assert port["status"] == "candidate", port


@pytest.mark.parametrize("target, status", [("/$DIR/", "candidate"), ("/etc/$NAME/", "candidate"), ("/etc/nginx/", "confirmed"), ("/$DIR/node_modules/", "candidate"),
                                            ("/app/venv/$NAME/../", "candidate"), ("/app/node_modules/", "confirmed")])
def test_a_copy_to_a_folder_named_by_a_variable(tmp_path, target, status):
    """`COPY --from=`으로 다른 단계의 파일을 덮는 경우도 같다. 설치 폴더는 소스를 바꾸지 않는다."""
    docker = f"FROM node:20\nWORKDIR /app\nCOPY . .\nCOPY --from=build /out {target}\nCMD [\"node\", \"server.js\"]\n"
    entry, port = _run(_repo(tmp_path, {**_SERVERS, "Dockerfile": docker}), _start("node", "server.js"))
    assert (entry["status"], port["status"]) == (status, status), (entry, port)


def test_a_remapped_container_keeps_the_command_line_port(tmp_path):
    root = _repo(tmp_path, {"api/app.py": "app = 1\n", "app.py": "app = 2\n",
                            "Dockerfile": "FROM x\nWORKDIR /app\nCOPY api/ .\n"})
    entry, port = _run(root, _start("uvicorn", "app:app", "--port", "8000"))
    assert entry["status"] != "confirmed" and (port["status"], port["value"]) == ("confirmed", 8000)


@pytest.mark.parametrize("copies", [
    "WORKDIR /app\nCOPY package*.json ./\nCOPY . .\n",
    "WORKDIR /app\nCOPY package.json .\nCOPY src ./src\n",
    "COPY . /srv/app\nWORKDIR /srv/app\n",
    "WORKDIR /app\nCOPY [\"src/\", \"src/\"]\n",
])
def test_path_preserving_copies_stay_confirmed(tmp_path, copies):
    root = _repo(tmp_path, {"src/server.js": "app.listen(3000);\n", "package.json": "{}\n",
                            "Dockerfile": "FROM node:20\n" + copies + "CMD [\"node\", \"src/server.js\"]\n"})
    entry, port = _run(root, _start("node", "src/server.js"))
    assert (entry["status"], port["status"], port["value"]) == ("confirmed", "confirmed", 3000)


@pytest.mark.parametrize("copies", ["", "WORKDIR /app\n", "WORKDIR /app\nCOPY package.json .\n",
                                    "WORKDIR /app\nCOPY --from=build /app/node_modules ./node_modules\n"])
def test_a_container_without_a_copy_of_the_file_does_not_confirm_it(tmp_path, copies):
    root = _repo(tmp_path, {"server.js": "app.listen(3000);\n", "package.json": "{}\n",
                            "Dockerfile": "FROM company/app\n" + copies + "CMD [\"node\", \"server.js\"]\n"})
    entry, port = _run(root, _start("node", "server.js"))
    assert entry["status"] != "confirmed" and port["status"] != "confirmed", (entry, port)


@pytest.mark.parametrize("change", [
    "({ port } = config);", "[port] = args;", "[first, port] = args;", "({ listen: port } = config);",
    "for ({ port } of list) {}", "for ([port] of list) {}", "({ a: { port } } = config);",
])
def test_a_destructuring_write_stops_the_port_from_being_confirmed(tmp_path, change):
    root = _repo(tmp_path, {"server.js": f"let port = 3000;\n{change}\napp.listen(port);\n"})
    _, port = _run(root, _start("node", "server.js"))
    assert port["status"] != "confirmed", port


@pytest.mark.parametrize("use", ["handlers[port] = app;", "const opts = { port };", "if (used[port] in seen) {}"])
def test_reading_the_name_does_not_count_as_a_write(tmp_path, use):
    root = _repo(tmp_path, {"server.js": f"const port = 3000;\n{use}\napp.listen(port);\n"})
    _, port = _run(root, _start("node", "server.js"))
    assert (port["status"], port["value"]) == ("confirmed", 3000)


@pytest.mark.parametrize("copies,confirmed", [("COPY app app\n", True), ("COPY . .\n", True), ("COPY requirements.txt .\n", False)])
def test_a_module_entry_is_confirmed_only_when_its_file_is_copied(tmp_path, copies, confirmed):
    root = _repo(tmp_path, {"app/main.py": "app = FastAPI()\n", "requirements.txt": "fastapi\n",
                            "Dockerfile": "FROM python:3.12\nWORKDIR /srv\n" + copies + "CMD [\"uvicorn\", \"app.main:app\"]\n"})
    entry, _ = _run(root, _start("uvicorn", "app.main:app"))
    assert (entry["status"] == "confirmed") is confirmed, entry


_SERVER = {"server.js": "app.listen(3000);\n", "src/server.js": "app.listen(3000);\n", "package.json": "{}\n"}
_COPY_ALL = "FROM node:20\nWORKDIR /app\nCOPY . .\nCMD [\"node\", \"src/server.js\"]\n"


@pytest.mark.parametrize("name", [".dockerignore", "Dockerfile.dockerignore"])
@pytest.mark.parametrize("rules", [
    "src/server.js\n", "/src/server.js\n", "src\n", "src/\n", "./src\n", "**/server.js\n", "**/*.js\n", "src/*.js\n", "*\n",
    "*\n!src\n", "s?c\n", "**/src/**\n",
])
def test_a_file_left_out_of_the_build_context_is_not_confirmed(tmp_path, name, rules):
    root = _repo(tmp_path, {**_SERVER, "Dockerfile": _COPY_ALL, name: rules})
    entry, port = _run(root, _start("node", "src/server.js"))
    assert entry["status"] != "confirmed" and port["status"] != "confirmed", (entry, port)


@pytest.mark.parametrize("rules", ["node_modules\n.git\n*.md\n", "# src\n\n!src/server.js\n", "**/*.log\ntests\n.env*\n"])
def test_unrelated_ignore_rules_keep_the_file_confirmed(tmp_path, rules):
    root = _repo(tmp_path, {**_SERVER, "Dockerfile": _COPY_ALL, ".dockerignore": rules})
    entry, port = _run(root, _start("node", "src/server.js"))
    assert (entry["status"], port["status"]) == ("confirmed", "confirmed"), (entry, port)


@pytest.mark.parametrize("flags", ["--exclude=src/server.js", "--exclude=*.js", "--parents", "--some-new-flag"])
def test_a_copy_flag_that_may_change_what_lands_stops_confirmation(tmp_path, flags):
    root = _repo(tmp_path, {**_SERVER, "Dockerfile": _COPY_ALL.replace("COPY . .", f"COPY {flags} . .")})
    entry, port = _run(root, _start("node", "src/server.js"))
    assert entry["status"] != "confirmed" and port["status"] != "confirmed", (entry, port)


@pytest.mark.parametrize("flags", ["--chown=node:node", "--chmod=755", "--link"])
def test_copy_flags_that_keep_the_content_stay_confirmed(tmp_path, flags):
    root = _repo(tmp_path, {**_SERVER, "Dockerfile": _COPY_ALL.replace("COPY . .", f"COPY {flags} . .")})
    entry, port = _run(root, _start("node", "src/server.js"))
    assert (entry["status"], port["status"]) == ("confirmed", "confirmed"), (entry, port)


# ---- 훑지 않는 폴더와 실행 상태 ----
@pytest.mark.parametrize("folder", ["test", "tests", "build", "dist", "target"])
def test_a_spring_class_in_a_skipped_folder_is_not_a_candidate(tmp_path, folder):
    body = "@SpringBootApplication\npublic class {} {{}}\n"
    root = _repo(tmp_path, {"src/main/java/A.java": body.format("A"), f"{folder}/java/B.java": body.format("B")})
    entry, _ = _run(root, _start("java", "-jar", "app.jar"))
    assert (entry["status"], entry["value"]) == ("confirmed", "src/main/java/A.java")


@pytest.mark.parametrize("folder", ["tests", "dist"])
def test_a_file_the_start_command_names_is_read_even_in_a_skipped_folder(tmp_path, folder):
    root = _repo(tmp_path, {f"{folder}/server.js": "app.listen(4100);\n"})
    entry, port = _run(root, _start("node", f"{folder}/server.js", condition="package_script"))
    assert (entry["value"], port["value"]) == (f"{folder}/server.js", 4100)


def test_run_status_follows_the_errors(tmp_path):
    root = _repo(tmp_path, {"server.js": "app.listen(3000);\n"})
    ok = analyze_entry_port(root, _start("node", "server.js", condition="package_script"))
    assert (ok["run_status"], ok["errors"]) == ("success", [])
    (root / "other.js").symlink_to(root / "server.js")
    partial = analyze_entry_port(root, _start("node", "other.js", condition="package_script"))
    assert partial["run_status"] == "partial_failure" and partial["errors"]
    missing = analyze_entry_port(tmp_path / "none", _start("node", "server.js"))
    assert (missing["run_status"], missing["fields"]) == ("failure", {})



_LONG = "a" * 400          # 파일 이름 한 칸의 운영체제 상한(255)을 넘는 이름
_DEEP = "d/" * 3000        # 경로 전체 상한을 넘는 경로


@pytest.mark.parametrize("argv", [
    ("node", _LONG + ".js"), ("node", _DEEP + "a.js"), ("python", _LONG + ".py"), ("uvicorn", _LONG + ":app"),
    ("java", "-jar", _LONG + ".jar"),
])
def test_a_name_the_system_cannot_open_is_not_an_exception(tmp_path, argv):
    """저장소가 적은 이름은 어떤 것이든 파일이 없는 것으로 판정하고 예외를 내지 않는다."""
    result = analyze_entry_port(_repo(tmp_path, {"server.js": "app.listen(3000)\n"}), _start(*argv))
    assert result["run_status"] == "success" and result["fields"]["entry"]["status"] != "confirmed"


@pytest.mark.parametrize("source", [_LONG, _DEEP + "src"])
def test_a_copy_source_the_system_cannot_open_is_not_an_exception(tmp_path, source):
    root = _repo(tmp_path, {"Dockerfile": f"FROM a\nWORKDIR /app\nCOPY . .\nCOPY {source} ./\n", "server.js": "app.listen(3000)\n"})
    result = analyze_entry_port(root, _start("node", "server.js"))
    assert result["run_status"] == "success"
