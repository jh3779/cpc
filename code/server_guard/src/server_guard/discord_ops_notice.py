"""Discord 봇의 운영 변경 알림 전송(봇 설계 6-3절). 서비스가 만든 알림을 팀 채널로 보내고 성공만 보고한다.

- 봇에는 쓰는 표가 없다(8-1절). 보내기 전에 팀 채널에서 **봇 자신이 보낸** 같은 `notice` 링크를 찾는다.
- 「없다」는 판단은 기록 보기 권한을 확인했고 알림을 만든 시각까지 끝까지 읽었을 때만 한다.
- 전송 응답의 메시지 ID로는 보고하지 않는다. 다음 주기에 채널 기록에서 찾아 보고해, 모든 보고가 같은 기준을 거친다.
- 앞선 전송의 결과를 모를 수 있으면(켜지거나 넘겨받은 직후, 시간 초과·끊김·5xx 뒤) 대기 시간 전에는 보내지 않는다.
- ⬜ 채널 보기·기록 보기 권한 계산은 주입한 `can_read_history`가 한다.
- `GET /bot/ops-notices`의 응답은 `{"notices": [...], "replaced": [...]}`이고 없으면 빈 배열이다(운영 작업과 2026-12-26 합의).
  `replaced`는 성공 보고 없이 대체됐거나, 저장소를 볼 수 없어 보류한 알림이다. 이미 올린 메시지가 있으면 보고만 하고,
  없어도 새로 보내지 않는다. 보류한 알림이 `notices`로 돌아오면 다른 알림처럼 보낸다.
"""
from __future__ import annotations

import hashlib
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .discord_channel import Transport, TransportError
from .web_github import valid_full_name

SEND_WAIT = timedelta(minutes=1)             # 설정값, 근거 없는 임시값. 전송 제한 시간보다 길게 둔다
CLOCK_MARGIN = timedelta(minutes=5)          # 서버와 Discord의 시계 차이 여유(설정값, 임시값)
PAGE = 100
_EPOCH_MS = 1420070400000
_URL = re.compile(r"https?://[^\s<>]+")
# 종류마다 (제목, 본문, 링크 이름). 문구는 견본 17~21번(2026-12-29 확정).
_BROKEN = "배포한 뒤 코드가 바뀌었습니다"
_LOOK = "운영 화면에서 확인하기"
KIND_TEXTS = {
    "review_design": (
        f"🔧 {_BROKEN}: 서버 구성 확인 필요",
        "서버나 DB가 필요한지 분석한 결과가 앞서 확인한 코드와 달라졌습니다.\n"
        "무엇이 달라졌는지 운영 화면에서 보고, 서버 구성을 바꿀지 정해 주세요.\n"
        "이 알림 때문에 CPC가 서버를 바꾸지는 않습니다.",
        _LOOK,
    ),
    "check_config": (
        f"⚙️ {_BROKEN}: 설정 확인 필요",
        "환경변수, 포트, 시작 명령처럼 앱을 실행하는 데 필요한 설정이 앞서 확인한 코드와 달라졌습니다.\n"
        "새 코드를 배포하기 전에 무엇이 달라졌는지 운영 화면에서 확인해 주세요.\n"
        "이 알림 때문에 CPC가 서버나 설정을 바꾸지는 않습니다.",
        _LOOK,
    ),
    "unverified": (
        "❓ 바뀐 코드에서 확인하지 못한 항목이 있습니다",
        "배포한 뒤 코드가 바뀌었지만, CPC가 일부 또는 전체 항목을 분석하지 못했습니다.\n"
        "달라진 것이 없다는 뜻이 아닙니다.\n"
        "운영 화면에서 확인하지 못한 항목을 보고, 새 코드를 배포하기 전에 직접 확인해 주세요.",
        _LOOK,
    ),
    "unwatchable": (
        "🔒 저장소를 볼 수 없어 새 코드 확인을 멈췄습니다",
        "저장소가 비공개로 바뀌었거나 삭제됐을 수 있습니다.\n"
        "다시 확인할 때까지 코드가 바뀌어도 알림이 오지 않습니다. 배포한 서버는 그대로입니다.\n"
        "저장소를 확인한 뒤 운영 화면에서 「새 커밋 확인」을 눌러 주세요.",
        _LOOK,
    ),
    "cleared": (
        "✅ 서버 구성과 설정을 바꾸지 않아도 됩니다",
        "앞서 확인을 요청한 코드 변경이 원래대로 돌아왔습니다.\n따로 하실 일은 없습니다.",
        "운영 화면에서 보기",
    ),
}


def snowflake_at(moment: datetime) -> int:
    """그 시각에 만든 Discord 메시지 ID의 하한."""
    return max(int(moment.timestamp() * 1000) - _EPOCH_MS, 0) << 22


def report_id_for(notice_id: str) -> str:
    """재시작 뒤에도 같은 보고 ID."""
    return "ops-" + hashlib.sha256(notice_id.encode("utf-8")).hexdigest()[:40]


