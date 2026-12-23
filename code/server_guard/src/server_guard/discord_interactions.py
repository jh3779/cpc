"""서명을 검증한 Discord 응답만 만료·방치 알림 응답으로 적용하는 서비스 진입점(오프라인 시험용).

전환(HTTP 수신) 뒤 알림의 응답은 봇 키가 아니라 Discord 서명을 확인한 본문에서만 적용한다(설계 7절).
- 서명 검증은 주입한 `verify`가 한다. 실제 검증기(`X-Signature-Ed25519`·`X-Signature-Timestamp`)와
  HTTP 수신, Discord 응답 JSON 필드 이름 대조는 HTTP 수신 PR의 몫이다.
- 검증하기 전에는 본문을 해석하지 않고, 검증을 통과한 **같은 본문**에서만 세 값(버튼 값·누른 사람·누름 ID)을 꺼낸다.
- 어떤 버튼이 있는지는 `buttons_enabled`가 정한다(발급 쪽). 이 진입점은 발급된 버튼만 받아들인다.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .discord_responses import ResponseStore
    from .discord_watchdog import WatchStore

MAX_BODY_BYTES = 64 * 1024   # 서명을 확인하기 전에 너무 큰 본문은 버린다


def _result(status: str, resource_id: str | None = None, generation: int | None = None) -> dict:
    return {"status": status, "resource_id": resource_id, "generation": generation}


class ServiceInteractionEntry:
    """`verify(본문, 서명, 시각)`가 `True`일 때만 `cpc:expiry:`·`cpc:idle:` 응답을 적용한다."""

    def __init__(self, store: ResponseStore, *, verify: Callable[[bytes, str, str], bool],
                 watch: WatchStore | None = None) -> None:
        self._store = store
        self._verify = verify
        self._watch = watch

    def handle(self, body: bytes, signature: str, timestamp: str) -> dict:
        if (not isinstance(body, bytes) or len(body) > MAX_BODY_BYTES
                or not isinstance(signature, str) or not isinstance(timestamp, str)):
            return _result("invalid")
        try:
            verified = self._verify(body, signature, timestamp) is True
        except Exception:
            return _result("verification_unavailable")
        if not verified:
            return _result("signature_invalid")
        parsed = self._parse(body)
        if parsed is None:
            return _result("invalid")
        custom_id, discord_id, interaction_id = parsed
        if custom_id.startswith("cpc:idle:"):
            if self._watch is None:
                return _result("unknown_button")
            status = self._watch.snooze(custom_id, discord_id, interaction_id,
                                        account_of=self._store.account_of, owner_of=self._store.current_owner,
                                        is_approver=self._store.is_approver)
            return _result(status)
        if custom_id.startswith("cpc:expiry:"):
            result = self._store.press(custom_id, discord_id, interaction_id)
            return _result(result.status, result.resource_id, result.generation)
        return _result("unknown_button")

    @staticmethod
    def _parse(body: bytes) -> tuple[str, str, str] | None:
        """검증을 통과한 본문에서 버튼 값·누른 사람·누름 ID만 꺼낸다. 필드 이름은 HTTP 수신 PR에서 Discord 문서와 대조한다."""
        try:
            data: Any = json.loads(body)
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        component = data.get("data")
        member = data.get("member")
        user = (member.get("user") if isinstance(member, dict) else None) or data.get("user")
        custom_id = component.get("custom_id") if isinstance(component, dict) else None
        discord_id = user.get("id") if isinstance(user, dict) else None
        interaction_id = data.get("id")
        if not all(isinstance(v, str) and v for v in (custom_id, discord_id, interaction_id)):
            return None
        return custom_id, discord_id, interaction_id
