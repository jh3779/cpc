"""기존 SQLite의 웹 서버 표, 기관·회원 표, 알림 전달 기록을 공용 DB로 옮긴다(D-131 ①④⑤, D-144 ⑦).

`SERVER_GUARD_DB=<공용 DB 주소> python -m server_guard.db_migrate --web <웹 DB> [--org <기관 DB>] [--delivery <알림 DB>]`
웹 서버, 기관 운영 명령, 알림 worker를 모두 멈춘 뒤 실행한다. 대상은 `initialize_schema`로 만든 빈 DB다.
웹·기관 원본은 읽기 전용으로 열고, 대상에는 한 트랜잭션으로 넣는다(실패하면 아무것도 남지 않는다).
알림 원본은 옮기기 전에 쓰기를 막는 트리거를 건다(옛 worker가 다시 켜져도 새 알림을 잡지 못한다). 대상에 넣지 못하면 푼다.
옮긴 뒤 서버를 켜기 전에 `--compare`로 웹 DB와 공용 DB의 내용을 한 행씩 비교한다(`compare`).
`--check`는 서버를 멈추기 전에, 웹 DB에 옮기지 않은 것이 남았는지 읽기만 하고 알린다(`not_moved`).
공용 DB를 쓰다가 설정을 뺀 동안 웹 DB에 생긴 계획은 `--add-plans`로 더한다(`add_plans`).
로그인만 공용 DB에 두던 버전(#633)을 쓰다가 올릴 때는 웹 DB에 남은 작업 기록과 운영 변경 알림을 `--add-records`로 더한다(`add_records`).
임대가 남은 전송(`sending`·`needs_check`)이 있으면 옮기지 않는다. 세션은 옮기지 않는다(모두 다시 로그인).
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .db import ENV_DB, Database, timestamp
from .discord_delivery_shared import alert_key, channel_alert_id

_WEB_COPIED = ("users", "oauth_states", "plan_owners", "history", "ops_watches", "ops_notices", "ops_history")
_ORG_COPIED = ("orgs", "members", "plans")
_PLAN_COPIED = ("users", "plan_owners")    # `--add-plans`가 읽는 것. 옛 감시 표의 모양이 달라도 막지 않는다
# 이 명령이 행을 넣는 새 표. 옮겨졌는지는 이 표를 모두 봐야 안다(history만 있는 원본도 있다)
_TARGET_TABLES = ("users", "oauth_states", "institutions", "cloud_accounts", "members", "plan_owners", "history",
                  "ops_watches", "ops_notices", "ops_history", "bot_deliveries")
ALERT_ID_MAX = 255    # schema/mysql.sql의 bot_deliveries.alert_id 길이. SQLite 칸에는 제한이 없다


# 원본 표에 있어야 하는 열. history.github_id는 로그인 전에 만든 파일에 없어 넣지 않는다
_COLUMNS = {
    "users": "github_id login first_seen last_seen", "oauth_states": "state_hash expires_at",
    "plan_owners": "plan_id github_id created_at", "history": "id at kind mode project plan_id status detail",
    "ops_watches": "watch_id plan_id repo branch state is_public pending_sha pending_since last_seen_sha last_checked_at head_observed_at "
                   "deployed_sha backend baseline_sha baseline_result latest_sha latest_result revision",
    "ops_notices": "notice_id watch_id kind change_key fields baseline_sha created_at status superseded_at delivered_at response reason "
                   "responded_by responded_at",
    "ops_history": "seq watch_id baseline_sha sha observed_at changes",
    "orgs": "org account_id tag_prefix external_id template region connection_version active",
    "members": "org member role membership_version active", "plans": "plan_id org",
}


def _require(db, path, tables, role, copied):
    """다른 SQLite 파일을 원본으로 받으면 빈 원본처럼 옮기고 성공하므로, 있어야 할 표나 열이 없으면 멈춘다."""
    present = set(tables)
    if role == "web":    # 로그인을 끈 서버의 파일에는 history만, 처음부터 공용 DB를 쓴 서버의 파일에는 로그인 표만 있다. 로그인 표는 셋이 함께 만들어진다
        login = {"users", "oauth_states", "plan_owners"}
        required = login if login & present else {"history"}
    else:
        required = set(_ORG_COPIED)
    if missing := sorted(required - present):
        raise RuntimeError(f"--{role} file {Path(path).name} has no table: {', '.join(missing)}")
    for table in sorted(present & set(copied)):
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if missing := sorted(set(_COLUMNS[table].split()) - columns):
            raise RuntimeError(f"--{role} file {Path(path).name} has no column in {table}: {', '.join(missing)}")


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
        _require(db, path, tables, "org" if copied is _ORG_COPIED else "web", copied)
        rows = {name: [dict(r) for r in db.execute(f"SELECT * FROM {name}")] if name in tables else []
                for name in copied}
        left = {name: db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                for name in tables if name not in copied}
    return rows, {name: count for name, count in left.items() if count}


def _ops_values(web, owned=None):
    """운영 변경 알림 세 표의 새 행과, 계획의 주인이 없어 옮기지 않는 감시 대상의 계획.

    로그인을 끈 서버에서 만든 감시 대상은 주인이 없어, 공용 DB를 쓰는 서버에서는 아무도 열 수 없다.
    """
    owned = {row["plan_id"] for row in web["plan_owners"]} if owned is None else owned
    watches = [row for row in web["ops_watches"] if row["plan_id"] in owned]
    if unknown := sum(not row["deployed_sha"] for row in watches):    # 기준 커밋(baseline_sha)은 「확인」하면 바뀌므로 대신 쓰지 않는다
        raise RuntimeError(f"감시 대상 {unknown}개에 처음 배포한 커밋(deployed_sha)이 없다. 배포 기록에서 확인한 값을 채운 뒤 다시 한다")
    moved = {row["watch_id"] for row in watches}
    values = {"ops_watches": [{name: row[name] for name in _COLUMNS["ops_watches"].split()} for row in watches]}
    for table in ("ops_notices", "ops_history"):
        values[table] = [{name: row[name] for name in _COLUMNS[table].split()} for row in web[table] if row["watch_id"] in moved]
    for row in values["ops_notices"]:
        person = (row.pop("responded_by") or "").removeprefix("github:")
        row["responded_by_github_id"] = int(person) if person.isdecimal() else None
    return values, sorted(row["plan_id"] for row in web["ops_watches"] if row["plan_id"] not in owned)


_BLOCKS = [(f"moved_{table}_{action.lower()}", table, action)
           for table in ("notification_delivery", "notification_review") for action in ("INSERT", "UPDATE", "DELETE")]


def _delivery_rows(db, target):
    """옛 알림 행에 새 표의 alert_id를 붙여 돌려준다. MySQL 칸에 들어가지 않는 ID가 있으면 옮기기 전에 멈춘다."""
    db.row_factory = sqlite3.Row
    rows = [dict(r) for r in db.execute(
        "SELECT d.*, r.started_at, r.operator_at FROM notification_delivery d "
        "LEFT JOIN notification_review r USING (channel_id, notice_id) ORDER BY notice_id, channel_id")]
    seen = set()    # 옛 저장소는 채널이 다르면 같은 알림 ID를 쓸 수 있었다
    for row in rows:
        notice_id = row["notice_id"]
        row["alert_id"] = channel_alert_id(notice_id, row["channel_id"]) if notice_id in seen else notice_id
        seen.add(notice_id)
    longest = max((len(row["alert_id"]) for row in rows), default=0)
    if target.mysql and longest > ALERT_ID_MAX:
        raise RuntimeError(f"알림 ID가 너무 길어 옮길 수 없습니다(필요한 길이 {longest}자, 칸 길이 {ALERT_ID_MAX}자). "
                           "README의 db_migrate.py 설명을 따르세요")
    return rows


def _check_delivery(path, target):
    if path is not None:
        uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            _delivery_rows(db, target)


def _freeze_delivery(path, now, target):
    """옛 알림 DB의 쓰기를 막고 행을 돌려준다. 한 쓰기 트랜잭션이라 확인과 차단 사이에 새 선점이 끼지 않는다.

    이미 막힌 원본은 거절한다. 다른 이전이 돌고 있거나 끝난 원본이라, 이쪽의 실패가 그 차단을 풀면 안 된다.
    """
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")    # 실패하면 연결을 닫을 때 되돌려진다
        triggers = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
        if any(name in triggers for name, _, _ in _BLOCKS):
            raise RuntimeError("delivery source is already blocked by another move (see README before unblocking)")
        rows = _delivery_rows(db, target)
        busy = [r for r in rows
                if r["state"] in ("sending", "needs_check") and r["available_at"] > now.timestamp()]
        if busy:
            raise RuntimeError(f"{len(busy)} deliveries are still in flight")
        for name, table, action in _BLOCKS:
            db.execute(f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {action} ON {table} "
                       "BEGIN SELECT RAISE(ABORT, 'moved to shared database'); END")
        db.execute("COMMIT")
    return rows


def _unfreeze_delivery(path):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        for name, _, _ in _BLOCKS:
            db.execute(f"DROP TRIGGER IF EXISTS {name}")


def _delivery_values(row):
    def when(seconds):
        return None if seconds is None else timestamp(datetime.fromtimestamp(seconds, timezone.utc))

    seq = row.get("creator_seq", row.get("assignment_number"))    # 이름을 바꾸기 전 파일
    destination = row["destination"]
    return dict(
        alert_id=row["alert_id"], alert_key=alert_key(row["resource_id"], row["kind"], row["day"], seq, destination),
        kind=row["kind"], expires_on=row["day"], creator_seq=seq, channel_id=row["channel_id"],
        discord_user_id=destination.removeprefix("dm:") if destination.startswith("dm:") else None,
        state=row["state"], claim_owner=row["token"], first_claimed_at=when(row["search_from"]),
        available_at=when(row["available_at"]), message_id=row["message_id"], response_code=row["response_code"],
        sent_at=when(row["sent_at"]), check_started_at=when(row["started_at"]), escalated_at=when(row["operator_at"]),
    )


def migrate(target, web_path, org_path=None, delivery_path=None, *, now=None):
    """옮긴 행 수와 옮기지 않은 것을 돌려준다."""
    web, web_left = _read(web_path, _WEB_COPIED)
    org, org_left = _read(org_path, _ORG_COPIED)
    if delivery_path is None:
        return _copy(target, web, web_left, org, org_left, [])
    deliveries = _freeze_delivery(delivery_path, now or datetime.now(timezone.utc), target)
    committing = []
    try:
        return _copy(target, web, web_left, org, org_left, deliveries, committing)
    except BaseException as error:
        if not committing:
            _unfreeze_delivery(delivery_path)
            raise
        # 저장을 확정하다 난 오류는 옮겨졌는지 알 수 없으므로 막은 채로 둔다
        raise RuntimeError(f"commit failed: {_safe(error)}. 알림 원본은 막힌 채입니다. "
                           "저장이 아직 처리 중일 수 있으니, 새 DB가 비어 보여도 README의 확인 절차를 마치기 전에는 "
                           "막은 것을 풀거나 다시 실행하지 마세요") from None


def _copy(target, web, web_left, org, org_left, deliveries, committing=None):
    report = {"copied": {}, "left_in_source": {**web_left, **org_left},
              "disconnected_orgs": [], "plans_without_owner_row": [], "ops_plans_without_owner_row": []}
    migrated_at = datetime.now(timezone.utc).isoformat()
    with target.transaction() as tx:
        if any(tx.all(f"SELECT 1 FROM {t} LIMIT 1") for t in _TARGET_TABLES):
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

        ops, report["ops_plans_without_owner_row"] = _ops_values(web)
        for table, rows in ops.items():
            for row in rows:
                if row.get("responded_by_github_id") is not None:
                    need_user(row["responded_by_github_id"])
                add(table, **row)

        for row in deliveries:
            add("bot_deliveries", **_delivery_values(row))
        if committing is not None:
            committing.append(True)
    return report


def add_plans(target, web_path):
    """이미 옮긴 공용 DB에, 웹 DB에만 있는 계획의 주인을 더한다. 있던 행은 고치지 않고, 주인이 다른 계획이 있으면 하나도 더하지 않는다.

    공용 DB의 세션은 모두 지운다 — 설정을 뺀 동안 회수한 사람의 옛 세션이 되살아나지 않게(이전 버전의 서버는 바꾼 흔적을 남기지 않는다).
    옮길 것이 없던 서버는 표만 만들고 끝났을 수 있어 행이 없어도 받는다. 표가 없으면 실패한다.
    """
    web, _ = _read(web_path, _PLAN_COPIED)
    with target.transaction() as tx:
        saved = {row["plan_id"]: row["github_id"] for row in tx.all("SELECT plan_id, github_id FROM plan_owners")}
        differ = sum(saved.get(row["plan_id"], row["github_id"]) != row["github_id"] for row in web["plan_owners"])
        if differ:
            raise RuntimeError(f"계획 {differ}개의 주인이 공용 DB와 다르다. 더한 것은 없다")
        known = {row["github_id"] for row in tx.all("SELECT github_id FROM users")}
        people = {row["github_id"]: row for row in web["users"]}
        new = [row for row in web["plan_owners"] if row["plan_id"] not in saved]
        for github_id in sorted({row["github_id"] for row in new} - known):
            person = people.get(github_id, {})
            tx.insert("users", github_id=github_id, login=person.get("login"), first_seen=person.get("first_seen"),
                      last_seen=person.get("last_seen"), revoke_epoch=0, link_version=0)
        tx.execute("DELETE FROM sessions")
        for row in new:
            tx.insert("plan_owners", plan_id=row["plan_id"], github_id=row["github_id"], created_at=row["created_at"], is_migrated=1)
    return {"added_plans": len(new), "already_there": len(web["plan_owners"]) - len(new)}


def add_records(target, web_path):
    """로그인과 계획의 주인만 공용 DB에 두던 서버(#633)가 웹 DB에 남긴 작업 기록과 운영 변경 알림을 더한다.

    있던 행은 고치지 않는다. 같은 번호의 행이 서로 다르면 하나도 더하지 않는다. 감시 대상은 공용 DB에 계획의 주인이 있는 것만 더한다.
    """
    web, _ = _read(web_path, _WEB_COPIED)
    _one_watch_per_plan(target)
    report = {"added": {}, "already_there": {}}
    with target.transaction() as tx:
        owners = {row["plan_id"]: row["github_id"] for row in tx.all("SELECT plan_id, github_id FROM plan_owners")}
        if left := sum(owners.get(row["plan_id"]) != row["github_id"] for row in web["plan_owners"]):
            raise RuntimeError(f"계획 {left}개의 주인이 공용 DB에 없거나 다르다. `--add-plans`를 먼저 한다. 더한 것은 없다")
        ops, report["ops_plans_without_owner_row"] = _ops_values(web, owners.keys())
        users = {row["github_id"] for row in tx.all("SELECT github_id FROM users")}
        for table, rows in {"history": _history(web), **ops}.items():
            key = _KEYS[table]
            saved = {row[key]: row for row in tx.all(f"SELECT * FROM {table}")}
            if differ := sum(row[key] in saved and _differs(saved[row[key]], row) for row in rows):
                raise RuntimeError(f"{table}의 {differ}개 행이 공용 DB의 같은 번호와 다르다. 더한 것은 없다")
            new = [row for row in rows if row[key] not in saved]
            for row in new:
                person = row.get("github_id", row.get("responded_by_github_id"))
                if person is not None and person not in users:
                    tx.insert("users", github_id=person, revoke_epoch=0, link_version=0)
                    users.add(person)
                tx.insert(table, **row)
            report["added"][table], report["already_there"][table] = len(new), len(rows) - len(new)
    return report


def _one_watch_per_plan(target):
    """#633까지의 표에는 계획마다 감시 대상이 하나라는 조건이 없다. 없으면 더한다."""
    name = "uq_ops_watches_plan_id"
    with target.transaction() as tx:
        if target.mysql:
            found = tx.all("SELECT 1 AS found FROM information_schema.statistics WHERE table_schema = DATABASE() "
                           "AND table_name = 'ops_watches' AND index_name = ?", (name,))
        else:                                                         # 표를 만들 때 건 조건의 색인에는 우리가 지은 이름이 남지 않는다
            found = [index for index in tx.all("SELECT name FROM pragma_index_list('ops_watches') WHERE \"unique\" = 1")
                     if [row["name"] for row in tx.all("SELECT name FROM pragma_index_info(?)", (index["name"],))] == ["plan_id"]]
        if not found:
            tx.execute(f"CREATE UNIQUE INDEX {name} ON ops_watches (plan_id)")


def _history(web):
    """로그인 전에 만든 파일에는 `github_id` 칸이 없다. 그 기록은 주인이 없다."""
    return [{"github_id": None, **row} for row in web["history"]]


def _differs(saved, wanted):
    return any(saved[name] != value for name, value in wanted.items())


_KEYS = {"users": "github_id", "oauth_states": "state_hash", "plan_owners": "plan_id", "history": "id",
         "ops_watches": "watch_id", "ops_notices": "notice_id", "ops_history": "seq"}


def compare(target, web_path, *, shared_owners=False):
    """웹 DB의 행이 공용 DB에 같은 값으로 있는지 표별로 센다. 값은 돌려주지 않는다. 서버를 켠 뒤에는 새 행이 생겨 다르게 나온다."""
    web, _ = _read(web_path, _WEB_COPIED)
    report = {}
    with target.transaction() as tx:
        owned = None
        if shared_owners:    # 주인이 공용 DB에만 있는 계획의 감시 대상도 센다
            owned = {row["plan_id"] for row in web["plan_owners"]} | {row["plan_id"] for row in tx.all("SELECT plan_id FROM plan_owners")}
        expected = {**web, "history": _history(web), **_ops_values(web, owned)[0]}
        for table, key in _KEYS.items():
            saved = {row[key]: row for row in tx.all(f"SELECT * FROM {table}")}
            wanted = {row[key]: row for row in expected[table]}
            missing = [k for k in wanted if k not in saved]
            different = [k for k, row in wanted.items() if k in saved and _differs(saved[k], row)]
            extra = [k for k in saved if k not in wanted
                     and not (table == "users" and saved[k]["login"] is None)]    # 로그인한 적 없는 회원·기록의 주인은 번호만 만들었다
            report[table] = {"source": len(wanted), "missing": len(missing), "different": len(different), "extra": len(extra)}
    return report


def not_moved(target, web_path):
    """공용 DB로 켜면 화면에서 사라질 웹 DB의 행을 표별로 센다. 읽기만 하고, 서버가 도는 중에 해도 된다.

    공용 DB에만 있는 행과, 옮긴 뒤 서버가 고친 감시 대상·알림은 세지 않는다. 사용자와 로그인 시도는 다시 로그인하면 생긴다.
    """
    report = compare(target, web_path, shared_owners=True)
    left = {table: report[table]["missing"] for table in ("plan_owners", "history", "ops_watches", "ops_notices", "ops_history")}
    # 주인이 다르면 웹 DB의 주인은 열지 못한다. 작업 기록과 변경 이력은 고치지 않으므로, 번호가 같고 내용이 다르면 따로 생긴 기록이다
    for table in ("plan_owners", "history", "ops_history"):
        left[table] += report[table]["different"]
    return left


def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.db_migrate")
    parser.add_argument("--web", required=True, help="SERVER_GUARD_WEB_DB 파일")
    parser.add_argument("--org", help="SERVER_GUARD_ORG_DB 파일")
    parser.add_argument("--delivery", help="알림 전달 기록(notification_delivery) 파일")
    parser.add_argument("--add-plans", action="store_true", help="이미 옮긴 공용 DB에, 웹 DB에만 있는 계획의 주인만 더하고 옛 세션을 지운다")
    parser.add_argument("--add-records", action="store_true", help="로그인만 공용 DB에 두던 버전에서 올릴 때, 웹 DB에 남은 작업 기록과 운영 변경 알림을 더한다")
    parser.add_argument("--compare", action="store_true", help="옮긴 뒤 서버를 켜기 전에, 웹 DB와 공용 DB의 내용을 비교한다. 다르면 종료 코드 1")
    parser.add_argument("--check", action="store_true", help="서버를 멈추기 전에, 웹 DB에 옮기지 않은 것이 남았는지 읽기만 하고 알린다. 남았으면 종료 코드 1")
    args = parser.parse_args(argv)
    if args.add_plans + args.add_records + args.compare + args.check + bool(args.org or args.delivery) > 1:
        parser.error("--add-plans, --add-records, --compare, --check는 --web하고만 하나씩 쓴다")
    url = env.get(ENV_DB, "").strip()
    if not url:
        print(f"{ENV_DB}를 설정한다", file=sys.stderr)
        return 2
    try:
        _read(args.web, _PLAN_COPIED if args.add_plans else _WEB_COPIED)    # 잘못 지정한 원본은 대상에 표를 만들기 전에 알린다
        _read(args.org, _ORG_COPIED)
        target = Database(url, read_only=args.check)
        if args.add_plans:
            print(json.dumps({**add_plans(target, args.web), "sessions_cleared": True}, ensure_ascii=False, indent=2))
            return 0
        if args.add_records:
            print(json.dumps(add_records(target, args.web), ensure_ascii=False, indent=2))
            return 0
        if args.check:
            report = not_moved(target, args.web)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print(f"옮기지 않은 행 {sum(report.values())}개", file=sys.stderr)
            return 1 if any(report.values()) else 0
        if args.compare:
            report = compare(target, args.web)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            wrong = sum(counts[name] for counts in report.values() for name in ("missing", "different", "extra"))
            print(f"다른 행 {wrong}개", file=sys.stderr)
            return 1 if wrong else 0
        _check_delivery(args.delivery, target)
        target.initialize_schema()
        report = migrate(target, args.web, args.org, args.delivery)
    except Exception as error:
        print(f"이전 실패: {_safe(error)}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _safe(error):
    """DB 오류 문구에는 저장하려던 값(External ID 등, D-141 ④)이 들어가므로 종류와 제약 이름만 남긴다."""
    if isinstance(error, RuntimeError):    # 이 코드가 만든 문구
        return str(error)
    constraint = re.search(r"for key '([\w.]+)'", str(error))
    return type(error).__name__ + (f" ({constraint[1]})" if constraint else "")


if __name__ == "__main__":
    sys.exit(main())
