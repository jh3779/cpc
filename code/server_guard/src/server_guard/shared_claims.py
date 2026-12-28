"""웹·명령줄·MCP 정리 실행 앞의 공용 영속 선점. 설정(SERVER_GUARD_CLAIM_*)이 있을 때만 쓴다.

삭제 호출 직전에 `RecoveryStore.persist`로 자원을 선점하고, 선점이 확인되지 않으면 클라우드를 부르지 않는다.
처리 중 표(guard_inflight)는 복구 전환 전에 실행 중인 호출이 없는지 확인하는 근거다.
운영 명령: python -m server_guard.shared_claims {init-test-schema,freeze,restore,status,confirm-stopped}
운영 MySQL의 표·이전은 D-131 담당의 접근 층에서 만든다. `init-test-schema`는 시험 DB(SQLite·같은 컴퓨터의 MySQL) 전용이다.
"""
import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from .port import AccessDenied, ClaimingDeletePort, CloudUnavailable, NotPermitted, ResourceInUse
from .recovery_barrier import Record, RecoveryBarrier
from .recovery_store import RecoveryStore

ENV_DB = "SERVER_GUARD_CLAIM_DB"
ENV_SCOPE = "SERVER_GUARD_CLAIM_SCOPE"
ENV_HEAD = "SERVER_GUARD_CLAIM_HEAD_FILE"
ENV_TIMEOUT = "SERVER_GUARD_CLAIM_TIMEOUT"
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
_NOTHING_HAPPENED = (AccessDenied, NotPermitted, ResourceInUse)   # executor가 「아무 일도 없었다」로 보는 거부와 같은 집합
_log = logging.getLogger(__name__)
_NAMESPACE = re.compile(r"engine|aws/[a-z]{2}(?:-[a-z]+)+-[0-9]")


class ClaimConfigError(Exception):
    pass


def normalize_key(raw):
    """저장 키(255바이트 한도). 긴 이름은 해시로 줄인다. 선점과 원장 반영이 같은 규칙을 쓴다."""
    if len(raw.encode()) <= 255:
        return raw
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def resource_key(namespace, resource_id):
    return normalize_key(f"{namespace}/{resource_id}")


def _in_namespace(resource, namespaces):
    """원장의 자원이 삭제 선점과 같은 키 모양인가: `engine/<계획>/<자원>`·`aws/<리전>/<자원>`.

    원장에는 **원문**만 받는다. 해시는 어느 자원·이름공간에서 만들었는지 확인할 수 없어 거부한다(저장할 때 줄인다).
    """
    for namespace in namespaces:
        if resource.startswith(namespace + "/"):
            rest = resource[len(namespace) + 1:]
            if namespace != "engine":
                return bool(rest)
            plan, _, resource_id = rest.partition("/")
            return bool(plan and resource_id)
    return False


def _ledger_resources(events):
    """원장에서 시작·불명·완료인 자원의 저장 키."""
    approved, used = {}, set()
    for event in events:
        targets = approved.pop(event.request_id, ())
        if event.state == "approved":
            approved[event.request_id] = event.resource_ids
        elif event.state in ("started", "unknown", "completed"):
            used.update(targets)
            used.update(event.resource_ids)
    return sorted({normalize_key(resource) for resource in used})


def _text(value):
    return value.decode() if isinstance(value, (bytes, bytearray)) else value


