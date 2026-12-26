"""웹 실제 배포 모드(aws-start, D-091 초안) — 가짜 STS·가짜 MFA 입력·가상 클라우드로만 시험한다(AWS를 부르지 않는다).

지키는 것: ① 승인 표시·역할·계정·리전·권한 경계·승인 파일이 맞지 않으면 MFA를 묻기 전에 시작하지 않는다 ② MFA는 배포 승인 때 한 번,
그 세션으로 운영 조회와 되돌리기를 한다 ③ 실행 상한(원장)을 넘지 못하고, 세션을 못 만든 시작만 되돌린다 ④ 붙여 넣은 역할이 서버의 시작용 역할과
같아야 한다 ⑤ 되돌리기는 이 계획 태그의 자원만 지운다 ⑥ 정리 화면은 닫혀 있다(모의 값을 실제처럼 보이지 않는다)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, aws_session as aws, web_auth as wa, web_backend as wb, web_deploy as wd  # noqa: E402
from server_guard.clock import SimClock  # noqa: E402
from server_guard.fake_cloud import FakeCloud
from server_guard.port import AccessDenied  # noqa: E402

ACCT = "123456789012"
START_ROLE = f"arn:aws:iam::{ACCT}:role/sg-start-test"
MFA = f"arn:aws:iam::{ACCT}:mfa/sg-tester"
BOUNDARY = f"arn:aws:iam::{ACCT}:policy/sg-start-boundary"


class FakeSts:
    def __init__(self, fail: bool = False, ttl: timedelta = timedelta(hours=1)):
        self.calls: list[dict] = []
        self.fail, self.ttl = fail, ttl

    def assume_role(self, **kw):
        self.calls.append(kw)
        if self.fail:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "MultiFactorAuthentication failed"}}, "AssumeRole")
        return {"Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": "S" * 40, "SessionToken": "T",
                                "Expiration": datetime.now(timezone.utc) + self.ttl},
                "AssumedRoleUser": {"Arn": f"arn:aws:sts::{ACCT}:assumed-role/sg-start-test/server-guard-l2"}}


class Prompt:
    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return "123456"


@pytest.fixture(autouse=True)
def fixed_commit(monkeypatch):
    monkeypatch.setattr(api, "COMMIT_RESOLVER", lambda source: "0123456789abcdef0123456789abcdef01234567")
    monkeypatch.setattr(api, "INSTALL_RESOLVER", lambda source, commit, workdir, runtime: "npm-ci" if runtime == "node" else "none")


OK_CHECKS = [{"key": k, "label": k, "status": "ok", "detail": "", "help": None, "link": None} for k in ("credentials", "account", "tester", "role")]


class ConnCheck:
    """연결 확인(실제 AWS 읽기) 대신: 정한 결과를 돌려주고 몇 번 불렸는지 센다."""

    def __init__(self):
        self.calls, self.result = 0, [dict(c) for c in OK_CHECKS]

    def __call__(self, config):
        self.calls += 1
        return [dict(c) for c in self.result]


@pytest.fixture(autouse=True)
def conn_check(monkeypatch):
    fake = ConnCheck()
    monkeypatch.setattr(wb, "start_connection_check", fake)            # 시험은 실제 AWS를 읽지 않는다
    return fake


@pytest.fixture(autouse=True)
def no_real_profiles(monkeypatch):
    real = aws.boto3.Session

    def fake(*args, profile_name=None, **kwargs):
        return real(*args, **kwargs)
    monkeypatch.setattr(aws.boto3, "Session", fake)


def approval(tmp_path, **over):
    body = {"decision": "D-091", "account": ACCT, "approved_by": "owner", "max_starts": 5}
    body.update(over)
    path = tmp_path / "cfg" / "web_deploy_approval.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def start_env(tmp_path, **over):
    env = {wb.ENV_WEB_BACKEND: "aws-start", aws.ENV_ALLOW_START: "1", aws.ENV_START_ROLE_ARN: START_ROLE, aws.ENV_MFA_SERIAL: MFA,
           aws.ENV_ACCOUNT: ACCT, aws.ENV_PROFILE: "sg-tester", aws.ENV_REGION: "ap-southeast-2", wb.ENV_WEB_STATE_DIR: str(tmp_path / "state"),
           aws.ENV_START_BOUNDARY: BOUNDARY, wd.ENV_DEPLOY_APPROVAL: str(approval(tmp_path))}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


class Timers:
    """자동 정리 타이머 대신: 건 것을 모아 두었다가 시험이 직접 울린다(실제로 기다리지 않는다)."""

    def __init__(self):
        self.pending: list[tuple[float, object]] = []

    def __call__(self, delay, fn):
        self.pending.append((delay, fn))

    def fire(self) -> list[float]:
        items, self.pending = self.pending, []
        for _, fn in items:
            fn()
        return [d for d, _ in items]


class World:
    def __init__(self, tmp_path, *, sts=None, fake=None, options=None, **over):
        self.prompt, self.sts = Prompt(), sts or FakeSts()
        self.fake = fake or FakeCloud(SimClock())
        self.boundaries: list[str] = []
        self.timers = Timers()

        def factory(*, session, boundary):
            self.boundaries.append(boundary)
            return self.fake
        wait = wb.VirtualWait()                                              # 실제 AWS는 실제로 기다리지만 시험은 가상 시계로
        self.backend = wb.make_backend(start_env(tmp_path, **over), token_provider=self.prompt, sts=self.sts, start_cloud_factory=factory,
                                       deploy_options={"sleep": wait.sleep, "monotonic": wait.monotonic, "schedule": self.timers, **(options or {})})


@pytest.fixture
def site(tmp_path, monkeypatch):
    w = World(tmp_path)
    monkeypatch.setattr(api, "BACKEND", w.backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    return w, TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})


UPLOAD = [("files", ("shop/requirements.txt", b"flask\n", "text/plain")),
          ("files", ("shop/app.py", b"from flask import Flask\napp = Flask(__name__)\n", "text/plain"))]


def approve(c: TestClient, **extra) -> dict:
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    b = c.get("/api/backend").json()
    assert c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": START_ROLE}).status_code == 200
    r = c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                    "expected_mode": b["mode"], "server_instance": b["instance"], **extra})
    return {"plan": d, "backend": b, "response": r}


def mine(fake: FakeCloud, plan_id: str) -> list:
    return [r for r in fake.list_inventory() if r.tags.get("provision-id") == plan_id]


# ---- ① 시작 전 검사 ----
@pytest.mark.parametrize("over", [{aws.ENV_ALLOW_START: None}, {aws.ENV_START_BOUNDARY: None}, {aws.ENV_START_ROLE_ARN: None},
                                  {aws.ENV_START_ROLE_ARN: f"arn:aws:iam::{ACCT}:role/sg-cleanup-test"}, {aws.ENV_REGION: "ap-northeast-2"},
                                  {aws.ENV_ACCOUNT: "999999999999"}, {wb.ENV_WEB_STATE_DIR: None}])
def test_wrong_settings_stop_the_server_before_any_mfa_prompt(tmp_path, over):
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises((aws.RealCallNotApproved, aws.SessionConfigError, wb.WebBackendConfigError)):
        wb.make_backend(start_env(tmp_path, **over), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


@pytest.mark.parametrize("over", [{"decision": "D-086"}, {"account": "999999999999"}, {"approved_by": " "}, {"max_starts": 6}, {"max_starts": True}])
def test_a_missing_or_wrong_deploy_approval_stops_the_server(tmp_path, over):
    prompt, sts = Prompt(), FakeSts()
    approval(tmp_path, **over)
    env = start_env(tmp_path)
    approval(tmp_path, **over)                                              # start_env가 기본값으로 다시 쓰므로 한 번 더
    with pytest.raises(wb.WebBackendConfigError):
        wb.make_backend(env, token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


def test_a_valid_setup_starts_without_asking_for_mfa(tmp_path):
    w = World(tmp_path)
    assert w.prompt.calls == 0 and w.sts.calls == []
    assert w.backend.mode == "aws-start" and w.backend.deploy_enabled and w.backend.cleanup is None


# ---- ②⑤ 승인 → 조회 → 되돌리기 ----
def test_ops_does_not_read_db_with_the_start_role(site, monkeypatch):
    """시작용 역할에는 RDS 권한이 없다(D-091 ②) — 조회하지 않으므로 「DB 확인 못 함」도 남지 않는다."""
    w, c = site
    plan_id = approve(c)["plan"]["plan_id"]
    original, asked = w.fake.list_inventory, []

    def deny_rds(kinds=None):
        asked.extend(kinds or [])
        if kinds and "db_instance" in kinds:
            raise AccessDenied("denied")
        return original(kinds)

    monkeypatch.setattr(w.fake, "list_inventory", deny_rds)
    body = c.get(f"/api/ops/status?plan_id={plan_id}").json()
    assert "instance" in asked and "db_instance" not in asked
    assert not [u for u in body["unchecked"] if u.startswith("DB")], body["unchecked"]

def test_mfa_once_per_deploy_then_ops_and_teardown_reuse_that_session(site):
    w, c = site
    out = approve(c)
    plan_id = out["plan"]["plan_id"]
    assert out["response"].status_code == 200 and out["response"].json()["verdict"] == "ALLOW", out["response"].text
    assert w.prompt.calls == 1 and w.sts.calls[0]["RoleArn"] == START_ROLE
    assert {"Key": "provision-id", "Value": plan_id} in w.sts.calls[0]["Tags"]                 # 세션 태그 = 승인한 계획 ID
    assert w.boundaries and set(w.boundaries) == {BOUNDARY}
    other = w.fake.add_volume(tags={"env": "test"})                                            # 이 계획이 만들지 않은 자원
    assert mine(w.fake, plan_id)
    assert c.get(f"/api/ops/status?plan_id={plan_id}").status_code == 200
    r = c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start", "server_instance": out["backend"]["instance"]})
    assert r.status_code == 200, r.text
    for _ in range(100):
        status = c.get(f"/api/deploy/teardown?plan_id={plan_id}").json()
        if status["status"] != "running":
            break
        time.sleep(0.05)
    assert status["status"] == "done" and status["left"] == []
    assert mine(w.fake, plan_id) == [] and any(r.id == other for r in w.fake.list_inventory())
    assert w.prompt.calls == 1                                                                 # 조회·되돌리기는 같은 세션
    assert c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start",
                                                "server_instance": out["backend"]["instance"]}).status_code == 409


def test_ops_needs_a_live_deploy_session_and_never_prompts(site):
    w, c = site
    assert c.get("/api/ops/status?plan_id=plan-never-deployed").status_code == 409
    assert w.prompt.calls == 0


def test_a_pasted_role_must_be_the_servers_start_role(site):
    _, c = site
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    r = c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": f"arn:aws:iam::{ACCT}:role/someone-else"})
    assert r.status_code == 400 and ACCT not in r.text


# ---- ③ 실행 상한 ----
def test_the_start_limit_holds_and_a_failed_session_gives_the_start_back(tmp_path, monkeypatch):
    approval(tmp_path, max_starts=1)
    env = start_env(tmp_path)
    approval(tmp_path, max_starts=1)
    bad = FakeSts(fail=True)
    backend = wb.make_backend(env, token_provider=Prompt(), sts=bad, start_cloud_factory=lambda **kw: FakeCloud(SimClock()))
    monkeypatch.setattr(api, "BACKEND", backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
    assert approve(c)["response"].status_code == 503                         # MFA 실패: 아무것도 만들지 않았고 시작 칸은 되돌린다
    assert backend.deploy.run_ledger.used() == 0
    bad.fail = False
    second = approve(c)
    assert second["response"].status_code == 200
    backend.deploy.teardown(second["plan"]["plan_id"])                        # 한 번에 한 대 — 지운 뒤에 다음 승인을 본다
    wait_teardown(backend, second["plan"]["plan_id"])
    third = approve(c)["response"]
    assert third.status_code == 409 and "상한" in third.text
    assert backend.deploy.run_ledger.used() == 1 and len(bad.calls) == 2


def test_the_ledger_holds_no_account_numbers(site, tmp_path):
    w, c = site
    approve(c)
    raw = (tmp_path / "cfg" / wd.LEDGER_NAME).read_text(encoding="utf-8")
    assert ACCT not in raw and '"start"' in raw and '"finish"' in raw


# ---- ⑥ 정리 화면 닫힘 · 로그인과 함께 쓰지 않음 ----
@pytest.mark.parametrize("method,path", [("GET", "/api/cleanup/p1"), ("POST", "/api/cleanup/p1/backup"), ("GET", "/api/cleanup/p1/approval"),
                                         ("POST", "/api/cleanup/p1/approval"), ("GET", "/api/cleanup/p1/result"), ("GET", "/api/cleanup/p1/retry-review")])
def test_cleanup_screens_are_closed_instead_of_showing_example_data(site, method, path):
    _, c = site
    r = c.request(method, path, json={"action": "hold"} if method == "POST" else None)
    assert r.status_code == 409 and "되돌리기" in r.json()["detail"]


@pytest.mark.parametrize("verb", ["actions", "stop", "start", "retention"])
def test_ops_actions_are_closed_with_the_real_deploy_reason_not_the_mock_one(site, verb):
    """운영 화면 조치는 정리용 역할(CleanupBackend)이 있어야 한다 — aws-start에는 없으므로 거절하되, 「모의 모드」라고 하지 않고 이 모드의 사유를 말한다."""
    _, c = site
    if verb == "actions":
        r = c.get("/api/ops/p1/actions")
    else:
        b = c.get("/api/backend").json()
        r = c.post(f"/api/ops/p1/{verb}", json={"resource_id": "i-0001", "checked": True, "expected_mode": b["mode"], "server_instance": b["instance"]})
    detail = r.json()["detail"]
    assert r.status_code == 409
    assert "모의" not in detail and "mock" not in detail and "실제 배포 모드" in detail and "되돌리기" in detail
    assert detail == wb.OPS_START_REFUSAL


def test_login_cannot_be_combined_with_real_deploys(tmp_path):
    env = {wa.ENV_AUTH: "github", wa.ENV_CLIENT_ID: "Iv1.x", wa.ENV_CLIENT_SECRET: "s" * 30, wa.ENV_ALLOWED: "1",
           wa.ENV_PUBLIC_URL: "http://127.0.0.1:5173", "SERVER_GUARD_WEB_DB": str(tmp_path / "w.db")}
    with pytest.raises(wa.AuthConfigError):
        api.check_startup(wa.WebAuth.from_env(env), "aws-start")


# ---- 재시작 복구 ----
def test_a_restart_with_an_unfinished_deploy_confirms_it_before_taking_new_ones(tmp_path):
    from server_guard.provision import FileIntentLog
    from server_guard.model import ResourceSpec
    state = tmp_path / "state"
    state.mkdir()
    log = FileIntentLog(state / wb.DEPLOY_INTENTS_FILE)
    assert log.claim("plan-left-202612040000-abcdef123456", 1) is None
    log.record("plan-left-202612040000-abcdef123456", 0, ResourceSpec("log_group", name="/sg/left", tags={"provision-id": "plan-left-202612040000-abcdef123456"}),
               at=datetime.now(timezone.utc) - timedelta(hours=1))
    w = World(tmp_path)
    assert w.prompt.calls == 1                                                # 그 계획의 세션으로 대조했다(새로 만들지 않는다)
    assert w.sts.calls[0]["Tags"] == [{"Key": "provision-id", "Value": "plan-left-202612040000-abcdef123456"}]
    audit = (state / wb.AUDIT_FILE).read_text(encoding="utf-8")
    assert "resumed" in audit


# ---- 시작용 권한(v03) 밖의 종류는 만들지 않는다 ----
def test_the_suggested_design_holds_only_what_the_start_role_can_make_and_delete(site):
    _, c = site
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    assert [r["kind"] for r in json.loads(a["design_text"])["resources"]] == ["instance"]
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    assert sorted(s["kind"] for s in d["specs"]) == ["instance", "instance_profile", "role", "security_group"]


@pytest.mark.parametrize("extra", [{"kind": "log_group", "params": {"retention_days": 14}}, {"kind": "db_instance", "params": {"engine": "postgres"}}])
def test_a_design_with_kinds_outside_the_start_role_is_refused(site, extra):
    _, c = site
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    design = json.loads(a["design_text"])
    design["resources"].append(extra)
    r = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": json.dumps(design)})
    assert r.status_code == 400 and extra["kind"] in r.json()["detail"]


# ---- 가상 환경(engine)의 되돌리기: 설계에 있는 로그 그룹까지 이 계획 것만 지운다 ----
def test_engine_teardown_also_removes_this_plans_log_group(monkeypatch):
    backend = wb.make_backend({wb.ENV_WEB_BACKEND: "engine"})
    monkeypatch.setattr(api, "BACKEND", backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
    out = approve(c)
    plan_id = out["plan"]["plan_id"]
    assert "log_group" in [s["kind"] for s in out["plan"]["specs"]]
    r = c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "engine", "server_instance": out["backend"]["instance"]})
    assert r.status_code == 200
    for _ in range(100):
        status = c.get(f"/api/deploy/teardown?plan_id={plan_id}").json()
        if status["status"] != "running":
            break
        time.sleep(0.05)
    assert status["status"] == "done" and status["left"] == [], status


# ---- 앱 실행(R2): 실제 배포 모드에서 앱 확인은 배포 때의 세션으로(새 MFA 없음) ----
def test_app_check_reuses_the_deploy_session_and_passes_credentials_only_by_env(site, monkeypatch):
    import subprocess
    w, c = site
    files = [("files", ("shop/backend/package.json", b'{"dependencies":{"express":"^5"}}', "text/plain")),
             ("files", ("shop/backend/server.js", b"require('express')().listen(4000)\n", "text/plain"))]
    a = c.post("/api/analyze/upload", files=files).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"], "app_source": "https://github.com/jh3779/Stutee"}).json()
    assert next(s for s in d["specs"] if s["kind"] == "instance")["params"]["app"]["entry"] == "server.js"
    b = c.get("/api/backend").json()
    c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": START_ROLE})
    assert c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                       "expected_mode": b["mode"], "server_instance": b["instance"]}).status_code == 200
    calls = []
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append((args, kw)) or subprocess.CompletedProcess(args, 0, "CPC-SERVICE=active\nCPC-HTTP=200\n", ""))
    r = c.post("/api/deploy/app-check", json={"plan_id": d["plan_id"], "expected_mode": "aws-start", "server_instance": b["instance"]}).json()
    assert r["status"] == "ok" and r["http"] == "200"
    assert w.prompt.calls == 1                                                           # 승인 때 한 번뿐
    args, kw = calls[0]
    assert "AWS-StartNonInteractiveCommand" in args and kw["env"]["AWS_SESSION_TOKEN"] == "T" and "AWS_PROFILE" not in kw["env"]
    assert not any("ASIAFAKE" in str(a) or "S" * 40 in str(a) for a in args)               # 자격은 명령 줄에 싣지 않는다


def test_app_check_without_the_plugin_says_how_to_install_it(site, monkeypatch):
    _, c = site
    out = approve(c)
    monkeypatch.setattr("shutil.which", lambda name: None)
    r = c.post("/api/deploy/app-check", json={"plan_id": out["plan"]["plan_id"], "expected_mode": "aws-start", "server_instance": out["backend"]["instance"]}).json()
    assert r["status"] == "no_app"                                                       # 앱 없는 배포는 확인할 것이 없다


# ---- ⑨ 「이 서버의 시작용 역할로 연결」(화면에서 ARN을 붙여 넣지 않아도 되게) ----
def test_the_screen_gets_the_start_role_name_but_never_the_account(site):
    _, c = site
    b = c.get("/api/backend").json()
    assert b["start_role_name"] == "sg-start-test" and ACCT not in c.get("/api/backend").text


def test_connecting_with_the_servers_own_role_lets_the_deploy_go_ahead(site):
    w, c = site
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    b = c.get("/api/backend").json()
    submit = {"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True, "expected_mode": b["mode"], "server_instance": b["instance"]}
    early = c.post("/api/deploy/approval/submit", json=submit)
    assert early.status_code == 400 and "연결" in early.json()["detail"]                    # 연결 전에는 승인을 받지 않는다(그대로)
    r = c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "use_server_role": True})
    assert r.status_code == 200 and r.json()["connected"] is True and r.json()["mode"] == "aws-start"
    assert [x["status"] for x in r.json()["checks"]] == ["ok"] * 4                     # 연결 확인을 거쳤다
    assert c.post("/api/deploy/approval/submit", json=submit).status_code == 200
    assert w.prompt.calls == 1                                                            # MFA는 여전히 승인 때 한 번


@pytest.mark.parametrize("mode", ["engine", "mock"])
def test_modes_without_a_fixed_role_refuse_the_server_role_shortcut(monkeypatch, mode):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": mode}))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
    assert c.get("/api/backend").json()["start_role_name"] is None
    r = c.post("/api/deploy/aws/connect", json={"plan_id": "plan-x", "use_server_role": True})
    assert r.status_code == 400 and "붙여 넣어" in r.json()["detail"]


def test_without_the_shortcut_an_arn_is_still_required(site):
    _, c = site
    assert c.post("/api/deploy/aws/connect", json={"plan_id": "plan-x"}).status_code == 400


# ---- ⑦ 1시간 안 정리를 서버가 지킨다: 자동 정리·재시작 뒤 이어서·지우다 멈춤·실행 칸(#221 리뷰) ----
def wait_teardown(backend, plan_id: str) -> dict:
    """되돌리기 작업 스레드가 **끝날 때까지**(기록 파일 쓰기까지) 기다린다 — 메모리 상태만 보면 파일 쓰기 전에 끝난 것으로 보일 수 있다."""
    import threading
    for t in [t for t in threading.enumerate() if t.name == f"teardown-{plan_id}"]:
        t.join(timeout=10)
    for _ in range(200):
        status = backend.deploy.teardown_status(plan_id)
        if status["status"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError("되돌리기가 끝나지 않았다")


def state_file(tmp_path):
    return tmp_path / "state" / wb.DEPLOY_STATE_FILE


def test_the_server_tears_the_deploy_down_by_itself_before_the_hour(site):
    w, c = site
    plan_id = approve(c)["plan"]["plan_id"]
    assert mine(w.fake, plan_id)
    [(delay, _)] = w.timers.pending
    assert 49 * 60 <= delay <= 50 * 60                                       # 만든 뒤 50분(1시간보다 먼저, 배포 세션이 살아 있는 동안)
    status = c.get(f"/api/deploy/teardown?plan_id={plan_id}").json()
    assert status["auto_teardown_at"] and status["status"] == "not_started"
    w.timers.fire()
    done = wait_teardown(w.backend, plan_id)
    assert done["status"] == "done" and done["auto"] is True and mine(w.fake, plan_id) == []
    assert w.prompt.calls == 1                                               # 배포 때의 세션으로 지웠다


def test_a_manual_teardown_first_makes_the_timer_do_nothing(site):
    w, c = site
    out = approve(c)
    plan_id = out["plan"]["plan_id"]
    assert c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start",
                                                "server_instance": out["backend"]["instance"]}).status_code == 200
    assert wait_teardown(w.backend, plan_id)["status"] == "done"
    w.timers.fire()
    status = wait_teardown(w.backend, plan_id)
    assert status["status"] == "done" and status["auto"] is False


def test_a_restart_keeps_a_finished_deploy_reversible(tmp_path):
    first = World(tmp_path)
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
    api_backend = api.BACKEND
    try:
        api.BACKEND, api.AUTH = first.backend, wa.WebAuth.from_env({})
        plan_id = approve(c)["plan"]["plan_id"]
    finally:
        api.BACKEND = api_backend
    assert ACCT not in state_file(tmp_path).read_text(encoding="utf-8")
    second = World(tmp_path, fake=first.fake)                                # 서버를 다시 켰다(메모리 상태는 없다)
    assert second.prompt.calls == 1                                          # 지우지 않은 배포가 있어 **시작할 때** 그 계획의 MFA를 받는다(#223 리뷰)
    status = second.backend.deploy.teardown_status(plan_id)
    assert status["can_teardown"] and status["executed_at"]
    [(delay, _)] = second.timers.pending                                     # 자동 정리를 다시 걸었다(남은 시간만큼)
    assert 0 < delay <= 50 * 60
    second.backend.deploy.teardown(plan_id)
    assert wait_teardown(second.backend, plan_id)["status"] == "done" and mine(first.fake, plan_id) == []
    assert second.prompt.calls == 1                                          # 시작 때 받은 세션으로 지웠다(더 묻지 않는다)


def _restart_with(tmp_path, first, edit):
    raw = json.loads(state_file(tmp_path).read_text(encoding="utf-8"))
    for rec in raw["plans"].values():
        edit(rec)
    state_file(tmp_path).write_text(json.dumps(raw), encoding="utf-8")
    return World(tmp_path, fake=first.fake)


def _deployed(tmp_path):
    first = World(tmp_path)
    keep = api.BACKEND, api.AUTH
    try:
        api.BACKEND, api.AUTH = first.backend, wa.WebAuth.from_env({})
        plan_id = approve(TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"}))["plan"]["plan_id"]
    finally:
        api.BACKEND, api.AUTH = keep
    return first, plan_id


def test_after_the_deadline_a_restart_tears_down_at_once(tmp_path):
    first, plan_id = _deployed(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    second = _restart_with(tmp_path, first, lambda rec: rec.update(executed_at=old, started_at=old))
    assert [d for d, _ in second.timers.pending] == [0.0]
    second.timers.fire()
    assert wait_teardown(second.backend, plan_id)["status"] == "done" and mine(first.fake, plan_id) == []


def test_a_teardown_cut_off_by_a_crash_resumes_on_restart(tmp_path):
    first, plan_id = _deployed(tmp_path)
    second = _restart_with(tmp_path, first, lambda rec: rec.update(teardown={"status": "running", "left": [], "errors": []}))
    assert second.backend.deploy.teardown_status(plan_id)["status"] == "failed"   # 「지우는 중」으로 멈춘 것은 결과를 모른다 — 다시 지울 대상
    assert [d for d, _ in second.timers.pending] == [0.0]
    second.timers.fire()
    assert wait_teardown(second.backend, plan_id)["status"] == "done" and mine(first.fake, plan_id) == []


def test_the_record_says_running_before_anything_is_deleted(site, tmp_path, monkeypatch):
    w, c = site
    plan_id = approve(c)["plan"]["plan_id"]
    seen = []
    import server_guard.l2_start_check as l2
    real = l2.sweep_run

    def spy(*a, **k):
        seen.append(json.loads(state_file(tmp_path).read_text(encoding="utf-8"))["plans"][plan_id]["teardown"]["status"])
        return real(*a, **k)
    monkeypatch.setattr(l2, "sweep_run", spy)
    w.backend.deploy.teardown(plan_id)
    assert wait_teardown(w.backend, plan_id)["status"] == "done"
    assert seen == ["running"]
    assert json.loads(state_file(tmp_path).read_text(encoding="utf-8"))["plans"][plan_id]["teardown"]["status"] == "done"


def test_a_broken_record_file_stops_the_server_before_mfa(tmp_path):
    state_file(tmp_path).parent.mkdir(parents=True)
    state_file(tmp_path).write_text("{not json", encoding="utf-8")
    prompt, sts = Prompt(), FakeSts()
    with pytest.raises(wb.WebBackendConfigError):
        wb.make_backend(start_env(tmp_path), token_provider=prompt, sts=sts)
    assert prompt.calls == 0 and sts.calls == []


def test_a_session_that_worked_keeps_the_start_counted_even_if_the_connection_fails(tmp_path, monkeypatch):
    def broken(**kw):
        raise RuntimeError("adapter")
    backend = wb.make_backend(start_env(tmp_path), token_provider=Prompt(), sts=FakeSts(), start_cloud_factory=broken)
    monkeypatch.setattr(api, "BACKEND", backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    r = approve(TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"}))["response"]
    assert r.status_code == 503 and "아무것도 만들지 않았어요" in r.json()["detail"]
    assert backend.deploy.run_ledger.used() == 1                             # 세션(MFA)은 만들었다 — 칸을 되돌리지 않는다


def test_a_finished_deploy_is_not_forgotten_when_many_plans_are_prepared(site, monkeypatch):
    w, c = site
    plan_id = approve(c)["plan"]["plan_id"]
    monkeypatch.setattr(wb, "MAX_REMEMBERED_PLANS", 1)
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    for _ in range(3):
        c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]})
    assert w.backend.deploy.teardown_status(plan_id)["can_teardown"]


def test_after_a_restart_the_app_check_still_knows_the_deploy_had_an_app(tmp_path):
    first = World(tmp_path)
    keep = api.BACKEND, api.AUTH
    try:
        api.BACKEND, api.AUTH = first.backend, wa.WebAuth.from_env({})
        c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
        files = [("files", ("shop/package.json", b'{"dependencies":{"express":"^5"}}', "text/plain")),
                 ("files", ("shop/server.js", b"require('express')().listen(4000)\n", "text/plain"))]
        a = c.post("/api/analyze/upload", files=files).json()
        d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"], "app_source": "https://github.com/jh3779/Stutee"}).json()
        b = c.get("/api/backend").json()
        c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "use_server_role": True})
        assert c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                           "expected_mode": b["mode"], "server_instance": b["instance"]}).status_code == 200
    finally:
        api.BACKEND, api.AUTH = keep
    second = World(tmp_path, fake=first.fake)
    assert second.backend.deploy.teardown_status(d["plan_id"])["has_app"] is True


# ---- ⑧ #221·#223 리뷰 2차: 시작 기록·기록 실패·도중 멈춤·재시도·시작 때 MFA·서버 스스로 종료 ----
def test_the_start_is_written_down_before_any_cloud_call(tmp_path, monkeypatch):
    seen = []
    w_holder = {}

    def factory(*, session, boundary):
        raw = json.loads(state_file(tmp_path).read_text(encoding="utf-8"))
        seen.append([(pid, rec["phase"]) for pid, rec in raw["plans"].items()])
        return w_holder["fake"]
    w = World(tmp_path)
    w_holder["fake"] = w.fake
    w.backend = wb.make_backend(start_env(tmp_path), token_provider=w.prompt, sts=w.sts, start_cloud_factory=factory,
                                deploy_options={"sleep": wb.VirtualWait().sleep, "monotonic": wb.VirtualWait().monotonic, "schedule": w.timers})
    monkeypatch.setattr(api, "BACKEND", w.backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    plan_id = approve(TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"}))["plan"]["plan_id"]
    assert seen and seen[0] == [(plan_id, "executing")]                       # 클라우드를 부를 때 이미 「만드는 중」이 파일에 있다
    rec = json.loads(state_file(tmp_path).read_text(encoding="utf-8"))["plans"][plan_id]
    assert rec["phase"] == "executed" and rec["started_at"] <= rec["executed_at"]


def test_if_the_start_cannot_be_written_nothing_is_created_and_the_start_is_given_back(site, monkeypatch):
    w, c = site
    def broken(plans):
        raise OSError("disk full")
    monkeypatch.setattr(w.backend.deploy._store, "save", broken)
    r = approve(c)["response"]
    assert r.status_code == 503 and "아무것도 만들지 않았어요" in r.json()["detail"]
    assert w.prompt.calls == 0 and w.backend.deploy.run_ledger.used() == 0 and list(w.fake.list_inventory()) == []


def test_if_the_record_fails_after_creating_the_server_starts_deleting_at_once_and_blocks_new_deploys(site, monkeypatch):
    w, c = site
    real = w.backend.deploy._store.save
    calls = {"n": 0}

    def flaky(plans):
        calls["n"] += 1
        if calls["n"] == 2:                                                   # 시작 기록은 되고, 만든 뒤 기록만 실패
            raise OSError("disk full")
        return real(plans)
    monkeypatch.setattr(w.backend.deploy._store, "save", flaky)
    out = approve(c)
    plan_id = out["plan"]["plan_id"]
    assert out["response"].status_code == 500 and "바로 지우기 시작했어요" in out["response"].json()["detail"]
    assert wait_teardown(w.backend, plan_id)["status"] == "done" and mine(w.fake, plan_id) == []
    again = approve(c)["response"]
    assert again.status_code == 409 and "기록 파일" in again.json()["detail"]


def test_a_deploy_cut_off_midway_is_deleted_right_after_restart(tmp_path):
    first, plan_id = _deployed(tmp_path)
    second = _restart_with(tmp_path, first, lambda rec: rec.update(phase="executing", executed_at=None, created=[]))
    assert second.backend.deploy.teardown_status(plan_id)["status"] == "failed"
    assert [d for d, _ in second.timers.pending] == [0.0]
    second.timers.fire()
    assert wait_teardown(second.backend, plan_id)["status"] == "done" and mine(first.fake, plan_id) == []


def test_a_deploy_only_known_from_the_intent_log_is_adopted_and_deleted(tmp_path):
    from server_guard.provision import FileIntentLog
    from server_guard.model import ResourceSpec
    fake = FakeCloud(SimClock())
    pid = "plan-left-202612040000-abcdef123456"
    tags = {"env": "test", "owner": "o", "purpose": "p", "expires": "2099-01-01", "created-by": "agent", "provision-id": pid}
    spec = ResourceSpec("security_group", name="server-guard-left-ssm-sg", tags=tags, params={"egress_ports": [443]})
    state = tmp_path / "state"
    state.mkdir()
    log = FileIntentLog(state / wb.DEPLOY_INTENTS_FILE)
    assert log.claim(pid, 1) is None
    log.record(pid, 0, spec, at=datetime.now(timezone.utc) - timedelta(hours=1))
    fake.create(spec)                                                         # 만든 뒤 기록하기 전에 서버가 멈췄다
    w = World(tmp_path, fake=fake)
    assert pid in w.backend.deploy.pending_teardowns()                        # 의도 기록에서 확정한 것을 실행 기록으로 옮겼다
    w.timers.fire()
    assert wait_teardown(w.backend, pid)["status"] == "done" and mine(fake, pid) == []


def test_a_failed_auto_teardown_is_tried_again(site, monkeypatch):
    w, c = site
    plan_id = approve(c)["plan"]["plan_id"]
    import server_guard.l2_start_check as l2
    real = l2.sweep_run
    tries = {"n": 0}

    def flaky(*a, **k):
        tries["n"] += 1
        return (["i-stuck"], ["throttled"]) if tries["n"] == 1 else real(*a, **k)
    monkeypatch.setattr(l2, "sweep_run", flaky)
    w.timers.fire()                                                           # 50분: 첫 시도는 남은 것이 있다
    first = wait_teardown(w.backend, plan_id)
    assert first["status"] == "left" and first["attempts"] == 1 and first["next_retry_at"]
    assert [d for d, _ in w.timers.pending] == [wb.TEARDOWN_RETRY_SECONDS]
    w.timers.fire()                                                           # 2분 뒤 다시
    assert wait_teardown(w.backend, plan_id)["status"] == "done" and mine(w.fake, plan_id) == []


def test_without_mfa_for_a_pending_deploy_the_server_does_not_start(tmp_path):
    first, plan_id = _deployed(tmp_path)
    with pytest.raises(wb.WebBackendConfigError, match="MFA"):
        World(tmp_path, fake=first.fake, sts=FakeSts(fail=True))


def test_the_deadline_counts_from_the_start_record_not_from_when_the_deploy_finished(tmp_path):
    first, plan_id = _deployed(tmp_path)
    now = datetime.now(timezone.utc)
    second = _restart_with(tmp_path, first, lambda rec: rec.update(started_at=(now - timedelta(minutes=30)).isoformat(), executed_at=now.isoformat()))
    [(delay, _)] = second.timers.pending
    assert 19 * 60 <= delay <= 20 * 60                                        # 시작 기록 + 50분 = 지금부터 약 20분(끝난 시각 기준이면 50분)


def test_a_slow_older_save_cannot_overwrite_a_newer_record(site, tmp_path, monkeypatch):
    import threading
    w, c = site
    plan_id = approve(c)["plan"]["plan_id"]
    store = w.backend.deploy._store
    real = store.save
    first = {"slow": True}

    def save(plans):
        if first["slow"]:
            first["slow"] = False
            time.sleep(0.3)                                                   # 먼저 시작한 저장이 늦게 끝난다
        return real(plans)
    monkeypatch.setattr(store, "save", save)
    t = threading.Thread(target=w.backend.deploy._persist)
    t.start()
    time.sleep(0.05)
    with w.backend.deploy._lock:
        w.backend.deploy._state[plan_id]["teardown"] = {"status": "done", "left": [], "errors": [], "auto": False}
    w.backend.deploy._persist()                                               # 나중 상태를 저장
    t.join()
    assert json.loads(state_file(tmp_path).read_text(encoding="utf-8"))["plans"][plan_id]["teardown"]["status"] == "done"



# ---- ⑨ #221 리뷰 3차: 확정 못 한 자원은 닫지 않는다 · 한 번에 서버 한 대 ----
def test_resources_recovery_could_not_confirm_keep_the_cleanup_open_until_confirmed(tmp_path):
    from server_guard.provision import FileIntentLog
    from server_guard.model import ResourceSpec
    pid = "plan-left-202612040000-abcdef123456"
    tags = {"env": "test", "owner": "o", "purpose": "p", "expires": "2099-01-01", "created-by": "agent", "provision-id": pid}
    state = tmp_path / "state"
    state.mkdir()
    log = FileIntentLog(state / wb.DEPLOY_INTENTS_FILE)
    assert log.claim(pid, 1) is None
    log.record(pid, 0, ResourceSpec("security_group", name="server-guard-left-ssm-sg", tags=tags, params={"egress_ports": [443]}),
               at=datetime.now(timezone.utc))                                 # 방금 기록 — 조회에 아직 안 보여도 「없음」으로 확정하지 않는다
    answers = [([], ["sg"]), ([], [])]
    w = World(tmp_path, options={"recheck_unknown": lambda plan, cloud: answers.pop(0)})
    assert pid in w.backend.deploy.pending_teardowns()
    w.timers.fire()
    first = wait_teardown(w.backend, pid)
    assert first["status"] == "left" and any("확정 못 한" in x for x in first["left"]), first   # 지울 것이 안 보여도 「완료」로 닫지 않는다
    assert [d for d, _ in w.timers.pending] == [wb.TEARDOWN_RETRY_SECONDS]
    w.timers.fire()
    assert wait_teardown(w.backend, pid)["status"] == "done"                  # 다시 대조해 확정되자 닫는다


def test_a_second_deploy_waits_until_the_first_is_deleted(site):
    w, c = site
    first = approve(c)["plan"]["plan_id"]
    r = approve(c)["response"]
    assert r.status_code == 409 and first in r.json()["detail"] and "아무것도 만들지 않았어요" in r.json()["detail"]
    assert w.backend.deploy.run_ledger.used() == 1                            # 거절은 실행 칸을 쓰지 않는다
    w.backend.deploy.teardown(first)
    wait_teardown(w.backend, first)
    assert approve(c)["response"].status_code == 200


def test_by_default_the_recheck_uses_the_intent_log_and_stays_open_inside_the_settle_window(tmp_path):
    from server_guard.provision import FileIntentLog
    from server_guard.model import ResourceSpec
    pid = "plan-left-202612040000-abcdef123456"
    tags = {"env": "test", "owner": "o", "purpose": "p", "expires": "2099-01-01", "created-by": "agent", "provision-id": pid}
    state = tmp_path / "state"
    state.mkdir()
    log = FileIntentLog(state / wb.DEPLOY_INTENTS_FILE)
    assert log.claim(pid, 1) is None
    log.record(pid, 0, ResourceSpec("security_group", name="server-guard-left-ssm-sg", tags=tags, params={"egress_ports": [443]}), at=datetime.now(timezone.utc))
    w = World(tmp_path)
    w.timers.fire()
    assert wait_teardown(w.backend, pid)["status"] == "left"                  # 의도 기록과 다시 대조해도 아직 확정 못 함 → 열어 둔다
    assert FileIntentLog(state / wb.DEPLOY_INTENTS_FILE).unresolved()         # 의도 기록도 닫지 않았다(새 배포도 막힌다)


def test_startup_recovery_and_the_teardown_recheck_wait_on_the_injected_sleep(tmp_path):
    """서버 시작 복구(`recover_deployments`)와 되돌리기 재확인(`resume_deployment`)이 백엔드에 넘긴 대기 함수로 기다린다 — 기본값 `time.sleep`으로
    새면 시험이 재조회마다 실제로 2초씩 멈춘다(실제 서버는 넘기는 값이 `time.sleep`이라 동작이 같다)."""
    from server_guard.provision import RESUME_POLL_SECONDS, FileIntentLog
    from server_guard.model import ResourceSpec
    pid = "plan-left-202612040000-abcdef123456"
    tags = {"env": "test", "owner": "o", "purpose": "p", "expires": "2099-01-01", "created-by": "agent", "provision-id": pid}
    state = tmp_path / "state"
    state.mkdir()
    log = FileIntentLog(state / wb.DEPLOY_INTENTS_FILE)
    assert log.claim(pid, 1) is None
    log.record(pid, 0, ResourceSpec("security_group", name="server-guard-left-ssm-sg", tags=tags, params={"egress_ports": [443]}), at=datetime.now(timezone.utc))
    wait, waited = wb.VirtualWait(), []

    def sleep(seconds):
        waited.append(seconds)
        wait.sleep(seconds)
    started = time.monotonic()
    w = World(tmp_path, options={"sleep": sleep, "monotonic": wait.monotonic})
    at_start = waited.count(RESUME_POLL_SECONDS)
    assert at_start >= 1                                                     # 시작 복구가 설정 창 안에서 다시 읽을 때 넘긴 대기 함수를 썼다
    w.timers.fire()
    assert wait_teardown(w.backend, pid)["status"] == "left"
    assert waited.count(RESUME_POLL_SECONDS) > at_start                      # 되돌리기 재확인도 같은 대기 함수를 썼다
    assert time.monotonic() - started < RESUME_POLL_SECONDS                  # 실제 시간으로는 한 번도 기다리지 않았다


# ---- ⑩ #221 리뷰 4차: 재확인에서 찾은 자원은 지운 뒤 닫는다 · 실행 중인 다른 계획도 막는다 ----
def test_a_resource_found_by_the_recheck_is_deleted_before_closing(tmp_path):
    from server_guard.provision import FileIntentLog
    from server_guard.model import ResourceSpec
    pid = "plan-left-202612040000-abcdef123456"
    fake = FakeCloud(SimClock())
    stray = fake.create(ResourceSpec("instance", tags={}, params={"instance_type": "t3.micro"}))   # 태그가 붙기 전에 멈춘 서버 — 태그로는 못 찾는다
    state = tmp_path / "state"
    state.mkdir()
    log = FileIntentLog(state / wb.DEPLOY_INTENTS_FILE)
    assert log.claim(pid, 1) is None
    log.record(pid, 0, ResourceSpec("instance", tags={"provision-id": pid}, params={"instance_type": "t3.micro"}), at=datetime.now(timezone.utc))
    answers = [([stray], [])]                                                 # 재확인이 그 서버를 찾았다(더 확정 못 한 것은 없음)
    w = World(tmp_path, fake=fake, options={"recheck_unknown": lambda plan, cloud: answers.pop(0) if answers else ([], [])})
    w.backend.deploy.adopt_recovered(pid, [], [], unknown=[0])
    w.timers.fire()
    w.backend.deploy._auto_teardown(pid)
    done = wait_teardown(w.backend, pid)
    assert done["status"] == "done" and stray not in [r.id for r in fake.list_inventory() if getattr(r, "state", "") != "terminated"]


def test_two_different_plans_approved_at_the_same_time_make_only_one_server(tmp_path, monkeypatch):
    import threading
    gate, entered = threading.Event(), threading.Event()
    fake = FakeCloud(SimClock())

    def slow_factory(*, session, boundary):
        entered.set()
        gate.wait(5)                                                          # 첫 승인을 클라우드 호출 직전에 붙잡아 둔다
        return fake
    backend = wb.make_backend(start_env(tmp_path), token_provider=Prompt(), sts=FakeSts(), start_cloud_factory=slow_factory,
                              deploy_options={"schedule": Timers()})
    monkeypatch.setattr(api, "BACKEND", backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
    files = [[("files", (f"{n}/requirements.txt", b"flask\n", "text/plain")), ("files", (f"{n}/app.py", b"from flask import Flask\n", "text/plain"))]
             for n in ("one", "two")]
    plans = []
    for f in files:
        a = c.post("/api/analyze/upload", files=f).json()
        d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
        assert c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": START_ROLE}).status_code == 200
        plans.append(d)
    b = c.get("/api/backend").json()
    body = lambda d: {"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True, "expected_mode": b["mode"], "server_instance": b["instance"]}
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("first", c.post("/api/deploy/approval/submit", json=body(plans[0]))))
    t.start()
    assert entered.wait(5), out["first"].text if "first" in out else "첫 요청이 아직 끝나지 않음"
    second = c.post("/api/deploy/approval/submit", json=body(plans[1]))
    gate.set()
    t.join(10)
    assert out["first"].status_code == 200 and second.status_code == 409 and "아무것도 만들지 않았어요" in second.json()["detail"]


# ---- ⑪ #227 리뷰(#221 코드): 재시작 없이 생성 응답을 잃은 경우도 확정한 뒤 닫는다 ----
def test_a_lost_create_answer_is_confirmed_before_the_cleanup_closes(tmp_path, monkeypatch):
    w = World(tmp_path)
    real = w.fake.create
    lost = {"n": 0}

    def create_then_lose_the_answer(spec):
        rid = real(spec)
        if spec.kind == "instance" and lost["n"] == 0:                         # 서버는 만들어졌는데 응답이 사라졌다(시간 초과 등)
            lost["n"] += 1
            raise TimeoutError("answer lost")
        return rid
    monkeypatch.setattr(w.fake, "create", create_then_lose_the_answer)
    monkeypatch.setattr(api, "BACKEND", w.backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"}, raise_server_exceptions=False)
    out = approve(c)
    plan_id = out["plan"]["plan_id"]
    assert out["response"].status_code >= 500
    assert w.backend.deploy.blocked_reason()                                  # 확정 전 의도 기록이 새 배포를 막고 있다
    w.backend.deploy._auto_teardown(plan_id)
    done = wait_teardown(w.backend, plan_id)
    assert done["status"] == "done" and mine(w.fake, plan_id) == []           # 다시 대조해 찾은 서버까지 지우고 닫았다
    assert w.backend.deploy.blocked_reason() is None                          # 확정했으니 새 배포를 막지 않는다


def test_a_teardown_that_slips_in_before_the_unconfirmed_mark_still_does_not_close(tmp_path):
    from server_guard.provision import FileIntentLog
    from server_guard.model import ResourceSpec
    pid = "plan-race-202612040000-abcdef123456"
    answers = [([], ["아직 모름"]), ([], [])]
    w = World(tmp_path, options={"recheck_unknown": lambda plan, cloud: answers.pop(0)})
    log = FileIntentLog(tmp_path / "state" / wb.DEPLOY_INTENTS_FILE)
    assert log.claim(pid, 1) is None
    log.record(pid, 0, ResourceSpec("instance", tags={"provision-id": pid}, params={"instance_type": "t3.micro"}), at=datetime.now(timezone.utc))
    now = datetime.now(timezone.utc)
    with w.backend.deploy._lock:                                              # 「실행함」만 바뀌고 확정 전 표시는 아직인 순간(승인과 되돌리기가 겹침)
        w.backend.deploy._state[pid] = {"connected": True, "approval": "executed", "phase": "executed", "created": [], "kinds": ["instance"],
                                        "started_at": now, "executed_at": now, "teardown": None}
    w.backend.deploy.teardown(pid)
    first = wait_teardown(w.backend, pid)
    assert first["status"] == "left"                                          # 의도 기록이 확정 전이면 「완료」로 닫지 않는다
    w.timers.fire()
    assert wait_teardown(w.backend, pid)["status"] == "done"


# ---- 화면에서 MFA 코드 받기(서버 터미널을 보지 않아도 되게) ----
def _client_for(w, monkeypatch):
    monkeypatch.setattr(api, "BACKEND", w.backend)
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    return TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})


def _files_contain(root, needle: str) -> list[str]:
    hits = []
    for f in root.rglob("*"):
        if f.is_file() and needle.encode() in f.read_bytes():
            hits.append(str(f))
    return hits


def test_an_mfa_code_from_the_screen_makes_the_session_without_asking_the_terminal(tmp_path, monkeypatch):
    from server_guard import web_history as wh
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env({wh.ENV_WEB_DB: str(tmp_path / "web.db")}))
    w = World(tmp_path)
    c = _client_for(w, monkeypatch)
    assert c.get("/api/backend").json()["mfa_on_screen"] is True
    out = approve(c, mfa_code="654321")
    assert out["response"].status_code == 200 and out["response"].json()["verdict"] == "ALLOW", out["response"].text
    assert w.prompt.calls == 0 and w.sts.calls[0]["TokenCode"] == "654321"
    plan_id = out["plan"]["plan_id"]
    assert c.get(f"/api/deploy/teardown?plan_id={plan_id}").json()["mfa_needed"] is False   # 배포 세션이 살아 있으면 되돌리기에 다시 묻지 않는다
    assert _files_contain(tmp_path, "654321") == []                                         # 기록·원장·작업 기록 어디에도 코드를 남기지 않는다


@pytest.mark.parametrize("code", ["12345", "1234567", "12345a", " 123456", "１２３４５６"])
def test_a_malformed_code_is_refused_before_any_aws_call_and_never_echoed(site, code):
    w, c = site
    r = approve(c, mfa_code=code)["response"]
    assert r.status_code == 400 and "6자리" in r.text and code.strip() not in r.text
    assert w.sts.calls == [] and w.prompt.calls == 0 and w.backend.deploy.run_ledger.used() == 0


def test_a_wrong_code_says_so_gives_the_start_back_and_is_not_kept(tmp_path, monkeypatch):
    bad = FakeSts(fail=True)
    w = World(tmp_path, sts=bad)
    c = _client_for(w, monkeypatch)
    r = approve(c, mfa_code="111111")["response"]
    assert r.status_code == 503 and "MFA 코드" in r.text and "111111" not in r.text
    assert w.backend.deploy.run_ledger.used() == 0 and w.prompt.calls == 0
    bad.fail = False
    again = approve(c)["response"]                                         # 코드 없이 다시 — 지난 코드를 다시 쓰지 않고 (옛 방식대로) 터미널에 묻는다
    assert again.status_code == 200 and w.prompt.calls == 1 and bad.calls[-1]["TokenCode"] == "123456"


def test_an_expired_deploy_session_asks_the_screen_for_a_new_code_before_deleting(tmp_path, monkeypatch):
    sts = FakeSts(ttl=timedelta(minutes=1))                                  # 바로 끝나는 세션(여유 5분보다 짧다)
    w = World(tmp_path, sts=sts)
    c = _client_for(w, monkeypatch)
    out = approve(c, mfa_code="222222")
    plan_id, inst = out["plan"]["plan_id"], out["backend"]["instance"]
    assert out["response"].status_code == 200, out["response"].text
    assert c.get(f"/api/deploy/teardown?plan_id={plan_id}").json()["mfa_needed"] is True
    bad = c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start", "server_instance": inst, "mfa_code": "12"})
    assert bad.status_code == 400 and len(sts.calls) == 1
    sts.fail = True
    wrong = c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start", "server_instance": inst, "mfa_code": "333333"})
    assert wrong.status_code == 503 and "MFA 코드" in wrong.text and "333333" not in wrong.text
    assert c.get(f"/api/deploy/teardown?plan_id={plan_id}").json()["status"] == "not_started"   # 코드가 틀리면 지우기를 시작하지 않는다
    sts.fail, sts.ttl = False, timedelta(hours=1)
    r = c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start", "server_instance": inst, "mfa_code": "444444"})
    assert r.status_code == 200, r.text
    assert wait_teardown(w.backend, plan_id)["status"] == "done" and mine(w.fake, plan_id) == []
    assert w.prompt.calls == 0 and sts.calls[-1]["TokenCode"] == "444444"
    assert {"Key": "provision-id", "Value": plan_id} in sts.calls[-1]["Tags"]   # 새 세션도 그 계획 태그로만


def test_a_code_sent_while_the_session_is_alive_is_not_spent(site):
    w, c = site
    out = approve(c)
    plan_id = out["plan"]["plan_id"]
    r = c.post("/api/deploy/teardown", json={"plan_id": plan_id, "expected_mode": "aws-start", "server_instance": out["backend"]["instance"],
                                             "mfa_code": "555555"})
    assert r.status_code == 200 and wait_teardown(w.backend, plan_id)["status"] == "done"
    assert len(w.sts.calls) == 1                                             # 살아 있는 배포 세션으로 지웠다(새 코드로 역할을 다시 맡지 않았다)


def test_modes_without_screen_mfa_refuse_a_code(monkeypatch):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: "engine"}))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env({}))
    c = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1:5173"})
    assert c.get("/api/backend").json()["mfa_on_screen"] is False
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    b = c.get("/api/backend").json()
    r = c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                    "expected_mode": b["mode"], "server_instance": b["instance"], "mfa_code": "123456"})
    assert r.status_code == 400 and "MFA" in r.text


def test_a_code_for_an_approval_refused_before_the_session_is_dropped(site):
    w, c = site
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    b = c.get("/api/backend").json()
    assert c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": START_ROLE}).status_code == 200
    body = {"plan_id": d["plan_id"], "digest": d["digest"], "expected_mode": b["mode"], "server_instance": b["instance"]}
    r = c.post("/api/deploy/approval/submit", json={**body, "fee_confirmed": False, "mfa_code": "777777"})   # 요금 확인 없음 → 세션 전에 거절
    assert r.status_code == 400 and w.sts.calls == []
    ok = c.post("/api/deploy/approval/submit", json={**body, "fee_confirmed": True})
    assert ok.status_code == 200 and w.prompt.calls == 1 and w.sts.calls[0]["TokenCode"] == "123456"   # 거절된 요청의 코드를 다음 승인에 쓰지 않는다


def test_the_screen_sends_and_reads_the_same_mfa_fields_as_the_server():
    """화면(serverGuardApi.ts·useBackendMode.ts)이 서버의 필드 이름 그대로 보내고 읽는다 — 이름이 어긋나면 화면 입력이 조용히 무시되고 터미널이 묻는다."""
    import pathlib
    import re
    front = pathlib.Path(__file__).resolve().parents[3] / "frontend/src"
    ts = (front / "lib/serverGuardApi.ts").read_text(encoding="utf-8")
    hook = (front / "hooks/useBackendMode.ts").read_text(encoding="utf-8")
    assert "mfa_code" in api.DeployApprovalIn.model_fields and "mfa_code" in api.DeployTeardownIn.model_fields
    assert len(re.findall(r"\{ mfa_code: mfaCode \}", ts)) == 2                     # 승인·되돌리기 두 요청 모두
    assert "mfa_on_screen" in api.BackendOut.model_fields and "r.mfa_on_screen === true" in hook
    assert "mfa_needed" in api.DeployTeardownOut.model_fields and "mfa_needed?: boolean" in ts
    pattern = (front / "lib/mfaCode.ts").read_text(encoding="utf-8")
    assert "/^[0-9]{6}$/" in pattern and wb.valid_mfa_code("123456") and not wb.valid_mfa_code("１２３４５６")


# ---- #230 리뷰: 검증 오류(422)가 MFA 코드·요청 값을 되돌려 보내지 않는다 ----
@pytest.mark.parametrize("path", ["/api/deploy/approval/submit", "/api/deploy/teardown"])
@pytest.mark.parametrize("body", [
    {"plan_id": "p", "mfa_code": 987654},                         # 숫자(리뷰가 짚은 꼴)
    {"plan_id": "p", "mfa_code": [987654]},                       # 배열
    {"plan_id": "p", "mfa_code": {"code": "987654"}},             # 객체
    {"mfa_code": "987654"},                                       # 다른 필수 필드가 빠지면 pydantic은 본문 전체를 input으로 싣는다
    {"plan_id": "p", "fee_confirmed": "zz", "mfa_code": "987654", "expected_mode": ["987654"]},
])
def test_no_error_response_echoes_the_mfa_code(site, path, body):
    _, c = site
    r = c.post(path, json=body)
    assert r.status_code in (400, 404, 409, 422) and "987654" not in r.text, r.text


def test_a_numeric_code_is_refused_like_any_malformed_code(site):
    w, c = site
    r = approve(c, mfa_code=123456)["response"]
    assert r.status_code == 400 and "6자리" in r.text and "123456" not in r.text and w.sts.calls == []


def test_validation_errors_never_echo_request_values_anywhere(site):
    """전체 규칙: 422 응답에는 어느 엔드포인트든 입력값을 싣지 않는다(역할 ARN의 계정 번호 등)."""
    _, c = site
    r = c.post("/api/deploy/aws/connect", json={"role_arn": START_ROLE})          # plan_id 없음 → 본문 전체가 input이 되는 꼴
    assert r.status_code == 422 and ACCT not in r.text and "plan_id" in r.text     # 어느 필드가 틀렸는지는 그대로 알린다



# ---- 연결 확인: 「연결됨」은 실제 AWS를 읽어 본 결과다(읽기만, MFA 없이) ----
def _prepared(c):
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    return c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()


def test_connecting_runs_the_read_only_check_and_a_failure_keeps_it_disconnected(site, conn_check):
    w, c = site
    d = _prepared(c)
    conn_check.result[3] = {"key": "role", "label": "시작용 역할", "status": "fail", "detail": "역할이 없어요", "help": "설정 마법사", "link": "https://console.aws.amazon.com/iam/home#/roles"}
    r = c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "use_server_role": True})
    assert r.status_code == 200 and r.json()["connected"] is False and conn_check.calls == 1
    assert [x["status"] for x in r.json()["checks"]][3] == "fail" and r.json()["checks"][3]["link"].startswith("https://console.aws.amazon.com/")
    b = c.get("/api/backend").json()
    blocked = c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                          "expected_mode": b["mode"], "server_instance": b["instance"], "mfa_code": "123456"})
    assert blocked.status_code == 400 and "연결" in blocked.json()["detail"] and w.sts.calls == []                # 연결 안 됨 → 승인도 막힌다(MFA·역할 맡기 없음)
    conn_check.result[3]["status"] = "ok"
    ok = c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "use_server_role": True})
    assert ok.json()["connected"] is True and conn_check.calls == 2


def test_a_pasted_arn_goes_through_the_same_check(site, conn_check):
    _, c = site
    d = _prepared(c)
    conn_check.result[0]["status"] = "fail"
    r = c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": START_ROLE})
    assert r.status_code == 200 and r.json()["connected"] is False and conn_check.calls == 1


def test_unchecked_items_do_not_block_but_are_shown(site, conn_check):
    _, c = site
    d = _prepared(c)
    conn_check.result.append({"key": "mfa", "label": "MFA 장치", "status": "unchecked", "detail": "승인할 때 AWS가 확인해요", "help": None, "link": None})
    r = c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "use_server_role": True}).json()
    assert r["connected"] is True and r["checks"][-1]["status"] == "unchecked"


class _ClientError(Exception):
    pass


def _client_error(code):
    from botocore.exceptions import ClientError
    return ClientError({"Error": {"Code": code, "Message": f"x {ACCT}"}}, "Op")


class FakeAwsSession:
    """연결 확인용 가짜 boto3 세션: 읽기 호출만 답하고 그 밖의 호출은 시험을 실패시킨다."""

    def __init__(self, *, account=ACCT, user="sg-tester", sts_error=None, role_error=None, policies=("sg-start-v03",), profile_missing=False,
                 document=None, managed=(), managed_error=None, truncated=False):
        self.calls: list[str] = []
        self.account, self.user, self.sts_error, self.role_error, self.policies = account, user, sts_error, role_error, list(policies)
        self.profile_missing = profile_missing
        self.document = document if document is not None else _repo_start_policy()     # 기본은 저장소 정책 그대로
        self.managed, self.managed_error, self.truncated = list(managed), managed_error, truncated

    def __call__(self, *args, profile_name=None, region_name=None, **kw):
        if self.profile_missing:
            from botocore.exceptions import ProfileNotFound
            raise ProfileNotFound(profile=profile_name)
        self.profile, self.region = profile_name, region_name
        return self

    def client(self, name, **kw):
        outer = self

        class C:
            def get_caller_identity(self):
                outer.calls.append("sts:GetCallerIdentity")
                if outer.sts_error:
                    raise outer.sts_error
                return {"Account": outer.account, "Arn": f"arn:aws:iam::{outer.account}:user/{outer.user}"}

            def list_role_policies(self, RoleName, **kw):
                outer.calls.append(f"iam:ListRolePolicies:{RoleName}")
                if outer.role_error:
                    raise outer.role_error
                return {"PolicyNames": outer.policies, "IsTruncated": outer.truncated}

            def get_role_policy(self, RoleName, PolicyName):
                outer.calls.append(f"iam:GetRolePolicy:{RoleName}/{PolicyName}")
                if PolicyName not in outer.policies:
                    raise _client_error("NoSuchEntity")
                return {"RoleName": RoleName, "PolicyName": PolicyName, "PolicyDocument": outer.document}

            def list_attached_role_policies(self, RoleName, **kw):
                outer.calls.append(f"iam:ListAttachedRolePolicies:{RoleName}")
                if outer.managed_error:
                    raise outer.managed_error
                return {"AttachedPolicies": [{"PolicyName": n, "PolicyArn": f"arn:aws:iam::aws:policy/{n}"} for n in outer.managed], "IsTruncated": False}

            def __getattr__(self, attr):
                raise AssertionError(f"읽기 확인 밖의 호출: {name}.{attr}")
        return C()


def _repo_start_policy():
    from server_guard.l2_start_policy_check import DEFAULT_POLICY
    return json.loads(DEFAULT_POLICY.read_text(encoding="utf-8"))


def _widened_policy():
    doc = _repo_start_policy()
    doc["Statement"] = list(doc["Statement"]) + [{"Sid": "Extra", "Effect": "Allow", "Action": "*", "Resource": "*"}]
    return doc


def _real_check(monkeypatch, fake):
    import importlib
    real = importlib.import_module("server_guard.web_backend").__dict__["_start_connection_check_impl"]
    monkeypatch.setattr(aws.boto3, "Session", fake)
    config = aws.start_config_from_env(start_env(pathlib_tmp()))
    return {c["key"]: c for c in real(config)}


def pathlib_tmp():
    import tempfile, pathlib
    return pathlib.Path(tempfile.mkdtemp(prefix="sg-conn-"))


def test_the_real_check_reads_identity_and_role_policies_only(monkeypatch):
    fake = FakeAwsSession()
    checks = _real_check(monkeypatch, fake)
    assert {k: v["status"] for k, v in checks.items()} == {"credentials": "ok", "account": "ok", "tester": "ok", "role": "ok",
                                                          "boundary": "unchecked", "mfa": "unchecked"}
    assert fake.calls == ["sts:GetCallerIdentity", "iam:ListRolePolicies:sg-start-test", "iam:GetRolePolicy:sg-start-test/sg-start-v03",
                          "iam:ListRolePolicies:sg-start-test", "iam:ListAttachedRolePolicies:sg-start-test"]   # 읽기만(역할 맡기·쓰기 없음)
    assert fake.profile == "sg-tester" and fake.region == "ap-southeast-2"
    assert ACCT not in repr(checks)


@pytest.mark.parametrize("fake,key,word", [
    (lambda: FakeAwsSession(account="999999999999"), "account", "다른 계정"),
    (lambda: FakeAwsSession(user="someone"), "tester", "sg-tester"),
    (lambda: FakeAwsSession(role_error=_client_error("NoSuchEntity")), "role", "없어요"),
    (lambda: FakeAwsSession(role_error=_client_error("AccessDenied")), "role", "CFN템플릿-시작용-v01.json"),
    (lambda: FakeAwsSession(policies=("other",)), "role", "sg-start-v03"),
    (lambda: FakeAwsSession(sts_error=_client_error("InvalidClientTokenId")), "credentials", "aws configure --profile sg-tester"),
    (lambda: FakeAwsSession(profile_missing=True), "credentials", "aws configure --profile sg-tester"),
    # #233 리뷰: 이름만 같고 내용·추가 정책이 다르면 연결하지 않는다(시작 시험 가이드 2-4의 합격 조건과 같게)
    (lambda: FakeAwsSession(document=_widened_policy()), "role", "저장소 정책과 달라요"),
    (lambda: FakeAwsSession(policies=("sg-start-v03", "extra-admin")), "role", "extra-admin"),
    (lambda: FakeAwsSession(managed=("AdministratorAccess",)), "role", "AdministratorAccess"),
    (lambda: FakeAwsSession(managed_error=_client_error("AccessDenied")), "role", "확인하지 못했"),
    (lambda: FakeAwsSession(truncated=True), "role", "확인하지 못했"),
])
def test_each_failure_says_what_to_do_without_account_numbers(monkeypatch, fake, key, word):
    checks = _real_check(monkeypatch, fake())
    assert checks[key]["status"] == "fail" and word in (checks[key]["detail"] + (checks[key]["help"] or ""))
    assert ACCT not in repr(checks) and "999999999999" not in repr(checks)
    if key in ("credentials", "account"):                                    # 앞 단계가 막히면 뒤 단계는 읽지 않는다
        assert checks["role"]["status"] == "unchecked"


@pytest.mark.parametrize("fake,link", [
    (lambda: FakeAwsSession(role_error=_client_error("NoSuchEntity")), "create"),   # 역할이 없다 → 새 스택 화면
    (lambda: FakeAwsSession(role_error=_client_error("AccessDenied")), "iam"),      # 읽지 못했다 → IAM에서 고정 이름이 있는지부터(셋 다 없으면 새 스택)
])
def test_missing_role_help_leads_with_the_console_upload_not_an_admin_cli(monkeypatch, fake, link):
    """역할이 없거나 읽히지 않으면 안내는 **콘솔에서 템플릿 파일 업로드**가 먼저다(관리자 CLI 키 없이, 관리자 콘솔 로그인 한 번) — 2026-12-04 소유자 지적
    「관리자 cli를 사용할거면 굳이 이것을 사용할 이유가 없잖아」. 마법사는 대안으로만. 안내의 파일·스택 이름·리전은 마법사가 쓰는 값과 같아야 한다."""
    import pathlib, re
    REPO = pathlib.Path(__file__).resolve().parents[3]
    role = _real_check(monkeypatch, fake())["role"]
    help_text = role["help"]
    setup = (REPO / "scripts" / "web_aws_setup.sh").read_text(encoding="utf-8")
    template = re.search(r'^TEMPLATE="\$\{ROOT\}/(.+?)"', setup, re.M).group(1)
    stack = re.search(r'^STACK="(.+?)"', setup, re.M).group(1)
    region = re.search(r'^REGION="(.+?)"', setup, re.M).group(1)
    assert (REPO / template).is_file()
    assert help_text.index("템플릿 파일 업로드") < help_text.index("web_aws_setup.sh")   # 콘솔 경로가 먼저, 마법사는 뒤(대안)
    assert template in help_text and stack in help_text and region in help_text
    assert "관리자 CLI 키는 필요 없어요" in help_text and "**" not in help_text       # 화면은 글자 그대로 보여 준다(마크다운 아님)
    expected = {"create": f"https://{region}.console.aws.amazon.com/cloudformation/home?region={region}#/stacks/create",
                "iam": "https://console.aws.amazon.com/iam/home#/roles"}[link]
    assert role["link"] == expected
    assert ACCT not in repr(role)


def test_access_denied_sends_to_a_new_stack_only_when_all_fixed_names_are_absent(monkeypatch):
    """#241 리뷰(1·2차): 읽지 못함(AccessDenied)은 역할이 없을 수도, 테스터 권한만 빠졌을 수도, 손으로 만든 역할이 있을 수도 있다 — 스택 유무로는
    못 가른다. 템플릿이 만드는 고정 이름 셋이 **모두 없을 때만** 새 스택, 하나라도 있으면 이름 충돌을 알린다."""
    help_text = _real_check(monkeypatch, FakeAwsSession(role_error=_client_error("AccessDenied")))["role"]["help"]
    for name in ("sg-start-test", "sg-start-boundary", "sg-start-tester"):
        assert name in help_text[:help_text.index("셋 다 없으면")]                # 이름을 먼저 확인하게 한 뒤에만
    assert help_text.index("셋 다 없으면") < help_text.index("템플릿 파일 업로드") < help_text.index("하나라도 있으면 새 스택은 이름이 겹쳐 실패")


@pytest.mark.parametrize("fake", [
    lambda: FakeAwsSession(policies=("other",)),                       # 역할은 있는데 시작용 정책이 없다
    lambda: FakeAwsSession(truncated=True),                            # 역할은 있는데 끝까지 확인하지 못했다
    lambda: FakeAwsSession(managed_error=_client_error("AccessDenied")),
    lambda: FakeAwsSession(document=_widened_policy()),                # 역할은 있는데 정책 본문이 다르다(#241 리뷰 3차)
    lambda: FakeAwsSession(policies=("sg-start-v03", "extra-admin")),  # 다른 인라인 정책이 더 붙어 있다
    lambda: FakeAwsSession(managed=("AdministratorAccess",)),          # 관리형 정책이 붙어 있다
])
def test_an_existing_role_is_never_sent_to_create_a_new_stack(monkeypatch, fake):
    """#241 리뷰: 역할이 이미 있으면 같은 이름을 만드는 새 스택은 실패한다 — 역할 화면·기존 스택의 드리프트로 보낸다."""
    role = _real_check(monkeypatch, fake())["role"]
    assert role["link"] == "https://console.aws.amazon.com/iam/home#/roles"
    assert "이름이 겹쳐 실패" in role["help"] and "템플릿 파일 업로드" not in role["help"] and "드리프트" in role["help"]
    assert "고치지 말고" in role["help"] and "인라인 정책 sg-start-v03만" not in role["help"]   # #241 리뷰 2차: 손으로 정책만 붙이라고 하지 않는다(신뢰 정책은 연결 확인이 읽지 않음)


