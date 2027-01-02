"""기관 연결 등록 API(`org_registration_api`) — 실제 앱의 로그인·Origin 확인을 거친다(GitHub·AWS는 가짜)."""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import replace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("boto3")
from fastapi.testclient import TestClient  # noqa: E402

import test_org_aws_check as aws  # noqa: E402
from server_guard import api, org_registration as reg, org_registration_api as oapi  # noqa: E402
from server_guard.org_aws import ORG_TEMPLATE_FILES, CheckFinding, ConnectionCheck, OrgAwsError  # noqa: E402
from server_guard.web_auth import SESSION_COOKIE, AuthConfigError, WebAuth  # noqa: E402
from test_org_registration import ACCT, ACCT_2, FAILED, ORG_A, ORG_B, PASSED, Owners, _arns  # noqa: E402
from test_web_auth import A, B, PUBLIC_URL, browser, login, site  # noqa: E402,F401

GONE = {"detail": "그 연결을 찾을 수 없어요."}


def _ours(route):
    return "aws-connections" in getattr(route, "path", "")


class Site:
    def __init__(self, gh, web_db):
        self.gh, self.web_db = gh, web_db
        self.store = reg.InMemoryConnectionStore()
        self.managers = {(A[0], ORG_A), (B[0], ORG_B)}
        self.sts_made = 0

    def manages(self, github_id, org_ref):
        return (github_id, org_ref) in self.managers

    def make_sts(self):
        self.sts_made += 1
        return aws.FakeSts()

    def install(self, monkeypatch, **over):
        monkeypatch.setattr(api.app.router, "routes", [r for r in api.app.router.routes if not _ours(r)])   # 앞서 붙인 것을 바꿔 끼운다
        options = dict(auth=api.AUTH, store_for=lambda _github_id: self.store, owners=Owners(), manages=self.manages, make_sts=self.make_sts,
                       broker_principal_arn=aws.BROKER)
        api.app.include_router(oapi.build_router(**{**options, **over}))
        return self

    def signed_in(self, user):
        client = browser()
        login(client, self.gh, user)
        return client


@pytest.fixture
def web(site, monkeypatch):  # noqa: F811
    return Site(*site).install(monkeypatch)


@pytest.fixture
def checks(monkeypatch):
    """`check_connection`을 가로챈다. `during`은 점검하는 사이에 일어난 일이다."""
    class Checks:
        answer, during, seen = PASSED, None, []

    Checks.seen = []

    def fake(account, **kwargs):
        Checks.seen.append(account)
        if Checks.during:
            Checks.during()
        return Checks.answer
    monkeypatch.setattr(reg, "check_connection", fake)
    return Checks


def _url(org=ORG_A, *rest):
    return "/".join((f"/api/org/{org}/aws-connections", *rest))


def _body(account=ACCT, **over):
    return {"region": "ap-northeast-2", **{f"{p}_role_arn": arn for p, arn in _arns(account).items()}, **over}


def _issue(client, org=ORG_A):
    response = client.post(_url(org), json={})
    assert response.status_code == 200, response.text
    return response.json()


def _every_route(client, org, connection_id):
    return {"list": client.get(_url(org)), "issue": client.post(_url(org), json={}), "read": client.get(_url(org, connection_id)),
            "template": client.get(_url(org, connection_id, "template")),
            "register": client.post(_url(org, connection_id, "register"), json=_body()),
            "disconnect": client.post(_url(org, connection_id, "disconnect")), "reopen": client.post(_url(org, connection_id, "reopen"))}


# ---- 흐름 ----

