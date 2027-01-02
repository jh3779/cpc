"""웹 서버의 봇 창구 설정과, 로그인을 켠 서버에 붙였을 때의 동작. 임시 SQLite만 쓴다."""
from __future__ import annotations

import hashlib
import json
import os
import re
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


def _server_env(tmp_path, url):
    """로그인과 봇 창구를 켠 웹 서버의 설정."""
    return {**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent / "src"),
            "SERVER_GUARD_WEB_BACKEND": "engine", "SERVER_GUARD_WEB_AUTH": "github",
            "SERVER_GUARD_WEB_PUBLIC_URL": "https://cpc.example.com", "SERVER_GUARD_GITHUB_CLIENT_ID": "Iv1.testclient",
            "SERVER_GUARD_GITHUB_CLIENT_SECRET": "not-a-real-secret", "SERVER_GUARD_ALLOWED_GITHUB_IDS": "1",
            "SERVER_GUARD_WEB_DB": str(tmp_path / "web.db"), bot.ENV_DB: url, bot.ENV_HASHES: HASH}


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
    env = _server_env(tmp_path, url)
    done = subprocess.run([sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert json.loads(done.stdout.strip().splitlines()[-1]) == [200, 401, 401, 401, 401, 403]
    with Database(url).transaction() as tx:
        assert [row["bot_id"] for row in tx.all("SELECT bot_id FROM bot_heartbeat")] == [bot.WORKER_ID]


# 설치 문서의 옛 자격 확인 명령을 그대로 실행해, 요청이 실제 웹 앱의 자격 검사까지 가는지 본다
_DOC_CHECK = """
import http.client, sys
from fastapi.testclient import TestClient
from server_guard import api

class Connection:
    def __init__(self, netloc, timeout=None):
        self.client = TestClient(api.app, base_url="https://" + netloc)

    def request(self, method, path, body=None, headers=None):
        self.status = self.client.request(method, path, content=body, headers=headers).status_code

    def getresponse(self):
        return self

http.client.HTTPSConnection = Connection
exec(compile(sys.argv[1], "bot.md", "exec"))
"""


@pytest.mark.parametrize("token,status", [(TOKEN, "200"), ("a-revoked-credential", "401")])
def test_the_old_credential_check_in_the_install_doc_reaches_the_credential_check(tmp_path, token, status):
    doc = (Path(__file__).parents[3] / "deploy" / "oci" / "bot.md").read_text(encoding="utf-8")
    script, = [code for code in re.findall(r"<<'PY'\n(.*?)\nPY\n", doc, re.S) if "bot.env.old" in code]
    old = tmp_path / "bot.env.old"
    old.write_text(f"# 옛 설정\nCPC_BOT_API_TOKEN={token}\nCPC_BOT_SERVICE_URL=https://cpc.example.com/api\n", encoding="utf-8")
    url = f"sqlite:///{tmp_path / 'cpc.db'}"
    Database(url).initialize_schema()
    done = subprocess.run([sys.executable, "-c", _DOC_CHECK, script.replace('"/root/bot.env.old"', repr(str(old)))],
                          env=_server_env(tmp_path, url), capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == status
