"""로그인한 사람의 기관·역할·팀(3.3, 이슈 #603). `api.py`는 이 라우터를 연결하기만 한다."""
from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request

from .org_members import SharedMembers

_log = logging.getLogger(__name__)


def router(get_store: Callable[[], SharedMembers | None], uid: Callable[[Request], int | None],
           require_current: Callable[[Request], None]) -> APIRouter:
    r = APIRouter(prefix="/api/me")

    @r.get("/memberships")
    def memberships(request: Request) -> dict:
        github_id = uid(request)
        if github_id is None:                                  # 로그인을 켠 서버는 미들웨어가 먼저 401로 막는다
            raise HTTPException(404, "이 서버는 로그인을 쓰지 않아요.")
        store = get_store()
        if store is None:
            raise HTTPException(409, "이 서버는 아직 초대와 역할을 저장하지 않아요.")
        try:
            found = store.memberships(github_id)
        except Exception as exc:                               # noqa: BLE001 — DB 오류 문구는 밖에 내지 않는다
            _log.warning("memberships unavailable (%s)", type(exc).__name__)
            raise HTTPException(503, "회원 정보를 읽거나 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요.") from None
        require_current(request)
        return {"memberships": found}

    return r
