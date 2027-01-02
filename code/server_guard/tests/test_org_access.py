"""기관 조회 라우트 — 실제 로그인 세션을 거친다(GitHub는 가짜, AWS 호출 없음)."""
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("boto3")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, org_access as oa  # noqa: E402
from server_guard.web_auth import SESSION_COOKIE  # noqa: E402
from test_web_auth import A, B, browser, login, site  # noqa: E402,F401

ORG, OTHER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
TEAM, EVENT = "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444"
ACCOUNT, EXTERNAL = "111122223333", "external-id-for-tests"
PLAN = "plan-org-a"


@pytest.fixture
def org(site, tmp_path, monkeypatch):
    gh, web_db = site
    store = oa.OrgStore(tmp_path / "org.db")
    store.init()
    for ref in (ORG, OTHER):
        store.connect(ref, ACCOUNT, "cpc-", EXTERNAL, "org-setup-v08", "ap-northeast-2")
    store.set_member(ORG, str(A[0]), "admin", True)
    store.set_member(OTHER, str(B[0]), "member", True)
    store.add_plan(ORG, PLAN)
    hook = []

    def rows_for(plan_id):
        for act in hook:
            act()
        return api._org_plan_rows(plan_id)

    monkeypatch.setattr(api.app.router, "routes", list(api.app.router.routes))
    monkeypatch.setattr(api.app, "user_middleware", list(api.app.user_middleware))
    monkeypatch.setattr(api.app, "middleware_stack", None)             # 앞선 시험이 앱을 이미 띄웠다
    assert oa.install(api.app, auth=api.AUTH, mode="engine", rows_for=rows_for, env={oa.ENV_DB: str(store.path)})
    return store, gh, web_db, hook


def signed_in(gh, user):
    client = browser()
    login(client, gh, user)
    return client


