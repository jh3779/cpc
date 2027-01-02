"""팀과 제외 경로를 담당 기관만 쓰고, 팀이 생기면 교육생의 범위가 열리는지(3.3, 이슈 #603). 로그인은 가짜 GitHub로 한다."""
import pytest

pytest.importorskip("fastapi")

from server_guard import api, org_teams as ot  # noqa: E402
from test_course_invites_api import COURSE, KIM, LEE, _join, _link, _post, school  # noqa: E402,F401 — fixture
from test_db import db, empty  # noqa: E402,F401 — fixture
from test_login_store import site  # noqa: E402,F401
from test_org_members import log  # noqa: E402,F401 — fixture
from test_web_auth import browser, login  # noqa: E402

TEAMS = "/api/org/org/teams"


@pytest.fixture
def joined(school, db, log, monkeypatch):  # noqa: F811
    gh, boss = school
    monkeypatch.setattr(api, "ORG_TEAMS", ot.OrgTeams(db, log))
    token = _link(boss)
    for who, name in ((KIM, "김하나"), (LEE, "이둘")):
        assert _join(browser(), gh, token, who, name) == "/"
    lines = boss.get(f"{COURSE}/students").json()["roster"]
    return gh, boss, {line["login"]: line["member_id"] for line in lines}


def test_a_manager_makes_a_team_and_changes_its_members(joined):
    gh, boss, who = joined
    team = _post(boss, TEAMS, {"name": "1팀", "course_id": "c1", "admin_member_id": who["kim"]})
    assert (team["name"], team["admin_generation"]) == ("1팀", 1)
    kim = browser()
    login(kim, gh, KIM)
    assert kim.get("/api/me/memberships").json()["memberships"][0]["team"]["is_admin"] is True
    path = f"{TEAMS}/{team['team_id']}"
    assert _post(boss, f"{path}/members", {"member_id": who["lee"]}) == {"team_id": team["team_id"], "member_id": who["lee"]}
    assert _post(boss, f"{path}/admin", {"new_admin_member_id": who["lee"], "admin_generation": 1})["admin_generation"] == 2
    assert _post(boss, f"{COURSE}/students/{who['kim']}/remove")["removed"] is True
    assert _post(boss, f"{COURSE}/students/{who['kim']}/readmit")["readmitted"] is True
    seen = boss.get(f"{COURSE}/students").json()
    assert [t["admin_member_id"] for t in seen["teams"]] == [who["lee"]]


def test_refusals_say_why(joined):
    _, boss, who = joined
    body = {"name": "1팀", "course_id": "c1", "admin_member_id": "mem_none"}
    assert _post(boss, TEAMS, body, 409)["detail"] == "이 과정에 참여 중인 교육생만 팀에 넣을 수 있어요."
    assert _post(boss, f"{TEAMS}/team_none/members", {"member_id": who["kim"]}, 404)["detail"] == "그 팀을 찾을 수 없어요."
    _post(boss, TEAMS, {**body, "extra": 1}, 422)
    _post(boss, f"{COURSE}/students/mem_none/remove", {}, 404)
    _post(boss, "/api/org/other/teams", {**body, "admin_member_id": who["kim"]}, 404)


@pytest.mark.parametrize("path, body", [
    (TEAMS, {"name": "x", "course_id": "c1", "admin_member_id": "m"}), (f"{TEAMS}/t1/members", {"member_id": "m"}),
    (f"{TEAMS}/t1/admin", {"new_admin_member_id": "m", "admin_generation": 1}), (f"{COURSE}/students/m1/remove", {}),
    (f"{COURSE}/students/m1/readmit", {}), (f"{COURSE}/roster/r1/reopen", {})])
def test_only_the_manager_reaches_these_paths(joined, path, body):
    gh = joined[0]
    assert browser().post(path, json=body).status_code == 401
    kim = browser()
    login(kim, gh, KIM)
    assert kim.post(path, json=body).status_code in (403, 404)


def test_a_student_who_is_in_a_team_does_not_reach_these_paths(joined):
    """팀이 생기면 서버 공통 검사를 지나므로, 각 경로가 담당 기관을 직접 확인해야 한다."""
    gh, boss, who = joined
    team = _post(boss, TEAMS, {"name": "1팀", "course_id": "c1", "admin_member_id": who["kim"]})["team_id"]
    _post(boss, f"{TEAMS}/{team}/members", {"member_id": who["lee"]})
    before = boss.get(f"{COURSE}/students").json()
    kim = browser()
    login(kim, gh, KIM)
    for path, body in ((TEAMS, {"name": "2팀", "course_id": "c1", "admin_member_id": who["lee"]}),
                       (f"{TEAMS}/{team}/members", {"member_id": who["lee"]}),
                       (f"{TEAMS}/{team}/admin", {"new_admin_member_id": who["lee"], "admin_generation": 1}),
                       (f"{COURSE}/students/{who['lee']}/remove", {}), (f"{COURSE}/students/{who['lee']}/readmit", {}),
                       (f"{COURSE}/roster/ros_none/reopen", {})):
        assert kim.post(path, json=body).status_code == 404, path
    assert boss.get(f"{COURSE}/students").json() == before
