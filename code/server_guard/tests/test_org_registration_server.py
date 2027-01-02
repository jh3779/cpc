"""기관 연결 등록 API를 서버에 붙이는 조건(`org_registration_server`). 공용 DB는 SQLite 파일이고 GitHub·AWS는 가짜다."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("boto3")

import test_org_aws_check as aws  # noqa: E402
from server_guard import api, broker_sts, org_members as om, org_registration as reg, org_registration_server as server, web_auth as wa  # noqa: E402
from server_guard.audit import AuditLogCorrupt, FileAuditLog  # noqa: E402
from server_guard.db import ENV_DB, Database  # noqa: E402
from test_broker_sts import values  # noqa: E402,F401
from test_db import db, empty  # noqa: E402,F401
from test_org_registration import ACCT, PASSED, _arns  # noqa: E402
from test_web_auth import A, B, browser, login, site  # noqa: E402,F401

ORG, OTHER_ORG = "inst_aaaa1111", "inst_bbbb2222"
BOSS, LEFT, STUDENT, ELSEWHERE = "mem_boss0001", "mem_left0002", "mem_stud0003", "mem_else0004"
OURS = f"/api/org/{ORG}/aws-connections"


def _people(database):
    """`ORG`의 담당자·나간 교육생·교육생과, 다른 기관의 담당자."""
    with database.transaction() as tx:
        for org in (ORG, OTHER_ORG):
            tx.insert("institutions", institution_id=org, name=org)
        for member, org, github_id, role, status in (
                (BOSS, ORG, A[0], om.MANAGER, "active"), (LEFT, ORG, 9001, om.STUDENT, "inactive"),
                (STUDENT, ORG, 9002, om.STUDENT, "active"), (ELSEWHERE, OTHER_ORG, B[0], om.MANAGER, "active")):
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
            tx.insert("members", member_id=member, institution_id=org, github_id=github_id, role=role, status=status, membership_version=1)


# ---- 발급한 owner ID ----

def test_owner_ids_are_every_member_ever_issued_in_that_institution(db):  # noqa: F811
    _people(db)
    owners = server.SharedOwnerIds(db)
    assert owners.issued_owner_ids(ORG) == {BOSS, LEFT, STUDENT}                 # 나간 사람이 만든 자원도 남아 있을 수 있다
    assert owners.issued_owner_ids(OTHER_ORG) == {ELSEWHERE}
    assert owners.issued_owner_ids("inst_none0000") == owners.issued_owner_ids(ORG + " ") == frozenset()


def test_unreadable_owner_ids_are_an_error_not_an_empty_set(empty):  # noqa: F811
    with pytest.raises(Exception):
        server.SharedOwnerIds(empty).issued_owner_ids(ORG)


# ---- 붙이는 조건 ----

@pytest.fixture
def broker(values, tmp_path):  # noqa: F811
    path = tmp_path / "broker.json"
    path.write_text(json.dumps(values))
    path.chmod(0o600)
    return path


@pytest.fixture
def shared(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'cpc.db'}")
    database.initialize_schema()
    _people(database)
    return database, f"sqlite:///{tmp_path / 'cpc.db'}", tmp_path / "login" / "web.db"


def _router(broker, shared, **over):
    env = {server.ENV_BROKER: str(broker), ENV_DB: shared[1], wa.ENV_WEB_DB: str(shared[2]), **over}
    members = om.from_env(env)
    return server.from_env(env, auth=api.AUTH, manages=members.manages if members else None)


def test_it_is_attached_only_when_everything_is_set(site, broker, shared, monkeypatch):  # noqa: F811
    assert _router(broker, shared) is not None
    assert _router("", shared) is _router("  ", shared) is _router(broker, shared, **{ENV_DB: ""}) is None
    monkeypatch.setattr(api, "AUTH", wa.WebAuth(enabled=False))
    assert _router(broker, shared) is None


def test_a_wrong_broker_file_stops_the_server_instead_of_hiding_the_routes(site, broker, shared):  # noqa: F811
    broker.chmod(0o644)
    with pytest.raises(broker_sts.BrokerIdentityError):
        _router(broker, shared)
    with pytest.raises(broker_sts.BrokerIdentityError):
        _router(broker.with_name("missing.json"), shared)


def test_the_changes_are_recorded_next_to_the_login_database(site, broker, shared, tmp_path):  # noqa: F811
    assert _router(broker, shared) is not None and not (tmp_path / "state").exists()
    FileAuditLog(shared[2].parent / om.AUDIT_FILE, lambda: datetime.now(timezone.utc)).append("org_changed", code="kept")
    assert _router(broker, shared, **{om.ENV_STATE_DIR: str(tmp_path / "state")}) is not None and (tmp_path / "state").is_dir()   # 등록 명령과 같은 폴더
    (shared[2].parent / om.AUDIT_FILE).write_text("{broken\n")
    with pytest.raises(AuditLogCorrupt):
        _router(broker, shared)


def test_without_a_place_for_the_record_the_server_says_which_setting_is_needed(site, broker, shared):  # noqa: F811
    with pytest.raises(RuntimeError, match=wa.ENV_WEB_DB):
        _router(broker, shared, **{wa.ENV_WEB_DB: ""})


def test_a_record_that_cannot_be_written_stops_the_server(site, broker, shared):  # noqa: F811
    path = shared[2].parent / om.AUDIT_FILE
    path.parent.mkdir(exist_ok=True)
    log = FileAuditLog(path, lambda: datetime.now(timezone.utc))
    log.append("org_changed", code="kept")
    before = path.read_bytes()
    assert _router(broker, shared) is not None and path.read_bytes() == before   # 확인하느라 바꾸지 않는다
    path.chmod(0o400)
    with pytest.raises(PermissionError):
        _router(broker, shared)


def test_the_first_manager_is_recorded_in_the_same_file_as_the_server(site, broker, shared):  # noqa: F811
    """배포 점검표의 첫 담당자 등록: 그 명령에만 로그인 DB의 폴더를 `SERVER_GUARD_WEB_STATE_DIR`로 준다."""
    env = {ENV_DB: shared[1], om.ENV_STATE_DIR: str(shared[2].parent)}
    assert om.main(["register", "--github-id", "9100", "--name", "first"], env, lookup=lambda _: "someone", ask=lambda _: "y") == 0
    path = shared[2].parent / om.AUDIT_FILE
    enrolled = path.read_bytes()
    assert enrolled and _router(broker, shared) is not None
    assert path.read_bytes() == enrolled and [p.name for p in path.parent.glob("*.jsonl")] == [om.AUDIT_FILE]


def test_making_the_router_does_not_ask_aws(site, broker, shared, monkeypatch):  # noqa: F811
    monkeypatch.setattr(broker_sts, "broker_sts_client", lambda *_: pytest.fail("서버를 켤 때 브로커 자격을 받았다"))
    assert _router(broker, shared) is not None


# ---- 붙인 서버 ----

@pytest.fixture
def web(site, broker, shared, monkeypatch):  # noqa: F811
    others = [r for r in api.app.router.routes if "aws-connections" not in getattr(r, "path", "")]
    monkeypatch.setattr(api.app.router, "routes", others)
    api.app.include_router(_router(broker, shared))
    return site[0], shared[0], FileAuditLog(shared[2].parent / om.AUDIT_FILE, lambda: datetime.now(timezone.utc))


def _signed_in(gh, user):
    client = browser()
    login(client, gh, user)
    return client


def _register(client):
    waiting = client.post(OURS, json={}).json()
    body = {"region": "ap-northeast-2", **{f"{p}_role_arn": arn for p, arn in _arns().items()}}
    return waiting, client.post(f"{OURS}/{waiting['connection_id']}/register", json=body)


def test_the_manager_registers_an_account_and_it_is_stored(web, values, monkeypatch):  # noqa: F811
    gh, database, log = web
    seen, made = [], []
    monkeypatch.setattr(broker_sts, "broker_sts_client", lambda identity: made.append(identity.role_arn) or aws.FakeSts())

    def check(account, **kwargs):
        seen.append(kwargs)
        kwargs["sts"].assume_role(RoleArn=account.read_role_arn, RoleSessionName="x", DurationSeconds=900, ExternalId=account.external_id)
        return PASSED
    monkeypatch.setattr(reg, "check_connection", check)
    client = _signed_in(gh, A)
    waiting, done = _register(client)
    assert waiting["stack_parameters"]["BrokerPrincipalArn"] == values["role_arn"]
    assert done.status_code == 200 and done.json()["ok"] is True and done.json()["connection"]["state"] == "usable"
    assert seen[0]["issued_owner_ids"] == {BOSS, LEFT, STUDENT} and seen[0]["broker_principal_arn"] == values["role_arn"]
    assert made == [values["role_arn"]]
    with database.transaction() as tx:
        row = tx.one("SELECT institution_id, account_ref, check_result FROM cloud_accounts")
    assert (row["institution_id"], row["account_ref"], row["check_result"]) == (ORG, ACCT, "passed")
    assert ACCT not in client.get(OURS).text
    assert client.post(f"{OURS}/{waiting['connection_id']}/disconnect").json()["state"] == "disconnected"
    assert log.has_event("org_changed", request_id="") is False                  # 파일을 다시 읽는다
    assert [(e["code"], e["details"]["actor_id"], e["details"]["connection_id"]) for e in log.entries] == [
        (code, BOSS, waiting["connection_id"]) for code in (
            "connection_opened", "connection_check_started", "connection_check_passed", "connection_registered", "connection_disconnected")]


def test_the_deploy_check_sees_a_new_line_only_for_a_newly_opened_connection(web):
    """배포 점검표 3-5절 4번: 새 기관에서 연 연결은 새 줄을 남긴다. 기다리는 연결이 있으면 그대로 나와 남지 않으므로 기관을 새로 쓴다."""
    client, path = _signed_in(web[0], A), web[2].path

    def opened():
        before = len(path.read_text().splitlines()) if path.exists() else 0
        number = client.post(OURS, json={}).json()["connection_id"]
        return number, [(e["code"], e["details"]["connection_id"]) for e in map(json.loads, path.read_text().splitlines()[before:])]
    first, lines = opened()
    assert lines == [("connection_opened", first)]
    assert opened() == (first, [])
    assert client.post(f"{OURS}/{first}/disconnect").status_code == 200
    second, lines = opened()
    assert second != first and lines == [("connection_opened", second)]


def test_only_a_current_manager_of_that_institution_gets_in(web):
    gh, database, _ = web
    assert browser().get(OURS).status_code == 401
    assert _signed_in(gh, B).get(OURS).status_code == 404                        # 다른 기관의 담당자
    client = _signed_in(gh, A)
    assert client.get(OURS).json() == {"connections": []}
    with database.transaction() as tx:
        tx.execute("UPDATE members SET role = ? WHERE member_id = ?", (om.STUDENT, BOSS))
    assert client.get(OURS).status_code == 404 and client.post(OURS, json={}).status_code == 404


def test_a_failing_broker_leaves_the_connection_waiting_and_says_nothing_about_it(web, monkeypatch, caplog):
    def broken(_identity):
        raise broker_sts.BrokerIdentityError("자격 도우미가 실패했다(종료 코드 1)")
    monkeypatch.setattr(broker_sts, "broker_sts_client", broken)
    client = _signed_in(web[0], A)
    waiting, answer = _register(client)
    assert answer.status_code == 503 and "도우미" not in answer.text and "도우미" not in caplog.text
    assert client.get(f"{OURS}/{waiting['connection_id']}").json()["state"] == "pending"


# ---- 실제 시작 ----

def test_the_started_server_has_the_routes_only_with_the_broker_file(broker, shared, tmp_path):
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(tmp_path),
           wa.ENV_AUTH: "github", wa.ENV_CLIENT_ID: "Iv1.testclient", wa.ENV_CLIENT_SECRET: "x", wa.ENV_ALLOWED: str(A[0]),
           wa.ENV_PUBLIC_URL: "http://127.0.0.1:5173", wa.ENV_WEB_DB: str(tmp_path / "web.db"), ENV_DB: shared[1]}
    code = "from server_guard import api; print(sum('aws-connections' in getattr(r, 'path', '') for r in api.app.routes))"

    def routes(**over):
        done = subprocess.run([sys.executable, "-c", code], env=env | over, cwd=tmp_path, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return int(done.stdout)
    assert routes() == 0
    assert routes(**{server.ENV_BROKER: str(broker)}) == 7
    assert routes(**{server.ENV_BROKER: str(broker), ENV_DB: ""}) == 0
