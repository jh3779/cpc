"""클라우드 자원을 공용 DB의 `resources`에 한 번 등록하고 번호(`resource_no`)를 돌려준다(D-144 ①).

자원은 계정·위치·종류·ID 네 칸으로 가른다. 종류는 `Resource.kind`의 값을 그대로 쓴다.
[알려진 한계] 이름을 ID로 쓰는 자원을 지우고 같은 이름으로 다시 만들면 같은 번호가 된다(K-92).
"""
from datetime import datetime

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp

_WHERE = "cloud_account_id = ? AND location = ? AND resource_type = ? AND resource_id = ?"


def register_resource(
    database: Database, *, cloud_account_id: str, location: str, resource_type: str, resource_id: str,
    now: datetime, plan_id: str | None = None, expires_at: datetime | None = None,
    kept_at: datetime | None = None,
) -> int:
    """등록된 자원이면 그 번호를, 아니면 새로 등록한 번호를 돌려준다. 여러 번·동시에 불러도 행은 하나다.

    담당(만든 사람)은 받지 않고 `plan_owners`에서 읽는다. 이미 있는 행에서는 비어 있던 계획과 담당만 채운다.
    담당을 채우면 담당 번호를 올려 앞서 보낸 알림이 새 담당의 근거로 쓰이지 않게 한다. 이미 있는 행의 만료·유지 시각은 바꾸지 않는다.
    「유지」 중인 자원은 `kept_at`만 준다. 고른 때를 모르면 `keep` 태그를 확인한 지금 시각을 준다. 둘 다 없으면 만료 시각을 아직 모르는 자원이다.
    """
    key = (cloud_account_id, location, resource_type, resource_id)
    if not all(isinstance(part, str) and part.strip() == part and part for part in key):
        raise ValueError("계정·위치·종류·자원 ID는 앞뒤 공백이 없는 글자여야 합니다")
    if any(value is not None and value.tzinfo is None for value in (now, expires_at, kept_at)):
        raise ValueError("시각에는 시간대가 있어야 합니다")
    if expires_at is not None and kept_at is not None:
        raise ValueError("유지 중인 자원에는 만료 시각이 없습니다")
    try:
        with database.transaction() as tx:
            row = tx.one(f"SELECT * FROM resources WHERE {_WHERE}", key)
            if row is None:
                owner = _plan_owner(tx, plan_id, cloud_account_id)
                return tx.insert(
                    "resources", cloud_account_id=cloud_account_id, location=location, resource_type=resource_type,
                    resource_id=resource_id, plan_id=plan_id, responsible_github_id=owner, responsibility_seq=1,
                    assigned_at=None if owner is None else timestamp(now), response_gen=0, first_seen_at=timestamp(now),
                    expires_at=None if expires_at is None else timestamp(expires_at),
                    kept_at=None if kept_at is None else timestamp(kept_at))
    except Duplicate:
        pass                                             # 다른 실행본이 방금 등록했다. 새 트랜잭션에서 그 행을 읽는다
    with database.transaction() as tx:
        row = tx.one(f"SELECT * FROM resources WHERE {_WHERE}" + tx.for_update, key)
        if plan_id is not None and row["plan_id"] != plan_id:
            if row["plan_id"] is not None:
                raise ValueError("이미 다른 계획의 자원으로 등록돼 있습니다")
            owner = _plan_owner(tx, plan_id, cloud_account_id)
            tx.execute("UPDATE resources SET plan_id = ? WHERE resource_no = ?", (plan_id, row["resource_no"]))
            if owner is not None and row["responsible_github_id"] is None:
                tx.execute("UPDATE resources SET responsible_github_id = ?, assigned_at = ?, "
                           "responsibility_seq = COALESCE(responsibility_seq, 0) + 1 WHERE resource_no = ?",
                           (owner, timestamp(now), row["resource_no"]))
        return row["resource_no"]


def _plan_owner(tx, plan_id, cloud_account_id):
    if plan_id is None:
        return None
    plan = tx.one("SELECT github_id, cloud_account_id FROM plan_owners WHERE plan_id = ?", (plan_id,))
    if plan is None:
        raise ValueError("등록되지 않은 계획입니다")
    if plan["cloud_account_id"] not in (None, cloud_account_id):    # 이전 행은 계정이 비어 있을 수 있다(D-131 ⑤)
        raise ValueError("계획과 자원의 클라우드 계정이 다릅니다")
    return plan["github_id"]