def _notice_values(text: str) -> set[str]:
    """글 안의 링크에 든 `notice` 값들."""
    found: set[str] = set()
    for url in _URL.findall(text):
        found.update(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("notice", []))
    return found


@dataclass(frozen=True)
class OpsNotice:
    notice_id: str
    kind: str
    repo: str
    url: str
    created_at: datetime

    def text(self) -> str:
        title, body, label = KIND_TEXTS[self.kind]
        # 링크를 <>로 감싼다: 미리보기를 끄고, 중복을 찾을 때 닫는 괄호가 주소에 붙지 않게 한다.
        return f"### {title}\n📦 **저장소:** `{self.repo}`\n\n{body}\n[{label}](<{self.url}>)"

    @classmethod
    def parse(cls, item: Any) -> OpsNotice | None:
        """형식이 어긋난 알림은 보내지 않는다. 링크의 `notice` 값은 알림 ID와 같아야 중복을 찾을 수 있다."""
        if not isinstance(item, dict):
            return None
        values = [item.get(key) for key in ("notice_id", "kind", "repo", "url", "created_at")]
        if not all(isinstance(value, str) and value for value in values):
            return None
        notice_id, kind, repo, url, created = values
        if (kind not in KIND_TEXTS or not valid_full_name(repo) or len(notice_id) > 100
                or not _URL.fullmatch(url) or _notice_values(url) != {notice_id}):
            return None
        try:
            created_at = datetime.fromisoformat(created)
        except ValueError:
            return None
        return cls(notice_id, kind, repo, url, created_at) if created_at.tzinfo else None


@dataclass(frozen=True)
class ReplacedNotice:
    """`replaced`의 알림(대체됐거나 보류). 앞서 올린 메시지를 찾아 보고할 때만 쓴다."""

    notice_id: str
    created_at: datetime

    @classmethod
    def parse(cls, item: Any) -> ReplacedNotice | None:
        if not isinstance(item, dict):
            return None
        notice_id, created = item.get("notice_id"), item.get("created_at")
        if not (isinstance(notice_id, str) and 0 < len(notice_id) <= 100 and isinstance(created, str)):
            return None
        try:
            created_at = datetime.fromisoformat(created)
        except ValueError:
            return None
        return cls(notice_id, created_at) if created_at.tzinfo else None


class NoticeService:
    """`ops_notices` 범위의 알림 목록과, `deliveries`까지 필요한 성공 보고."""

    def __init__(self, transport: Transport) -> None:
        self.transport = transport

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        try:
            status, data = self.transport.request(method, path, body=body)
        except TransportError:
            return None
        return data if status == 200 and isinstance(data, dict) else None

    def notices(self) -> tuple[list[OpsNotice], list[ReplacedNotice]] | None:
        """(보낼 알림, 대체된 알림). 조회에 실패하면 None — 빈 목록과 구분한다."""
        data = self._call("GET", "/bot/ops-notices")
        items = data.get("notices") if data else None
        if not isinstance(items, list):
            return None
        replaced = data.get("replaced")
        return ([n for n in map(OpsNotice.parse, items) if n is not None],
                [n for n in map(ReplacedNotice.parse, replaced if isinstance(replaced, list) else []) if n is not None])

    def report(self, notice_id: str, channel_id: str, message_id: str) -> bool:
        return self._call("POST", "/bot/deliveries", {
            "report_id": report_id_for(notice_id), "notice_id": notice_id,
            "channel_id": channel_id, "message_id": message_id,
        }) is not None