def test_no_role_failure_ever_tells_to_hand_fix_the_role(monkeypatch):
    """불변 조건(#241 리뷰 2·3차): 역할 칸이 실패하는 **모든** 경우에서, 안내는 ① 새 스택(역할 없음) ② 고정 이름 확인 뒤 새 스택(읽지 못함)
    ③ 스택 역할은 드리프트·손으로 만든 역할은 다시 만들기(역할 있음) 셋 중 하나다 — 손으로 정책만 고치라고 하지 않는다(연결 확인은 신뢰 정책을 읽지 않는다)."""
    cases = [FakeAwsSession(role_error=_client_error("NoSuchEntity")), FakeAwsSession(role_error=_client_error("AccessDenied")),
             FakeAwsSession(policies=("other",)), FakeAwsSession(truncated=True), FakeAwsSession(managed_error=_client_error("AccessDenied")),
             FakeAwsSession(document=_widened_policy()), FakeAwsSession(policies=("sg-start-v03", "extra-admin")),
             FakeAwsSession(managed=("AdministratorAccess",))]
    for fake in cases:
        role = _real_check(monkeypatch, fake)["role"]
        assert role["status"] == "fail"
        h = role["help"] or ""
        assert ("셋 다 없으면" in h) or ("고치지 말고" in h and "드리프트" in h) or h.startswith("AWS 콘솔에 관리자로 로그인해"), h
        for banned in ("같게 되돌려 주세요", "인라인 정책 sg-start-v03만", "추가로 붙은 정책은 떼기"):
            assert banned not in h, (banned, h)


