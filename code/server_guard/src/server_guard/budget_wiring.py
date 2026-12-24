"""자연어 호출에 `ScopedBudget`(전체·기관·사용자 범위)을 연결한다. `SERVER_GUARD_SCOPED_BUDGET_DIR`가 있을 때만.

`natural_language_*`(담당자 파일)는 고치지 않는다: 서비스가 쓰는 클라이언트와 서비스 객체를 감싼다.
- 호출 전 세 범위에 예약하고, 응답 사용량을 영수증으로 남긴 뒤 세 원장에 정산한다.
- 요청의 `Idempotency-Key`가 같으면 다시 보내지 않는다(응답을 잃은 뒤의 재전송 포함).
- 응답을 모르면 처리 중 칸을 잡은 채 둔다. 시작할 때 영수증이 있는 작업만 다시 정산한다.
- 서비스 원장은 지금 그대로 남는다(범위 원장은 추가 회계다).
기관 배정은 설정 파일의 임시 표다 — 회원 서버(3.1)가 생기면 그 원본으로 바꾼다.
운영 명령: python -m server_guard.budget_wiring {status,release}
"""
import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import threading
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path

from .natural_language import unclear_interpretation
from .natural_language_budget import BudgetDenied, NaturalLanguageBudget
from .natural_language_client import NaturalLanguageHTTPClient
from .scoped_budget import ScopedBudget

ENV_DIR = "SERVER_GUARD_SCOPED_BUDGET_DIR"
JOB_KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")
_ORG = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_DUPLICATE_MESSAGE = "이미 사용한 요청 식별값이에요. 다시 보내지 않았고, 아래 버튼으로 바로 시작할 수 있어요."
_context = ContextVar("cpc_budget_request", default=None)
_log = logging.getLogger(__name__)


class BudgetWiringError(Exception):
    pass


class _Stores:
    """범위마다 원장 파일 하나. 설정에 없는 기관 범위는 없는 것으로 본다."""

    def __init__(self, folder, models, orgs):
        self.folder, self.models, self.orgs = folder, models, orgs
        self._made, self._lock = {}, threading.Lock()

    def path(self, scope):
        return self.folder / f"ledger-{scope}.json"

    def __contains__(self, scope):
        return scope == "total" or (scope.startswith("org-") and scope[4:] in self.orgs) or bool(re.fullmatch(r"user-(?:[0-9]+|local)", scope))

    def __getitem__(self, scope):
        if scope not in self:
            raise KeyError(scope)
        with self._lock:
            return self._made.setdefault(scope, NaturalLanguageBudget(self.path(scope), self.models))


class _Limits:
    def __init__(self, limits):
        self.limits = limits

    def get(self, scope):
        return self.limits.get("total" if scope == "total" else scope.split("-", 1)[0])


def _config(folder):
    try:
        data = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        limits, members = data["limits"], data["members"]
        if set(limits) != {"total", "org", "user"} or not all(type(n) is int and n > 0 for n in limits.values()):
            raise ValueError("limits")
        if not all(isinstance(k, str) and isinstance(v, str) and _ORG.fullmatch(v) for k, v in members.items()):
            raise ValueError("members")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BudgetWiringError(f"범위 예산 설정(config.json)을 읽지 못했다({type(exc).__name__})") from None
    return limits, members


def _reader(stores):
    def read_usage(scope, day, job):
        ledger = json.loads(stores.path(scope).read_text(encoding="utf-8"))
        return (scope, day, job), ledger[day][job]
    return read_usage


class Scoped:
    def __init__(self, folder, models):
        folder = Path(folder)
        limits, self.members = _config(folder)
        self.db = folder / "scoped.db"
        stores = _Stores(folder, models, set(self.members.values()))
        try:
            self.budget = ScopedBudget(str(self.db), stores, _Limits(limits), read_usage=_reader(stores))
        except sqlite3.Error as exc:
            raise BudgetWiringError(f"범위 예산 저장소를 열지 못했다({type(exc).__name__})") from None

    def seen(self, job):
        with closing(sqlite3.connect(self.db, timeout=5)) as db:
            return db.execute("SELECT 1 FROM budget_jobs WHERE job=?", (job,)).fetchone() is not None

    def jobs(self):
        with closing(sqlite3.connect(self.db, timeout=5)) as db:
            return [{"job": j, "state": s, "receipt": bool(r)} for j, s, r in db.execute(
                "SELECT b.job, b.state, r.job IS NOT NULL FROM budget_jobs b LEFT JOIN budget_receipts r USING(job) "
                "WHERE b.state IN ('reserved','unknown')")]

    def reconcile_pending(self):
        """영수증이 있는 작업만 정산한다. 다시 보내지 않는다."""
        return [row["job"] for row in self.jobs() if row["receipt"] and self.budget.reconcile(row["job"])]

    def release(self, job):
        """공급자에서 확인한 운영자가 처리 중 칸만 비운다. 범위 원장의 예약액은 그대로 남고, 같은 작업은 다시 보내지 않는다."""
        with closing(sqlite3.connect(self.db, timeout=5)) as db, db:
            if db.execute("UPDATE budget_jobs SET state='released' WHERE job=? AND state IN ('reserved','unknown')", (job,)).rowcount != 1:
                return False
            db.execute("DELETE FROM budget_slots WHERE job=?", (job,))
        return True