def test_a_member_reads_all_pages_of_the_org_plan(org):
    _, gh, _, _ = org
    response = signed_in(gh, A).get(f"/api/org/plans/{PLAN}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["orgId"] == ORG and len(body["rows"]) == len(api._org_plan_rows(PLAN)) > oa.PAGE_SIZE
    assert response.headers["cache-control"] == "no-store"
    assert ACCOUNT not in response.text and EXTERNAL not in response.text


def test_other_organizations_unknown_plans_and_anonymous_get_nothing(org):
    _, gh, _, _ = org
    outsider = signed_in(gh, B)
    assert outsider.get(f"/api/org/plans/{PLAN}").status_code == 404
    assert signed_in(gh, A).get("/api/org/plans/plan-nobody").status_code == 404
    assert browser().get(f"/api/org/plans/{PLAN}").status_code == 401


@pytest.mark.parametrize("change", ["revoke", "disconnect", "reconnect", "logout", "expire"])
def test_a_change_while_reading_blocks_the_whole_answer(org, change):
    store, gh, web_db, hook = org
    client = signed_in(gh, A)
    token = client.cookies.get(SESSION_COOKIE)
    pages = []

    def happen():
        pages.append(1)
        if len(pages) != 2:                                        # 첫 쪽을 읽은 뒤에 바뀐다
            return
        if change == "revoke":
            store.set_member(ORG, str(A[0]), None, False)
        elif change == "disconnect":
            store.disconnect(ORG)
        elif change == "reconnect":
            store.connect(ORG, ACCOUNT, "cpc-", EXTERNAL, "org-setup-v08", "ap-northeast-2")
        elif change == "logout":
            api.AUTH.logout(token)
        else:
            with sqlite3.connect(web_db) as db:
                db.execute("UPDATE sessions SET expires_at=?", ("2000-01-01T00:00:00+00:00",))
    hook.append(happen)
    response = client.get(f"/api/org/plans/{PLAN}")
    assert response.status_code == 403, response.text
    assert "rows" not in response.json()


def test_a_revocation_cannot_commit_while_a_response_holds_the_lease(org):
    store, _, _, _ = org
    expected = store.binding(str(A[0]), ORG, ACCOUNT, PLAN)
    hurried = oa.OrgStore(store.path, timeout=0.2)
    with store.lease(expected, PLAN, lambda: True):
        with pytest.raises(sqlite3.OperationalError):
            hurried.set_member(ORG, str(A[0]), None, False)
    hurried.set_member(ORG, str(A[0]), None, False)
    with pytest.raises(PermissionError):
        with store.lease(expected, PLAN, lambda: True):
            pytest.fail("revoked binding must not be leased")


def test_an_admin_removed_and_added_again_needs_a_newer_history(org):
    store, gh, _, _ = org
    url = f"/api/org/{ORG}/teams/{TEAM}/admin"
    _load(store)
    admin = signed_in(gh, A)
    assert admin.get(url).status_code == 200
    store.set_member(ORG, str(A[0]), None, False)
    store.set_member(ORG, str(A[0]), "admin", True)                 # 다시 넣으면 소속 세대가 바뀐다
    assert admin.get(url).status_code == 403


def test_a_lease_refuses_a_binding_from_an_older_connection(org):
    store, _, _, _ = org
    expected = store.binding(str(A[0]), ORG, ACCOUNT, PLAN)
    store.connect(ORG, ACCOUNT, "cpc-", EXTERNAL, "org-setup-v08", "ap-northeast-2")
    with pytest.raises(PermissionError):
        with store.lease(expected, PLAN, lambda: True):
            pytest.fail("older connection generation must not be leased")


def _history(member=str(A[0])):
    event = {"event_id": EVENT, "subject_org_id": ORG, "team_id": TEAM, "generation": 1, "operation": "admin_replaced",
             "result": "completed", "actor": "human", "actor_org_id": ORG, "actor_id": "55555555-5555-4555-8555-555555555555",
             "source_ref": "ledger:1"}
    return {"events": [event], "targets": [{"source_ref": "ledger:1", "member": member, "active": True}]}


def _load(store, head_event=EVENT):
    store.load_admin(ORG, TEAM, _history())
    store.set_admin_head(ORG, TEAM, 1, head_event, 1)


def test_only_the_verified_current_admin_passes(org):
    store, gh, _, _ = org
    url = f"/api/org/{ORG}/teams/{TEAM}/admin"
    admin = signed_in(gh, A)
    assert admin.get(url).status_code == 404                        # 이력이 없다
    store.load_admin(ORG, TEAM, _history())
    assert admin.get(url).status_code == 404                        # 최신 사건(권한 원본)이 없다
    store.set_admin_head(ORG, TEAM, 1, EVENT, 1)
    assert admin.get(url).json() == {"teamId": TEAM, "generation": 1}
    assert signed_in(gh, B).get(url).status_code == 404             # 다른 기관
    store.set_member(ORG, str(B[0]), "member", True)
    assert signed_in(gh, B).get(url).status_code == 403
    store.set_member(ORG, str(B[0]), "admin", True)
    store.set_admin_head(ORG, TEAM, 1, EVENT, 2)                     # B의 소속 세대와 맞춰도
    assert signed_in(gh, B).get(url).status_code == 403             # 관리자 역할이어도 이 팀 이력의 대상이 아니다
    _load(store, head_event="66666666-6666-4666-8666-666666666666")
    assert admin.get(url).status_code == 503                        # 원본과 이력이 어긋난다
    _load(store)
    store.set_member(ORG, str(A[0]), "member", True)                # 관리자 권한 회수
    assert admin.get(url).status_code == 403
    store.set_admin_head(ORG, TEAM, 1, EVENT, 2)                     # 소속 세대를 맞춰도 역할이 없으면 거부
    assert admin.get(url).status_code == 403


def test_without_the_setting_nothing_is_added_and_wrong_servers_refuse(tmp_path, site):
    before = len(api.app.router.routes)
    assert oa.install(api.app, auth=api.AUTH, mode="engine", rows_for=list, env={}) is False
    assert len(api.app.router.routes) == before
    path = tmp_path / "org.db"
    with pytest.raises(oa.OrgAccessConfigError):
        oa.install(api.app, auth=api.AUTH, mode="engine", rows_for=list, env={oa.ENV_DB: str(path)})   # 파일 없음
    oa.OrgStore(path).init()

    class Off:
        enabled = False
    for auth, mode in ((Off(), "engine"), (api.AUTH, "mock"), (api.AUTH, "aws")):
        with pytest.raises(oa.OrgAccessConfigError):
            oa.install(api.app, auth=auth, mode=mode, rows_for=list, env={oa.ENV_DB: str(path)})


@pytest.mark.parametrize("how", ["same_path", "symlink", "hardlink"])
def test_the_org_db_must_not_be_the_login_db_file(tmp_path, site, monkeypatch, how):
    """자동 리뷰: 같은 파일이면 세션 확인의 쓰기가 계획 조회의 읽기 잠금에 막혀 정상 회원의 조회가 503이 된다."""
    _, web_db = site
    monkeypatch.setattr(api.app.router, "routes", list(api.app.router.routes))   # 거부하지 못해도 다른 시험의 앱을 바꾸지 않는다
    monkeypatch.setattr(api.app, "user_middleware", list(api.app.user_middleware))
    monkeypatch.setattr(api.app, "middleware_stack", None)
    oa.OrgStore(web_db).init()                                        # 표를 갖춰도 같은 파일이면 거부한다
    path = Path(web_db)
    if how == "symlink":
        path = tmp_path / "org-link.db"
        path.symlink_to(web_db)
    elif how == "hardlink":
        path = tmp_path / "org-hard.db"
        os.link(web_db, path)
    before = len(api.app.router.routes), len(api.app.user_middleware)
    with pytest.raises(oa.OrgAccessConfigError, match="다른 파일"):
        oa.install(api.app, auth=api.AUTH, mode="engine", rows_for=list, env={oa.ENV_DB: str(path)})
    assert (len(api.app.router.routes), len(api.app.user_middleware)) == before


def test_operator_commands(tmp_path):
    env = {oa.ENV_DB: str(tmp_path / "org.db"), "SERVER_GUARD_ORG_EXTERNAL_ID": EXTERNAL}
    document = tmp_path / "history.json"
    document.write_text(json.dumps(_history()))
    connect = ["connect", "--org", ORG, "--account", ACCOUNT, "--tag-prefix", "cpc-", "--template", "org-setup-v08", "--region", "ap-northeast-2"]
    for command in (["init"], connect, ["add-plan", "--org", ORG, "--plan", PLAN], ["add-member", "--org", ORG, "--member", "101"],
                    ["load-admin", "--org", ORG, "--team", TEAM, "--file", str(document)],
                    ["set-admin-head", "--org", ORG, "--team", TEAM, "--event", EVENT, "--generation", "1", "--membership-version", "1"],
                    ["revoke-member", "--org", ORG, "--member", "101"],
                    ["disconnect", "--org", ORG]):
        assert oa.main(command, env) == 0, command
    assert oa.main(["add-plan", "--org", OTHER, "--plan", PLAN], env) == 1     # 계획의 기관은 바꾸지 않는다
    assert oa.main(["revoke-member", "--org", ORG, "--member", "404"], env) == 1
    assert oa.main(connect, {oa.ENV_DB: env[oa.ENV_DB]}) == 1                   # External ID 없이 연결하지 않는다
    assert oa.main(["init"], {}) == 2


def _stalled_get(path, token, during):
    """앱을 ASGI로 직접 부른다. 응답 본문의 **바깥** 전송을 붙잡은 채 `during`을 실행하고 놓아 준다."""
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"", "client": ("127.0.0.1", 1),
             "server": ("127.0.0.1", 80), "headers": [(b"host", b"127.0.0.1"), (b"cookie", f"{SESSION_COOKIE}={token}".encode())]}
    sent, result = [], []

    async def scenario():
        sending, release, asked = asyncio.Event(), asyncio.Event(), []

        async def receive():
            if not asked:
                asked.append(True)
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                sending.set()
                await release.wait()
            sent.append(message)
        call = asyncio.create_task(api.app(scope, receive, send))
        await asyncio.wait_for(sending.wait(), 10)
        await asyncio.sleep(0.2)                                       # 안쪽 처리는 끝날 시간
        result.append(await asyncio.to_thread(during))
        release.set()
        await asyncio.wait_for(call, 10)
    asyncio.run(scenario())
    return sent, result[0]


