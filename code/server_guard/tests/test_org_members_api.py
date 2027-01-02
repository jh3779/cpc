"""`GET /api/me/memberships`(3.3, 이슈 #603). 로그인은 가짜 GitHub로 한다."""
import pytest

pytest.importorskip("fastapi")

from server_guard import api, org_members as om  # noqa: E402
from server_guard.db import Database  # noqa: E402
from test_web_auth import A, B, browser, login, site  # noqa: E402,F401

PATH = "/api/me/memberships"


@pytest.fixture
def members(site, tmp_path, monkeypatch):  # noqa: F811
    database = Database(f"sqlite:///{tmp_path / 'cpc.db'}")
    database.initialize_schema()
    with database.transaction() as tx:
        tx.insert("institutions", institution_id="org", name="가상 교육원")
        tx.insert("users", github_id=A[0], revoke_epoch=0, link_version=0)
        tx.insert("members", member_id="m1", institution_id="org", github_id=A[0], role=om.MANAGER, status="active",
                  membership_version=1)
    monkeypatch.setattr(api, "ORG_MEMBERS", om.SharedMembers(database))
    return site[0]


def test_it_needs_a_login(members):
    assert browser().get(PATH).status_code == 401


def test_each_person_sees_only_their_own_memberships(members):
    a, b = browser(), browser()
    login(a, members, A)
    login(b, members, B)
    assert a.get(PATH).json() == {"memberships": [
        {"institution_id": "org", "institution_name": "가상 교육원", "member_id": "m1", "role": om.MANAGER,
         "course": None, "team": None}]}
    assert b.get(PATH).json() == {"memberships": []}


def test_a_server_without_the_shared_database_says_so(members, monkeypatch):
    c = browser()
    login(c, members, A)
    monkeypatch.setattr(api, "ORG_MEMBERS", None)
    r = c.get(PATH)
    assert r.status_code == 409 and r.json() == {"detail": "이 서버는 아직 초대와 역할을 저장하지 않아요."}


def test_an_unreadable_database_is_reported_without_details(members, monkeypatch, tmp_path):
    c = browser()
    login(c, members, A)
    monkeypatch.setattr(api, "ORG_MEMBERS", om.SharedMembers(Database(f"sqlite:///{tmp_path / 'empty.db'}")))
    r = c.get(PATH)
    assert r.status_code == 503 and r.json() == {"detail": "회원 정보를 읽거나 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요."}


def test_a_server_without_login_has_no_memberships(monkeypatch):
    from server_guard.web_auth import WebAuth
    monkeypatch.setattr(api, "AUTH", WebAuth(enabled=False))
    assert browser().get(PATH).status_code == 404
