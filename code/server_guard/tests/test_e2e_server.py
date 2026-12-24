"""실제 서버 프로세스(uvicorn)를 띄우고 HTTP로 확인하는 종단 시험. 대역은 `e2e_server.py` 머리글의 셋뿐이고, 실제 AWS·GitHub·모델은 부르지 않는다.

각 시험은 HTTP 상태와 함께 저장소의 행·감사 기록·대역 호출 횟수를 본다. 선점 저장소는 `SERVER_GUARD_TEST_MYSQL_URL`(전용 시험 MySQL)이 있으면
MySQL로도 돈다."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytest.importorskip("boto3")
import httpx  # noqa: E402

from server_guard import org_access, shared_claims as sc  # noqa: E402
from server_guard.web_auth import SESSION_COOKIE  # noqa: E402

HERE = Path(__file__).resolve().parent
MYSQL = os.environ.get("SERVER_GUARD_TEST_MYSQL_URL", "")
ORG, OTHER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
ALICE, BOB = 101, 202
LIMITS = {name: {"requests": 100, "seconds": 60, "concurrent": 8, "body_bytes": 1_000_000} for name in ("login", "upload", "github", "approval")}


def mysql_admin(parts, seconds=90):
    """방금 띄운 컨테이너의 MySQL은 잠시 접속을 받지 않는다 — 접속 실패만 정해진 시간 동안 다시 시도한다."""
    import pymysql

    deadline = time.monotonic() + seconds
    while True:
        try:
            return pymysql.connect(host=parts.hostname, port=parts.port or 3306, user=parts.username, password=parts.password or "", autocommit=True)
        except pymysql.err.OperationalError as exc:
            if exc.args[0] not in (2003, 2013) or time.monotonic() >= deadline:     # 접속 거부·응답 전 끊김만
                raise
            time.sleep(1)


def free_port():
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """설정 하나로 띄우는 서버 프로세스. 사용자 환경의 `SERVER_GUARD_*`·키는 물려주지 않는다."""

    START_SECONDS = 30

    def __init__(self, box: Path, settings: dict[str, str], port: int | None = None):
        box.mkdir(parents=True, exist_ok=True)
        self.box, self.port = box, port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.env = {"PATH": os.environ.get("PATH", ""), "HOME": str(box), "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "E2E_DIR": str(box),
                    # 대역이 빠져도 바깥으로 나가지 못하게 — 닫힌 포트를 프록시로 둔다
                    "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": "127.0.0.1,localhost",
                    "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull, "AWS_EC2_METADATA_DISABLED": "true",
                    **{k: v.replace("{url}", self.url) for k, v in settings.items()}}
        self.process = None
        self.start()

    def start(self):
        log = open(self.box / "server.log", "ab")
        self.process = subprocess.Popen([sys.executable, str(HERE / "e2e_server.py"), str(self.port)], env=self.env, stdout=log, stderr=log)
        log.close()
        deadline = time.monotonic() + self.START_SECONDS
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                break
            try:
                if httpx.get(self.url + "/api/health", timeout=1, trust_env=False).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.1)
        self.stop()                                  # 만들다 실패한 객체는 정리 목록에 없으므로 여기서 끝낸다
        raise AssertionError("서버가 뜨지 않았다:\n" + (self.box / "server.log").read_text()[-3000:])

    def kill(self):
        """죽은 프로세스를 흉내 낸다 — 정리 코드가 돌지 않는다. 이 시험이 띄운 프로세스만 끝낸다."""
        self.process.kill()
        self.process.wait(10)

    def stop(self):
        if self.process.poll() is None:
            self.kill()

    def client(self) -> httpx.Client:
        # 로그인을 끈 서버는 개발 화면(Vite) 출처만, 켠 서버는 공개 주소 출처를 받는다
        origin = self.url if "SERVER_GUARD_WEB_AUTH" in self.env else "http://localhost:5173"
        return httpx.Client(base_url=self.url, headers={"Origin": origin}, timeout=30, trust_env=False)

    def lines(self, name):
        path = self.box / name
        return path.read_text().splitlines() if path.exists() else []


@pytest.fixture
def servers():
    started = []

    def start(box, settings, port=None):
        started.append(Server(box, settings, port))
        return started[-1]

    yield start
    for server in started:
        server.stop()


def wait_until(done, what, seconds=20):
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


def in_thread(work):
    box = {}

    def run():
        try:
            box["value"] = work()
        except Exception as exc:                      # 서버를 죽이는 시험에서는 연결이 끊긴다
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


# ── 로그인 서버 ──
def login_settings(tmp_path, **extra):
    """로그인·기관 조회·작업자 공용 회수/한도를 모두 켠 engine 서버."""
    return {"SERVER_GUARD_WEB_BACKEND": "engine", "SERVER_GUARD_WEB_AUTH": "github", "SERVER_GUARD_GITHUB_CLIENT_ID": "e2e-client",
            "SERVER_GUARD_GITHUB_CLIENT_SECRET": "e2e-neutral-value", "SERVER_GUARD_ALLOWED_GITHUB_IDS": f"{ALICE},{BOB}",
            "SERVER_GUARD_WEB_PUBLIC_URL": "{url}", "SERVER_GUARD_WEB_DB": str(tmp_path / "web.db"),
            "SERVER_GUARD_ORG_DB": str(tmp_path / "org.db"), "SERVER_GUARD_ORG_EXTERNAL_ID": "external-id-for-tests",
            "SERVER_GUARD_SESSION_GUARD_DB": str(tmp_path / "guard.db"), "SERVER_GUARD_WEB_LIMITS": json.dumps(LIMITS), **extra}


def operator(tmp_path, *args):
    """운영자 명령(서버 밖의 별도 프로세스)."""
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "HOME": str(tmp_path),
           **{k: v.replace("{url}", "http://127.0.0.1:1") for k, v in login_settings(tmp_path).items()}}
    done = subprocess.run([sys.executable, "-m", *args], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.fixture
def organizations(tmp_path):
    """Alice는 ORG, Bob은 OTHER 소속. 계획 `plan-a`는 ORG의 것."""
    operator(tmp_path, "server_guard.org_access", "init")
    for org, account, member in ((ORG, "111122223333", ALICE), (OTHER, "444455556666", BOB)):
        operator(tmp_path, "server_guard.org_access", "connect", "--org", org, "--account", account, "--tag-prefix", "cpc-",
                 "--template", "org-setup-v02", "--region", "ap-northeast-2")
        operator(tmp_path, "server_guard.org_access", "add-member", "--org", org, "--member", str(member))
    operator(tmp_path, "server_guard.org_access", "add-plan", "--org", ORG, "--plan", "plan-a")
    return tmp_path


def login(server, uid=ALICE):
    client = server.client()
    started = client.get("/api/auth/login")
    assert started.status_code == 302, started.text
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    done = client.get("/api/auth/callback", params={"code": f"e2e-{uid}", "state": state})
    assert done.status_code == 302 and client.cookies.get(SESSION_COOKIE), done.text
    return client


def rows(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def test_a_server_that_does_not_come_up_is_not_left_running(tmp_path, monkeypatch):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "hang-start").touch()
    started, real = [], subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    monkeypatch.setattr(Server, "START_SECONDS", 2)
    try:
        with pytest.raises(AssertionError, match="서버가 뜨지 않았다"):
            Server(tmp_path / "s", {"SERVER_GUARD_WEB_BACKEND": "engine"})
        assert len(started) == 1 and started[0].poll() is not None
    finally:
        for process in started:                                    # 이 시험이 띄운 프로세스만 정리한다
            if process.poll() is None:
                process.kill()
                process.wait(10)


def test_a_member_reads_their_plan_and_nobody_elses(servers, organizations, tmp_path):
    server = servers(tmp_path / "s", login_settings(tmp_path))
    alice, bob = login(server, ALICE), login(server, BOB)
    answer = alice.get("/api/org/plans/plan-a")
    assert answer.status_code == 200 and answer.json()["orgId"] == ORG and answer.json()["rows"]
    assert "no-store" in answer.headers["cache-control"]
    assert bob.get("/api/org/plans/plan-a").status_code == 404
    assert server.client().get("/api/org/plans/plan-a").status_code == 401
    assert rows(tmp_path / "web.db", "SELECT count(*) FROM sessions") == [(2,)]


def test_a_membership_revoked_while_the_server_is_reading_returns_nothing(servers, organizations, tmp_path):
    server = servers(tmp_path / "s", login_settings(tmp_path))
    alice = login(server)
    (server.box / "slow-page").touch()
    thread, box = in_thread(lambda: alice.get("/api/org/plans/plan-a"))
    wait_until(lambda: server.lines("page.log"), "조회가 시작되지 않았다")
    operator(tmp_path, "server_guard.org_access", "revoke-member", "--org", ORG, "--member", str(ALICE))
    (server.box / "slow-page").unlink()
    thread.join(20)
    assert box["value"].status_code == 403, box
    assert "rows" not in box["value"].json()
    assert alice.get("/api/org/plans/plan-a").status_code in (403, 404)


def test_an_expired_session_has_to_sign_in_again(servers, organizations, tmp_path):
    server = servers(tmp_path / "s", login_settings(tmp_path, SERVER_GUARD_SESSION_MAX_SECONDS="2"))
    alice = login(server)
    assert alice.get("/api/org/plans/plan-a").status_code == 200
    time.sleep(2.5)
    assert alice.get("/api/org/plans/plan-a").status_code == 401
    assert alice.get("/api/auth/me").json()["user"] is None                  # 화면에 로그인 버튼이 남는다
    assert login(server).get("/api/org/plans/plan-a").status_code == 200


def test_a_session_revoked_by_the_operator_is_refused_by_every_worker(servers, organizations, tmp_path):
    first = servers(tmp_path / "a", login_settings(tmp_path))
    second = servers(tmp_path / "b", login_settings(tmp_path, SERVER_GUARD_WEB_PUBLIC_URL=first.url), None)
    alice = login(first)
    on_second = httpx.Client(base_url=second.url, cookies=alice.cookies, headers={"Origin": first.url}, timeout=30, trust_env=False)
    assert on_second.get("/api/org/plans/plan-a").status_code == 200
    operator(tmp_path, "server_guard.web_session_guard", "revoke", "--member", str(ALICE))
    assert alice.get("/api/org/plans/plan-a").status_code == 401
    assert on_second.get("/api/org/plans/plan-a").status_code == 401
    assert rows(tmp_path / "web.db", "SELECT count(*) FROM sessions") == [(0,)]


def test_the_concurrency_limit_is_shared_between_two_worker_processes(servers, organizations, tmp_path):
    limits = {**LIMITS, "upload": {**LIMITS["upload"], "concurrent": 1}}
    settings = login_settings(tmp_path, SERVER_GUARD_WEB_LIMITS=json.dumps(limits))
    first = servers(tmp_path / "a", settings)
    second = servers(tmp_path / "b", {**settings, "SERVER_GUARD_WEB_PUBLIC_URL": first.url})
    alice = login(first)
    cookie = f"{SESSION_COOKIE}={alice.cookies.get(SESSION_COOKIE)}"
    head = (f"POST /api/analyze/upload HTTP/1.1\r\nHost: 127.0.0.1:{first.port}\r\nOrigin: {first.url}\r\nCookie: {cookie}\r\n"
            "Content-Type: multipart/form-data; boundary=x\r\nContent-Length: 1000\r\n\r\n--x\r\n")
    with closing(socket.create_connection(("127.0.0.1", first.port), timeout=10)) as slow:
        slow.sendall(head.encode())                     # 본문을 다 보내지 않아 첫 작업 프로세스가 한 칸을 잡고 있다
        wait_until(lambda: rows(tmp_path / "guard.db", "SELECT count(*) FROM web_slots WHERE category='upload' AND active=1") == [(1,)],
                   "첫 요청이 칸을 잡지 않았다")
        refused = httpx.post(second.url + "/api/analyze/upload", files=[("files", ("a.py", b"x=1\n", "text/plain"))],
                             headers={"Origin": first.url, "Cookie": cookie}, timeout=30, trust_env=False)
        assert refused.status_code == 429, refused.text
    wait_until(lambda: rows(tmp_path / "guard.db", "SELECT count(*) FROM web_slots WHERE category='upload' AND active=1") == [(0,)],
               "끊긴 요청의 칸이 풀리지 않았다")


# ── 모델 사용량: 재시작해도 두 번 보내지 않는다 ──
def language_settings(tmp_path):
    folder = tmp_path / "budget"
    folder.mkdir(exist_ok=True)
    (folder / "config.json").write_text(json.dumps({"limits": {"total": 5, "org": 3, "user": 2}, "members": {str(ALICE): "org-a"}}))
    return login_settings(tmp_path, **{
        "SERVER_GUARD_NATURAL_LANGUAGE_ENABLED": "1", "SERVER_GUARD_NATURAL_LANGUAGE_MODEL": "e2e-model",
        "SERVER_GUARD_NATURAL_LANGUAGE_LEDGER": str(tmp_path / "service-ledger.json"),
        "SERVER_GUARD_NATURAL_LANGUAGE_MAX_INPUT_TOKENS": "1000", "SERVER_GUARD_NATURAL_LANGUAGE_MAX_OUTPUT_TOKENS": "100",
        "SERVER_GUARD_NATURAL_LANGUAGE_INPUT_USD_PER_MILLION": "0.50", "SERVER_GUARD_NATURAL_LANGUAGE_OUTPUT_USD_PER_MILLION": "5.00",
        "SERVER_GUARD_NATURAL_LANGUAGE_PRICING_VERSION": "e2e-v1", "OPENAI_API_KEY": "e2e-neutral-value",
        "SERVER_GUARD_SCOPED_BUDGET_DIR": str(folder)})


def reservations(path):
    return [e for day in json.loads(path.read_text()).values() for e in day.values()] if path.exists() else []


def test_a_restart_in_the_middle_of_a_model_call_does_not_send_or_charge_it_again(servers, organizations, tmp_path):
    server = servers(tmp_path / "s", language_settings(tmp_path))
    alice = login(server)
    (server.box / "hang-provider").touch()
    ask = {"json": {"text": "프로젝트 올려 줘"}, "headers": {"Idempotency-Key": "request-0001"}}
    thread, _ = in_thread(lambda: alice.post("/api/agent/interpret", **ask))
    wait_until(lambda: "generate" in server.lines("provider.log"), "모델 호출이 시작되지 않았다")
    server.kill()
    thread.join(20)
    (server.box / "hang-provider").unlink()
    server.start()
    again = login(server).post("/api/agent/interpret", **ask)
    assert again.status_code == 200 and again.json()["intent"] == "unclear", again.text
    assert server.lines("provider.log") == ["count", "generate"]                 # 다시 보내지 않았다
    for scope in ("total", "org-org-a", f"user-{ALICE}"):
        assert len(reservations(tmp_path / "budget" / f"ledger-{scope}.json")) == 1
    assert len(reservations(tmp_path / "service-ledger.json")) == 1


def test_one_model_call_is_recorded_once_in_every_scope(servers, organizations, tmp_path):
    server = servers(tmp_path / "s", language_settings(tmp_path))
    answer = login(server).post("/api/agent/interpret", json={"text": "프로젝트 올려 줘"}, headers={"Idempotency-Key": "request-0002"})
    assert answer.status_code == 200 and answer.json()["intent"] == "start_deploy", answer.text
    assert server.lines("provider.log") == ["count", "generate"]
    for scope in ("total", "org-org-a", f"user-{ALICE}"):
        (entry,) = reservations(tmp_path / "budget" / f"ledger-{scope}.json")
        assert entry["usage"]["output_tokens"] == 30


# ── 정리 실행(로그인 없는 로컬 서버: 승인·삭제 경로) ──
@pytest.fixture(params=["sqlite", "mysql"])
def claims(request, tmp_path):
    """공용 선점 저장소를 시험마다 새로 만든다. 선점 행 조회·표 제거 도우미를 함께 준다."""
    head = tmp_path / "head.json"
    head.write_text(json.dumps({"generation": 1, "tail": 0}))
    admin = None
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'claims.db'}"
    elif not MYSQL:
        pytest.skip("SERVER_GUARD_TEST_MYSQL_URL이 없다")
    else:
        parts, name = urlsplit(MYSQL), "e2e_" + uuid.uuid4().hex
        admin = mysql_admin(parts)
        with admin.cursor() as cur:
            cur.execute(f"CREATE DATABASE {name}")
        url = f"mysql://{parts.netloc}/{name}?ssl=disabled"
    settings = {sc.ENV_DB: url, sc.ENV_SCOPE: "e2e", sc.ENV_HEAD: str(head), sc.ENV_TIMEOUT: "5"}
    store = sc.from_env(settings)
    store.initialize_schema()
    assert store.cutover(1, [], verified_tail=0, identities_restored=True, notifications_restored=True) == "ready"

    def query(sql):
        if admin is None:
            with closing(sqlite3.connect(tmp_path / "claims.db")) as db:
                found = db.execute(sql).fetchall()
                db.commit()
                return found
        with admin.cursor() as cur:
            cur.execute(f"USE {name}")
            cur.execute(sql)
            return list(cur.fetchall())

    yield settings, query
    if admin is not None:
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {name}")                  # 이 시험이 만든 임시 DB만
        admin.close()


def cleanup_settings(tmp_path, claim_settings=None, *, state="state"):
    return {"SERVER_GUARD_WEB_BACKEND": "engine", "SERVER_GUARD_WEB_STATE_DIR": str(tmp_path / state),
            "SERVER_GUARD_WEB_RESTORE_CHECK": "content", **(claim_settings or {})}


class Screen:
    """화면이 하는 순서 그대로: 서버 확인 → 추가 자원 「보존」 → 백업 → 승인."""

    def __init__(self, server, plan="p"):
        self.server, self.plan, self.client = server, plan, server.client()

    def identity(self):
        found = self.client.get("/api/backend").json()
        return {"expected_mode": found["mode"], "server_instance": found["instance"]}

    def backup(self):
        listed = self.client.get(f"/api/cleanup/{self.plan}/extra")
        assert listed.status_code == 200, listed.text
        for item in listed.json()["items"]:
            if item["decision"] is None:
                kept = self.client.post(f"/api/cleanup/{self.plan}/extra", json={"resourceId": item["resourceId"], "kind": item["kind"],
                                                                                 "choice": "keep", "digest": item["digest"], **self.identity()})
                assert kept.status_code == 200, kept.text
        return self.client.post(f"/api/cleanup/{self.plan}/backup", json=self.identity())

    def approve(self):
        return self.client.post(f"/api/cleanup/{self.plan}/approval", json={"action": "approve", "checked": True, **self.identity()})

    def events(self, name="DeleteVolume"):
        return [rid for event, rid in self.client.get("/_e2e/events", params={"plan": self.plan}).json() if event == name]

    def audit(self):
        return [json.loads(line) for f in self.server_state().glob("audit-*.jsonl") for line in f.read_text().splitlines()]

    def server_state(self):
        return Path(self.server.env["SERVER_GUARD_WEB_STATE_DIR"])


def ready(server, plan="p"):
    screen = Screen(server, plan)
    made = screen.backup()
    assert made.status_code == 200 and made.json()["backupState"] == "done", made.text
    return screen


def gate_codes(screen, resource="vol-0002"):
    """그 자원에 대해 게이트가 남긴 판정 사유."""
    return [e["code"] for e in screen.audit() if e["event"] == "gate_decision" and e["resource_id"] == resource]


def test_an_approved_delete_runs_once_and_is_recorded(servers, claims, tmp_path):
    settings, query = claims
    screen = ready(servers(tmp_path / "s", cleanup_settings(tmp_path, settings)))
    assert screen.approve().status_code == 200
    assert screen.events() == ["vol-0002"]
    assert query("SELECT count(*) FROM guard_claim")[0][0] >= 1
    assert query("SELECT count(*) FROM guard_inflight")[0][0] == 0
    assert any(e["event"] == "executed" and e["resource_id"] == "vol-0002" for e in screen.audit())
    assert screen.approve().status_code == 409                              # 같은 승인을 다시 보내도 다시 실행하지 않는다
    assert screen.events() == ["vol-0002"]


def test_two_servers_approving_the_same_resource_delete_it_at_most_once(servers, claims, tmp_path):
    settings, query = claims
    first = ready(servers(tmp_path / "a", cleanup_settings(tmp_path, settings, state="state-a")))
    second = ready(servers(tmp_path / "b", cleanup_settings(tmp_path, settings, state="state-b")))
    boxes = [first.server.box, second.server.box]
    for box in boxes:
        (box / "hold-claim").touch()
    runs = [in_thread(first.approve), in_thread(second.approve)]
    # 두 서버가 모두 앞의 검사를 마치고 선점 직전에 이른 뒤에야 풀어 준다 — 차례로 실행돼 통과하는 일이 없다
    wait_until(lambda: first.server.lines("claim.log") and second.server.lines("claim.log"), "두 서버가 선점 지점에 함께 이르지 않았다")
    assert first.server.lines("claim.log") == second.server.lines("claim.log")          # 같은 자원
    for box in boxes:
        (box / "hold-claim").unlink()
    for thread, _ in runs:
        thread.join(30)
    assert [box["value"].status_code for _, box in runs] == [200, 200], runs
    assert sorted(first.events() + second.events()) == ["vol-0002"]
    assert query("SELECT count(*) FROM guard_inflight")[0][0] == 0


def test_after_a_restart_the_claim_and_the_audit_remain_and_nothing_is_deleted_again(servers, claims, tmp_path):
    settings, _ = claims
    server = servers(tmp_path / "s", cleanup_settings(tmp_path, settings))
    screen = ready(server)
    assert screen.approve().status_code == 200 and screen.events() == ["vol-0002"]
    before = len(screen.audit())
    server.kill()
    server.start()
    again = ready(server)                                                  # 모의 세계는 처음 상태라 같은 자원이 다시 후보다
    assert again.approve().status_code == 200
    assert again.events() == []                                            # 선점이 남아 있어 다시 지우지 않는다
    assert len(again.audit()) > before


@pytest.mark.parametrize("change, reason", [("keep-tag", "kept_by_owner"), ("expire", "approval_expired"), ("attach", "volume_not_available")])
def test_a_change_after_the_approval_deletes_nothing(servers, claims, tmp_path, change, reason):
    settings, _ = claims
    screen = ready(servers(tmp_path / "s", cleanup_settings(tmp_path, settings)))
    (screen.server.box / "arm").write_text(change)
    assert screen.approve().status_code == 200
    assert screen.events() == []
    assert gate_codes(screen) == [reason], screen.audit()


def test_changed_backup_evidence_holds_the_delete(servers, claims, tmp_path):
    settings, _ = claims
    screen = ready(servers(tmp_path / "s", cleanup_settings(tmp_path, settings)))
    assert screen.client.post("/_e2e/corrupt-backup", params={"plan": "p"}).json() >= 1
    assert screen.approve().status_code == 200
    assert screen.events() == []


def test_if_the_claim_cannot_be_saved_the_cloud_is_not_changed(servers, claims, tmp_path):
    settings, query = claims
    screen = ready(servers(tmp_path / "s", cleanup_settings(tmp_path, settings)))
    query("DROP TABLE guard_claim")                                        # 이 시험이 만든 임시 저장소의 표
    assert screen.approve().status_code == 200
    assert screen.events() == []


def test_if_the_audit_log_cannot_be_written_nothing_is_deleted(servers, claims, tmp_path):
    settings, _ = claims
    screen = ready(servers(tmp_path / "s", cleanup_settings(tmp_path, settings)))
    (audit_file,) = screen.server_state().glob("audit-*.jsonl")
    saved = audit_file.read_bytes()
    audit_file.chmod(0o400)
    try:
        screen.approve()
    finally:
        audit_file.chmod(0o600)
    assert screen.events() == []
    assert audit_file.read_bytes() == saved


def test_a_restart_during_a_restore_check_does_not_create_another(servers, tmp_path):
    server = servers(tmp_path / "s", cleanup_settings(tmp_path))
    screen = Screen(server)
    (server.box / "hang-restore").touch()
    thread, _ = in_thread(screen.backup)
    wait_until(lambda: server.lines("restore.log"), "복원 검사가 시작되지 않았다")
    ledger = tmp_path / "state" / "web_content_ledger.json"
    created = ledger.read_text().count('"CreateVolume"')
    server.kill()
    thread.join(20)
    (server.box / "hang-restore").unlink()
    server.start()
    blocked = Screen(server).backup()
    assert created == 1
    assert blocked.status_code == 409, blocked.text
    assert ledger.read_text().count('"CreateVolume"') == 1
    assert Screen(server).events() == []
