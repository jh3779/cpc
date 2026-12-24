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
        """비어 있는 시험 스키마에만 사용한다. 운영 마이그레이션은 별도다."""
        tables = (
            "guard_epoch(scope VARBINARY(255) PRIMARY KEY, generation BIGINT NOT NULL, tail BIGINT NOT NULL, ready INT NOT NULL)",
            "guard_request(scope VARBINARY(255), request_id VARBINARY(255), generation BIGINT NOT NULL, PRIMARY KEY(scope, request_id))",
            "guard_claim(scope VARBINARY(255), resource VARBINARY(255), request_id VARBINARY(255) NOT NULL, PRIMARY KEY(scope, resource))",
        )
        with self._transaction() as cur:
            for table in tables:
                cur.execute("CREATE TABLE " + table + (" ENGINE=InnoDB" if self.mysql else ""))

    def _epoch(self, cur):
        cur.execute(self._sql("SELECT generation, tail, ready FROM guard_epoch WHERE scope=?" +
                              (" FOR UPDATE" if self.mysql else "")), (self.scope,))
        return cur.fetchone()

    def _matches(self, generation, tail):
        head = self.verified_head()
        return (type(head) is tuple and len(head) == 2 and all(type(n) is int for n in head)
                and head == (generation, tail))

    def freeze_for_cutover(self, generation, tail):
        """세대 발행자는 이 메서드의 커밋 성공 뒤에만 새 원장을 확정하고 restore를 호출한다.

        기존 선점과 같은 행 잠금에서 기다린다. 완료된 선점은 유실하지 않고, 동결 실패나
        커밋 응답 유실 시 다음 세대를 발행하지 않는다. 이미 발송된 작업의 대조는 호출자 몫이다.
        """
        if type(generation) is not int or type(tail) is not int:
            return False
        with self._transaction() as cur:
            if self._epoch(cur) != (generation, tail, 1) or not self._matches(generation, tail):
                return False
            cur.execute(self._sql("UPDATE guard_epoch SET ready=0 WHERE scope=?"), (self.scope,))
        return True

    def restore(self, generation, events, *, verified_tail, identities_restored, notifications_restored):
        """동결을 먼저 커밋한다. 대조 실패 시 영속 상태는 닫힌 채로 남는다."""
        gate = RecoveryBarrier()
        gate.freeze(generation)
        if type(verified_tail) is not int or verified_tail < 0 or not self._matches(generation, verified_tail):
            return None
        with self._transaction() as cur:
            epoch = self._epoch(cur)
            if epoch is None:
                cur.execute(self._sql("INSERT INTO guard_epoch VALUES(?,?,?,0)"), (self.scope, generation, verified_tail))
            elif epoch[0] >= generation:
                return None
            else:
                cur.execute(self._sql("UPDATE guard_epoch SET generation=?,tail=?,ready=0 WHERE scope=?"),
                            (generation, verified_tail, self.scope))
        if not gate.reconcile(generation, events, verified_tail=verified_tail,
                              identities_restored=identities_restored, notifications_restored=notifications_restored):
            return None
        with self._transaction() as cur:
            if self._epoch(cur) != (generation, verified_tail, 0) or not self._matches(generation, verified_tail):
                return None
            cur.execute(self._sql("UPDATE guard_epoch SET ready=1 WHERE scope=?"), (self.scope,))
        return gate

    def persist(self, generation, request, targets):
        """RecoveryBarrier.claim 콜백. 커밋 응답을 잃으면 예외를 전파해 호출자 장벽을 닫는다."""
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
