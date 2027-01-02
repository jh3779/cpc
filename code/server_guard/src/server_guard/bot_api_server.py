"""웹 서버에 붙이는 봇 창구(`/api/bot/*`). 지금 봇이 쓰는 것은 「살아 있음」 보고 하나다.

`SERVER_GUARD_BOT_TOKEN_SHA256`(봇 자격의 SHA-256, 바꾸는 동안만 쉼표로 둘)과 `SERVER_GUARD_DB`가 있을 때만 붙는다.
웹 서버에는 자격의 원래 값을 두지 않는다.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from datetime import datetime, timezone

from fastapi import APIRouter

from .db import Database
from .discord_bot_api import BotPrincipal, bot_router
from .discord_responses_shared import SharedResponseStore

ENV_HASHES = "SERVER_GUARD_BOT_TOKEN_SHA256"
ENV_DB = "SERVER_GUARD_DB"
WORKER_ID = "cpc-bot"
SCOPES = frozenset({"heartbeat"})
PUBLIC_PATHS = frozenset({"/api/bot/heartbeat"})      # 로그인 세션 대신 봇 자격으로 검사하는 경로
_HASH = re.compile(r"[0-9a-f]{64}")


def from_env(env: Mapping[str, str]) -> APIRouter | None:
    """설정이 없으면 None. 설정이 틀리면 서버를 띄우지 않는다."""
    raw = env.get(ENV_HASHES, "").strip()
    if not raw:
        return None
    hashes = [value.strip() for value in raw.split(",")]
    if not 1 <= len(hashes) <= 2 or not all(_HASH.fullmatch(value) for value in hashes):
        raise ValueError(f"{ENV_HASHES}는 SHA-256 16진수(소문자) 하나 또는 둘이어야 합니다")
    url = env.get(ENV_DB, "").strip()
    if not url:
        raise ValueError(f"{ENV_HASHES}를 쓰려면 {ENV_DB}가 필요합니다")

    def authenticate(token: str) -> BotPrincipal | None:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        found = [hmac.compare_digest(digest, value) for value in hashes]
        return BotPrincipal(WORKER_ID, SCOPES) if any(found) else None

    store = SharedResponseStore(Database(url), now=lambda: datetime.now(timezone.utc))
    router = APIRouter(prefix="/api")
    router.include_router(bot_router(store, authenticate))
    return router


__all__ = ["ENV_DB", "ENV_HASHES", "PUBLIC_PATHS", "SCOPES", "WORKER_ID", "from_env"]
