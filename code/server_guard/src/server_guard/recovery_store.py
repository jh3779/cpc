"""복구 장벽의 영속 선점. 호출자는 검증한 외부 원장과 전용 연결 팩토리를 제공한다."""
from contextlib import closing, contextmanager

from .recovery_barrier import RecoveryBarrier


def _key(value):
    if type(value) is not str or not value.strip() or len(value.encode()) > 255:
        raise ValueError("invalid claim key")
    return value.encode()


class RecoveryStore:
    """scope는 공급자·계정·리전을 포함한 서버 발급 키다. 자원 키는 종류까지 포함한다."""

    def __init__(self, connect, scope, *, dialect, verified_head):
        if dialect not in ("mysql", "sqlite"):
            raise ValueError("unsupported database")
        self.connect, self.scope = connect, _key(scope)
        self.mysql = dialect == "mysql"
        self.verified_head = verified_head

    def _sql(self, statement):
        return statement.replace("?", "%s") if self.mysql else statement

    @contextmanager
    def _transaction(self):
        with closing(self.connect()) as db, closing(db.cursor()) as cur:
            cur.execute("START TRANSACTION" if self.mysql else "BEGIN IMMEDIATE")
            try:
                yield cur
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def initialize_test_schema(self):
        """기본 표 3개. 실행 중 표는 아래 시험 초기화 또는 공용 선점 계층이 만든다."""
        tables = (
            "guard_epoch(scope VARBINARY(255) PRIMARY KEY, generation BIGINT NOT NULL, tail BIGINT NOT NULL, ready INT NOT NULL)",
            "guard_request(scope VARBINARY(255), request_id VARBINARY(255), generation BIGINT NOT NULL, PRIMARY KEY(scope, request_id))",
            "guard_claim(scope VARBINARY(255), resource VARBINARY(255), request_id VARBINARY(255) NOT NULL, PRIMARY KEY(scope, resource))",
        )
        with self._transaction() as cur:
            for table in tables:
                cur.execute("CREATE TABLE " + table + (" ENGINE=InnoDB" if self.mysql else ""))

    def initialize_execution_test_schema(self):
        """빈 시험 DB 전용. 공용 선점 계층과 같은 실행 중 표를 사용한다."""
        self.initialize_test_schema()
        with self._transaction() as cur:
            cur.execute("CREATE TABLE guard_inflight(scope VARBINARY(255), claim_id VARBINARY(255), "
                        "resource VARBINARY(255) NOT NULL, state VARCHAR(16) NOT NULL, PRIMARY KEY(scope, claim_id))"
                        + (" ENGINE=InnoDB" if self.mysql else ""))

    def _epoch(self, cur):
        cur.execute(self._sql("SELECT generation, tail, ready FROM guard_epoch WHERE scope=?" +
                              (" FOR UPDATE" if self.mysql else "")), (self.scope,))
        return cur.fetchone()

    def _matches(self, generation, tail):
        head = self.verified_head()
        return (type(head) is tuple and len(head) == 2 and all(type(n) is int for n in head)
                and head == (generation, tail))

    def _drained(self, cur):
        cur.execute(self._sql("SELECT 1 FROM guard_inflight WHERE scope=? LIMIT 1"), (self.scope,))
        return cur.fetchone() is None

    def freeze_for_cutover(self, generation, tail):
        """신규 진입을 닫는다. 기존 실행의 종료를 대조하고 can_publish가 참일 때만 발행한다."""
        if type(generation) is not int or type(tail) is not int:
            return False
        with self._transaction() as cur:
            row = self._epoch(cur)
            if not row or row[:2] != (generation, tail) or row[2] not in (1, -1) or not self._matches(generation, tail):
                return False
            cur.execute(self._sql("UPDATE guard_epoch SET ready=0 WHERE scope=?"), (self.scope,))
        return True

    def can_publish(self, generation, tail):
        """동결 커밋과 이전 세대의 처리 종료를 확인한다. DB 오류 시 발행하지 않는다."""
        if type(generation) is not int or type(tail) is not int:
            return False
        with self._transaction() as cur:
            return (self._epoch(cur) == (generation, tail, 0) and self._drained(cur)
                    and self._matches(generation, tail))

    def restore(self, generation, events, *, verified_tail, identities_restored, notifications_restored):
        """최초 설치 외에는 명시적 동결(0)이 필요하다. 복원 중(-1)은 동결 완료가 아니다."""
        gate = RecoveryBarrier()
        gate.freeze(generation)
        if type(verified_tail) is not int or verified_tail < 0 or not self._matches(generation, verified_tail):
            return None
        with self._transaction() as cur:
            epoch = self._epoch(cur)
            if not self._drained(cur):
                return None
            if epoch is None:
                cur.execute(self._sql("INSERT INTO guard_epoch VALUES(?,?,?,-1)"), (self.scope, generation, verified_tail))
            elif epoch[2] != 0 or epoch[0] >= generation:
                return None
            else:
                cur.execute(self._sql("UPDATE guard_epoch SET generation=?,tail=?,ready=-1 WHERE scope=?"),
                            (generation, verified_tail, self.scope))
        if not gate.reconcile(generation, events, verified_tail=verified_tail,
                              identities_restored=identities_restored, notifications_restored=notifications_restored):
            return None
        with self._transaction() as cur:
            if self._epoch(cur) != (generation, verified_tail, -1) or not self._matches(generation, verified_tail):
                return None
            cur.execute(self._sql("UPDATE guard_epoch SET ready=1 WHERE scope=?"), (self.scope,))
        return gate

    def _lease(self, cur, req):
        cur.execute(self._sql("SELECT resource, state FROM guard_inflight WHERE scope=? AND claim_id=?"),
                    (self.scope, req))
        return cur.fetchone()

    def can_dispatch(self, generation, request, targets):
        """선점 성공과 실행 허가를 분리한다. 실제 위임 직전 같은 세대·요청·전체 묶음을 대조한다."""
        req = _key(request)
        keys = sorted(_key(r) for r in targets)
        if type(generation) is not int or not keys:
            return False
        with self._transaction() as cur:
            row = self._epoch(cur)
            if not row or row[0] != generation or row[2] != 1 or self._lease(cur, req) != (keys[0], "running"):
                return False
            cur.execute(self._sql("SELECT c.resource FROM guard_claim c JOIN guard_request r "
                                  "ON c.scope=r.scope AND c.request_id=r.request_id "
                                  "WHERE c.scope=? AND c.request_id=? AND r.generation=?"),
                        (self.scope, req, generation))
            return sorted(r[0] for r in cur.fetchall()) == keys and self._matches(generation, row[1])

    def confirm_finished(self, generation, request):
        """종료가 확인된 실행만 닫는다. 응답 불명은 유지하고 요청·자원 점유는 풀지 않는다."""
        req = _key(request)
        if type(generation) is not int:
            return False
        with self._transaction() as cur:
            row = self._epoch(cur)
            if not row or row[0] != generation:
                return False
            cur.execute(self._sql("SELECT generation FROM guard_request WHERE scope=? AND request_id=?"),
                        (self.scope, req))
            if cur.fetchone() != (generation,):
                return False
            cur.execute(self._sql("DELETE FROM guard_inflight WHERE scope=? AND claim_id=?"), (self.scope, req))
            return cur.rowcount == 1

    def persist(self, generation, request, targets):
        """RecoveryBarrier.claim 콜백. True는 영속 선점 결과다. 실행 전 세대 대조는 별도다."""
        req = _key(request)
        keys = sorted(_key(r) for r in targets)
        if type(generation) is not int or generation < 1 or not keys or len(set(keys)) != len(keys):
            return False
        with self._transaction() as cur:
            row = self._epoch(cur)
            if not row or row[0] != generation or row[2] != 1 or not self._matches(generation, row[1]):
                return False
            cur.execute(self._sql("SELECT 1 FROM guard_request WHERE scope=? AND request_id=?"), (self.scope, req))
            if cur.fetchone():
                return False
            for key in keys:
                cur.execute(self._sql("SELECT 1 FROM guard_claim WHERE scope=? AND resource=?"), (self.scope, key))
                if cur.fetchone():
                    return False
            # 공용 선점 계층은 진입 시 한 자원에 대한 실행 중 행을 먼저 기록한다.
            lease = self._lease(cur, req)
            if lease is None:
                cur.execute(self._sql("INSERT INTO guard_inflight VALUES(?,?,?,'running')"),
                            (self.scope, req, keys[0]))
            elif len(keys) != 1 or lease != (keys[0], "running"):
                return False
            cur.execute(self._sql("INSERT INTO guard_request VALUES(?,?,?)"), (self.scope, req, generation))
            cur.executemany(self._sql("INSERT INTO guard_claim VALUES(?,?,?)"),
                            [(self.scope, key, req) for key in keys])
            if not self._matches(generation, row[1]):
                raise RuntimeError("recovery head changed")
        # 응답을 받기 전에 원장이 전환되면 점유는 유지하되 실행 허가는 돌려주지 않는다.
        with self._transaction() as cur:
            if self._epoch(cur) != row or not self._matches(generation, row[1]):
                raise RuntimeError("claim requires reconciliation")
        return True
