"""기관 소속 확인을 거치는 읽기 전용 조회. `SERVER_GUARD_ORG_DB`가 있을 때만, 로그인을 켠 engine 모드 서버에만 붙는다.

소속·연결·계획·관리자 이력의 원본은 **회원 서버(3.1·3.3)가 생기기 전의 임시 SQLite**다 — 바꿔 끼울 지점은 `OrgStore` 하나다.
조회는 `org_read_guard.read_plan_pages`를 거치고, 응답은 회수와 같은 원본의 읽기 임대 안에서 내보낸다.
앱의 HTTP 미들웨어가 응답을 중간에서 받으므로, 임대만으로는 실제 전송까지 덮지 못한다. 그래서 가장 바깥의
`OrgSendGuard`가 파일 잠금을 **마지막 전송이 끝날 때까지** 잡고, 소속·연결·관리자 원본의 변경은 그 잠금을 기다린다.
STS는 가상(`EngineSts`)이라 실제 AWS를 부르지 않는다.
운영 명령: python -m server_guard.org_access {init,connect,add-member,revoke-member,disconnect,add-plan,load-admin,set-admin-head}
"""
import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID

import anyio
from fastapi import APIRouter, HTTPException, Request
from starlette.responses import Response

from .admin_recovery import AdminHead, AdminTarget, verify_admin_history
from .org_aws import OrgAwsError, OrgCloudAccount
from .org_read_guard import ReadBinding, read_plan_pages
from .web_auth import SESSION_COOKIE
from .web_history import ENV_WEB_DB

try:
    import fcntl                               # POSIX(Linux·macOS) 전용 — 없는 운영체제에서는 기관 기능을 켤 수 없다(`install`·`main`)
except ImportError:
    fcntl = None
POSIX_ONLY = "기관 조회는 POSIX(Linux·macOS)에서만 쓴다 — 회수와 응답 전송을 맞추는 파일 잠금이 필요하다"

