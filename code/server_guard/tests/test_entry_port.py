"""② 진입점·내부 포트(#417 PoC). ④가 뽑은 시작 명령을 입력으로 받는다. EXPOSE만으로는 확정하지 않는다."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from server_guard.entry_port import analyze_entry_port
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
def test_code_port_that_differs_from_the_argument_is_not_confirmed(tmp_path):
    root = _repo(tmp_path, {"server.js": "app.listen(4000);\n"})
    _, port = _run(root, _start("node", "server.js", "--port", "9000"))
    assert port["status"] == "candidate" and [c["value"] for c in port["candidates"]] == [9000, 4000]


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