@pytest.mark.parametrize("path", [f"/api/org/plans/{PLAN}", f"/api/org/{ORG}/teams/{TEAM}/admin"])
def test_a_revocation_cannot_complete_while_the_answer_is_still_being_sent(org, path):
    store, gh, _, _ = org
    _load(store)
    token = signed_in(gh, A).cookies.get(SESSION_COOKIE)
    hurried = oa.OrgStore(store.path, timeout=0.3)

    def revoke():
        try:
            hurried.set_member(ORG, str(A[0]), None, False)
            return "committed"
        except sqlite3.OperationalError:
            return "waiting"
    sent, outcome = _stalled_get(path, token, revoke)
    assert outcome == "waiting" and sent[0]["status"] == 200
    assert revoke() == "committed"                                     # 전송이 끝나면 회수가 들어간다
    assert signed_in(gh, A).get(path).status_code in (403, 404)


def test_a_waiting_revocation_is_not_starved_by_new_reads(org):
    store, gh, _, _ = org
    client = signed_in(gh, A)
    first = store.hold()
    done = threading.Event()
    writer = threading.Thread(target=lambda: (store.set_member(ORG, str(A[0]), None, False), done.set()), daemon=True)
    writer.start()
    assert not done.wait(0.3)
    assert client.get(f"/api/org/plans/{PLAN}").status_code == 403     # 회수가 기다리는 동안 새 조회는 받지 않는다
    os.close(first)
    assert done.wait(5)


