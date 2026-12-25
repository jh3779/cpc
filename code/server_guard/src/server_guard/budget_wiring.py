"""자연어 호출에 `ScopedBudget`(전체·기관·사용자 범위)을 연결한다. `SERVER_GUARD_SCOPED_BUDGET_DIR`가 있을 때만.

`natural_language_*`(담당자 파일)는 고치지 않는다: 서비스가 쓰는 클라이언트와 서비스 객체를 감싼다.
- 호출 전 세 범위에 예약하고, 응답 사용량을 영수증으로 남긴 뒤 세 원장에 정산한다.
- 서비스가 자기 원장에 예약하기 **전에** 범위의 칸을 잡는다. 범위 한도로 거절한 요청은 공용 원장을 쓰지 않는다.
- 요청의 `Idempotency-Key`가 같으면 다시 보내지 않는다(응답을 잃은 뒤의 재전송 포함).
- 생성 요청이 나가지 않은 것이 확실하면(계량 실패·상한 초과 등) 칸을 푼다. 식별값과 예약액은 남는다.
- 생성 요청을 보낸 뒤 응답을 모르면 처리 중 칸을 잡은 채 둔다. 시작할 때 영수증이 있는 작업만 다시 정산한다.
- 영수증 쓰기만 실패한 작업은, 전송 전에 남긴 연결로 서비스 원장의 검증 사용량을 찾아 시작할 때 영수증을 되살린다.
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
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .natural_language import unclear_interpretation
from .natural_language_budget import BudgetDenied, NaturalLanguageBudget, _locked_ledger, _read_ledger
from .natural_language_client import NaturalLanguageHTTPClient
from .scoped_budget import ScopedBudget

ENV_DIR = "SERVER_GUARD_SCOPED_BUDGET_DIR"
JOB_KEY = re.compile(r"[A-Za-z0-9_-]{8,64}")
_ORG = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_DUPLICATE_MESSAGE = "이미 사용한 요청 식별값이에요. 다시 보내지 않았고, 아래 버튼으로 바로 시작할 수 있어요."
_BUSY_MESSAGE = "지금은 처리 중인 요청이 많아요. 잠시 뒤 다시 보내거나 아래 버튼으로 바로 시작할 수 있어요."
_context = ContextVar("cpc_budget_request", default=None)
_log = logging.getLogger(__name__)


class BudgetWiringError(Exception):
    pass


@dataclass
class _Request:
    user: str
    org: str
    job: str
    reached: bool = False       # 모델 클라이언트까지 왔다
    dispatched: bool = False    # 생성 요청이 나갔을 수 있다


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


def _service_reader(path):
    """서비스 원장(파일)의 한 항목을 읽는 함수. 경로를 모르면 None(되살리지 않는다).

    서비스 원장이 쓰는 잠금·검증 읽기를 그대로 거친다: 그 원장이 손상으로 보는 파일(같은 요청 ID 중복, 형식 오류)은
    여기서도 예외가 되어 영수증을 되살리지 않는다. 담당자 파일은 고치지 않고 읽기 함수만 빌린다.
    """
    if path is None:
        return None

    def read_service(day, request_id):
        ledger_path = Path(path).resolve()                             # 서비스 원장이 잠그는 경로와 같게 푼다
        with _locked_ledger(ledger_path) as (_, initialized, _blocked):
            return _read_ledger(ledger_path, initialized=initialized)[day][request_id]
    return read_service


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
                "WHERE b.state IN ('reserved','unknown') OR (b.state='released' AND r.job IS NOT NULL)")]

    def reconcile_pending(self, read_service=None):
        """영수증이 있는 작업만 정산한다. 다시 보내지 않는다.

        read_service가 있으면 먼저, 영수증 쓰기만 실패한 작업의 영수증을 서비스 원장의 검증 사용량으로 되살린다.
        """
        if read_service is not None:
            for job in self.budget.unreceipted():
                self.budget.recover_receipt(job, read_service)
        return [row["job"] for row in self.jobs() if row["receipt"] and self.budget.reconcile(row["job"])]

    def release(self, job):
        """공급자에서 확인한 운영자가 처리 중 칸만 비운다. 범위 원장의 예약액은 그대로 남고, 같은 작업은 다시 보내지 않는다.

        결과는 released·receipt·not_found. 검증된 사용량이 있는 작업(receipt)은 비우지 않는다 — 다음 시작 때 정산한다.
        """
        return self.budget.release(job)


def _mark_dispatched():
    request = _context.get()
    if request is not None:
        request.dispatched = True


class _Recording:
    """서비스 원장은 그대로 쓰면서, 생성 전송 시점과 기록한 사용량(영수증 값)을 받아 둔다."""

    def __init__(self, inner, *, local_count):
        self._inner, self._local_count, self.usage = inner, local_count, threading.local()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    # 클라이언트는 생성 직전에 하나를 부른다: 자체 계량기가 있으면 confirm_dispatch, 없으면 check_dispatch
    # (이때의 confirm_dispatch는 계량 요청 앞이라 생성 전송이 아니다).
    def confirm_dispatch(self, reservation):
        self._inner.confirm_dispatch(reservation)
        if self._local_count:
            _mark_dispatched()

    def check_dispatch(self, reservation):
        self._inner.check_dispatch(reservation)
        _mark_dispatched()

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
        request.reached = True
        answer, failure, sent = [], [], []

        def send():
            sent.append(True)
            self.recording.usage.value = None
            try:
                answer.append(self.inner(user_input, api_key=api_key, model=model, reservation=reservation))
            except Exception as exc:                                   # 서비스가 지금의 안내문을 고르도록 그대로 올린다
                failure.append(exc)
            used = self.recording.usage.value
            if used and used[0] == reservation.request_id:
                return used[1:]                                        # 검증된 사용량은 서비스 원장 기록이 실패해도 남긴다
            if failure:
                raise failure[0]
            return None, None

        # 범위 원장의 작업 ID는 논리 작업(job)이다.
        # 서비스 원장의 요청 ID를 전송 전에 남긴다: 영수증 쓰기만 실패해도 다음 시작 때 그 원장의 사용량으로 정산한다.
        settled = self.scoped.budget.submit(request.job, request.user, request.org, model=model, send=send, claimed=True,
                                            link=(reservation.request_id, reservation.utc_day.isoformat()))
        if not sent:
            raise BudgetDenied("daily_limit")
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
        if job_key is not None and not JOB_KEY.fullmatch(job_key):
            return unclear_interpretation("요청 식별값의 형식이 올바르지 않아요.")
        request = _Request(user, org, f"{user}:{job_key or uuid4().hex}")
        # 서비스 원장에 예약하기 전에 범위의 칸과 식별값을 잡는다.
        if not self.scoped.budget.claim(request.job, user, org):
            return unclear_interpretation(_DUPLICATE_MESSAGE if job_key and self.scoped.seen(request.job) else _BUSY_MESSAGE)
        token = _context.set(request)
        try:
            return self.inner.interpret(text, github_id=github_id, aws_start=aws_start)
        finally:
            _context.reset(token)
            if not request.dispatched:
                self.scoped.budget.abandon(request.job, forget=not request.reached)


def client_for(budget, token_counter, *, models, env=None):
    """(범위 예산, 감싼 클라이언트). 호출자는 `SERVER_GUARD_SCOPED_BUDGET_DIR`가 있을 때만 부른다."""
    env = os.environ if env is None else env
    scoped = Scoped(env.get(ENV_DIR, "").strip(), models)
    recovered = scoped.reconcile_pending(_service_reader(getattr(budget, "_path", None)))   # 서비스 원장은 담당자 파일이라 경로만 읽는다
    if recovered:
        _log.info("시작 때 정산 %d건", len(recovered))
    recording = _Recording(budget, local_count=token_counter is not None)
    inner = NaturalLanguageHTTPClient(recording, token_counter)
    return scoped, ScopedClient(scoped, recording, inner)


def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.budget_wiring")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="정산하지 못한 작업(칸을 비운 뒤 사용량이 확인된 작업 포함)")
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
        outcome = scoped.release(args.job)
    except (BudgetWiringError, sqlite3.Error) as exc:
        print(f"실패: {type(exc).__name__}", file=sys.stderr)
        return 1
    if outcome == "receipt":
        print("확인된 사용량이 있는 작업이라 비우지 않았다. 원장 쓰기 문제를 고치고 서버를 다시 시작하면 정산한다", file=sys.stderr)
    print({"released": "ok", "receipt": "needs_settlement"}.get(outcome, "not_found"))
    return 0 if outcome == "released" else 1


if __name__ == "__main__":
    raise SystemExit(main())