class SharedClaims(RecoveryStore):
    """RecoveryStore에 처리 중 표와 확정 거부 때의 해제를 더한다. 선점 판정 자체는 바꾸지 않는다."""

    _latched = False

    def initialize_schema(self):
        """빈 **시험** DB에만 쓴다. 운영 표의 생성·이전은 D-131 담당의 접근 층이 맡는다."""
        self.initialize_test_schema()
        with self._transaction() as cur:
            cur.execute("CREATE TABLE guard_inflight(scope VARBINARY(255), claim_id VARBINARY(255), resource VARBINARY(255) NOT NULL, "
                        "state VARCHAR(16) NOT NULL, PRIMARY KEY(scope, claim_id))" + (" ENGINE=InnoDB" if self.mysql else ""))

    def check_schema(self):
        """네 표와 필요한 열이 있는지 읽어 본다(없으면 예외)."""
        with self._transaction() as cur:
            for statement in ("SELECT scope, generation, tail, ready FROM guard_epoch",
                              "SELECT scope, request_id, generation FROM guard_request",
                              "SELECT scope, resource, request_id FROM guard_claim",
                              "SELECT scope, claim_id, resource, state FROM guard_inflight"):
                cur.execute(statement + " LIMIT 1")
                cur.fetchall()

    def status(self):
        with self._transaction() as cur:
            epoch = self._epoch(cur)
            cur.execute(self._sql("SELECT claim_id, resource, state FROM guard_inflight WHERE scope=?"), (self.scope,))
            inflight = [{"claim": _text(c), "resource": _text(r), "state": s} for c, r, s in cur.fetchall()]
            cur.execute(self._sql("SELECT COUNT(*) FROM guard_claim WHERE scope=?"), (self.scope,))
            claims = cur.fetchone()[0]
        head = self.verified_head()
        return {"epoch": None if epoch is None else dict(zip(("generation", "tail", "ready"), epoch)),
                "head": list(head) if head else None, "claims": claims, "inflight": inflight}

    def acquire(self, resource):
        """성공하면 선점 ID, 아니면 NotPermitted(클라우드를 부르지 않는다)."""
        if self._latched:
            raise NotPermitted("선점 저장 결과를 확인하지 못한 적이 있다 — 상태를 확인하고 서버를 다시 시작한다")
        claim = uuid.uuid4().hex
        try:
            generation = self._enter(claim, resource)
        except Exception as exc:
            _log.warning("선점 거부: 저장소 오류 %s", type(exc).__name__)
            raise NotPermitted(f"선점 저장소를 쓸 수 없다({type(exc).__name__})") from None
        if generation is None:
            _log.warning("선점 거부: 복구 중이거나 원장 세대 불일치")
            raise NotPermitted("복구 중이거나 원장 세대가 맞지 않아 실행하지 않는다")
        try:
            claimed = self.persist(generation, claim, [resource])
        except Exception as exc:
            # 커밋됐는지 알 수 없다. 점유는 남긴 채 이 프로세스의 실행을 닫는다.
            self._latched = True
            _log.warning("선점 결과 불명: %s — 이 프로세스의 실행을 닫는다", type(exc).__name__)
            self._leave(claim)
            raise NotPermitted(f"선점 결과를 확인하지 못했다({type(exc).__name__})") from None
        if not claimed:
            self._leave(claim)
            raise NotPermitted("이미 다른 실행이 맡았거나 지금은 선점할 수 없는 자원이다")
        return claim

    def ensure_current(self, claim, resource):
        """선점 반환 뒤 대기한 동안 동결되거나 대상·세대가 바뀌었으면 위임하지 않는다."""
        try:
            with self._transaction() as cur:
                epoch = self._epoch(cur)
                cur.execute(self._sql("""SELECT r.generation FROM guard_claim c
                    JOIN guard_request r ON r.scope=c.scope AND r.request_id=c.request_id
                    JOIN guard_inflight i ON i.scope=c.scope AND i.claim_id=c.request_id AND i.resource=c.resource
                    WHERE c.scope=? AND c.resource=? AND c.request_id=? AND i.state='running'"""),
                            (self.scope, resource.encode(), claim.encode()))
                ticket = cur.fetchone()
                owned = bool(epoch and ticket and ticket[0] == epoch[0])
                ready = owned and not self._latched and epoch[2] == 1 and self._matches(epoch[0], epoch[1])
        except Exception as exc:
            _log.warning("선점 재확인 실패: %s", type(exc).__name__)
            raise CloudUnavailable("선점 상태를 확인하지 못했다") from None
        if not owned:
            # 다른 세대의 점유나 이미 결과 불명인 기록은 확정 거부로 풀지 않는다.
            raise CloudUnavailable("현재 실행의 점유를 확인하지 못했다")
        if not ready:
            raise NotPermitted("복구 중이거나 원장 세대가 맞지 않아 실행하지 않는다")

    def _enter(self, claim, resource):
        with self._transaction() as cur:
            epoch = self._epoch(cur)
            if not epoch or epoch[2] != 1 or not self._matches(epoch[0], epoch[1]):
                return None
            cur.execute(self._sql("INSERT INTO guard_inflight VALUES(?,?,?,'running')"),
                        (self.scope, claim.encode(), resource.encode()))
            return epoch[0]

    def _best_effort(self, *statements):
        try:
            with self._transaction() as cur:
                for statement, args in statements:
                    cur.execute(self._sql(statement), args)
            return True
        except Exception as exc:                                    # noqa: BLE001 — 남는 행은 실행을 더 막는 쪽이다
            _log.warning("선점 기록 갱신 실패: %s", type(exc).__name__)
            return False

    def _leave(self, claim):
        return self._best_effort(("DELETE FROM guard_inflight WHERE scope=? AND claim_id=?", (self.scope, claim.encode())))

    def finished(self, claim):
        """호출이 끝났다. 점유는 영구히 남는다."""
        self._leave(claim)

    def refused(self, claim):
        """공급자가 확정 거부해 아무 일도 없었다 — 다시 시도할 수 있게 점유를 푼다."""
        args = (self.scope, claim.encode())
        self._best_effort(("DELETE FROM guard_claim WHERE scope=? AND request_id=?", args),
                          ("DELETE FROM guard_request WHERE scope=? AND request_id=?", args),
                          ("DELETE FROM guard_inflight WHERE scope=? AND claim_id=?", args))

    def unknown(self, claim):
        """결과를 모른다. 점유와 처리 중 행을 남긴다(운영자가 종료를 확인해야 전환할 수 있다)."""
        self._best_effort(("UPDATE guard_inflight SET state='unknown' WHERE scope=? AND claim_id=?", (self.scope, claim.encode())))

    def confirm_stopped(self, claim):
        """운영자가 그 실행의 종료를 확인했다. 자원 점유는 풀지 않는다."""
        with self._transaction() as cur:
            cur.execute(self._sql("DELETE FROM guard_inflight WHERE scope=? AND claim_id=?"), (self.scope, claim.encode()))
            return cur.rowcount == 1

    def cutover(self, generation, events, *, verified_tail, identities_restored, notifications_restored,
                namespaces=()):
        """동결했고 처리 중인 호출이 없을 때만 `restore`한다.

        외부 원장에서 시작·불명·완료인 자원은 **아직 닫혀 있을 때** 점유해 둔다 — 열린 뒤에 넣으면 그 사이 실행이 끼어든다."""
        events, namespaces = list(events), tuple(namespaces)
        if not all(_NAMESPACE.fullmatch(name) for name in namespaces):
            return "rejected"
        if type(generation) is not int or type(verified_tail) is not int:
            return "rejected"
        check = RecoveryBarrier()
        try:
            check.freeze(generation)
        except ValueError:
            return "rejected"
        if not check.reconcile(generation, events, verified_tail=verified_tail, identities_restored=identities_restored,
                               notifications_restored=notifications_restored):
            return "rejected"
        if not all(_in_namespace(resource, namespaces) for event in events for resource in event.resource_ids):
            return "rejected"                                        # 접두어 없는 자원 ID는 선점과 맞지 않아 막지 못한다
        resources = _ledger_resources(events)
        with self._transaction() as cur:
            epoch = self._epoch(cur)
            if epoch is not None and epoch[2] != 0:
                return "not_frozen"
            if epoch is not None and epoch[0] >= generation:
                return "rejected"
            cur.execute(self._sql("SELECT COUNT(*) FROM guard_inflight WHERE scope=?"), (self.scope,))
            if cur.fetchone()[0]:
                return "inflight"
            if not self._matches(generation, verified_tail):
                return "rejected"
            for resource in resources:
                key = resource.encode()
                cur.execute(self._sql("SELECT 1 FROM guard_claim WHERE scope=? AND resource=?"), (self.scope, key))
                if cur.fetchone():
                    continue
                request = f"ledger:{uuid.uuid4().hex}".encode()
                cur.execute(self._sql("INSERT INTO guard_request VALUES(?,?,?)"), (self.scope, request, generation))
                cur.execute(self._sql("INSERT INTO guard_claim VALUES(?,?,?)"), (self.scope, key, request))
        if self.restore(generation, events, verified_tail=verified_tail, identities_restored=identities_restored,
                        notifications_restored=notifications_restored) is None:
            return "rejected"
        return "ready"