def test_the_whole_flow_against_the_real_template(site, monkeypatch):  # noqa: F811
    web = Site(*site)
    roles = {}
    web.install(monkeypatch, iam_factory=lambda _: aws.FakeIam(roles), tagging_factory=lambda _: aws.FakeTagging())
    client = web.signed_in(A)
    waiting = _issue(client)
    given = waiting["stack_parameters"]
    assert waiting["state"] == "pending" and set(given) == {"ExternalId", "TagPrefix", "BrokerPrincipalArn"}
    template = client.get(_url(ORG_A, waiting["connection_id"], "template"))
    assert template.json() == json.loads(ORG_TEMPLATE_FILES[waiting["template_version"]].read_text(encoding="utf-8"))
    assert set(given) <= set(template.json()["Parameters"])

    roles.update(aws._template_roles(prefix=given["TagPrefix"], external_id="x" * 43, broker=given["BrokerPrincipalArn"]))
    wrong = client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body(aws.ACCT)).json()
    assert wrong["ok"] is False and {f["code"] for f in wrong["findings"]} == {"trust_external_id_mismatch"}
    assert wrong["connection"] == waiting and client.get(_url(ORG_A, waiting["connection_id"])).json() == waiting

    roles.update(aws._template_roles(prefix=given["TagPrefix"], external_id=given["ExternalId"], broker=given["BrokerPrincipalArn"]))
    done = client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body(aws.ACCT)).json()
    assert (done["ok"], done["findings"], done["deploy_enabled"]) == (True, [], False)
    assert (done["connection"]["state"], done["connection"]["account_last4"]) == ("usable", aws.ACCT[-4:])
    assert web.store.resolve(ORG_A, aws.ACCT).external_id == given["ExternalId"]

    closed = client.post(_url(ORG_A, waiting["connection_id"], "disconnect")).json()
    again = client.post(_url(ORG_A, waiting["connection_id"], "reopen")).json()
    assert (closed["state"], again["state"]) == ("disconnected", "pending")
    assert again["stack_parameters"]["ExternalId"] != given["ExternalId"]


def test_asking_again_gives_the_same_waiting_connection(web):
    client = web.signed_in(A)
    assert _issue(client) == _issue(client)


# ---- 누가 ----

def test_no_login_or_another_site_reaches_nothing(web):
    waiting = _issue(web.signed_in(A))
    for name, response in _every_route(browser(), ORG_A, waiting["connection_id"]).items():
        assert response.status_code == 401, name
    client = web.signed_in(A)
    client.headers["Origin"] = "https://elsewhere.example"
    assert client.post(_url(ORG_A, waiting["connection_id"], "disconnect")).status_code == 403
    assert web.store.get(ORG_A, waiting["connection_id"]).state == "pending"


def test_other_organizations_and_missing_connections_look_the_same(web, checks):
    waiting = _issue(web.signed_in(A))
    outsider, manager = web.signed_in(B), web.signed_in(A)
    before = web.store.get(ORG_A, waiting["connection_id"])
    for org in (ORG_A, "org_nobody00"):
        for name, response in _every_route(outsider, org, waiting["connection_id"]).items():
            assert (response.status_code, response.json()) == (404, GONE), (org, name)
    for client, org, connection_id in ((outsider, ORG_B, waiting["connection_id"]), (manager, ORG_A, "missing")):
        for name, response in _every_route(client, org, connection_id).items():
            if name not in ("list", "issue"):
                assert (response.status_code, response.json()) == (404, GONE), (org, name)
    assert checks.seen == [] and web.store.get(ORG_A, waiting["connection_id"]) == before


@pytest.mark.parametrize("step", ["issue", "register"])
@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"{}", b'{"tag_prefix": 7}', b'{"tag_prefix": "NOPE"}', b'{"extra": 1}',
                                     b'{"region": "' + b"r" * 40 + b'"}', b"\xff"])
def test_an_outsiders_wrong_input_gets_the_same_answer(web, checks, step, content):
    waiting = _issue(web.signed_in(A))
    url = _url(ORG_A) if step == "issue" else _url(ORG_A, waiting["connection_id"], "register")
    headers = {"Content-Type": "application/json"}
    refused = web.signed_in(B).post(url, content=content, headers=headers)
    assert (refused.status_code, refused.json()) == (404, GONE)
    if not (step == "issue" and content == b"{}"):                      # 발급은 빈 객체면 기본 접두어를 쓴다
        assert web.signed_in(A).post(url, content=content, headers=headers).status_code == 422
    assert checks.seen == []


@pytest.mark.parametrize("sent, status", [("application/json", 200), ("Application/JSON; charset=utf-8", 200), ("application/problem+json", 422),
                                          ("text/plain", 422), ("application/x-www-form-urlencoded", 422), ("application/jsonx", 422), (None, 422)])
