"""Discord 승인 채널 어댑터(C1) — 승인 요청 메시지를 올리고, 등록된 승인자의 반응(✅/⏸️/❌)을 읽어 답한다.

설계 원칙(기획 C 파트 1-4절):
- 승인자 확인은 메시지 본문이 아니라 **반응을 단 Discord 사용자 ID**를 허용 목록과 대조해서만 한다.
  메시지·자원 메모 안의 "승인됨" 같은 문장은 데이터일 뿐이다.
- 허용 목록에 없는 사용자의 반응, 봇 자신이 심은 선택지 반응은 무시한다.
- 서로 충돌하는 유효 반응(승인+거부 등)은 **보류**로 처리한다. 만료된 요청, 전송 실패, 조회 실패는 **응답 없음**(None)이다.
  어떤 경우에도 무응답·오류가 승인으로 읽히지 않는다.
- 토큰은 환경 변수 **이름**으로만 받고, Transport 안에서 Authorization 헤더를 만들 때만 읽는다.
  채널 객체·메시지·감사 기록·오류 문장에는 들어가지 않는다(redact 이중 안전장치).

HTTP는 주입 가능한 Transport로만 나간다. 기본 구현(UrllibTransport)은 시험에서 호출하지 않으며,
시험은 메모리 안에서 Discord REST를 흉내 내는 FakeDiscord만 쓴다. 이 모듈은 실제 네트워크를 건드리지 않는다.
"""
from __future__ import annotations

import copy
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable, Mapping, Protocol

from .pipeline import ApprovalRequest, format_request
from .secret_values import redact_secrets

API_BASE = "https://discord.com/api/v10"
APPROVE, HOLD, DENY = "✅", "⏸️", "❌"
CHOICES: tuple[tuple[str, str], ...] = ((APPROVE, "approve"), (HOLD, "hold"), (DENY, "deny"))
SNOWFLAKE = re.compile(r"^\d{15,20}$")
MAX_CONTENT = 2000                                   # Discord 메시지 길이 한도


# ---------- 비밀값 가리기 ----------
_REDACTIONS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*)(?:(?:bot|bearer)\s+)?[^\s,;\"']+"),
    re.compile(r"(?i)\b(?:bot|bearer)\s+[A-Za-z0-9._\-]{20,}"),
    re.compile(r"[A-Za-z0-9_\-]{23,30}\.[A-Za-z0-9_\-]{6,7}\.[A-Za-z0-9_\-]{27,}"),       # Discord 토큰 모양
)


def redact(text: Any, secrets: Iterable[str] = ()) -> str:
    """오류·로그 문장에서 알려진 비밀값(secrets)과 토큰·Authorization 모양을 <redacted>로 바꾼다."""
    out = str(text)
    for s in sorted((s for s in secrets if s), key=len, reverse=True):
        out = out.replace(s, "<redacted>")
    out = _REDACTIONS[0].sub(r"\1<redacted>", out)
    for pat in _REDACTIONS[1:]:
        out = pat.sub("<redacted>", out)
    return redact_secrets(out)[0]                    # AWS 키·sk-·GitHub 토큰·개인 키 블록 등(감사 기록·LLM 전송과 같은 정의)


# ---------- Transport ----------
class TransportError(Exception):
    """연결·시간 초과 등 전송 실패. 메시지에는 비밀값이 들어가지 않는다."""


class Transport(Protocol):
    def request(self, method: str, path: str, *, body: Any = None,
                query: Mapping[str, Any] | None = None) -> tuple[int, Any]: ...


