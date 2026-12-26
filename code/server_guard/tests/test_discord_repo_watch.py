"""저장소 새 커밋 확인기(봇 설계 6-3절·9절): 가짜 창구와 가짜 GitHub만 쓴다."""
from __future__ import annotations

import io
import urllib.error
import urllib.request
import urllib.response
from datetime import datetime, timedelta, timezone
from email.message import Message

import pytest

from server_guard import discord_repo_watch as rw
from server_guard.discord_channel import TransportError

OLD, NEW = "ab" * 20, "cd" * 20
START = datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


class FakeService:
    def __init__(self, watches):
        self.watches, self.heads, self.checks, self.down, self.calls = watches, [], [], False, 0

    def request(self, method, path, *, body=None, query=None):
        self.calls += 1
        if self.down:
            raise TransportError("down")
        if path == "/bot/repo-watches":
            return 200, {"watches": self.watches}
        (self.heads if path == "/bot/repo-heads" else self.checks).append(body)
        return 200, {"status": "accepted" if path == "/bot/repo-heads" else "recorded"}


class _Res(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def http_error(code, **headers):
    message = Message()
    for key, value in headers.items():
        message[key.replace("_", "-")] = str(value)
    return urllib.error.HTTPError("https://api.github.com/x", code, "x", message, None)


class FakeGitHub:
    """저장소 이름별로 응답(커밋 글자 또는 HTTPError·OSError)을 정한다. 부른 시각과 저장소를 남긴다."""

    def __init__(self, clock, answers=None):
        self.clock, self.answers, self.calls = clock, answers or {}, []

    def open(self, req, timeout=None):
        repo = req.full_url.split("/repos/")[1].split("/commits/")[0]
        self.calls.append((self.clock.now, repo))
        assert req.get_header("Authorization") is None
        answer = self.answers.get(repo, OLD)
        if isinstance(answer, Exception):
            raise answer
        return _Res(answer.encode())


def watch(number, seen=OLD, repo=None):
    return {"watch_id": f"w{number}", "repo": repo or f"o/r{number}", "branch": "main", "last_seen_sha": seen}


def make(watches, answers=None, active=lambda: True):
    clock = Clock()
    service, github = FakeService(watches), FakeGitHub(clock, answers)
    watcher = rw.RepoWatcher(rw.WatchService(service), rw.GitHubHeads(github), now=clock, is_active=active)
    return clock, service, github, watcher


def run(clock, watcher, minutes):
    for _ in range(minutes):
        watcher.tick()
        clock.now += MINUTE


@pytest.mark.parametrize("targets,minutes", [(1, 5), (4, 5), (5, 10), (10, 10), (11, 11), (12, 12)])
def test_check_interval_follows_the_number_of_targets(targets, minutes):
    assert rw.check_interval(targets) == timedelta(minutes=minutes)


def test_unchanged_head_is_recorded_as_checked_only():
    clock, service, _, watcher = make([watch(1)])
    watcher.tick()
    assert service.heads == []
    assert service.checks == [{"watch_ids": ["w1"], "checked_at": START.isoformat()}]


def test_new_head_is_reported_again_until_the_service_moves_last_seen():
    clock, service, _, watcher = make([watch(1)], {"o/r1": NEW})
    run(clock, watcher, 6)
    assert [(h["watch_id"], h["head_sha"]) for h in service.heads] == [("w1", NEW), ("w1", NEW)]
    assert len(service.checks) == 2


def test_two_watches_of_one_branch_share_one_github_request():
    _, service, github, watcher = make([watch(1, repo="o/r"), watch(2, seen=NEW, repo="o/r")], {"o/r": NEW})
    watcher.tick()
    assert len(github.calls) == 1
    assert [h["watch_id"] for h in service.heads] == ["w1"]
    assert service.checks[0]["watch_ids"] == ["w1", "w2"]


def test_checks_are_split_so_no_request_holds_more_than_the_limit():
    watches = [watch(n, repo="o/r") for n in range(1001)]
    _, service, _, watcher = make(watches)
    watcher.tick()
    assert [len(body["watch_ids"]) for body in service.checks] == [500, 500, 1]
    assert {body["checked_at"] for body in service.checks} == {START.isoformat()}
    assert [i for body in service.checks for i in body["watch_ids"]] == [w["watch_id"] for w in watches]


def test_not_found_is_reported_and_left_out_of_checks():
    _, service, _, watcher = make([watch(1)], {"o/r1": http_error(404)})
    watcher.tick()
    assert service.heads == [{"watch_id": "w1", "observed_at": START.isoformat(), "error": "not_found"}]
    assert service.checks == []


@pytest.mark.parametrize("answer", [
    http_error(403, x_ratelimit_remaining=5), http_error(500), http_error(422), http_error(301),
    TimeoutError(), "not-a-sha",
])
def test_other_failures_report_nothing(answer):
    _, service, _, watcher = make([watch(1)], {"o/r1": answer})
    watcher.tick()
    assert service.heads == [] and service.checks == [] and watcher.paused_until is None


@pytest.mark.parametrize("answer,pause", [
    (http_error(429), timedelta(minutes=10)),
    (http_error(429, retry_after=180), timedelta(minutes=3)),
    (http_error(403, x_ratelimit_remaining=0), timedelta(minutes=10)),
    (http_error(403, x_ratelimit_remaining=5, retry_after=180), timedelta(minutes=3)),
    (http_error(403, x_ratelimit_remaining=0, x_ratelimit_reset=int(START.timestamp()) + 1800),
     timedelta(minutes=30)),
])
def test_rate_limit_stops_every_request_then_resumes_with_the_delayed_target(answer, pause):
    clock, service, github, watcher = make([watch(1), watch(2)], {"o/r1": answer})
    watcher.tick()
    assert watcher.paused_until == START + pause
    github.answers.clear()
    run(clock, watcher, int(pause / MINUTE))
    assert len(github.calls) == 1 and service.heads == []
    watcher.tick()
    assert github.calls[-1][1] == "o/r1"


def test_a_denied_repository_does_not_stop_the_others():
    clock, service, github, watcher = make([watch(1), watch(2)], {"o/r1": http_error(403, x_ratelimit_remaining=5)})
    run(clock, watcher, 2)
    assert [repo for _, repo in github.calls] == ["o/r1", "o/r2"]
    assert service.checks[0]["watch_ids"] == ["w2"]


def test_eleven_targets_stay_within_the_hourly_limit():
    clock, _, github, watcher = make([watch(n) for n in range(11)])
    for _ in range(360):                      # 10초마다 1시간
        watcher.tick()
        clock.now += timedelta(seconds=10)
    times = [at for at, _ in github.calls]
    assert len(times) <= 60
    assert all(later - earlier >= MINUTE for earlier, later in zip(times, times[1:]))
    assert len({repo for _, repo in github.calls}) == 11


def test_service_outage_keeps_the_last_list_and_reports_again_later():
    clock, service, github, watcher = make([watch(1)], {"o/r1": NEW})
    watcher.tick()
    service.down = True
    run(clock, watcher, 6)
    assert len(github.calls) == 2
    service.down = False
    run(clock, watcher, 5)
    assert [h["head_sha"] for h in service.heads] == [NEW, NEW]


def test_standby_bot_does_nothing():
    _, service, github, watcher = make([watch(1)], active=lambda: False)
    assert watcher.tick() is None
    assert service.calls == 0 and github.calls == []


def test_a_slow_list_does_not_shorten_the_github_spacing():
    clock, service, github, watcher = make([watch(1), watch(2)])
    plain = service.request

    def slow_once(method, path, **kwargs):
        service.request = plain
        clock.now += timedelta(seconds=8)
        return plain(method, path, **kwargs)

    service.request = slow_once
    watcher.tick()                            # 8초에 첫 요청
    clock.now = START + MINUTE
    watcher.tick()
    assert len(github.calls) == 1
    clock.now = START + timedelta(seconds=68)
    watcher.tick()
    assert [at - START for at, _ in github.calls] == [timedelta(seconds=8), timedelta(seconds=68)]


@pytest.mark.parametrize("checks_before_loss,github_calls", [(1, 0), (2, 1)])
def test_nothing_is_reported_after_the_lease_ends_midway(checks_before_loss, github_calls):
    answers = iter([True] * checks_before_loss)
    _, service, github, watcher = make([watch(1)], {"o/r1": NEW}, active=lambda: next(answers, False))
    assert watcher.tick() is None
    assert len(github.calls) == github_calls
    assert service.heads == [] and service.checks == []


def test_the_next_batch_is_not_sent_after_the_lease_ends():
    state = {"active": True}
    _, service, _, watcher = make([watch(n, repo="o/r") for n in range(501)], active=lambda: state["active"])
    plain = service.request

    def lose_after_first_batch(method, path, **kwargs):
        if path == "/bot/repo-checks":
            state["active"] = False
        return plain(method, path, **kwargs)

    service.request = lose_after_first_batch
    watcher.tick()
    assert [len(body["watch_ids"]) for body in service.checks] == [500]


def test_service_transport_does_not_follow_a_redirect_with_the_credential(monkeypatch):
    seen = []

    class Moved(urllib.request.HTTPSHandler):
        def https_open(self, req):
            seen.append(req.full_url)
            headers = Message()
            headers["Location"] = "https://elsewhere.example.net/x"
            res = urllib.response.addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
            res.msg = "Found"
            return res

    monkeypatch.setenv("BOT_TOKEN", "value-for-test")
    transport = rw.BearerTransport("BOT_TOKEN", "https://example.com",
                                   opener=urllib.request.build_opener(rw._NoRedirect, Moved))
    assert transport.request("GET", "/bot/repo-watches") == (302, None)
    assert seen == ["https://example.com/bot/repo-watches"]
    assert any(isinstance(h, rw._NoRedirect)
               for h in rw.BearerTransport("BOT_TOKEN", "https://example.com").opener.handlers)


def test_bad_watch_rows_are_skipped():
    _, _, github, watcher = make([{"watch_id": "w0", "repo": "../x", "branch": "main"}, watch(1)])
    watcher.tick()
    assert [repo for _, repo in github.calls] == ["o/r1"]


def test_service_transport_requires_https_and_sends_the_bot_credential(monkeypatch):
    with pytest.raises(ValueError):
        rw.BearerTransport("BOT_TOKEN", "http://example.com")
    monkeypatch.setenv("BOT_TOKEN", "value-for-test")
    _, headers, _ = rw.BearerTransport("BOT_TOKEN", "https://example.com").build("GET", "/bot/repo-watches")
    assert headers["Authorization"] == "Bearer value-for-test"
