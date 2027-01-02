"""초대 링크로 가입하고, 기관 회원으로 로그인하고, 쓸 수 있는 범위가 막히는지(3.1, 이슈 #603). 로그인은 가짜 GitHub로 한다."""
import json
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")

from server_guard import api, course_invites as ci, member_reach, org_members as om, web_auth as wa, web_limits  # noqa: E402
from server_guard.course_budget import KST  # noqa: E402
from server_guard.db import Database  # noqa: E402
from test_db import db, empty  # noqa: E402,F401 — fixture
from test_login_store import site  # noqa: E402,F401 — 공용 DB를 쓰는 서버
from test_org_members import log  # noqa: E402,F401 — fixture
from test_web_auth import A, PUBLIC_URL, browser, login  # noqa: E402

BOSS, KIM, LEE, STRANGER = (501, "boss"), (502, "kim"), (503, "lee"), (504, "mallory")      # 아무도 허용 목록에 없다
TODAY = datetime.now(timezone.utc).astimezone(KST).date()
LAST = (TODAY + timedelta(days=30)).isoformat()
COURSE = "/api/org/org/courses/c1"
WAITING = "아직 팀이 정해지지 않았어요. 담당 기관이 팀과 팀장을 정하면 시작할 수 있어요."
ORG_ONLY = "담당 기관 계정으로는 쓸 수 없는 기능이에요."


@pytest.fixture
def school(site, db, log, monkeypatch):  # noqa: F811
    """담당 기관 boss와 과정 c1이 있는 기관. (가짜 GitHub, 로그인한 boss의 브라우저)."""
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="org", name="가상 교육원", mode=om.ACADEMY)
        tx.insert("users", github_id=BOSS[0], login=BOSS[1], revoke_epoch=0, link_version=0)
        tx.insert("members", member_id="m-boss", institution_id="org", github_id=BOSS[0], role=om.MANAGER, status="active", membership_version=1)
        tx.insert("courses", course_id="c1", institution_id="org", name="클라우드 1기", starts_on=TODAY.isoformat(), ends_on=LAST)
    members = om.SharedMembers(db)
    monkeypatch.setattr(api, "ORG_MEMBERS", members)
    monkeypatch.setattr(api, "MANAGES_ORG", members.manages)
    monkeypatch.setattr(api, "COURSE_INVITES", ci.CourseInvites(db, log))
    boss = browser()
    assert login(boss, site[0], BOSS).headers["location"] == f"{PUBLIC_URL}/"
    return site[0], boss


def _post(client, path, body=None, status=200):
    response = client.post(path, json=body or {})
    assert response.status_code == status, response.text
    return response.json()


def _link(boss, *names, cap=20):
    _post(boss, f"{COURSE}/roster", {"names": list(names) or ["김하나", "이둘"]})
    url = _post(boss, f"{COURSE}/invites", {"student_cap": cap, "expires_on": LAST})["url"]
    address, token = url.split("#")
    assert address == f"{PUBLIC_URL}/invite"
    return token


def _start(client, token, name="김하나", agree=False):
    version = _post(client, "/api/invites/preview", {"token": token})["consent"]["text_version"]
    url = _post(client, "/api/invites/start", {"token": token, "name": name, "stop_at_90": agree, "text_version": version})["login_url"]
    assert url.startswith(wa.AUTHORIZE_URL)
    return url.split("state=")[1].split("&")[0]


def _come_back(client, gh, state, who):
    response = client.get("/api/auth/callback", params={"code": gh.code_for(who), "state": state})
    return response.headers["location"].removeprefix(PUBLIC_URL)


def _join(client, gh, token, who=KIM, name="김하나"):
    return _come_back(client, gh, _start(client, token, name), who)


def _put_in_a_team(db, github_id, *, leader):  # noqa: F811
    with db.transaction() as tx:
        member = tx.one("SELECT member_id FROM members WHERE github_id = ?", (github_id,))["member_id"]
        tx.insert("teams", team_id="t1", institution_id="org", course_id="c1", name="1팀", admin_generation=1, approver_set_version=1)
        tx.insert("enrollments", enrollment_id="e1", member_id=member, team_id="t1", active_member_id=member)
        if leader:
            tx.execute("UPDATE teams SET admin_enrollment_id = 'e1' WHERE team_id = 't1'")