def test_only_a_json_body_starts_anything(web, checks, sent, status):
    checks.answer = PASSED
    headers = {} if sent is None else {"Content-Type": sent}
    opened = web.signed_in(A).post(_url(ORG_A), content=b"{}", headers=headers)
    assert opened.status_code == status and len(web.store.connections(ORG_A)) == (status == 200)
    waiting = _issue(web.signed_in(A))
    register = _url(ORG_A, waiting["connection_id"], "register")
    assert web.signed_in(B).post(register, content=json.dumps(_body()), headers=headers).status_code == 404
    assert web.signed_in(A).post(register, content=json.dumps(_body()), headers=headers).status_code == status
    assert len(checks.seen) == (status == 200)


def test_a_wrong_body_is_named_by_its_field_without_its_value(web):
    client = web.signed_in(A)
    response = client.post(_url(ORG_A, _issue(client)["connection_id"], "register"), json=_body(region=ACCT * 4))
    assert response.status_code == 422 and ACCT not in response.text
    assert [(e["loc"], set(e)) for e in response.json()["detail"]] == [(["body", "region"], {"type", "loc", "msg"})]


@pytest.mark.parametrize("answer", [RuntimeError("members table is down"), 1, "yes", None])
def test_an_unclear_answer_about_the_manager_is_a_refusal(web, monkeypatch, checks, answer):
    waiting = _issue(web.signed_in(A))

    def unclear(*_):
        if isinstance(answer, Exception):
            raise answer
        return answer
    web.install(monkeypatch, manages=unclear)
    for name, response in _every_route(web.signed_in(A), ORG_A, waiting["connection_id"]).items():
        assert response.status_code == (503 if isinstance(answer, Exception) else 404), name
        assert "members" not in response.text
    assert checks.seen == []


@pytest.mark.parametrize("change,status", [("role", 404), ("logout", 401), ("expired", 401)])
@pytest.mark.parametrize("answer", [PASSED, FAILED])
def test_losing_the_right_during_the_check_stores_and_shows_nothing(web, checks, change, status, answer):
    client = web.signed_in(A)
    waiting, token = _issue(client), client.cookies.get(SESSION_COOKIE)
    before = web.store.get(ORG_A, waiting["connection_id"])

    def happen():
        if change == "role":
            web.managers.clear()
        elif change == "logout":
            api.AUTH.logout(token)
        else:
            with sqlite3.connect(web.web_db) as db:
                db.execute("UPDATE sessions SET expires_at=?", ("2000-01-01T00:00:00+00:00",))
    checks.answer, checks.during = answer, happen
    response = client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body())
    assert response.status_code == status and set(response.json()) == {"detail"}
    assert len(checks.seen) == 1 and web.store.get(ORG_A, waiting["connection_id"]) == before


def test_a_session_revoked_on_another_worker_is_refused(web, checks):
    client = web.signed_in(A)
    waiting, current = _issue(client), [True]

    def still_current():
        if not current[0]:
            raise PermissionError

    async def guarded(scope, receive, send):
        await api.app(dict(scope, **{"cpc.require_current": still_current}), receive, send)

    worker = TestClient(guarded, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, cookies=dict(client.cookies))
    assert worker.get(_url(ORG_A, waiting["connection_id"])).status_code == 200
    checks.during = lambda: current.__setitem__(0, False)
    assert worker.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body()).status_code == 403
    assert web.store.get(ORG_A, waiting["connection_id"]).state == "pending"


# ---- 무엇이 보이나 ----

def test_the_external_id_is_shown_only_while_waiting_and_the_account_never(web, checks):
    client = web.signed_in(A)
    waiting = _issue(client)
    secret, connection_id = waiting["stack_parameters"]["ExternalId"], waiting["connection_id"]
    assert secret not in client.get(_url()).text
    answers = [client.post(_url(ORG_A, connection_id, "register"), json=_body()), client.get(_url()), client.get(_url(ORG_A, connection_id)),
               client.post(_url(ORG_A, connection_id, "register"), json=_body()), client.post(_url(ORG_A, connection_id, "reopen")),
               client.post(_url(ORG_A, connection_id, "disconnect")), client.get(_url(ORG_A, connection_id))]
    assert [r.status_code for r in answers] == [200, 200, 200, 409, 409, 200, 200]
    for response in answers:
        assert secret not in response.text and ACCT not in response.text
        assert response.headers["cache-control"] == "no-store"
    reopened = client.post(_url(ORG_A, connection_id, "reopen"))
    assert reopened.json()["account_last4"] == ACCT[-4:] and ACCT not in reopened.text and secret not in reopened.text


