"""계획을 만든 사람을 공용 DB의 `plan_owners`에 적고 읽는다(D-131 ①⑤, D-144). `web_auth.WebAuth`가 `SERVER_GUARD_DB`가 있을 때 쓴다.

로그인 세션은 옮기지 않아 `users` 행도 여기서 함께 적는다(`plan_owners.github_id`가 가리킨다). 로그인 시각은 모르므로 적지 않는다.
기관 계획은 회원 번호와 클라우드 계정 번호를 함께 받는다. 외래 키는 각 행이 있는지만 보므로, 본인인지와 같은 기관인지는 여기서 본다.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp

_ATTEMPTS = 5             # 같은 사람·같은 계획을 동시에 처음 적으면 겹치거나 교착한다
_MYSQL_DEADLOCK = 1213    # MySQL이 한쪽을 골라 전부 되돌렸다 — 다시 해도 두 번 저장되지 않는다


class PlanOwnerRefused(Exception):
    """이 계획의 주인으로 적을 수 없다. 저장한 것은 없다."""


class SharedPlanOwners:
    def __init__(self, database: Database) -> None:
        self._database = database

    def not_moved(self, plans: Iterable[tuple[str, int]]) -> int:
        """옛 DB의 (계획, 주인) 가운데 공용 DB에 같은 주인으로 있지 않은 것의 수."""
        with self._database.transaction() as tx:
            moved = {(row["plan_id"], row["github_id"]) for row in tx.all("SELECT plan_id, github_id FROM plan_owners")}
        return len(set(plans) - moved)

    def set_owner(self, plan_id: str, github_id: int, login: str, now: datetime, *,
                  member_id: str | None = None, cloud_account_id: str | None = None) -> None:
        """이미 있는 계획은 사람·회원·계정이 모두 같을 때만 그대로 둔다. 팀은 처음 적을 때의 활동 중인 팀이고 뒤에 바꾸지 않는다."""
        if (member_id is None) != (cloud_account_id is None):
            raise ValueError("회원 번호와 클라우드 계정 번호는 함께 넘긴다")
        for attempt in range(_ATTEMPTS):
            try:
                with self._database.transaction() as tx:
                    self._write(tx, plan_id, github_id, login, timestamp(now), member_id, cloud_account_id)
                return
            except Exception as error:                           # 다른 요청이 방금 적었다. 새 트랜잭션에서 그 행을 읽는다
                if attempt == _ATTEMPTS - 1 or not (isinstance(error, Duplicate) or error.args[:1] == (_MYSQL_DEADLOCK,)):
                    raise

    def owns(self, github_id: int, plan_id: str) -> bool:
        with self._database.transaction() as tx:
            row = _plan(tx, plan_id)
        return row is not None and row["github_id"] == github_id

    def _write(self, tx, plan_id, github_id, login, at, member_id, cloud_account_id):
        if tx.one("SELECT github_id FROM users WHERE github_id = ?", (github_id,)) is None:
            tx.insert("users", github_id=github_id, login=login, revoke_epoch=0, link_version=0)
        else:
            tx.execute("UPDATE users SET login = ? WHERE github_id = ?", (login, github_id))
        team_id = None if member_id is None else self._team(tx, github_id, member_id, cloud_account_id)
        old = _plan(tx, plan_id)
        if old is None:
            tx.insert("plan_owners", plan_id=plan_id, github_id=github_id, created_at=at, member_id=member_id,
                      team_id=team_id, cloud_account_id=cloud_account_id, is_migrated=0)
        elif (old["github_id"], old["member_id"], old["cloud_account_id"]) != (github_id, member_id, cloud_account_id):
            raise PlanOwnerRefused("이미 다른 사람·회원·계정으로 적힌 계획이다")

    def _team(self, tx, github_id, member_id, cloud_account_id):
        """본인의 활성 회원 행이고 계정이 같은 기관일 때 지금 팀을 준다. 저장이 끝날 때까지 회수·이동을 기다리게 한다."""
        lock = " FOR SHARE" if self._database.mysql else ""
        member = tx.one("SELECT member_id, institution_id, github_id, status FROM members WHERE member_id = ?" + lock, (member_id,))
        account = tx.one("SELECT cloud_account_id, institution_id FROM cloud_accounts WHERE cloud_account_id = ?" + lock, (cloud_account_id,))
        if (member is None or account is None or member["status"] != "active" or member["github_id"] != github_id
                or member["institution_id"] != account["institution_id"]
                or (member["member_id"], account["cloud_account_id"]) != (member_id, cloud_account_id)):    # MySQL은 끝의 빈칸을 무시하고 찾는다
            raise PlanOwnerRefused("본인의 활성 회원 번호와 그 기관의 클라우드 계정이 아니다")
        team = tx.one("SELECT team_id FROM enrollments WHERE active_member_id = ?" + lock, (member_id,))
        return None if team is None else team["team_id"]


def _plan(tx, plan_id):
    row = tx.one("SELECT plan_id, github_id, member_id, cloud_account_id FROM plan_owners WHERE plan_id = ?", (plan_id,))
    return row if row is not None and row["plan_id"] == plan_id else None
