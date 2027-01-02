"""배포 파일(`deploy/oci/`)이 앱이 요구하는 것과 어긋나지 않는지 본다. 실제 서버·Caddy·systemd는 쓰지 않는다."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from server_guard import api, web_auth
from server_guard.db import Database
from server_guard.db_migrate import migrate
from server_guard.web_limits import WebLimits
from test_db_migrate import ALICE, _plan_owner, _web

DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "oci"
UNIT = (DEPLOY / "cpc-web.service").read_text(encoding="utf-8")
CADDY = (DEPLOY / "Caddyfile.template").read_text(encoding="utf-8")
SECRETS = {"SERVER_GUARD_WEB_PUBLIC_URL", "SERVER_GUARD_GITHUB_CLIENT_ID", "SERVER_GUARD_GITHUB_CLIENT_SECRET", "SERVER_GUARD_ALLOWED_GITHUB_IDS"}


def _env() -> dict[str, str]:
    lines = (DEPLOY / "web.env.example").read_text(encoding="utf-8").splitlines()
    pairs = [line.split("=", 1) for line in lines if line and not line.startswith("#")]
    return {k: "".join(shlex.split(v)) for k, v in pairs}


def test_the_example_env_holds_no_values_and_turns_login_on_once_filled(tmp_path):
    env = _env()
    assert {k for k, v in env.items() if not v} == SECRETS
    assert not [k for k in env if k.startswith("AWS_")]
    filled = env | {"SERVER_GUARD_WEB_PUBLIC_URL": "https://cpc.example.com", "SERVER_GUARD_GITHUB_CLIENT_ID": "client",
                    "SERVER_GUARD_GITHUB_CLIENT_SECRET": "neutral-value", "SERVER_GUARD_ALLOWED_GITHUB_IDS": "101",
                    "SERVER_GUARD_WEB_DB": str(tmp_path / "web.db")}
    auth = web_auth.WebAuth.from_env(filled)
    assert auth.enabled
    api.check_startup(auth, env["SERVER_GUARD_WEB_BACKEND"])                      # 로그인 서버가 거부하는 모드가 아니다


def test_the_request_limits_are_valid_and_leave_room_for_an_upload():
    policy = json.loads(_env()["SERVER_GUARD_WEB_LIMITS"])
    WebLimits(policy)
    proxy = int(re.search(r"max_size (\d+)MiB", CADDY).group(1)) * 1024 * 1024
    assert proxy >= policy["upload"]["body_bytes"] > api.MAX_UPLOAD_TOTAL_BYTES


def test_the_service_runs_one_local_worker_without_an_access_log():
    command = re.search(r"^ExecStart=(.+)$", UNIT, re.M).group(1)
    assert "server_guard.api:app" in command and "--no-access-log" in command
    assert re.search(r"--host 127\.0\.0\.1 --port 8000 --workers 1\b", command)
    assert "PYTHONPATH=src" in UNIT and "/code/server_guard\n" in UNIT
    assert _env()["SERVER_GUARD_WEB_DB"].startswith("/var/lib/cpc/") and "StateDirectory=cpc\n" in UNIT


def test_a_rollback_never_writes_the_env_file():
    """옛 환경 파일을 되살리면 허용 목록에서 뺀 계정이 다시 로그인한다."""
    script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    writes = [line for line in script.splitlines() if re.search(r"\b(cp|mv|install|tee|sed -i)\b.*env_file|> *\"?\$env_file", line)]
    assert writes == []
    assert f"db={_env()['SERVER_GUARD_WEB_DB']} " in script
    assert script.index("reset-failed cpc-web", script.index("restore() {")) < script.index("systemctl start cpc-web")


def _preflight(tmp_path, *, db="/var/lib/cpc/web.db", leave="", **changes) -> subprocess.CompletedProcess[str]:
    """`install.sh`가 서비스를 멈추기 전에 돌리는 파이썬 검사를, 서비스가 받을 환경을 흉내 내 그대로 돌린다."""
    script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    code = re.search(r"-c '(import os, sys, tempfile.*?)' \"\$db\" \"https://\$domain\" \"\$\{CPC_LEAVE_RECORDS:-\}\"", script, re.S).group(1)
    env = _env() | {"SERVER_GUARD_WEB_PUBLIC_URL": "https://cpc.example.com", "SERVER_GUARD_GITHUB_CLIENT_ID": "client",
                    "SERVER_GUARD_GITHUB_CLIENT_SECRET": "neutral-value", "SERVER_GUARD_ALLOWED_GITHUB_IDS": "101",
                    "PATH": os.environ.get("PATH", ""), "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp_path),
                    "SERVER_GUARD_WEB_DB": str(db)} | changes
    return subprocess.run([sys.executable, "-c", code, str(db), "https://cpc.example.com", leave], env=env, capture_output=True,
                          text=True, timeout=60, cwd=DEPLOY.parents[1] / "code" / "server_guard")


def test_the_preflight_accepts_the_example_settings(tmp_path):
    done = _preflight(tmp_path)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("name, value", [
    ("SERVER_GUARD_WEB_DB", "/var/lib/cpc/other.db"),            # 기록이 다른 파일에 쌓인다
    ("SERVER_GUARD_WEB_PUBLIC_URL", "https://other.example.com"),
    ("SERVER_GUARD_WEB_PUBLIC_URL", "http://cpc.example.com"),
    ("SERVER_GUARD_WEB_AUTH", "off"),
    ("SERVER_GUARD_ALLOWED_GITHUB_IDS", "name"),
    ("SERVER_GUARD_WEB_BACKEND", "aws"),
    ("SERVER_GUARD_WEB_LIMITS", "x"),
    ("AWS_REGION", "x"),
])
def test_the_preflight_stops_on_what_the_service_would_really_get(tmp_path, name, value):
    done = _preflight(tmp_path, **{name: value})
    assert done.returncode != 0
    assert "neutral-value" not in done.stdout + done.stderr


# ── 공용 DB로 켤 때: 서비스를 멈추기 전에 읽기만 하고 확인한다 ──
@pytest.fixture
def switched(tmp_path):
    """웹 DB와 표만 있는 공용 DB."""
    web = _web(tmp_path, [_plan_owner(), ("history", (1, "2027-01-05T00:00:00+00:00", "analyze", "engine", "p", "plan-1", "done", "", ALICE))])
    shared = Database(f"sqlite:///{tmp_path / 'cpc.db'}")
    shared.initialize_schema()
    return web, shared, {"db": web, "SERVER_GUARD_DB": f"sqlite:///{tmp_path / 'cpc.db'}"}


def test_the_preflight_stops_while_something_is_not_moved(tmp_path, switched):
    web, shared, settings = switched
    before = web.read_bytes(), (tmp_path / "cpc.db").read_bytes()
    for leave in ("", "1"):                                                      # 계획이 남으면 넘어갈 수 없다
        done = _preflight(tmp_path, leave=leave, **settings)
        assert done.returncode != 0 and "옮기지 않은 것이 남았다" in done.stderr
    assert (web.read_bytes(), (tmp_path / "cpc.db").read_bytes()) == before       # 운영 DB 둘 다 그대로다
    migrate(shared, web)
    assert _preflight(tmp_path, **settings).returncode == 0


def test_only_records_can_be_left_behind_on_purpose(tmp_path, switched):
    web, shared, settings = switched
    migrate(shared, web)
    with closing(sqlite3.connect(web)) as source, source:
        source.execute("INSERT INTO history SELECT 2, at, kind, mode, project, plan_id, status, detail, github_id FROM history")
    assert _preflight(tmp_path, **settings).returncode != 0
    done = _preflight(tmp_path, leave="1", **settings)
    assert done.returncode == 0, done.stderr


def test_the_preflight_stops_when_the_shared_db_cannot_be_written(tmp_path, switched):
    web, shared, settings = switched
    migrate(shared, web)
    (tmp_path / "cpc.db").chmod(0o400)
    if os.access(tmp_path / "cpc.db", os.W_OK):
        pytest.skip("권한을 무시하는 계정이다")
    done = _preflight(tmp_path, **settings)
    assert done.returncode != 0 and "공용 DB에 쓰지 못했다" in done.stderr


@pytest.mark.parametrize("table", ["users", "sessions"])
def test_the_preflight_stops_when_a_login_row_cannot_be_written(tmp_path, switched, table):
    web, shared, settings = switched
    migrate(shared, web)
    with closing(sqlite3.connect(tmp_path / "cpc.db")) as source, source:
        source.execute(f"CREATE TRIGGER refused BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'refused'); END")
    before = (tmp_path / "cpc.db").read_bytes()
    done = _preflight(tmp_path, **settings)
    assert done.returncode != 0 and "공용 DB에 쓰지 못했다" in done.stderr
    assert (tmp_path / "cpc.db").read_bytes() == before


def test_the_preflight_stops_when_a_session_cannot_be_marked_as_used(tmp_path, switched):
    web, shared, settings = switched
    migrate(shared, web)
    with closing(sqlite3.connect(tmp_path / "cpc.db")) as source, source:
        source.execute("CREATE TRIGGER refused BEFORE UPDATE OF last_seen_at ON sessions BEGIN SELECT RAISE(ABORT, 'refused'); END")
    done = _preflight(tmp_path, **settings)
    assert done.returncode != 0 and "공용 DB에 쓰지 못했다" in done.stderr


def test_the_preflight_stops_on_a_broker_file_the_server_cannot_read(tmp_path, switched):
    web, shared, settings = switched
    migrate(shared, web)
    done = _preflight(tmp_path, SERVER_GUARD_BROKER_IDENTITY=str(tmp_path / "missing.json"), **settings)
    assert done.returncode != 0 and "SERVER_GUARD_BROKER_IDENTITY" in done.stderr
    assert _preflight(tmp_path, SERVER_GUARD_BROKER_IDENTITY="", **settings).returncode == 0


def test_the_preflight_cannot_read_home_just_like_the_service():
    """서비스만 `/home`이 막혀 있으면, 거기 둔 설정 파일은 확인을 통과한 뒤 서비스를 멈추고 나서야 실패한다."""
    script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    assert "ProtectHome=yes" in (DEPLOY / "cpc-web.service").read_text(encoding="utf-8")
    assert "-p ProtectHome=yes" in script[script.index("systemd-run --quiet"):script.index("import os, sys, tempfile")]


def test_the_preflight_loads_the_app_without_the_shared_db(tmp_path, switched):
    """앱을 불러오는 것만으로 공용 DB를 고치는 코드가 있다(끝난 과정의 가입 시도 지우기). 확인 단계에서는 주소를 주지 않는다."""
    script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    assert script.index('os.environ.pop("SERVER_GUARD_DB"') < script.index("from server_guard import api")
    web, shared, settings = switched
    migrate(shared, web)
    with shared.transaction() as tx:
        tx.insert("institutions", institution_id="org")
        tx.insert("courses", course_id="ended", institution_id="org", starts_on="2026-01-01", ends_on="2026-01-31")
        tx.insert("course_join_attempts", course_join_attempt_id="attempt", course_id="ended", github_id=7, login="someone", failed_count=1)
    before = (tmp_path / "cpc.db").read_bytes()
    assert _preflight(tmp_path, **settings).returncode == 0
    assert (tmp_path / "cpc.db").read_bytes() == before


@pytest.mark.parametrize("url", ["sqlite:///{tmp}/no-tables.db", "mysql://cpc:neutral-value@127.0.0.1:1/cpc?ssl=disabled", "mysql://cpc:neutral-value@db/cpc"])
def test_a_shared_db_that_cannot_be_used_stops_the_preflight(tmp_path, url):
    done = _preflight(tmp_path, db=_web(tmp_path, []), SERVER_GUARD_DB=url.format(tmp=tmp_path))
    assert done.returncode != 0
    assert "neutral-value" not in done.stdout + done.stderr


DB_SHIMS = {
    "id": "echo 0", "flock": '[ ! -e "$T/locked" ]', "systemctl": 'cat "$T/state"', "systemd-run": 'printf "%s\\n" "$@" > "$T/ran"; exit "$(cat "$T/code")"'}


@pytest.fixture
def db_sh(tmp_path):
    bash = shutil.which("bash")
    if bash is None or os.name == "nt":
        pytest.skip("bash가 없다")
    root, state, shims = tmp_path / "root", tmp_path / "state", tmp_path / "bin"
    for folder in (root / "var/lib/cpc", root / "run", state, shims):
        folder.mkdir(parents=True)
    (root / "var/lib/cpc/web.db").touch()
    for name, body in DB_SHIMS.items():
        (shims / name).write_text(f"#!{bash}\n{body}\n")
        (shims / name).chmod(0o755)
    script = re.sub(r"/(?:opt/cpc|etc/cpc|var/lib|run/)", lambda m: f"{root}{m.group(0)}", (DEPLOY / "db.sh").read_text(encoding="utf-8"))

    def run(*args, service="inactive", code=0, locked=False):
        (state / "ran").unlink(missing_ok=True)
        (state / "state").write_text(service)
        (state / "code").write_text(str(code))
        (state / "locked").unlink(missing_ok=True)
        if locked:
            (state / "locked").touch()
        done = subprocess.run([bash, "-c", script, "db.sh", *args], capture_output=True, text=True, timeout=30,
                              env={"PATH": f"{shims}:{os.environ['PATH']}", "T": str(state)})
        ran = (state / "ran").read_text().splitlines() if (state / "ran").exists() else None
        return done.returncode, ran
    return run


@pytest.mark.parametrize("what, flags", [("move", []), ("check", ["--check"]), ("compare", ["--compare"]), ("add-plans", ["--add-plans"]),
                                         ("add-records", ["--add-records"])])
def test_the_db_script_runs_the_move_command_as_the_service(db_sh, tmp_path, what, flags):
    code, ran = db_sh(what)
    web = str(tmp_path / "root/var/lib/cpc/web.db")
    assert code == 0 and ran[ran.index("-m"):] == ["-m", "server_guard.db_migrate", "--web", web, *flags]
    assert "User=cpc" in ran and f"EnvironmentFile={tmp_path / 'root/etc/cpc/web.env'}" in ran
    assert db_sh(what, code=1)[0] == 1                                            # 명령의 실패를 그대로 알린다
    assert db_sh(what, locked=True) == (1, None)                                  # 설치와 겹치지 않는다


def test_the_db_script_changes_nothing_while_the_service_runs(db_sh):
    for what in ("move", "compare", "add-plans", "add-records"):
        for state in ("active", "activating", "deactivating", ""):                # 상태를 모르면 떠 있다고 본다
            assert db_sh(what, service=state) == (1, None)
    assert db_sh("check", service="active")[0] == 0
    for wrong in ((), ("drop",), ("move", "check")):
        assert db_sh(*wrong) == (1, None)


def test_both_proxy_loggers_drop_queries_and_headers():
    """로그인 콜백의 code·state는 주소에, 로그인 시작의 state는 응답 머리글에 있다."""
    snippet = re.search(r"\(private_log\) \{.*?\n\}", CADDY, re.S).group(0)
    pattern = re.search(r'request>uri regexp "(.+)" ""', snippet).group(1)
    assert re.sub(pattern, "", "/api/auth/callback?code=a&state=b?c") == "/api/auth/callback"
    assert "request>headers delete" in snippet and "resp_headers delete" in snippet
    loggers = re.findall(r"^\tlog(?: default)? \{.*?^\t\}", CADDY, re.S | re.M)
    assert len(loggers) == 2 and all("import private_log" in block for block in loggers)


def test_the_proxy_keeps_the_host_and_sends_only_api_paths_to_the_app():
    assert re.search(r"handle /api/\* \{\s+reverse_proxy 127\.0\.0\.1:8000\s+\}", CADDY)
    assert "header_up" not in CADDY                                               # Caddy는 원래 Host를 그대로 넘긴다. 바꾸면 앱이 403을 낸다


@pytest.mark.parametrize("name", ["package.sh", "install.sh", "check.sh", "db.sh"])
def test_the_scripts_parse(name):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash가 없다")
    done = subprocess.run([bash, "-n", str(DEPLOY / name)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