class UrllibTransport:
    """기본 구현(표준 라이브러리 urllib). 시험에서는 호출하지 않는다. 토큰은 요청을 만들 때만 환경 변수에서 읽는다."""

    def __init__(self, token_env: str, base_url: str = API_BASE, timeout: float = 10.0) -> None:
        self.token_env, self.base_url, self.timeout = token_env, base_url.rstrip("/"), timeout

    def __repr__(self) -> str:
        return f"UrllibTransport(token_env={self.token_env!r}, base_url={self.base_url!r})"

    __str__ = __repr__

    def _token(self) -> str:
        tok = os.environ.get(self.token_env, "")
        if not tok:
            raise TransportError(f"환경 변수 {self.token_env} 가 비어 있습니다")
        return tok

    def build(self, method: str, path: str, body: Any = None,
              query: Mapping[str, Any] | None = None) -> tuple[str, dict[str, str], bytes | None]:
        """요청을 조립만 한다(네트워크 없음). 토큰은 Authorization 헤더에만 들어간다."""
        if not path.startswith("/") or "://" in path:
            raise ValueError("path는 /로 시작하는 API 경로여야 합니다")
        url = self.base_url + path + (("?" + urllib.parse.urlencode(query)) if query else "")
        headers = {"Authorization": f"Bot {self._token()}", "User-Agent": "DiscordBot (server_guard-prototype, 0.1)"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        return url, headers, data

    def request(self, method: str, path: str, *, body: Any = None,
                query: Mapping[str, Any] | None = None) -> tuple[int, Any]:   # pragma: no cover - 실제 네트워크
        url, headers, data = self.build(method, path, body, query)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw, status = resp.read(), resp.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        except (urllib.error.URLError, OSError) as e:
            raise TransportError(redact(f"전송 실패: {type(e).__name__}")) from None
        try:
            return status, (json.loads(raw) if raw else None)
        except ValueError:
            return status, None


# ---------- 메시지 ----------
def format_discord_message(req: ApprovalRequest) -> str:
    """format_request(C1 규격) 그대로 + 반응 안내. 경고 전용 요청은 응답 안내 대신 '알림 전용'을 적는다."""
    text = format_request(req)
    if req.action == "warn":
        lines = text.split("\n")
        lines[-1] = "알림 전용 — 응답할 필요가 없습니다 (설정 변경은 사람이 직접 판단)"
        text = "\n".join(lines)
    else:
        text += f"\n반응으로 응답: {APPROVE} 승인 / {HOLD} 보류 / {DENY} 거부 (등록된 승인자의 반응만 인정)"
    return text if len(text) <= MAX_CONTENT else text[:MAX_CONTENT - 1] + "…"


# ---------- 채널 ----------
@dataclass
class _Posted:
    message_id: str
    expires_at: datetime
    interactive: bool


class DiscordChannel:
    """Channel 프로토콜(ask/answer)을 Discord 메시지 + 반응 폴링으로 구현한다.

    allowlist: Discord 사용자 ID(숫자 문자열) 집합, 또는 {사용자 ID: 승인자 이름} 사전.
    사전이면 answer()가 승인자 이름(예: "owner")을 돌려주고, 집합이면 사용자 ID를 그대로 돌려준다.
    """

    def __init__(self, transport: Transport, channel_id: str, bot_user_id: str,
                 allowlist: Mapping[str, str] | Iterable[str], now: Callable[[], datetime],
                 *, page_size: int = 100, max_pages: int = 10) -> None:
        names = dict(allowlist) if isinstance(allowlist, Mapping) else {u: u for u in allowlist}
        if not names:
            raise ValueError("승인자 허용 목록이 비어 있습니다")
        for uid in (channel_id, bot_user_id, *names):
            if not SNOWFLAKE.match(str(uid)):
                raise ValueError("ID는 Discord 숫자 ID여야 합니다(사용자 이름·별명은 허용 목록에 쓸 수 없습니다)")
        if bot_user_id in names:
            raise ValueError("봇 자신은 승인자가 될 수 없습니다(선택지 반응이 승인으로 읽힙니다)")
        if not 1 <= page_size <= 100 or max_pages < 1:
            raise ValueError("page_size는 1~100, max_pages는 1 이상")
        self.transport, self.channel_id, self.bot_user_id = transport, channel_id, bot_user_id
        self._names, self.now = names, now
        self.page_size, self.max_pages = page_size, max_pages
        self._posted: dict[str, _Posted] = {}
        self.notes: list[str] = []          # 진단 기록(비밀값·사용자 본문 없음)

    @classmethod
    def from_env(cls, token_env: str, channel_id: str, bot_user_id: str, allowlist: Mapping[str, str] | Iterable[str],
                 now: Callable[[], datetime]) -> "DiscordChannel":
        """토큰이 든 환경 변수의 이름만 받아 기본 Transport를 붙인다. 실제 호출은 ask/answer 때 일어난다."""
        return cls(UrllibTransport(token_env), channel_id, bot_user_id, allowlist, now)

    def __repr__(self) -> str:
        return f"DiscordChannel(channel_id={self.channel_id!r}, approvers={len(self._names)}, posted={len(self._posted)})"

    __str__ = __repr__

    def _note(self, request_id: str, text: str) -> None:
        self.notes.append(f"{request_id}: {redact(text)}")

    # -- Channel 프로토콜 --
    def ask(self, req: ApprovalRequest) -> None:
        """요청 메시지를 올리고 선택지 반응 3개를 심는다. 실패해도 예외를 내지 않고(→ answer는 None) 기록만 한다."""
        content = format_discord_message(req)
        try:
            status, body = self.transport.request(
                "POST", f"/channels/{self.channel_id}/messages",
                body={"content": content, "allowed_mentions": {"parse": []}})     # 메모 속 @everyone 등으로 호출되지 않게
        except TransportError as e:
            self._note(req.request_id, f"post_failed:{e}"); return
        mid = str(body.get("id", "")) if isinstance(body, dict) else ""
        if status not in (200, 201) or not SNOWFLAKE.match(mid):
            self._note(req.request_id, f"post_rejected:{status}"); return
        interactive = req.action != "warn"
        self._posted[req.request_id] = _Posted(mid, req.expires_at, interactive)
        if not interactive:
            return
        for emoji, _ in CHOICES:
            try:
                st, _b = self.transport.request("PUT", self._reaction_path(mid, emoji) + "/@me")
            except TransportError as e:
                self._note(req.request_id, f"seed_failed:{e}"); continue
            if st not in (200, 204):
                self._note(req.request_id, f"seed_rejected:{st}")        # 심기 실패는 치명적이지 않다(사람이 직접 반응 가능)

    def answer(self, request_id: str) -> tuple[str, str] | None:
        p = self._posted.get(request_id)
        if p is None or not p.interactive:
            return None                                                   # 올리지 못했거나 알림 전용 → 응답 없음
        if self.now() >= p.expires_at:
            self._note(request_id, "expired"); return None                # 만료 뒤의 반응은 승인으로 세지 않는다
        by_user: dict[str, set[str]] = {}
        truncated, outsiders = False, 0
        try:
            for emoji, decision in CHOICES:
                users, cut = self._reactors(p.message_id, emoji)
                truncated |= cut
                for u in users:
                    if u == self.bot_user_id:
                        continue                                          # 봇이 심은 선택지
                    if u not in self._names:
                        outsiders += 1; continue                          # 허용 목록 밖 → 무시
                    by_user.setdefault(u, set()).add(decision)
        except TransportError as e:
            self._note(request_id, f"poll_failed:{e}"); return None
        if outsiders:
            self._note(request_id, f"ignored_non_allowlisted:{outsiders}")
        if truncated:                                                     # 반응이 너무 많아 다 못 읽음 → 승인으로 읽지 않는다
            self._note(request_id, "too_many_reactors")
            return "hold", "reaction-flood-guard"
        decisions = set().union(*by_user.values()) if by_user else set()
        if not decisions:
            return None
        if len(decisions) > 1:
            self._note(request_id, "conflicting_reactions")
            return "hold", self._names[sorted(by_user)[0]]
        (decision,) = decisions
        return decision, self._names[sorted(u for u, d in by_user.items() if decision in d)[0]]

    # -- 내부 --
    @staticmethod
    def _reaction_path_for(channel_id: str, mid: str, emoji: str) -> str:
        return f"/channels/{channel_id}/messages/{mid}/reactions/{urllib.parse.quote(emoji, safe='')}"

    def _reaction_path(self, mid: str, emoji: str) -> str:
        return self._reaction_path_for(self.channel_id, mid, emoji)

    def _reactors(self, mid: str, emoji: str) -> tuple[set[str], bool]:
        """이 이모지를 단 사용자 ID 집합을 페이지 단위로 읽는다. (집합, 페이지 상한에 걸려 잘렸는가)"""
        users: set[str] = set()
        after: str | None = None
        for _ in range(self.max_pages):
            query: dict[str, Any] = {"limit": self.page_size}
            if after:
                query["after"] = after
            status, body = self.transport.request("GET", self._reaction_path(mid, emoji), query=query)
            if status != 200 or not isinstance(body, list):
                raise TransportError(f"reactions_status:{status}")
            ids = [str(u["id"]) for u in body if isinstance(u, dict) and SNOWFLAKE.match(str(u.get("id", "")))]
            users.update(ids)
            if len(body) < self.page_size or not ids:
                return users, False
            after = max(ids, key=int)
        return users, True


# ---------- 시험용 Discord 흉내 ----------
@dataclass(frozen=True)
class RecordedCall:
    method: str
    path: str
    query: dict[str, Any]
    body: Any
    headers: dict[str, str]


class FakeDiscord:
    """메모리 안의 Discord REST 흉내(메시지 올리기·반응 심기·반응 사용자 조회). Transport를 구현한다.

    - script(): "이 자원의 요청 메시지가 올라온 뒤 N분 지나면 이 사용자가 이 이모지로 반응"을 예약한다(모의 시계 기준).
    - react()/unreact(): 즉시 반응 추가·제거. outage / force_status: 장애·거절 주입.
    - token_env를 주면 요청마다 환경 변수에서 토큰을 읽어 Authorization 헤더로만 기록한다(실제 Transport와 같은 위치).
      calls에는 헤더까지 남기므로, 시험이 '토큰이 헤더 밖 어디에도 없다'를 확인할 수 있다.
    """

    _MSG = re.compile(r"/channels/(\d+)/messages")
    _REACT = re.compile(r"/channels/(\d+)/messages/(\d+)/reactions/([^/]+)(/@me)?")
    _TITLE = re.compile(r"^\[확인 요청 (\S+)\] (.+)$")

    def __init__(self, now: Callable[[], datetime], channel_id: str, bot_user_id: str, token_env: str | None = None) -> None:
        self.now, self.channel_id, self.bot_user_id, self.token_env = now, channel_id, bot_user_id, token_env
        self.calls: list[RecordedCall] = []
        self.messages: dict[str, dict[str, Any]] = {}
        self._scripts: list[tuple[str, timedelta, str, str]] = []
        self._seq = 0
        self.outage = False
        self.force_status: int | None = None

    def __repr__(self) -> str:
        return f"FakeDiscord(messages={len(self.messages)}, calls={len(self.calls)})"

    # -- 시험 도우미 --
    def script(self, resource_id: str, after: timedelta, emoji: str, user_id: str) -> None:
        self._scripts.append((resource_id, after, emoji, user_id))

    def react(self, message_id: str, emoji: str, user_id: str) -> None:
        self.messages[message_id]["reactions"].setdefault(emoji, set()).add(user_id)

    def unreact(self, message_id: str, emoji: str, user_id: str) -> None:
        self.messages[message_id]["reactions"].get(emoji, set()).discard(user_id)

    def message_for(self, request_id: str) -> dict[str, Any]:
        return next(m for m in self.messages.values() if m["request_id"] == request_id)

    # -- Transport --
    def _headers(self) -> dict[str, str]:
        if not self.token_env:
            return {}
        tok = os.environ.get(self.token_env, "")
        if not tok:
            raise TransportError(f"환경 변수 {self.token_env} 가 비어 있습니다")
        return {"Authorization": f"Bot {tok}"}

    def request(self, method: str, path: str, *, body: Any = None,
                query: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        headers = self._headers()
        self.calls.append(RecordedCall(method, path, dict(query or {}), copy.deepcopy(body), headers))
        if self.outage:
            raise TransportError("simulated outage")
        if self.force_status:
            return self.force_status, {"message": "simulated", "retry_after": 1.0}
        m = self._MSG.fullmatch(path)
        if m and method == "POST":
            return self._post(m.group(1), body)
        m = self._REACT.fullmatch(path)
        if m:
            cid, mid, emoji, me = m.group(1), m.group(2), urllib.parse.unquote(m.group(3)), m.group(4)
            msg = self.messages.get(mid)
            if cid != self.channel_id or msg is None:
                return 404, {"message": "Unknown Message"}
            if method == "PUT" and me:
                msg["reactions"].setdefault(emoji, set()).add(self.bot_user_id)
                return 204, None
            if method == "GET" and not me:
                return 200, self._list(msg, emoji, dict(query or {}))
        return 404, {"message": "Unknown route"}

    def _post(self, cid: str, body: Any) -> tuple[int, Any]:
        if cid != self.channel_id:
            return 404, {"message": "Unknown Channel"}
        content = (body or {}).get("content", "")
        if not content or len(content) > MAX_CONTENT:
            return 400, {"message": "Invalid content"}
        self._seq += 1
        mid = str(800_000_000_000_000_000 + self._seq)
        title = self._TITLE.match(content.split("\n", 1)[0])
        request_id, resource_id = (title.group(1), title.group(2)) if title else ("", "")
        pending = [(self.now() + after, emoji, user) for rid, after, emoji, user in self._scripts if rid == resource_id]
        self.messages[mid] = {"id": mid, "request_id": request_id, "resource_id": resource_id, "content": content,
                              "allowed_mentions": (body or {}).get("allowed_mentions"), "posted_at": self.now(),
                              "reactions": {}, "pending": pending}
        return 200, {"id": mid, "channel_id": cid, "content": content}

    def _list(self, msg: dict[str, Any], emoji: str, query: dict[str, Any]) -> list[dict[str, Any]]:
        for due, e, user in list(msg["pending"]):                          # 예약된 반응 중 시각이 된 것만 반영
            if due <= self.now():
                msg["reactions"].setdefault(e, set()).add(user)
                msg["pending"].remove((due, e, user))
        ids = sorted(msg["reactions"].get(emoji, set()), key=int)
        if query.get("after"):
            ids = [i for i in ids if int(i) > int(query["after"])]
        limit = int(query.get("limit", 25))
        return [{"id": i, "username": f"user{i[-4:]}", "bot": i == self.bot_user_id} for i in ids[:limit]]
