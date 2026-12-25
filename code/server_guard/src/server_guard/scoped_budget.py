"""기존 자연어 원장의 범위별 예약과 전송 경계. 서버가 검증한 불투명 키만 사용한다."""
from contextlib import closing
from datetime import date
from decimal import Decimal
import json
import sqlite3

from .natural_language_budget import BudgetDenied, ModelBudget, Reservation


class ScopedBudget:
    def __init__(self, path, stores, limits, *, read_usage=None):
        # 운영자는 동일한 원장의 검증된 읽기 경로만 주입한다. 미연결 상태에서 중복은 계속 보류한다.
        self.read_usage = read_usage
        self.path, self.stores, self.limits = path, stores, limits
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS budget_jobs (job TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS budget_slots (scope TEXT, job TEXT, PRIMARY KEY(scope,job));
            CREATE TABLE IF NOT EXISTS budget_receipts(
                job TEXT PRIMARY KEY, model TEXT NOT NULL, day TEXT NOT NULL, policy TEXT NOT NULL,
                inputs INTEGER NOT NULL, outputs INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS budget_recorded(scope TEXT, job TEXT, PRIMARY KEY(scope,job));
            CREATE TABLE IF NOT EXISTS budget_released(scope TEXT, job TEXT, PRIMARY KEY(scope,job));
            CREATE TABLE IF NOT EXISTS budget_links(
                job TEXT PRIMARY KEY, service_id TEXT NOT NULL, service_day TEXT NOT NULL,
                model TEXT NOT NULL, day TEXT NOT NULL, policy TEXT NOT NULL);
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

    def claim(self, job, user, org):
        """호출부가 다른 비용을 쓰기 전에 세 범위의 칸을 먼저 잡는다. `submit(..., claimed=True)`나 `abandon`으로 끝낸다."""
        if not all(type(s) is str and s.strip() for s in (job, user, org)):
            return False
        try:
            return self._claim(job, ("total", "org-" + org, "user-" + user))
        except sqlite3.Error:
            return False

    def abandon(self, job, *, forget=False):
        """생성 요청을 보내지 않은 것이 **확실한** 작업의 칸을 푼다. forget이면 식별값도 지워 다시 쓸 수 있다."""
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT state FROM budget_jobs WHERE job=?", (job,)).fetchone()
                if (not row or row[0] not in ("reserved", "unknown", "denied")
                        or db.execute("SELECT 1 FROM budget_receipts WHERE job=?", (job,)).fetchone()):
                    return False
                db.execute("DELETE FROM budget_slots WHERE job=?", (job,))
                db.execute("DELETE FROM budget_links WHERE job=?", (job,))
                db.execute("DELETE FROM budget_jobs WHERE job=?" if forget else
                           "UPDATE budget_jobs SET state='unsent' WHERE job=?", (job,))
            return True
        except sqlite3.Error:
            return False

    def release(self, job):
        """응답을 모르는 작업의 처리 중 칸만 비운다(운영자가 공급자에서 확인한 뒤). 결과: released·receipt·not_found.

        검증된 사용량(영수증)이 있으면 비우지 않는다 — 정산이 남은 작업이다.
        비울 때는 범위 목록을 따로 남겨, 비운 뒤에 도착한 영수증도 `reconcile`이 정산할 수 있게 한다.
        """
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM budget_jobs WHERE job=?", (job,)).fetchone()
            if not row or row[0] not in ("reserved", "unknown", "released"):
                return "not_found"
            if db.execute("SELECT 1 FROM budget_receipts WHERE job=?", (job,)).fetchone():
                return "receipt"                                   # 이미 비운 작업이어도 정산이 남았으면 그렇게 답한다
            if row[0] == "released":
                return "not_found"
            db.execute("INSERT OR IGNORE INTO budget_released SELECT scope, job FROM budget_slots WHERE job=?", (job,))
            db.execute("DELETE FROM budget_slots WHERE job=?", (job,))
            db.execute("UPDATE budget_jobs SET state='released' WHERE job=?", (job,))
        return "released"

    def submit(self, job, user, org, *, model, send, claimed=False, link=None):
        """같은 논리 작업을 재전송하지 않는다. 응답 불명·정산 실패는 대조 때까지 점유한다.

        claimed=True는 `claim`에 성공한 호출부만 쓴다.
        link=(서비스 원장의 요청 ID, 그 UTC 날짜)를 주면 전송 **전에** 저장한다. 응답은 검증됐는데 영수증 쓰기만
        실패한 작업을 `recover_receipt`가 그 연결로 되살린다.
        """
        if not all(type(s) is str and s.strip() for s in (job, user, org, model)):
            return False
        if link is not None and not (type(link) is tuple and len(link) == 2 and all(type(s) is str and s.strip() for s in link)):
            return False
        scopes = ("total", "org-" + org, "user-" + user)
        if not claimed and not self.claim(job, user, org):
            return False

        reservations = []
        try:
            for scope in scopes:
                reservations.append(self.stores[scope].reserve(request_id=job, model=model))
            first = reservations[0]
            if any(r.policy != first.policy or r.utc_day != first.utc_day or r.request_id != job
                   or r.model != model for r in reservations):
                return False
            for scope, reservation in zip(scopes, reservations):
                self.stores[scope].confirm_dispatch(reservation)
            policy = first.policy
            snapshot = json.dumps([policy.max_input_tokens, policy.max_output_tokens,
                                   str(policy.input_usd_per_million), str(policy.output_usd_per_million),
                                   policy.pricing_version])
            # 여기부터 프로세스가 사라지면 전송 여부를 추정하지 않는다.
            with closing(sqlite3.connect(self.path)) as db, db:
                if db.execute("UPDATE budget_jobs SET state='unknown' WHERE job=? AND state='reserved'",
                              (job,)).rowcount != 1:
                    return False
                if link is not None:
                    db.execute("INSERT OR REPLACE INTO budget_links VALUES(?,?,?,?,?,?)",
                               (job, link[0], link[1], model, first.utc_day.isoformat(), snapshot))
            for scope, reservation in zip(scopes, reservations):
                self.stores[scope].check_dispatch(reservation)
            inputs, outputs = send()
            if (type(inputs) is not int or type(outputs) is not int or not 0 < inputs <= policy.max_input_tokens
                    or not 0 <= outputs <= policy.max_output_tokens):
                return False
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT INTO budget_receipts VALUES(?,?,?,?,?,?)",
                           (job, model, first.utc_day.isoformat(), snapshot, inputs, outputs))
            return self.reconcile(job)
        except (BudgetDenied, sqlite3.Error):
            return False
        finally:
            # 일부 예약이라도 발급됐으면 독립 대조 전까지 슬롯을 풀지 않는다.
            if not reservations:
                with closing(sqlite3.connect(self.path)) as db, db:
                    if db.execute("UPDATE budget_jobs SET state='denied' WHERE job=? AND state='reserved'",
                                  (job,)).rowcount:
                        db.execute("DELETE FROM budget_slots WHERE job=?", (job,))

    def _matches_usage(self, scope, reservation, inputs, outputs):
        """읽기 계약은 (범위, UTC 날짜, 작업 ID)에 묶인 영수증과 동일한 세 키를 돌려준다."""
        if self.read_usage is None:
            return False
        key = (scope, reservation.utc_day.isoformat(), reservation.request_id)
        try:
            returned_key, row = self.read_usage(*key)
        except Exception:
            return False
        if type(returned_key) is not tuple or returned_key != key or type(row) is not dict:
            return False
        usage = row.get("usage")
        if (type(usage) is not dict or type(usage.get("input_tokens")) is not int
                or type(usage.get("output_tokens")) is not int or row.get("dispatched") is not True):
            return False
        return row == {
            "cost": str(reservation.maximum_cost_usd), "dispatched": True,
            "usage": {"model": reservation.model, "pricing_version": reservation.policy.pricing_version,
                      "input_tokens": inputs, "output_tokens": outputs,
                      "calculated_cost_usd": str(reservation.policy.cost_usd(inputs, outputs))},
        }

    def unreceipted(self):
        """전송은 했는데 영수증이 없는 작업 가운데, 전송 전에 서비스 원장 연결을 남긴 것."""
        with closing(sqlite3.connect(self.path)) as db:
            return [r[0] for r in db.execute(
                "SELECT l.job FROM budget_links l JOIN budget_jobs b USING(job) LEFT JOIN budget_receipts r USING(job) "
                "WHERE b.state IN ('unknown','released') AND r.job IS NULL ORDER BY l.job")]

    def recover_receipt(self, job, read_service):
        """영수증 쓰기만 실패한 작업의 영수증을 서비스 원장의 검증 사용량으로 되살린다. 다시 보내지 않는다.

        read_service(서비스 날짜, 서비스 요청 ID)는 그 원장 항목을 돌려준다. 항목이 같은 모델·같은 요금 기준의
        검증 사용량과 글자까지 같을 때만 영수증을 만든다. 조금이라도 다르거나 읽지 못하면 아무것도 하지 않는다.
        """
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT service_id,service_day,model,day,policy FROM budget_links JOIN budget_jobs "
                                 "USING(job) WHERE job=? AND state IN ('unknown','released')", (job,)).fetchone()
                if not row or db.execute("SELECT 1 FROM budget_receipts WHERE job=?", (job,)).fetchone():
                    return False
                service_id, service_day, model, day, snapshot = row
                a, b, rate_in, rate_out, version = json.loads(snapshot)
                policy = ModelBudget(a, b, Decimal(rate_in), Decimal(rate_out), version)
                entry = read_service(service_day, service_id)
                usage = entry.get("usage") if type(entry) is dict else None
                inputs = usage.get("input_tokens") if type(usage) is dict else None
                outputs = usage.get("output_tokens") if type(usage) is dict else None
                if (type(inputs) is not int or type(outputs) is not int or not 0 < inputs <= a or not 0 <= outputs <= b
                        or entry != {"cost": str(policy.maximum_cost_usd()), "dispatched": True,
                                     "usage": {"model": model, "pricing_version": version, "input_tokens": inputs,
                                               "output_tokens": outputs,
                                               "calculated_cost_usd": str(policy.cost_usd(inputs, outputs))}}):
                    return False
                db.execute("INSERT INTO budget_receipts VALUES(?,?,?,?,?,?)", (job, model, day, snapshot, inputs, outputs))
            return True
        except Exception:                                          # 읽기 함수의 실패 원인은 가리지 않는다: 되살리지 않을 뿐이다
            return False

    def reconcile(self, job):
        """저장한 사용량으로 누락 범위만 정산한다. 응답 없는 작업은 재전송도 해제도 하지 않는다.

        운영자가 칸을 비운(`released`) 작업도 영수증이 있으면 남겨 둔 범위 목록으로 정산한다.
        """
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT model,day,policy,inputs,outputs FROM budget_receipts "
                                 "JOIN budget_jobs USING(job) WHERE job=? AND state IN ('unknown','released')", (job,)).fetchone()
                if not row:
                    return False
                model, day, snapshot, inputs, outputs = row
                a, b, rate_in, rate_out, version = json.loads(snapshot)
                policy = ModelBudget(a, b, Decimal(rate_in), Decimal(rate_out), version)
                reservation = Reservation(job, date.fromisoformat(day), policy.maximum_cost_usd(), model, policy)
                scopes = [r[0] for r in db.execute("SELECT scope FROM budget_slots WHERE job=?1 UNION "
                                                   "SELECT scope FROM budget_released WHERE job=?1 ORDER BY scope", (job,))]
                if (len(scopes) != 3 or "total" not in scopes or not any(s.startswith("org-") for s in scopes)
                        or not any(s.startswith("user-") for s in scopes) or any(s not in self.stores for s in scopes)):
                    return False
                for scope in scopes:
                    if db.execute("SELECT 1 FROM budget_recorded WHERE scope=? AND job=?", (scope, job)).fetchone():
                        continue
                    try:
                        self.stores[scope].record_usage(reservation, input_tokens=inputs, output_tokens=outputs,
                                                        calculated_cost_usd=policy.cost_usd(inputs, outputs))
                    except BudgetDenied as exc:
                        if exc.reason != "duplicate" or not self._matches_usage(scope, reservation, inputs, outputs):
                            return False
                    except OSError:
                        return False
                    db.execute("INSERT INTO budget_recorded VALUES(?,?)", (scope, job))
                db.execute("UPDATE budget_jobs SET state='recorded' WHERE job=?", (job,))
                db.execute("DELETE FROM budget_slots WHERE job=?", (job,))
                db.execute("DELETE FROM budget_released WHERE job=?", (job,))
                db.execute("DELETE FROM budget_links WHERE job=?", (job,))
            return True
        except (sqlite3.Error, TypeError, ValueError, BudgetDenied, ArithmeticError):
            return False