def test_a_rejected_mfa_also_points_at_the_trust_policy():
    """#241 리뷰 2차: AWS는 틀린 MFA와 신뢰 정책 불일치를 같은 AccessDenied로 준다 — 새 코드도 계속 거절되면 신뢰 정책을 보라고 한다."""
    from server_guard.web_backend import MFA_REJECTED_MESSAGE
    assert MFA_REJECTED_MESSAGE.startswith("MFA 코드가 맞지 않거나 이미 쓴 코드예요") and "신뢰 정책" in MFA_REJECTED_MESSAGE


def test_a_changed_role_points_to_the_role_page_not_a_new_stack(monkeypatch):
    """이미 있는 역할의 정책이 다르면 새 스택을 만들 일이 아니다 — 역할 화면으로 보낸다."""
    role = _real_check(monkeypatch, FakeAwsSession(document=_widened_policy()))["role"]
    assert role["link"] == "https://console.aws.amazon.com/iam/home#/roles" and "템플릿 파일 업로드" not in role["help"]


def test_the_deploy_page_leads_with_the_console_before_any_check():
    """#241 리뷰: 연결 확인을 누르기 전에 먼저 읽는 준비 단계·설명도 콘솔 경로가 먼저다(마법사는 대안)."""
    import pathlib
    page = (pathlib.Path(__file__).resolve().parents[3] / "frontend/src/legacy/pages/Deploy/DeployPage.tsx").read_text(encoding="utf-8")
    assert "설정 마법사)'" not in page and "AWS 콘솔에서 템플릿)'" in page
    desc = page[page.index("서버를 켤 때 정한 역할이에요"):]
    desc = desc[:desc.index("</p>")]
    assert desc.index("템플릿 파일 업로드") < desc.index("web_aws_setup.sh") and "sg-start-permissions" in desc
    assert "CFN템플릿-시작용-v01.json" in desc and "관리자 CLI 키는 필요 없어요" in desc