def _me(client):
    user = client.get("/api/auth/me").json()["user"]
    return user and user["login"]


# ---- 가입 ----
def test_a_student_joins_through_the_link_and_signs_in(school):
    gh, boss = school
    token, kim = _link(boss), browser()
    seen = _post(kim, "/api/invites/preview", {"token": token})
    assert seen == {"institution_name": "가상 교육원", "course_name": "클라우드 1기", "starts_on": TODAY.isoformat(), "ends_on": LAST,
                    "expires_on": LAST, "consent": {"kind": "stop_at_90", "text_version": ci.CONSENT_VERSION,
                                                    "text": ci.CONSENT_TEXTS[ci.CONSENT_VERSION]}}
    assert _join(kim, gh, token) == "/" and _me(kim) == "kim"
    mine, = kim.get("/api/me/memberships").json()["memberships"]
    assert (mine["role"], mine["course"], mine["team"]) == (om.STUDENT, {"course_id": "c1", "name": "클라우드 1기"}, None)
    students = boss.get(f"{COURSE}/students").json()
    assert [(line["name"], line["state"], line["login"]) for line in students["roster"]] == [("김하나", "joined", "kim"), ("이둘", "waiting", None)]
    assert (students["joined"], students["seats"], students["member_cap"]) == (1, 20, 30)
    kim.post("/api/auth/logout")
    assert _me(kim) is None and login(kim, gh, KIM).headers["location"] == f"{PUBLIC_URL}/" and _me(kim) == "kim"   # 다음부터는 링크 없이


def test_a_person_who_could_not_join_is_not_signed_in(school, db):  # noqa: F811
    gh, boss = school
    token, c = _link(boss), browser()
    for expected in ["invite_name"] * 4 + ["invite_blocked"] * 2:
        assert _join(c, gh, token, STRANGER, "최없음") == f"/?login={expected}" and _me(c) is None
    assert login(c, gh, STRANGER).headers["location"].endswith("?login=denied")
    with db.transaction() as tx:
        assert [row["login"] for row in tx.all("SELECT login FROM users")] == ["boss"]
    blocked, = boss.get(f"{COURSE}/students").json()["blocked"]
    key = blocked["course_join_attempt_id"]
    assert _post(boss, f"{COURSE}/blocked/{key}/unblock") == {"course_join_attempt_id": key, "unblocked": True}
    assert _join(c, gh, token, STRANGER) == "/"


def test_someone_already_known_is_signed_in_even_if_the_join_fails(school):
    gh, boss = school
    token, kim, manager, allowed = _link(boss), browser(), browser(), browser()
    _join(kim, gh, token)
    kim.post("/api/auth/logout")
    assert _join(kim, gh, token, KIM, "이둘") == "/?login=invite_member" and _me(kim) == "kim"
    assert _join(manager, gh, token, BOSS, "이둘") == "/?login=invite_manager" and _me(manager) == "boss"
    assert _join(allowed, gh, token, A, "최없음") == "/?login=invite_name" and _me(allowed) == A[1]


def test_the_name_is_not_checked_before_the_login(school):
    _, boss = school
    c, token = browser(), _link(boss)
    assert _start(c, token, "최없음") and _start(c, token, "김하나")
    body = {"token": token, "name": "김하나", "stop_at_90": True, "text_version": ci.CONSENT_VERSION}
    for changed, status, text in (({"text_version": "2026-01"}, 409, "문구가 바뀌었어요"), ({"name": "  "}, 422, "이름을 적어"),
                                  ({"stop_at_90": None}, 422, "골라 주세요"), ({"token": "없는링크"}, 404, "찾을 수 없어요")):
        assert text in _post(c, "/api/invites/start", {**body, **changed}, status)["detail"]
    assert c.post("/api/invites/start", json={**body, "role": "institution_manager"}).status_code == 422
    assert wa.STATE_COOKIE not in _fresh_error_cookies(body)


def _fresh_error_cookies(body):
    c = browser()
    c.post("/api/invites/start", json={**body, "token": "없는링크"})
    return c.cookies


