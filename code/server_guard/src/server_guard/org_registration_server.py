"""기관 AWS 계정 연결의 등록 API(`org_registration_api`)를 웹 서버의 설정으로 만든다(WBS 1.1.2, D-137 ①, 이슈 #316).

로그인, 공용 DB(`SERVER_GUARD_DB`), 브로커 설정 파일(`SERVER_GUARD_BROKER_IDENTITY`, 저장소 밖 JSON·권한 600 — `broker_sts`)이 모두 있는
서버에만 붙인다. 하나라도 없으면 경로가 생기지 않는다. 브로커 설정이 있는데 틀리면 예외가 나 서버가 뜨지 않는다.
서버를 켤 때는 AWS를 부르지 않는다. 브로커 자격은 역할을 점검할 때마다 새로 받는다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from fastapi import APIRouter

from .db import ENV_DB, Database
from .web_auth import WebAuth

ENV_BROKER = "SERVER_GUARD_BROKER_IDENTITY"
_log = logging.getLogger(__name__)


class SharedOwnerIds:
    """서비스가 기관에 발급한 owner ID(`org_connect.OwnerIdDirectory`). 회원 번호 `members.member_id`가 그 값이다."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def issued_owner_ids(self, org_ref: str) -> frozenset[str]:
        """나간 회원의 번호도 준다. 그 사람이 만든 자원이 남아 있을 수 있다."""
        with self._database.transaction() as tx:
            rows = tx.all("SELECT member_id, institution_id FROM members WHERE institution_id = ?", (org_ref,))
        # MySQL은 끝의 빈칸을 무시하고 찾으므로 글자를 다시 대조한다
        return frozenset(row["member_id"] for row in rows if row["institution_id"] == org_ref)


def from_env(env: Mapping[str, str], *, auth: WebAuth, manages: Callable[[int, str], bool] | None) -> APIRouter | None:
    """등록 API의 라우터. 서버에 필요한 것이 다 없으면 None이다. `manages`는 `org_members.SharedMembers.manages`다."""
    path, url = env.get(ENV_BROKER, "").strip(), env.get(ENV_DB, "").strip()
    if not path:
        return None
    if not (auth.enabled and url and manages):
        _log.warning("%s가 있지만 로그인이나 공용 DB가 없어 기관 연결 등록을 열지 않는다", ENV_BROKER)
        return None
    # boto3를 읽는 모듈이라 쓸 때만 부른다
    from . import broker_sts
    from .org_connection_store import SharedConnectionStore
    from .org_registration_api import build_router

    identity, database = broker_sts.load_broker_identity(path), Database(url)
    return build_router(auth=auth, store=SharedConnectionStore(database), owners=SharedOwnerIds(database), manages=manages,
                        make_sts=lambda: broker_sts.broker_sts_client(identity), broker_principal_arn=identity.role_arn)