def test_console_link_falls_back_for_an_unexpected_region():
    from server_guard.web_backend import stack_console_link
    assert stack_console_link("ap-southeast-2").startswith("https://ap-southeast-2.console.aws.amazon.com/")
    for bad in ("", "evil.example.com/x", "ap-southeast-2#", "AP-SOUTHEAST-2"):
        assert stack_console_link(bad) == "https://console.aws.amazon.com/cloudformation/home#/stacks/create"


def test_the_screen_reads_the_same_connection_check_fields_as_the_server():
    """DEC-022: 연결 확인 항목의 필드 이름·상태 값이 서버 모델과 화면 타입에서 같다 — 어긋나면 화면이 「연결됨」만 보고 실패 항목을 숨긴다."""
    import pathlib, re, typing
    ts = (pathlib.Path(__file__).resolve().parents[3] / "frontend/src/lib/serverGuardApi.ts").read_text(encoding="utf-8")
    block = ts[ts.index("export type ConnectCheck"):ts.index("export type AwsConnectResponse")]
    server = set(typing.get_args(api.ConnectCheckOut.model_fields["status"].annotation))
    screen = set(re.findall(r"'([a-z]+)'", block[block.index("status:"):block.index("\n", block.index("status:"))]))
    assert server == screen == {"ok", "fail", "unchecked"}
    assert {f for f in api.ConnectCheckOut.model_fields} <= set(re.findall(r"^  (\w+)\??:", block, re.M))
    assert "checks?: ConnectCheck[]" in ts and "checks" in api.DeployAwsConnectOut.model_fields
    actions = (pathlib.Path(__file__).resolve().parents[3] / "frontend/src/legacy/pages/Deploy/deployActions.ts").read_text(encoding="utf-8")
    assert actions.count("connected: result.connected === true") == 2         # 서버가 준 연결 여부를 그대로 쓴다(성공 응답 = 연결됨이 아니다)