class ClaimingCloud(ClaimingDeletePort):
    """`delete`만 가로채고 나머지는 안쪽 클라우드 그대로다."""

    def __init__(self, inner, claims, namespace):
        self._inner, self._claims, self._namespace = inner, claims, namespace

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def delete(self, resource_id, *args, recheck=None, **kwargs):
        with deletion_claim(self._claims, self._namespace, resource_id) as claim:
            key = resource_key(self._namespace, resource_id)
            # 선점 응답을 기다리는 동안 동결됐거나 세대가 달라졌으면 위임하지 않는다(재확인 함수가 없는 호출도 같다).
            self._claims.ensure_current(claim, key)
            if recheck is not None:

                def after_wait(final=False):
                    # 순서: 확정 표·대상·백업 재조회(시간이 걸린다) → 점유·세대·동결 대조(DB 대기) → 시계만 읽는 승인 만료 확인.
                    # 재조회나 DB 대기 사이에 동결·만료가 일어나도 공급자 호출 전에 걸린다. 안쪽 어댑터가 재조회 뒤에 자기 확인을
                    # 더 했으면 final로 다시 부르므로, 그때도 점유·동결부터 본다.
                    if not final:
                        recheck(final=False)
                    self._claims.ensure_current(claim, key)
                    recheck(final=True)

                if isinstance(self._inner, ClaimingDeletePort):
                    kwargs["recheck"] = after_wait                     # 안쪽 선점도 자기 대조 뒤에 final 검사로 끝낸다
                else:
                    after_wait()
            self._inner.delete(resource_id, *args, **kwargs)


