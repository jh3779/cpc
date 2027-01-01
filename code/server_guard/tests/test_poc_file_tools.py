"""에이전트의 파일 도구(#417 PoC). 파일과 비밀값은 모두 지어낸 것이다."""
from __future__ import annotations

import json
import os

import time

import pytest

from server_guard import poc_file_tools
from server_guard.poc_file_tools import FILE_TOOLS, MAX_LINES, MAX_MATCHES, list_files, read_file, search_files
from server_guard.poc_masking import mask_values

EMPTY = {"list_files": lambda root, path: list_files(root, path), "search_files": lambda root, path: search_files(root, "x", path), "read_file": read_file}


@pytest.fixture
def root(tmp_path):
    root = (tmp_path / "service").resolve()
    for name, text in {"main.py": "import os\nx = 1\n", "app/web.py": "x = 2\n", "app/.env.local": "TOKEN=x\n", "node_modules/a/index.js": "x\n",
                       "dist/server.js": "x\n", "tests/test_a.py": "x\n", ".git/config": "x\n", "README.md": "x"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "x.txt").write_text("x", encoding="utf-8")
    return root


def code(response):
    return [(item["code"], item["path"]) for item in response["errors"]]


def test_the_shapes_the_model_sees():
    names = [spec["name"] for spec, _ in FILE_TOOLS]
    assert names == ["list_files", "search_files", "read_file"]
    for spec, call in FILE_TOOLS:
        parameters = spec["parameters"]
        assert parameters["required"][0] == "project_root" and parameters["additionalProperties"] is False
        assert set(parameters["properties"]) - {"project_root"} == set(call.__code__.co_varnames[1:call.__code__.co_argcount])
        assert {item["type"] for item in parameters["properties"].values()} <= {"string", "integer"}


def test_the_list_shows_secret_files_and_names_skipped_folders(root):
    result = list_files(root)
    assert result == {"run_status": "success", "errors": [], "data": {
        "files": ["main.py", "README.md", "app/.env.local", "app/web.py"], "skipped_dirs": [".git", "dist", "node_modules", "tests"]}}
    assert list_files(root, "app")["data"]["files"] == ["app/.env.local", "app/web.py"]
    assert list_files(root, "dist")["data"] == {"files": [], "skipped_dirs": ["dist"]}


def test_git_is_skipped_in_any_case(tmp_path):
    root = tmp_path.resolve()
    (root / "app" / ".GIT").mkdir(parents=True)
    (root / "app" / ".GIT" / "config").write_text("needle", encoding="utf-8")
    assert list_files(root)["data"] == {"files": [], "skipped_dirs": ["app/.GIT"]}
    assert search_files(root, "needle")["data"]["matches"] == []
    assert code(read_file(root, "app/.GIT/config")) == code(search_files(root, "needle", "app/.GIT")) == [("unsafe_file", None)]


def test_a_folder_with_too_many_entries_is_dropped_whole(root, monkeypatch):
    monkeypatch.setattr(poc_file_tools, "MAX_SCAN_ENTRIES", 10)
    (root / "app" / "deep").mkdir()                                            # 루트 7개, app 3개
    assert code(list_files(root)) == []
    (root / "app" / "one.py").write_text("x", encoding="utf-8")
    assert code(list_files(root)) == [("explore_limit", None)] and list_files(root)["data"]["files"] == ["main.py", "README.md"]


def test_search_is_literal_and_skips_what_the_list_skips(root):
    assert search_files(root, "x = ")["data"]["matches"] == [{"path": "main.py", "line": 2, "text": "x = 1"}, {"path": "app/web.py", "line": 1, "text": "x = 2"}]
    assert search_files(root, "x.=")["data"]["matches"] == [] and search_files(root, "X = ")["data"]["matches"] == []
    assert search_files(root, "x", "app/web.py")["data"]["matches"] == [{"path": "app/web.py", "line": 1, "text": "x = 2"}]
    assert search_files(root, "TOKEN")["data"]["matches"] == []                # 비밀 파일은 검색하지 않는다


def test_read_gives_numbered_lines(root):
    assert read_file(root, "main.py")["data"] == {"path": "main.py", "line_start": 1, "line_end": 3, "total_lines": 3, "content": "1: import os\n2: x = 1\n3: "}
    assert read_file(root, "./app//web.py", 1, 1)["data"]["content"] == "1: x = 2"
    assert read_file(root, "main.py", 2, 99)["data"]["line_end"] == 3
    assert read_file(root, "dist/server.js")["run_status"] == "success"        # 직접 지정하면 읽는다


@pytest.mark.parametrize("tool", EMPTY)
@pytest.mark.parametrize("path, expected", [
    ("../outside/x.txt", "path_outside_root"), ("app/../main.py", "path_outside_root"), ("/etc/passwd", "path_outside_root"), ("~/x", "path_outside_root"),
    ("none.py", "not_found"), ("main.py/x", "not_found"), ("app/.env.local", "secret_file"), (".ENV", "secret_file"), (".git/config", "unsafe_file"),
    ("", "invalid_arguments"), ("a\0b", "invalid_arguments"), ("app\\web.py", "invalid_arguments"), ("a" * 5000, "unreadable"),
])
def test_paths_that_are_refused(root, tool, path, expected):
    result = EMPTY[tool](root, path)
    assert (result["run_status"], code(result), result["data"]) == ("failure", [(expected, None)], {})


def test_other_bad_arguments(root):
    for bad in ("", "  ", "a\nb", "a" * 201):
        assert code(search_files(root, bad)) == [("invalid_arguments", None)]
    for start, end in ((0, 1), (-1, 1), (2, 1), (4, 9), (99, None)):
        assert code(read_file(root, "main.py", start, end)) == [("invalid_arguments", None)]
    assert code(read_file(root, "app")) == code(list_files(root, "main.py")) == [("invalid_arguments", None)]


def test_links_and_hard_links_are_never_opened(root, tmp_path):
    outside = tmp_path / "outside"
    (root / "out").symlink_to(outside, target_is_directory=True)
    (root / "in").symlink_to(root / "app", target_is_directory=True)
    (root / "gone").symlink_to(root / "nothing")
    (root / "loop").symlink_to(root / "loop")
    os.link(outside / "x.txt", root / "plain.txt")
    unsafe = {("unsafe_file", name) for name in ("gone", "in", "loop", "out", "plain.txt")}
    for result in (list_files(root), search_files(root, "x")):
        assert result["run_status"] == "partial_failure" and set(code(result)) == unsafe
        assert not [path for path in result["data"].get("files", [m["path"] for m in result["data"].get("matches", [])]) if path in ("plain.txt",) or path.startswith(("in/", "out/"))]
    for path, expected in {"out/x.txt": "path_outside_root", "in/web.py": "unsafe_file", "plain.txt": "unsafe_file", "gone": "unsafe_file"}.items():
        assert code(read_file(root, path)) == [(expected, None)]
    assert code(search_files(root, "x", "plain.txt")) == [("unsafe_file", "plain.txt")] and search_files(root, "x", "plain.txt")["data"]["matches"] == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="파이프 파일이 없는 환경")
def test_a_pipe_does_not_hang(root):
    os.mkfifo(root / "pipe")
    assert ("unsafe_file", "pipe") in code(list_files(root)) and code(read_file(root, "pipe")) == [("unsafe_file", None)]


def test_large_and_binary_files(root):
    (root / "big.txt").write_text("x" * 20_001, encoding="utf-8")
    (root / "bin").write_bytes(b"x\0")
    (root / "bad.txt").write_bytes(b"\xff x\n")
    assert "big.txt" in list_files(root)["data"]["files"]
    assert code(read_file(root, "big.txt")) == [("too_large", None)] and code(read_file(root, "bin")) == [("unreadable", None)]
    result = search_files(root, "x")
    assert set(code(result)) == {("too_large", "big.txt"), ("unreadable", "bin")} and "bad.txt" in [m["path"] for m in result["data"]["matches"]]


def test_the_limits_are_reported(root, monkeypatch):
    (root / "many.txt").write_text("hit\n" * 260, encoding="utf-8")
    result = search_files(root, "hit")
    assert len(result["data"]["matches"]) == MAX_MATCHES and code(result) == [("explore_limit", None)]
    (root / "many.txt").write_text("hit\n" * MAX_MATCHES, encoding="utf-8")
    assert code(search_files(root, "hit")) == []                               # 딱 상한이면 잘린 것이 아니다
    (root / "many.txt").write_text("hit\n" * 260, encoding="utf-8")
    first = read_file(root, "many.txt")["data"]
    assert (first["line_end"], first["total_lines"], first["content"].count("\n")) == (MAX_LINES, 261, MAX_LINES - 1)
    assert read_file(root, "many.txt", 201)["data"]["line_end"] == 261
    monkeypatch.setattr(poc_file_tools, "MAX_FILES", 5)
    assert list_files(root)["run_status"] == "success"                         # 파일이 딱 다섯 개다
    monkeypatch.setattr(poc_file_tools, "MAX_FILES", 4)
    assert code(list_files(root)) == [("explore_limit", None)] and len(list_files(root)["data"]["files"]) == 4
    monkeypatch.setattr(poc_file_tools, "MAX_DIRS", 1)
    assert ("explore_limit", None) in code(list_files(root))


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="관리자는 권한에 막히지 않는다")
def test_a_folder_that_cannot_be_read(root):
    (root / "app").chmod(0)
    try:
        assert code(list_files(root)) == [("unreadable", "app")] and code(read_file(root, "app/web.py")) == [("unreadable", None)]
    finally:
        (root / "app").chmod(0o755)


def test_a_long_line_is_cut_around_the_match(root):
    (root / "min.js").write_text("a" * 9000 + "needle" + "b" * 9000, encoding="utf-8")
    text = search_files(root, "needle")["data"]["matches"][0]["text"]
    assert len(text) == 400 and "needle" in text


