"""③ 설계 기반 배포 — 설계서를 계획으로 바꾸고(②), 사람이 승인하면 **같은 계획만** 만든다(S0 1절 그림의 ③).

이 모듈은 조립만 한다. 검사·변환은 `designer.design_to_plan`, 승인·실행·생성 뒤 재확인은 `provision.execute_provision`이 한다.
- `prepare_deployment`: 분석 결과 + 설계서 → (거부 사유 | 계획 + **내용 지문** + 승인 요청문). LLM의 `reason`은 **감사 기록에만** 남고 요청문에는 없다.
- `make_approval`: 사람의 승인 응답을 승인 객체로 만든다(지문을 담는다 — 지문 없는 생성 승인은 게이트가 거부한다).
- `run_deployment`: 승인과 계획·분석 결과·설계서를 게이트에 함께 넘겨 **실행 직전 지문을 다시 계산**하고 만든다. 승인 뒤에 계획·설계서가 바뀌었으면 `design_not_in_plan`으로 거부한다.
- `recover_deployments`·`resume_deployment`: 프로세스가 중간에 죽은 뒤 생성 의도 기록(`CreateIntentLog`)과 클라우드를 대조해 **확정만** 한다(새로 만들지 않음).
- 중간에 실패하면(권한 거부·응답 유실·한도) **이미 만든 자원은 그대로 남는다.** 모든 자원에 태그·만료일이 있어 만료 뒤 기존 정리 흐름이 잡는다(`ProvisionResult.created`에 목록).
LLM은 이 경로에 없다. 설계서를 제안하는 호출은 호출자의 몫이고, 여기에는 결과(JSON)만 들어온다.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .audit import AuditLog
from .designer import DesignResult, design_to_plan
from .gate import Approval, Ledger
from .provision import (CreateIntentLog, FileIntentLog, IntentLogCorrupt, ProvisionPlan, ProvisionPolicy, ProvisionResult, ResumeResult, execute_provision, format_provision_request,
                        plan_digest, resume_provision)

REASON_AUDIT_LIMIT = 300            # 감사 기록에 남기는 LLM 설명의 최대 길이(승인 메시지·계획에는 싣지 않는다)


@dataclass(frozen=True)
class Deployment:
    """승인을 받을 한 묶음: 계획과, 그 지문을 만든 분석 결과·설계서(복사본). 실행할 때 셋을 그대로 게이트에 넘겨야 같은 지문이 나온다."""
    plan: ProvisionPlan
    profile: Any
    design: Any
    digest: str
    request_text: str
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class PrepareResult:
    code: str                                    # "ok" 또는 설계서 거부 사유(designer의 사유 코드)
    deployment: Deployment | None = None
    reasons: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.code == "ok" and self.deployment is not None


def prepare_deployment(profile: Any, design: Any, *, now: datetime, owner: str, purpose: str, audit: AuditLog | None = None,
                       request_ttl: timedelta = timedelta(hours=1), run_id: str | None = None) -> PrepareResult:
    """설계서를 검사·변환하고 승인 요청문을 만든다. 거부되면 계획은 없고 사유 코드만 돌려준다(거부도 감사 기록에 남긴다).
    **배포마다 고유한 `run_id`**(기본: 무작위 12자리)를 계획 ID·`provision-id` 태그에 넣는다 — 같은 프로젝트를 같은 분에 동시에 배포해도 서로의 자원을 응답 유실 복구 결과로 오인하지 않게 한다.
    시험에서 값을 고정하려면 `run_id`를 직접 넘긴다."""
    res: DesignResult = design_to_plan(profile, design, now=now, owner=owner, purpose=purpose, run_id=run_id or uuid.uuid4().hex[:12])
    reason = design.get("reason") if isinstance(design, dict) else None
    digest, code = "", res.code
    if res.ok:
        assert res.plan is not None
        try:
            digest = plan_digest(res.plan, profile=profile, design=res.design)
        except (TypeError, ValueError):                               # 분석 결과에 정규화할 수 없는 값이 있으면 지문을 만들 수 없다 → 요청하지 않는다
            code = "digest_uncomputable"
    if audit is not None:                                             # 감사 기록은 **최종 결과**를 적는다(지문을 못 만든 요청을 성공한 설계로 남기지 않는다)
        audit.append("proposed", request_id="design", resource_id=res.plan.plan_id if res.plan else "",
                     code="design_ok" if code == "ok" else f"design_rejected:{code}",
                     details={"reasons": list(res.reasons) if code == res.code else [code], "reason_text": str(reason)[:REASON_AUDIT_LIMIT] if reason is not None else None,
                              "kinds": [s.kind for s in res.plan.specs] if code == "ok" and res.plan else []})
    if code != "ok":
        return PrepareResult(code, None, res.reasons if code == res.code else (code,))
    assert res.plan is not None
    expires = now + request_ttl
    text = format_provision_request(res.plan, now, expires, digest)
    return PrepareResult("ok", Deployment(res.plan, profile, res.design, digest, text, now, expires), ("ok",))


def make_approval(deployment: Deployment, *, request_id: str, approver: str, policy_version: str, now: datetime | None = None) -> Approval:
    """사람이 승인했다는 응답으로 승인 객체를 만든다. 승인은 계획 ID와 **이 배포의 내용 지문**에 묶인다. 만료는 요청문에 보인 시각이다."""
    return Approval(request_id=request_id, resource_id=deployment.plan.plan_id, action="provision", approver=approver,
                    issued_at=now or deployment.issued_at, expires_at=deployment.expires_at, policy_version=policy_version,
                    plan_digest=deployment.digest)


def run_deployment(deployment: Deployment, *, cloud: Any, ledger: Ledger, audit: AuditLog, approval: Approval | None, now: datetime,
                   policy_version: str, approvers: frozenset[str], policy: ProvisionPolicy = ProvisionPolicy(),
                   intents: CreateIntentLog | None = None) -> ProvisionResult:
    """승인을 받은 배포를 실행한다. 게이트가 승인(지문 포함)·계획 규칙·한도를 다시 검사하고, 만든 뒤 값을 재확인한다.
    기본 정책은 DB·보안 그룹·인스턴스 프로파일을 아직 받지 않는다(`kind_not_supported`) — 어댑터가 준비되면 `ProvisionPolicy(supported_kinds=DESIGN_KINDS)`로 연다.
    `intents`(생성 의도 기록)를 주면 호출 전에 의도를 적는다. 프로세스가 중간에 죽으면 기록을 저장해 두었다가 `resume_deployment`로 확정한다."""
    if intents is not None:                                                  # 재시작 뒤 중복 생성을 막는 자동 연결: 기록이 있으면 **새로 만들지 않는다**
        pid = deployment.plan.plan_id
        held = "already_started" if intents.has(pid) else "unresolved_deployment" if intents.unresolved() else None
        if held is not None:                                                  # 같은 계획이 이미 시작됐으면 `resume_deployment`로 확정하고, 확정 못 한 이전 배포가 있으면 `recover_deployments`를 먼저 한다
            audit.append("held", request_id=approval.request_id if approval is not None else "none", resource_id=pid, code=held,
                         details={"unresolved": intents.unresolved(exclude=pid)})
            return ProvisionResult("HELD", None, [], held)
    return execute_provision(cloud=cloud, ledger=ledger, audit=audit, approval=approval, plan=deployment.plan, now=now,
                             policy_version=policy_version, approvers=approvers, policy=policy, profile=deployment.profile,
                             design=deployment.design, intents=intents)


def recover_deployments(intents: CreateIntentLog, *, cloud: Any) -> dict[str, ResumeResult]:
    """**프로세스 시작 때, 새 배포를 준비하기 전에** 부른다: 기록에 확정하지 못한 배포가 있으면 모두 클라우드와 대조해 확정한다(새로 만들지 않는다). 계획 ID별 결과를 돌려준다.
    확정하지 못한(`UNKNOWN`) 배포가 남으면 `run_deployment`가 새 배포를 보류한다."""
    return {pid: resume_provision(cloud=cloud, plan_id=pid, intents=intents) for pid in intents.unresolved()}


def resume_deployment(plan_id: str, *, cloud: Any, intents: CreateIntentLog) -> ResumeResult:
    """재시작 뒤 **확정만** 한다(새로 만들지 않는다). 의도 기록과 클라우드를 대조해 이 배포의 계획 ID 태그가 붙은 자원만 이번 것으로 인정하고, 읽지 못하면 `UNKNOWN`으로 남긴다.
    만들어지지 않은 자원이 있으면(`missing`) 같은 승인으로 다시 만들지 말고 새 배포·새 승인으로 진행한다(중복 생성 방지)."""
    return resume_provision(cloud=cloud, plan_id=plan_id, intents=intents)