def test_a_store_that_answers_with_another_organizations_connection_leaks_nothing(web):
    foreign = reg.issue(ORG_B, "cpc-", store=web.store)
    web.store.get = lambda org_ref, connection_id: foreign
    web.store.connections = lambda org_ref: [foreign]
    client = web.signed_in(A)
    assert client.get(_url()).json() == {"connections": []}
    response = client.get(_url(ORG_A, foreign.connection_id))
    assert (response.status_code, response.json()) == (404, GONE)


# ---- 점검 ----

@pytest.mark.parametrize("over", [{"region": "Seoul"}, {"read_role_arn": "cpc-read"}, {"delete_role_arn": _arns(ACCT_2)["delete"]}])
def test_wrong_input_is_answered_before_the_broker_identity_is_used(web, over):
    client = web.signed_in(A)
    waiting = _issue(client)
    response = client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body(**over))
    assert response.status_code == 422 and ACCT not in response.text and web.sts_made == 0


def test_an_account_connected_elsewhere_is_a_conflict_only_after_the_check(web, checks):
    theirs, client = web.signed_in(B), web.signed_in(A)
    assert theirs.post(_url(ORG_B, _issue(theirs, ORG_B)["connection_id"], "register"), json=_body()).json()["ok"]
    waiting = _issue(client)
    register = _url(ORG_A, waiting["connection_id"], "register")
    checks.answer = FAILED
    assert client.post(register, json=_body()).json()["ok"] is False
    checks.answer = PASSED
    response = client.post(register, json=_body())
    assert response.status_code == 409 and ACCT not in response.text and ORG_B not in response.text


@pytest.mark.parametrize("answer", [PASSED, FAILED])
def test_a_result_is_not_shown_next_to_a_connection_it_did_not_check(web, checks, monkeypatch, answer):
    """점검하는 사이(또는 등록한 직후) 끊고 다시 열면 External ID가 바뀐다. 옛 점검 결과를 새 연결의 결과로 보여 주지 않는다."""
    client = web.signed_in(A)
    waiting = _issue(client)
    real, checks.answer = reg.register, answer

    def then_changed(*args, **kwargs):
        done = real(*args, **kwargs)
        for step in ("disconnect", "reopen"):
            assert web.signed_in(A).post(_url(ORG_A, waiting["connection_id"], step)).status_code == 200
        return done
    monkeypatch.setattr(reg, "register", then_changed)
    response = client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body())
    assert response.status_code == 409 and set(response.json()) == {"detail"}


def test_an_expired_service_identity_is_our_failure_not_the_organizations(web, monkeypatch, caplog):
    web.install(monkeypatch, make_sts=lambda: aws.FakeSts(error="ExpiredToken"))
    client = web.signed_in(A)
    waiting = _issue(client)
    register = _url(ORG_A, waiting["connection_id"], "register")
    assert client.post(register, json=_body(aws.ACCT)).status_code == 503
    assert "ExpiredToken" in caplog.text and not any(secret in caplog.text for secret in (aws.ACCT, waiting["stack_parameters"]["ExternalId"]))
    web.install(monkeypatch, make_sts=lambda: aws.FakeSts(error="AccessDenied"))
    refused = client.post(register, json=_body(aws.ACCT))
    assert refused.status_code == 200 and [f["code"] for f in refused.json()["findings"]] == ["assume_failed"]