MASKED = [
    ("a.py", 'DB_PASSWORD = "hunter2"', "hunter2", "DB_PASSWORD"), ("a.py", 'x = os.getenv("AUTH_TOKEN", "hunter2")', "hunter2", '"AUTH_TOKEN"'),
    ("a.py", 'SECRET = """\nhunter2\nmore\n"""\nnext = 1', "hunter2", "next = 1"), ("a.js", "const key = process.env.API_KEY || 'hunter2';", "hunter2", "process.env.API_KEY"),
    ("a.js", 'connect({ password: "hunter2", host: "db" })', "hunter2", "password:"), ("b.yml", "db_password: hunter2", "hunter2", "db_password"),
    ("b.yml", "password: two words hunter2", "words", "password"), ("b.yml", "password: |\n  hunter2\nport: 80", "hunter2", "port: 80"),
    ("b.yml", "- name: DB_PASSWORD\n  value: hunter2\n- name: PORT\n  value: 80", "hunter2", "value: 80"), ("b.yml", "url: ${DB_PASSWORD:hunter2}", "hunter2", "${DB_PASSWORD:"),
    ("Dockerfile", "ENV PORT=80 AUTH_TOKEN=hunter2", "hunter2", "PORT=80 AUTH_TOKEN="), ("Dockerfile", "ENV AUTH_TOKEN hunter2", "hunter2", "AUTH_TOKEN"),
    ("Dockerfile", "RUN tool --token hunter2 run", "hunter2", "run"), ("a.properties", "spring.datasource.password=hunter2", "hunter2", "spring.datasource.password="),
    ("a.xml", "<password>hunter2</password>", "hunter2", "</password>"), ("a.xml", "<name>db.password</name>\n<value>hunter2</value>", "hunter2", "db.password"),
    ("a.json", '{"apiKey": "hunter2", "port": "80"}', "hunter2", '"apiKey"'), ("a.txt", "postgres://user:hunter2@db/app", "hunter2", "postgres://user:"),
    ("a.txt", "Authorization: Bearer hunter2hunter2", "hunter2", "Authorization"), ("a.txt", "AKIA" + "Q" * 16, "AKIA", ""),
    ("a.py", 'AUTH_TOKEN = "SOME_TOKEN_VALUE"', "SOME_TOKEN_VALUE", "AUTH_TOKEN"), ("a.py", 'auth_token: str = "SOME_VALUE"', "SOME_VALUE", "auth_token"),
    ("a.py", 'os.environ["AUTH_TOKEN"] = "SOME_VALUE"', "SOME_VALUE", '"AUTH_TOKEN"'), ("a.py", 'os.getenv("AUTH_TOKEN", "SOME_VALUE")', "SOME_VALUE", '"AUTH_TOKEN"'),
    ("a.js", 'const key = process.env.API_KEY || "SOME_VALUE";', "SOME_VALUE", "API_KEY"), ("a.js", 'login({ password: "HUNTER" })', "HUNTER", "password"),
    ("a.py", 'set_password("SOME_VALUE")', "SOME_VALUE", "set_password"), ("a.js", 'user.setPassword(id, "SOME_VALUE");', "SOME_VALUE", "setPassword"),
    ("a.py", 'x = os.getenv("AUTH_TOKEN") or "SOME_VALUE"', "SOME_VALUE", '"AUTH_TOKEN"'), ("a.js", 'f(process.env["AUTH_TOKEN"] ?? "SOME_VALUE")', "SOME_VALUE", '"AUTH_TOKEN"'),
    ("a.py", 'os.getenv(name or "AUTH_TOKEN", "SOME_VALUE")', "SOME_VALUE", '"AUTH_TOKEN"'), ("a.py", 'os.getenv(name or "AUTH_TOKEN", other or "SOME_VALUE")', "SOME_VALUE", '"AUTH_TOKEN"'),
    ("a.py", 'os.getenv((name or "AUTH_TOKEN"), (other or "SOME_VALUE"))', "SOME_VALUE", '"AUTH_TOKEN"'),
    ("a.py", 'os.getenv("AUTH_TOKEN", default="SOME_VALUE")', "SOME_VALUE", '"AUTH_TOKEN"'), ("a.py", 'os.getenv(pick("a,(b"), "SOME_VALUE") + token', "SOME_VALUE", "pick"),
    ("a.py", 'os.getenv(default="SOME_VALUE", key="AUTH_TOKEN")', "SOME_VALUE", 'key="AUTH_TOKEN"'),
    ("a.py", 'os.getenv(key="AUTH_TOKEN", default=(x or "SOME_VALUE"))', "SOME_VALUE", 'key="AUTH_TOKEN"'),
    ("a.py", 'os.getenv("A_TOKEN", "SOME_VALUE" if "B_TOKEN" in os.environ else None)', "SOME_VALUE", '"B_TOKEN" in'),
    ("a.py", 'os.getenv("ADMIN_TOKEN" if login(password="SOME_VALUE") else "USER_TOKEN")', "SOME_VALUE", 'else "USER_TOKEN"'),
    ("a.js", 'process.env[login({ password: "SOME_VALUE" }) || "USER_TOKEN"]', "SOME_VALUE", '"USER_TOKEN"'),
    ("a.py", 'os.getenv("A_TOKEN", "SOME_VALUE" if ("B_TOKEN") in os.environ else None)', "SOME_VALUE", '("B_TOKEN") in'),
    ("a.py", 'os.getenv("A_TOKEN", str("SOME_VALUE"))', "SOME_VALUE", '"A_TOKEN"'), ("a.js", 'getenv("A_TOKEN", String(x || "SOME_VALUE"))', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = derive(password="SOME_VALUE") in os.environ', "SOME_VALUE", "in os.environ"),
    ("a.py", 'ok = (derive(password=("SOME_VALUE"))) in os.environ', "SOME_VALUE", "in os.environ"),
    ("a.js", 'process.env[c ? customToken : login({ password: "SOME_VALUE" })]', "SOME_VALUE", "customToken"),
    ("a.js", 'process.env[login({ password: c ? customToken : "SOME_VALUE" })]', "SOME_VALUE", "customToken"),
    ("a.py", 'ok = os.getenv("TOKEN_NAME", login(password="SOME_VALUE")) in os.environ', "SOME_VALUE", '"TOKEN_NAME"'), ("a.py", 'password = (("SOME_VALUE"))', "SOME_VALUE", "password"),
    ("a.py", 'password = (str("SOME_VALUE").strip())', "SOME_VALUE", "password"), ("a.py", 'password = ("SOME_VALUE" + suffix(a, b))', "SOME_VALUE", "password"),
    ("a.py", 'login(user, password=(("SOME_VALUE").strip()), port=1)', "SOME_VALUE", "port=1"), ("a.py", 'ok = os.getenv("A_TOKEN", "SOME_VALUE") in os.environ.copy()["B"]', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = derive(password="SOME_VALUE".strip()) in os.environ', "SOME_VALUE", "in os.environ"), ("a.py", 'ok = os.getenv("A_TOKEN", "SOME_VALUE".strip()) in os.environ.values()', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = derive(password=("SOME_VALUE" + x)) in os.environ', "SOME_VALUE", "in os.environ"), ("a.py", 'password = ("SOME_VALUE" + x) if "B" in os.environ else y', "SOME_VALUE", "else y"),
    ("a.js", 'const password = "SOME_VALUE", user = "x";', "SOME_VALUE", "user"), ("a.js", 'const password = "SOME_VALUE"; f(a, "x");', "SOME_VALUE", "f(a"),
    ("a.py", 'login(password="SOME_VALUE", "x")', "SOME_VALUE", "login"),
    ("a.py", 'password = "SOME_VALUE"  # 예: a, "x"', "SOME_VALUE", "예:"), ("a.py", 'password = ("SOME_VALUE")  # (a), "x"', "SOME_VALUE", "(a)"),
    ("a.js", 'password = "SOME_VALUE", " x ".trim();', "SOME_VALUE", "trim"), ("a.ts", 'password = ("SOME_VALUE"), "x";', "SOME_VALUE", "password"),
    ("a.py", 'ok = os.getenv("A_TOKEN", "SOME_VALUE").join(parts) in os.environ', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = (os.getenv("A_TOKEN", "SOME_VALUE").join(parts)) in os.environ', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = ((os.getenv("A_TOKEN", "SOME_VALUE")).strip().join(f(parts))).strip() in os.environ', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = (os.getenv("A_TOKEN", "SOME_VALUE").split(x)[0].join(parts)) in os.environ', "SOME_VALUE", '"A_TOKEN"'),
    *[(name, f'ok = {shape} in {env}', "SOME_VALUE", '"A_TOKEN"') for name, env, lookup, calls in (
        ("a.js", "process.env", "getenv", ("split(x).map(f)[0]", "split(x).map(y => 'AUTH_TOKEN')[0]", "match(x)[0]")), ("a.py", "os.environ", "os.getenv", ("encode().hex()", "rsplit(x, 1)[0].join(y)")))
      for call in calls for shape in (f'{lookup}("A_TOKEN", "SOME_VALUE").{call}', f'({lookup}("A_TOKEN", "SOME_VALUE").{call})')],
    ("a.js", 'ok = ((getenv("MODE_TOKEN", "SOME_VALUE") ?? x) ? "AUTH_TOKEN" : "OLD_TOKEN") in process.env', "SOME_VALUE", '? "AUTH_TOKEN" : "OLD_TOKEN"'),
    ("a.py", 'ok = ("AUTH_TOKEN" if os.getenv("MODE_TOKEN", "SOME_VALUE") else "OLD_TOKEN") in os.environ', "SOME_VALUE", '"OLD_TOKEN") in'),
    ("a.py", 'ok = ("AUTH_TOKEN" if os.getenv("MODE_TOKEN", "SOME_VALUE") == x else "OLD_TOKEN") in os.environ', "SOME_VALUE", 'if os.getenv("MODE_TOKEN"'),
    ("a.js", 'ok = (getenv("MODE_TOKEN", "SOME_VALUE") ? "AUTH_TOKEN" : "OLD_TOKEN") in process.env', "SOME_VALUE", '? "AUTH_TOKEN" : "OLD_TOKEN"'),
    ("a.py", 'password = str ("SOME_VALUE")', "SOME_VALUE", "password"), ("a.js", 'const password = String ("SOME_VALUE");', "SOME_VALUE", "password"),
    ("a.py", 'x = os.getenv("A_TOKEN") or str ("SOME_VALUE")', "SOME_VALUE", '"A_TOKEN"'), ("a.py", 'x = os.getenv("A_TOKEN", str ("SOME_VALUE"))', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = os.getenv("A_TOKEN", "SOME_VALUE") in os.environ.values()', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'ok = os.getenv("A_TOKEN", "SOME_VALUE") in os.environ["B_TOKENS"].split(",")', "SOME_VALUE", '"B_TOKENS"'),
    ("a.py", 'ok = os.getenv("A_TOKEN", "SOME_VALUE") in os.environ.copy().values()', "SOME_VALUE", '"A_TOKEN"'),
    ("a.js", 'ok = getenv("A_TOKEN", "SOME_VALUE") in process.env.TOKENS', "SOME_VALUE", '"A_TOKEN"'),
    ("a.py", 'password = str("SOME_VALUE")', "SOME_VALUE", "password"), ("a.py", 'x = os.getenv("A_TOKEN") or ("SOME_VALUE")', "SOME_VALUE", '"A_TOKEN"'),
    ("a.java", 'env.getOrDefault("A_TOKEN", String.valueOf("SOME_VALUE"));', "SOME_VALUE", '"A_TOKEN"'), ("a.js", 'process.env[a ? b : pick({ x: c ? d : 1, password: "SOME_VALUE" })]', "SOME_VALUE", "pick"),
    ("a.java", 'env.getOrDefault("AUTH_TOKEN", "SOME_VALUE")', "SOME_VALUE", '"AUTH_TOKEN"'),
    ("a.py", 'set_password("HUNTER")', "HUNTER", "set_password"), ("Dockerfile", 'ENV AUTH_TOKEN "SOME_VALUE"', "SOME_VALUE", "AUTH_TOKEN"),
    ("Dockerfile", 'RUN tool --token "SOME_VALUE"', "SOME_VALUE", "--token"), ("a.json", '{"apiKey": "SOME_VALUE"}', "SOME_VALUE", "apiKey"),
    ("a.yml", "SESSION_SIGNATURE=hunter2", "hunter2", "SESSION_SIGNATURE="), ("a.py", 'cookie = "hunter2"', "hunter2", "cookie"),
    ("a.py", 'signingKey = "hunter2"', "hunter2", "signingKey"), ("a.sh", "export PGPASS=hunter2", "hunter2", "PGPASS="),
    ("a.txt", "GIT=https://hunter2@example.test/x", "hunter2", "@example.test/x"),
    # 값이 이름과 다른 줄에 있다. 이어진 부분만 가리고 뒤의 줄은 남긴다
    ("a.yml", "api_tokens:\n- hunter2\n- more\nport: 80", "hunter2", "port: 80"), ("a.yml", "password: |  # multi\n  hunter2\nport: 80", "hunter2", "port: 80"),
    ("a.yml", "password: # list\n- hunter2\nport: 80", "hunter2", "port: 80"), ("a.yml", "password: one\n  hunter2\nport: 80", "hunter2", "port: 80"),
    ("a.yml", "- password: |\n    hunter2\n  port: 80", "hunter2", "port: 80"), ("a.json", '{\n  "credentials": {\n    "a": "hunter2"\n  },\n  "port": 80\n}', "hunter2", '"port": 80'),
    ("a.toml", 'tokens = [\n  "hunter2",\n]\nport = 80', "hunter2", "port = 80"), ("a.toml", 'secret = """\nhunter2\n"""\nport = 80', "hunter2", "port = 80"),
    ("a.yml", "- value: hunter2\n  name: DB_PASSWORD\n- value: 80\n  name: PORT", "hunter2", "value: 80"),
    ("a.yml", "- name: DB_PASSWORD\n  description: db\n  value: hunter2\n- name: PORT\n  value: 80", "hunter2", "value: 80"),
    ("a.yml", "name: DB_PASSWORD\nvalue: >-\n  hunter2\nport: 80", "hunter2", "port: 80"),
    ("a.xml", "<a>\n<name>db.password</name>\n<description>db</description>\n<value>\nhunter2\n</value>\n</a>\n<port>80</port>", "hunter2", "<port>80</port>"),
    ("a.xml", "<password>\n  hunter2\n</password>\n<port>80</port>", "hunter2", "<port>80</port>"),
    ("a.xml", '<credentials>\n  <user name="hunter2">hunter2</user>\n</credentials>\n<port>80</port>', "hunter2", "<port>80</port>"),
    ("Dockerfile", "RUN cat <<EOF > /etc/token\nhunter2\nEOF\nEXPOSE 80", "hunter2", "EXPOSE 80"), ("Dockerfile", "RUN tool --token \\\n  hunter2\nEXPOSE 80", "hunter2", "EXPOSE 80"),
    ("a.py", 'API_KEY = (\n    "hunter2"\n)\nhost = "db"', "hunter2", 'host = "db"'), ("a.py", 'API_KEY = (\n    "SOME_VALUE"\n)\nhost = "db"', "SOME_VALUE", 'host = "db"'),
    ("a.py", 'password = load(1,\n"hunter2")\nhost = "db"', "hunter2", 'host = "db"'), ("a.js", 'const token = // next line\n"hunter2";\nconst host = "db";', "hunter2", 'host = "db"'),
    ("a.js", 'mail({\n  auth: {\n    user: "hunter2",\n  },\n  host: "db" });', "hunter2", 'host: "db"'),
    ("a.py", 'SECRET = (\n  """\nhunter2\n"""\n)\nhost = "db"', "hunter2", 'host = "db"'),
    # 이어진 명령에서는 옵션의 값 하나만 가린다
    ("Dockerfile", "RUN tool --token \\\n  hunter2 \\\n  --port 8080", "hunter2", "--port 8080"), ("Dockerfile", 'RUN tool --token \\\n  "hunter2 more" --port 8080', "hunter2", "--port 8080"),
    ("Dockerfile", "RUN tool --token \\\n  # note\n  hunter2 \\\n  --port 8080", "hunter2", "--port 8080"), ("Dockerfile", "RUN tool --token \\\nabc\\\nhunter2 \\\n  --port 8080", "hunter2", "--port 8080"),
    ("Dockerfile", "RUN tool --token \\\n  one \\\n  --password \\\n  hunter2 \\\n  --port 8080", "hunter2", "--port 8080"),
    ("Dockerfile", "RUN tool --token \\\n  one --password=hunter2 \\\n  --port 8080", "hunter2", "--port 8080"), ("Dockerfile", 'RUN tool --token \\\n  "abc \\\nhunter2" \\\n  --port 8080\nEXPOSE 80', "hunter2", "EXPOSE 80"),
    ("Dockerfile", "RUN tool --token \\\n  one --password \\\n  hunter2 \\\n  --port 8080", "hunter2", "--port 8080"),
    ("Dockerfile", "RUN tool --no-auth \\\n  --password \\\n  hunter2 \\\n  --port 8080", "hunter2", "--port 8080"),
    ("a.toml", '["database.main"]\nname = "DB_PASSWORD"\nvalue = "hunter2"\n["server.port"]\nvalue = 8080', "hunter2", "value = 8080"),
    ("a.toml", '["database,primary"]\nname = "DB_PASSWORD"\nvalue = "hunter2"\n[["server[port]"]]\nvalue = 8080', "hunter2", "value = 8080"),
    # `=\\`나 `값\\` 다음 줄의 들여쓰지 않은 첫 글자는 앞의 값에 붙는다. 들여썼으면 다른 옵션이다
    ("Dockerfile", "RUN tool --token=\\\n--hunter2 \\\n  --port 8080", "hunter2", "--port 8080"), ("Dockerfile", "RUN tool --token=\\\n\\\n--hunter2 --port 8080", "hunter2", "--port 8080"),
    ("Dockerfile", "RUN tool --token \\\n  abc\\\n--hunter2 \\\n  --port 8080", "hunter2", "--port 8080"),
    # DB 주소라도 계정이 들어 있으면 가린다. 주소가 아닌 값도 그대로 가린다
    ("a.js", 'const url = remote ? tokenizedUrl :\n  "postgres://app:hunter2@db/app";', "hunter2", "@db/app"), ("a.js", 'const url = { tokenizedUrl:\n  "hunter2", port: 80 };', "hunter2", "port: 80"),
    ("a.py", 'DB_AUTH = "postgres:hunter2"\nport = 80', "hunter2", "port = 80"), ("a.py", 'DB_PASSWORD = "redis:hunter2"\nport = 80', "hunter2", "port = 80"),
    ("a.js", 'const token = remote ? remoteToken : "hunter2";\nconst port = 80;', "hunter2", "port = 80"), ("a.js", 'const token = "mysql://db/app?password=hunter2";\nconst port = 80;', "hunter2", "port = 80"),
    # 비밀값의 자리에 넣은 것은 DB 주소 모양이어도 가린다. 접속 옵션은 비밀값만 가린다
    ('a.js', 'const c = {\n  password: "sqlite:///hunter2",\n  port: 80 };', 'hunter2', 'port: 80'),
    ('a.js', 'const c = {\n  password:\n    "sqlite:///hunter2",\n  port: 80 };', 'hunter2', 'port: 80'),
    ('a.js', 'const password = remote ?\n  tokenizedUrl :\n  "sqlite:///hunter2";\nconst port = 80;', 'hunter2', 'port = 80'),
    ('a.js', 'config["password"] = "sqlite:///hunter2";\nconst port = 80;', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.getenv("DB_PASSWORD", "sqlite:///hunter2")\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'user.set_password("sqlite:///hunter2")\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'connect(host, password="sqlite:///hunter2", port=80)', 'hunter2', 'port=80'),
    ('a.yml', 'password: "sqlite:///hunter2"\nport: 80', 'hunter2', 'port: 80'),
    ('Dockerfile', 'ENV DB_PASSWORD "sqlite:///hunter2"\nEXPOSE 80', 'hunter2', 'EXPOSE 80'),
    ('a.js', 'const url = remote ? tokenizedUrl :\n  "mysql://db/app?ssl=true&password=hunter2";', 'hunter2', 'mysql://db/app?ssl=true&password=<redacted>'),
    # `default`는 그것을 품은 호출이나 객체의 이름을 본다. 함수가 돌려준 값도 비밀번호의 자리면 가린다
    ('a.py', 'url = os.getenv("DB_PASSWORD", default="sqlite:///hunter2?mode=ro")\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.getenv(default="sqlite:///hunter2?mode=ro", key="DB_PASSWORD")\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'password: str = Field(min=1, default="sqlite:///hunter2?mode=ro")\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'parser.add_argument("--password", default="sqlite:///hunter2?mode=ro")\nport = 80', 'hunter2', 'port = 80'),
    ('a.js', 'const c = { password: { type: String, default: "sqlite:///hunter2?mode=ro" }, port: 80 };', 'hunter2', 'port: 80'),
    ('a.py', 'password = quote("sqlite:///hunter2?mode=ro")\nport = 80', 'hunter2', 'port = 80'),
    ('a.js', 'const token = "mysql://db/app?hunter2";\nconst port = 80;', 'hunter2', 'port = 80'),
    ('a.toml', '[database]\nname = "DB_PASSWORD"\nnote = """a \\""" b\n[ options ]\n"""\nvalue = "hunter2"\n[server]\nvalue = 8080', 'hunter2', 'value = 8080'),
    # 조회가 찾는 이름의 기본값이다. 옵션 값 속의 `?` 뒤에 적은 비밀번호도 가린다
    ('a.py', 'url = os.getenv("DB_PASSWORD") or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.js', 'const url = process.env.DB_PASSWORD || "sqlite:///hunter2";\nconst port = 80;', 'hunter2', 'port = 80'),
    ('a.py', 'url: str = Field(validation_alias=AliasChoices("DB_PASSWORD", "PW"), default="sqlite:///hunter2")\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'auth_engine = create_engine("mysql://db/app?a=b?password=x?hunter2&ssl=true")', 'hunter2', 'mysql://db/app?a=b?password=<redacted>&ssl=true'),
    ('a.py', 'url = os.getenv(key="DB_PASSWORD") or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.getenv("DB_PASSWORD", "") or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.getenv("DB_PASSWORD", None) or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.environ.get("DB_PASSWORD", "") or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.getenv(DB_PASSWORD) or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = (os.getenv("DB_PASSWORD")) or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.py', 'url = os.getenv("DB_PASSWORD").strip() or "sqlite:///hunter2"\nport = 80', 'hunter2', 'port = 80'),
    ('a.js', 'const url = process . env . DB_PASSWORD || "sqlite:///hunter2";\nconst port = 80;', 'hunter2', 'port = 80'),
    # 여러 줄 문자열 속의 구역이나 항목 모양은 경계가 아니다
    ('a.toml', '[database]\nname = "DB_PASSWORD"\nnote = """\n[ options ]\n"""\nvalue = "hunter2"\n[server]\nvalue = 8080', 'hunter2', 'value = 8080'),
    ('a.toml', '[server]\nvalue = 8080\n[database]\nvalue = "hunter2"\nnote = \'\'\'\n[ options ]\n- x\n\'\'\'\nname = "DB_PASSWORD"', 'hunter2', 'value = 8080'),
    ('a.yml', '- name: DB_PASSWORD\n  note: |\n    [ options ]\n    - x\n  value: hunter2\n- name: PORT\n  value: 8080', 'hunter2', 'value: 8080'),
    ("a.yml", "credentials:\n  a: hunter2 --token \\\n    x\nport: 80", "hunter2", "port: 80"),
    ("a.properties", "password=\\\n  one \\\n  hunter2\nport=80", "hunter2", "port=80"),
    # 값이 이름보다 먼저 와도 같은 구역이면 가리고, 다른 구역의 값은 남긴다
    ("a.toml", '[server.port]\nvalue = 8080\n\n[database]\nvalue = "hunter2"\nname = "DB_PASSWORD"', "hunter2", "value = 8080"),
    ("a.ini", "[database]\nname = DB_PASSWORD\nvalue = hunter2\n[server]\nvalue = 8080", "hunter2", "value = 8080"),
    ("a.py", 'cookie = (\n    "hunter2"\n)\nhost = "db"', "hunter2", 'host = "db"'), ("a.py", 'signature = (  # note\n\n    b"hunter2"\n    b"hunter2")\nhost = "db"', "hunter2", 'host = "db"'),
    ("a.js", 'const cookie =\n  "hunter2";\nconst host = "db";', "hunter2", 'host = "db"'),
    ("a.txt", "a\n-----BEGIN " + "PRIVATE KEY-----\nhunter2\n-----END " + "PRIVATE KEY-----\nb", "hunter2", "b"),
]


@pytest.mark.parametrize("name, text, secret, kept", MASKED)
def test_values_are_masked_and_names_stay(root, name, text, secret, kept):
    (root / name).write_text(text, encoding="utf-8")
    result = read_file(root, name)["data"]
    assert secret not in result["content"] and kept in result["content"]
    assert result["total_lines"] == text.count("\n") + 1                       # 근거 줄 번호가 원본과 같다
    assert search_files(root, secret, name)["data"]["matches"] == []           # 검색으로도 있는지 알 수 없다


@pytest.mark.parametrize("name, line", [
    ("a.py", 'token = os.environ["AUTH_TOKEN"]'), ("a.py", 'names = ["DB_PASSWORD", "AUTH_TOKEN"]'), ("a.js", 'const jwt = require("jsonwebtoken");'),
    ("a.js", 'import NextAuth from "next-auth";'), ("a.js", 'app.use("/auth", router);'), ("package.json", '"jsonwebtoken": "^9.0.2",'),
    ("a.yml", "password: ${DB_PASSWORD}"), ("a.py", "app.run(port=9000)"), ("Dockerfile", 'CMD ["uvicorn", "app.main:app", "--port", "9000"]'),
    ("requirements.txt", "psycopg2==2.9.9"), ("a.py", 'names = ["PORT", "DB_HOST", "AUTH_TOKEN"]'), ("a.js", 'requireEnv("PORT", "DB_HOST", "AUTH_TOKEN");'),
    ("a.json", '{"env": ["PORT", "DB_HOST", "AUTH_TOKEN"]}'), ("a.py", 'port, token = os.getenv("PORT"), os.getenv("AUTH_TOKEN")'),
    ("a.py", 'TOKEN_ENV = "AUTH_TOKEN"'), ("a.py", 'password: str = Field(alias="DB_PASSWORD")'), ("a.py", 'x = get_secret("DB_HOST")'),
    ("a.py", 'has_token = "AUTH_TOKEN" in os.environ'), ("a.py", 'no_token = "AUTH_TOKEN" not in environ'), ("a.js", 'const hasToken = "AUTH_TOKEN" in process.env;'),
    ("a.py", 'os.getenv("A_TOKEN", get_secret("B_TOKEN"))'), ("a.java", 'System.getenv().getOrDefault("A_TOKEN", System.getenv().get("B_TOKEN"));'),
    ("a.py", 'os.getenv("A_TOKEN", os.environ["B_TOKEN"])'), ("a.py", 'os.getenv("A_TOKEN", x if "B_TOKEN" in os.environ else None)'),
    ("a.py", 'settings.set_password_env("DB_PASSWORD")'), ("a.js", 'config.setTokenName("AUTH_TOKEN");'),
    ("a.py", 'os.getenv((configured_name or "AUTH_TOKEN"))'), ("a.py", 'os.environ[((name or "AUTH_TOKEN"))]'), ("a.py", 'os.getenv(pick(a, b) or "AUTH_TOKEN")'),
    ("a.js", 'x = process.env[(name ?? (other || "AUTH_TOKEN"))];'), ("a.py", 'os.getenv(configured_name or "AUTH_TOKEN")'), ("a.py", 'os.environ[names.get(key) or "AUTH_TOKEN"]'), ("a.js", 'x = process.env[name || "AUTH_TOKEN"];'),
    ("a.js", 'process.env[useCustom ? customToken : "FALLBACK_TOKEN"]'), ("a.js", 'process.env[c ? "A_TOKEN" : (d ? customToken : "B_TOKEN")]'),
    ("a.py", 'ok = (name or "AUTH_TOKEN") in os.environ'), ("a.py", 'ok = (("AUTH_TOKEN")) in os.environ'),
    ("a.js", 'process.env[useCustom ? config?.authToken : "FALLBACK_TOKEN"]'), ("a.js", 'process.env[a ? b ? "A_TOKEN" : c.token : d ?? authToken ? authToken : "B_TOKEN"]'),
    ("a.java", 'env.getOrDefault("A_TOKEN", env.get(String.valueOf("B_TOKEN")));'),
    ("a.py", 'ok = os.getenv("TOKEN_NAME", "AUTH_TOKEN") in os.environ'), ("a.py", 'ok = os.getenv("TOKEN_NAME", str("AUTH_TOKEN")) in os.environ'),
    ("a.py", 'ok = os.getenv("TOKEN_NAME", "AUTH_TOKEN") in os.environ.keys()'), ("a.py", 'ok = os.getenv("TOKEN_NAME", "AUTH_TOKEN") in os.environ.copy()'), ("a.py", 'ok = "AUTH_TOKEN" in os.environ and token'),
    ("a.py", 'SECRET_KEYS = (("AUTH_TOKEN".strip()), "B_TOKEN")'), ("a.py", 'SECRET_KEYS = ("AUTH_TOKEN".strip(), other)'),
    ("a.py", 'has_token = ("AUTH_TOKEN".strip()) in os.environ'), ("a.py", 'has_token = "A_TOKEN".upper().strip() in os.environ and "AUTH_TOKEN".strip() not in os.environ'),
    ("a.py", 'ok = str(("AUTH_TOKEN").strip()) in os.environ.keys()'),
    ("a.py", 'has_token = ("AUTH_TOKEN" + suffix(a, b)) in os.environ'), ("a.py", 'has_token = (("AUTH_TOKEN" if a else b)) not in os.environ.copy()'),
    ("a.py", 'SECRET_KEYS = ("AUTH_TOKEN".strip()), "B_TOKEN"'), ("a.py", 'SECRET_KEYS: tuple = "AUTH_TOKEN", "B_TOKEN"'),
    ("a.py", 'ok = os.getenv("TOKEN_NAME", "AUTH_TOKEN") in os.environ.copy().keys()'),
    ("a.py", 'ok = (os.getenv("TOKEN_NAME", "AUTH_TOKEN") if f(a, b) else "OLD_TOKEN") in os.environ'),
    ("a.js", 'ok = (getenv("MODE_TOKEN", "AUTH_TOKEN") ?? fallbackName) in process.env'), ("a.js", 'ok = (getenv("A_TOKEN", "AUTH_TOKEN") ?? "OLD_TOKEN") in process.env'),
    ("a.py", 'SECRET_KEYS = "A_TOKEN", "B_TOKEN"  # 이름, "C_TOKEN"'),
    ("a.js", 'ok = "AUTH_TOKEN".toUpperCase().trim() in process.env'),
    *[("a.js", f'ok = {shape} in process.env') for call in ("normalize()", "concat(suffix)", "padEnd(20)", "slice(0, 4)", "toLocaleUpperCase()", "valueOf()",
                                                                                       "toWellFormed()", "split(sep)[0]", "split(sep)[0].trim()", "split(/,/).at(0)")
      for shape in (f'getenv("TOKEN_NAME", "AUTH_TOKEN").{call}', f'(getenv("TOKEN_NAME", "AUTH_TOKEN").{call})')],
    *[("a.py", f'ok = {shape} in os.environ') for call in ("title()", "format(env)", "translate(table)", "replace(f(a), b).strip()", "split(sep)[0]", "partition(sep)[0].strip()",
                                                                 "rsplit(sep, 1)[-1]", "rpartition(sep)[2]", "splitlines()[0]")
      for shape in (f'(os.getenv("TOKEN_NAME", "AUTH_TOKEN").{call})',)],
    ("a.py", 'SECRET_KEYS = (("AUTH_TOKEN"),)'), ("a.py", 'SECRET_KEYS = ((("AUTH_TOKEN")), "B_TOKEN")'),
    ("a.py", 'SECRET_KEYS = ("A_TOKEN", "B_TOKEN")'), ("a.js", 'process.env[c ? customToken : ("B_TOKEN")]'),
    ("a.js", 'x = process.env[name ?? "PORT"] + token;'), ("a.py", 'setToken(os.environ["AUTH_TOKEN"])'),
])
def test_lines_without_a_value_are_left_alone(root, name, line):
    (root / name).write_text(line, encoding="utf-8")
    assert read_file(root, name)["data"]["content"] == "1: " + line
    assert search_files(root, line, name)["data"]["matches"] == [{"path": name, "line": 1, "text": line}]


def test_a_value_that_goes_on_is_masked_with_windows_line_ends():
    masked = mask_values("RUN tool --token \\\r\nabc\\\r\nhunter2 \\\r\n  --port 8080\r\n", "Dockerfile")
    assert masked == "RUN tool --token \\\r\n<redacted>\\\r\n<redacted> \\\r\n  --port 8080\r\n"


@pytest.mark.parametrize("name, text", [
    ("package.json", '{\n  "dependencies": {\n    "passport": "^0.7.0",\n    "express-session": "^1.18.0",\n    "pg": "^8.0.0"\n  }\n}'),
    ("a.properties", "spring.session.store-type=redis\nserver.port=80"), ("a.yml", "spring:\n  session:\n    store-type: redis\nserver:\n  port: 80"),
    ("a.py", 'def authenticate(user):\n    engine = create_engine("sqlite:///app.db")\n    return engine\nport = 80'),
    ("a.py", 'if token:\n    engine = create_engine("sqlite:///app.db")'), ("a.py", 'session = sessionmaker(\n    bind=create_engine("sqlite:///app.db"))'),
    ("a.js", 'const authenticate = async (req, res) => {\n  const client = connect("redis");\n};'), ("a.py", 'SECRET_KEYS = [\n    "A_TOKEN",\n    "B_TOKEN"\n]'),
    ("a.py", 'API_KEY = (\n    os.getenv("API_KEY")\n)'), ("a.yml", "- name: PORT\n  value: 80\n- name: HOST\n  value: db"),
    ("Dockerfile", "RUN login $API_TOKEN \\\n  && serve --port 80"), ("Dockerfile", 'RUN tool --token \\\n  "$API_TOKEN" \\\n  --port 8080'),
    ("a.toml", '[server.port]\nvalue = 8080\n\n[database]\nname = "DB_PASSWORD"'), ("a.ini", "[server]\nvalue = 8080\n[database] ; main\nname = DB_PASSWORD"),
    ("a.toml", '[server.port]\nvalue = 8080\n["database.main"]\nname = "DB_PASSWORD"'), ("a.toml", '["database.main"]\nname = "DB_PASSWORD"\n[["server.port"]]\nvalue = 8080'),
    ("a.toml", '[server.port]\nvalue = 8080\n["database,primary"]\nname = "DB_PASSWORD"'), ("a.toml", "[server.port]\nvalue = 8080\n[ 'database[main]' . \"a\\\"b\" ] # main\nname = \"DB_PASSWORD\""),
    ("a.toml", '["database,primary"]\nname = "DB_PASSWORD"\n[["server[port]"]]\nvalue = 8080'),
    ("a.js", 'const url = useRemote ? tokenizedUrl :\n  "sqlite:///app.db";'), ("a.js", 'const url = useRemote ? tokenizedUrl : "sqlite:///app.db";'), ("a.js", 'const url = useRemote ?\n  tokenizedUrl :\n  "sqlite:///app.db";'),
    ("a.js", 'const url = useRemote ?\n  remoteSession :\n  "sqlite:///app.db";'), ("a.js", 'const url = useRemote\n  ? remoteSession\n  : "postgres://db/app";'), ("A.java", 'String url = remote ? tokenUrl :\n    "jdbc:mysql://db:3306/app";'),
    ("Dockerfile", "RUN tool --token=\\\n  --port 8080"),
    # 비밀값의 자리가 아닌 DB 주소는 비밀 이름 옆에서도, 접속 옵션이 있어도 남는다
    ('a.js', 'const url = useRemote ? tokenizedUrl :\n  "postgresql://db/app?sslmode=require";'),
    ('a.js', 'const url = useRemote ?\n  remoteSession :\n  "postgresql://db/app?sslmode=require&connect_timeout=3";'),
    ('a.js', 'const url = a ? token1 : b ? token2 : "mysql://db/app?ssl=true";'),
    ('a.js', 'const c = {password, url: remote ? tokenizedUrl : "sqlite:///a.db"};'),
    ('a.py', 'auth_engine = create_engine("postgresql://db/app?sslmode=require")'),
    ('a.py', 'AUTH_DATABASE_URL = os.getenv("AUTH_DATABASE_URL", "postgresql://db/app?sslmode=require")'),
    ('a.toml', 'name = "DB_PASSWORD"\nnote = """\n[ options ]\n"""\n[server]\nvalue = 8080'),
    # 앞 문장의 비밀 이름은 다음 문장과 상관없다. 주석이나 한 줄 문자열 속의 따옴표는 여러 줄 문자열을 열지 않는다
    ('a.js', 'function open() {\n  const password = process.env.DB_PASSWORD\n  return useRemote ? tokenizedUrl :\n    "sqlite:///app.db?mode=ro"\n}'),
    ('a.js', 'const password = read()\nconnect(useRemote ? tokenizedUrl : "sqlite:///app.db?mode=ro")'),
    ('a.py', 'password = read()\nauth_engine = create_engine(\n    "sqlite:///app.db?mode=ro")'),
    ('a.py', 'url = os.getenv("AUTH_DATABASE_URL", default="sqlite:///app.db?mode=ro")'),
    ('a.toml', '[database]\nname = "DB_PASSWORD" # """\n[server] # """\nvalue = 8080'),
    ('a.toml', '[database]\nname = "DB_PASSWORD"\nnote = \'a """ b\'\n[server]\nvalue = 8080 # """'),
    # 안쪽 호출이나 뒤의 다른 호출이 읽는 이름은 이 주소와 상관없다. TOML에서는 주석을 값에 붙여 써도 된다
    ('a.py', 'engine = create_engine(remote_url(os.getenv("DB_PASSWORD")) or "sqlite:///app.db")'),
    ('a.py', 'engine = create_engine(\n    remote_url(os.getenv("DB_PASSWORD"))\n    or "sqlite:///app.db")'),
    ('a.js', 'connect(remoteUrl(process.env.DB_PASSWORD) || "sqlite:///app.db");'),
    ('a.py', 'auth = create_engine("sqlite:///app.db"), read(key="AUTH_TOKEN")'),
    ('a.py', 'AUTH_DATABASE_URL = (\n    # url = os.getenv("DB_PASSWORD") or\n    "sqlite:///app.db")'),
    ('a.js', 'const authUrl = pick(\n  // process.env.DB_PASSWORD ||\n  "sqlite:///app.db");'),
    ('a.py', 'engine = create_engine(os.getenv("AUTH_DATABASE_URL", remote(os.getenv("DB_PASSWORD"))) or "sqlite:///app.db")'),
    ('a.py', 'url = os.getenv("DATABASE_URL" if os.getenv("DB_PASSWORD") else "LOCAL_DATABASE_URL", "sqlite:///app.db")'),
    ('a.py', 'url = os.getenv("DATABASE_URL" if os.getenv("DB_PASSWORD") else "LOCAL_DATABASE_URL") or "sqlite:///app.db"'),
    ('a.py', 'url = os.getenv("DATABASE_URL" if os.getenv("DB_PASSWORD") else "LOCAL_DATABASE_URL").strip() or "sqlite:///app.db"'),
    ('a.toml', '[database]\nname = "DB_PASSWORD"\nretry = 3# """\n[server]\nvalue = 8080 # """'),
    ('a.py', 'AUTH_DATABASE_URL = os.getenv("AUTH_DATABASE_URL", "postgresql://db/app?application_name=report?stage&sslmode=require")'),
    ("a.js", 'const url = useRemote ? remoteSession :\n  "sqlite:///app.db";'), ("a.js", 'const url = useRemote ? remoteSession : (\n  "sqlite:///app.db");'),
    ("Dockerfile", "RUN tool --no-auth \\\n  --port 8080 \\\n  --host db"),
    ("a.toml", '[[env]]\nname = "DB_PASSWORD"\n[[env]]\nvalue = 8080'), ("a.py", 'session = (\n    sessionmaker(bind=create_engine("sqlite:///app.db"))\n)'), ("a.yml", "- key: app\n  operator: In"), ("a.xml", "<name>port</name>\n<value>80</value>")])
def test_nothing_is_lost_around_a_word_that_only_looks_secret(name, text):
    """가리기가 넓어져 2안·3안이 보던 포트와 DB의 근거가 사라지면 안 된다."""
    assert mask_values(text, name) == text


@pytest.mark.parametrize("key", ["keywords", "KEYWORDS", "Keywords", "keyboard"])
def test_a_list_whose_name_only_starts_with_key_is_kept(key):
    """`package.json`의 `keywords`는 비밀이 아니고, DB나 프레임워크의 이름이 들어 있다."""
    for name, text in (("a.yml", f"{key}:\n  - mongodb\n  - express\n"), ("package.json", f'{{\n  "{key}": [\n    "mongodb",\n    "express"\n  ]\n}}\n')):
        assert mask_values(text, name) == text


@pytest.mark.parametrize("key", ["key", "keys", "api_keys", "apiKeys", "STRIPE_KEYS", "api_key_prod", "signing_key_v2", "stripe_key_live", "api_key_list",
                                 "access_key_ids", "stripe_key_list", "jwt_key_v2", "stripeKeyList", "stripeKeyLive", "STRIPE_KEY_LIST", "apikeylist"])
def test_a_list_whose_name_has_the_word_key_is_masked(key):
    for name, text in (("a.yml", f"{key}:\n  - hunter2\nport: 80\n"), ("a.json", f'{{\n  "{key}": [\n    "hunter2"\n  ],\n  "port": 80\n}}\n')):
        masked = mask_values(text, name)
        assert "hunter2" not in masked and key in masked and "80" in masked and masked.count("\n") == text.count("\n")


LOOSE = ["stripe_key_v2", "stripeKeyLive", "stripe_key_list", "STRIPE_KEYS", "stripekeylist", "keystore", "keypair", "keyring", "keyfile", "keychain", "keyvault",
         "DB_PASS_PROD", "db_creds", "cred_value", "session_cookies", "session_id", "signature_v2", "passcodes"]


@pytest.mark.parametrize("key", LOOSE)
@pytest.mark.parametrize("name, text", [
    ("a.yml", "%s: hunter22abc"), ("a.yml", "%s: [hunter22abc, 'hunter22abc']"), ("a.yml", "%s:\n  - hunter22abc"), ("a.yml", "%s:\n- hunter22abc"),
    ("a.yml", "%s:\n  prod: hunter22abc"), ("a.yml", "x: ${%s:-hunter22abc}"), (".env.example", "%s=hunter22abc"), ("Dockerfile", "ENV %s hunter22abc"),
    ("a.json", '{"%s": "hunter22abc"}'), ("a.json", '{\n  "%s": [\n    "hunter22abc"\n  ]\n}'), ("a.xml", "<%s>hunter22abc</%s>"),
    ("a.py", '%s = "hunter22abc"'), ("a.py", '%s = ["hunter22abc", "hunter22abc"]'), ("a.py", '%s = [\n    "hunter22abc",\n]'),
    ("a.py", '%s = os.getenv("A_B", "hunter22abc")'), ("a.py", '%s = os.getenv("A_B") or "hunter22abc"'),
    ("a.ts", 'const %s: string[] = ["hunter22abc"];'), ("a.js", 'const x = { %s: "hunter22abc" };'),
])
def test_a_value_of_a_name_with_a_secret_word_inside_is_masked(name, text, key):
    """비밀 낱말이 이름의 끝이 아니어도(`stripe_key_v2`·`DB_PASS_PROD`) 바로 적은 값과 목록은 가린다."""
    masked = mask_values(text.replace("%s", key) + "\nport: 8080\n", name)
    assert "hunter22abc" not in masked and "port: 8080" in masked and key in masked


@pytest.mark.parametrize("name, text", [("a.yml", "auth:\n  - hunter22abc"), ("a.json", '{\n  "auth": [\n    "hunter22abc"\n  ]\n}'), ("a.yml", "sessions:\n  - hunter22abc"),
                                        ("a.json", '{\n  "auth": [\n    "hunter22abc", "hunter22abc",\n    "hunter22abc"\n  ],\n  "port": 8080\n}'),
                                        ("a.json", '{\n  "auth": ["hunter22abc",\n    "hunter22abc"],\n  "port": 8080\n}'),
                                        ("a.json", '{\n  "auth": [\n    {\n      "k": "hunter22abc"\n    },\n    "hunter22abc"\n  ],\n  "port": 8080\n}'),
                                        ("a.yml", "sessions: [\n  hunter22abc, hunter22abc,\n  hunter22abc]\nport: 8080"),
                                        ("a.yml", "auth: [\n  hunter22abc,\nport: 8080")])
def test_a_list_under_auth_is_masked(name, text):
    """한 줄에 여러 개를 적어도 목록이 닫힐 때까지 가리고, 그 뒤의 포트는 남긴다."""
    masked = mask_values(text, name)
    assert "hunter22abc" not in masked and ("8080" in masked) == ("8080" in text)


@pytest.mark.parametrize("name, text", [
    ("a.py", 'DB_PASS_PROD = r"hunter22abc"'), ("a.py", 'db_creds = b"hunter22abc"'), ("a.py", "db_creds = Rb'hunter22abc'"), ("a.py", 'STRIPE_KEYS = [b"hunter22abc"]'),
    ("a.py", 'DB_PASS_PROD = """hunter22abc"""'), ("a.py", 'DB_PASS_PROD = """\nhunter22abc\n"""'), ("a.js", "const stripeKeyV2 = `\nhunter22abc\n`;"),
    ("a.toml", 'stripe_key_v2 = """\nhunter22abc\n"""'), ("a.py", 'STRIPE_KEYS = "hunter22abc", "hunter22abc"'), ("a.py", 'db_creds = "a" + "hunter22abc"'),
    ("a.yml", '- "STRIPE_KEY_V2=hunter22abc"'), ("a.yml", 'url: "https://host/?session_id=hunter22abc&x=1"'), ("a.py", 'os.environ["DB_PASS_PROD"] = "hunter22abc"'),
])
def test_other_ways_to_write_the_value_are_masked(name, text):
    """문자열 접두어, 여러 줄 문자열, 괄호 없는 나열, 이어 붙인 문자열, 주소의 옵션."""
    masked = mask_values(text + "\nport = 8080\n", name)
    assert "hunter22abc" not in masked and "port = 8080" in masked


@pytest.mark.parametrize("name, text", [
    ("a.yml", 'auth:\n  image: postgres:16\n  ports:\n    - "5432:5432"'), ("a.yml", "session:\n  store-type: redis"), (".env.example", "SESSION_DRIVER=database"),
    ("a.yml", "key_value_store: redis"), ("a.yml", 'keycloak:\n  image: keycloak\n  ports:\n    - "8080:8080"'), (".env.example", "FOREIGN_KEY_CHECKS=0"),
    ("a.yml", "stripe_key_v2: ${STRIPE_KEY_V2}"), ("a.yml", "restore-keys: ${{ runner.os }}-node-"), ("a.yml", "keystore: /etc/ssl/app.jks"), ("a.json", '"gate_pass": true,'),
    ("a.ini", "[loggers]\nkeys = root,sqlalchemy"), ("a.py", 'stripe_key_v2 = os.getenv("STRIPE_KEY_V2")'), ("a.py", 'STRIPE_KEYS = [os.getenv("STRIPE_KEY_A"), item.get("live")]'),
    ("a.py", 'STRIPE_KEYS = ["STRIPE_KEY_A", "STRIPE_KEY_B"]'), ("a.py", 'DB_KEY_STORE = "redis://cache:6379/0"'), ("a.py", 'KEYS = ["postgres"]'),
    ("a.yml", 'url: "mongodb://db/app?tlsCertificateKeyFile=client.pem&replicaSet=rs0&tls=true"'), ("a.yml", "url: mongodb://db/app?tlsCertificateKeyFile=client.pem&tls=true"),
    ("a.yml", "url: mongodb://db/app?tlsCertificateKeyFile=client.pem;replicaSet=rs0;tls=true"), ("a.js", 'name = isProd ? session_id : "APIKEY";'),
    ("a.py", 'has_api_key = "APIKEY" in os.environ'), ("a.py", 'has_api_key = "APIKEY" not in os.environ'), ("a.py", 'has_keys = ["APIKEY" in os.environ]'),
    ("a.py", 'API_KEYS = ["APIKEY", "TOKENB"]'), ("a.py", 'STRIPE_KEYS = "APIKEY", "TOKENB"'), ("a.py", 'run_key = f"run:{run.id}"'),
    ("a.py", 'KEY_PORT_RANGE = "8000-8080"'), ("a.jsx", 'onKeyDown={e => { if (e.key === "Enter") open() }}'), ("a.vue", "const passkeyLoading = ref(false);"),
])
def test_what_is_not_a_secret_under_such_a_name_is_kept(name, text):
    """이름에 비밀 낱말이 있어도 DB·포트의 근거, 환경변수 이름, 변수, 경로, 참·거짓은 남긴다."""
    assert mask_values(text, name) == text


@pytest.mark.parametrize("name, text", [
    ("a.py", '# DB_PASS_PROD = """'), ("a.py", "x = 1  # db_creds = '''"), ("a.py", '"""예시\nsession_id: `abc\n"""'), ("a.toml", '# stripe_key_v2 = """'),
    ("a.js", "// stripeKeyV2 = `"), ("a.js", "/* 예시\n * stripeKeyV2 = `\n */"), ("a.js", "/*\n stripeKeyV2 = `\n*/"), ("a.js", "x = 1// stripeKeyV2 = `"),
    ("a.py", 'x = 1# DB_PASS_PROD = """'), ("a.toml", "x = 1# db_creds = '''"), ("a.js", 'x = "// "; // stripeKeyV2 = `'),
])
def test_an_example_in_a_comment_does_not_hide_the_rest(name, text):
    """주석과 설명에 적은 여는 따옴표는 값을 여는 것이 아니다. 아래에 짝이 있어도 그 뒤의 설정은 남긴다."""
    for rest in ("\nport = 8080\n", '\nport = 8080\nnote = """x"""\nother = `x`\n'):
        assert mask_values(text + rest, name) == text + rest


@pytest.mark.parametrize("name, text", [
    ("a.yml", "auth: [\n  hunter22abc, # ] 설명\n  hunter22abc\n]"), ("a.toml", 'auth = [\n  "hunter22abc", # ] 설명\n  "hunter22abc"\n]'),
    ("a.toml", 'auth = [\n  "hunter22abc"# ] 설명\n  ,"hunter22abc"\n]'), ("a.toml", 'auth = [ # ] 설명\n  "hunter22abc",\n  # "hunter22abc"\n]'),
    ("a.yml", "db_creds:\n  - hunter22abc\n# 설명\n  - hunter22abc"), ("a.yml", "tokens:\n  - hunter22abc\n# 설명\n  - hunter22abc"),
    ("a.py", 'STRIPE_KEYS = [\n    "hunter22abc",  # `\n    "hunter22abc"]  # """'), ("a.js", 'const stripeKeys = [\n  "hunter22abc",\n  "hunter22abc"]; /* ` */'),
    ("a.js", 'const stripeKeys = ["hunter22abc",\n  "hunter22abc", `\nhunter22abc\n`];'),
    ("a.js", 'enabled ? session_id = "hunter22abc" : null;'), ("a.js", 'enabled ?session_id="hunter22abc":null;'), ("a.js", 'load("http://web/?a=1");session_id = "hunter22abc";'),
])
def test_a_comment_or_a_condition_beside_the_value_does_not_show_it(name, text):
    """값 옆의 주석에 괄호나 따옴표가 있어도 값은 가리고, 그 뒤의 포트는 남긴다."""
    masked = mask_values(text + "\nport = 8080\n", name)
    assert "hunter22abc" not in masked and "port = 8080" in masked and masked.count("\n") == text.count("\n") + 2


@pytest.mark.parametrize("name, text", [
    ("a.js", 'const stripeKeys = ["/*", `*/\nhunter22abc\n`];'), ("a.js", 'const stripeKeys = [\n  "/*", `*/\nhunter22abc\n`];'), ("a.js", 'const stripeKeys = ["//", `\nhunter22abc\n`];'),
    ("a.js", 'const stripeKeys = [ /* ] */ "hunter22abc", // ] `\n  "hunter22abc"];'), ("a.ts", "class A {\n  #stripeKeyV2 = `\nhunter22abc\n`;\n}"),
    ("a.ts", 'const session_id: string[] = [ // 설명 (\n  "hunter22abc"\n];'), ("a.js", 'const stripeKeyLive =\n  "hunter22abc" +\n  "hunter22abc";'),
    ("a.py", "db_creds = [  # ''' 설명 [\n    '''\nhunter22abc\n''',  # '''\n    '''hunter22abc\n''']  # ["), ("a.py", 'signature_v2 = (\n    "hunter22abc"  # )\n    "hunter22abc"\n)'),
    ("a.toml", "stripe_key_list = [1# ]\n  , '''\nhunter22abc\n''', \"hunter22abc\"]"), ("a.yml", "session_id: [ # ] 설명\n  hunter22abc, 'hunter22abc' ] # ["),
    ("a.kt", 'val db_creds = """\nhunter22abc\n"""'),
])
@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_a_value_over_several_lines_ends_where_it_ends(name, text, end):
    """주석과 문자열에 괄호, 따옴표, 주석 기호가 섞여 있어도 값이 끝나는 데까지만 가린다."""
    rest = '\nport = 8080\nurl = "postgres://db/app"\nnote = """x"""\nother = `x`\n'
    masked = mask_values((text + rest).replace("\n", end), name)
    assert "hunter22abc" not in masked and masked.replace("\r\n", "\n").endswith(rest) and masked.count("\n") == (text + rest).count("\n")


@pytest.mark.parametrize("key", ["API_KEYS", "authTokens", "stripeKeys"])
@pytest.mark.parametrize("name, text", [
    ("a.js", 'const %s = [\n  "hunter22abc", // `\n  "hunter22abc"\n];'), ("a.js", 'const %s = [ // `\n  "hunter22abc",\n  "hunter22abc"\n];'),
    ("a.py", '%s = [\n    "hunter22abc",  # `\n    "hunter22abc",\n]'), ("a.py", "%s = [  # '''\n    \"hunter22abc\",\n    \"hunter22abc\",\n]"),
    ("a.js", "const %s = [\n  'hunter22abc', /* don't ] ` */ 'hunter22abc', // it's\n  'hunter22abc'\n];"), ("a.js", "const %s = [/* db_creds = ''' */ 'hunter22abc'];"),
    ("a.js", 'const %s = [`hunter22abc\n`, `hunter22abc\n`,\n  "hunter22abc"];'), ("a.js", "const %s = `\nhunter22abc\n` + `hunter22abc\n`;"),
    ("a.js", 'const %s = [\n  "hunter22abc",\n  "hunter22abc"\n]; const fn = () => true;'), ("a.js", 'const %s = ["hunter22abc"]; const fn = () => true;'),
    ("a.js", 'const %s = [\n  () => true,\n  "hunter22abc"\n];'), ("a.js", 'const %s = [() => true, "hunter22abc"];'), ("a.js", 'const %s = [ () => true,\n  "hunter22abc"\n];'),
    ("a.js", 'const %s = [\n  "hunter22abc", function () { return 1; },\n  "hunter22abc"\n];'),
    ("a.js", 'const re = /[/*]/;\nconst %s = [\n  "hunter22abc",\n  "hunter22abc"\n];\n/* 설명 */'), ("a.js", 'x.replace(/`/g, "");\nconst %s = [\n  "hunter22abc",\n  "hunter22abc"\n]; // `'),
    ("a.js", 'const res = [\n    /["]/,\n    /[/*]/\n];\nconst %s = [\n  "hunter22abc"\n];\n/* 설명 */'), ("a.jsx", '<p>image/*</p>\nconst %s = [\n  "hunter22abc"\n];\n/* 설명 */'),
    ("a.js", 'const n = Number/* 설명 `\n 끝 */("1");\nconst %s = [\n  "hunter22abc",\n  "hunter22abc"\n];\nconst q = `a`;'),
    ("a.jsx", '<p>\n  image/*\n</p>\nconst %s = [`\nhunter22abc\n`, "hunter22abc"];\n/* 설명 ` */'), ("a.js", 'if (a) /`/.test(b);\nconst %s = [\n  "hunter22abc"\n];\nconst q = `a`;'),
    ("a.js", 'const h = `\n ${on ? `see https://a.b/c` : ""}\n`;\nconst %s = [\n  "hunter22abc"\n];\nconst q = `a`;'),
    ("a.js", 'const h = `\n ${xs.map((x) => { return `/* ${x}`; })}\n`;\nconst %s = [\n  "hunter22abc"\n];\nconst q = `a`;'),
    ("a.js", 'if (a) {\n  f();\n} /`/.test(b);\nconst %s = [\n  `hunter22abc`,\n  "hunter22abc"\n];'), ("a.js", 'if (a) f(); else /`/g.exec(b);\nconst %s = [`hunter22abc`,\n  `hunter22abc`];'),
    ("a.jsx", '<p>{n}/{t} Use the ` key</p>\nconst %s = [\n  `hunter22abc`,\n  "hunter22abc"\n];\nconst q = `a`;'), ("a.js", 'const r = (a) / 2 / f(`b`);\nconst %s = [`hunter22abc`,\n  "hunter22abc"];'),
    ("a.js", 'const %s = ["' + "가나 다" * 300 + '",\n  "hunter22abc"];'), ("a.py", '%s = ["' + "가나 다" * 300 + '",\n    "hunter22abc"]'),
    ("a.js", 'const password = [\n  "a",\n  "' + "가나 다" * 300 + '"]; const %s = [\n  "hunter22abc"\n];'), ("a.js", 'const o = { password: [\n  "a"], %s: [\n  "hunter22abc"] };'),
    ("a.js", 'if (a) /[/*]/.test(b);\nconst %s = `*/\nhunter22abc\n`;'), ("a.js", 'const h = `\n안내\n`; const %s = [`hunter22abc`,\n  "hunter22abc"];'),
    ("a.js", 'log(`%s = [` + rows.join(sep) + `]`);\nconst token = "hunter22abc";'),
    ("a.js", 'const r = (a) / [%s = ["hunter22abc", "hunter22abc"]][0] / o.test("x");'), ("a.jsx", '<p>Use the ` key</p>\nconst %s = `hunter22abc`;'),
    ("a.jsx", "<p>Use the ` key</p>\n" + "const u = `a`;\n" * 40 + 'const %s = [\n  `hunter22abc`,\n  "hunter22abc"\n];'), ("a.js", "if (a) f();\n/`/.exec(b) + /`/.source;\n" + "f(`a`, `b`);\n" * 40 + "const %s = `hunter22abc`;"),
    ("a.js", '/`/.exec(b);\nconst h = `Bearer ${process.env.API_TOKEN}`;\nconst %s = ["hunter22abc"];'),
    ("a.js", 'if (a) /[(`]/.test(b);\nconst %s = [`!hunter22abc`, `!hunter22abc`];'), ("a.js", "if (a) f(); else /'[^']*'|`/.exec(b);\nconst %s = [`!hunter22abc`, `!hunter22abc`];"),
    ("a.js", 'const r = (a) / f("(", [%s = [`!hunter22abc`, "hunter22abc"]]) / o.test("x");'),
    ("a.js", 'const %s = [\n  "hunter22abc",\n  ' + "1234, " * 200 + "1];"), ("a.js", 'const password = [\n  "a",\n  ' + "1234, " * 200 + '1]; const %s = [\n  "hunter22abc"\n];'),
    ("a.js", 'const password = [\n  "a",\n  1]; const %s = [' + "1234, " * 200 + '\n  "hunter22abc"\n];'), ("a.js", "const o = { a: [{ %s: [" + "1234, " * 200 + '\n  "hunter22abc"\n] }] };'),
    ("a.jsx", "<p>Use the ` key</p>\nconst %s = `!hunter22abc`;"), ("a.jsx", "<p>Use the ` key</p>\nconst %s = [\n  `+hunter22abc`,\n  `,hunter22abc`\n];"),
    ("a.js", 'const o = { a: on ? 1 : 2,\n  %s: `\nhunter22abc\n` };'), ("a.js", 'let a = on ? 1 : 2;\nconst o = {\n  %s:\n    "hunter22abc" };'),
])
def test_what_surrounds_a_list_does_not_show_it(name, text, key):
    """예전 이름과 새 이름 모두, 목록 앞뒤와 안쪽의 주석·함수·정규식 때문에 값이 보이거나 뒤의 설정이 사라지지 않는다."""
    text, rest = text.replace("%s", key), '\nconst port = "8080";\nconst url = "postgres://db/app";\n' if name != "a.py" else '\nport = "8080"\nurl = "postgres://db/app"\n'
    masked = mask_values(text + rest, name)
    assert "hunter22abc" not in masked and masked.endswith(rest) and masked.count("\n") == (text + rest).count("\n")


@pytest.mark.parametrize("name", ["a.js", "a.py", "a.yml"])
@pytest.mark.parametrize("size", [1, 400])
def test_a_known_token_is_masked_however_long_the_line_is(name, size):
    """이름에 비밀 낱말이 없어도 아는 모양의 토큰은 1,000자 넘는 줄에서도 가린다."""
    token = "ghp_" + "aB3dE5gH7j" * 3 + "aB3dE5"
    assert token not in mask_values(f'data = "{token} {"가나 다" * size}"\nport = 8080\n', name)


@pytest.mark.parametrize("key", ["API_KEYS", "stripeKeys"])
@pytest.mark.parametrize("text", ['const data = "TOKEN", %s = ["LONG",\n  "hunter22abc"];', 'const %s = [`LONG`,\n  "hunter22abc"]; const data = "TOKEN";', 'const text = `\nTOKEN %s = ["LONG",\n  "hunter22abc"]`;'])
def test_a_known_token_beside_a_long_list_is_masked(text, key):
    """목록을 가리면 1,000자 넘던 줄이 짧아진다. 그 줄에 남는 토큰도 가린다."""
    token = "ghp_" + "aB3dE5gH7j" * 3 + "aB3dE5"
    masked = mask_values(text.replace("%s", key).replace("TOKEN", token).replace("LONG", "가나 다" * 300) + "\nconst port = 8080;\n", "a.js")
    assert token not in masked and "hunter22abc" not in masked and masked.endswith("\nconst port = 8080;\n")


@pytest.mark.parametrize("name, text", [
    ("a.js", "const dbUrl = enabled ?\n  session_id :\n  `\npostgres://db/app\n`;"), ("a.js", "const dbUrl = enabled ?\n  session_id : `\npostgres://db/app\n`;"),
    ("a.js", 'const label = enabled ? // a ? b :\n  stripeKeyLive : "Hello there";'), ("a.js", 'const label = enabled ?\n  db_creds :\n  "Hello there";'),
    ("a.js", 'const m = url.match(/session_id=([^&]+)/) + "Hello there";'), ("a.js", "const sessionKeyPatterns = [\n  /^sk_live abc/,\n  /[/*]x/\n];"),
    ("a.py", 'def f():\n    """설명\n    token 설명"""\n    port = 8080\n    url = "postgres://db/app"'), ("a.ts", "const text = `안내\n${token}`;\nconst port = 8080;"),
    ("a.js", 'const text = `\n안내\n`;\n/* 예시\ntoken = [\n*/\nconst conf = {\n  port: "8080",\n  host: "db.local",\n};'),
])
def test_a_condition_or_a_text_over_several_lines_is_kept(name, text):
    """여러 줄로 적은 조건식의 다른 선택지와, 비밀 낱말이 있는 줄에서 닫힌 설명 뒤의 코드는 값이 아니다."""
    assert mask_values(text, name) == text


@pytest.mark.parametrize("begin", ["const n = ", "export const n = ", "let n: string = ", "module.exports = ", "const n =\n  ", "const f = async (a, b) => ", "const n = sql", "export default ",
                                   "const n = 'a' + ", "const n = 'a' +\n  ", "const n = on ? 'a' : ", "function f() {\n  return "])
@pytest.mark.parametrize("last", ["token = [", "API_KEYS = [", "password: {"])
@pytest.mark.parametrize("after", ["const s = `a`", "app.use(`a`)", "s = `a`", "// 설명", "if (on) f(`a`)", "await f(`a`)", ""])
def test_what_follows_a_text_is_kept_without_semicolons(begin, last, after):
    """줄 끝에 `;`을 쓰지 않는 코드에서도, 비밀 이름의 예시로 끝난 백틱 문자열 뒤의 설정이 남는다."""
    rest = "\n" + after + "\nconst conf = { port: '3000', host: 'db.local' }\n"
    assert mask_values(begin + "`예시\n" + last + "`" + rest, "a.js").endswith(rest)


@pytest.mark.parametrize("stray", ["<p>Use the ` key</p>", "<p>\n  x = ` key\n</p>", "<b>\n  return ` key\n</b>", "<p>\n  const x = ` key\n</p>", "if (a) /[(`]/.test(b)"])
@pytest.mark.parametrize("text", ["%s = `.hunter22abc`", "const %s = `\nhunter22abc\n`", "const %s = [`!hunter22abc`, `hunter22abc`]", "const %s = [`\nhunter22abc\n`]"])
@pytest.mark.parametrize("key", ["API_KEYS", "stripeKeys"])
def test_a_stray_backtick_does_not_show_a_value_without_semicolons(stray, text, key):
    """짝 없는 백틱 앞이 대입처럼 보여도, 그 백틱부터 값의 앞까지를 문자열로 믿어 값을 보이지 않는다."""
    assert "hunter22abc" not in mask_values(stray + "\n" + text.replace("%s", key) + "\nconst port = 8080\n", "a.jsx")


@pytest.mark.parametrize("name, text", [("a.py", 'url = "%s"'), ("a.js", "const url = `%s`;"), ("a.yml", "url: %s"), ("a.yml", 'url: "%s"'), (".env.example", "URL=%s")])
@pytest.mark.parametrize("mark", ["&", ";"])
@pytest.mark.parametrize("first", ["hunter22abc", "hunter22abc" * 50])
def test_every_secret_option_of_an_address_is_masked(name, text, mark, first):
    """비밀값인 옵션이 여럿이고 앞의 값이 길어도 모두 가리고, 뒤의 다른 옵션은 남긴다."""
    masked = mask_values(text % mark.join(["https://host/?session_id=" + first, "signature_v2=hunter22abc", "region=seoul", "stripe_key_v2=hunter22abc", "zone=a"]), name)
    assert "hunter22abc" not in masked and "region=seoul" in masked and "zone=a" in masked


@pytest.mark.parametrize("name, line", [("a.py", 'ok = (os.getenv("TOKEN_NAME", "AUTH_TOKEN").split(",")[0]) in os.environ'),
                                        ("a.py", 'ok = os.getenv("TOKEN_NAME", "AUTH_TOKEN").rsplit(",", 1)[-1] in os.environ'),
                                        ("a.py", 'ok = (os.getenv("TOKEN_NAME", "AUTH_TOKEN").rpartition(",")[2]) in os.environ'),
                                        ("a.js", 'ok = getenv("TOKEN_NAME", "AUTH_TOKEN").split(",")[0] in process.env')])
def test_a_name_picked_from_a_split_is_kept(root, name, line):
    """구분자는 이름이 아니라서 가려질 수 있다. 이름은 읽기와 검색에 남는다."""
    (root / name).write_text(line, encoding="utf-8")
    assert '"TOKEN_NAME", "AUTH_TOKEN"' in read_file(root, name)["data"]["content"]
    assert len(search_files(root, "AUTH_TOKEN", name)["data"]["matches"]) == 1


def test_every_string_method_that_returns_the_text_keeps_the_name(root):
    """파이썬 `str`에서 글자나 그 조각을 돌려주는 메서드는 모두 이름을 남긴다. `join`의 문자열은 구분자다."""
    others = {"join", "encode", "maketrans", "count", "find", "rfind", "index", "rindex", "startswith", "endswith"}
    for method in (name for name in dir(str) if not name.startswith(("_", "is")) and name not in others):
        line = f'ok = os.getenv("TOKEN_NAME", "AUTH_TOKEN").{method}(x) in os.environ'
        (root / "a.py").write_text(line, encoding="utf-8")
        assert read_file(root, "a.py")["data"]["content"] == "1: " + line


def test_a_name_that_is_not_text_does_not_break_the_answer(root):
    try:
        (root / "줄\n바꿈.txt").write_text("x", encoding="utf-8")
    except OSError:
        pytest.skip("이런 이름을 만들 수 없는 파일 시스템")
    for result in (list_files(root), search_files(root, "x")):
        assert ("unreadable", None) in code(result)
        json.dumps(result, ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize("unit", ["-", "token_", "secret ", "`token", "://", "a"])
def test_very_long_line_is_masked_quickly(unit: str) -> None:
    line = "password=" + unit * (19_000 // len(unit))
    started = time.perf_counter()
    shown = mask_values(f"{line}\nPORT=3000", "a.yml")
    assert time.perf_counter() - started < 1
    assert shown == "<redacted>\nPORT=3000"


def test_a_database_address_with_broken_options_is_checked_quickly():
    line = 'token = "mysql://db/app' + "?a=b" * 200 + ' "'
    start = time.perf_counter()
    assert "mysql" not in mask_values(line, "a.py")
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize("unit", ["token.", "token-", "token_", 'token"a"', "--token ", '"A_B" token=', "key_a: [", 'key_a: [x.get("a"),'])
def test_many_lines_just_under_the_limit_are_masked_quickly(unit: str) -> None:
    text = "\n".join([(unit * 200)[:990] + ' "X"'] * 20)
    started = time.perf_counter()
    mask_values(text, "a.yml")
    mask_values(text, "a.py")
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize("opened", ["( ", "(  ", "str( ", "String.valueOf( ", "(\t"])
def test_nested_parentheses_in_a_short_line_are_masked_quickly(root, opened) -> None:
    line = "token = " + opened * 45 + 'x, "B_TOKEN")'             # 나열한 이름이라 남긴다
    (root / "a.py").write_text(line, encoding="utf-8")
    started = time.perf_counter()
    assert read_file(root, "a.py")["data"]["content"] == "1: " + line
    assert len(search_files(root, "x,", "a.py")["data"]["matches"]) == 1
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize("name", ["a.yml", "a.toml", "a.json"])
def test_a_long_text_cut_in_the_middle_is_masked_quickly(name) -> None:
    """읽기 상한에서 잘려 닫히지 않은 긴 문자열. 속의 `\\"`마다 줄 끝까지 다시 읽으면 글자 수의 제곱으로 느려진다."""
    text = 'stripe_key_v2: "hunter22abc"\nx: "' + '\\"a' * 6600
    started = time.perf_counter()
    assert "hunter22abc" not in mask_values(text, name)
    assert time.perf_counter() - started < 0.3


@pytest.mark.parametrize("joined", [" +\n+ 1", "+\n"])
def test_a_sum_over_several_lines_is_masked_quickly(joined) -> None:
    """백틱 앞의 계산식이 여러 줄일 때. 줄바꿈 하나를 두 가지로 읽으면 한 줄마다 두 배로 느려진다."""
    text = "const x = 1" + joined * 22 + " f(`\ntoken = [`.length);\nconst port = 8080;"
    started = time.perf_counter()
    mask_values(text, "a.js")
    assert time.perf_counter() - started < 1


def test_a_template_cut_in_the_middle_is_masked_quickly() -> None:
    """닫히지 않은 백틱 문자열. 안의 백틱마다 끝까지 다시 찾으면 글자 수의 제곱으로 느려진다."""
    for unit in ("${`a`}", "${f(`a`)} "):
        text = 'const stripeKeyV2 = "hunter22abc";\nconst q = `' + unit * (19_800 // len(unit))
        started = time.perf_counter()
        assert "hunter22abc" not in mask_values(text, "a.js")
        assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("start", ["stripe_key_list", "db_creds", "sessions"])
@pytest.mark.parametrize("name, mark", [("a.py", " = ["), ("a.yml", ": [")])
def test_a_list_as_long_as_the_read_limit_is_masked_quickly(name, mark, start) -> None:
    """파일 도구가 읽는 20,000바이트에 가까운 한 줄 목록. 항목마다 목록의 앞을 다시 읽으면 항목 수의 제곱으로 느려진다."""
    text = "\n".join(start + mark + '"item000", ' * 1800 + '"z"]' for _ in range(5))
    started = time.perf_counter()
    mask_values(text, name)
    assert time.perf_counter() - started < 1


def test_long_line_inside_a_multi_line_string_keeps_the_state() -> None:
    text = 'password = """\n' + "x" * 3000 + '\nabc\n"""\nport = 3000'
    assert mask_values(text, "a.py") == 'password = """<redacted>\n<redacted>\n<redacted>\n<redacted>"""\nport = 3000'