@contextmanager
def deletion_claim(claims, namespace, resource_id):
    """삭제 위임과 시험 볼륨 정리 양쪽에서 같은 점유·결과 처리를 쓴다."""
    if claims is None:
        yield
        return
    claim = claims.acquire(resource_key(namespace, resource_id))
    try:
        yield claim
    except _NOTHING_HAPPENED:
        claims.refused(claim)
        raise
    except BaseException:
        claims.unknown(claim)
        raise
    claims.finished(claim)


def entry_claims():
    """명령줄·MCP에서 설정 오류를 단일 프로세스 모드로 해석하지 않는다."""
    if any(k in os.environ for k in (ENV_DB, ENV_SCOPE, ENV_HEAD, ENV_TIMEOUT)):
        if not all(os.environ.get(k, "").strip() for k in (ENV_DB, ENV_SCOPE, ENV_HEAD)):
            raise ClaimConfigError("공용 선점 DB·범위·원장 머리를 함께 설정한다")
    return open_checked()


def guard_entry(cloud, claims, namespace):
    if claims is None:
        return cloud
    if not isinstance(namespace, str) or not re.fullmatch(r"engine/[^/\s]+|aws/[a-z]{2}(?:-[a-z]+)+-[0-9]", namespace):
        raise ClaimConfigError("공용 선점 대상의 계획 또는 리전이 필요하다")
    return ClaimingCloud(cloud, claims, namespace)


