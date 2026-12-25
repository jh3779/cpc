"""웹 로그인 선행 브랜치의 두 작업자 시험. tests/에 복사해 같은 대역으로 실행한다."""
import logging
from datetime import timedelta

import pytest

from server_guard import web_auth as wa
from server_guard.web_privacy import AccessLogFilter
from test_web_auth import FakeGitHub, A, _env


def workers(tmp_path):
    env = _env(tmp_path / "web.db", SERVER_GUARD_IDLE_SECONDS="30")
    gh = FakeGitHub()
    first, second = [wa.WebAuth.from_env(env, github=gh) for _ in range(2)]
    state, _ = first.start_login()
    user, token = first.finish_login(gh.code_for(A), state, state)
    return first, second, user, token


def test_revocation_reaches_the_worker_that_holds_the_token(tmp_path):
    first, second, user, token = workers(tmp_path)
    assert second.user_for(token) == user and first.github_token_for(token)
    second.revoke_user(A[0])
    assert first.user_for(token) is None and first.github_token_for(token) is None


@pytest.mark.parametrize("elapsed", [29, 30, 31])
def test_idle_boundary_across_workers(tmp_path, monkeypatch, elapsed):
    base = wa._now()
    monkeypatch.setattr(wa, "_now", lambda: base)
    first, second, user, token = workers(tmp_path)
    monkeypatch.setattr(wa, "_now", lambda: base + timedelta(seconds=elapsed))
    assert second.user_for(token) == (user if elapsed < 30 else None)
    assert bool(first.github_token_for(token)) == (elapsed < 30)


def test_access_log_removes_markers_from_exception_and_query():
    record = logging.LogRecord("test", logging.INFO, "", 1, "sensitive",
                               ("sensitive", "GET", "/callback?code=sensitive", "1.1", 403), None)
    record.exc_text = record.stack_info = "sensitive"
    assert AccessLogFilter().filter(record)
    assert "sensitive" not in logging.Formatter().format(record)
