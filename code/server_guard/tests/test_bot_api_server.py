"""웹 서버의 봇 창구 설정과, 로그인을 켠 서버에 붙였을 때의 동작. 임시 SQLite만 쓴다."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from server_guard import bot_api_server as bot  # noqa: E402
from server_guard.db import Database  # noqa: E402

TOKEN = "bot-credential-for-test"
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()


def test_nothing_is_attached_without_the_hash():
    assert bot.from_env({}) is None


@pytest.mark.parametrize("env", [
    {bot.ENV_HASHES: TOKEN, bot.ENV_DB: "sqlite:///x.db"},             # 원래 값을 적음
    {bot.ENV_HASHES: f"{HASH},{HASH},{HASH}", bot.ENV_DB: "sqlite:///x.db"},
    {bot.ENV_HASHES: HASH},                                            # DB 없음
])
def test_a_wrong_setting_stops_the_server(env):
    with pytest.raises(ValueError):
        bot.from_env(env)


# api는 불러올 때 설정을 읽으므로 새 프로세스에서 확인한다
_PROBE = """
import json, os
from fastapi.testclient import TestClient
from server_guard import api
base = os.environ["SERVER_GUARD_WEB_PUBLIC_URL"]
client = TestClient(api.app, base_url=base)
def post(path, token, origin=base):
    headers = {"Origin": origin}
    if token:
        headers["Authorization"] = "Bearer " + token
    return client.post(path, json={}, headers=headers).status_code
print(json.dumps([post("/api/bot/heartbeat", %r), post("/api/bot/heartbeat", "wrong"), post("/api/bot/heartbeat", None),
                  post("/api/bot/presses", %r), post("/api/bot/deliveries", %r),
                  post("/api/bot/heartbeat", %r, "https://other.example.com")]))
""" % (TOKEN, TOKEN, TOKEN, TOKEN)


def test_only_the_heartbeat_opens_to_the_bot_on_a_server_with_login(tmp_path):
    url = f"sqlite:///{tmp_path / 'cpc.db'}"
    Database(url).initialize_schema()
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
           "SERVER_GUARD_WEB_BACKEND": "engine", "SERVER_GUARD_WEB_AUTH": "github",
           "SERVER_GUARD_WEB_PUBLIC_URL": "https://cpc.example.com", "SERVER_GUARD_GITHUB_CLIENT_ID": "Iv1.testclient",
           "SERVER_GUARD_GITHUB_CLIENT_SECRET": "not-a-real-secret", "SERVER_GUARD_ALLOWED_GITHUB_IDS": "1",
           "SERVER_GUARD_WEB_DB": str(tmp_path / "web.db"), bot.ENV_DB: url, bot.ENV_HASHES: HASH}
    done = subprocess.run([sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.strip().splitlines()[-1]) == [200, 401, 401, 401, 401, 403]
    with Database(url).transaction() as tx:
        assert [row["bot_id"] for row in tx.all("SELECT bot_id FROM bot_heartbeat")] == [bot.WORKER_ID]