class NoticeSender:
    """`tick`마다 남은 알림을 팀 채널 하나로 보낸다. 상태는 메모리에만 있다(대기 시각, 올리지 않은 것으로 본 알림)."""

    def __init__(self, service: NoticeService, discord: Transport, *, channel_id: str, bot_user_id: str,
                 now: Callable[[], datetime], is_active: Callable[[], bool],
                 can_read_history: Callable[[str], bool], wait: timedelta = SEND_WAIT) -> None:
        self.service, self.discord = service, discord
        self.channel_id, self.bot_user_id = channel_id, bot_user_id
        self.now, self.is_active, self.can_read_history = now, is_active, can_read_history
        self.wait = wait
        self._active_since: datetime | None = None
        self._hold: dict[str, datetime] = {}
        self._absent: set[str] = set()        # `replaced`에 있고 채널에 없던 알림. 거기 있는 동안 다시 찾지 않는다

    def tick(self) -> None:
        if not self.is_active():              # 대기 봇은 보내지 않는다(3-4절). 다시 맡으면 처음처럼 기다린다
            self._release()
            return
        now = self.now()
        if self._active_since is None:
            self._active_since = now
        fetched = self.service.notices()
        if fetched is None:                   # 목록을 못 받았으면 대기 시각을 그대로 둔다
            return
        pending, replaced = fetched
        live = {notice.notice_id for notice in pending}
        replaced = [notice for notice in replaced if notice.notice_id not in live]
        gone = {notice.notice_id for notice in replaced}
        self._hold = {key: until for key, until in self._hold.items() if key in live or key in gone}
        self._absent &= gone
        lookups = [notice for notice in replaced if notice.notice_id not in self._absent]
        if not (pending or lookups) or not self._allowed():
            return
        sent, covered = self._sent_messages(min(n.created_at for n in [*pending, *lookups]) - CLOCK_MARGIN)

        def read_past(created_at: datetime) -> bool:
            """그 알림을 만든 시각까지 빠짐없이 읽었는가. 아니면 「없다」고 말할 수 없다."""
            return covered is not None and (covered == 0 or covered < snowflake_at(created_at - CLOCK_MARGIN))

        def first_sent(notice_id: str, created_at: datetime) -> str | None:
            """그 알림을 만든 뒤(시계 여유 포함) 가장 먼저 보낸 메시지. 함께 읽는 알림이 달라도 같은 값이 나온다."""
            floor = snowflake_at(created_at - CLOCK_MARGIN)
            return min((i for i in sent.get(notice_id, ()) if int(i) >= floor), key=int, default=None)

        # 그 범위를 다 읽기 전에는 보고도 하지 않는다 — 더 오래된 메시지가 나오면 같은 보고 ID에 다른 메시지 ID가 간다
        for old in lookups:                   # 새로 보내지 않는다. 올린 것이 있으면 보고만 한다
            if not read_past(old.created_at):
                continue
            message_id = first_sent(old.notice_id, old.created_at)
            if message_id is None:
                if now >= max(self._active_since + self.wait, self._hold.get(old.notice_id, now)):
                    self._absent.add(old.notice_id)
            elif not self._report(old.notice_id, message_id):
                return
        for notice in pending:
            if not read_past(notice.created_at):
                continue
            message_id = first_sent(notice.notice_id, notice.created_at)
            if message_id is None:
                if now < max(self._active_since + self.wait, self._hold.get(notice.notice_id, now)):
                    continue
                if not self.is_active():      # 기록을 읽는 사이 실행권이 끝날 수 있다
                    self._release()
                    return
                self._send(notice)            # 보고는 다음 주기에 채널 기록에서 고른 메시지로 한다
            elif not self._report(notice.notice_id, message_id):
                return

    def _release(self) -> None:
        self._active_since = None
        self._absent.clear()                  # 그사이 다른 봇이 올렸을 수 있다

    def _report(self, notice_id: str, message_id: str) -> bool:
        """실행권이 있을 때만 보고한다. 실행권이 끝났으면 False. 보고 실패는 다음 주기에 다시 한다."""
        if not self.is_active():
            self._release()
            return False
        self.service.report(notice_id, self.channel_id, message_id)
        return True

    def _allowed(self) -> bool:
        try:
            return self.can_read_history(self.channel_id) is True
        except Exception:
            return False

    def _sent_messages(self, since: datetime) -> tuple[dict[str, list[str]], int | None]:
        """(봇이 `since` 뒤에 보낸 메시지의 `notice` 값 → 메시지 ID들, 빠짐없이 읽은 범위의 가장 작은 메시지 ID).

        중간에 읽기에 실패해도 그때까지 찾은 것은 돌려준다.
        범위 값은 기록을 끝까지 읽었으면 0, 아무것도 못 읽었으면 None.
        """
        floor, before = snowflake_at(since), None
        found: dict[str, list[str]] = {}
        covered: int | None = None
        while True:
            query = {"limit": PAGE} if before is None else {"limit": PAGE, "before": before}
            try:
                status, page = self.discord.request("GET", f"/channels/{self.channel_id}/messages", query=query)
            except TransportError:
                return found, covered
            if status != 200 or not isinstance(page, list):
                return found, covered
            ids = []
            for message in page:              # Discord는 새 것부터 준다
                try:
                    message_id = str(message["id"])
                    ids.append(int(message_id))
                    if message["author"]["id"] != self.bot_user_id or int(message_id) < floor:
                        continue
                    for value in _notice_values(str(message.get("content", ""))):
                        found.setdefault(value, []).append(message_id)
                except (KeyError, TypeError, ValueError):
                    return found, covered
            if len(page) < PAGE:
                return found, 0
            if before is not None and min(ids) >= int(before):
                return found, covered         # 더 앞으로 넘어가지 않는 응답
            covered = min(ids)
            if covered < floor:
                return found, covered
            before = str(covered)

    def _send(self, notice: OpsNotice) -> None:
        body = {"content": notice.text(), "allowed_mentions": {"parse": []}}
        try:
            status, data = self.discord.request("POST", f"/channels/{self.channel_id}/messages", body=body)
        except TransportError:
            status, data = None, None
        if status == 429:                     # 올라가지 않았다. 알려 준 시간만큼 기다린다
            retry = data.get("retry_after") if isinstance(data, dict) else None
            seconds = retry if isinstance(retry, (int, float)) and retry > 0 else self.wait.total_seconds()
            self._hold[notice.notice_id] = self.now() + timedelta(seconds=seconds)
        elif status is None or status >= 500 or status in (200, 201):
            self._hold[notice.notice_id] = self.now() + self.wait    # 올라갔거나 올라갔는지 모른다. 기록에 보일 시간을 둔다