def test_a_client_that_does_not_read_cannot_hold_the_organization(org, monkeypatch):
    store, gh, _, _ = org
    token = signed_in(gh, A).cookies.get(SESSION_COOKIE)
    monkeypatch.setattr(oa, "SEND_SECONDS", 0.3)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": f"/api/org/plans/{PLAN}", "raw_path": f"/api/org/plans/{PLAN}".encode(), "root_path": "",
             "query_string": b"", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
             "headers": [(b"host", b"127.0.0.1"), (b"cookie", f"{SESSION_COOKIE}={token}".encode())]}

    async def scenario():
        asked = []

        async def receive():
            if not asked:
                asked.append(True)
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                await asyncio.sleep(30)
        with pytest.raises(BaseException):
            await asyncio.wait_for(api.app(scope, receive, send), 10)
    started = time.monotonic()
    asyncio.run(scenario())
    assert time.monotonic() - started < 5                              # 전송 상한이 끊었다(시험의 10초가 아니다)
    oa.OrgStore(store.path, timeout=0.3).set_member(ORG, str(A[0]), None, False)


@pytest.mark.parametrize("path", [f"/api/org/plans/{PLAN}", f"/api/org/{ORG}/teams/{TEAM}/admin"])
def test_the_routes_refuse_when_the_outer_guard_is_missing(org, path):
    store, _, _, _ = org
    _load(store)
    user = SimpleNamespace(github_id=A[0])
    bare = FastAPI()

    @bare.middleware("http")
    async def sign_in(request, call_next):
        request.state.user = user
        return await call_next(request)
    bare.include_router(oa.build_router(store, auth=SimpleNamespace(user_for=lambda _: user), rows_for=api._org_plan_rows))
    assert TestClient(bare).get(path).status_code == 403


def test_a_system_without_posix_file_locks_refuses_the_setting_instead_of_failing_at_import(tmp_path):
    """`fcntl`이 없는 운영체제(Windows)에서는 모듈을 읽을 수 있고, 기관 기능을 켠 경우만 이유를 말하며 시작하지 않는다."""
    script = ("import sys; sys.modules['fcntl'] = None\n"
              "from server_guard import org_access\n"
              "class Auth: enabled = True\n"
              "try:\n"
              "    org_access.install(None, auth=Auth(), mode='engine', rows_for=None, env={org_access.ENV_DB: sys.argv[1]})\n"
              "except org_access.OrgAccessConfigError as exc:\n"
              "    print('refused', exc)\n"
              "print('off', org_access.install(None, auth=Auth(), mode='engine', rows_for=None, env={}))\n")
    db = tmp_path / "org.db"
    db.write_bytes(b"")
    done = subprocess.run([sys.executable, "-c", script, str(db)], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert done.returncode == 0, done.stderr
    assert "refused" in done.stdout and "POSIX" in done.stdout and "off False" in done.stdout


OLD_VERSIONS = pytest.mark.parametrize("old", ["org-setup-v02", "org-setup-v03", "org-setup-v04", "org-setup-v05", "org-setup-v06", "org-setup-v07"])


def _saved_as(store, version):
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE orgs SET template=? WHERE org=?", (version, ORG))


def _org_row(store, org=ORG):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT account_id, tag_prefix, external_id, region, template, connection_version, active FROM orgs WHERE org=?",
                          (org,)).fetchone()