def test_a_join_happens_once_for_one_login(school, db):  # noqa: F811
    gh, boss = school
    c = browser()
    state = _start(c, _link(boss))
    cookie = c.cookies.get(wa.STATE_COOKIE, path="/api/auth")
    assert _come_back(browser(), gh, state, KIM) == "/?login=failed"      # 다른 사람의 브라우저에서 끝내지 못한다
    assert _come_back(c, gh, state, KIM) == "/"
    c.cookies.set(wa.STATE_COOKIE, cookie, path="/api/auth")
    assert _come_back(c, gh, state, LEE) == "/?login=failed"
    with db.transaction() as tx:
        assert len(tx.all("SELECT * FROM course_memberships")) == 1


def test_a_database_failure_during_the_join_ends_the_login(school, monkeypatch, caplog):
    gh, boss = school
    c = browser()
    state = _start(c, _link(boss))
    monkeypatch.setattr(api.COURSE_INVITES._audit._log, "append", lambda *a, **k: (_ for _ in ()).throw(OSError("mysql://root:pw@db")))
    assert _come_back(c, gh, state, KIM) == "/?login=failed" and _me(c) is None
    assert "root:pw" not in caplog.text


# ---- 쓸 수 있는 범위 ----
def _everything_else():
    """기관 관리와 공개 경로를 뺀 모든 경로."""
    for route in api.app.routes:
        for method in sorted(getattr(route, "methods", None) or ()):
            if method in ("GET", "POST") and route.path.startswith("/api/") and route.path not in api.PUBLIC_PATHS \
                    and not route.path.startswith(("/api/org/", "/api/courses/", "/api/me/")):
                yield method, route.path.replace("{plan_id}", "plan-x")


def test_a_student_without_a_team_sees_only_their_own_status(school, db):  # noqa: F811
    gh, boss = school
    kim = browser()
    _join(kim, gh, _link(boss))
    paths = [*_everything_else(), ("GET", "/api/org/org/courses"), ("GET", f"{COURSE}/students"), ("GET", "/api/courses/c1/budget")]
    assert ("POST", "/api/agent/interpret") in paths and len(paths) >= 25
    for method, path in paths:
        response = kim.request(method, path, json={} if method == "POST" else None)
        assert (response.status_code, response.json()) == (403, {"detail": WAITING}), path
    assert kim.get("/api/me/memberships").status_code == 200
    _put_in_a_team(db, KIM[0], leader=False)
    assert kim.get("/api/history").status_code == 403                    # 팀장이 정해지기 전의 팀
    with db.transaction() as tx:
        tx.execute("UPDATE teams SET admin_enrollment_id = 'e1' WHERE team_id = 't1'")
    assert kim.get("/api/history").status_code == 200
    assert kim.get(f"{COURSE}/students").status_code == 404              # 팀이 생겨도 기관 관리는 담당 기관만


def test_a_team_of_an_earlier_course_opens_nothing_in_the_new_one(school, db):  # noqa: F811
    gh, boss = school
    kim = browser()
    _join(kim, gh, _link(boss))
    _put_in_a_team(db, KIM[0], leader=True)
    assert kim.get("/api/history").status_code == 200
    with db.transaction() as tx:                       # 앞 과정이 끝난 뒤 새 과정에 가입한 모습
        tx.insert("courses", course_id="c2", institution_id="org", name="클라우드 2기", starts_on=TODAY.isoformat(), ends_on=LAST)
        tx.execute("UPDATE courses SET ends_on = ? WHERE course_id = 'c1'", ((TODAY - timedelta(days=1)).isoformat(),))
    url = f"/api/org/org/courses/c2"
    _post(boss, f"{url}/roster", {"names": ["김하나"]})
    link = _post(boss, f"{url}/invites", {"student_cap": 5, "expires_on": LAST})["url"]
    assert _join(kim, gh, link.split("#")[1]) == "/"
    assert kim.get("/api/history").status_code == 403
    mine, = kim.get("/api/me/memberships").json()["memberships"]
    assert (mine["course"]["course_id"], mine["team"]) == ("c2", None)
    with db.transaction() as tx:
        tx.execute("UPDATE teams SET course_id = 'c2' WHERE team_id = 't1'")
    assert kim.get("/api/history").status_code == 200