# ---- 세션 태그가 시작용 역할의 신뢰 정책을 통과하는가(2026-12-04 실제 AWS 첫 시연에서 발견) ----
def _trust_tag_pattern() -> str:
    """템플릿(`CFN템플릿-시작용-v01.json`)의 시작용 역할 신뢰 정책이 세션 태그 `provision-id`에 요구하는 모양 — 저장소 파일에서 그대로 읽는다."""
    import pathlib
    tpl = json.loads((pathlib.Path(__file__).resolve().parents[3] / "docs/02_technical-design/policies/CFN템플릿-시작용-v01.json").read_text(encoding="utf-8"))
    stmts = tpl["Resources"]["StartRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    tag = next(s for s in stmts if s["Action"] == "sts:TagSession")
    return tag["Condition"]["StringLike"]["aws:RequestTag/provision-id"]


def test_web_session_tags_satisfy_the_start_role_trust_policy(site):
    """실제 AWS에서는 신뢰 정책이 `provision-id`를 `plan-start-check-*`로만 허용해, 웹의 `plan-<프로젝트>-…` 태그로는 역할을 맡지 못하고
    AccessDenied(화면에는 MFA 거절)가 났다(12-04 13:33·13:34·13:49 시작 기록 `MfaRejected` 3건). 실제 배포 모드의 계획 ID는 이 모양이어야 한다."""
    import fnmatch
    w, c = site
    out = approve(c, mfa_code="123456")
    assert out["response"].status_code == 200, out["response"].text
    plan_id = out["plan"]["plan_id"]
    pattern = _trust_tag_pattern()
    assert pattern == "plan-start-check-*"
    sent = [t["Value"] for call in w.sts.calls for t in call.get("Tags", []) if t["Key"] == "provision-id"]
    assert sent and all(fnmatch.fnmatchcase(v, pattern) for v in sent), sent
    assert plan_id in sent and all(r.tags.get("provision-id") == plan_id for r in mine(w.fake, plan_id))   # 자원 태그 = 세션 태그(정책 v03 조건)
    assert mine(w.fake, plan_id)


def test_the_plan_prefix_does_not_change_resource_names(site):
    """접두어는 계획 ID(=`provision-id` 태그)에만 붙는다 — 자원 이름(`sg-<프로젝트>-ssm-role…`)은 정책 v03의 이름 조건 그대로."""
    w, c = site
    a = c.post("/api/analyze/upload", files=UPLOAD).json()
    d = c.post("/api/design/prepare", json={"profile": a["profile"], "design_text": a["design_text"]}).json()
    assert d["plan_id"].startswith("plan-start-check-shop-")
    names = {s["kind"]: s["name"] for s in d["specs"] if s.get("name")}
    assert names["role"].startswith("sg-shop-ssm-role") and "start-check" not in names["role"]