def _upgrade(store, org=ORG):
    return oa.main(["upgrade-template", "--org", org], {oa.ENV_DB: store.path})


@OLD_VERSIONS
def test_a_connection_saved_with_an_older_template_asks_the_operator_to_reconnect(org, old):
    """템플릿 버전이 오르기 전에 저장한 연결은 오류로 끊기지 않고 재연결 안내를 받는다. 회원이 아니면 그 사실도 알 수 없다."""
    store, gh, _, _ = org
    _saved_as(store, old)
    member, outsider = signed_in(gh, A), signed_in(gh, B)
    response = member.get(f"/api/org/plans/{PLAN}")
    assert response.status_code == 503 and "다시 연결" in response.json()["detail"], response.text
    assert ACCOUNT not in response.text and EXTERNAL not in response.text and "rows" not in response.json()
    assert outsider.get(f"/api/org/plans/{PLAN}").status_code == 404
    before = _org_row(store)
    assert _upgrade(store) == 0                                     # README의 전환 절차 — 버전과 연결 세대만 바뀌고 회원·계획은 그대로다
    assert _org_row(store) == (*before[:4], "org-setup-v08", before[5] + 1, 1)
    assert member.get(f"/api/org/plans/{PLAN}").status_code == 200
    assert outsider.get(f"/api/org/plans/{PLAN}").status_code == 404


@OLD_VERSIONS
def test_upgrading_the_template_never_reopens_a_disconnected_organization(org, capsys, old):
    """전환할 기관 목록을 뽑은 뒤 다른 운영자가 연결을 끊어도, 전환 명령은 그 기관을 다시 열지 않는다."""
    store, gh, _, _ = org
    _saved_as(store, old)
    member = signed_in(gh, A)
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    targets = "SELECT org FROM orgs WHERE active=1 AND template IN ('org-setup-v02', 'org-setup-v03', 'org-setup-v04', 'org-setup-v05', 'org-setup-v06', 'org-setup-v07')"
    assert targets in readme and "upgrade-template --org" in readme
    with sqlite3.connect(store.path) as db:
        assert db.execute(targets).fetchall() == [(ORG,)]
    store.disconnect(ORG)
    closed = _org_row(store)
    assert _upgrade(store) == 1 and "ok" not in capsys.readouterr().out
    assert _org_row(store) == closed and closed[-1] == 0
    assert member.get(f"/api/org/plans/{PLAN}").status_code == 404


@pytest.mark.parametrize("template", ["org-setup-v08", "org-setup-v01", "org-setup-v09"])
def test_only_known_previous_template_versions_are_upgraded(org, template):
    """이미 올린 연결을 또 올려 세대만 바꾸거나, 모르는 버전을 v08이라고 적지 않는다."""
    store, *_ = org
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE orgs SET template=? WHERE org=?", (template, ORG))
    before = _org_row(store)
    assert _upgrade(store) == 1 and _org_row(store) == before


def test_upgrading_one_organization_leaves_the_others_alone(org):
    store, *_ = org
    store.connect("org_other999", "2" * 12, "cpc-", "e" * 24, "org-setup-v08", "ap-northeast-2")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE orgs SET template='org-setup-v02'")
    before = _org_row(store, "org_other999")
    assert _upgrade(store, "org_missing1") == 1 and _upgrade(store) == 0
    assert _org_row(store, "org_other999") == before


def test_an_unreadable_saved_connection_is_not_marked_as_upgraded(org):
    """저장된 값이 지금 규칙에 맞지 않으면 버전만 올려 두지 않는다."""
    store, *_ = org
    _saved_as(store, "org-setup-v03")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE orgs SET external_id='short' WHERE org=?", (ORG,))
    before = _org_row(store)
    assert _upgrade(store) == 1 and _org_row(store) == before