def head_reader(path):
    """DB 밖의 원장 머리. 읽지 못하거나 모양이 다르면 None(선점 거부)."""
    def read():
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            head = (data["generation"], data["tail"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return head if all(type(n) is int for n in head) else None
    return read


def connector(url, timeout):
    """`mysql://사용자:암호@호스트:포트/DB?ssl_ca=/경로 (같은 컴퓨터의 DB만 ?ssl=disabled)` 또는 `sqlite:////절대/경로`. 오류 문구에 주소를 싣지 않는다."""
    parts = urlsplit(url)
    if parts.scheme == "sqlite" and parts.path.startswith("/") and not parts.netloc:
        path = unquote(parts.path[1:]) if parts.path.startswith("//") else unquote(parts.path)
        return (lambda: sqlite3.connect(path, timeout=timeout, isolation_level=None)), "sqlite"
    if parts.scheme == "mysql" and parts.hostname and parts.username and len(parts.path) > 1:
        try:
            import pymysql
        except ImportError:
            raise ClaimConfigError("MySQL 선점에는 PyMySQL이 필요하다") from None
        options = dict(host=parts.hostname, port=parts.port or 3306, user=unquote(parts.username),
                       password=unquote(parts.password or ""), database=parts.path[1:], autocommit=False,
                       connect_timeout=timeout, read_timeout=timeout, write_timeout=timeout)
        query = parse_qsl(parts.query, keep_blank_values=True)
        if query == [("ssl", "disabled")] and parts.hostname in _LOOPBACK:
            options["ssl_disabled"] = True
        elif len(query) == 1 and query[0][0] == "ssl_ca" and os.path.isfile(query[0][1]):
            options.update(ssl_ca=query[0][1], ssl_verify_cert=True, ssl_verify_identity=True)
        else:                                                       # 지정하지 않으면 거부 — 평문으로 조용히 붙지 않는다
            raise ClaimConfigError(f"{ENV_DB}에는 ssl_ca=<파일>을 붙인다(ssl=disabled는 같은 컴퓨터의 DB에만)")
        return (lambda: pymysql.connect(**options)), "mysql"
    raise ClaimConfigError(f"{ENV_DB}는 mysql:// 또는 sqlite:/// 주소여야 한다")


def from_env(env=None):
    """설정이 하나도 없으면 None. 일부만 있거나 저장소를 읽지 못하면 시작을 거부한다."""
    env = os.environ if env is None else env
    values = [env.get(name, "").strip() for name in (ENV_DB, ENV_SCOPE, ENV_HEAD)]
    if not any(values):
        return None
    if not all(values):
        raise ClaimConfigError(f"{ENV_DB}·{ENV_SCOPE}·{ENV_HEAD}는 함께 설정한다")
    url, scope, head_file = values
    try:
        timeout = int(env.get(ENV_TIMEOUT, "5"))
    except ValueError:
        timeout = 0
    if not 1 <= timeout <= 60:
        raise ClaimConfigError(f"{ENV_TIMEOUT}는 1~60 사이의 정수(초)다")
    connect, dialect = connector(url, timeout)
    claims = SharedClaims(connect, scope, dialect=dialect, verified_head=head_reader(head_file))
    return claims


def open_checked(env=None):
    """서버 시작용: 표를 읽을 수 있는지 확인한다(없거나 접속 실패면 시작하지 않는다)."""
    claims = from_env(env)
    if claims is not None:
        try:
            claims.check_schema()
        except Exception as exc:
            raise ClaimConfigError(f"선점 저장소를 읽지 못했다({type(exc).__name__}) — 표(README의 공용 선점 절)와 접속 설정을 확인한다") from None
    return claims


def _records(path):
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Record(r["sequence"], r["request_id"], r["state"], tuple(r.get("resource_ids", ()))) for r in rows]


def main(argv=None, env=None):
    parser = argparse.ArgumentParser(prog="python -m server_guard.shared_claims")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-test-schema", help="빈 시험 DB에 표를 만든다(SQLite·같은 컴퓨터의 MySQL만)")
    sub.add_parser("status")
    freeze = sub.add_parser("freeze", help="복구 전환 전에 새 선점을 닫는다")
    freeze.add_argument("--generation", type=int, required=True)
    freeze.add_argument("--tail", type=int, required=True)
    restore = sub.add_parser("restore", help="동결·처리 중 0건에서 새 세대로 연다")
    restore.add_argument("--generation", type=int, required=True)
    restore.add_argument("--events", required=True, help="검증한 외부 원장(JSON 배열)")
    restore.add_argument("--namespace", action="append", default=[], help="원장 자원 키의 접두어: engine 또는 aws/<리전>")
    restore.add_argument("--identities-restored", action="store_true")
    restore.add_argument("--notifications-restored", action="store_true")
    stop = sub.add_parser("confirm-stopped", help="종료를 확인한 처리 중 행을 지운다(점유는 유지)")
    stop.add_argument("--claim", required=True)
    args = parser.parse_args(argv)
    try:
        claims = from_env(env)
        if claims is None:
            raise ClaimConfigError(f"{ENV_DB}·{ENV_SCOPE}·{ENV_HEAD}를 설정한다")
        if args.command == "init-test-schema":
            url = urlsplit((os.environ if env is None else env).get(ENV_DB, "").strip())
            if url.scheme != "sqlite" and url.hostname not in _LOOPBACK:
                raise ClaimConfigError("다른 컴퓨터의 DB에는 표를 만들지 않는다 — 운영 표는 D-131 담당의 이전 절차로 만든다")
            claims.initialize_schema()
            result, ok = "initialized", True
        elif args.command == "status":
            result, ok = claims.status(), True
        elif args.command == "freeze":
            ok = claims.freeze_for_cutover(args.generation, args.tail)
            result = "frozen" if ok else "rejected"
        elif args.command == "restore":
            events = _records(args.events)
            result = claims.cutover(args.generation, events, verified_tail=len(events),
                                    identities_restored=args.identities_restored,
                                    notifications_restored=args.notifications_restored, namespaces=args.namespace)
            ok = result == "ready"
        else:
            ok = claims.confirm_stopped(args.claim)
            result = "removed" if ok else "not_found"
    except ClaimConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:                                        # noqa: BLE001 — 접속 정보가 섞인 예외 문구를 내지 않는다
        print(f"실패: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
