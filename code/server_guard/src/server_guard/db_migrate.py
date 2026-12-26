"""기존 SQLite의 웹 서버 표와 기관·회원 표를 공용 DB로 옮긴다(D-131 ①⑤, D-144 ⑦).

`SERVER_GUARD_DB=<공용 DB 주소> python -m server_guard.db_migrate --web <웹 DB 파일> [--org <기관 DB 파일>]`
웹 서버와 기관 운영 명령을 모두 멈춘 뒤 실행한다. 대상은 `initialize_schema`로 만든 빈 DB다.
원본 파일은 읽기 전용으로 열고, 대상에는 한 트랜잭션으로 넣는다(실패하면 아무것도 남지 않는다).
세션은 옮기지 않는다(모두 다시 로그인). 알림 전달 기록은 이 명령이 옮기지 않는다.
"""
import argparse
import json
import os
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .db import Database

ENV_DB = "SERVER_GUARD_DB"
_WEB_COPIED = ("users", "oauth_states", "plan_owners", "history")
_ORG_COPIED = ("orgs", "members", "plans")


def _read(path, copied):
    """원본의 (옮길 표의 행, 옮기지 않고 남는 표별 행 수). 한 시점의 내용을 읽는다."""
    if path is None:
        return {name: [] for name in copied}, {}
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        rows = {name: [dict(r) for r in db.execute(f"SELECT * FROM {name}")] if name in tables else []
                for name in copied}
        left = {name: db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                for name in tables if name not in copied}
    return rows, {name: count for name, count in left.items() if count}


def migrate(target, web_path, org_path=None):
    """옮긴 행 수와 옮기지 않은 것을 돌려준다."""
    web, web_left = _read(web_path, _WEB_COPIED)
    org, org_left = _read(org_path, _ORG_COPIED)
    report = {"copied": {}, "left_in_source": {**web_left, **org_left},
              "disconnected_orgs": [], "plans_without_owner_row": []}
    migrated_at = datetime.now(timezone.utc).isoformat()
    with target.transaction() as tx:
        if tx.all("SELECT 1 FROM users LIMIT 1") or tx.all("SELECT 1 FROM institutions LIMIT 1"):
            raise RuntimeError("target already has data")

        def add(table, **values):
            tx.insert(table, **values)
            report["copied"][table] = report["copied"].get(table, 0) + 1

        users = set()

        def add_user(github_id, **values):
            add("users", github_id=github_id, revoke_epoch=0, link_version=0, **values)
            users.add(github_id)

        def need_user(github_id):    # 로그인한 적 없는 회원·기록의 주인은 번호만 있는 행을 만든다
            if github_id not in users:
                add_user(github_id)

        for row in web["users"]:
            add_user(row["github_id"], login=row["login"], first_seen=row["first_seen"], last_seen=row["last_seen"])
        for row in web["oauth_states"]:
            add("oauth_states", state_hash=row["state_hash"], expires_at=row["expires_at"])

        accounts = {}    # 기관 → 클라우드 계정 번호(지금 코드는 기관에 하나)
        for row in org["orgs"]:
            add("institutions", institution_id=row["org"], tag_prefix=row["tag_prefix"])
            if not row["active"]:    # 원본에는 끊은 시각이 없어 옮긴 시각을 적는다
                report["disconnected_orgs"].append(row["org"])
            accounts[row["org"]] = uuid.uuid4().hex
            add("cloud_accounts", cloud_account_id=accounts[row["org"]], institution_id=row["org"], provider="aws",
                account_ref=row["account_id"], external_id=row["external_id"], template_version=row["template"],
                region=row["region"], connection_version=row["connection_version"],
                disconnected_at=None if row["active"] else migrated_at)

        members = {}    # (기관, GitHub 번호) → 회원 번호
        for row in org["members"]:
            github_id = int(row["member"])
            need_user(github_id)
            members[row["org"], github_id] = uuid.uuid4().hex
            add("members", member_id=members[row["org"], github_id], institution_id=row["org"], github_id=github_id,
                role=row["role"], status="active" if row["active"] else "inactive",
                membership_version=row["membership_version"])

        plan_orgs = {row["plan_id"]: row["org"] for row in org["plans"]}
        for row in web["plan_owners"]:
            need_user(row["github_id"])
            # D-131 ⑤·D-144 ⑦: 계획의 기관을 적은 자료가 있고 그 기관의 회원 행도 있을 때만 잇는다
            institution = plan_orgs.pop(row["plan_id"], None)
            member_id = members.get((institution, row["github_id"]))
            add("plan_owners", plan_id=row["plan_id"], github_id=row["github_id"], created_at=row["created_at"],
                member_id=member_id, cloud_account_id=accounts.get(institution) if member_id else None,
                is_migrated=1)
        report["plans_without_owner_row"] = sorted(plan_orgs)

        for row in web["history"]:
            if row.get("github_id") is not None:    # 로그인 전에 만든 파일에는 이 칸이 없다
                need_user(row["github_id"])
            add("history", **row)
    return report


def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.db_migrate")
    parser.add_argument("--web", required=True, help="SERVER_GUARD_WEB_DB 파일")
    parser.add_argument("--org", help="SERVER_GUARD_ORG_DB 파일")
    args = parser.parse_args(argv)
    url = env.get(ENV_DB, "").strip()
    if not url:
        print(f"{ENV_DB}를 설정한다", file=sys.stderr)
        return 2
    target = Database(url)
    target.initialize_schema()
    print(json.dumps(migrate(target, args.web, args.org), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