def test_a_manager_uses_only_the_paths_of_the_institution(school):
    _, boss = school
    for method, path in _everything_else():
        response = boss.request(method, path, json={} if method == "POST" else None)
        assert (response.status_code, response.json()) == (403, {"detail": ORG_ONLY}), path
    assert boss.get(f"{COURSE}/students").status_code == 200 and boss.get("/api/me/memberships").status_code == 200


def test_the_widest_of_several_memberships_counts(db):  # noqa: F811
    reach = member_reach.MemberReach(db)
    with db.transaction() as tx:
        tx.insert("users", github_id=KIM[0], revoke_epoch=0, link_version=0)
        for org, role, status in (("a", om.STUDENT, "active"), ("b", "member", "active"), ("c", om.MANAGER, "inactive")):
            tx.insert("institutions", institution_id=org)
            tx.insert("members", member_id=f"m-{org}", institution_id=org, github_id=KIM[0], role=role, status=status, membership_version=1)
    assert reach(KIM[0]) == member_reach.WAITING and reach(LEE[0]) is None

    def change(statement):
        with db.transaction() as tx:
            tx.execute(statement)
    change("UPDATE members SET status = 'active' WHERE member_id = 'm-c'")
    assert reach(KIM[0]) == member_reach.ORG_ONLY
    with db.transaction() as tx:
        tx.insert("teams", team_id="t", institution_id="a", admin_generation=1, approver_set_version=1)
        tx.insert("enrollments", enrollment_id="e", member_id="m-a", team_id="t", active_member_id="m-a")
        tx.execute("UPDATE teams SET admin_enrollment_id = 'e' WHERE team_id = 't'")
    assert reach(KIM[0]) == member_reach.ALL
    change("UPDATE members SET status = 'inactive'")
    assert reach(KIM[0]) is None


# ---- 로그인한 뒤 ----
def test_someone_who_is_no_longer_a_member_is_signed_out(school, db):  # noqa: F811
    gh, boss = school
    kim = browser()
    _join(kim, gh, _link(boss))
    token = kim.cookies.get(wa.SESSION_COOKIE)
    assert api.AUTH.session_member(token) == KIM[0] and api.AUTH.github_token_for(token)
    with db.transaction() as tx:
        tx.execute("UPDATE members SET status = 'inactive' WHERE github_id = ?", (KIM[0],))
    assert api.AUTH.session_member(token) is None
    assert kim.get("/api/me/memberships").status_code == 401 and api.AUTH.github_token_for(token) is None
    assert wa._hash(token) not in api.AUTH._gh_tokens
    with db.transaction() as tx:
        assert tx.all("SELECT token_hash FROM sessions WHERE github_id = ?", (KIM[0],)) == []


def test_membership_is_read_once_for_a_member_and_never_for_the_allow_list(school, monkeypatch):
    gh, boss = school
    allowed, real, asked = browser(), api.AUTH._member_reach, []
    login(allowed, gh, A)
    monkeypatch.setattr(api.AUTH, "_member_reach", lambda uid: asked.append(uid) or real(uid))
    allowed.get("/api/history")
    assert asked == []
    boss.get("/api/me/memberships")
    assert asked == [BOSS[0]]


def test_membership_that_cannot_be_read_is_an_error_not_a_logout(school, monkeypatch, tmp_path):
    gh, boss = school
    allowed = browser()
    login(allowed, gh, A)
    monkeypatch.setattr(api.AUTH, "_member_reach", member_reach.MemberReach(Database(f"sqlite:///{tmp_path / 'none.db'}")))
    assert boss.get("/api/me/memberships").status_code == 503 and allowed.get("/api/history").status_code == 200
    monkeypatch.undo()


