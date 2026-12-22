"""자연어 시작 요청에 적용하는 입력 검사, 호출 제한, 실패 응답."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from .natural_language import (
    Interpretation,
    apply_initial_screen_contract,
    prepare_user_input,
    unclear_interpretation,
    validate_llm_response,
)
from .natural_language_budget import BudgetDenied, NaturalLanguageBudget, Reservation
from .web_auth import LOCAL_HOSTS, AuthConfigError, normalise_public_origin

_MAX_INPUT_CHARS = 256
_CALLS_PER_MINUTE = 5
_MINUTE_SECONDS = 60
_COST_WORDS = ("비용", "요금")
_ACTION_WORDS = (
    "정리", "삭제", "지우", "지워", "치우", "치워", "없애", "내리", "내려", "끄", "꺼", "켜",
    "멈추", "멈춰", "정지", "중지", "올리", "올려", "올린", "띄우", "띄워", "만들", "배포",
    "끌", "지울", "내릴", "멈출",
)
_COST_ONLY_MESSAGE = "지금은 서버 올리기, 정리, 운영 화면 찾기만 도와드릴 수 있어요. 비용 조회는 아직 안 돼요."

_EMPTY_MESSAGE = '하고 싶은 일을 적어 주세요. 예: "안 쓰는 서버 정리해 줘"'
_TOO_LONG_MESSAGE = '256자 안으로 짧게 다시 적어 주세요. 예: "안 쓰는 서버 정리해 줘"'
_WAIT_MESSAGE = "잠시 뒤 다시 보내 주세요. 지금은 아래 버튼으로 바로 시작할 수 있어요."
_DISABLED_MESSAGE = "지금은 말로 시작할 수 없어요. 아래 버튼으로 바로 시작할 수 있어요."
_DAILY_LIMIT_MESSAGE = "오늘 사용 횟수를 다 썼어요. 내일 다시 쓸 수 있고, 지금은 아래 버튼으로 바로 시작할 수 있어요."
_CALL_ERROR_MESSAGE = "지금은 알아듣지 못했어요. 다시 입력하거나 아래 버튼을 눌러 주세요."
_BUDGET_MESSAGES = {
    "daily_limit": _DAILY_LIMIT_MESSAGE,
    "invalid_config": _DISABLED_MESSAGE,
    "ledger_unavailable": _DISABLED_MESSAGE,
    "daily_blocked": _DISABLED_MESSAGE,
}


@dataclass(frozen=True)
class NaturalLanguageConfig:
    """서버 시작 시 주입할 값. public_url은 설정된 공개 주소다."""

    enabled: bool = False
    api_key: str | None = field(default=None, repr=False)
    public_url: str | None = None
    model: str | None = None


class NaturalLanguageClient(Protocol):
    def __call__(
        self, user_input: str, *, api_key: str, model: str, reservation: Reservation,
    ) -> object:
        """모델이 돌려준 JSON 텍스트를 반환한다."""


def _is_local_public_url(url: str | None) -> bool:
    if not isinstance(url, str):
        return False
    try:
        origin = normalise_public_origin(url.strip().rstrip("/"))
    except AuthConfigError:
        return False
    return urlsplit(origin).hostname in LOCAL_HOSTS


class NaturalLanguageService:
    """서버 프로세스에서 인스턴스 하나를 공유한다. 일일 예산은 영속 원장이 관리한다."""

    def __init__(
        self,
        config: NaturalLanguageConfig,
        budget: NaturalLanguageBudget | None,
        client: NaturalLanguageClient | None,
        *,
        auth_enabled: bool,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._config = config
        self._budget = budget
        self._client = client
        self._auth_enabled = auth_enabled
        self._clock = clock
        self._lock = Lock()
        self._recent_calls: dict[int | None, deque[float]] = {}
        self._in_flight: set[int | None] = set()

    def interpret(self, text: str, *, github_id: int | None = None, aws_start: bool = False) -> Interpretation:
        if not text.strip():
            return unclear_interpretation(_EMPTY_MESSAGE)
        if len(text) > _MAX_INPUT_CHARS:
            return unclear_interpretation(_TOO_LONG_MESSAGE)
        if any(word in text for word in _COST_WORDS) and not any(word in text for word in _ACTION_WORDS):
            return unclear_interpretation(_COST_ONLY_MESSAGE)

        config = self._config
        budget = self._budget
        client = self._client
        model = config.model
        api_key = config.api_key.strip().strip("\"'").strip() if isinstance(config.api_key, str) else ""
        if config.enabled is not True or not api_key or budget is None or client is None:
            return unclear_interpretation(_DISABLED_MESSAGE)
        if not isinstance(model, str) or not model.strip():
            return unclear_interpretation(_DISABLED_MESSAGE)
        if not _is_local_public_url(config.public_url):
            return unclear_interpretation(_DISABLED_MESSAGE)
        if type(self._auth_enabled) is not bool:
            return unclear_interpretation(_DISABLED_MESSAGE)
        # API 연결 시 인증 미들웨어가 확인한 _uid(request)만 받는다.
        if self._auth_enabled and (type(github_id) is not int or github_id <= 0):
            return unclear_interpretation(_DISABLED_MESSAGE)
        scope = github_id if self._auth_enabled else None

        user_input = prepare_user_input(text)
        with self._lock:
            if scope in self._in_flight:
                return unclear_interpretation(_WAIT_MESSAGE)
            recent = self._recent_calls.setdefault(scope, deque())
            cutoff = self._clock() - _MINUTE_SECONDS
            while recent and recent[0] <= cutoff:
                recent.popleft()
            if len(recent) >= _CALLS_PER_MINUTE:
                return unclear_interpretation(_WAIT_MESSAGE)
            self._in_flight.add(scope)

        try:
            try:
                reservation = budget.reserve(request_id=uuid4().hex, model=model)
            except BudgetDenied as exc:
                return unclear_interpretation(_BUDGET_MESSAGES.get(exc.reason, _CALL_ERROR_MESSAGE))

            with self._lock:
                recent.append(self._clock())
            try:
                raw_response = client(user_input, api_key=api_key, model=model, reservation=reservation)
            except BudgetDenied as exc:
                return unclear_interpretation(_BUDGET_MESSAGES.get(exc.reason, _CALL_ERROR_MESSAGE))
            except Exception:
                return unclear_interpretation(_CALL_ERROR_MESSAGE)
            return apply_initial_screen_contract(validate_llm_response(raw_response, aws_start=aws_start))
        finally:
            with self._lock:
                self._in_flight.remove(scope)
