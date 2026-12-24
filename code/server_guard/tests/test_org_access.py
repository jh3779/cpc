"""기관 조회 라우트 — 실제 로그인 세션을 거친다(GitHub는 가짜, AWS 호출 없음)."""
import json
import sqlite3

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("boto3")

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
        store.connect(ref, ACCOUNT, "cpc-", EXTERNAL, "org-setup-v02", "ap-northeast-2")
    store.set_member(ORG, str(A[0]), "admin", True)
    store.set_member(OTHER, str(B[0]), "member", True)
    store.add_plan(ORG, PLAN)
    hook = []

    def rows_for(plan_id):
        for act in hook:
            act()
        return api._org_plan_rows(plan_id)

    monkeypatch.setattr(api.app.router, "routes", list(api.app.router.routes))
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
            store.connect(ORG, ACCOUNT, "cpc-", EXTERNAL, "org-setup-v02", "ap-northeast-2")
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
    store.connect(ORG, ACCOUNT, "cpc-", EXTERNAL, "org-setup-v02", "ap-northeast-2")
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


def test_operator_commands(tmp_path):
    env = {oa.ENV_DB: str(tmp_path / "org.db"), "SERVER_GUARD_ORG_EXTERNAL_ID": EXTERNAL}
    document = tmp_path / "history.json"
    document.write_text(json.dumps(_history()))
    connect = ["connect", "--org", ORG, "--account", ACCOUNT, "--tag-prefix", "cpc-", "--template", "org-setup-v02", "--region", "ap-northeast-2"]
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
