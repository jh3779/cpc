"""운영 변경 알림 전송(봇 설계 6-3절·9절): 가짜 창구와 가짜 Discord만 쓴다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from server_guard import discord_ops_notice as on
from server_guard.discord_channel import TransportError

CHANNEL, BOT, PERSON = "100000000000000001", "200000000000000002", "300000000000000003"
START = datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


def notice(notice_id, kind="review_design"):
    return {"notice_id": notice_id, "kind": kind, "repo": "o/r", "change_key": "k",
            "url": f"https://ops.example.com/changes?notice={notice_id}", "created_at": START.isoformat()}


class FakeService:
    def __init__(self, *notices):
        self.notices, self.reports, self.report_down = list(notices), [], False
        self.replaced, self.list_down = [], False

    def request(self, method, path, *, body=None, query=None):
        if path == "/bot/ops-notices":
            if self.list_down:
                raise TransportError("down")
            return 200, {"notices": self.notices, "replaced": self.replaced}
        if self.report_down:
            raise TransportError("down")
        self.reports.append(body)
        return 200, {"status": "unverified"}


class FakeDiscord:
    """메시지를 ID 순으로 두고 새 것부터 페이지로 준다. `send_results`에 다음 전송의 실패를 넣는다."""

    def __init__(self, clock):
        self.clock, self.messages, self.posts, self.reads = clock, [], [], 0
        self.send_results, self.fail_read_at, self._next = [], None, 0
        self.on_read, self.fail_older = lambda: None, False

    def add(self, content, author=BOT, at=None):
        self._next += 1
        message_id = str(on.snowflake_at(at or self.clock.now) + self._next)
        self.messages.append({"id": message_id, "author": {"id": author}, "content": content})
        return message_id

    def request(self, method, path, *, body=None, query=None):
        assert path == f"/channels/{CHANNEL}/messages"
        if method == "POST":
            self.posts.append(body)
            result = self.send_results.pop(0) if self.send_results else None
            if isinstance(result, Exception):
                raise result
            if result is not None:
                return result
            return 200, {"id": self.add(body["content"])}
        self.reads += 1
        self.on_read()
        if self.reads == self.fail_read_at or (self.fail_older and "before" in query):
            return 500, None
        older = [m for m in self.messages if "before" not in query or int(m["id"]) < int(query["before"])]
        return 200, sorted(older, key=lambda m: int(m["id"]), reverse=True)[:query["limit"]]


def make(*notices, active=lambda: True, readable=lambda channel: True):
    clock = Clock()
    service, discord = FakeService(*notices), FakeDiscord(clock)

    def sender():
        return on.NoticeSender(on.NoticeService(service), discord, channel_id=CHANNEL, bot_user_id=BOT,
                               now=clock, is_active=active, can_read_history=readable)
    return clock, service, discord, sender


def started(clock, sender):
    """켜진 뒤 대기 시간이 지난 봇."""
    bot = sender()
    bot.service.transport.notices, held = [], bot.service.transport.notices
    bot.tick()
    bot.service.transport.notices = held
    clock.now += on.SEND_WAIT
    return bot


def test_sends_once_without_mentions_or_buttons_and_reports():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    bot.tick()
    assert service.reports == []              # 전송 응답의 ID로는 보고하지 않는다
    bot.tick()
    assert discord.posts == [{"content": "### 🔧 배포한 뒤 코드가 바뀌었습니다: 서버 구성 확인 필요\n"
                                         "📦 **저장소:** `o/r`\n\n"
                                         "서버나 DB가 필요한지 분석한 결과가 앞서 확인한 코드와 달라졌습니다.\n"
                                         "무엇이 달라졌는지 운영 화면에서 보고, 서버 구성을 바꿀지 정해 주세요.\n"
                                         "이 알림 때문에 CPC가 서버를 바꾸지는 않습니다.\n"
                                         "[운영 화면에서 확인하기](<https://ops.example.com/changes?notice=n1>)",
                              "allowed_mentions": {"parse": []}}]
    assert service.reports == [{"report_id": on.report_id_for("n1"), "notice_id": "n1",
                                "channel_id": CHANNEL, "message_id": discord.messages[0]["id"]}]


def test_nothing_is_sent_before_the_wait_after_start():
    clock, _, discord, sender = make(notice("n1"))
    bot = sender()
    bot.tick()
    assert discord.posts == []
    clock.now += on.SEND_WAIT
    bot.tick()
    assert len(discord.posts) == 1


def test_restart_between_send_and_report_reports_the_same_message():
    clock, service, discord, sender = make(notice("n1"))
    service.report_down = True
    bot = started(clock, sender)
    bot.tick()                                # 전송
    bot.tick()                                # 보고 실패
    service.report_down = False
    sender().tick()                           # 다시 켜진 직후에도 찾기와 보고는 한다
    assert len(discord.posts) == 1
    assert service.reports[0]["message_id"] == discord.messages[0]["id"]
    assert service.reports[0]["report_id"] == on.report_id_for("n1")


def test_a_late_first_request_is_not_sent_twice():
    clock, service, discord, sender = make(notice("n1"))
    bot = sender()
    bot.tick()                                # 첫 확인에서는 아직 없다
    discord.add(on.OpsNotice.parse(notice("n1")).text())   # 앞 요청이 대기 시간 안에 처리됐다
    clock.now += on.SEND_WAIT
    bot.tick()
    assert discord.posts == [] and len(service.reports) == 1


@pytest.mark.parametrize("failure", [TransportError("timeout"), (502, None), (200, {})])
def test_unknown_result_waits_before_sending_again(failure):
    clock, _, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    discord.send_results = [failure]
    bot.tick()
    bot.tick()
    assert len(discord.posts) == 1
    clock.now += on.SEND_WAIT
    bot.tick()
    assert len(discord.posts) == 2


def test_rate_limited_send_waits_as_told():
    clock, _, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    discord.send_results = [(429, {"retry_after": 90})]
    bot.tick()
    clock.now += MINUTE
    bot.tick()
    assert len(discord.posts) == 1
    clock.now += MINUTE
    bot.tick()
    assert len(discord.posts) == 2


@pytest.mark.parametrize("content,author", [
    ("<https://ops.example.com/changes?notice=n10>", BOT),
    ("<https://ops.example.com/changes?notice=n1>", PERSON),
])
def test_only_the_bots_own_exact_notice_counts_as_sent(content, author):
    clock, _, discord, sender = make(notice("n1"))
    discord.add(content, author=author)
    started(clock, sender).tick()
    assert len(discord.posts) == 1


def test_finds_a_message_several_pages_back():
    clock, service, discord, sender = make(notice("n1"))
    wanted = discord.add("<https://ops.example.com/changes?notice=n1>")
    for _ in range(250):
        discord.add("이야기", author=PERSON)
    started(clock, sender).tick()
    assert discord.posts == [] and service.reports[0]["message_id"] == wanted


def test_stops_reading_at_the_notice_creation_time():
    clock, _, discord, sender = make(notice("n1"))
    for _ in range(300):
        discord.add("옛 글", author=PERSON, at=START - timedelta(days=1))
    started(clock, sender).tick()
    assert discord.reads == 1 and len(discord.posts) == 1


@pytest.mark.parametrize("page", [1, 2])
def test_a_failed_page_sends_nothing(page):
    clock, service, discord, sender = make(notice("n1"))
    for _ in range(150):
        discord.add("이야기", author=PERSON)
    discord.fail_read_at = page
    started(clock, sender).tick()
    assert discord.posts == [] and service.reports == []


def test_no_history_permission_sends_nothing():
    clock, _, discord, sender = make(notice("n1"), readable=lambda channel: False)
    started(clock, sender).tick()
    assert discord.posts == [] and discord.reads == 0


def test_a_notice_dropped_from_the_list_is_not_sent():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    service.notices.clear()
    bot.tick()
    assert discord.posts == [] and discord.reads == 0


def test_standby_bot_sends_nothing_and_waits_again_after_taking_over():
    state = {"active": True}
    clock, _, discord, sender = make(notice("n1"), active=lambda: state["active"])
    bot = started(clock, sender)
    state["active"] = False
    bot.tick()
    assert discord.posts == []
    state["active"] = True
    clock.now += MINUTE
    bot.tick()
    assert discord.posts == []
    clock.now += MINUTE
    bot.tick()
    assert len(discord.posts) == 1


def replaced(notice_id):
    return {"notice_id": notice_id, "created_at": START.isoformat()}


def test_a_replaced_notice_with_a_message_is_reported_but_not_sent():
    clock, service, discord, sender = make()
    wanted = discord.add("<https://ops.example.com/changes?notice=n1>")
    service.replaced = [replaced("n1")]
    sender().tick()                           # 다시 켜진 직후에도 보고한다
    assert discord.posts == []
    assert [(r["notice_id"], r["message_id"]) for r in service.reports] == [("n1", wanted)]


def test_a_replaced_notice_without_a_message_is_searched_only_until_the_wait():
    clock, service, discord, sender = make()
    service.replaced = [replaced("n1")]
    bot = sender()
    bot.tick()
    clock.now += on.SEND_WAIT
    bot.tick()
    bot.tick()
    assert discord.reads == 2 and discord.posts == [] and service.reports == []


def test_a_notice_replaced_after_an_unknown_send_is_still_reported():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    discord.send_results = [TransportError("timeout")]
    bot.tick()
    service.notices, service.replaced = [], [replaced("n1")]
    bot.tick()                                # 아직 안 보인다. 대기 시간 안에는 단정하지 않는다
    wanted = discord.add(on.OpsNotice.parse(notice("n1")).text())
    bot.tick()
    assert [r["message_id"] for r in service.reports] == [wanted]
    assert len(discord.posts) == 1


def test_a_held_notice_that_returns_is_sent_once():
    clock, service, discord, sender = make()
    bot = started(clock, sender)
    service.replaced = [replaced("n1")]       # 저장소를 볼 수 없어 보류
    bot.tick()
    assert discord.posts == []
    service.notices, service.replaced = [notice("n1")], []    # 다시 볼 수 있게 됨
    bot.tick()
    bot.tick()
    assert len(discord.posts) == 1
    assert {r["notice_id"] for r in service.reports} == {"n1"}


def test_a_failure_in_older_history_does_not_block_a_new_notice():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    long_ago = START - timedelta(hours=12)
    wanted = discord.add("<https://ops.example.com/changes?notice=n0>", at=long_ago)
    for _ in range(100):
        discord.add("이야기", author=PERSON, at=START - timedelta(minutes=15))
    service.replaced = [{"notice_id": "n0", "created_at": long_ago.isoformat()}]
    discord.fail_older = True
    bot.tick()
    assert len(discord.posts) == 1 and service.reports == []
    bot.tick()                                # 옛 기록은 여전히 실패하지만 새 알림은 보고한다
    assert len(discord.posts) == 1
    assert [r["notice_id"] for r in service.reports] == ["n1"]
    discord.fail_older = False
    bot.tick()                                # 읽지 못했던 것은 「없다」로 굳히지 않았다
    assert ("n0", wanted) in [(r["notice_id"], r["message_id"]) for r in service.reports]


def test_the_reported_message_stays_the_same_across_a_failed_read():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    text = on.OpsNotice.parse(notice("n1")).text()
    first = discord.add(text, at=START)
    for _ in range(100):
        discord.add("이야기", author=PERSON, at=START + timedelta(seconds=1))
    discord.add(text, at=START + timedelta(seconds=2))      # 두 번 올라간 알림(K-91)
    discord.fail_older = True
    bot.tick()
    assert service.reports == [] and discord.posts == []
    discord.fail_older = False
    bot.tick()
    assert [r["message_id"] for r in service.reports] == [first]


def test_a_late_first_request_after_a_resend_does_not_change_the_reported_message():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    discord.send_results = [TransportError("timeout")]
    bot.tick()
    clock.now += on.SEND_WAIT
    late = []
    plain = discord.request

    def first_arrives_before_the_resend(method, path, **kwargs):
        if method == "POST" and not late:
            late.append(discord.add(on.OpsNotice.parse(notice("n1")).text()))
        return plain(method, path, **kwargs)

    discord.request = first_arrives_before_the_resend
    bot.tick()                                # 재전송. 앞 요청도 그사이 올라갔다(K-91)
    service.report_down = True
    bot.tick()
    service.report_down = False
    bot.tick()
    assert len(discord.messages) == 2 and len(discord.posts) == 2
    assert [r["message_id"] for r in service.reports] == late


def test_a_sent_message_not_yet_visible_is_not_sent_again_within_the_wait():
    clock, _, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    discord.send_results = [(200, {"id": "1"})]      # 성공 응답인데 기록에는 아직 없다
    bot.tick()
    bot.tick()
    assert len(discord.posts) == 1


def test_the_reported_message_does_not_depend_on_other_notices():
    clock, service, discord, sender = make(notice("n1"))
    discord.add("<https://ops.example.com/changes?notice=n1>", at=START - timedelta(hours=1))   # 만들기 전의 글
    wanted = discord.add("<https://ops.example.com/changes?notice=n1>", at=START)
    service.replaced = [{"notice_id": "n0", "created_at": (START - timedelta(hours=2)).isoformat()}]
    sender().tick()
    assert [r["message_id"] for r in service.reports] == [wanted]


def test_a_failed_list_keeps_the_told_wait():
    clock, service, discord, sender = make(notice("n1"))
    bot = started(clock, sender)
    discord.send_results = [(429, {"retry_after": 90})]
    bot.tick()
    service.list_down = True
    clock.now += timedelta(seconds=10)
    bot.tick()
    service.list_down = False
    clock.now += timedelta(seconds=10)
    bot.tick()
    assert len(discord.posts) == 1


@pytest.mark.parametrize("already_sent", [False, True])
def test_nothing_is_sent_or_reported_when_the_lease_ends_while_reading(already_sent):
    state = {"active": True}
    clock, service, discord, sender = make(notice("n1"), active=lambda: state["active"])
    bot = started(clock, sender)
    if already_sent:
        discord.add(on.OpsNotice.parse(notice("n1")).text())
    discord.on_read = lambda: state.update(active=False)
    bot.tick()
    assert discord.posts == [] and service.reports == []


@pytest.mark.parametrize("change", [
    {"kind": "other"}, {"repo": "../x"}, {"created_at": "2027-01-11T09:00:00"},
    {"url": "https://ops.example.com/changes?notice=n2"}, {"url": "javascript:alert(1)"},
])
def test_malformed_notices_are_skipped(change):
    clock, _, discord, sender = make({**notice("n1"), **change})
    started(clock, sender).tick()
    assert discord.posts == []


@pytest.mark.parametrize("kind", list(on.KIND_TEXTS))
def test_every_kind_keeps_the_notice_value_readable_from_the_message(kind):
    url = "https://ops.example.com/changes?notice=n1"
    text = on.OpsNotice("n1", kind, "o/r", url, datetime(2027, 1, 1, tzinfo=timezone.utc)).text()
    assert on._notice_values(text) == {"n1"}
    assert len(text) <= 2000