class _Recording:
    """서비스 원장은 그대로 쓰면서, 클라이언트가 기록한 사용량을 영수증 값으로 받아 둔다."""

    def __init__(self, inner):
        self._inner, self.usage = inner, threading.local()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def record_usage(self, reservation, *, input_tokens, output_tokens, calculated_cost_usd):
        self.usage.value = (reservation.request_id, input_tokens, output_tokens)
        self._inner.record_usage(reservation, input_tokens=input_tokens, output_tokens=output_tokens,
                                 calculated_cost_usd=calculated_cost_usd)


class ScopedClient:
    def __init__(self, scoped, recording, inner):
        self.scoped, self.recording, self.inner = scoped, recording, inner

    def __call__(self, user_input, *, api_key, model, reservation):
        request = _context.get()
        if request is None:                                           # 사용자·기관을 모르면 보내지 않는다
            raise BudgetDenied("invalid_config")
        user, org, key = request
        job = f"{user}:{key}" if key else reservation.request_id
        answer, failure, sent = [], [], []

        def send():
            sent.append(True)
            self.recording.usage.value = None
            try:
                answer.append(self.inner(user_input, api_key=api_key, model=model, reservation=reservation))
            except Exception as exc:                                   # 서비스가 지금의 안내문을 고르도록 그대로 올린다
                failure.append(exc)
                raise
            used = self.recording.usage.value
            return used[1:] if used and used[0] == reservation.request_id else (None, None)

        # 범위 원장의 작업 ID는 논리 작업(job)이다.
        settled = self.scoped.budget.submit(job, user, org, model=model, send=send)
        if not sent:
            raise BudgetDenied("duplicate" if self.scoped.seen(job) else "daily_limit")
        if failure:
            raise failure[0]
        if not settled:
            _log.warning("범위 예산 정산 보류")
        return answer[0]


class ScopedService:
    accepts_job_key = True

    def __init__(self, scoped, inner):
        self.scoped, self.inner = scoped, inner

    def interpret(self, text, *, github_id=None, aws_start=False, job_key=None):
        user = str(github_id) if github_id is not None else "local"
        org = self.scoped.members.get(user)
        if org is None:
            return unclear_interpretation("지금은 말로 시작할 수 없어요. 아래 버튼으로 바로 시작할 수 있어요.")
        if job_key is not None:
            if not JOB_KEY.fullmatch(job_key):
                return unclear_interpretation("요청 식별값의 형식이 올바르지 않아요.")
            if self.scoped.seen(f"{user}:{job_key}"):                  # 서비스 원장에 새 예약을 만들기 전에 거른다
                return unclear_interpretation(_DUPLICATE_MESSAGE)
        token = _context.set((user, org, job_key))
        try:
            return self.inner.interpret(text, github_id=github_id, aws_start=aws_start)
        finally:
            _context.reset(token)


def client_for(budget, token_counter, *, models, env=None):
    """(범위 예산, 감싼 클라이언트). 호출자는 `SERVER_GUARD_SCOPED_BUDGET_DIR`가 있을 때만 부른다."""
    env = os.environ if env is None else env
    scoped = Scoped(env.get(ENV_DIR, "").strip(), models)
    recovered = scoped.reconcile_pending()
    if recovered:
        _log.info("시작 때 정산 %d건", len(recovered))
    recording = _Recording(budget)
    inner = NaturalLanguageHTTPClient(recording, token_counter)
    return scoped, ScopedClient(scoped, recording, inner)


def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.budget_wiring")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="정산하지 못한 작업")
    sub.add_parser("release", help="공급자에서 확인한 작업의 처리 중 칸만 비운다").add_argument("--job", required=True)
    args = parser.parse_args(argv)
    folder = env.get(ENV_DIR, "").strip()
    if not folder:
        print(f"{ENV_DIR}를 설정한다", file=sys.stderr)
        return 2
    try:
        scoped = Scoped(folder, {})
        if args.command == "status":
            print(json.dumps(scoped.jobs(), ensure_ascii=False))
            return 0
        ok = scoped.release(args.job)
    except (BudgetWiringError, sqlite3.Error) as exc:
        print(f"실패: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("ok" if ok else "not_found")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
