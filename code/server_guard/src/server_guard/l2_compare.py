"""L2 도구 비교 시험(D-081) — AWS 도구와 우리 구현을 **같은 시나리오·같은 지표**로 재고, 결과를 표로 남긴다.

잴 수 있는 네 가지만 한다(나머지 도구는 이유와 함께 문서로 비교, `docs/06_qa-release/도구-비교-시험-계획-20261203.md`):
  explorer        Resource Explorer 조회 지연·누락  vs  우리 수집(`Boto3Cloud.list_inventory`)
  cfn_delete      CloudFormation 스택 삭제(Retain·Snapshot) 뒤 남는 자원  vs  우리 잔존물 탐지 규칙(기본값과 시험용 완화값 둘 다)
  backup_restore  AWS Backup 백업·복원 작업 소요  vs  우리 스냅샷·복원 검사(우리 판정 시간과 볼륨이 available이 되는 시간 둘 다)
  alarm_stop      CloudWatch 알람 중지 지연  vs  우리 중지 호출(승인 대기는 뺀 기계 지연만)

**이 모듈은 AWS를 스스로 부르지 않는다.** 기본은 드라이런(계획·필요 설정·예상 비용만 출력)이고, 실제 실행은 소유자가 `--approve`와 MFA 코드·단계별 y/N으로 직접 한다
(DEC-006·D-059, 에이전트는 AWS를 조작하지 않는다). 안전 장치:
- 비교용 역할(`sg-compare-test`)·자기 승인 표시·시드니 리전만 쓴다(`aws_session.compare_session_from_env`).
- **단계마다 선언한 API 호출만 허용한다**: 세션에 `before-call` 훅을 걸어 단계 계획에 없는 호출은 AWS로 나가기 전에 막는다(`ActionGuard`). 계획의 행동 목록은 비교용 IAM 정책과 같아야 한다(시험이 대조).
- 읽기·소액 단계부터 순서대로, 하나가 실패하면 그 뒤는 하지 않는다. 시간 상한(`--max-minutes`)과 단계별 시간 제한이 있어 무한정 기다리지 않는다.
- 만든 것은 **이번 실행의 이름 접두어(`sgcmp-<실행 번호>`)와 태그**로만 지우고, 끝에 남은 자원이 있으면 이름과 수동 정리 방법을 출력한다. 처음부터 있던 Resource Explorer 인덱스는 건드리지 않는다.
- 키·MFA 코드·계정 번호는 기록하거나 출력하지 않는다.

사용(드라이런): PYTHONPATH=src python -m server_guard.l2_compare [--steps explorer,cfn_delete,backup_restore,alarm_stop]
사용(실제): SERVER_GUARD_ALLOW_COMPARE_AWS=1 SERVER_GUARD_COMPARE_ROLE_ARN=... SERVER_GUARD_COMPARE_BACKUP_ROLE_ARN=... (그 밖의 SERVER_GUARD_* 설정은 `aws_session.py`) python -m server_guard.l2_compare --approve
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from botocore.exceptions import ClientError, ParamValidationError

from .aws_session import (ENV_ACCOUNT, ENV_ALLOW_COMPARE, RealCallNotApproved, SessionConfigError, SessionExpired, compare_session_from_env, region_az,
                          read_approved_team_account, require_approved_team_account, require_change_confirmation, resolve_region, result_suffix)

ENV_BACKUP_ROLE_ARN = "SERVER_GUARD_COMPARE_BACKUP_ROLE_ARN"     # AWS Backup이 맡을 서비스 역할(설정 스택이 만든다, `iam:PassRole`은 이 역할 하나에만 허용)
PURPOSE_TAG = ("purpose", "tool-compare")
RUN_TAG_KEY = "compare-run-id"
NAME_PREFIX = "sgcmp"
STEPS = ("explorer", "cfn_delete", "backup_restore", "alarm_stop")       # 읽기·소액 → 변경·대기가 긴 순서
AL2023_PARAM = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
ALWAYS_ALLOWED = frozenset({"sts:GetCallerIdentity"})              # 권한이 필요 없는 호출(계정 확인)
INTENT_FILE = "compare_intents.jsonl"                               # --out-dir 아래의 생성 요청 의도 기록
LOCK_FILE = "compare.lock"
MIN_SESSION_MARGIN = timedelta(minutes=20)                          # 단계를 시작하려면 임시 자격이 이만큼 이상 남아 있어야 한다(정리 중 만료로 자원이 남는 것을 막는다)

_ROLE_ARN = re.compile(r"arn:aws:iam::[0-9]{12}:role/[\w+=,.@/-]{1,512}")


# ------------------------------------------------------------------ 단계 계획(드라이런·정책 대조·호출 허용 목록의 근거)
@dataclass(frozen=True)
class StepPlan:
    name: str
    title: str
    changes: bool                      # 실제 자원을 만들거나 바꾸는가(드라이런이 아닌 실행에서 단계마다 y/N)
    actions: frozenset[str]            # 이 단계가 부르는 IAM 행동(`서비스:행동`) — 우리 구현(Boto3Cloud)이 부르는 것도 포함
    creates: tuple[str, ...]
    cleanup: tuple[str, ...]
    est_cost: str
    timeout_s: int
    notes: tuple[str, ...] = ()
    policy_only: frozenset[str] = frozenset()       # 호출은 AWS 서비스가 대신 하지만 정책에는 있어야 하는 행동(예: 서비스 연결 역할 생성, 역할 전달)


_EC2_FIXTURE = {"ec2:CreateVolume", "ec2:CreateTags", "ec2:DeleteVolume", "ec2:DescribeVolumes", "ec2:CreateSnapshot", "ec2:DeleteSnapshot", "ec2:DescribeSnapshots"}

PLANS: dict[str, StepPlan] = {
    "explorer": StepPlan(
        "explorer", "Resource Explorer 조회 지연·누락 vs 우리 수집", True,
        frozenset(_EC2_FIXTURE | {"logs:CreateLogGroup", "logs:DeleteLogGroup", "logs:DescribeLogGroups",
                                  "resource-explorer-2:ListIndexes", "resource-explorer-2:CreateIndex", "resource-explorer-2:GetIndex",
                                  "resource-explorer-2:DeleteIndex", "resource-explorer-2:CreateView", "resource-explorer-2:DeleteView",
                                  "resource-explorer-2:Search"}),
        ("EBS 볼륨 1GiB", "그 스냅샷 1개", "로그 그룹 1개", "Resource Explorer 인덱스·보기(없을 때만)"),
        ("보기(이번 실행이 만든 것)·인덱스(없어서 만들었을 때만)", "로그 그룹", "스냅샷", "볼륨"),
        "거의 무료(1GiB 볼륨·스냅샷 수 분)", 1800,
        ("이미 이 리전에 인덱스가 있으면 그대로 쓴다(만들지도 지우지도 않고 보기만 이번 실행이 만든다)", "조회 질의는 `resourcetype:<유형>`(태그 질의 문법 대신 유형 검색 후 우리 ARN 대조)"),
        frozenset({"iam:CreateServiceLinkedRole"})),
    "cfn_delete": StepPlan(
        "cfn_delete", "CloudFormation 삭제 뒤 남는 자원 vs 우리 잔존물 탐지", True,
        frozenset(_EC2_FIXTURE | {"logs:CreateLogGroup", "logs:DeleteLogGroup", "logs:DescribeLogGroups",
                                  "cloudformation:CreateStack", "cloudformation:DeleteStack", "cloudformation:DescribeStacks",
                                  "cloudformation:DescribeStackResources", "cloudformation:DescribeStackEvents"}),
        ("스택 1개(볼륨 Retain·Snapshot·Delete 각 1GiB, 로그 그룹 Retain)",),
        ("남은 볼륨", "남은 스냅샷", "남은 로그 그룹"),
        "거의 무료(1GiB 볼륨 3개·스냅샷 수 분)", 1800,
        ("스택 삭제 뒤 남는 자원 수·저장 용량을 센다(Retain·Snapshot의 문서 설명을 실제로 확인)",
         "우리 규칙은 `/aws/lambda/` 접두어·7일 이상 방치 볼륨만 잔존물로 본다 — 기본값 결과와 시험용 완화값 결과를 둘 다 기록한다",
         "CloudFormation은 스택 태그를 로그 그룹에도 붙이므로 `logs:TagResource`·`logs:ListTagsForResource`가 필요할 수 있다(추정 ⬜ — 첫 실행의 스택 생성 실패 원인 후보)"),
        frozenset({"logs:TagResource", "logs:ListTagsForResource"})),
    "backup_restore": StepPlan(
        "backup_restore", "AWS Backup 복원 작업 vs 우리 스냅샷·복원 검사", True,
        frozenset(_EC2_FIXTURE | {"backup:CreateBackupVault", "backup:DeleteBackupVault", "backup:StartBackupJob", "backup:DescribeBackupJob",
                                  "backup:GetRecoveryPointRestoreMetadata", "backup:StartRestoreJob", "backup:DescribeRestoreJob",
                                  "backup:DeleteRecoveryPoint", "backup:ListRecoveryPointsByBackupVault"}),
        ("EBS 볼륨 1GiB 2개(AWS Backup용·우리 쪽용)", "백업 금고 1개·복구 지점 1개", "복원된 볼륨 1개", "스냅샷 1개", "검사용 볼륨 1개"),
        ("복원된 볼륨", "복구 지점", "백업 금고", "스냅샷", "원본 볼륨"),
        "소액(1GiB 백업·복원 수 분)", 3600,
        ("우리 복원 검사는 동기식이고 볼륨 상태가 `creating`이어도 성공으로 친다(`boto3_compute.py`) — 소요 시간이 아니라 판정 깊이가 다르다. 그래서 「우리 판정 시간」과 「볼륨이 available이 되는 시간」을 둘 다 잰다",
         "손상된 백업을 판별하는 능력은 실제 AWS에서 손상 스냅샷을 만들 수 없어 이 시험으로는 못 잰다(모의 환경 결과 `mass_run.md`만 있다)"),
        frozenset({"iam:PassRole", "backup-storage:MountCapsule", "kms:CreateGrant", "kms:GenerateDataKey", "kms:Decrypt", "kms:RetireGrant", "kms:DescribeKey"})),
    "alarm_stop": StepPlan(
        "alarm_stop", "CloudWatch 알람 중지 지연 vs 우리 중지 호출", True,
        frozenset({"ssm:GetParameter", "ec2:RunInstances", "ec2:DescribeInstances", "ec2:StopInstances", "ec2:StartInstances", "ec2:TerminateInstances",
                   "ec2:CreateTags", "cloudwatch:PutMetricAlarm", "cloudwatch:DescribeAlarms", "cloudwatch:DeleteAlarms"}),
        ("t3.micro 서버 1대", "CloudWatch 알람 1개"),
        ("알람", "서버(종료)"),
        "소액(t3.micro 수십 분)", 3000,
        ("알람 쪽은 「알람 생성 → ALARM 상태 → 서버 중지」, 우리 쪽은 「중지 호출 → 중지됨」을 잰다(우리 방치 판정은 활동 기록이 쌓여야 하므로 이 단계에서 재지 않는다)",
         "폴링 간격(15초)이 해상도이다",
         "EC2 중지 동작이 있는 알람은 CloudWatch의 서비스 연결 역할이 필요하다(처음 만들 때 `iam:CreateServiceLinkedRole`) — 실제 AWS 확인 ⬜"),
        frozenset({"iam:CreateServiceLinkedRole", "ec2:DescribeInstanceStatus"})),
}


_ACCOUNT_NUMBER = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")


def mask_account(text: str) -> str:
    """AWS 오류 문구에는 역할·자원 ARN과 함께 계정 번호가 들어 있다 — 보고서가 저장소로 옮겨지기 쉬우므로 12자리 숫자를 가린다(계정 번호는 어디에도 적지 않는다)."""
    return _ACCOUNT_NUMBER.sub("<ACCT>", text)


def iam_action(service: str, operation: str) -> str:
    """botocore 서비스 이름·작업 이름(`CreateVolume`)을 IAM 행동(`ec2:CreateVolume`)으로 바꾼다."""
    return f"{service}:{operation}"


def required_actions(steps: Iterable[str]) -> frozenset[str]:
    return frozenset(a for s in steps for a in PLANS[s].actions | PLANS[s].policy_only)


def render_plan(steps: Iterable[str]) -> str:
    out = ["도구 비교 시험 계획(드라이런 — AWS를 부르지 않았다)", ""]
    for name in steps:
        p = PLANS[name]
        out += [f"## {name} — {p.title}", f"- 만드는 것: {', '.join(p.creates)}", f"- 지우는 것: {', '.join(p.cleanup)}", f"- 예상 비용: {p.est_cost}",
                f"- 단계 시간 제한: {p.timeout_s // 60}분", f"- 부르는 AWS 행동({len(p.actions)}개): {', '.join(sorted(p.actions))}"]
        if p.policy_only:
            out.append(f"- 서비스가 대신 부르지만 정책에 필요한 행동: {', '.join(sorted(p.policy_only))}")
        out += [f"- 참고: {n}" for n in p.notes] + [""]
    return "\n".join(out)


class UndeclaredApiCall(RuntimeError):
    """단계 계획에 없는 AWS 호출 — 호출이 AWS로 나가기 전에 막았다."""


class LedgerWriteError(RuntimeError):
    """실행 원장에 기록하지 못해 새로 만들거나 켜는 호출을 AWS로 나가기 전에 막았다."""


_UNRECORDED_VERBS = ("Describe", "List", "Get", "Search", "Delete", "Terminate")
_UNRECORDED_ACTIONS = frozenset({"ec2:StopInstances", "ec2:CreateTags"})        # 중지는 비용을 줄인다. 태그는 복원된 볼륨(태그 없음)을 지우기 전에 붙여야 한다


def may_run_unrecorded(action: str) -> bool:
    """원장이 고장 난 뒤에도 보내는 호출: 조회와 정리. 이것까지 막으면 만든 자원이 계정에 남는다. 그 밖(모르는 호출 포함)은 막는다."""
    return action in _UNRECORDED_ACTIONS or action.partition(":")[2].startswith(_UNRECORDED_VERBS)


class ActionGuard:
    """boto3 세션의 `before-call` 훅: 현재 단계가 선언한 행동만 AWS로 보낸다. 선언에 없는 호출은 예외로 막는다."""

    def __init__(self) -> None:
        self.allowed: frozenset[str] = ALWAYS_ALLOWED
        self.calls: dict[str, int] = {}
        self.ledger: "TeamRunLedger | None" = None                    # 팀 계정 실행: 호출을 보내기 전에 원장에 한 줄씩 쓴다

    def set_step(self, name: str | None) -> None:
        self.allowed = ALWAYS_ALLOWED if name is None else ALWAYS_ALLOWED | PLANS[name].actions

    def attach(self, session: Any) -> None:
        session.events.register("before-call", self._hook)

    def _hook(self, model: Any, **_kw: Any) -> None:
        action = iam_action(model.service_model.service_name, model.name)
        if action not in self.allowed:
            raise UndeclaredApiCall(f"선언하지 않은 AWS 호출을 막았다: {action}")
        if self.ledger is not None:
            optional = may_run_unrecorded(action)
            if (self.ledger.broken and not optional) or (not self.ledger.record_call(action) and not optional):
                raise LedgerWriteError(f"실행 원장에 기록하지 못해 이 호출을 보내지 않았다: {action}")
        self.calls[action] = self.calls.get(action, 0) + 1


# ------------------------------------------------------------------ 공통 도구
class Timeout(RuntimeError):
    pass


@dataclass
class Clock:
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


def poll(fn: Callable[[], Any], *, clock: Clock, timeout: float, interval: float, what: str) -> tuple[Any, float]:
    """`fn()`이 참 값을 돌려줄 때까지 기다린다(시간 상한 있음). (값, 걸린 초)."""
    start = clock.monotonic()
    while True:
        value = fn()
        now = clock.monotonic()
        if value:
            return value, now - start
        if now - start >= timeout:
            raise Timeout(f"{what}: {int(timeout)}초 안에 끝나지 않았다")
        clock.sleep(interval)


class RunDeadline(RuntimeError):
    """전체 시간 상한(--max-minutes)에 닿았다 — 측정 대기와 새 생성을 멈춘다. 정리는 상한을 넘겨서라도 끝까지 한다."""


class Leftover(RuntimeError):
    """정리하지 못했거나 만들어졌는지 확인하지 못한 것. 메시지에 사람이 찾을 수 있는 식별자를 담는다."""


class IntentLogError(RuntimeError):
    """의도 기록을 읽지 못한다 — 끝나지 않은 작업이 있는지 알 수 없으므로 새 실행을 시작하지 않는다."""


# 400번대로 와도 AWS가 요청을 처리했는지 알 수 없는 오류 코드 — 의도 기록을 닫지 않는다(남은 자원을 놓치는 것보다 확인 요청이 낫다)
_UNANSWERED_CODES = frozenset({"RequestTimeout", "RequestTimeoutException", "RequestExpired", "PriorRequestNotComplete",
                               "InternalError", "InternalFailure", "ServiceUnavailable"})


def _definitely_rejected(exc: BaseException) -> bool:
    """요청이 **분명히 처리되지 않았는가**(보내지 않았거나 AWS가 4xx로 거절, 408·429와 처리 여부를 말해 주지 않는 오류 코드 제외). 그 밖의 실패(응답 시간 초과·5xx·중단)는 만들어졌을 수 있다."""
    if isinstance(exc, (UndeclaredApiCall, LedgerWriteError, ParamValidationError)):
        return True
    if isinstance(exc, ClientError):
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return isinstance(status, int) and 400 <= status < 500 and status not in (408, 429) and _code(exc) not in _UNANSWERED_CODES
    return False


class IntentLog:
    """AWS에 보낸 **모든 생성 요청**(자원·비동기 작업·복원 검사)의 의도 기록. **호출 전에** 디스크에 쓰고, ID를 받으면 덧붙이고, 삭제나 분명한 거절을 확인했을 때만 닫는다.
    어느 지점에서 중단되거나 프로세스가 죽어도 열린 줄이 남아 다음 실행이 알려 준다. `path`가 없으면 아무것도 쓰지 않는다(시험용)."""

    def __init__(self, path: Path | None = None):
        self.path = path

    def _write(self, record: dict[str, Any]) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def open(self, kind: str, **info: Any) -> str:
        iid = secrets.token_hex(6)
        self._write({"id": iid, "event": "open", "kind": kind, **info})
        return iid

    def update(self, iid: str, **info: Any) -> None:
        self._write({"id": iid, "event": "update", **info})

    def close(self, iid: str, why: str) -> None:
        self._write({"id": iid, "event": "close", "why": why})

    @staticmethod
    def read_open(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        found: dict[str, dict[str, Any]] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                iid, event = rec["id"], rec["event"]
                if event == "close":
                    found.pop(iid, None)
                else:
                    found.setdefault(iid, {}).update({k: v for k, v in rec.items() if k != "event"})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise IntentLogError(f"의도 기록 {path}을 읽지 못했다({type(exc).__name__})") from exc
        return list(found.values())


@dataclass
class StepResult:
    name: str
    ok: bool = False
    skipped: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    leftovers: list[str] = field(default_factory=list)
    error: str = ""


@dataclass
class Ctx:
    clients: Callable[[str], Any]
    region: str
    run_id: str
    clock: Clock
    log: Callable[[str], None]
    account: str = ""
    backup_role_arn: str = ""
    cloud_factory: Callable[[], Any] | None = None          # 우리 쪽 측정용 Boto3Cloud(세션이 같다)
    _cleanup: list[tuple[Any, Callable[[], None]]] = field(default_factory=list)
    intents: IntentLog = field(default_factory=IntentLog)
    deadline: float | None = None                            # 단계 실행 중에만: 전체 시간 상한(monotonic)
    interrupted: bool = False                                # 정리 중에 중단 요청이 있었다
    shared_account: bool = False                             # 팀(공유) 계정 — 계정 전체에 영향을 주는 자원(Resource Explorer 인덱스)은 만들지 않는다
    current: "StepResult | None" = None                      # 실행 중인 단계의 결과(실패해도 그때까지 잰 값을 보고서에 남기려고 쥐고 있다)

    def begin(self, name: str) -> "StepResult":
        self.current = StepResult(name)
        return self.current

    @property
    def prefix(self) -> str:
        return f"{NAME_PREFIX}-{self.run_id}"

    @property
    def az(self) -> str:
        return region_az(self.region)

    def tags(self) -> list[dict[str, str]]:
        return [{"Key": PURPOSE_TAG[0], "Value": PURPOSE_TAG[1]}, {"Key": RUN_TAG_KEY, "Value": self.run_id}]

    def tag_spec(self, resource_type: str) -> list[dict[str, Any]]:
        return [{"ResourceType": resource_type, "Tags": self.tags()}]

    def on_cleanup(self, label: str | Callable[[], str], fn: Callable[[], None]) -> None:
        self._cleanup.append((label, fn))

    def drop_cleanup(self, fn: Callable[[], None]) -> None:
        self._cleanup = [(label, f) for label, f in self._cleanup if f is not fn]

    def check_time(self) -> None:
        if self.deadline is not None and self.clock.monotonic() >= self.deadline:
            raise RunDeadline("전체 시간 상한(--max-minutes)에 닿았다 — 새로 만들지 않고 정리한다")

    def creating(self, kind: str, what: str, call: Callable[[], Any], extract: Callable[[Any], str], delete: Callable[[str], None]) -> str:
        """AWS가 ID를 정하는 생성. 의도 기록과 정리 등록을 **호출 전에** 끝내 둔다 — 호출·ID 추출·그 뒤 어디서 중단돼도 지우거나 「확인 필요」로 남는다."""
        self.check_time()
        iid = self.intents.open(kind, run_id=self.run_id, what=what)
        made: dict[str, str] = {}

        def cleanup() -> None:
            if "id" not in made:
                raise Leftover(f"만들어졌는지 모른다 — 태그 {RUN_TAG_KEY}={self.run_id}·접두어 {self.prefix}로 콘솔에서 확인")
            delete(made["id"])
            self.intents.close(iid, "정리 확인")
        self.on_cleanup(lambda: f"{what} {made['id']}" if "id" in made else f"생성 여부 확인 필요: {what}", cleanup)
        try:
            made["id"] = extract(call())
        except BaseException as exc:
            if _definitely_rejected(exc):
                self.drop_cleanup(cleanup)
                self.intents.close(iid, "AWS가 거절")
            raise
        self.intents.update(iid, resource=made["id"])
        return made["id"]

    def creating_named(self, kind: str, what: str, call: Callable[[], Any], delete: Callable[[], None]) -> Any:
        """이름을 우리가 정하는 생성. 응답이 없어도 이름으로 지울 수 있으므로 정리를 **호출 전에** 등록하고, 분명한 거절이면 거둔다."""
        self.check_time()
        iid = self.intents.open(kind, run_id=self.run_id, what=what)

        def cleanup() -> None:
            delete()
            self.intents.close(iid, "정리 확인")
        self.on_cleanup(what, cleanup)
        try:
            return call()
        except BaseException as exc:
            if _definitely_rejected(exc):
                self.drop_cleanup(cleanup)
                self.intents.close(iid, "AWS가 거절")
            raise

    def start_job(self, kind: str, what: str, call: Callable[[], dict[str, Any]], key: str, settle: Callable[[str], None], **info: Any) -> str:
        """비동기 작업 시작. 의도를 **먼저** 디스크에 쓰고 정리를 **호출 전에** 등록한다 — 대기 중에 시간 초과·중단이 나도 정리가 작업을 기다려 결과물을 지운다."""
        self.check_time()
        iid = self.intents.open(kind, run_id=self.run_id, **info)
        job: dict[str, str] = {}

        def cleanup() -> None:
            if "id" not in job:
                raise Leftover(f"작업이 시작됐는지 모른다 — 콘솔의 AWS Backup 작업 목록에서 실행 번호 {self.run_id}를 확인")
            settle(job["id"])
            self.intents.close(iid, "정리 확인")
        self.on_cleanup(lambda: f"{what} {job.get('id', '(작업 ID를 못 받음)')}", cleanup)
        try:
            job["id"] = call()[key]
        except BaseException as exc:
            if _definitely_rejected(exc):
                self.drop_cleanup(cleanup)
                self.intents.close(iid, "AWS가 거절")
            raise
        self.intents.update(iid, job_id=job["id"])
        return job["id"]

    def run_cleanup(self) -> list[str]:
        """등록의 반대 순서로 정리한다. 실패한 것의 이름을 돌려준다(남은 자원으로 보고한다). 정리 중 중단 요청은 적어 두고 남은 정리를 계속한다."""
        failed: list[str] = []
        while self._cleanup:
            label, fn = self._cleanup.pop()
            try:
                fn()
                self.log(f"정리: {label() if callable(label) else label}")
            except BaseException as exc:                      # 정리는 하나가 실패해도 나머지를 계속한다
                if isinstance(exc, ClientError):
                    why = _code(exc)
                elif isinstance(exc, Leftover):
                    why = mask_account(str(exc))
                else:
                    why = type(exc).__name__
                    self.interrupted = self.interrupted or not isinstance(exc, Exception)
                text = label() if callable(label) else label
                failed.append(f"{text} ({why})")
                self.log(f"정리 실패: {text} ({why})")
        return failed


def _code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "")


def _wait_gone(ctx: Ctx, exists: Callable[[], bool], what: str, timeout: float = 300.0) -> None:
    poll(lambda: not exists(), clock=ctx.clock, timeout=timeout, interval=5.0, what=what)


def _create_volume(ctx: Ctx, size: int = 1) -> str:
    ec2 = ctx.clients("ec2")
    vid = ctx.creating("volume", "볼륨", lambda: ec2.create_volume(AvailabilityZone=ctx.az, Size=size, VolumeType="gp3", TagSpecifications=ctx.tag_spec("volume")),
                       lambda r: r["VolumeId"], lambda v: _delete_volume(ctx, v))
    poll(lambda: ec2.describe_volumes(VolumeIds=[vid])["Volumes"][0]["State"] == "available", clock=ctx.clock, timeout=300, interval=5, what=f"볼륨 {vid} available")
    return vid


def _delete_volume(ctx: Ctx, vid: str) -> None:
    ec2 = ctx.clients("ec2")
    try:
        ec2.delete_volume(VolumeId=vid)
    except ClientError as exc:
        if _code(exc) == "InvalidVolume.NotFound":
            return
        raise


def _create_snapshot(ctx: Ctx, vid: str) -> tuple[str, float]:
    ec2 = ctx.clients("ec2")
    t0 = ctx.clock.monotonic()
    sid = ctx.creating("snapshot", "스냅샷", lambda: ec2.create_snapshot(VolumeId=vid, TagSpecifications=ctx.tag_spec("snapshot")),
                       lambda r: r["SnapshotId"], lambda x: _delete_snapshot(ctx, x))
    poll(lambda: ec2.describe_snapshots(SnapshotIds=[sid])["Snapshots"][0]["State"] == "completed", clock=ctx.clock, timeout=900, interval=10, what=f"스냅샷 {sid} completed")
    return sid, ctx.clock.monotonic() - t0


def _delete_snapshot(ctx: Ctx, sid: str) -> None:
    try:
        ctx.clients("ec2").delete_snapshot(SnapshotId=sid)
    except ClientError as exc:
        if _code(exc) == "InvalidSnapshot.NotFound":
            return
        raise


def _create_log_group(ctx: Ctx, name: str) -> None:
    logs = ctx.clients("logs")
    ctx.creating_named("log_group", f"로그 그룹 {name}", lambda: logs.create_log_group(logGroupName=name), lambda: _delete_log_group(ctx, name))


def _delete_log_group(ctx: Ctx, name: str) -> None:
    try:
        ctx.clients("logs").delete_log_group(logGroupName=name)
    except ClientError as exc:
        if _code(exc) == "ResourceNotFoundException":
            return
        raise


# ------------------------------------------------------------------ 1) Resource Explorer
EXPLORER_TYPES = ("ec2:volume", "ec2:snapshot", "logs:log-group")
EXPLORER_POLL_S = 5.0


def step_explorer(ctx: Ctx) -> StepResult:
    res = ctx.begin("explorer")
    rex = ctx.clients("resource-explorer-2")
    existing = any(ix.get("Region") == ctx.region for ix in rex.list_indexes().get("Indexes", []))
    if not existing and ctx.shared_account:                            # 아무것도 만들기 전에 멈춘다
        res.skipped = "공유(팀) 계정에는 Resource Explorer 인덱스를 만들지 않는다 — 이 리전에 인덱스가 없어 측정하지 않았다"
        return res
    if existing:                                                       # 처음부터 있던 인덱스는 그대로 쓴다 — 만들지도 지우지도 않고, 이번 실행의 보기·자원만 만들고 지운다
        res.metrics["index_existing"] = True
        res.notes.append("이 리전에 Resource Explorer 인덱스가 이미 있어 그대로 썼다(만들지도 지우지도 않음). 이번 실행이 만든 것은 보기와 시험 자원뿐이다.")
        poll(lambda: rex.get_index().get("State") == "ACTIVE", clock=ctx.clock, timeout=600, interval=10, what="기존 인덱스 ACTIVE")
    else:
        t0 = ctx.clock.monotonic()
        ctx.creating("explorer_index", "Resource Explorer 인덱스", rex.create_index, lambda r: r["Arn"], lambda arn: _delete_index(ctx, arn))     # 응답에서 받은 ARN만 지운다
        poll(lambda: rex.get_index().get("State") == "ACTIVE", clock=ctx.clock, timeout=600, interval=10, what="인덱스 ACTIVE")
        res.metrics["index_ready_s"] = round(ctx.clock.monotonic() - t0, 1)
    view = ctx.creating("explorer_view", f"Resource Explorer 보기 {ctx.prefix}-view",
                        lambda: rex.create_view(ViewName=f"{ctx.prefix}-view", Filters={"FilterString": ""}, IncludedProperties=[{"Name": "tags"}]),
                        lambda r: r["View"]["ViewArn"], lambda arn: rex.delete_view(ViewArn=arn))

    cloud = ctx.cloud_factory() if ctx.cloud_factory else None

    def visible(rtype: str, ident: str) -> bool:
        token = None
        while True:
            kw: dict[str, Any] = {"QueryString": f"resourcetype:{rtype}", "ViewArn": view, "MaxResults": 100}
            if token:
                kw["NextToken"] = token
            page = rex.search(**kw)
            if any(ident in r.get("Arn", "") for r in page.get("Resources", [])):
                return True
            token = page.get("NextToken")
            if not token:
                return False

    # 지연은 **각 자원의 만들기 호출이 돌아온 시각**부터 잰다. 만든 직후부터 조회를 돌린다(다른 자원의 생성·완료를 기다리면 그 시간이 지연에 섞인다).
    ec2 = ctx.clients("ec2")
    ids: dict[str, str] = {}
    born: dict[str, float] = {}
    seen: dict[str, float | None] = {t: None for t in EXPLORER_TYPES}
    ours: dict[str, float | None] = {t: None for t in EXPLORER_TYPES}
    checks: dict[str, int] = {t: 0 for t in EXPLORER_TYPES}
    first_hit: list[str] = []
    ours_first: list[str] = []
    ours_checks: dict[str, int] = {t: 0 for t in EXPLORER_TYPES}

    def made(rtype: str, ident: str) -> None:
        ids[rtype], born[rtype] = ident, ctx.clock.monotonic()

    vid = ctx.creating("volume", "볼륨", lambda: ec2.create_volume(AvailabilityZone=ctx.az, Size=1, VolumeType="gp3", TagSpecifications=ctx.tag_spec("volume")),
                       lambda r: r["VolumeId"], lambda v: _delete_volume(ctx, v))
    made("ec2:volume", vid)
    lg = f"/{ctx.prefix}/explorer"
    _create_log_group(ctx, lg)
    made("logs:log-group", lg)

    while True:
        if "ec2:snapshot" not in ids:
            if ec2.describe_volumes(VolumeIds=[vid])["Volumes"][0]["State"] == "available":
                sid = ctx.creating("snapshot", "스냅샷", lambda: ec2.create_snapshot(VolumeId=vid, TagSpecifications=ctx.tag_spec("snapshot")),
                                   lambda r: r["SnapshotId"], lambda x: _delete_snapshot(ctx, x))
                made("ec2:snapshot", sid)
            elif ctx.clock.monotonic() - born["ec2:volume"] >= 300:
                raise Timeout(f"볼륨 {vid} available: 300초 안에 끝나지 않았다")
        for rtype, ident in ids.items():
            if seen[rtype] is None:
                checks[rtype] += 1
                if visible(rtype, ident):
                    seen[rtype] = round(ctx.clock.monotonic() - born[rtype], 1)
                    if checks[rtype] == 1:
                        first_hit.append(rtype)
        waiting_ours = [t for t in ids if cloud is not None and ours[t] is None]
        if waiting_ours:
            t1 = ctx.clock.monotonic()
            found = {r.id for r in cloud.list_inventory(["volume", "snapshot", "log_group"])}
            res.metrics.setdefault("ours_list_s", round(ctx.clock.monotonic() - t1, 2))
            for rtype in waiting_ours:
                ours_checks[rtype] += 1
                if ids[rtype] in found:
                    ours[rtype] = round(ctx.clock.monotonic() - born[rtype], 1)
                    if ours_checks[rtype] == 1:
                        ours_first.append(rtype)
        res.metrics["explorer_visible_s"] = dict(seen)                # 중간에 실패해도 그때까지 잰 값이 남는다
        if cloud is not None:
            res.metrics["ours_visible_s"] = dict(ours)
        if len(ids) == len(EXPLORER_TYPES):
            if all(seen[t] is not None and (cloud is None or ours[t] is not None) for t in EXPLORER_TYPES):
                break
            if ctx.clock.monotonic() - born["ec2:snapshot"] >= 900:     # 마지막 자원을 만든 뒤 15분
                break
        ctx.clock.sleep(EXPLORER_POLL_S)

    res.metrics["poll_interval_s"] = EXPLORER_POLL_S
    res.metrics["explorer_missing"] = sorted(k for k, v in seen.items() if v is None)      # None = 15분 안에 안 보임(누락 후보)
    res.metrics["explorer_first_check"] = sorted(first_hit)           # 첫 조회에서 보인 유형 — 그 값은 지연이 아니라 상한이다
    if cloud is not None:
        res.metrics["ours_first_check"] = sorted(ours_first)
        res.metrics["ours_found"] = {t: ours[t] is not None for t in EXPLORER_TYPES}
    res.ok = True
    return res


def _delete_index(ctx: Ctx, arn: str) -> None:
    ctx.clients("resource-explorer-2").delete_index(Arn=arn)


# ------------------------------------------------------------------ 2) CloudFormation 삭제 뒤 남는 자원
def build_template(az: str, run_id: str) -> str:
    vol = lambda policy: {"Type": "AWS::EC2::Volume", **({"DeletionPolicy": policy} if policy else {}),
                          "Properties": {"AvailabilityZone": az, "Size": 1, "VolumeType": "gp3"}}
    return json.dumps({"AWSTemplateFormatVersion": "2010-09-09", "Description": f"server-guard tool comparison {run_id}",
                       "Resources": {"VolRetain": vol("Retain"), "VolSnapshot": vol("Snapshot"), "VolDelete": vol(None),
                                     "LogRetain": {"Type": "AWS::Logs::LogGroup", "DeletionPolicy": "Retain",
                                                   "Properties": {"LogGroupName": f"/{NAME_PREFIX}-{run_id}/cfn-retained"}}}},
                      ensure_ascii=False)


def _stack_exists(cf: Any, name: str) -> tuple[bool, str]:
    try:
        st = cf.describe_stacks(StackName=name)["Stacks"][0]["StackStatus"]
        return st != "DELETE_COMPLETE", st
    except ClientError as exc:
        if _code(exc) == "ValidationError":
            return False, "DELETE_COMPLETE"
        raise


def _stack_reason(cf: Any, name: str) -> str:
    """스택의 실패 이벤트 사유. **자원 단위 이벤트**(어느 자원이 왜 막혔는지)를 먼저, 스택 단위 요약 문장(「failed to delete: [..]」)은 뒤에 붙인다
    (실제 실행에서 최신 이벤트인 스택 요약이 맨 앞에 와서 진짜 사유가 가려졌다). 조회가 안 되면 빈 문자열."""
    try:
        events = cf.describe_stack_events(StackName=name)["StackEvents"]
    except ClientError:
        return ""
    failed = [e for e in events if str(e.get("ResourceStatus", "")).endswith("_FAILED") and e.get("ResourceStatusReason")]
    is_stack = lambda e: e.get("ResourceType") == "AWS::CloudFormation::Stack" or e.get("LogicalResourceId") == name
    ordered = [e for e in failed if not is_stack(e)] + [e for e in failed if is_stack(e)]
    seen: list[str] = []
    for e in ordered[:3]:
        line = f"{e.get('LogicalResourceId', '?')}: {str(e['ResourceStatusReason'])[:400]}"
        if line not in seen:
            seen.append(line)
    return " | ".join(seen)


def step_cfn_delete(ctx: Ctx) -> StepResult:
    res = ctx.begin("cfn_delete")
    cf, ec2, logs = ctx.clients("cloudformation"), ctx.clients("ec2"), ctx.clients("logs")
    name = f"{ctx.prefix}-stack"
    t0 = ctx.clock.monotonic()
    known: dict[str, str] = {}                                    # 스택이 만든 자원의 실제 ID — 스택이 사라진 뒤에도 남은 것을 지울 수 있게 쥐고 있는다
    ctx.creating_named("stack", f"스택 {name}과 그 자원", lambda: cf.create_stack(StackName=name, TemplateBody=build_template(ctx.az, ctx.run_id), Tags=ctx.tags()),
                       lambda: _force_delete_stack(ctx, name, known))
    status = poll(lambda: (lambda ex_st: ex_st[1] if ex_st[1].endswith(("_COMPLETE", "_FAILED")) else None)(_stack_exists(cf, name)),
                  clock=ctx.clock, timeout=600, interval=10, what="스택 생성")[0]
    res.metrics["stack_create_s"] = round(ctx.clock.monotonic() - t0, 1)
    if status != "CREATE_COMPLETE":
        raise RuntimeError(f"스택 생성이 {status}로 끝났다 — {_stack_reason(cf, name) or '사유를 읽지 못했다'}")
    phys = {r["LogicalResourceId"]: r.get("PhysicalResourceId", "") for r in cf.describe_stack_resources(StackName=name)["StackResources"]}
    known.update(phys)
    for lid in ("VolRetain", "VolSnapshot", "VolDelete"):
        ctx.on_cleanup(f"볼륨 {phys[lid]}({lid})", lambda v=phys[lid]: _delete_volume(ctx, v))
    log_name = phys["LogRetain"]
    ctx.on_cleanup(f"로그 그룹 {log_name}", lambda: _delete_log_group(ctx, log_name))

    t1 = ctx.clock.monotonic()
    cf.delete_stack(StackName=name)
    poll(lambda: (lambda ex_st: (not ex_st[0]) or ex_st[1] == "DELETE_FAILED")(_stack_exists(cf, name)), clock=ctx.clock, timeout=900, interval=10, what="스택 삭제")
    res.metrics["stack_delete_s"] = round(ctx.clock.monotonic() - t1, 1)
    if _stack_exists(cf, name) == (True, "DELETE_FAILED"):                        # 끝나지 않는 것이 아니라 막혀서 멈춘 것 — 사유를 보여 준다
        raise RuntimeError(f"스택 삭제가 DELETE_FAILED로 멈췄다 — {_stack_reason(cf, name) or '사유를 읽지 못했다'}")

    left: dict[str, Any] = {}
    for lid in ("VolRetain", "VolSnapshot", "VolDelete"):
        try:
            vols = ec2.describe_volumes(VolumeIds=[phys[lid]])["Volumes"]
        except ClientError as exc:
            if _code(exc) != "InvalidVolume.NotFound":
                raise
            vols = []
        left[f"volume_{lid}"] = bool(vols)
    snaps = ec2.describe_snapshots(Filters=[{"Name": "volume-id", "Values": [phys["VolSnapshot"]]}], OwnerIds=["self"])["Snapshots"]
    for s in snaps:
        ctx.on_cleanup(f"스냅샷 {s['SnapshotId']}", lambda sid=s["SnapshotId"]: _delete_snapshot(ctx, sid))
    left["snapshots_of_VolSnapshot"] = len(snaps)
    left["log_group_retained"] = bool(logs.describe_log_groups(logGroupNamePrefix=log_name).get("logGroups"))
    res.metrics["after_delete"] = left
    res.metrics["leftover_count"] = sum(1 for k, v in left.items() if k.startswith(("volume_", "log_")) and v) + left["snapshots_of_VolSnapshot"]
    res.metrics["leftover_storage_gib"] = sum(1 for k in ("volume_VolRetain", "volume_VolSnapshot", "volume_VolDelete") if left[k]) + sum(s.get("VolumeSize", 0) for s in snaps)

    cloud = ctx.cloud_factory() if ctx.cloud_factory else None
    if cloud is not None:
        leftover_ids = {phys["VolRetain"], log_name} | {s["SnapshotId"] for s in snaps}               # 실제로 남은 자원(이미 지워진 볼륨은 뺀다)
        res.metrics["ours_detect"] = _ours_detect(ctx, cloud, ids=leftover_ids, log_prefix=f"/{NAME_PREFIX}-{ctx.run_id}/")
    res.ok = True
    return res


def _force_delete_stack(ctx: Ctx, name: str, known: dict[str, str]) -> None:
    """스택을 지우고, 스택이 **남기는 것**(Retain 볼륨·로그 그룹, Snapshot 정책의 스냅샷)까지 지운다. 어느 시점에 중단됐어도 같은 결과여야 한다."""
    cf, ec2 = ctx.clients("cloudformation"), ctx.clients("ec2")

    def gather() -> None:
        try:
            for r in cf.describe_stack_resources(StackName=name)["StackResources"]:
                if r.get("PhysicalResourceId"):
                    known[r["LogicalResourceId"]] = r["PhysicalResourceId"]
        except ClientError as exc:
            if _code(exc) != "ValidationError":                   # 스택이 이미 없다
                raise

    problems: list[str] = []
    if _stack_exists(cf, name)[0]:
        gather()
        cf.delete_stack(StackName=name)

        def settled() -> str | None:
            exists, status = _stack_exists(cf, name)
            if not exists:
                return "gone"
            gather()
            return "failed" if status == "DELETE_FAILED" else None
        if poll(settled, clock=ctx.clock, timeout=900, interval=10, what="스택 삭제(정리)")[0] == "failed":
            problems.append(f"스택 {name}이 DELETE_FAILED")
    for lid in ("VolRetain", "VolSnapshot", "VolDelete"):
        if lid in known:
            try:
                _delete_volume(ctx, known[lid])
            except ClientError as exc:
                problems.append(f"볼륨 {known[lid]} {_code(exc)}")
    if "VolSnapshot" in known:
        for snap in ec2.describe_snapshots(Filters=[{"Name": "volume-id", "Values": [known["VolSnapshot"]]}], OwnerIds=["self"])["Snapshots"]:
            try:
                _delete_snapshot(ctx, snap["SnapshotId"])
            except ClientError as exc:
                problems.append(f"스냅샷 {snap['SnapshotId']} {_code(exc)}")
    log_name = f"/{NAME_PREFIX}-{ctx.run_id}/cfn-retained"
    try:
        _delete_log_group(ctx, log_name)
    except ClientError as exc:
        problems.append(f"로그 그룹 {log_name} {_code(exc)}")
    if problems:
        raise Leftover(", ".join(problems))


def _ours_detect(ctx: Ctx, cloud: Any, *, ids: set[str], log_prefix: str) -> dict[str, Any]:
    """우리 잔존물 탐지 규칙(`detectors.find_leftovers`)을 남은 자원에 돌린다. 기본값과 시험용 완화값(7일 → 0일, 접두어 → 이번 실행 것) 둘 다."""
    from .detectors import find_leftovers

    class Restricted:                                              # 이 시험 계정에는 역할이 없어도 되도록 role 조회는 뺀다(권한을 늘리지 않는다)
        def list_inventory(self, kinds=None):
            return cloud.list_inventory([k for k in (kinds or ["log_group", "volume"]) if k != "role"])
    now = datetime.now(timezone.utc)
    out: dict[str, Any] = {}
    for label, kw in (("default", {}), ("relaxed", {"volume_min_age": timedelta(0), "log_prefixes": (log_prefix,)})):
        t = ctx.clock.monotonic()
        found = find_leftovers(Restricted(), now, set(), **kw)
        out[label] = {"flagged": sorted(f.resource_id for f in found if f.resource_id in ids), "seconds": round(ctx.clock.monotonic() - t, 2)}
        out[label]["recall"] = f"{len(out[label]['flagged'])}/{len(ids)}"                                 # 우리 규칙은 스냅샷을 잔존물로 보지 않으므로 최대 (전체 − 스냅샷 수)/전체다
    return out


# ------------------------------------------------------------------ 3) AWS Backup 복원 vs 우리 복원 검사
def step_backup_restore(ctx: Ctx) -> StepResult:
    res = ctx.begin("backup_restore")
    if not _ROLE_ARN.fullmatch(ctx.backup_role_arn or ""):
        raise SessionConfigError(f"{ENV_BACKUP_ROLE_ARN}(AWS Backup 서비스 역할 ARN)이 필요하다")
    ec2, backup = ctx.clients("ec2"), ctx.clients("backup")
    vid = _create_volume(ctx)
    vault = f"{ctx.prefix}-vault"
    ctx.creating_named("backup_vault", f"백업 금고 {vault}", lambda: backup.create_backup_vault(BackupVaultName=vault), lambda: _delete_vault(ctx, vault))
    arn = f"arn:aws:ec2:{ctx.region}:{ctx.account}:volume/{vid}"

    t0 = ctx.clock.monotonic()
    job = ctx.start_job("backup_job", "백업 작업과 복구 지점", lambda: backup.start_backup_job(BackupVaultName=vault, ResourceArn=arn, IamRoleArn=ctx.backup_role_arn,
                                                                                    IdempotencyToken=ctx.run_id),
                        "BackupJobId", lambda j: _settle_backup(ctx, vault, j), vault=vault, token=ctx.run_id)
    desc = poll(lambda: _final(backup.describe_backup_job(BackupJobId=job), "State"), clock=ctx.clock, timeout=1800, interval=15, what="백업 작업")[0]
    res.metrics["aws_backup_job_s"] = round(ctx.clock.monotonic() - t0, 1)
    if desc["State"] != "COMPLETED":
        raise RuntimeError(f"백업 작업이 {desc['State']}로 끝났다")
    rp = desc["RecoveryPointArn"]

    meta = backup.get_recovery_point_restore_metadata(BackupVaultName=vault, RecoveryPointArn=rp)
    md = dict(meta.get("RestoreMetadata", {}))
    md["availabilityZone"] = ctx.az
    t1 = ctx.clock.monotonic()
    rj = ctx.start_job("restore_job", "복원 작업과 복원된 볼륨", lambda: backup.start_restore_job(RecoveryPointArn=rp, Metadata=md, IamRoleArn=ctx.backup_role_arn,
                                                                                     ResourceType=meta.get("ResourceType", "EBS"), IdempotencyToken=f"r{ctx.run_id}"),
                       "RestoreJobId", lambda j: _settle_restore(ctx, j), vault=vault, token=f"r{ctx.run_id}")
    rdesc = poll(lambda: _final(backup.describe_restore_job(RestoreJobId=rj), "Status"), clock=ctx.clock, timeout=1800, interval=15, what="복원 작업")[0]
    res.metrics["aws_restore_job_s"] = round(ctx.clock.monotonic() - t1, 1)
    if rdesc["Status"] != "COMPLETED":
        raise RuntimeError(f"복원 작업이 {rdesc['Status']}로 끝났다")
    restored = rdesc.get("CreatedResourceArn", "").rsplit("/", 1)[-1]
    if restored:
        ec2.create_tags(Resources=[restored], Tags=ctx.tags())
    res.metrics["aws_total_s"] = round(res.metrics["aws_backup_job_s"] + res.metrics["aws_restore_job_s"], 1)

    cloud = ctx.cloud_factory() if ctx.cloud_factory else None
    if cloud is not None:
        own = _create_volume(ctx)                                              # 우리 쪽은 **따로 새로 만든 볼륨**에서 잰다: AWS Backup이 이미 스냅샷을 뜬 볼륨이면 EBS 증분 스냅샷이라 우리가 유리하다
        sid, snap_s = _create_snapshot(ctx, own)                               # 우리 방식: 스냅샷 → 복원 검사
        res.metrics["ours_snapshot_s"] = round(snap_s, 1)
        _record_restore_check(ctx, sid)                                        # 의도 기록·정리 등록을 호출 **전에**: 검사 안에서 중단·종료돼도 남는다
        t2 = ctx.clock.monotonic()
        task = cloud.start_restore_check(sid)
        verdict = cloud.restore_check_status(task)
        res.metrics["ours_check_verdict_s"] = round(ctx.clock.monotonic() - t2, 2)
        res.metrics["ours_check_verdict"] = f"{verdict.status}/{verdict.level}"
        res.metrics["ours_check_reason"] = verdict.reason                      # 실패 사유(AWS 오류 코드)도 남긴다 — 구현이 삼킨 오류가 보이도록
        swept = _sweep_restore_check(ctx, sid)                                 # 구현은 삭제에 실패하면 볼륨 ID를 버린다 — 스냅샷으로 찾아 지운다
        if swept:
            res.notes.append(f"복원 검사 뒤에도 보인 임시 볼륨을 하네스가 지웠다: {', '.join(swept)}")
        if verdict.status != "SUCCEEDED":
            raise RuntimeError(f"우리 복원 검사가 {verdict.status}({verdict.reason})로 끝났다")
        t3 = ctx.clock.monotonic()                                             # 같은 깊이로 맞추려고: 스냅샷에서 볼륨을 만들어 available까지 기다린다
        v2 = ctx.creating("volume", "검사용 볼륨", lambda: ec2.create_volume(SnapshotId=sid, AvailabilityZone=ctx.az, TagSpecifications=ctx.tag_spec("volume")),
                          lambda r: r["VolumeId"], lambda v: _delete_volume(ctx, v))
        poll(lambda: ec2.describe_volumes(VolumeIds=[v2])["Volumes"][0]["State"] == "available", clock=ctx.clock, timeout=600, interval=5, what="검사용 볼륨 available")
        res.metrics["ours_restore_available_s"] = round(ctx.clock.monotonic() - t3, 1)
        res.metrics["ours_total_s"] = round(snap_s + res.metrics["ours_restore_available_s"], 1)
    res.ok = True
    return res


def _final(desc: dict[str, Any], key: str) -> dict[str, Any] | None:
    return desc if desc.get(key) in ("COMPLETED", "FAILED", "ABORTED", "EXPIRED") else None


def _delete_recovery_points(ctx: Ctx, vault: str) -> None:
    backup = ctx.clients("backup")
    for rp in backup.list_recovery_points_by_backup_vault(BackupVaultName=vault).get("RecoveryPoints", []):
        backup.delete_recovery_point(BackupVaultName=vault, RecoveryPointArn=rp["RecoveryPointArn"])
    poll(lambda: not backup.list_recovery_points_by_backup_vault(BackupVaultName=vault).get("RecoveryPoints"), clock=ctx.clock, timeout=900, interval=15, what="복구 지점 삭제")


def _delete_vault(ctx: Ctx, vault: str) -> None:
    try:
        ctx.clients("backup").delete_backup_vault(BackupVaultName=vault)
    except ClientError as exc:
        if _code(exc) != "ResourceNotFoundException":
            raise


def _settle_backup(ctx: Ctx, vault: str, job: str) -> None:
    """백업 작업이 끝날 때까지 기다린 뒤 금고의 복구 지점을 지운다(도는 중에 지우면 나중에 생긴다)."""
    backup = ctx.clients("backup")
    poll(lambda: _final(backup.describe_backup_job(BackupJobId=job), "State"), clock=ctx.clock, timeout=900, interval=15, what="백업 작업 종료(정리)")
    _delete_recovery_points(ctx, vault)


def _settle_restore(ctx: Ctx, job: str) -> None:
    """복원 작업이 끝날 때까지 기다린 뒤 만든 볼륨에 태그를 붙여 지운다(복원 볼륨에는 태그가 없고, 태그 없이는 지울 권한이 없다)."""
    backup, ec2 = ctx.clients("backup"), ctx.clients("ec2")
    desc = poll(lambda: _final(backup.describe_restore_job(RestoreJobId=job), "Status"), clock=ctx.clock, timeout=900, interval=15, what="복원 작업 종료(정리)")[0]
    vid = desc.get("CreatedResourceArn", "").rsplit("/", 1)[-1]
    if not vid:
        if desc["Status"] == "COMPLETED":
            raise Leftover("복원은 끝났는데 만든 자원의 ARN이 없다")
        return
    try:
        ec2.create_tags(Resources=[vid], Tags=ctx.tags())
        _delete_volume(ctx, vid)
    except ClientError as exc:
        if _code(exc) != "InvalidVolume.NotFound":
            raise Leftover(f"볼륨 {vid} {_code(exc)}") from exc


def _record_restore_check(ctx: Ctx, sid: str) -> None:
    """복원 검사는 구현(`Boto3Cloud`) 안에서 임시 볼륨을 만든다 — 그 볼륨은 스냅샷 ID로만 찾을 수 있다."""
    ctx.creating_named("restore_check", f"복원 검사 임시 볼륨(스냅샷 {sid}, 태그 purpose=restore-check)", lambda: None, lambda: _sweep_restore_check(ctx, sid))


def _sweep_restore_check(ctx: Ctx, sid: str) -> list[str]:
    """우리 스냅샷에서 복원 검사가 만든 임시 볼륨 중 아직 남은 것을 지운다. 지운 ID를 돌려주고, 못 지우면 ID를 담아 올린다."""
    ec2 = ctx.clients("ec2")

    def alive() -> list[str]:
        found = ec2.describe_volumes(Filters=[{"Name": "snapshot-id", "Values": [sid]}, {"Name": "tag:purpose", "Values": ["restore-check"]}])["Volumes"]
        return [v["VolumeId"] for v in found if v.get("State") != "deleting"]
    found = alive()
    stuck: list[str] = []
    for vid in found:
        try:
            _delete_volume(ctx, vid)
        except ClientError as exc:
            if vid in alive():                                     # 조회가 늦게 갱신된 것(이미 삭제 중)이면 문제가 아니다
                stuck.append(f"볼륨 {vid} {_code(exc)}")
    if stuck:
        raise Leftover(", ".join(stuck))
    return found


# ------------------------------------------------------------------ 4) CloudWatch 알람 중지 vs 우리 중지
def step_alarm_stop(ctx: Ctx) -> StepResult:
    res = ctx.begin("alarm_stop")
    ec2, cw, ssm = ctx.clients("ec2"), ctx.clients("cloudwatch"), ctx.clients("ssm")
    image = ssm.get_parameter(Name=AL2023_PARAM)["Parameter"]["Value"]
    t0 = ctx.clock.monotonic()
    iid = ctx.creating("instance", "서버", lambda: ec2.run_instances(
        ImageId=image, InstanceType="t3.micro", MinCount=1, MaxCount=1, MetadataOptions={"HttpTokens": "required"},
        InstanceInitiatedShutdownBehavior="stop", TagSpecifications=ctx.tag_spec("instance") + ctx.tag_spec("volume")),
        lambda r: r["Instances"][0]["InstanceId"], lambda x: _terminate(ctx, x))
    poll(lambda: _state(ec2, iid) == "running", clock=ctx.clock, timeout=600, interval=10, what="서버 running")
    res.metrics["instance_running_s"] = round(ctx.clock.monotonic() - t0, 1)

    alarm = f"{ctx.prefix}-idle"
    t1 = ctx.clock.monotonic()
    ctx.creating_named("alarm", f"알람 {alarm}", lambda: cw.put_metric_alarm(
        AlarmName=alarm, Namespace="AWS/EC2", MetricName="CPUUtilization", Dimensions=[{"Name": "InstanceId", "Value": iid}],
        Statistic="Average", Period=300, EvaluationPeriods=1, Threshold=50.0, ComparisonOperator="LessThanThreshold",
        TreatMissingData="notBreaching", AlarmActions=[f"arn:aws:automate:{ctx.region}:ec2:stop"]), lambda: _delete_alarm(ctx, alarm))
    poll(lambda: cw.describe_alarms(AlarmNames=[alarm])["MetricAlarms"][0]["StateValue"] == "ALARM", clock=ctx.clock, timeout=1200, interval=15, what="알람 ALARM")
    t_alarm = ctx.clock.monotonic()
    res.metrics["alarm_fire_s"] = round(t_alarm - t1, 1)
    poll(lambda: _state(ec2, iid) == "stopped", clock=ctx.clock, timeout=600, interval=15, what="서버 stopped")
    res.metrics["alarm_to_stopped_s"] = round(ctx.clock.monotonic() - t_alarm, 1)
    res.metrics["alarm_total_s"] = round(ctx.clock.monotonic() - t1, 1)
    cw.delete_alarms(AlarmNames=[alarm])                                      # 우리 쪽 측정 전에 알람부터 지운다(다시 켜자마자 중지되지 않게)

    cloud = ctx.cloud_factory() if ctx.cloud_factory else None
    if cloud is not None:
        ctx.check_time()
        ec2.start_instances(InstanceIds=[iid])
        poll(lambda: _state(ec2, iid) == "running", clock=ctx.clock, timeout=600, interval=10, what="서버 running(재시작)")
        t2 = ctx.clock.monotonic()
        cloud.stop(iid)
        res.metrics["ours_call_s"] = round(ctx.clock.monotonic() - t2, 2)
        poll(lambda: _state(ec2, iid) == "stopped", clock=ctx.clock, timeout=600, interval=5, what="서버 stopped(우리 호출)")
        res.metrics["ours_stop_s"] = round(ctx.clock.monotonic() - t2, 1)
    res.ok = True
    return res


def _delete_alarm(ctx: Ctx, name: str) -> None:
    try:
        ctx.clients("cloudwatch").delete_alarms(AlarmNames=[name])
    except ClientError as exc:
        if _code(exc) != "ResourceNotFound":
            raise


def _state(ec2: Any, iid: str) -> str:
    return ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]


def _terminate(ctx: Ctx, iid: str) -> None:
    ec2 = ctx.clients("ec2")
    ec2.terminate_instances(InstanceIds=[iid])
    poll(lambda: _state(ec2, iid) == "terminated", clock=ctx.clock, timeout=600, interval=10, what="서버 terminated")


RUNNERS: dict[str, Callable[[Ctx], StepResult]] = {"explorer": step_explorer, "cfn_delete": step_cfn_delete, "backup_restore": step_backup_restore, "alarm_stop": step_alarm_stop}


# ------------------------------------------------------------------ 실행·보고
def _bounded(base: Clock, deadline: float) -> Clock:
    """전체 시간 상한을 넘겨 기다리지 않는 시계 — 단계의 모든 대기가 이 시계로 잔다."""
    def sleep(seconds: float) -> None:
        remaining = deadline - base.monotonic()
        if remaining <= 0:
            raise RunDeadline("전체 시간 상한(--max-minutes)에 닿았다 — 대기를 멈추고 정리한다")
        base.sleep(min(seconds, remaining))
    return Clock(monotonic=base.monotonic, sleep=sleep)


def run_steps(ctx: Ctx, steps: Iterable[str], *, guard: ActionGuard | None = None, confirm: Callable[[str, StepPlan], None] | None = None,
              max_seconds: float = 5400.0, before_step: Callable[[], None] | None = None) -> list[StepResult]:
    """읽기·소액부터 차례로 실행한다. 단계마다 확인(`confirm`)을 받고, 한 단계라도 실패하면 정리하고 그 뒤는 하지 않는다. 끝에 남은 자원을 `leftovers`로 보고한다.
    `before_step`은 단계를 시작하기 전에 부른다(임시 자격 만료 임박 확인) — `SessionExpired`면 그 단계부터 실행하지 않고 새 세션으로 다시 하라고 알린다.
    Ctrl-C 같은 중단도 만든 것을 정리한 뒤 다시 올린다."""
    results: list[StepResult] = []
    started = ctx.clock.monotonic()
    for name in steps:
        plan = PLANS[name]
        if ctx.clock.monotonic() - started >= max_seconds:
            results.append(StepResult(name, skipped="전체 시간 상한(--max-minutes)에 닿아 실행하지 않았다"))
            continue
        if before_step:
            try:
                before_step()
            except SessionExpired as exc:
                results.append(StepResult(name, skipped=f"임시 자격이 곧 만료되어 시작하지 않았다(새 MFA 세션으로 다시 실행) — {exc}"))
                ctx.log(f"{name}: 임시 자격 만료 임박 — 시작하지 않는다")
                break
        if confirm:
            confirm(name, plan)
        if guard:
            guard.set_step(name)
        ctx.log(f"== {name} 시작 ==")
        ctx.current = None
        try:
            base = ctx.clock
            ctx.deadline = started + max_seconds
            ctx.clock = _bounded(base, ctx.deadline)
            try:
                r = RUNNERS[name](ctx)
            finally:                                               # 정리는 상한 없이 원래 시계로
                ctx.clock, ctx.deadline = base, None
        except Exception as exc:
            part = ctx.current if ctx.current is not None and ctx.current.name == name else StepResult(name)
            part.ok, part.error = False, mask_account(f"{type(exc).__name__}: {str(exc)[:700]}")                # 거부된 동작·자원이 보이도록 충분히 길게 둔다
            if part.metrics:
                part.notes.append("이 단계는 실패했다 — 위 측정값은 실패 전까지 잰 부분 값이다")
            r = part
        except BaseException:                                      # Ctrl-C 등: 만든 것을 정리하고 중단을 그대로 올린다
            left = ctx.run_cleanup()
            ctx.log("중단됨 — 정리를 시도했다" + (f"; 남은 자원: {', '.join(left)}" if left else "; 남은 자원 없음"))
            raise
        r.leftovers = ctx.run_cleanup()
        results.append(r)
        if ctx.interrupted:
            ctx.log("정리 중 중단 요청 — 남은 자원: " + (", ".join(r.leftovers) or "없음"))
            raise KeyboardInterrupt
        if not r.ok and not r.skipped:
            ctx.log(f"{name} 실패 — 이후 단계는 실행하지 않는다")
            break
    if guard:
        guard.set_step(None)
    return results


ACCOUNT_LABELS = {"personal": "소유자 개인 계정", "team": "팀 시험 계정"}


def report_markdown(results: list[StepResult], *, region: str, started: datetime, run_id: str, account: str = "personal") -> str:
    lines = [f"# L2 도구 비교 시험 — 실제 AWS({ACCOUNT_LABELS[account]}, {region}) 실행 {started:%Y-%m-%d %H:%M}(UTC)", "",
             f"실행 번호 `{run_id}`. 키·계정 번호는 기록하지 않았다. 아래 값은 **1회 실행**이며 반복·다른 리전은 확인하지 않았다 ⬜.", "",
             "| 단계 | 결과 | 남은 자원 |", "|---|---|---|"]
    for r in results:
        state = "건너뜀: " + r.skipped if r.skipped else ("✅" if r.ok else f"❌ {r.error}")
        lines.append(f"| {r.name} | {state} | {', '.join(r.leftovers) or '없음 ✅'} |")
    for r in results:
        if r.metrics:
            lines += ["", f"## {r.name} 측정", "```json", json.dumps(r.metrics, ensure_ascii=False, indent=2, sort_keys=True), "```"]
        lines += [f"- {n}" for n in r.notes]
    lines += ["", "표기: 폴링 간격이 해상도이다(15초 단위 값은 ±15초). 우리 쪽 시간은 승인 대기를 뺀 기계 지연이다."]
    return "\n".join(lines) + "\n"


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="도구 비교 시험(드라이런이 기본)")
    ap.add_argument("--steps", default=",".join(STEPS), help=f"쉼표로 구분한 단계(기본 전부): {', '.join(STEPS)}")
    ap.add_argument("--account", choices=sorted(ACCOUNT_LABELS), help="실제 실행에 필수: 설정 계정의 종류. 보고서에 적고, 저장소 밖 승인 팀 계정 번호 파일과 대조한다")
    ap.add_argument("--approve", action="store_true", help="실제 AWS 실행(소유자 승인·MFA 코드 입력 필요). 없으면 드라이런")
    ap.add_argument("--out-dir", default="results")
    ap.add_argument("--max-minutes", type=int, default=90, help="전체 시간 상한 — 넘으면 측정 대기와 새 생성을 멈춘다(정리는 끝까지 하므로 더 걸릴 수 있다)")
    ap.add_argument("--ack-open-intents", action="store_true", help="이전 실행이 남긴 열린 의도 기록을 콘솔에서 확인·정리했다 — 기록을 닫고 진행")
    return ap


def main(argv: list[str] | None = None, *, session_factory: Callable[..., Any] | None = None, confirm: Callable[[str, StepPlan], None] | None = None,
         clock: Clock | None = None, env: dict[str, str] | None = None) -> int:
    args = _parser().parse_args(argv)
    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    bad = [s for s in steps if s not in PLANS]
    if bad or not steps:
        print(f"알 수 없는 단계: {bad or '(없음)'}")
        return 2
    steps = [s for s in STEPS if s in steps]                         # 항상 읽기·소액 → 변경 순서
    env = os.environ if env is None else env
    if not args.approve:
        print(render_plan(steps))
        print(f"필요한 설정(실제 실행 시): {ENV_ALLOW_COMPARE}=1(소유자 승인 뒤), SERVER_GUARD_COMPARE_ROLE_ARN, {ENV_BACKUP_ROLE_ARN}, "
              "SERVER_GUARD_MFA_SERIAL, SERVER_GUARD_ACCOUNT_ID, SERVER_GUARD_AWS_PROFILE — 실제 실행은 `--approve --account personal|team`을 붙인다. (AWS 호출 없음)")
        return 0
    if not args.account:
        print("시작하지 않는다(AWS 호출 없음): --account personal 또는 --account team을 붙인다(보고서 표기와 계정 대조에 쓴다)")
        return 2
    try:
        _check_account_kind(args.account, env)                    # MFA 코드를 묻기 전, AWS를 부르기 전에
    except SessionConfigError as exc:
        print(f"시작하지 않는다(AWS 호출 없음): {exc}")
        return 2
    lock = _lock_run(Path(args.out_dir))                          # 같은 결과 폴더의 실행은 하나만 — 의도 기록을 서로 닫거나 남의 자원을 만지지 않게
    if lock is None:
        print("시작하지 않는다(AWS 호출 없음): 같은 결과 폴더에서 다른 실행이 진행 중이다")
        return 3
    try:
        return _approved_run(args, steps, env, session_factory=session_factory, confirm=confirm, clock=clock)
    finally:
        lock.close()


ENV_TEAM_APPROVAL = "SERVER_GUARD_TEAM_COMPARE_APPROVAL_FILE"       # 팀 계정 비교 시험 승인 파일(저장소 밖) — 기본 ~/.config/server-guard/team_compare_approval.json
TEAM_DECISION = "D-086"
TEAM_MAX_STARTS = 5                                                 # D-086: 총 3회 + 실패 재시도 최대 2회. 코드는 「시작 횟수」로 막는다(재시도 구분은 사람이)
TEAM_LEDGER = "team_compare_ledger.jsonl"                           # 승인 파일과 같은 폴더 — 결과 폴더를 바꿔도 같은 원장


def _team_approval(env: Any, account: str) -> tuple[int, Path]:
    """승인 파일의 (허용 시작 횟수, 원장 경로). 없거나 읽지 못하거나 내용이 맞지 않으면 예외. 계정 번호는 메시지에 싣지 않는다."""
    path = Path(env.get(ENV_TEAM_APPROVAL) or os.environ.get(ENV_TEAM_APPROVAL) or Path.home() / ".config/server-guard/team_compare_approval.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        decision, approved_account, by, starts = data["decision"], data["account"], data["approved_by"], data["max_starts"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SessionConfigError(f"팀 계정 승인 파일을 읽지 못했다({type(exc).__name__}) — {ENV_TEAM_APPROVAL} 또는 ~/.config/server-guard/team_compare_approval.json (계획 문서 10절)") from None
    if decision != TEAM_DECISION or approved_account != account or not (isinstance(by, str) and by.strip()):
        raise SessionConfigError(f"팀 계정 승인 파일의 내용이 맞지 않다 — decision은 {TEAM_DECISION}, account는 설정 계정, approved_by(승인한 사람)가 있어야 한다")
    if type(starts) is not int or not 1 <= starts <= TEAM_MAX_STARTS:
        raise SessionConfigError(f"팀 계정 승인 파일의 max_starts는 1~{TEAM_MAX_STARTS}의 정수여야 한다({TEAM_DECISION}의 승인 상한)")
    return starts, path.parent / TEAM_LEDGER


class TeamRunLedger:
    """팀 계정 실행의 내구성 있는 원장. **세션을 만들기 전에** 시작 한 칸을 쓰고, 실행하는 동안 파일 잠금을 쥔다(다른 결과 폴더·다른 프로세스도 겹치지 않는다).
    세션을 만들지 못한 시작(AWS 자원 없음)만 되돌린다. 계정 번호는 쓰지 않는다."""

    def __init__(self, handle: Any, run_id: str, number: int, limit: int):
        self.handle, self.run_id, self.number, self.limit = handle, run_id, number, limit
        self.broken = False                                           # 한 번이라도 못 썼으면 이 실행은 끝까지 고장으로 본다

    @classmethod
    def reserve(cls, env: Any, account: str, run_id: str) -> "TeamRunLedger":
        import fcntl
        limit, path = _team_approval(env, account)
        try:
            handle = path.open("a+", encoding="utf-8")
        except OSError as exc:
            raise SessionConfigError(f"팀 계정 실행 원장을 열지 못했다({type(exc).__name__})") from None
        try:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SessionConfigError("다른 팀 계정 실행이 진행 중이다") from None
            try:
                handle.seek(0)
                events = [json.loads(line)["event"] for line in handle.read().splitlines() if line.strip()]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise SessionConfigError(f"팀 계정 실행 원장을 읽지 못해 몇 번 실행했는지 알 수 없다({type(exc).__name__}) — {path}을 확인한다") from None
            used = events.count("start") - events.count("released")
            if used >= limit:
                raise SessionConfigError(f"팀 계정 실행 상한({limit}회 시작)에 닿았다 — 더 실행하려면 새 승인이 필요하다")
            ledger = cls(handle, run_id, used + 1, limit)
            try:
                ledger._write("start")
            except (OSError, ValueError) as exc:
                raise SessionConfigError(f"팀 계정 실행 원장에 쓰지 못했다({type(exc).__name__}) — {path}을 확인한다") from None
        except BaseException:
            with contextlib.suppress(OSError):
                handle.close()
            raise
        return ledger

    def _write(self, event: str, **info: Any) -> None:
        self.handle.write(json.dumps({"event": event, "run": self.run_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **info}, ensure_ascii=False) + "\n")
        self.handle.flush()
        os.fsync(self.handle.fileno())

    def record_call(self, action: str) -> bool:
        """AWS에 보내기 **전에** 호출 한 줄을 디스크에 쓴다. 프로세스가 죽거나 마지막 줄을 못 써도 무엇을 불렀는지 남는다. 못 쓰면 False."""
        try:
            self._write("call", action=action)
            return True
        except (OSError, ValueError) as exc:
            if not self.broken:
                print(f"⚠️ 실행 원장에 쓰지 못했다({type(exc).__name__}) — 새로 만들거나 켜는 호출은 막고 조회·정리만 보낸다")
            self.broken = True
            return False

    def close(self, event: str, **info: Any) -> None:
        try:
            self._write(event, **info)
        finally:
            self.handle.close()


def _check_account_kind(kind: str, env: Any) -> None:
    """선언한 계정 종류가 설정 계정(`SERVER_GUARD_ACCOUNT_ID`)과 맞아야 한다 — 결과가 다른 계정의 것으로 적히지 않게.
    team = 승인 팀 계정 번호 파일과 정확히 같아야 한다. personal = 그 파일의 계정이면 안 된다. 세션은 맡은 역할의 계정이 설정 계정과 같은지 따로 확인한다."""
    configured = str(env.get(ENV_ACCOUNT, "")).strip()
    if kind == "team":
        require_approved_team_account(configured, env)
        return
    team = read_approved_team_account(env)                          # 파일이 없거나 깨졌으면 개인 계정이라고 단정하지 않고 멈춘다
    if not re.fullmatch(r"[0-9]{12}", configured):
        raise SessionConfigError("설정 계정(SERVER_GUARD_ACCOUNT_ID)이 없거나 형식이 틀려 개인 계정인지 확인할 수 없다")
    if configured == team:
        raise SessionConfigError("--account personal인데 설정 계정이 승인된 팀 계정이다 — 설정을 확인하거나 --account team을 쓴다")


def _lock_run(out_dir: Path) -> Any:
    """결과 폴더의 실행 잠금(프로세스가 죽으면 운영체제가 푼다). 이미 잡혀 있으면 None."""
    import fcntl                                                   # 유닉스 전용 — 실제 실행 경로에서만 부른다
    out_dir.mkdir(parents=True, exist_ok=True)
    handle = (out_dir / LOCK_FILE).open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _approved_run(args: argparse.Namespace, steps: list[str], env: Any, *, session_factory: Callable[..., Any] | None,
                  confirm: Callable[[str, StepPlan], None] | None, clock: Clock | None) -> int:
    journal = Path(args.out_dir) / INTENT_FILE                    # 이전 실행이 만든 것이 모두 정리됐는지부터 본다(세션을 만들기 전)
    try:
        pending = IntentLog.read_open(journal)
    except IntentLogError as exc:
        print(f"시작하지 않는다(AWS 호출 없음): {exc} — 콘솔의 AWS Backup 작업·EBS 볼륨을 확인한 뒤 파일을 옮긴다")
        return 3
    if pending:
        for item in pending:
            known = item.get("resource") or item.get("job_id") or item.get("snapshot") or "(ID 못 받음)"
            extra = "".join(f" {k} {item[k]}" for k in ("what", "vault", "token") if item.get(k))
            print(f"정리가 확인되지 않은 것: {item.get('kind')} 실행 번호 {item.get('run_id')} ID {known}{extra}")
        if not args.ack_open_intents:
            print(f"시작하지 않는다(AWS 호출 없음): 위 자원·AWS Backup 작업을 콘솔에서 확인해 정리한 뒤(태그 {RUN_TAG_KEY}·접두어 {NAME_PREFIX}-) --ack-open-intents를 붙여 다시 실행한다")
            return 3
        for item in pending:
            IntentLog(journal).close(item["id"], "소유자 확인(--ack-open-intents)")
    run_id = secrets.token_hex(4)
    ledger: TeamRunLedger | None = None
    if args.account == "team":                                    # 승인 파일 확인·실행 한 칸 예약을 **세션(MFA) 전에**
        try:
            ledger = TeamRunLedger.reserve(env, str(env.get(ENV_ACCOUNT, "")).strip(), run_id)
        except SessionConfigError as exc:
            print(f"시작하지 않는다(AWS 호출 없음): {exc}")
            return 2
    # 세션이 생기기 전에는 AWS 자원을 만들 수 없다 — 그 전에 어떻게 실패해도 시작 칸을 되돌린다. 세션이 생긴 뒤에는 어떻게 끝나도 호출 집계를 남긴다
    state: dict[str, Any] = {"event": "released", "outcome": "세션을 만들지 못함", "calls": {}}
    rc, recorded = 1, True
    try:
        rc = _run_session(args, steps, env, journal, run_id, ledger, state, session_factory=session_factory, confirm=confirm, clock=clock)
    finally:
        if ledger is not None:
            recorded = _close_ledger(ledger, state)
    return rc if recorded or rc != 0 else 1


def _close_ledger(ledger: TeamRunLedger, state: dict[str, Any]) -> bool:
    """원장의 마지막 줄을 쓴다. 이 실행에서 한 번이라도 못 썼으면 호출 집계를 화면에 남기고 False."""
    event = state.pop("event")
    if ledger.broken:
        state["ledger_incomplete"] = True
    try:
        ledger.close(event, **state)
    except (OSError, ValueError):
        ledger.broken = True
    if not ledger.broken:
        return True
    print(f"⚠️ 실행 원장의 기록이 빠졌을 수 있다 — 아래 호출 집계를 따로 보관하고 원장 파일을 확인한다: {json.dumps(state.get('calls', {}), ensure_ascii=False)}")
    return False


def _run_session(args: argparse.Namespace, steps: list[str], env: Any, journal: Path, run_id: str, ledger: "TeamRunLedger | None", state: dict[str, Any], *,
                 session_factory: Callable[..., Any] | None, confirm: Callable[[str, StepPlan], None] | None, clock: Clock | None) -> int:
    run_env = {**env, ENV_ALLOW_COMPARE: "1"}
    try:
        region = resolve_region(None, env)
        session = (session_factory or compare_session_from_env)(region=region, env=run_env)
    except (SessionConfigError, RealCallNotApproved) as exc:      # 설정·승인 문제는 한 줄로 알린다(AWS 호출 전에 멈춘 것이다)
        print(f"세션을 만들지 않았다(AWS 호출 없음): {exc}")
        return 2
    state.update(event="finish", outcome="error")
    guard = ActionGuard()
    guard.ledger = ledger
    state["calls"] = guard.calls                                   # 같은 객체를 쥔다: 예상 못 한 예외·저장 실패에도 원장에 호출 집계가 남는다
    boto_session = getattr(session, "session", session)
    guard.attach(boto_session)
    clock = clock or Clock()
    started = datetime.now(timezone.utc)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    from .boto3_cloud import Boto3Cloud
    ctx = Ctx(clients=lambda n: boto_session.client(n), region=region, run_id=run_id, clock=clock, log=print,
              intents=IntentLog(journal), shared_account=args.account == "team", backup_role_arn=env.get(ENV_BACKUP_ROLE_ARN, ""), cloud_factory=lambda: Boto3Cloud(region=region, session=boto_session))
    guard.set_step(None)
    ctx.account = boto_session.client("sts").get_caller_identity()["Account"]
    confirm = confirm or (lambda name, plan: require_change_confirmation(f"[{name}] {plan.title} — 만드는 것: {', '.join(plan.creates)} (실제 변경, {plan.est_cost})"))
    require_valid = getattr(session, "require_valid", None)
    try:
        results = run_steps(ctx, steps, guard=guard, confirm=confirm, max_seconds=args.max_minutes * 60,
                            before_step=(lambda: require_valid(margin=MIN_SESSION_MARGIN)) if require_valid else None)
    except KeyboardInterrupt:                                     # 정리는 run_steps가 이미 시도했다(위 로그의 「남은 자원」을 확인한다)
        state.update(outcome="interrupted")
        print(f"\n중단했다. 남은 자원이 있으면 이름 접두어 {NAME_PREFIX}-{run_id}·태그 {RUN_TAG_KEY}={run_id}로 콘솔에서 찾아 지운다.")
        return 130
    md = report_markdown(results, region=region, started=started, run_id=run_id, account=args.account)
    if ledger is not None:
        md += f"\n팀 계정 실행 원장: 시작 {ledger.number}/{ledger.limit}번째.\n"
    left = [x for r in results for x in r.leftovers]
    state.update(outcome="leftovers" if left else ("ok" if all(r.ok or r.skipped for r in results) else "failed"))     # 보고서를 저장하기 **전에** 결과를 적는다
    path = out_dir / f"tool_compare{result_suffix(region)}_{started:%Y%m%dT%H%M%SZ}.md"
    print(md)
    saved = True
    try:
        path.write_text(md, encoding="utf-8")
    except OSError as exc:
        saved = False
        state["outcome"] = f"report_write_failed({state['outcome']})"
        print(f"⚠️ 보고서를 저장하지 못했다({type(exc).__name__}) — 위 출력을 직접 보관한다")
    if left:
        print("⚠️ 남은 자원이 있다 — 아래를 콘솔에서 직접 지운다(이름 접두어·태그로 찾는다): " + f"{NAME_PREFIX}-{run_id}, 태그 {RUN_TAG_KEY}={run_id}")
        return 3
    return 0 if saved and all(r.ok or r.skipped for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
