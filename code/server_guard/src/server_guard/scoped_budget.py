"""기존 자연어 원장의 범위별 예약과 전송 경계. 서버가 검증한 불투명 키만 사용한다."""
from contextlib import closing
import sqlite3

from .natural_language_budget import BudgetDenied


class ScopedBudget:
    def __init__(self, path, stores, limits):
        self.path, self.stores, self.limits = path, stores, limits
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS budget_jobs (job TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS budget_slots (scope TEXT, job TEXT, PRIMARY KEY(scope,job));
            """)

    def _claim(self, job, scopes):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for scope in scopes:
                limit = self.limits.get(scope)
                if type(limit) is not int or limit <= 0 or scope not in self.stores:
                    return False
                count, = db.execute("SELECT count(*) FROM budget_slots WHERE scope=?", (scope,)).fetchone()
                if count >= limit:
                    return False
            if not db.execute("INSERT OR IGNORE INTO budget_jobs VALUES (?, 'reserved')", (job,)).rowcount:
                return False
            db.executemany("INSERT INTO budget_slots VALUES (?,?)", [(scope, job) for scope in scopes])
        return True

    def submit(self, job, user, org, *, model, send):
        """같은 논리 작업을 재전송하지 않는다. 응답 불명·정산 실패는 대조 때까지 점유한다."""
        if not all(type(s) is str and s.strip() for s in (job, user, org, model)):
            return False
        scopes = ("total", "org-" + org, "user-" + user)
        try:
            if not self._claim(job, scopes):
                return False
        except sqlite3.Error:
            return False

        state = "denied"
        try:
            reservations = [(self.stores[s], self.stores[s].reserve(request_id=job, model=model)) for s in scopes]
            if any(r.policy != reservations[0][1].policy or r.utc_day != reservations[0][1].utc_day
                   for _, r in reservations):
                return False
            for ledger, reservation in reservations:
                ledger.confirm_dispatch(reservation)
            for ledger, reservation in reservations:
                ledger.check_dispatch(reservation)
            state = "unknown"
            inputs, outputs = send()
            for ledger, reservation in reservations:
                ledger.record_usage(reservation, input_tokens=inputs, output_tokens=outputs,
                                    calculated_cost_usd=reservation.policy.cost_usd(inputs, outputs))
            state = "recorded"
            return True
        except BudgetDenied:
            return False
        finally:
            # 중간 원장의 예약을 환급하지 않는다. 연결이 끊긴 작업의 재개는 대조가 필요하다.
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE budget_jobs SET state=? WHERE job=?", (state, job))
                if state != "unknown":
                    db.execute("DELETE FROM budget_slots WHERE job=?", (job,))
