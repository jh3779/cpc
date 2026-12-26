"""S4 계정 연결 모형 시험. 실제 GitHub·Discord는 호출하지 않는다."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest

from server_guard.discord_account_link import LinkStore, NoticeEvidence

A = "700000000000000011"
B = "700000000000000012"
C = "700000000000000013"
CHANNEL = "700000000000000021"
MESSAGE = "700000000000000022"
T0 = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.value = T0

    def __call__(self):
        return self.value


@pytest.fixture
def store(tmp_path):
    clock = Clock()
    policy = {"view": True, "emergency": False, "verified": True}
    s = LinkStore(tmp_path / "links.db", login_enabled=True, now=clock,
                  can_view_team=lambda _: policy["view"],
                  emergency_open=lambda _: policy["emergency"],
                  verify_notice=lambda _: policy["verified"])
    return s, clock, policy


def interaction(clock, offset=0):
    return str((int(clock().timestamp() * 1000) - 1420070400000 + offset) << 22)


def confirm(s, clock, attempt, uid, role="new"):
    return s.confirm_dm(attempt.buttons[role], uid, interaction(clock))


def first(s, clock, github=1, uid=A, session="session"):
    attempt = s.start(github, session, uid, kind="first")
    assert confirm(s, clock, attempt, uid) == "confirmed"
    state = s.begin_reauth(attempt.attempt_id, github, session)
    assert state
    assert s.finish_reauth(state, session, github) == "linked"
    return attempt


def rows(s, sql):
    with sqlite3.connect(s.database) as db:
        return db.execute(sql).fetchall()


def test_first_requires_both_dm_and_reauthentication(store):
    s, clock, _ = store
    a = s.start(1, "session", A, kind="first")
    assert s.begin_reauth(a.attempt_id, 1, "session") is None
    assert confirm(s, clock, a, B) == "wrong_account"
    assert confirm(s, clock, a, A) == "confirmed"
    assert rows(s, "SELECT * FROM account_links") == []
    state = s.begin_reauth(a.attempt_id, 1, "session")
    assert state and s.finish_reauth(state, "session", 1) == "linked"
    assert s.finish_reauth(state, "session", 1) == "invalid_state"
    assert rows(s, "SELECT discord_id,github_id,version FROM account_links") == [(A, 1, 1)]
    assert ("first_link_team_notice",) in rows(s, "SELECT event FROM link_events")


def test_browser_and_github_identity_must_match(store):
    s, clock, _ = store
    a = s.start(1, "session", A, kind="first")
    confirm(s, clock, a, A)
    assert s.begin_reauth(a.attempt_id, 2, "session") is None
    assert s.begin_reauth(a.attempt_id, 1, "other") is None
    state = s.begin_reauth(a.attempt_id, 1, "session")
    assert s.finish_reauth(state, "other", 1) == "invalid_state"
    assert s.finish_reauth(state, "session", 2) == "wrong_github"
    assert s.finish_reauth(state, "session", 1) == "invalid_state"
    assert rows(s, "SELECT * FROM account_links") == []


def test_new_attempt_cancels_old_state_and_buttons(store):
    s, clock, _ = store
    old = s.start(1, "session", A, kind="first")
    confirm(s, clock, old, A)
    state = s.begin_reauth(old.attempt_id, 1, "session")
    s.start(1, "session", B, kind="first")
    assert s.finish_reauth(state, "session", 1) == "invalid_state"
    assert confirm(s, clock, old, A) == "invalid"


def test_expired_and_stale_clicks_are_not_accepted(store):
    s, clock, _ = store
    a = s.start(1, "session", A, kind="first")
    assert s.confirm_dm(a.buttons["new"], A, interaction(clock, -3000)) == "stale"
    clock.value += timedelta(minutes=30)
    assert confirm(s, clock, a, A) == "expired"


def test_state_expires_even_after_dm(store):
    s, clock, _ = store
    a = s.start(1, "session", A, kind="first")
    confirm(s, clock, a, A)
    state = s.begin_reauth(a.attempt_id, 1, "session")
    clock.value += timedelta(minutes=30)
    assert s.finish_reauth(state, "session", 1) == "expired"
    assert rows(s, "SELECT * FROM account_links") == []


@pytest.mark.parametrize("kind", ["add", "replace"])
def test_add_and_replace_require_both_confirmations(store, kind):
    s, clock, _ = store
    first(s, clock)
    a = s.start(1, "session", B, kind=kind, old_id=A)
    assert confirm(s, clock, a, B) == "waiting"
    assert s.begin_reauth(a.attempt_id, 1, "session") is None
    assert confirm(s, clock, a, B, "old") == "wrong_account"
    assert confirm(s, clock, a, A, "old") == "confirmed"
    state = s.begin_reauth(a.attempt_id, 1, "session")
    assert s.finish_reauth(state, "session", 1) == "linked"
    links = rows(s, "SELECT discord_id,version FROM account_links ORDER BY discord_id")
    assert links == ([(A, 2), (B, 2)] if kind == "add" else [(B, 2)])
    assert len(rows(s, "SELECT * FROM link_events WHERE event='first_link_team_notice'")) == 1


def test_emergency_approval_blocks_changes_at_start_and_finish(store):
    s, clock, policy = store
    first(s, clock)
    policy["emergency"] = True
    with pytest.raises(ValueError):
        s.start(1, "session", B, kind="replace", old_id=A)
    policy["emergency"] = False
    a = s.start(1, "session", B, kind="replace", old_id=A)
    confirm(s, clock, a, A, "old")
    confirm(s, clock, a, B)
    state = s.begin_reauth(a.attempt_id, 1, "session")
    policy["emergency"] = True
    assert s.finish_reauth(state, "session", 1) == "emergency_open"
    assert rows(s, "SELECT discord_id FROM account_links") == [(A,)]


def test_team_visibility_is_required(store):
    s, clock, policy = store
    a = s.start(1, "session", A, kind="first")
    confirm(s, clock, a, A)
    state = s.begin_reauth(a.attempt_id, 1, "session")
    policy["view"] = None
    assert s.finish_reauth(state, "session", 1) == "channel_unconfirmed"
    assert rows(s, "SELECT * FROM account_links") == []


def test_disabled_login_is_outside_scope(store):
    s, _, _ = store
    s.login_enabled = False
    with pytest.raises(ValueError):
        s.start(1, "session", A, kind="first")
    assert not s.deletion_ready(1)


def test_first_notice_requires_independent_verification_and_wait(store):
    s, clock, policy = store
    first(s, clock)
    evidence = NoticeEvidence(1, 1, CHANNEL, MESSAGE)
    assert not s.deletion_ready(1)
    policy["verified"] = False
    assert not s.confirm_first_notice(evidence)
    policy["verified"] = True
    assert not s.confirm_first_notice(NoticeEvidence(1, 2, CHANNEL, MESSAGE))
    assert s.confirm_first_notice(evidence)
    clock.value += timedelta(hours=23, minutes=59)
    assert not s.deletion_ready(1)
    assert not s.confirm_first_notice(evidence)
    clock.value += timedelta(minutes=1)
    assert s.deletion_ready(1)


def test_addition_inherits_first_notice_wait(store):
    s, clock, _ = store
    first(s, clock)
    assert s.confirm_first_notice(NoticeEvidence(1, 1, CHANNEL, MESSAGE))
    clock.value += timedelta(hours=25)
    assert s.deletion_ready(1)
    a = s.start(1, "session", B, kind="add", old_id=A)
    confirm(s, clock, a, A, "old")
    confirm(s, clock, a, B)
    state = s.begin_reauth(a.attempt_id, 1, "session")
    assert s.finish_reauth(state, "session", 1) == "linked"
    assert s.deletion_ready(1)


def test_same_discord_id_cannot_link_two_accounts(store):
    s, clock, _ = store
    a = s.start(1, "s1", A, kind="first")
    b = s.start(2, "s2", A, kind="first")
    confirm(s, clock, a, A)
    confirm(s, clock, b, A)
    x = s.begin_reauth(a.attempt_id, 1, "s1")
    y = s.begin_reauth(b.attempt_id, 2, "s2")
    barrier = Barrier(2)

    def finish(args):
        barrier.wait()
        return s.finish_reauth(*args)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(finish, [(x, "s1", 1), (y, "s2", 2)]))
    assert sorted(results) == ["discord_in_use", "linked"]
    assert len(rows(s, "SELECT * FROM account_links")) == 1


def test_attempt_and_notice_survive_reopening(store):
    s, clock, _ = store
    a = s.start(1, "session", A, kind="first")
    reopened = LinkStore(s.database, login_enabled=True, now=clock, can_view_team=lambda _: True,
                         emergency_open=lambda _: False, verify_notice=lambda _: True)
    assert confirm(reopened, clock, a, A) == "confirmed"
    state = reopened.begin_reauth(a.attempt_id, 1, "session")
    assert reopened.finish_reauth(state, "session", 1) == "linked"
    assert not reopened.deletion_ready(1)


class FakeGitHub:
    def __init__(self):
        self.uid = 1

    def exchange(self, code, redirect_uri, *, code_verifier=None):
        return "fake-token"

    def user(self, token):
        return self.uid, "test-user"


@pytest.fixture
def authenticated(store, tmp_path):
    from server_guard.discord_account_link import AuthenticatedLinkFlow
    from server_guard.web_auth import WebAuth

    s, clock, policy = store
    gh = FakeGitHub()
    auth = WebAuth(enabled=True, db_path=tmp_path / "web.db", client_id="test",
                   allowed=frozenset({1, 2}), public_url="http://127.0.0.1", github=gh)
    state, _ = auth.start_login()
    _, session = auth.finish_login("fake-code", state, state)
    return AuthenticatedLinkFlow(s, auth), session, gh, clock, policy


def test_web_session_rechecked_after_logout(authenticated):
    flow, session, _, clock, _ = authenticated
    attempt = flow.start(session, A, kind="first")
    confirm(flow.store, clock, attempt, A)
    state = flow.begin_reauth(attempt.attempt_id, session)
    flow.auth.logout(session)
    with pytest.raises(ValueError):
        flow.start(session, B, kind="first")
    with pytest.raises(ValueError):
        flow.begin_reauth(attempt.attempt_id, session)
    assert flow.finish_reauth(state, session, 1) == "invalid_session"
    assert rows(flow.store, "SELECT * FROM account_links") == []


def test_web_session_expiry_blocks_completion(authenticated, monkeypatch):
    import server_guard.web_auth as wa

    flow, session, _, clock, _ = authenticated
    attempt = flow.start(session, A, kind="first")
    confirm(flow.store, clock, attempt, A)
    state = flow.begin_reauth(attempt.attempt_id, session)
    monkeypatch.setattr(wa, "_now", lambda: wa.datetime.now(wa.timezone.utc) + timedelta(days=30))
    assert flow.finish_reauth(state, session, 1) == "invalid_session"
    assert rows(flow.store, "SELECT * FROM account_links") == []


def test_removed_allowlist_and_different_identity_fail_closed(authenticated):
    flow, session, _, clock, _ = authenticated
    attempt = flow.start(session, A, kind="first")
    confirm(flow.store, clock, attempt, A)
    state = flow.begin_reauth(attempt.attempt_id, session)
    assert flow.finish_reauth(state, session, 2) == "wrong_github"
    assert flow.finish_reauth(state, session, 1) == "invalid_state"
    flow.auth.allowed = frozenset()
    assert flow.finish_reauth(state, session, 1) == "invalid_session"
    assert rows(flow.store, "SELECT * FROM account_links") == []


def test_new_web_session_cannot_finish_old_attempt(authenticated):
    flow, session, _, clock, _ = authenticated
    attempt = flow.start(session, A, kind="first")
    confirm(flow.store, clock, attempt, A)
    state = flow.begin_reauth(attempt.attempt_id, session)
    login_state, _ = flow.auth.start_login()
    _, other_session = flow.auth.finish_login("fake-code", login_state, login_state)
    assert flow.finish_reauth(state, other_session, 1) == "invalid_state"
    assert flow.finish_reauth(state, session, 1) == "linked"


@pytest.mark.parametrize("failure", ["view", "notice"])
def test_unavailable_verification_does_not_authorize(authenticated, failure):
    flow, session, _, clock, _ = authenticated

    def unavailable(_):
        raise OSError("unavailable")

    attempt = flow.start(session, A, kind="first")
    confirm(flow.store, clock, attempt, A)
    state = flow.begin_reauth(attempt.attempt_id, session)
    if failure == "view":
        flow.store.can_view_team = unavailable
        assert flow.finish_reauth(state, session, 1) == "verification_unavailable"
        assert rows(flow.store, "SELECT * FROM account_links") == []
    else:
        assert flow.finish_reauth(state, session, 1) == "linked"
        flow.store.verify_notice = unavailable
        assert not flow.store.confirm_first_notice(NoticeEvidence(1, 1, CHANNEL, MESSAGE))
        assert not flow.store.deletion_ready(1)


class FakeLinkGitHub:
    def __init__(self):
        self.uid = 1
        self.exchanges = 0
        self.fail = False

    def exchange(self, code, redirect_uri, *, code_verifier=None):
        from server_guard.web_auth import GitHubError
        self.exchanges += 1
        assert redirect_uri.endswith("/api/auth/callback/discord-link")
        if self.fail:
            raise GitHubError("unavailable")
        return "fake-access-token"

    def user(self, token):
        assert token == "fake-access-token"
        return self.uid, "test-user"


@pytest.fixture
def oauth(authenticated):
    from server_guard.discord_account_link import MockableLinkOAuth
    flow, session, _, clock, policy = authenticated
    gh = FakeLinkGitHub()
    return MockableLinkOAuth(flow, gh), flow, session, gh, clock, policy


def oauth_start(oauth):
    client, flow, session, _, clock, _ = oauth
    attempt = flow.start(session, A, kind="first")
    assert confirm(flow.store, clock, attempt, A) == "confirmed"
    result = client.start(attempt.attempt_id, session)
    assert result
    return result


def test_link_oauth_redirect_and_single_use_callback(oauth):
    from urllib.parse import parse_qs, urlparse
    client, flow, session, gh, _, _ = oauth
    state, url = oauth_start(oauth)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ("https", "github.com", "/login/oauth/authorize")
    assert query["state"] == [state]
    assert query["redirect_uri"] == [flow.auth.callback_url + "/discord-link"]
    assert "fake-access-token" not in url
    args = dict(code="fake-code", state=state, cookie_state=state, session=session)
    assert client.callback(**args) == "linked"
    assert client.callback(**args) == "invalid_state"
    assert gh.exchanges == 1
    assert rows(flow.store, "SELECT discord_id, github_id FROM account_links") == [(A, 1)]


def test_link_oauth_rejects_cookie_and_session_before_exchange(oauth):
    client, flow, session, gh, _, _ = oauth
    state, _ = oauth_start(oauth)
    assert client.callback(code="x", state=state, cookie_state="wrong", session=session) == "invalid_state"
    assert client.callback(code="x", state=state, cookie_state=state, session="bad") == "invalid_session"
    login_state, _ = flow.auth.start_login()
    _, other = flow.auth.finish_login("fake-code", login_state, login_state)
    assert client.callback(code="x", state=state, cookie_state=state, session=other) == "invalid_state"
    assert gh.exchanges == 0
    assert client.callback(code="x", state=state, cookie_state=state, session=session) == "linked"


@pytest.mark.parametrize("failure", ["github", "identity", "expired"])
def test_link_oauth_failure_never_links_or_reuses_state(oauth, failure):
    client, flow, session, gh, clock, _ = oauth
    state, _ = oauth_start(oauth)
    if failure == "github":
        gh.fail = True
    elif failure == "identity":
        gh.uid = 2
    else:
        clock.value += timedelta(minutes=30)
    args = dict(code="x", state=state, cookie_state=state, session=session)
    expected = {"github": "github_unavailable", "identity": "wrong_github", "expired": "invalid_state"}
    assert client.callback(**args) == expected[failure]
    assert client.callback(**args) == "invalid_state"
    assert gh.exchanges == (0 if failure == "expired" else 1)
    assert rows(flow.store, "SELECT * FROM account_links") == []


def test_link_oauth_concurrent_callback_exchanges_once(oauth):
    client, flow, session, gh, _, _ = oauth
    state, _ = oauth_start(oauth)
    barrier = Barrier(2)

    def callback(_):
        barrier.wait()
        return client.callback(code="x", state=state, cookie_state=state, session=session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(callback, range(2)))
    assert sorted(results) == ["invalid_state", "linked"]
    assert gh.exchanges == 1
    assert len(rows(flow.store, "SELECT * FROM account_links")) == 1


def test_link_oauth_rechecks_session_after_exchange(oauth, monkeypatch):
    client, flow, session, gh, _, _ = oauth
    state, _ = oauth_start(oauth)
    exchange = gh.exchange

    def revoke(code, redirect_uri):
        token = exchange(code, redirect_uri)
        flow.auth.logout(session)
        return token

    monkeypatch.setattr(gh, "exchange", revoke)
    assert client.callback(code="x", state=state, cookie_state=state, session=session) == "invalid_session"
    assert rows(flow.store, "SELECT * FROM account_links") == []


def test_link_oauth_user_lookup_failure_discards_claim(oauth, monkeypatch):
    from server_guard.web_auth import GitHubError
    client, flow, session, gh, _, _ = oauth
    state, _ = oauth_start(oauth)

    def unavailable(token):
        raise GitHubError("unavailable")

    monkeypatch.setattr(gh, "user", unavailable)
    assert client.callback(code="x", state=state, cookie_state=state, session=session) == "github_unavailable"
    assert rows(flow.store, "SELECT state_hash FROM link_attempts") == [(None,)]
    assert client.callback(code="x", state=state, cookie_state=state, session=session) == "invalid_state"
    assert rows(flow.store, "SELECT * FROM account_links") == []


def test_creator_discord_id_is_read_from_the_ledger_not_from_the_caller(store):
    """F-6: 만든 사람의 Discord ID는 원장에서 읽는다. 연결이 없거나 다른 계정이면 멘션할 사람이 없다."""
    s, clock, _ = store
    assert s.creator_discord_id("1") is None            # 연결 전
    first(s, clock)                                      # 계정 1 ↔ A
    assert s.creator_discord_id("1") == A
    assert s.creator_discord_id("2") is None            # 다른 계정의 연결이 새어 나오지 않는다


def test_creator_discord_id_is_none_when_two_accounts_could_be_called(store):
    """한 계정에 Discord 계정이 둘이면 어느 쪽을 부를지 정해져 있지 않아 멘션 없이 올린다."""
    s, clock, _ = store
    first(s, clock)
    a = s.start(1, "session", B, kind="add", old_id=A)
    assert confirm(s, clock, a, B) == "waiting"
    assert confirm(s, clock, a, A, "old") == "confirmed"
    assert s.finish_reauth(s.begin_reauth(a.attempt_id, 1, "session"), "session", 1) == "linked"
    assert sorted(r[0] for r in rows(s, "SELECT discord_id FROM account_links")) == [A, B]
    assert s.creator_discord_id("1") is None


def test_creator_discord_id_follows_a_replaced_link(store):
    """연결을 바꾸면 옛 Discord ID는 더 부르지 않고 새 ID를 부른다."""
    s, clock, _ = store
    first(s, clock)
    a = s.start(1, "session", B, kind="replace", old_id=A)
    assert confirm(s, clock, a, B) == "waiting"
    assert confirm(s, clock, a, A, "old") == "confirmed"
    assert s.finish_reauth(s.begin_reauth(a.attempt_id, 1, "session"), "session", 1) == "linked"
    assert s.creator_discord_id("1") == B


@pytest.mark.parametrize("account", ["", "abc", "1.0", "-1", " 1", "1 ", "\uff11", "1; DROP TABLE account_links",
                                     "9" * 40, None, 1])
def test_creator_discord_id_rejects_malformed_accounts(store, account):
    s, clock, _ = store
    first(s, clock)
    assert s.creator_discord_id(account) is None
    assert s.creator_discord_id("1") == A                # 잘못된 입력이 원장을 건드리지 않았다


def test_creator_discord_id_is_none_when_login_is_off(tmp_path):
    s = LinkStore(tmp_path / "links.db", login_enabled=False, now=Clock(), can_view_team=lambda _: True,
                  emergency_open=lambda _: False, verify_notice=lambda _: True)
    with sqlite3.connect(s.database) as db:
        db.execute("INSERT INTO account_links VALUES (?,?,?)", (A, 1, 1))
    assert s.creator_discord_id("1") is None