ENV_DB = "SERVER_GUARD_ORG_DB"
ROLES = ("member", "admin")
PAGE_SIZE, PAGE_LIMIT, SEND_SECONDS = 2, 50, 10.0
PREFIX = "/api/org/"
HELD = "cpc.org_held"                  # 요청이 잡은 읽기 잠금(파일 번호). `OrgSendGuard`가 전송 뒤에 닫는다
_log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orgs(org TEXT PRIMARY KEY, account_id TEXT NOT NULL, tag_prefix TEXT NOT NULL, external_id TEXT NOT NULL,
    template TEXT NOT NULL, region TEXT NOT NULL, connection_version INTEGER NOT NULL, active INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS members(org TEXT NOT NULL, member TEXT NOT NULL, role TEXT NOT NULL, membership_version INTEGER NOT NULL,
    active INTEGER NOT NULL, PRIMARY KEY(org, member));
CREATE TABLE IF NOT EXISTS plans(plan_id TEXT PRIMARY KEY, org TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS admin_history(org TEXT NOT NULL, team TEXT NOT NULL, document TEXT NOT NULL, PRIMARY KEY(org, team));
CREATE TABLE IF NOT EXISTS admin_heads(org TEXT NOT NULL, team TEXT NOT NULL, generation INTEGER NOT NULL, event_id TEXT NOT NULL,
    membership_version INTEGER NOT NULL, PRIMARY KEY(org, team));
"""


class OrgStore:
    """읽기는 짧게, 쓰기(회수)는 길게 기다린다 — 겹치면 조회가 먼저 거부되고 회수가 들어간다."""

    def __init__(self, path, timeout=30.0, read_timeout=2.0):
        self.path, self.timeout, self.read_timeout = str(path), timeout, min(read_timeout, timeout)

    def _lock_file(self, suffix):
        return os.open(os.path.realpath(self.path) + suffix, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)

    def hold(self):
        """응답을 다 내보낼 때까지의 읽기 잠금(파일 번호, 호출부가 닫는다). 변경이 기다리는 중이면 거절한다."""
        gate, readers = self._lock_file(".gate"), self._lock_file(".readers")
        try:
            fcntl.flock(gate, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(readers, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(readers)
            raise PermissionError("changing") from None
        finally:
            os.close(gate)
        return readers

    @contextmanager
    def _writing(self):
        """새 읽기를 막고(gate), 내보내는 중인 응답이 끝나기를 기다린다. `timeout`을 넘으면 실패한다."""
        files = [self._lock_file(".gate"), self._lock_file(".readers")]
        deadline = time.monotonic() + self.timeout
        try:
            for fd in files:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise sqlite3.OperationalError("organization responses still in flight") from None
                        time.sleep(0.02)
            yield
        finally:
            for fd in files:
                os.close(fd)

    @contextmanager
    def _db(self, begin):
        if begin != "BEGIN":
            with self._writing(), self._transaction(begin) as db:
                yield db
            return
        with self._transaction(begin) as db:
            yield db

    @contextmanager
    def _transaction(self, begin):
        timeout = self.read_timeout if begin == "BEGIN" else self.timeout
        with closing(sqlite3.connect(self.path, timeout=timeout, isolation_level=None)) as db:
            db.execute(begin)
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def init(self):
        with closing(sqlite3.connect(self.path, timeout=self.timeout)) as db:
            db.executescript(_SCHEMA)
        os.chmod(self.path, 0o600)

    def check(self):
        with self._db("BEGIN") as db:
            for table in ("orgs", "members", "plans", "admin_history", "admin_heads"):
                db.execute(f"SELECT 1 FROM {table} LIMIT 1")

    # ---- 운영 쓰기(회수 포함) ----
    def connect(self, org, account_id, tag_prefix, external_id, template, region):
        with self._db("BEGIN IMMEDIATE") as db:
            row = db.execute("SELECT connection_version FROM orgs WHERE org=?", (org,)).fetchone()
            version = 1 if row is None else row[0] + 1
            _account(org, account_id, tag_prefix, external_id, template)        # 모양이 틀리면 저장하지 않는다
            db.execute("INSERT OR REPLACE INTO orgs VALUES(?,?,?,?,?,?,?,1)",
                       (org, account_id, tag_prefix, external_id, template, region, version))

    def set_member(self, org, member, role, active):
        if role is not None and role not in ROLES:
            raise ValueError("unknown role")
        with self._db("BEGIN IMMEDIATE") as db:
            row = db.execute("SELECT role, membership_version FROM members WHERE org=? AND member=?", (org, member)).fetchone()
            if row is None and not active:
                raise ValueError("no such member")
            version = 1 if row is None else row[1] + 1
            db.execute("INSERT OR REPLACE INTO members VALUES(?,?,?,?,?)", (org, member, role or row[0], version, int(active)))

    def disconnect(self, org):
        with self._db("BEGIN IMMEDIATE") as db:
            if db.execute("UPDATE orgs SET active=0, connection_version=connection_version+1 WHERE org=?", (org,)).rowcount != 1:
                raise ValueError("no such organization")

    def add_plan(self, org, plan_id):
        with self._db("BEGIN IMMEDIATE") as db:
            db.execute("INSERT INTO plans VALUES(?,?)", (plan_id, org))          # 이미 있는 계획의 기관은 바꾸지 않는다

    def load_admin(self, org, team, document):
        with self._db("BEGIN IMMEDIATE") as db:
            db.execute("INSERT OR REPLACE INTO admin_history VALUES(?,?,?)", (org, team, json.dumps(document)))

    def set_admin_head(self, org, team, generation, event_id, membership_version):
        """권한 원본의 최신 사건. 이력 문서와 따로 넣는다 — 문서가 스스로 최신이라고 말하지 못하게."""
        with self._db("BEGIN IMMEDIATE") as db:
            db.execute("INSERT OR REPLACE INTO admin_heads VALUES(?,?,?,?,?)",
                       (org, team, int(generation), str(UUID(event_id)), int(membership_version)))

    # ---- 읽기 ----

    def org_of_plan(self, plan_id):
        with self._db("BEGIN") as db:
            row = db.execute("SELECT org FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
        return None if row is None else row[0]

    @staticmethod
    def _binding(db, member, org, account_id, plan_id):
        row = db.execute(
            "SELECT m.membership_version, o.connection_version, o.account_id, o.tag_prefix, o.external_id, o.template, o.region "
            "FROM members m JOIN orgs o ON o.org=m.org JOIN plans p ON p.org=o.org "
            "WHERE m.member=? AND m.org=? AND p.plan_id=? AND m.active=1 AND o.active=1", (member, org, plan_id)).fetchone()
        if row is None or (account_id is not None and row[2] != account_id):
            raise PermissionError("no binding")
        account = _account(org, row[2], row[3], row[4], row[5])
        return ReadBinding(member, org, row[0], row[1], account, frozenset({row[6]}), row[5])

    def binding(self, member, org, account_id, plan_id):
        with self._db("BEGIN") as db:
            return self._binding(db, member, org, account_id, plan_id)

    @contextmanager
    def lease(self, expected, plan_id, alive):
        """읽기 임대: 공유 잠금을 쥔 동안 회수·연결 변경의 커밋이 기다린다. 아직 유효한지 다시 확인하는 함수를 준다."""
        with self._db("BEGIN") as db:
            def still_held():
                current = self._binding(db, expected.member, expected.org, expected.account.account_id, plan_id)
                if current != expected or not alive():
                    raise PermissionError("inactive binding")
            still_held()
            yield still_held

    def admin_record(self, member, org, team):
        """한 트랜잭션에서 읽은 (현재 역할·소속 세대, 최신 사건, 이력 문서). 소속이 없거나 이력이 없으면 None."""
        with self._db("BEGIN") as db:
            state = db.execute("SELECT role, membership_version FROM members WHERE org=? AND member=? AND active=1", (org, member)).fetchone()
            head = db.execute("SELECT generation, event_id, membership_version FROM admin_heads WHERE org=? AND team=?", (org, team)).fetchone()
            row = db.execute("SELECT document FROM admin_history WHERE org=? AND team=?", (org, team)).fetchone()
        if state is None or head is None or row is None:
            return None
        return state, head, json.loads(row[0])


def _account(org, account_id, tag_prefix, external_id, template):
    roles = {f"{p}_role_arn": f"arn:aws:iam::{account_id}:role/{tag_prefix}{p}" for p in ("read", "delete", "tag")}
    return OrgCloudAccount(org_ref=org, account_id=account_id, tag_prefix=tag_prefix, external_id=external_id,
                           template_version=template, **roles)


class EngineSts:
    """engine 모드의 가상 STS — 요청한 역할을 그대로 맡은 것으로 답한다. 자격 값은 쓸 수 없는 표시 문자열이다."""

    def assume_role(self, *, RoleArn, RoleSessionName, DurationSeconds, ExternalId, **_):
        account, name = RoleArn.split(":")[4], RoleArn.rsplit("/", 1)[1]
        return {"AssumedRoleUser": {"Arn": f"arn:aws:sts::{account}:assumed-role/{name}/{RoleSessionName}"},
                "Credentials": {"AccessKeyId": "engine-only", "SecretAccessKey": "engine-only", "SessionToken": "engine-only",
                                "Expiration": datetime.now(timezone.utc) + timedelta(seconds=DurationSeconds)}}


def admin_check(document, head, org, team):
    """저장한 이력 문서를 권한 원본의 최신 사건(`head`)과 `verify_admin_history`로 대조한다."""
    events = []
    for raw in document["events"]:
        event = dict(raw)
        for key in ("event_id", "subject_org_id", "team_id"):
            event[key] = UUID(event[key])
        for key in ("actor_org_id", "actor_id"):
            if event.get(key) not in (None, "service", "system"):
                try:
                    event[key] = UUID(event[key])
                except ValueError:
                    pass
        events.append(event)

    def read_head(org_id, team_id):
        return AdminHead(org_id, team_id, head[0], UUID(head[1]), head[2])

    refs = {UUID(raw["event_id"]): raw.get("source_ref", "") for raw in document["events"]}

    def resolve_targets(expected, ref):
        return [AdminTarget(expected, t["member"], t["active"]) for t in document["targets"] if t["source_ref"] == ref]

    return verify_admin_history(events, UUID(org), UUID(team), read_head=read_head,
                                source_ref=lambda event: refs[event["event_id"]], resolve_targets=resolve_targets)


class OrgSendGuard:
    """가장 바깥의 ASGI 층. 기관 조회의 읽기 잠금을 실제 전송이 끝난 뒤에 닫고, 전송에 시간 상한을 둔다."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(PREFIX):
            return await self.app(scope, receive, send)
        held = []

        async def paced(message):                                  # 읽지 않는 상대가 회수를 붙잡지 못한다
            await asyncio.wait_for(send(message), SEND_SECONDS)
        try:
            await self.app(dict(scope, **{HELD: held}), receive, paced)
        finally:
            for fd in held:
                os.close(fd)


def _hold(store, request):
    held = request.scope.get(HELD)
    if held is None:                                               # 바깥 층 없이는 전송까지 지킬 수 없다
        raise PermissionError("unguarded")
    held.append(store.hold())


class _LeasedRows(Response):
    """`read_plan_pages`를 작업 스레드에서 돌리고, 읽기 임대 안에서 응답을 내보낸다."""

    def __init__(self, produce):
        super().__init__()
        self._produce = produce

    async def __call__(self, scope, receive, send):
        async def deliver(body, status):
            with anyio.fail_after(SEND_SECONDS):                 # 느린 상대가 회수를 오래 붙잡지 못한다
                await Response(body, status, media_type="application/json", headers={"Cache-Control": "no-store"})(scope, receive, send)

        def run():
            sent = []

            def publish(payload):
                sent.append(True)
                anyio.from_thread.run(deliver, payload, 200)
                return True
            try:
                self._produce(publish)
                return
            except PermissionError:
                status, detail = 403, "조회 권한이 바뀌었거나 확인할 수 없어요."
            except OrgAwsError:
                status, detail = 502, "기관 계정 읽기 역할을 쓸 수 없어요."
            except Exception as exc:                              # noqa: BLE001 — 원인 문구에 계정 정보가 섞일 수 있다
                _log.warning("기관 조회 실패: %s", type(exc).__name__)
                status, detail = 503, "지금은 조회할 수 없어요."
            if sent:
                raise RuntimeError("response already started")
            anyio.from_thread.run(deliver, json.dumps({"detail": detail}, ensure_ascii=False), status)

        await anyio.to_thread.run_sync(run)


def build_router(store, *, auth, rows_for, sts=None, on_page=None):
    """`rows_for(plan_id)`는 그 계획의 조회 행(dict) 목록. `on_page`는 시험이 조회 중 변화를 넣는 자리다."""
    router = APIRouter()
    sts = sts or EngineSts()

    def member_of(request):
        user = getattr(request.state, "user", None)
        if user is None:
            raise HTTPException(401, "로그인이 필요해요.")
        return str(user.github_id), user

    @router.get("/api/org/plans/{plan_id}")
    def org_plan(plan_id: str, request: Request):
        member, user = member_of(request)
        token = request.cookies.get(SESSION_COOKIE)
        org = store.org_of_plan(plan_id)
        try:
            if org is None:
                raise PermissionError("unknown plan")
            expected = _plan_binding(store, member, org, plan_id)
        except PermissionError:
            raise HTTPException(404, "그 계획을 찾을 수 없어요.") from None

        def fetch_page(_session, plan, cursor):
            if on_page is not None:
                on_page(plan, cursor)
            rows = rows_for(plan)
            start = int(cursor or 0)
            following = start + PAGE_SIZE
            return rows[start:following], str(following) if following < len(rows) else None

        def alive():
            current = auth.user_for(token)
            return current is not None and current.github_id == user.github_id

        def publication(current, plan):
            _hold(store, request)                                  # 임대보다 먼저: 전송이 끝날 때까지 남는다
            return store.lease(current, plan, alive)

        def produce(publish):
            read_plan_pages(expected, plan_id=plan_id, region=next(iter(expected.regions)), resolve_plan=store.binding, sts=sts,
                            session_name="cpc-org-read", fetch_page=fetch_page, page_limit=PAGE_LIMIT,
                            publication=publication,
                            deliver=lambda rows: publish(json.dumps({"planId": plan_id, "orgId": org, "rows": list(rows)}, ensure_ascii=False)))

        return _LeasedRows(produce)

    @router.get("/api/org/{org}/teams/{team}/admin")
    def team_admin(org: str, team: str, request: Request):
        """호출자가 권한 원본과 대조해 확인된 그 팀의 현재 관리자일 때만 답한다. 관리자를 지정·변경하지 않는다."""
        member, _ = member_of(request)
        try:
            _hold(store, request)                                  # 확인한 뒤 전송이 끝날 때까지 원본이 바뀌지 않는다
        except PermissionError:
            raise HTTPException(403, "조회 권한이 바뀌었거나 확인할 수 없어요.") from None
        record = store.admin_record(member, org, team)
        if record is None:
            raise HTTPException(404, "그 팀을 찾을 수 없어요.")
        (role, version), head, document = record
        try:
            target = admin_check(document, head, org, team)
        except (ValueError, KeyError, TypeError) as exc:
            _log.warning("관리자 이력 대조 실패: %s", type(exc).__name__)
            raise HTTPException(503, "관리자 이력을 확인할 수 없어요.") from None
        if target.member != member or role != "admin" or version != target.head.membership_version:
            raise HTTPException(403, "이 팀의 관리자가 아니에요.")
        return {"teamId": team, "generation": target.head.generation}

    return router


class OrgAccessConfigError(Exception):
    pass


def _same_file(a, b):
    """같은 파일을 가리키는가(다른 이름·심볼릭 링크·하드 링크 포함). 한쪽이 아직 없으면 풀어 쓴 경로로 비교한다."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.realpath(a) == os.path.realpath(b)


def install(app, *, auth, mode, rows_for, env=None):
    """설정이 없으면 아무 라우트도 더하지 않는다. 있는데 조건이 안 맞으면 시작하지 않는다."""
    env = os.environ if env is None else env
    path = env.get(ENV_DB, "").strip()
    if not path:
        return False
    if fcntl is None:
        raise OrgAccessConfigError(f"{ENV_DB}: {POSIX_ONLY}")
    if not auth.enabled or mode != "engine":
        raise OrgAccessConfigError(f"{ENV_DB}는 로그인을 켠 engine 모드에서만 쓴다")
    if not os.path.isfile(path):
        raise OrgAccessConfigError("기관 저장소가 없다 — init 명령으로 만든다")
    if auth.path and _same_file(path, auth.path):    # 로그인을 공용 DB에만 두면 파일이 없다
        # 조회는 기관 저장소의 읽기 잠금을 쥔 채 로그인 세션을 다시 확인하고, 그 확인은 로그인 저장소에 마지막 활동 시각을 쓴다.
        raise OrgAccessConfigError(f"{ENV_DB}는 로그인 저장소({ENV_WEB_DB})와 다른 파일이어야 한다")
    store = OrgStore(path)
    try:
        store.check()
    except sqlite3.Error as exc:
        raise OrgAccessConfigError(f"기관 저장소를 읽지 못했다({type(exc).__name__})") from None
    app.add_middleware(OrgSendGuard)                               # 마지막에 더해 가장 바깥에 둔다
    app.include_router(build_router(store, auth=auth, rows_for=rows_for))
    return True


def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.org_access")
    if fcntl is None:
        parser.error(POSIX_ONLY)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    connect = sub.add_parser("connect", help="기관 계정 연결(다시 실행하면 연결 세대가 오른다). External ID는 SERVER_GUARD_ORG_EXTERNAL_ID로 준다")
    for name in ("org", "account", "tag-prefix", "template", "region"):
        connect.add_argument(f"--{name}", required=True)
    for name in ("add-member", "revoke-member"):
        command = sub.add_parser(name)
        command.add_argument("--org", required=True)
        command.add_argument("--member", required=True, help="GitHub 숫자 사용자 ID")
        if name == "add-member":
            command.add_argument("--role", choices=ROLES, default="member")
    sub.add_parser("disconnect").add_argument("--org", required=True)
    sub.add_parser("upgrade-template", help="연결된 기관의 옛 템플릿 버전을 지금 버전으로 올린다. 끊은 기관은 다시 열지 않고 실패한다").add_argument("--org", required=True)
    plan = sub.add_parser("add-plan")
    plan.add_argument("--org", required=True)
    plan.add_argument("--plan", required=True)
    head = sub.add_parser("set-admin-head", help="권한 원본의 최신 관리자 사건")
    for name in ("org", "team", "event", "generation", "membership-version"):
        head.add_argument(f"--{name}", required=True)
    admin = sub.add_parser("load-admin", help="검증한 관리자 이력(events·targets)을 넣는다")
    for name in ("org", "team", "file"):
        admin.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)
    path = env.get(ENV_DB, "").strip()
    if not path:
        print(f"{ENV_DB}를 설정한다", file=sys.stderr)
        return 2
    store = OrgStore(path)
    try:
        if args.command == "init":
            store.init()
        elif args.command == "connect":
            store.connect(args.org, args.account, args.tag_prefix, env.get("SERVER_GUARD_ORG_EXTERNAL_ID", ""), args.template, args.region)
        elif args.command == "add-member":
            store.set_member(args.org, args.member, args.role, True)
        elif args.command == "revoke-member":
            store.set_member(args.org, args.member, None, False)
        elif args.command == "disconnect":
            store.disconnect(args.org)
        elif args.command == "upgrade-template":
            _upgrade_template(store, args.org)
        elif args.command == "add-plan":
            store.add_plan(args.org, args.plan)
        elif args.command == "set-admin-head":
            store.set_admin_head(args.org, args.team, args.generation, args.event, args.membership_version)
        else:
            with open(args.file, encoding="utf-8") as handle:
                store.load_admin(args.org, args.team, json.load(handle))
    except (ValueError, OrgAwsError, sqlite3.Error, OSError) as exc:
        print(f"실패: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("ok")
    return 0


OLD_TEMPLATES, NEW_TEMPLATE = ("org-setup-v02", "org-setup-v03", "org-setup-v04", "org-setup-v05", "org-setup-v06"), "org-setup-v07"


def _upgrade_template(store, org):
    """지금 연결된 기관의 `OLD_TEMPLATES` 기록만 `NEW_TEMPLATE`로 올린다. 대상 확인과 저장이 한 트랜잭션이라, 먼저 들어온 연결 끊기를 덮어쓰지 않는다.
    계정·접두어·External ID·리전은 저장된 값을 그대로 쓰고, 연결 세대를 올려 진행 중이던 조회를 거절시킨다."""
    marks = ", ".join("?" * len(OLD_TEMPLATES))
    with store._db("BEGIN IMMEDIATE") as db:
        row = db.execute(f"SELECT account_id, tag_prefix, external_id FROM orgs WHERE org=? AND active=1 AND template IN ({marks})",
                         (org, *OLD_TEMPLATES)).fetchone()
        if row is None:
            raise ValueError("no connected organization with the previous template")
        _account(org, *row, NEW_TEMPLATE)                                   # 지금 규칙에 맞지 않으면 올리지 않는다
        db.execute("UPDATE orgs SET template=?, connection_version=connection_version+1 WHERE org=?", (NEW_TEMPLATE, org))


def _plan_binding(store, member, org, plan_id):
    """회원의 연결 정보. 소속은 맞는데 저장된 연결을 지금 규칙으로 읽지 못하면(옛 템플릿 버전 등) 503으로 다시 연결하라고 알린다."""
    try:
        return store.binding(member, org, None, plan_id)
    except OrgAwsError as exc:
        _log.warning("저장된 기관 연결을 쓸 수 없다: %s", exc)
        raise HTTPException(503, "기관의 AWS 연결을 다시 연결해야 해요. 운영자에게 알려 주세요.") from None


if __name__ == "__main__":
    raise SystemExit(main())
