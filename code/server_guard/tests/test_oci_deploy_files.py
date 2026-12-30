"""배포 파일(`deploy/oci/`)이 앱이 요구하는 것과 어긋나지 않는지 본다. 실제 서버·Caddy·systemd는 쓰지 않는다."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from server_guard import api, web_auth
from server_guard.web_limits import WebLimits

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
    assert script.index("reset-failed cpc-web", script.index("rollback() {")) < script.index("systemctl start cpc-web || true")


def _preflight(tmp_path, **changes) -> subprocess.CompletedProcess[str]:
    """`install.sh`가 서비스를 멈추기 전에 돌리는 파이썬 검사를, 서비스가 받을 환경을 흉내 내 그대로 돌린다."""
    script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    code = re.search(r"-c '(import os, sys, tempfile.*?)' \"\$db\" \"https://\$domain\"", script, re.S).group(1)
    env = _env() | {"SERVER_GUARD_WEB_PUBLIC_URL": "https://cpc.example.com", "SERVER_GUARD_GITHUB_CLIENT_ID": "client",
                    "SERVER_GUARD_GITHUB_CLIENT_SECRET": "neutral-value", "SERVER_GUARD_ALLOWED_GITHUB_IDS": "101",
                    "PATH": os.environ.get("PATH", ""), "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp_path)} | changes
    return subprocess.run([sys.executable, "-c", code, "/var/lib/cpc/web.db", "https://cpc.example.com"], env=env, capture_output=True,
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


@pytest.mark.parametrize("name", ["package.sh", "install.sh", "check.sh"])
def test_the_scripts_parse(name):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash가 없다")
    done = subprocess.run([bash, "-n", str(DEPLOY / name)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
