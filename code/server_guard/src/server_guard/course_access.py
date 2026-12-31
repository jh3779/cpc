"""과정 경로(`course_budget_api`·`course_settings_api`)가 함께 쓰는 담당 확인.

로그인하지 않았으면 401, 서버에 저장소나 담당 확인이 연결되지 않았으면 409, 담당하는 기관의 것이 아니면 404, 읽거나 저장하다 실패하면 503이다.
없는 과정과 남의 기관 과정은 같은 404로 답한다(있는지 알려 주지 않는다).
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from fastapi import HTTPException

Manages = Callable[[int, str], bool]               # (GitHub 숫자 ID, 기관 ID) → 지금 그 기관의 담당인가. 읽지 못하면 예외다


class NotMine(Exception):
    """없거나, 담당하는 기관의 것이 아니다."""


@contextmanager
def manager_access(uid: int | None, source: object | None, is_manager: Manages | None, *, not_ready: str, failed: str,
                   log: logging.Logger, log_format: str) -> Iterator[Callable[[str | None], None]]:
    """기관 ID를 받아 담당이 아니면 `NotMine`을 내는 함수를 준다. 블록 안의 `NotMine`은 404로, 그 밖의 예외는 503으로 바꾼다.

    블록 안에서 낸 `HTTPException`은 그대로 둔다. `log_format`은 예외의 종류가 들어갈 `%s` 하나를 가진다.
    """
    if uid is None:
        raise HTTPException(401, "로그인이 필요해요.")
    if source is None or is_manager is None:
        raise HTTPException(409, not_ready)

    def require_manager(institution: str | None) -> None:
        if institution is None or is_manager(uid, institution) is not True:
            raise NotMine

    try:
        yield require_manager
    except HTTPException:
        raise
    except NotMine:
        raise HTTPException(404, "담당하는 기관의 과정이 아니에요.") from None
    except Exception as error:                     # DB 드라이버마다 예외가 다르다. 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
        log.error(log_format, type(error).__name__)
        raise HTTPException(503, failed) from None