@pytest.mark.parametrize("broken", ["broker", "owners", "check"])
def test_a_failure_on_our_side_is_not_blamed_on_the_input(web, checks, monkeypatch, caplog, broken):
    def fail(*_, **__):
        raise RuntimeError(f"helper failed for {ACCT}")
    over = {"broker": {"make_sts": fail}, "owners": {"owners": Owners(RuntimeError(ACCT))}, "check": {}}[broken]
    web.install(monkeypatch, **over)
    if broken == "broker":
        monkeypatch.setattr(reg, "check_connection", lambda account, *, sts, **_: sts.assume_role(RoleArn="x"))
    if broken == "check":
        checks.during = fail
    client = web.signed_in(A)
    waiting = _issue(client)
    for _ in range(2):                                                  # 실패한 점검이 자리를 계속 차지하지 않는다
        response = client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body())
        assert response.status_code == 503 and ACCT not in response.text
    assert ACCT not in caplog.text and web.store.get(ORG_A, waiting["connection_id"]).state == "pending"


def test_one_check_at_a_time_for_an_organization(web, checks):
    client, theirs, outsider = web.signed_in(A), web.signed_in(B), web.signed_in(B)
    mine, other = _issue(client), _issue(theirs, ORG_B)
    entered, leave, first = threading.Event(), threading.Event(), []
    checks.during = lambda: (entered.set(), leave.wait(10))

    slow = threading.Thread(target=lambda: first.append(client.post(_url(ORG_A, mine["connection_id"], "register"), json=_body())))
    slow.start()
    assert entered.wait(10)
    checks.during = None
    second = web.signed_in(A).post(_url(ORG_A, mine["connection_id"], "register"), json=_body())
    elsewhere = theirs.post(_url(ORG_B, other["connection_id"], "register"), json=_body(ACCT_2))
    stranger = outsider.post(_url(ORG_A, mine["connection_id"], "register"), json=_body())
    leave.set()
    slow.join(10)
    assert (second.status_code, elsewhere.json()["ok"], stranger.status_code) == (409, True, 404)
    assert first[0].json()["ok"] and len(checks.seen) == 2


def test_a_disconnect_by_another_manager_during_the_check_wins(web, checks):
    client = web.signed_in(A)
    waiting = _issue(client)
    checks.during = lambda: web.signed_in(A).post(_url(ORG_A, waiting["connection_id"], "disconnect"))
    assert client.post(_url(ORG_A, waiting["connection_id"], "register"), json=_body()).status_code == 409
    assert web.store.get(ORG_A, waiting["connection_id"]).state == "disconnected"


def test_a_retired_template_version_is_not_served(web):
    client = web.signed_in(A)
    waiting = _issue(client)
    row = web.store._rows[waiting["connection_id"]]
    web.store._rows[waiting["connection_id"]] = replace(row, template_version="org-setup-v01")
    answers = _every_route(client, ORG_A, waiting["connection_id"])
    assert {name: r.status_code for name, r in answers.items()} == {
        "list": 200, "issue": 409, "read": 200, "template": 409, "register": 409, "disconnect": 200, "reopen": 200}
    assert all("끊고 다시" in answers[name].json()["detail"] for name in ("issue", "template", "register"))
    assert answers["read"].json()["stack_parameters"] is None                          # 옛 External ID로 스택을 만들게 하지 않는다
    again = answers["reopen"].json()
    assert again["template_version"] == waiting["template_version"] and again["stack_parameters"] != waiting["stack_parameters"]


def test_findings_are_passed_through_as_they_are(web, checks):
    checks.answer = ConnectionCheck((CheckFinding("version_mismatch", "tag", "다른 버전"),), ("read", "delete", "tag"), True, None)
    client = web.signed_in(A)
    result = client.post(_url(ORG_A, _issue(client)["connection_id"], "register"), json=_body()).json()
    assert result["findings"] == [{"code": "version_mismatch", "purpose": "tag", "detail": "다른 버전"}] and result["deploy_enabled"] is None


# ---- 켜는 조건 ----

def test_the_routes_are_not_on_the_server_yet():
    assert not [r for r in api.app.router.routes if _ours(r)]


def test_wrong_settings_stop_at_startup(web):
    options = dict(store_for=lambda _github_id: web.store, owners=Owners(), manages=web.manages, make_sts=web.make_sts)
    with pytest.raises(AuthConfigError):
        oapi.build_router(auth=WebAuth(enabled=False), broker_principal_arn=aws.BROKER, **options)
    with pytest.raises(OrgAwsError):
        oapi.build_router(auth=api.AUTH, broker_principal_arn=f"arn:aws:iam::{ACCT}:root", **options)
