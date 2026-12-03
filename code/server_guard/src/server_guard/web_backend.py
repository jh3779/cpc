"""웹 API(`api.py`)의 배포·정리 화면이 **무엇과 대화할지** 고르는 실행 백엔드.

`SERVER_GUARD_WEB_BACKEND`(서버 시작 때 한 번 읽는다):
- `mock`(기본, 설정이 없을 때): 지금까지의 스텁 그대로 — 메모리 상태만 바꾸고 게이트·클라우드를 부르지 않는다(D-069·D-073).
- `engine`: **실제 게이트·지문 대조·정리 파이프라인**을 가상 환경(`FakeCloud`) 위에서 돌린다. 실제 AWS는 부르지 않는다.
- `aws`: 같은 엔진을 **실제 AWS**(`Boto3Cloud`) 위에서 돌린다. 세션은 `aws_session`의 가드를 그대로 쓴다 — 승인 표시·역할 ARN·MFA 시리얼·
  승인 계정·리전이 맞지 않으면 **MFA 코드를 묻기 전에** 서버가 시작되지 않는다. MFA 코드는 서버를 띄운 터미널에서 사람이 입력한다(웹으로 받지 않는다).
  정리는 정리용 역할(`sg-cleanup-test`)로, 배포(생성)는 시작용 역할과 별도 승인 표시(`SERVER_GUARD_ALLOW_START_AWS=1`)가 있을 때만 한다.
- 그 밖의 값은 **서버 시작 때 거부**한다(fail-closed) — 오타로 모드가 바뀌어 화면이 실제 상태와 다른 말을 하지 않게.

불변 조건(시험: `tests/test_web_backend.py`, `tests/test_api.py`)
- 배포 승인은 `/api/design/prepare`가 서버에 남긴 계획에만 묶인다: 보낸 지문이 **한 글자라도 다르면** 게이트·생성을 부르지 않는다(생성 0건).
  만료된 요청·서버가 모르는 계획 ID·요금 확인 없는 승인·연결 전 승인도 같다. 승인은 계획마다 **한 번만** 실행된다.
- 정리 승인은 체크가 있어야 하고, 승인은 **승인할 때 화면에 보인 대상**에만 적용된다(그 뒤 새로 나타난 후보는 보류). 백업·복원 검사가
  끝나기 전에는 승인을 받지 않는다. 대상은 `env=test` 태그가 붙은 자원뿐이다(실제 AWS에서는 권한 정책도 같은 범위로 막는다).
- 정리 결과의 「삭제 확인 완료」는 조회 횟수가 아니라 **클라우드가 그 자원을 더 이상 돌려주지 않을 때만** 쓴다.
- 응답에 실리는 모드 표기(`MODE_LABELS`)는 실제 백엔드의 모드에서만 나온다.
- 키·MFA 코드·계정 번호·역할 ARN은 응답·오류 문장에 싣지 않는다.
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .audit import AuditLog
from .backup import BackupVerifier
from .clock import SimClock
from .deployer import Deployment, make_approval, run_deployment
from .gate import Ledger
from .pipeline import ApprovalRequest, Item, Pipeline, RuleProposer, StepResult
from .port import CloudError, NotFound
from .provision import DESIGN_KINDS, CreateIntentLog, ProvisionPolicy

ENV_WEB_BACKEND = "SERVER_GUARD_WEB_BACKEND"
MODES = ("mock", "engine", "aws")
MODE_LABELS = {
    "mock": "모의 응답 · 실제 AWS 미연결 · 게이트 미실행",
    "engine": "가상 환경 · 실제 게이트 실행 · 실제 AWS 미연결",
    "aws": "실제 AWS · 실제 게이트 실행",
}
WEB_APPROVER = "owner"              # 웹 화면에서 승인한 사람(이 서버는 127.0.0.1 전용이라 소유자 본인으로 본다)
POLICY_VERSION = "web-v1"
SCOPE_TAG = ("env", "test")         # 정리 대상 범위(시험 태그) — 실제 AWS의 정리용 권한 정책과 같은 범위
MAX_REMEMBERED_PLANS = 100          # 서버가 기억하는 준비된 배포 수(오래된 것부터 버린다)
KST = timezone(timedelta(hours=9))


class WebBackendConfigError(ValueError):
    """모드 설정이 틀렸다(알 수 없는 모드 등). 서버를 시작하지 않는다."""


class WebActionError(Exception):
    """화면에 돌려줄 거절. `status`는 HTTP 상태 코드, 메시지는 키·계정 값을 담지 않는다."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