# ---- 담당 기관의 경로 ----
def test_the_manager_paths(school):
    _, boss = school
    added = _post(boss, f"{COURSE}/roster", {"names": ["김하나", "이둘"]})
    assert added["already"] == [] and "두 번" in _post(boss, f"{COURSE}/roster", {"names": ["박셋", "박셋"]}, 422)["detail"]
    entry = added["added"][1]["roster_entry_id"]
    assert _post(boss, f"{COURSE}/roster/{entry}/remove") == {"roster_entry_id": entry, "removed": True}
    made = _post(boss, f"{COURSE}/invites", {"student_cap": 20, "expires_on": LAST})
    listed = boss.get(f"{COURSE}/invites").json()
    assert listed == {"seats": 20, "joined": 0, "invites": [{k: v for k, v in made.items() if k != "url"}]}
    assert _post(boss, f"{COURSE}/invites/{made['invite_id']}/cancel")["state"] == "cancelled"
    token = made["url"].split("#")[1]
    assert "취소한" in _post(browser(), "/api/invites/preview", {"token": token}, 409)["detail"]
    for path in ("/api/org/org/courses/none/students", "/api/org/none/courses/c1/students", "/api/org/none/courses/c1/invites"):
        response = boss.get(path)
        assert (response.status_code, response.json()["detail"]) == (404, "담당하는 기관의 과정이 아니에요.")
    assert boss.post(f"{COURSE}/invites", json={"student_cap": "20", "expires_on": LAST}).status_code == 422


def test_a_server_that_does_not_store_invites_says_so(school, monkeypatch):
    _, boss = school
    monkeypatch.setattr(api, "COURSE_INVITES", None)
    text = "이 서버는 아직 초대와 역할을 저장하지 않아요."
    assert boss.get(f"{COURSE}/students").status_code == 409
    assert _post(browser(), "/api/invites/preview", {"token": "x"}, 409)["detail"] == text
    monkeypatch.setattr(api, "AUTH", wa.WebAuth(enabled=False))
    assert _post(browser(), "/api/invites/preview", {"token": "x"}, 404)


def test_errors_of_the_database_are_not_shown(school, monkeypatch, tmp_path, caplog):
    _, boss = school
    monkeypatch.setattr(api, "COURSE_INVITES", ci.CourseInvites(Database(f"sqlite:///{tmp_path / 'none.db'}")))
    text = "회원 정보를 읽거나 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요."
    assert _post(browser(), "/api/invites/preview", {"token": "x"}, 503)["detail"] == text
    response = boss.get(f"{COURSE}/students")
    assert (response.status_code, response.json()["detail"]) == (503, text) and "none.db" not in caplog.text


def test_the_invite_paths_share_the_login_budget(school, monkeypatch):
    budget = {"requests": 2, "seconds": 60, "concurrent": 5, "body_bytes": 1000}
    monkeypatch.setattr(api, "WEB_LIMITS", web_limits.WebLimits({k: budget for k in ("login", "upload", "github", "approval")}))
    c = browser()
    assert [c.post(f"/api/invites/{name}", json={"token": "x"}).status_code for name in ("preview", "start", "preview")] == [404, 422, 429]


def test_the_store_needs_the_shared_database_and_a_place_for_the_records(empty, tmp_path):  # noqa: F811
    if empty.mysql:
        pytest.skip("설정만 본다")
    url, state = f"sqlite:///{tmp_path / 'cpc.db'}", str(tmp_path / "state")
    assert ci.from_env({}) is None and ci.from_env({"SERVER_GUARD_DB": url}) is None
    assert ci.from_env({"SERVER_GUARD_DB": url, om.ENV_STATE_DIR: state})      # 표가 아직 없어도 서버는 켜진다
    empty.initialize_schema()
    store = ci.from_env({"SERVER_GUARD_DB": url, om.ENV_STATE_DIR: state})
    assert json.loads(json.dumps(store._audit._log.entries)) == []
    login = tmp_path / "login"                                                 # 공개 서버는 상태 폴더 없이 로그인 DB만 준다
    store = ci.from_env({"SERVER_GUARD_DB": url, "SERVER_GUARD_WEB_DB": str(login / "web.db")})
    assert store._audit._log.path == login / om.AUDIT_FILE
    both = ci.from_env({"SERVER_GUARD_DB": url, "SERVER_GUARD_WEB_DB": str(login / "web.db"), om.ENV_STATE_DIR: state})
    assert both._audit._log.path == tmp_path / "state" / om.AUDIT_FILE
