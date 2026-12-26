"""Discord 봇의 저장소 새 커밋 확인(봇 설계 6-3절). 봇은 판정하지 않고 읽은 최신 커밋을 서비스에 알린다.

- 대상 목록·보고는 서비스의 봇 창구로만 한다(8-1절 — 봇은 DB에 닿지 않는다).
- GitHub는 토큰 없이 공개 저장소의 브랜치 머리만 읽는다. 요청은 1분에 하나 이하, 가장 오래 확인하지 못한 대상부터.
- 봇 상시 실행 프로세스는 없다. 부르는 쪽이 `RepoWatcher.tick`을 주기적으로 부른다.
- `GET /bot/repo-watches`의 응답은 `{"watches": [...]}`이고 대상이 없으면 빈 배열이다(운영 작업과 2026-12-26 합의).
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .discord_channel import Transport, TransportError, UrllibTransport, redact
from .web_github import API_ROOT, valid_full_name

GITHUB_SPACING = timedelta(minutes=1)        # GitHub 요청 사이의 최소 간격
LIMIT_PAUSE = timedelta(minutes=10)          # 다시 시작할 시각이 없을 때(설정값, 근거 없는 임시값)
LIST_REFRESH = timedelta(minutes=1)
CHECK_BATCH = 500                            # `repo-checks` 한 번에 넣는 `watch_ids`의 최대 개수(넘으면 422)
HTTP_TIMEOUT_S = 10.0
_SHA = re.compile(r"[0-9a-f]{40}")


def check_interval(targets: int) -> timedelta:
    """서로 다른 저장소·브랜치 수에 따른 확인 간격: 4개 이하 5분, 10개 이하 10분, 그 위는 대상 수만큼의 분."""
    if targets <= 4:
        return timedelta(minutes=5)
    return timedelta(minutes=10 if targets <= 10 else targets)


@dataclass(frozen=True)
class Watch:
    watch_id: str
    repo: str
    branch: str
    last_seen_sha: str | None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None                           # 다른 곳으로 따라가지 않는다(3xx는 HTTPError가 된다)


# ---------- 서비스 창구 ----------
class BearerTransport(UrllibTransport):
    """봇 API 자격으로 서비스 창구를 부른다. 자격은 환경 변수 이름으로만 받는다.

    다른 주소로 가라는 응답(3xx)은 따라가지 않는다 — 따라가면 자격이 그 주소로도 간다.
    """

    def __init__(self, token_env: str, base_url: str, timeout: float = HTTP_TIMEOUT_S,
                 opener: urllib.request.OpenerDirector | None = None) -> None:
        parts = urllib.parse.urlsplit(base_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")):
            raise ValueError("서비스 주소는 https(로컬 시험만 http)여야 합니다")
        super().__init__(token_env, base_url, timeout)
        self.opener = opener or urllib.request.build_opener(_NoRedirect)

    def build(self, method: str, path: str, body: Any = None,
              query: Mapping[str, Any] | None = None) -> tuple[str, dict[str, str], bytes | None]:
        url, headers, data = super().build(method, path, body, query)
        headers["Authorization"] = f"Bearer {self._token()}"
        headers["User-Agent"] = "cpc-discord-bot"
        return url, headers, data

    def request(self, method: str, path: str, *, body: Any = None,
                query: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        url, headers, data = self.build(method, path, body, query)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw, status = resp.read(), resp.status
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(), exc.code
        except (urllib.error.URLError, OSError) as exc:
            raise TransportError(redact(f"전송 실패: {type(exc).__name__}")) from None
        try:
            return status, (json.loads(raw) if raw else None)
        except ValueError:
            return status, None


class WatchService:
    """`repo_watch` 범위의 창구 세 개. 실패는 예외 없이 None/False로 돌려주고 다음 주기에 다시 한다."""

    def __init__(self, transport: Transport) -> None:
        self.transport = transport

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        try:
            status, data = self.transport.request(method, path, body=body)
        except TransportError:
            return None
        return data if status == 200 and isinstance(data, dict) else None

    def watches(self) -> list[Watch] | None:
        data = self._call("GET", "/bot/repo-watches")
        if data is None or not isinstance(data.get("watches"), list):
            return None
        found = []
        for item in data["watches"]:
            if not isinstance(item, dict):
                continue
            watch_id, repo = item.get("watch_id"), item.get("repo")
            branch, seen = item.get("branch"), item.get("last_seen_sha")
            if (isinstance(watch_id, str) and watch_id and valid_full_name(repo)
                    and isinstance(branch, str) and branch and (seen is None or isinstance(seen, str))):
                found.append(Watch(watch_id, repo, branch, seen))
        return found

    def report_head(self, watch_id: str, observed_at: datetime, *,
                    head_sha: str | None = None, error: str | None = None) -> str | None:
        if (head_sha is None) == (error is None):
            raise ValueError("head_sha와 error 가운데 정확히 하나")
        body = {"watch_id": watch_id, "observed_at": observed_at.isoformat()}
        body.update({"head_sha": head_sha} if head_sha is not None else {"error": error})
        data = self._call("POST", "/bot/repo-heads", body)
        return data.get("status") if data else None

    def report_checks(self, watch_ids: list[str], checked_at: datetime,
                      may_send: Callable[[], bool] = lambda: True) -> bool:
        """`CHECK_BATCH`개씩 나눠 같은 시각으로 보낸다. 하나가 실패해도 나머지는 보낸다.

        묶음마다 직전에 `may_send`를 확인하고, 거짓이면 남은 것을 보내지 않는다.
        """
        ok = True
        for start in range(0, len(watch_ids), CHECK_BATCH):
            if not may_send():
                return False
            body = {"watch_ids": watch_ids[start:start + CHECK_BATCH], "checked_at": checked_at.isoformat()}
            ok = self._call("POST", "/bot/repo-checks", body) is not None and ok
        return ok


# ---------- GitHub 머리 읽기 ----------
@dataclass(frozen=True)
class HeadResult:
    kind: str                                 # ok · not_found · rate_limited · denied · unavailable
    sha: str | None = None
    resume_at: datetime | None = None


def _number(value: Any) -> int | None:
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isdigit() else None


class GitHubHeads:
    """`api.github.com`의 브랜치 머리 커밋만 토큰 없이 읽는다."""

    def __init__(self, opener: urllib.request.OpenerDirector | None = None) -> None:
        self.opener = opener or urllib.request.build_opener(_NoRedirect)

    def head(self, repo: str, branch: str, now: datetime) -> HeadResult:
        if not valid_full_name(repo) or not branch:
            return HeadResult("unavailable")
        req = urllib.request.Request(
            f"{API_ROOT}/repos/{repo}/commits/{urllib.parse.quote(branch, safe='')}",
            headers={"Accept": "application/vnd.github.sha", "User-Agent": "cpc-discord-bot"})
        try:
            with self.opener.open(req, timeout=HTTP_TIMEOUT_S) as res:  # noqa: S310 — api.github.com 고정
                sha = res.read(100).decode("ascii", "replace").strip()
        except urllib.error.HTTPError as exc:
            return self._failure(exc, now)
        except (urllib.error.URLError, OSError):
            return HeadResult("unavailable")
        return HeadResult("ok", sha=sha) if _SHA.fullmatch(sha) else HeadResult("unavailable")

    @staticmethod
    def _failure(exc: urllib.error.HTTPError, now: datetime) -> HeadResult:
        if exc.code == 404:
            return HeadResult("not_found")
        remaining = exc.headers.get("x-ratelimit-remaining")
        retry_after = _number(exc.headers.get("retry-after"))
        if exc.code == 429 or (exc.code == 403 and (remaining == "0" or exc.headers.get("retry-after"))):
            resume = now + timedelta(seconds=retry_after) if retry_after is not None else None
            reset = _number(exc.headers.get("x-ratelimit-reset"))
            if resume is None and remaining == "0" and reset is not None:
                resume = datetime.fromtimestamp(reset, timezone.utc)
            return HeadResult("rate_limited", resume_at=resume if resume and resume > now else None)
        return HeadResult("denied" if exc.code == 403 else "unavailable")


# ---------- 확인기 ----------
class RepoWatcher:
    """`tick` 한 번에 GitHub 요청을 많아야 하나 보낸다. 상태는 메모리에만 있다(다시 켜지면 처음부터)."""

    def __init__(self, service: WatchService, github: GitHubHeads, *,
                 now: Callable[[], datetime], is_active: Callable[[], bool]) -> None:
        self.service, self.github = service, github
        self.now, self.is_active = now, is_active
        self._watches: list[Watch] = []
        self._listed_at: datetime | None = None
        self._tried: dict[tuple[str, str], datetime] = {}
        self._requested_at: datetime | None = None
        self.paused_until: datetime | None = None

    def tick(self) -> HeadResult | None:
        """확인한 것이 있으면 그 결과, 없으면 None."""
        if not self.is_active():              # 대기 봇은 조회도 보고도 하지 않는다(3-4절)
            return None
        now = self.now()
        self._refresh(now)
        now = self.now()                      # 간격은 목록을 받은 뒤의 실제 요청 시각으로 잰다
        if not self.is_active():              # 목록을 받는 사이 실행권이 끝날 수 있다
            return None
        if self.paused_until is not None:
            if now < self.paused_until:
                return None
            self.paused_until = None
        if self._requested_at is not None and now - self._requested_at < GITHUB_SPACING:
            return None
        target = self._due(now)
        if target is None:
            return None
        self._requested_at = now
        result = self.github.head(*target, now)
        if result.kind == "rate_limited":     # 모두 멈춘다. 이 대상은 밀린 것으로 남겨 먼저 본다
            self.paused_until = result.resume_at or now + LIMIT_PAUSE
            return result
        if not self.is_active():
            return None
        self._tried[target] = now
        self._report(target, result, now)
        return result

    def _refresh(self, now: datetime) -> None:
        if self._listed_at is not None and now - self._listed_at < LIST_REFRESH:
            return
        found = self.service.watches()
        if found is None:                     # 서비스가 꺼져 있으면 앞 목록으로 계속한다
            return
        self._watches, self._listed_at = found, now
        live = {(w.repo, w.branch) for w in found}
        self._tried = {key: at for key, at in self._tried.items() if key in live}

    def _due(self, now: datetime) -> tuple[str, str] | None:
        targets = list(dict.fromkeys((w.repo, w.branch) for w in self._watches))
        interval = check_interval(len(targets))
        oldest = datetime.min.replace(tzinfo=timezone.utc)
        due = [t for t in targets if t not in self._tried or now - self._tried[t] >= interval]
        return min(due, key=lambda t: self._tried.get(t, oldest), default=None)

    def _report(self, target: tuple[str, str], result: HeadResult, now: datetime) -> None:
        same = [w for w in self._watches if (w.repo, w.branch) == target]
        if result.kind == "not_found":
            for watch in same:
                if not self.is_active():
                    return
                self.service.report_head(watch.watch_id, now, error="not_found")
        elif result.kind == "ok":
            for watch in same:                # 보고에 실패해도 last_seen_sha가 그대로라 다음 주기에 다시 보고한다
                if result.sha != watch.last_seen_sha:
                    if not self.is_active():
                        return
                    self.service.report_head(watch.watch_id, now, head_sha=result.sha)
            self.service.report_checks([w.watch_id for w in same], now, self.is_active)