def resolve_mode(env: Mapping[str, str] | None = None) -> str:
    """설정이 없거나 빈 값이면 `mock`. 알 수 없는 값은 거부한다(앞뒤 공백·대소문자도 바로잡지 않는다 — 정확히 일치할 때만)."""
    env = os.environ if env is None else env
    raw = env.get(ENV_WEB_BACKEND, "")
    if raw == "":
        return "mock"
    if raw not in MODES:
        raise WebBackendConfigError(f"{ENV_WEB_BACKEND} 값이 올바르지 않다(가능: {', '.join(MODES)}) — 서버를 시작하지 않는다")
    return raw


class RealClock:
    """실제 시간. advance()는 실제로 잔다(파이프라인의 백업·복원 검사 대기가 이 위에서 돈다)."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def advance(self, delta: timedelta) -> None:
        time.sleep(max(0.0, delta.total_seconds()))


# ---------------------------------------------------------------- 배포
@dataclass
class DeployOutcome:
    verdict: str | None
    held: bool
    status: str
    created: list[str]
    error: str | None


class DeployBackend:
    """준비된 배포(`Deployment`)를 계획 ID로 기억하고, 웹 승인이 오면 **지문을 대조한 뒤** 게이트(`run_deployment`)로 실행한다."""

    def __init__(self, cloud_for: Callable[[str], Any] | None, *, now: Callable[[], datetime] | None = None,
                 expected_role_arn: str | None = None) -> None:
        self._cloud_for = cloud_for                  # None = 이 모드에서는 배포(생성)를 하지 않는다
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._expected_role = expected_role_arn      # aws 모드: 연결 화면에 넣은 ARN이 서버에 설정된 시작용 역할과 같아야 한다
        self._plans: OrderedDict[str, Deployment] = OrderedDict()
        self._state: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.ledger = Ledger()
        self.audit = AuditLog(self._now)
        self.intents = CreateIntentLog()

    @property
    def enabled(self) -> bool:
        return self._cloud_for is not None

    def remember(self, dep: Deployment) -> None:
        with self._lock:
            self._plans[dep.plan.plan_id] = dep
            self._plans.move_to_end(dep.plan.plan_id)
            while len(self._plans) > MAX_REMEMBERED_PLANS:
                old, _ = self._plans.popitem(last=False)
                self._state.pop(old, None)

    def _state_for(self, plan_id: str) -> dict[str, Any]:
        return self._state.setdefault(plan_id, {"connected": False, "approval": "pending"})

    def connect(self, plan_id: str, role_arn: str) -> bool:
        if not self.enabled:
            raise WebActionError(409, "이 서버 설정에서는 배포(생성)를 하지 않아요 — 시작용 역할 승인(SERVER_GUARD_ALLOW_START_AWS)이 없어요.")
        if self._expected_role is not None and not hmac.compare_digest(role_arn.strip(), self._expected_role):
            raise WebActionError(400, "서버에 설정된 시작용 역할과 다른 역할이에요.")
        with self._lock:
            self._state_for(plan_id)["connected"] = True
        return True

    def submit(self, plan_id: str, action: str, digest: str, fee_confirmed: bool) -> DeployOutcome:
        with self._lock:
            state = self._state_for(plan_id)
            if action == "hold":
                if state["approval"] == "executed":
                    raise WebActionError(409, "이미 실행한 계획이에요.")
                state["approval"] = "held"
                return DeployOutcome(None, True, "held", [], None)
            if action == "resume":
                if state["approval"] == "executed":
                    raise WebActionError(409, "이미 실행한 계획이에요.")
                state["approval"] = "pending"
                return DeployOutcome(None, False, "pending", [], None)
            if state["approval"] == "held":
                raise WebActionError(409, "보류 중이에요 — 먼저 검토를 다시 열어 주세요.")
            if state["approval"] in ("executing", "executed"):
                raise WebActionError(409, "이미 승인해 실행한 계획이에요 — 새로 준비해 주세요.")
            if not self.enabled:
                raise WebActionError(409, "이 서버 설정에서는 배포(생성)를 하지 않아요.")
            if not state["connected"]:
                raise WebActionError(400, "AWS 연결이 필요해요.")
            dep = self._plans.get(plan_id)
            if dep is None:
                raise WebActionError(404, "서버가 준비한 계획이 아니에요 — 설계를 다시 준비해 주세요.")
            if not fee_confirmed:
                raise WebActionError(400, "예상 요금 확인이 필요해요.")
            if not isinstance(digest, str) or not hmac.compare_digest(digest.encode("utf-8"), dep.digest.encode("utf-8")):
                raise WebActionError(400, "계획 지문이 서버가 준비한 계획과 달라요 — 아무것도 만들지 않았어요.")
            now = self._now()
            if now >= dep.expires_at:
                raise WebActionError(400, "승인 요청이 만료됐어요 — 설계를 다시 준비해 주세요.")
            state["approval"] = "executing"             # 같은 계획의 두 번째 승인이 동시에 들어와도 한 번만 실행한다
        try:
            cloud = self._cloud_for(plan_id)
        except Exception as exc:                            # 세션 생성 실패(MFA·만료 등) — 아무것도 만들지 않았다. 원문(값이 섞일 수 있음) 대신 종류만
            with self._lock:
                state["approval"] = "pending"
            raise WebActionError(503, f"클라우드 연결을 만들지 못했어요({type(exc).__name__}) — 아무것도 만들지 않았어요.") from None
        approval = make_approval(dep, request_id=f"web-{plan_id}", approver=WEB_APPROVER, policy_version=POLICY_VERSION, now=now)
        try:
            res = run_deployment(dep, cloud=cloud, ledger=self.ledger, audit=self.audit, approval=approval, now=now,
                                 policy_version=POLICY_VERSION, approvers=frozenset({WEB_APPROVER}),
                                 policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), intents=self.intents, clock=self._now)
        finally:
            with self._lock:
                state["approval"] = "executed"          # 실패해도 같은 승인으로 다시 실행하지 않는다(이미 만든 자원이 있을 수 있다)
        verdict = res.decision.verdict.value if res.decision is not None else None
        return DeployOutcome(verdict, False, str(res.status).lower(), list(res.created), res.detail or None)


# ---------------------------------------------------------------- 정리
class _WebChannel:
    """웹 승인 채널: **승인할 때 화면에 보인 대상**(`approved`)이면 승인, 아니면 보류로 **즉시** 답한다(실제 시계에서 무응답 대기로 잠들지 않게)."""

    def __init__(self) -> None:
        self.approved: frozenset[str] = frozenset()
        self.asked: list[ApprovalRequest] = []
        self._rid: dict[str, str] = {}

    def ask(self, req: ApprovalRequest) -> None:
        self.asked.append(req)
        self._rid[req.request_id] = req.resource_id

    def answer(self, request_id: str) -> tuple[str, str] | None:
        rid = self._rid.get(request_id)
        return ("approve", WEB_APPROVER) if rid is not None and rid in self.approved else ("hold", WEB_APPROVER)


class _ScopedProposer:
    """규칙 제안 중 **시험 태그(`env=test`) 자원**만 남긴다. 읽지 못한 자원은 빼고(추측하지 않음), 태그가 다르면 뺀다."""

    def __init__(self, inner: Any | None = None) -> None:
        self.inner = inner or RuleProposer()
        self.idle_for = getattr(self.inner, "idle_for", None)

    def propose(self, cloud: Any, now: datetime, active: set[str]) -> list[Item]:
        out = []
        for it in self.inner.propose(cloud, now, active):
            try:
                r = cloud.get(it.resource_id, it.kind)
            except CloudError:
                continue
            if r.tags.get(SCOPE_TAG[0]) == SCOPE_TAG[1]:
                out.append(it)
        return out


KIND_KO = {"instance": "서버 (EC2)", "volume": "디스크 (EBS)", "log_group": "로그 그룹", "db_instance": "DB (RDS)",
           "role": "역할 (IAM)", "snapshot": "스냅샷", "db_snapshot": "DB 스냅샷", "function": "함수"}
ACTION_KO = {"delete": "삭제(백업·복원 검사 뒤)", "stop": "중지(되돌릴 수 있음)"}
FAILED_OUTCOMES = frozenset({"DENIED", "OWNER_DENIED", "UNKNOWN"})   # 실행하려다 막혔거나 결과를 모르는 것(보류·근거 불일치·무응답은 실패가 아니라 보류)
LABEL_KO = {"keep": "유지", "warn": "경고만", "ask_owner": "사람 확인"}


@dataclass
class CleanupSession:
    plan_id: str
    cloud: Any
    pipeline: Pipeline
    channel: _WebChannel
    items: list[Item] = field(default_factory=list)
    backup: str = "idle"                  # idle | loading | failed | done
    approval: str = "pending"             # pending | held | approved
    running: bool = False
    approved_at: datetime | None = None
    results: dict[str, StepResult] = field(default_factory=dict)
    error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


def display_name(it: Item | StepResult) -> str:
    return f"{KIND_KO.get(it.kind, it.kind)} {it.resource_id}"


class CleanupBackend:
    """계획 ID마다 정리 세션 하나: 계획(제안) → 백업·복원 검사 → 웹 승인 → 파이프라인(게이트·실행기) → 결과(클라우드 재조회)."""

    def __init__(self, world_for: Callable[[str], tuple[Any, Any]], *, background: bool = False,
                 backup_poll: timedelta = timedelta(minutes=1), backup_max_wait: timedelta = timedelta(hours=2),
                 before_call: Callable[[], None] | None = None) -> None:
        self._world_for = world_for          # plan_id → (cloud, clock)
        self._background = background        # aws 모드: 오래 걸리는 백업·실행을 요청 밖(스레드)에서 돌리고 화면은 상태를 다시 묻는다
        self._backup_poll, self._backup_max_wait = backup_poll, backup_max_wait
        self._before_call = before_call or (lambda: None)   # aws 모드: 실제 호출 전 세션 만료 확인
        self._sessions: dict[str, CleanupSession] = {}
        self._lock = threading.Lock()

    # -- 세션 --
    def session(self, plan_id: str) -> CleanupSession:
        with self._lock:
            s = self._sessions.get(plan_id)
            if s is not None:
                return s
            self._guard()
            cloud, clock = self._world_for(plan_id)
            channel = _WebChannel()
            pipeline = Pipeline(cloud=cloud, clock=clock, channel=channel, audit=AuditLog(clock.now), verifier=BackupVerifier(cloud, clock.now),
                                proposer=_ScopedProposer(), approvers=frozenset({WEB_APPROVER}), policy_version=POLICY_VERSION,
                                backup_poll=self._backup_poll, backup_max_wait=self._backup_max_wait, auto_stop_on_timeout=False,
                                request_prefix=f"web-{plan_id}")
            s = CleanupSession(plan_id, cloud, pipeline, channel)
            try:
                s.items = pipeline.proposer.propose(cloud, clock.now(), set())
            except CloudError as exc:
                raise WebActionError(503, f"대상을 읽지 못했어요({type(exc).__name__}).") from None
            self._sessions[plan_id] = s
            return s

    def _guard(self) -> None:
        try:
            self._before_call()
        except Exception as exc:
            raise WebActionError(503, f"클라우드 세션을 쓸 수 없어요({type(exc).__name__}) — 서버를 다시 시작해 MFA를 입력해 주세요.") from None

    def _run(self, s: CleanupSession, fn: Callable[[], None]) -> None:
        def body() -> None:
            try:
                fn()
            except Exception as exc:                  # 화면이 멈추지 않게 종류만 남긴다(값이 섞일 수 있는 원문은 싣지 않는다)
                s.error = type(exc).__name__
            finally:
                s.running = False
        s.running, s.error = True, None
        if self._background:
            threading.Thread(target=body, daemon=True).start()
        else:
            body()

    # -- 백업 --
    def deletes(self, s: CleanupSession) -> list[Item]:
        return [it for it in s.items if it.label == "cleanup" and it.action == "delete"]

    def backup(self, plan_id: str) -> CleanupSession:
        s = self.session(plan_id)
        with s.lock:
            if s.running:
                raise WebActionError(409, "이전 작업이 아직 진행 중이에요.")
            if s.approval == "approved":
                raise WebActionError(409, "이미 승인한 정리예요.")
            self._guard()
            s.backup = "loading"

            def work() -> None:
                try:
                    s.backup = "done" if self._backup_all(s) else "failed"
                except Exception:
                    s.backup = "failed"                 # 어떤 오류든 「진행 중」에 멈춰 있지 않게(그다음 승인도 막힌다)
                    raise
            self._run(s, work)
        return s

    def _backup_all(self, s: CleanupSession) -> bool:
        """삭제 대상마다 파이프라인과 같은 백업·복원 검사 절차를 돌린다(승인 뒤 실행 때도 게이트가 다시 본다). 하나라도 통과하지 못하면 False."""
        ok = True
        for it in self.deletes(s):
            try:
                s.pipeline._prepare_backup(it)
            except CloudError:                            # 권한 거부·응답 유실·수집 실패 모두 — 백업이 됐다고 보지 않는다
                ok = False
                continue
            for vid in s.pipeline._volumes_of(it.resource_id, it.kind):
                st = s.pipeline.verifier.status(vid)
                if st is None or st.check is None or st.check.status != "SUCCEEDED":
                    ok = False
        return ok

    def snapshot_ids(self, s: CleanupSession) -> list[str]:
        """삭제 대상의 백업(복원 검사에 쓴 가장 최근 완료 스냅샷) ID. 읽지 못한 것은 빼고 지어내지 않는다."""
        ids: set[str] = set()
        for it in self.deletes(s):
            try:
                vids = s.pipeline._volumes_of(it.resource_id, it.kind)
            except CloudError:
                continue
            for vid in vids:
                try:
                    st = s.pipeline.verifier.status(vid)
                except CloudError:
                    continue
                if st is not None:
                    ids.add(st.snapshot_id)
        return sorted(ids)

    # -- 승인 --
    def submit(self, plan_id: str, action: str, checked: bool, context: str) -> CleanupSession:
        s = self.session(plan_id)
        with s.lock:
            if action == "hold":
                s.approval = "held"
                return s
            if action == "resume":
                s.approval = "pending"
                return s
            if not checked:
                raise WebActionError(400, "삭제 대상과 남는 백업을 확인했다는 체크 없이는 승인할 수 없어요.")
            if s.running:
                raise WebActionError(409, "이전 작업이 아직 진행 중이에요.")
            if s.approval == "held":
                raise WebActionError(409, "보류 중이에요 — 먼저 검토를 다시 열어 주세요.")
            if s.backup != "done" and self.deletes(s):
                raise WebActionError(409, "백업과 복원 검사가 끝나야 승인할 수 있어요.")
            if context == "retry":
                targets = {rid for rid, r in s.results.items() if r.outcome != "EXECUTED"}
                if not targets:
                    raise WebActionError(409, "다시 시도할 항목이 없어요.")
            else:
                if s.approval == "approved":
                    raise WebActionError(409, "이미 승인한 정리예요 — 실패 항목은 재검토에서 다시 승인해 주세요.")
                targets = {it.resource_id for it in s.items if it.label == "cleanup"}
            self._guard()
            s.channel.approved = frozenset(targets)
            s.approval, s.approved_at = "approved", datetime.now(timezone.utc)   # 화면에 보이는 승인 시각은 실제 시각(가상 환경의 모의 시계가 아니라)

            def work() -> None:
                start = len(s.pipeline.results)
                s.pipeline.run()
                for r in s.pipeline.results[start:]:
                    if r.resource_id in targets or r.resource_id not in s.results:
                        s.results[r.resource_id] = r
            self._run(s, work)
        return s

    # -- 결과 --
    def result_rows(self, s: CleanupSession) -> list[dict[str, Any]]:
        rows = []
        for it in s.items:
            r = s.results.get(it.resource_id)
            if r is None:
                status, detail = ("실행 중" if s.running else "실행 전"), "아직 결과가 없어요"
            elif r.outcome == "EXECUTED" and r.action == "delete":
                status, detail = self._confirm_deleted(s, r)
            elif r.outcome == "EXECUTED" and r.action == "stop":
                status, detail = self._confirm_stopped(s, r)
            elif r.outcome in FAILED_OUTCOMES:
                status, detail = "실행 실패 · 자원 남아 있음", f"사유 코드 {r.code or r.outcome}"   # 화면의 「실패 항목 재검토」로 이어진다
            else:
                status, detail = "보류 · 실행 안 함", f"사유 코드 {r.code or r.outcome}"
            rows.append({"resource": display_name(it), "status": status, "detail": detail})
        snaps = self.snapshot_ids(s)
        if snaps:
            rows.append({"resource": "백업 스냅샷", "status": "보존 중", "detail": snaps})
        if s.error:
            rows.append({"resource": "실행 오류", "status": "확인 필요", "detail": f"{s.error} — 결과를 확정하지 못했어요"})
        return rows

    def _confirm_deleted(self, s: CleanupSession, r: StepResult) -> tuple[str, str]:
        """클라우드가 그 자원을 더 이상 돌려주지 않을 때만 「삭제 확인 완료」. 읽지 못하면 완료로 보지 않는다."""
        try:
            got = s.cloud.get(r.resource_id, r.kind)
        except NotFound:
            return "삭제 확인 완료", "클라우드 재조회에서 없음"
        except CloudError as exc:
            return "삭제 확인 중", f"재조회 실패({type(exc).__name__}) — 완료로 보지 않아요"
        return "삭제 확인 중", f"아직 조회됨(상태 {getattr(got, 'state', '-')}) — 완료로 보지 않아요"

    def _confirm_stopped(self, s: CleanupSession, r: StepResult) -> tuple[str, str]:
        try:
            got = s.cloud.get(r.resource_id, r.kind)
        except CloudError as exc:
            return "중지 확인 중", f"재조회 실패({type(exc).__name__})"
        state = str(getattr(got, "state", ""))
        return ("중지됨", "클라우드 재조회에서 stopped") if state == "stopped" else ("중지 확인 중", f"상태 {state or '-'}")

    def remaining_lines(self, s: CleanupSession) -> list[str]:
        left = [it for it in s.items if it.label == "cleanup" and not (
            (r := s.results.get(it.resource_id)) is not None and r.outcome == "EXECUTED")]
        lines = []
        if left:
            lines.append(f"정리하지 못한 대상 {len(left)}개가 남아 있어요 — 남아 있는 동안 비용이 생길 수 있어요.")
        snaps = self.snapshot_ids(s)
        if snaps:
            lines.append(f"백업 스냅샷 {len(snaps)}개를 남겨요 — 지우기 전까지 저장 비용이 생겨요.")
        return lines or ["남은 정리 대상이 없어요."]

    def approved_at_label(self, s: CleanupSession) -> str:
        if s.approved_at is None:
            return "승인 전"
        return s.approved_at.astimezone(KST).strftime("%Y.%m.%d %H:%M KST")


# ---------------------------------------------------------------- 조립
@dataclass
class WebBackend:
    mode: str
    deploy: DeployBackend | None = None        # mock이면 None(스텁 그대로)
    cleanup: CleanupBackend | None = None

    @property
    def label(self) -> str:
        return MODE_LABELS[self.mode]


def engine_world(plan_id: str) -> tuple[Any, Any]:
    """가상 환경의 정리 무대(`cleanup_demo`와 같은 모양): 방치 서버(붙은 볼륨 포함)·안 붙은 방치 볼륨·데이터가 있는 로그 그룹. 모두 `env=test`.
    정책 래퍼(`PolicyEnforcedCloud` + 시험 정책)로 감싸 실제 AWS의 권한 거부와 같은 모양을 낸다."""
    from .demo import MANIFEST
    from .fake_cloud import FakeCloud
    from .wrappers import Policy, PolicyEnforcedCloud
    clock = SimClock()
    fake = FakeCloud(clock)
    d = timedelta
    attached = fake.add_volume(tags={"env": "test"}, age=d(days=12), data_manifest=MANIFEST)
    fake.add_volume(tags={"env": "test"}, age=d(days=15), data_manifest=MANIFEST)
    fake.add_instance(tags={"env": "test"}, volume_ids=[attached], last_activity_ago=d(days=3))
    fake.add_log_group(f"/aws/lambda/{plan_id[:40]}-test", stored_bytes=4096, tags={"env": "test"})
    fake.add_volume(tags={"env": "prod"}, age=d(days=30), data_manifest=MANIFEST)          # 범위 밖(시험 태그 아님) — 계획에 나오면 안 된다
    return PolicyEnforcedCloud(fake, Policy.sandbox()), clock


def make_backend(env: Mapping[str, str] | None = None, *, token_provider: Callable[[], str] | None = None, sts: Any | None = None,
                 start_sts: Any | None = None, session_factory: Callable[..., Any] | None = None) -> WebBackend:
    """서버 시작 때 한 번 부른다. 알 수 없는 모드는 `WebBackendConfigError`, aws 모드의 승인·설정 문제는 `aws_session`의 예외로 **세션을 만들기 전에** 멈춘다.
    `token_provider`·`sts`·`start_sts`·`session_factory`는 시험용(가짜 MFA 입력·가짜 STS·가짜 세션)이다."""
    env = os.environ if env is None else env
    mode = resolve_mode(env)
    if mode == "mock":
        return WebBackend("mock")
    if mode == "engine":
        from .clock import SimClock as _Sim
        from .fake_cloud import FakeCloud
        deploy_cloud = FakeCloud(_Sim())                 # 서버가 살아 있는 동안 하나: 만든 자원이 남아 다음 배포의 한도·중복 검사에 보인다
        return WebBackend("engine", DeployBackend(lambda _pid: deploy_cloud), CleanupBackend(engine_world))
    return _make_aws_backend(env, token_provider=token_provider, sts=sts, start_sts=start_sts, session_factory=session_factory)


def _make_aws_backend(env: Mapping[str, str], *, token_provider: Any, sts: Any, start_sts: Any, session_factory: Any) -> WebBackend:
    from . import aws_session as aws
    # 정리용 세션: 승인 표시·역할·MFA·계정·리전이 맞지 않으면 MFA 코드를 묻기 전에 예외로 멈춘다(서버가 뜨지 않는다)
    cleanup_session = aws.create_session(aws.config_from_env(env), token_provider=token_provider, sts=sts, env=env)
    cleanup_session.require_valid()

    def cloud_and_clock(_plan_id: str) -> tuple[Any, Any]:
        from .boto3_cloud import Boto3Cloud
        cleanup_session.require_valid()
        return Boto3Cloud(cleanup_session.region, session=cleanup_session.session), RealClock()

    cleanup = CleanupBackend(cloud_and_clock, background=True, backup_poll=timedelta(seconds=15), backup_max_wait=timedelta(minutes=15),
                             before_call=cleanup_session.require_valid)
    deploy = None
    if env.get(aws.ENV_ALLOW_START) == "1":             # 배포(생성)는 시작용 승인 표시가 따로 있을 때만. 세션은 계획마다(세션 태그 = 계획 ID) MFA로 만든다
        start_cfg = aws.start_config_from_env(env)
        if not start_cfg.role_arn:
            raise aws.SessionConfigError(f"배포를 열려면 {aws.ENV_START_ROLE_ARN}가 필요하다")
        make = session_factory or aws.start_session_from_env

        def start_cloud(plan_id: str) -> Any:
            from .boto3_cloud import Boto3Cloud
            s = make(plan_id=plan_id, token_provider=token_provider, sts=start_sts, env=env)
            s.require_valid()
            return Boto3Cloud(s.region, session=s.session, role_permissions_boundary=env.get(aws.ENV_START_BOUNDARY) or None)
        deploy = DeployBackend(start_cloud, expected_role_arn=start_cfg.role_arn)
    else:
        deploy = DeployBackend(None)
    return WebBackend("aws", deploy, cleanup)
