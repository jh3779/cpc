"""L2 C4 — 실제 AWS 접속 1회(S0 6절 C4): 설계 → 승인 → 생성(접속용 자원 포함) → 생성 뒤 재확인 → **SSM 세션 1회** → 인바운드 0 재확인 → 정리까지.

**소유자 명시 승인 뒤에만 실행한다**(DEC-006 보탬 — 정리용 역할 `sg-cleanup-test`가 아니라 **시작용 역할 `sg-start-test`**를 쓴다).
- 승인 표시: `SERVER_GUARD_ALLOW_START_AWS=1`(또는 `--approve`). 정리용 승인(`SERVER_GUARD_ALLOW_REAL_AWS`)으로는 열리지 않는다.
- 역할·MFA·계정: `SERVER_GUARD_START_ROLE_ARN`·`SERVER_GUARD_MFA_SERIAL`·`SERVER_GUARD_ACCOUNT_ID`·`SERVER_GUARD_REGION`(시드니). 권한 경계 정책: `SERVER_GUARD_START_BOUNDARY_ARN`.
- MFA 코드는 실행할 때 사람이 입력한다. 키·MFA 코드·계정 번호는 출력·기록하지 않는다(계정 번호는 `<ACCT>`로 가린다).
- 바꾸는 단계는 실행마다 y/N 확인(DEC-006 ⑤). **이번 실행이 만든 자원만**(태그 `provision-id` = 이번 계획 ID) 정리하고 그 밖의 자원은 건드리지 않는다.

실행: PYTHONPATH=src python -m server_guard.l2_start_check [--dry-run] [--approve] [--keep] [--no-plugin]
- `--dry-run`: AWS에 연결하지 않고 계획·승인 요청문·설정 점검표만 보여 준다(리허설).
- `--keep`: 정리하지 않고 남긴다(디버깅용 — 남은 자원 목록과 직접 정리 방법을 출력한다. 과금이 이어지므로 평소에는 쓰지 않는다).
- `--no-plugin`: `session-manager-plugin`이 있어도 터미널 입출력 확인을 건너뛴다.

**합격 판정**(S0 C4): 생성 뒤 재확인 이탈 0 · SSM 관리형 노드가 `Online` · **세션 시작 API 성공** · 인바운드 0 · 아웃바운드 443만 · **정리 뒤 남은 자원 0**.
세션 시작 API 성공은 "Session Manager가 에이전트 연결을 승인했다"까지이고, 실제 터미널 입출력은 `session-manager-plugin`이 있을 때만 추가로 확인한다(없으면 "미확인"으로 적는다).
모의 환경(moto)은 SSM 세션을 구현하지 않으므로 이 흐름의 SSM 부분은 **실제 AWS에서만** 확인된다. 여기 시험은 대역(가짜 SSM)으로 흐름과 정리 로직만 확인한다."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from botocore.exceptions import BotoCoreError, ClientError

try:
    import fcntl
except ImportError:                                              # Windows 등: 실행 잠금을 쓸 수 없다(시작 시험은 파일 잠금이 있는 환경에서만 한다)
    fcntl = None  # type: ignore[assignment]

from .audit import AuditLog, AuditLogCorrupt, FileAuditLog
from .aws_session import (ENV_START_BOUNDARY, SESSION_TAG_KEY, ChangeNotConfirmed, SessionConfigError, create_session, require_change_confirmation, result_suffix,
                          start_config_from_env)
from .boto3_cloud import Boto3Cloud
from .deployer import Deployment, make_approval, prepare_deployment, recover_deployments, run_deployment
from .gate import Ledger
from .l2_demo import mask
from .port import CloudError, NotFound, ResourceInUse
from .provision import (DESIGN_KINDS, RESUME_STARTED, FileIntentLog, IntentLogCorrupt, ProvisionPolicy, audit_incomplete,
                        audit_incomplete_detail)

UTC = timezone.utc
PROJECT = "start-check"
RUN_KINDS = ("instance", "volume", "instance_profile", "role", "security_group", "db_instance")     # 정리 대상 종류(이번 계획 ID 태그가 붙은 것만)
ECHO_MARK = "server-guard-ok"
LIST_TRIES = 3                                                                     # 조회가 일시 장애(제한·서비스 오류)로 실패하면 이만큼까지 다시 시도한다
UNKNOWN_LEFT_OVER = "(조회 실패 — 남은 자원을 확인하지 못했다)"                        # 정리 뒤 남은 자원을 끝내 조회하지 못했을 때 남은 목록 자리에 적는다(비어 있지 않아 합격이 되지 않는다)


class StartCheckFailed(RuntimeError):
    """시작 시험이 합격하지 못했다. 결과는 기록했지만 성공으로 끝내지 않는다."""


@dataclass
class StartCheckReport:
    plan_id: str = ""
    deployment_status: str = ""
    created: list[str] = field(default_factory=list)
    deviations: list[str] = field(default_factory=list)
    inbound_zero: bool | None = None
    egress_443_only: bool | None = None
    ssm_online: bool | None = None
    ssm_online_seconds: float | None = None
    session_started: bool | None = None
    plugin_check: bool | None = None                  # None = 하지 않았다(플러그인 없음·`--no-plugin`)
    left_over: list[str] = field(default_factory=list)
    teardown_skipped: bool = False
    teardown_errors: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return (self.deployment_status == "CREATED" and not self.deviations and self.inbound_zero is True and self.egress_443_only is True
                and self.ssm_online is True and self.session_started is True and not self.left_over and not self.teardown_skipped and not self.problems)


def build_deployment(now: datetime, *, run_id: str, owner: str = "owner", audit: AuditLog | None = None):
    """시험용 배포: SSM 접속 서버 한 대(t3.micro, 데이터 디스크 최소, IMDSv2). 분석 결과·설계서는 자작 값이다(LLM은 이 경로에 없다)."""
    profile = {"project": PROJECT, "kind": "web_app", "runtime": "python", "framework": "unknown", "entry": "unknown", "port": "unknown",
               "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
    design = {"project": PROJECT, "ttl_days": 1, "access": "ssm",
              "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 1, "public_ip": True, "imds": "required"}}]}
    return prepare_deployment(profile, design, now=now, owner=owner, purpose="ssm-connect-check", audit=audit, run_id=run_id)


# ---------- SSM ----------
def wait_ssm_online(ssm: Any, instance_id: str, *, timeout: float, poll: float, sleep: Callable[[float], None], monotonic: Callable[[], float]) -> tuple[bool, float]:
    """SSM 관리형 노드 목록에서 이 서버의 `PingStatus`가 `Online`이 될 때까지 기다린다(에이전트 등록·연결에 수 분 걸릴 수 있다)."""
    start = monotonic()
    while True:
        info = ssm.describe_instance_information(Filters=[{"Key": "InstanceIds", "Values": [instance_id]}]).get("InstanceInformationList", [])
        if info and info[0].get("PingStatus") == "Online":
            return True, monotonic() - start
        if monotonic() - start >= timeout:
            return False, monotonic() - start
        sleep(poll)


def start_and_end_session(ssm: Any, instance_id: str) -> str:
    """세션 시작 API가 성공하는지 본다(연결 토큰·스트림 주소는 기록하지 않는다). 바로 종료한다."""
    resp = ssm.start_session(Target=instance_id)
    sid = resp["SessionId"]
    ssm.terminate_session(SessionId=sid)
    return sid


def make_plugin_check(session: Any, region: str) -> Callable[[str], bool] | None:
    """`aws`와 `session-manager-plugin`이 모두 있으면, 서버에서 한 줄을 실행하는 비대화형 세션으로 **터미널 입출력까지** 확인하는 함수를 돌려준다(없으면 None).
    임시 자격은 하위 프로세스의 환경 변수로만 넘기고 어디에도 출력하지 않는다."""
    aws, plugin = shutil.which("aws"), shutil.which("session-manager-plugin")
    if not aws or not plugin:
        return None
    creds = session.get_credentials().get_frozen_credentials()

    def run(instance_id: str) -> bool:
        env = {**os.environ, "AWS_ACCESS_KEY_ID": creds.access_key, "AWS_SECRET_ACCESS_KEY": creds.secret_key, "AWS_SESSION_TOKEN": creds.token,
               "AWS_DEFAULT_REGION": region, "AWS_PAGER": ""}
        env.pop("AWS_PROFILE", None)
        try:
            out = subprocess.run([aws, "ssm", "start-session", "--target", instance_id, "--document-name", "AWS-StartNonInteractiveCommand",
                                  "--parameters", json.dumps({"command": [f"echo {ECHO_MARK}"]}), "--region", region],
                                 env=env, capture_output=True, text=True, timeout=90)
        except (subprocess.TimeoutExpired, OSError):
            return False
        return out.returncode == 0 and ECHO_MARK in out.stdout

    return run


# ---------- 정리(이번 실행이 만든 것만) ----------
def _mine(cloud: Any, plan_id: str, kinds: Iterable[str] = RUN_KINDS) -> list[Any]:
    """이번 계획 ID 태그가 붙은 자원(종류 지정 조회 — 접속용 자원은 기본 전체 조회에 없다). 이미 종료된 서버는 어댑터가 건너뛴다.
    `kinds`를 좁혀서 넘기면 그 종류만 조회한다 — 한 종류(예: `db_instance`)의 조회 권한이 없어도 다른 종류의 정리가 같이 막히지 않게 하는 핵심(#58 리뷰 R04)."""
    return [r for r in cloud.list_inventory(list(kinds)) if r.tags.get("provision-id") == plan_id]


def _mine_retry(cloud: Any, plan_id: str, *, kinds: Iterable[str] = RUN_KINDS, sleep: Callable[[float], None], poll: float = 2.0,
                tries: int = LIST_TRIES) -> list[Any]:
    """`_mine`을 일시 장애에 대비해 몇 번 다시 시도한다. 끝내 안 되면 마지막 오류를 그대로 올린다(호출하는 쪽이 기록하고 다음 단계로 간다)."""
    for i in range(tries):
        try:
            return _mine(cloud, plan_id, kinds)
        except (CloudError, ClientError, BotoCoreError):
            if i == tries - 1:
                raise
            sleep(poll * (i + 1))
    raise AssertionError("unreachable")


_SG_ID = re.compile(r"sg-[0-9a-f]{8}(?:[0-9a-f]{9})?")      # 실제 보안 그룹 ID — 우리 역할·프로파일 이름(`sg-start-check-…`)은 이 모양이 아니다


def _is_named_access_id(rid: str) -> bool:
    """종류를 이름만으로는 알 수 없는 접속용 자원(역할·인스턴스 프로파일)의 이름인가. `sg-`로 시작하지만 실제 보안 그룹 ID 모양이 아닌 것."""
    return isinstance(rid, str) and rid.startswith("sg-") and not _SG_ID.fullmatch(rid)


def _exists(cloud: Any, rid: str, *, kind: str) -> bool:
    """그 종류의 자원이 있으면 True, 없으면(NotFound) False. 다른 오류(조회 거부·장애)는 그대로 올린다 — 있는지 모르면 호출하는 쪽이 정상으로 보지 않는다(fail-closed)."""
    try:
        cloud.get(rid, kind=kind)
        return True
    except NotFound:
        return False


def _find_run_servers(cloud: Any, mine: Callable[..., list[Any]], recorded_servers: list[str]) -> list[Any]:
    """이번 실행의 서버: 계획 ID 태그가 붙은 것 + **기록한 ID**로 아직 남아 있는 것(태그가 없어도). 태그만 보면 태그가 빠진 서버를 '없다'로 오인해 실행 중인 서버의 역할·프로파일을 먼저 지운다."""
    found = mine(["instance"])
    if recorded_servers:
        known = {r.id for r in found}
        found += [r for r in cloud.list_inventory(["instance"]) if r.id in recorded_servers and r.id not in known]
    return found


def _delete_kind(cloud: Any, mine: Callable[..., list[Any]], kind: str, errors: list[str], *, wait: float, poll: float,
                 sleep: Callable[[float], None], monotonic: Callable[[], float]) -> None:
    start = monotonic()
    pending = mine([kind])                                        # 이 종류만 조회 — 다른 종류의 권한·장애와 무관하게 동작한다
    while pending:
        retry: list[Any] = []
        for r in pending:
            try:
                cloud.delete(r.id, kind=kind)                        # 이미 아는 종류를 힌트로 넘겨, 삭제도 무관한 종류(예: DB) 확인 없이 되게 한다(#58 리뷰 R04 잔여)
            except ResourceInUse:
                retry.append(r)                                   # 아직 쓰는 중(서버 종료·디스크 분리 대기)
            except NotFound:
                pass
            except (CloudError, ClientError, BotoCoreError) as exc:
                errors.append(f"{kind}:{r.id}:{type(exc).__name__}")
        if not retry:
            break
        if monotonic() - start >= wait:
            errors.append(f"{kind}:{','.join(x.id for x in retry)}:timeout")
            break
        sleep(poll)
        pending = mine([kind])


def _drain_instances(cloud: Any, mine: Callable[..., list[Any]], recorded_servers: list[str], note: Callable[[str], None], *, wait: float, poll: float,
                     sleep: Callable[[float], None], monotonic: Callable[[], float]) -> bool:
    """서버가 **사라질 때까지** 종료 요청과 조회를 상태 기반으로 반복한다(전체 제한 시간 `wait`). 조회가 일시적으로 실패했다가 회복돼도 다음 반복에서 종료 요청을 다시 보낸다.
    **서버가 사라진 것을 확인했을 때만 True**를 돌려준다. 제한 시간이 지났거나(종료 실패) 조회가 끝내 안 돼 확인하지 못했으면 False — 호출하는 쪽이 서버가 쓰는
    자원(디스크·프로파일·역할·보안 그룹)을 지우지 않고 보류한다(실행 중인 서버에서 역할·프로파일을 떼면 SSM 접근이 끊긴다)."""
    start = monotonic()
    while True:
        try:
            servers: list[Any] | None = _find_run_servers(cloud, mine, recorded_servers)
        except Exception as exc:                                     # 조회 실패 — 이번 반복은 건너뛰고 다시 시도한다
            servers, last_error = None, type(exc).__name__
        if servers == []:
            return True
        for r in servers or []:
            try:
                cloud.delete(r.id)                                   # 종료 요청은 여러 번 보내도 안전하다(이미 종료 중이면 그대로)
            except (ResourceInUse, NotFound):
                pass
            except (CloudError, ClientError, BotoCoreError) as exc:
                note(f"instance:{r.id}:{type(exc).__name__}")
        if monotonic() - start >= wait:
            note("instance:termination_timeout" if servers else f"instance:list:{last_error}")
            return False
        sleep(poll)


def _list_left_by_kind(mine: Callable[..., list[Any]], errors: list[str], plan_uses_db: bool) -> tuple[list[str], bool]:
    left: list[str] = []
    saw_unknown_kind = False
    for kind in RUN_KINDS:                                            # 종류별로 따로 조회한다 — 한 종류(예: db_instance)가 안 되더라도 다른 종류의 실제 결과를 버리지 않는다(#58 리뷰 R04)
        try:
            left += [r.id for r in mine([kind])]
        except Exception as exc:
            errors.append(f"final_list:{kind}:{type(exc).__name__}")
            if kind == "db_instance" and not plan_uses_db:
                pass                                                   # 이 실행은 원래 DB를 안 썼다 — 확인 못해도 경고만 남기고 합격을 막지 않는다(D-048 C안)
            else:
                saw_unknown_kind = True                                # 이 종류는 남았는지 모른다 — 비었다고 보지 않는다(fail-closed, 아래에서 표시)
    return left, saw_unknown_kind


def _recheck_created_ids(cloud: Any, created_ids: list[str], left: list[str], errors: list[str], plan_uses_db: bool) -> bool:
    """생성 때 기록한 ID가 아직 남아 있는지 다시 본다. `left`에 직접 더한다. 있는지 없는지 모르면 True(호출하는 쪽이 `UNKNOWN_LEFT_OVER`를 붙여 바로 돌려준다)."""
    for rid in created_ids:                                              # 태그 조회만 믿지 않는다: 생성 때 기록한 ID가 아직 있으면(태그가 빠진 자원 포함) 남은 자원이다 — 지우지는 않고 알린다
        if rid in left:
            continue
        try:
            if not plan_uses_db and _is_named_access_id(rid):
                # `sg-…` 이름의 역할·프로파일은 종류를 몰라 `get(id)`가 DB 인스턴스까지 조회한다 — RDS 읽기 권한이 없는 시작용 역할에서는 AccessDenied로 끝나
                # 「남은 자원을 모름」이 됐다(2026-11-30 22:20 KST 실제 AWS 첫 C4 실행). 이 계획은 DB를 안 쓰므로 역할·프로파일로 좁혀 직접 확인한다(둘 중 하나라도 있으면 남은 자원).
                if any(_exists(cloud, rid, kind=k) for k in ("role", "instance_profile")):
                    left.append(rid)
                continue
            cloud.get(rid)
            left.append(rid)
        except NotFound:
            pass
        except Exception as exc:                                         # 있는지 없는지 모르면 정상으로 보지 않는다
            errors.append(f"final_get:{rid}:{type(exc).__name__}")
            return True
    return False


def sweep_run(cloud: Any, plan_id: str, *, sleep: Callable[[float], None], monotonic: Callable[[], float], wait: float = 300.0, poll: float = 10.0,
              created_ids: Iterable[str] = (), plan_kinds: Iterable[str] | None = None) -> tuple[list[str], list[str]]:
    """이번 실행이 만든 자원을 의존 순서로 지운다: 서버 → (종료 대기) → 데이터 디스크 → 프로파일 → 역할 → 보안 그룹. DB 인스턴스는 서버 종료와 무관하므로(보안 그룹만 같이
    쓴다) 서버 상태와 상관없이 먼저 지운다. 지우지 못한 것은 `ResourceInUse`면 `wait`초까지 다시 시도한다.
    돌려주는 값 = (끝내 남은 자원 ID, 오류 메모). **태그가 이 계획 ID가 아닌 자원은 보지도 않는다.**
    **한 단계가 실패해도(조회 제한 등) 오류로 기록하고 다음 단계로 간다** — 서버 조회 한 번의 실패가 뒤 자원 정리를 막지 않게 한다. 끝내 남은 자원을 조회하지 못하면
    남은 목록에 `UNKNOWN_LEFT_OVER`를 적어 합격이 되지 않게 한다. 이 함수는 예외를 밖으로 내지 않는다(`KeyboardInterrupt` 제외).

    `plan_kinds`는 이번 **계획**이 실제로 만드는 종류 목록이다(호출하는 쪽이 넘긴다). 여기 `db_instance`가 없으면, 최종 확인에서
    db_instance 조회가 실패해도 경고만 남기고 합격을 막지 않는다 — 이 실행이 원래 DB를 안 썼으니 확인 못해도 괜찮다는 뜻이다
    (D-048 C안, Moreumi 4차 재검증 — RDS 권한이 없어도 DB 없는 시작이 끝까지 통과해야 한다). `plan_kinds`를 안 넘기거나
    거기에 `db_instance`가 있으면 기존처럼 fail-closed로 보류한다(모르면 안전하게 "DB를 쓴다"로 본다)."""
    errors: list[str] = []
    created_ids = list(created_ids)                                      # 두 곳에서 읽으므로 한 번만 펼친다(제너레이터를 받아도 비지 않게)

    def mine(kinds: Iterable[str] = RUN_KINDS) -> list[Any]:
        return _mine_retry(cloud, plan_id, kinds=kinds, sleep=sleep, poll=min(poll, 5.0))

    def note(msg: str) -> None:
        if msg not in errors:                                            # 반복 중 같은 오류를 계속 쌓지 않는다
            errors.append(msg)

    recorded_servers = [i for i in created_ids if str(i).startswith("i-")]      # 생성 때 기록한 서버 ID — 식별 태그가 빠진 서버도 찾는다(자동 리뷰 #64 3차)

    def step(label: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:                                         # 한 단계의 실패가 다음 단계를 막지 않는다
            errors.append(f"{label}:{type(exc).__name__}")

    gone = {"ok": False}                                                 # 서버 종료를 **확인한** 경우에만 True — 예외·시간 초과·조회 불가는 모두 False(fail-closed)

    def drain_step() -> None:
        gone["ok"] = _drain_instances(cloud, mine, recorded_servers, note, wait=wait, poll=poll, sleep=sleep, monotonic=monotonic)

    step("instance", drain_step)
    step("db_instance", lambda: _delete_kind(cloud, mine, "db_instance", errors, wait=wait, poll=poll, sleep=sleep, monotonic=monotonic))     # EC2 서버와 직접 의존하지 않는다(보안 그룹만 같이 쓴다) — 서버가 안 지워져도 먼저 지운다
    for kind in ("volume", "instance_profile", "role", "security_group"):
        if gone["ok"]:
            step(kind, lambda k=kind: _delete_kind(cloud, mine, k, errors, wait=wait, poll=poll, sleep=sleep, monotonic=monotonic))
        else:
            note(f"held:{kind}:server_not_terminated")                   # 서버가 남았거나 종료를 확인하지 못했다 — 의존 자원은 지우지 않고 남긴다
    plan_uses_db = plan_kinds is None or "db_instance" in plan_kinds   # 모르면(안 넘기면) 안전하게 "DB를 쓴다"로 본다
    left, saw_unknown_kind = _list_left_by_kind(mine, errors, plan_uses_db)
    if saw_unknown_kind:
        return [*left, UNKNOWN_LEFT_OVER], errors                      # 확인되지 않은 종류가 있으면(기존과 같이) 태그 빠진 자원 추가 확인 없이 바로 반환 — 이미 확인된 다른 종류의 결과는 버리지 않는다
    if _recheck_created_ids(cloud, created_ids, left, errors, plan_uses_db):
        return [*left, UNKNOWN_LEFT_OVER], errors
    return left, errors


# ---------- 본 흐름 ----------
def run_check(*, cloud: Any, ssm: Any, deployment: Deployment, approval: Any, audit: AuditLog, intents: Any, now: datetime, policy: ProvisionPolicy,
              plugin_check: Callable[[str], bool] | None = None, keep: bool = False, sleep: Callable[[float], None] = time.sleep,
              monotonic: Callable[[], float] = time.monotonic, online_timeout: float = 600.0, poll: float = 10.0, note: Callable[[str], None] = print,
              report: StartCheckReport | None = None) -> StartCheckReport:
    """생성 → 재확인 → SSM 확인 → 정리. **어떤 경우에도 정리를 시도한다**(`keep`이 아니면): 중간에 실패해도 이번 계획 ID 태그가 붙은 자원이 남지 않게 한다."""
    rep = report if report is not None else StartCheckReport()
    rep.plan_id = deployment.plan.plan_id                           # 호출하는 쪽이 `report`를 미리 만들어 넘기면 중간에 끊겨도 같은 객체로 보고서를 쓸 수 있다

    def say(msg: str) -> None:
        line = f"[{datetime.now(UTC):%H:%M:%S}] {mask(msg)}"
        rep.log.append(line)
        note(line)

    try:
        say(f"생성 시작: 계획 {rep.plan_id}")
        res = run_deployment(deployment, cloud=cloud, ledger=Ledger(), audit=audit, approval=approval, now=now, policy_version="l2-start",
                             approvers=frozenset({"owner"}), policy=policy, intents=intents)
        rep.deployment_status, rep.created, rep.deviations = res.status, list(res.created), list(res.deviations)
        say(f"생성 결과: {res.status} {res.detail} 만든 자원 {len(res.created)}개")
        if res.status != "CREATED":
            rep.problems.append(f"배포가 정상 완료되지 않았다: {res.status}")
            return rep
        kinds = [s.kind for s in deployment.plan.specs]
        by_kind = dict(zip(kinds, res.created))
        sg = cloud.get(by_kind["security_group"])
        rep.inbound_zero = sg.ingress == []
        rep.egress_443_only = sg.egress_ports == [443]
        say(f"보안 그룹 재확인: 인바운드 {len(sg.ingress or [])}개, 아웃바운드 포트 {sg.egress_ports}")
        iid = by_kind["instance"]
        say("SSM 관리형 노드 등록 대기")
        rep.ssm_online, secs = wait_ssm_online(ssm, iid, timeout=online_timeout, poll=poll, sleep=sleep, monotonic=monotonic)
        rep.ssm_online_seconds = round(secs, 1)
        say(f"SSM 상태: {'Online' if rep.ssm_online else '시간 초과(Online 아님)'} ({rep.ssm_online_seconds}초)")
        if not rep.ssm_online:
            rep.problems.append("SSM 관리형 노드가 시간 안에 Online이 되지 않았다")
            return rep
        try:
            sid = start_and_end_session(ssm, iid)
            rep.session_started = True
            say(f"SSM 세션 시작·종료 성공(세션 {sid})")
        except (ClientError, BotoCoreError) as exc:
            rep.session_started = False
            code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
            rep.problems.append(f"SSM 세션 시작 실패: {code}")
            say(f"SSM 세션 시작 실패: {code}")
            return rep
        if plugin_check is not None:
            rep.plugin_check = plugin_check(iid)
            say(f"터미널 입출력 확인(플러그인): {'성공' if rep.plugin_check else '실패'}")
            if not rep.plugin_check:
                rep.problems.append("플러그인으로 한 줄 실행을 확인하지 못했다(세션 시작 API는 성공)")
        else:
            say("터미널 입출력 확인: 하지 않음(session-manager-plugin 없음 또는 --no-plugin) — 세션 시작 API 성공까지만 확인")
        return rep
    except Exception as exc:                                        # 어떤 예외든 정리는 아래에서 한다
        rep.problems.append(f"실행 중 예외: {type(exc).__name__}")
        say(f"실행 중 예외: {type(exc).__name__}")
        return rep
    finally:
        try:
            if keep:
                rep.teardown_skipped = True
                left_items: list[str] = []
                saw_unknown_kind = False
                for kind in RUN_KINDS:                               # 종류별로 따로 조회 — 한 종류가 안 되더라도 다른 종류의 실제 결과를 버리지 않는다(sweep_run과 같은 이유, #58 리뷰 R04)
                    try:
                        left_items += [r.id for r in _mine_retry(cloud, rep.plan_id, kinds=[kind], sleep=sleep, poll=min(poll, 5.0))]
                    except Exception as exc:
                        rep.teardown_errors.append(f"list:{kind}:{type(exc).__name__}")
                        saw_unknown_kind = True
                rep.left_over = [*left_items, UNKNOWN_LEFT_OVER] if saw_unknown_kind else left_items
                say(f"--keep: 정리하지 않았다. 남은 자원 {rep.left_over}")
            else:
                say("정리 시작(이번 계획 ID 태그가 붙은 자원만)")
                rep.left_over, rep.teardown_errors = sweep_run(cloud, rep.plan_id, sleep=sleep, monotonic=monotonic, poll=poll,
                                                                created_ids=list(rep.created), plan_kinds=[s.kind for s in deployment.plan.specs])
                say(f"정리 결과: 남은 자원 {len(rep.left_over)}개, 오류 {len(rep.teardown_errors)}건")
            if rep.left_over == [UNKNOWN_LEFT_OVER]:
                rep.problems.append("정리 뒤 남은 자원을 확인하지 못했다(조회 실패) — 보고서의 수동 정리 안내로 직접 확인한다")
            elif rep.left_over:
                rep.problems.append(f"정리 뒤 남은 자원이 있다: {rep.left_over}")
        except Exception as exc:                                        # 정리 자체가 예외를 내도 보고서는 남긴다
            rep.problems.append(f"정리 중 예외: {type(exc).__name__} — 자원이 남았을 수 있다")
            rep.left_over = rep.left_over or [UNKNOWN_LEFT_OVER]


def report_markdown(rep: StartCheckReport, *, region: str, started: datetime) -> str:
    def yn(v: bool | None) -> str:
        return "—(하지 않음)" if v is None else ("✅" if v else "❌")
    rows = [
        ("생성(승인된 계획대로) 상태", rep.deployment_status or "—"),
        ("생성 뒤 재확인 이탈", f"{len(rep.deviations)}건 {rep.deviations}" if rep.deviations else "0건 ✅"),
        ("인바운드 규칙 0개", yn(rep.inbound_zero)),
        ("아웃바운드 443만", yn(rep.egress_443_only)),
        ("SSM 관리형 노드 Online", f"{yn(rep.ssm_online)} ({rep.ssm_online_seconds}초)" if rep.ssm_online_seconds is not None else yn(rep.ssm_online)),
        ("SSM 세션 시작 API 성공(C4 기능 합격선)", yn(rep.session_started)),
        ("터미널 입출력 확인(플러그인, 선택)", yn(rep.plugin_check)),
        ("정리 뒤 남은 자원", "0개 ✅" if not rep.left_over and not rep.teardown_skipped else mask(f"{rep.left_over}")),   # 다른 줄과 같이 계정 번호 모양을 가린다
    ]
    out = ["# L2 C4 — 실제 AWS 접속 1회 (시작용 역할, 시드니)", "",
           f"실행 {started:%Y-%m-%d %H:%M}(UTC), 리전 {region}. 키·MFA 코드는 기록하지 않았고 계정 번호는 `<ACCT>`로 가렸다.", "",
           f"**결과: {'합격 ✅' if rep.passed else '합격 아님 ❌'}**", "", "| 항목 | 결과 |", "|---|---|", *[f"| {a} | {b} |" for a, b in rows], ""]
    if rep.problems:
        out += ["## 문제점", "", *[f"- {mask(p)}" for p in rep.problems], ""]
    if rep.teardown_errors:
        out += ["## 정리 중 오류", "", *[f"- {mask(e)}" for e in rep.teardown_errors], ""]
    if any(e.startswith("held:") for e in rep.teardown_errors):
        out += ["## 정리 보류(서버 종료를 확인하지 못함)", "",
                "- 서버가 아직 실행 중이거나 종료를 확인하지 못해, 서버가 쓰는 **디스크·인스턴스 프로파일·역할·보안 그룹은 지우지 않고 남겼다**(떼면 실행 중인 서버의 SSM 접근이 끊긴다).",
                "- 다음 순서: ① 콘솔·CLI에서 이 계획 ID 태그의 서버가 `terminated`인지 확인(필요하면 직접 종료) → ② 아래 수동 정리 안내의 순서대로 디스크 → 프로파일 → 역할 → 보안 그룹을 지운다.", ""]
    if rep.left_over or rep.teardown_errors or rep.teardown_skipped or (rep.created and not rep.passed):
        out += ["## 수동 정리 안내(이번 실행의 자원)", "",
                f"- 이번 계획 ID: `{rep.plan_id}` — 태그 `provision-id`가 이 값인 자원만 지운다(다른 자원은 건드리지 않는다).",
                f"- 만든 자원: {mask(', '.join(rep.created)) if rep.created else '(기록 없음 — 위 태그로 찾는다)'}",
                "- 지우는 순서와 명령은 `docs/05_execution/guides/시작-시험-실행-가이드-20261127.md` 6절을 따른다(서버 → 디스크 → 프로파일 → 역할 → 보안 그룹).", ""]
    out += ["## 타임라인", "", "```", *rep.log, "```", "",
            "## 한계", "",
            "- 세션 시작 API 성공은 Session Manager가 에이전트 연결을 승인했다는 뜻이다. 터미널 입출력은 `session-manager-plugin`이 있을 때만 추가로 확인한다.",
            "- 한 번의 실행이다(반복·다른 리전·다른 이미지는 확인하지 않았다). 요금은 단가를 확인하지 못해 금액으로 말하지 않는다 ⬜.", ""]
    return "\n".join(out)


def preflight(cloud: Any) -> None:
    """서버를 만들기 **전에** 하는 읽기 점검: 기본 VPC·기본 서브넷·이미지 파라미터. 하나라도 안 되면 예외 — 호출하는 쪽이 아무것도 만들지 않고 멈춘다.
    따로 함수로 둔 이유: 시험이 이 호출들도 정책의 읽기 권한과 대조해, 권한 누락을 실제 실행 전에 CI가 잡게 한다(자동 리뷰 #64 4차)."""
    cloud._default_vpc()
    cloud._default_subnet()
    cloud._latest_image()


# ---------- 이전 실행 점검(#64 후속: 강제 종료 뒤 재실행) ----------
INTENTS_STEM = "l2_start_intents"        # 모든 시작 실행이 **같은** 의도 기록을 쓴다(`<STEM><리전 꼬리표>.json`). 실행마다 새 파일을 열면 죽은 실행의 기록을 다음 실행이 볼 수 없다


def intent_log_paths(out_dir: Path, suffix: str = "") -> list[Path]:
    """점검할 의도 기록 파일: 공유 기록 + **이전 방식의 실행별 기록**(`l2_start_intents_<run_id>.json`, 이전 실행이 남긴 것이 있을 수 있다)."""
    shared = out_dir / f"{INTENTS_STEM}{suffix}.json"
    legacy = [p for p in sorted(out_dir.glob(f"{INTENTS_STEM}_*.json")) if p != shared and not p.name.endswith(".lock")]
    return ([shared] if shared.exists() else []) + legacy


@dataclass
class PreviousRun:
    plan_id: str
    log_path: str
    status: str                                   # 복구 결과(CREATED·PARTIAL·NOT_CREATED·DEVIATION·UNKNOWN) 또는 FINISHED(이미 확정돼 있었다)
    created_ids: list[str] = field(default_factory=list)
    leftovers: list[str] = field(default_factory=list)      # 클라우드에 아직 남은 자원 ID(조회하지 못했으면 `UNKNOWN_LEFT_OVER`)
    untagged: list[str] = field(default_factory=list)       # 남은 자원 중 **계획 ID 태그 없이 기록한 ID로만** 찾은 것(서버는 자동 정리 대상, 그 밖의 종류는 수동 정리)
    audit_gap: bool = False                                 # 감사 기록에 쓰기 전 기록(`resume:started` 등)만 있고 끝 기록이 없다 — 복구 상태를 바꾼 뒤 감사 단계에서 죽었을 수 있다
    kinds: set[str] = field(default_factory=set)             # 의도 기록에 적힌 종류(모르면 빈 집합) — 정리할 때 db_instance를 실제로 썼는지 판단하는 데 쓴다(#58 리뷰 R04)

    @property
    def blocking(self) -> bool:
        """새 실행을 막는가: 생성 여부를 확정하지 못했거나(`UNKNOWN`), 이전 실행의 자원이 남아 있거나(조회하지 못한 경우 포함), 감사 기록이 끝나지 않았다."""
        return self.status == "UNKNOWN" or bool(self.leftovers) or self.audit_gap


def inspect_previous_runs(cloud: Any, out_dir: Path, *, audit: AuditLog, now: datetime, sleep: Callable[[float], None] = time.sleep,
                          suffix: str = "", note: Callable[[str], None] = lambda m: None) -> list[PreviousRun]:
    """**새 계획을 만들기 전에** 이전 실행이 남긴 의도 기록을 모두 열어, ① 확정하지 못한 배포를 클라우드와 대조해 확정하고(`recover_deployments` — 새로 만들지 않는다, 결과는 감사 기록에 남는다)
    ② 이전 실행의 자원(계획 ID 태그 또는 기록한 ID)이 아직 남아 있는지 본다. 돌려주는 목록에서 `blocking`인 것이 하나라도 있으면 호출하는 쪽은 **새 서버를 만들지 않는다**(중복 과금 방지).
    기록 파일이 깨졌으면 `IntentLogCorrupt`가 그대로 나간다(무시하고 새로 시작하지 않는다). 클라우드를 읽지 못하면 그 계획은 `UNKNOWN`/남은 자원 `UNKNOWN_LEFT_OVER`로 막는다(정상으로 보지 않는다)."""
    runs: list[PreviousRun] = []
    id_kind_by_pid: dict[str, dict[str, str]] = {}             # 계획마다 자원 ID → 종류(의도 기록의 kind) — get()에 힌트로 넘겨 db_instance를 안 묻게 한다(#58 리뷰, 자체 2차 발견)
    gaps = set(audit_incomplete(audit))                        # **복구를 하기 전에** 본다 — 이번 실행의 복구가 새 쌍을 더하기 전의 이전 실행 불일치(리뷰 #77)
    for path in intent_log_paths(out_dir, suffix):
        log = FileIntentLog(path)
        pending = log.unresolved()
        try:
            results = recover_deployments(log, cloud=cloud, audit=audit, now=now, sleep=sleep)
            status_by = {pid: res.status for pid, res in results.items()}
        except (CloudError, ClientError, BotoCoreError) as exc:
            note(f"이전 실행 복구 중 조회 실패({type(exc).__name__}) — 확정하지 못한 것으로 둔다")
            status_by = {pid: "UNKNOWN" for pid in pending}
        entries = log.to_list()
        for pid in dict.fromkeys(e["plan_id"] for e in entries):
            mine = [e for e in entries if e["plan_id"] == pid]
            ids = [e["resource_id"] for e in mine if e.get("resource_id")]
            kinds = {e.get("kind") for e in mine if e.get("kind")}
            id_kind_by_pid[pid] = {e["resource_id"]: e.get("kind") for e in mine if e.get("resource_id")}
            runs.append(PreviousRun(pid, path.name, status_by.get(pid, "FINISHED"), ids, audit_gap=pid in gaps, kinds=kinds))
    for pid in sorted(gaps - {r.plan_id for r in runs}):      # 의도 기록에는 없고 감사 기록에만 불일치가 남은 계획도 막는다(종류를 모르니 kinds는 빈 채로 둔다 — db_instance를 썼다고 안전하게 본다)
        runs.append(PreviousRun(pid, "(감사 기록)", "AUDIT_INCOMPLETE", audit_gap=True))
    if not runs:
        return runs
    known = {r.plan_id for r in runs}
    try:
        found, db_unknown = _list_run_kinds(cloud, sleep=sleep)
    except (CloudError, ClientError, BotoCoreError) as exc:
        note(f"이전 실행의 남은 자원 조회 실패({type(exc).__name__}) — 남아 있는지 확인하지 못했다")
        for run in runs:
            run.leftovers = [UNKNOWN_LEFT_OVER]
        return runs
    tagged = [r for r in found if r.tags.get("provision-id") in known]
    for run in runs:
        run.leftovers = [r.id for r in tagged if r.tags.get("provision-id") == run.plan_id]
        if db_unknown and (not run.kinds or "db_instance" in run.kinds):  # 종류를 모르면(의도 기록 없는 AUDIT_INCOMPLETE) 안전하게 "DB를 썼다"로 본다
            run.leftovers.append(UNKNOWN_LEFT_OVER)                        # 이 계획은 DB를 썼는데 확인을 못했다 — fail-closed로 막는다(#58 D-048과 같은 원칙)
        for rid in run.created_ids:                                        # 태그가 빠진 자원도 기록한 ID로 찾는다(서버는 정리가 지우고, 그 밖의 종류는 수동 정리로 알린다)
            if rid in run.leftovers:
                continue
            try:
                cloud.get(rid, kind=id_kind_by_pid.get(run.plan_id, {}).get(rid))   # 아는 종류를 힌트로 넘겨, DB 아닌 자원 확인이 db_instance까지 묻지 않게 한다
                run.leftovers.append(rid)
                run.untagged.append(rid)
            except NotFound:
                pass
            except (CloudError, ClientError, BotoCoreError):
                run.leftovers.append(UNKNOWN_LEFT_OVER)
                break
    return runs


def _list_run_kinds(cloud: Any, *, sleep: Callable[[float], None], tries: int = LIST_TRIES) -> tuple[list[Any], bool]:
    """RUN_KINDS를 종류별로 따로 조회한다(한 번에 묶어 물으면 db_instance 하나의 권한 공백이 전혀 무관한 이전 실행까지
    전부 '확인 못함'으로 막아버린다 — #58 리뷰 R04와 같은 패턴). 돌려주는 값 = (찾은 자원, db_instance를 확인하지
    못했는가). db_instance 말고 다른 종류가 끝내 안 되면 그대로 예외를 올린다(그건 격리해도 의미가 없다 — 어차피
    그 종류를 쓴 계획인지 몰라도 결과 자체를 신뢰할 수 없다)."""
    out: list[Any] = []
    db_unknown = False
    for kind in RUN_KINDS:
        for i in range(tries):
            try:
                out.extend(cloud.list_inventory([kind]))
                break
            except (CloudError, ClientError, BotoCoreError):
                if i < tries - 1:
                    sleep(2.0 * (i + 1))
                    continue
                if kind != "db_instance":
                    raise
                db_unknown = True
    return out, db_unknown


def acknowledge_audit_gap(audit_path: Path, plan_id: str, clock: Callable[[], datetime], ask: Callable[[str], str] | None = None) -> int:
    """감사 기록의 끝나지 않은 복구·확정(`audit_incomplete`)을 **사람이 콘솔에서 확인한 뒤** 닫는다: `resume:acknowledged` 끝 기록을 하나 남긴다(AWS에 연결하지 않는다).
    그 계획이 목록에 없으면 아무것도 쓰지 않는다. 확인 질문에 y가 아니면 쓰지 않는다."""
    if not audit_path.exists():
        print(f"감사 기록이 없다({audit_path.name}) — 확인할 것이 없다.")
        return 2
    try:
        audit = FileAuditLog(audit_path, clock)
    except AuditLogCorrupt as exc:
        print(mask(f"감사 기록을 읽을 수 없어 아무것도 쓰지 않았다: {exc}"))
        return 2
    pending = audit_incomplete_detail(audit).get(plan_id)
    if not pending:
        print(f"계획 {plan_id}은 감사 기록에 끝나지 않은 복구·확정이 없다 — 아무것도 쓰지 않았다.")
        return 2
    kinds = ", ".join(f"{k} {n}건" for k, n in pending.items())
    if (ask or input)(f"계획 {plan_id}의 자원 상태를 콘솔에서 직접 확인했습니까? 끝나지 않은 기록({kinds})에 확인 표시를 감사 기록에 남깁니다 (y/N): ").strip().lower() not in ("y", "yes"):
        print("확인 표시를 남기지 않았다.")
        return 1
    for start, n in pending.items():                              # 종류마다 그 종류를 닫는 끝 기록을 남긴다: 복구 시작은 `resume:acknowledged`, 미생성 확정 요청은 `confirm_not_created`(감사 검사가 요구하는 정확한 코드)
        for _ in range(n):
            code = "resume:acknowledged" if start == RESUME_STARTED else "confirm_not_created"
            audit.append("resumed", resource_id=plan_id, actor="owner", code=code, details={"acknowledged_start": start, "by": "owner"})
    if plan_id in audit_incomplete(audit):                        # 닫혔는지 다시 확인한다 — 닫히지 않았으면 성공으로 돌려주지 않는다
        print(f"계획 {plan_id}: 확인 표시를 남겼지만 감사 기록이 아직 끝나지 않은 것으로 보인다 — 기록 파일을 직접 확인한다.")
        return 2
    print(f"계획 {plan_id}: 확인 표시를 감사 기록에 남겼다({kinds}).")
    return 0


class RunLock:
    """리전(결과 접미어)별 **전체 실행 잠금**의 손잡이. 프로세스가 끝나면(죽어도) 운영체제가 잠금을 풀어 준다."""

    def __init__(self, fd: int, path: Path) -> None:
        self.fd, self.path = fd, path

    def release(self) -> None:
        if self.fd >= 0:
            try:
                os.close(self.fd)                                # 닫으면 잠금이 풀린다
            finally:
                self.fd = -1


def acquire_run_lock(path: str | os.PathLike[str]) -> RunLock | None:
    """시작 실행 전체를 감싸는 배타 잠금을 **기다리지 않고** 잡는다. 이미 다른 실행이 잡고 있으면 None. 정상 배포는 `claim`·`record`에서만 의도 기록을 짧게 잠그므로, 이 잠금이 없으면
    두 번째 명령이 **아직 동작 중인 첫 번째 실행**을 '중단된 이전 실행'으로 보고 복구·정리할 수 있다(자동 리뷰 #77 3차). 잡은 쪽은 이전 실행 점검부터 새 계획·이전 자원 정리가 끝날 때까지 쥔다."""
    if fcntl is None:
        raise RuntimeError("파일 잠금(fcntl)을 지원하지 않는 환경에서는 시작 실행을 할 수 없다")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, f"pid={os.getpid()}\n".encode())                # 누가 쥐었는지 사람이 볼 수 있게(잠금 자체는 flock이 판단한다)
    return RunLock(fd, Path(path))


def _audit_gap_guard(audit_path: Path, clock: Callable[[], datetime]) -> Callable[[], str | None]:
    """새 계획의 시작 등록(`claim`)이 **공유 의도 기록의 배타 잠금 안에서** 감사 기록의 끝나지 않은 복구·확정을 **최신 파일로 다시** 보게 한다 — 시작 때 한 번 본 뒤 다른 프로세스가 `resume:started`를
    남기고 의도 기록을 끝낸 채 죽으면, 메모리의 낡은 감사 기록과 완료된 의도 기록만으로는 이 틈을 놓친다(자동 리뷰 #77 2차). 읽지 못하면 모른다 → 막는다."""
    def guard() -> str | None:
        try:
            return "audit_incomplete" if audit_incomplete(FileAuditLog(audit_path, clock)) else None
        except AuditLogCorrupt:
            return "audit_unreadable"
    return guard


def previous_runs_message(blocking: list[PreviousRun]) -> str:
    lines = ["이전 시작 실행이 끝나지 않았거나 자원이 남아 있어 새 서버를 만들지 않았다(중복 생성·과금 방지):"]
    for p in blocking:
        left = ", ".join(p.leftovers) if p.leftovers else "없음"
        manual = list(p.untagged)                                          # 서버도 포함: 태그가 빠진 서버는 시작용 정책(v03)이 종료를 거부하므로 수동 정리다
        lines.append(f"  - 계획 {p.plan_id} (기록 {p.log_path}) — 복구 결과 {p.status}, 남은 자원: {left}" + (f" · 태그 없음(수동 정리): {', '.join(manual)}" if manual else ""))
    if any(p.status == "UNKNOWN" for p in blocking):
        lines.append("  · 생성 여부를 확정하지 못한 계획(UNKNOWN)은 **사람이 콘솔에서 확인한 뒤** `confirm_not_created`로만 닫는다(기록의 계획 ID 태그 `provision-id`로 찾는다).")
    if any(p.leftovers for p in blocking):
        lines.append("  · 남은 자원은 `--cleanup-previous`(승인·확인 필요)로 정리하거나 콘솔에서 직접 지운 뒤 다시 실행한다. 자동으로 지우는 것은 **계획 ID 태그가 붙은 자원**뿐이고, 태그가 빠진 서버·볼륨·보안 그룹·역할·프로파일이 하나라도 있는 계획은 "
                     "태그가 없는 볼륨·보안 그룹·역할·프로파일은 수동 정리 대상이다.")
    if any(p.audit_gap for p in blocking):
        lines.append("  · 감사 기록에 끝나지 않은 복구·확정 기록이 있는 계획(AUDIT_INCOMPLETE)은 상태를 바꾼 뒤 감사 단계에서 죽었을 수 있다 — **콘솔에서 확인한 뒤** "
                     "`--acknowledge-audit-gap <계획ID>`로 확인 표시를 남기기 전에는 새 서버도 자동 정리도 하지 않는다.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    with contextlib.ExitStack() as stack:                        # 실행 잠금은 어떤 경로로 끝나도(반환·예외) 풀린다
        return _main(argv, stack)


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="L2 C4 — 실제 AWS SSM 접속 1회(시작용 역할, 소유자 승인 뒤에만)")
    ap.add_argument("--dry-run", action="store_true", help="AWS에 연결하지 않고 계획·승인 요청문·점검표만 보인다")
    ap.add_argument("--approve", action="store_true", help="시작 시험 승인 표시(SERVER_GUARD_ALLOW_START_AWS=1과 같다)")
    ap.add_argument("--keep", action="store_true", help="정리하지 않고 남긴다(과금이 이어진다)")
    ap.add_argument("--no-plugin", action="store_true", help="터미널 입출력 확인을 건너뛴다")
    ap.add_argument("--cleanup-previous", action="store_true", help="이전 실행이 남긴 자원만 정리하고 끝낸다(새 서버는 만들지 않는다 — 정리 뒤 다시 실행한다)")
    ap.add_argument("--acknowledge-audit-gap", metavar="PLAN_ID", default=None,
                    help="감사 기록에 끝나지 않은 복구·확정 기록이 있는 계획을 사람이 콘솔에서 확인한 뒤 확인 표시를 남긴다(AWS에 연결하지 않는다)")
    ap.add_argument("--online-timeout", type=float, default=600.0, help="SSM Online 대기 시간(초)")
    return ap


def _print_request_and_settings(dep: Any, config: Any, args: argparse.Namespace) -> str | None:
    """승인 요청문과 설정 점검표를 출력하고 권한 경계 값(없으면 None)을 돌려준다."""
    print("=" * 70, "\n승인 요청문(승인하면 아래 계획 그대로만 만든다)\n" + "=" * 70)
    print(mask(dep.request_text))
    boundary = os.environ.get(ENV_START_BOUNDARY)
    print("\n설정 점검(값은 출력하지 않는다): "
          f"시작용 역할 {'있음' if config.role_arn else '없음'} · MFA {'있음' if config.mfa_serial else '없음'} · 계정 {'있음' if config.expected_account else '없음'} · "
          f"리전 {config.region} · 권한 경계 {'있음' if boundary else '없음'} · 승인 표시 {'있음' if (args.approve or os.environ.get('SERVER_GUARD_ALLOW_START_AWS') == '1') else '없음'}")
    return boundary


def _confirm_creation() -> int | None:
    """생성 확인 질문. 거절하면 종료 코드 1, 승인하면 None."""
    try:
        require_change_confirmation(
            "[시작 시험(l2_start_check)] 위 계획대로 **실제 AWS(시드니)에 서버 1대·보안 그룹·IAM 역할·프로파일·데이터 디스크 1GB를 만들고**, SSM 세션을 1회 시작한 뒤, "
            "**이번에 만든 자원을 모두 지웁니다**(태그가 이번 계획 ID인 것만). 요금은 단가를 확인하지 못했고 서버는 몇 분 동안 켜집니다.")
    except ChangeNotConfirmed as exc:
        print(exc)
        return 1
    return None


def _open_session(config: Any, args: argparse.Namespace, dep: Deployment, boundary: str) -> tuple[Any, Boto3Cloud, Any]:
    aws = create_session(config, allow_real_calls=True if args.approve else None, purpose="start", session_tags={SESSION_TAG_KEY: dep.plan.plan_id})   # 세션 태그: 정책 v03이 이 계획 ID의 자원만 종료·삭제하게 한다
    aws.require_valid()
    cloud = Boto3Cloud(aws.region, session=aws.session, role_permissions_boundary=boundary)
    ssm = cloud.ssm
    return aws, cloud, ssm


def _check_start_role(aws: Any) -> int | None:
    """신원 확인(읽기만). 시작용 역할이 아니거나 확인에 실패하면 종료 코드 2, 통과하면 None."""
    try:                                                         # 신원 확인(읽기만): 시작용 역할이 아니면 아무것도 하지 않고 멈춘다 — 정리 모드에도 필요하다
        arn = aws.session.client("sts").get_caller_identity()["Arn"]
        if "assumed-role/sg-start-test/" not in arn:
            print("맡은 역할이 시작용 역할(sg-start-test)이 아니다 — 실행하지 않았다")
            return 2
    except (CloudError, ClientError, BotoCoreError) as exc:
        print(mask(f"신원 확인에 실패해 아무것도 하지 않았다: {type(exc).__name__} {exc}"))
        return 2
    return None


def _creation_preflight(cloud: Any) -> int | None:
    """생성 전제 점검. 실패하면 종료 코드 2, 통과하면 None."""
    try:
        preflight(cloud)
    except (CloudError, ClientError, BotoCoreError) as exc:
        print(mask(f"사전 점검에 실패해 아무것도 만들지 않았다: {type(exc).__name__} {exc}"))
        return 2
    return None


def _take_run_lock(out_dir: Path, suffix: str, stack: contextlib.ExitStack) -> int | None:
    """결과 폴더를 만들고 실행 잠금을 잡아 `stack`에 풀기를 걸어 둔다. 다른 실행이 쥐고 있으면 종료 코드 2, 잡았으면 None."""
    out_dir.mkdir(exist_ok=True)
    lock = acquire_run_lock(out_dir / f"l2_start_run{suffix}.lock")      # 이전 실행 점검부터 끝까지 쥔다 — 다른 시작 실행이 동작 중이면 복구·정리·새 생성을 하지 않는다(자동 리뷰 #77 3차)
    if lock is None:
        print(mask("다른 시작 실행이 진행 중이라 아무것도 하지 않았다(이전 실행 복구·정리·새 서버 생성 모두 보류) — 그 실행이 끝난 뒤 다시 실행한다. "
                   f"잠금 파일: {out_dir.name}/l2_start_run{suffix}.lock"))
        return 2
    stack.callback(lock.release)
    return None


def _open_audit(out_dir: Path, suffix: str, clock: Callable[[], datetime], plan_audit: AuditLog) -> AuditLog | None:
    """감사 기록 파일을 열고 계획 단계의 기록을 옮겨 적는다. 읽을 수 없으면 안내를 출력하고 None."""
    try:                                                         # 감사 기록은 **한 건씩 바로 디스크에**(강제 종료돼도 남는다 — 실행이 끝날 때 한 번에 쓰던 이전 방식은 죽으면 사라졌다). 계획 단계의 기록도 옮겨 적는다
        audit: AuditLog = FileAuditLog(out_dir / f"l2_start_audit{suffix}.jsonl", clock)
        for e in plan_audit.entries:
            audit.append(e["event"], request_id=e["request_id"], resource_id=e["resource_id"], actor=e["actor"], code=e["code"], details=e["details"])
    except AuditLogCorrupt as exc:
        print(mask(f"감사 기록을 읽을 수 없어 아무것도 만들지 않았다(무시하고 새로 시작하지 않는다): {exc}"))
        return None
    return audit


def _blocking_previous_runs(cloud: Any, out_dir: Path, audit: AuditLog, suffix: str) -> list[PreviousRun] | None:
    """이전 실행을 점검해 새 실행을 막는 것만 돌려준다. 점검하지 못하면 안내를 출력하고 None."""
    try:                                                         # 새 계획 전에 이전 실행을 본다: 확정하지 못했거나 자원이 남아 있으면 새 서버를 만들지 않는다(#64 후속, 자동 리뷰)
        previous = [p for p in inspect_previous_runs(cloud, out_dir, audit=audit, now=datetime.now(UTC), suffix=suffix, note=lambda m: print(mask(m)))
                    if p.blocking]
    except (IntentLogCorrupt, AuditLogCorrupt) as exc:
        print(mask(f"이전 실행 기록을 읽을 수 없어 아무것도 만들지 않았다(무시하고 새로 시작하지 않는다): {exc}"))
        return None
    except (CloudError, ClientError, BotoCoreError) as exc:
        print(mask(f"이전 실행을 확인하지 못해 아무것도 만들지 않았다: {type(exc).__name__} {exc}"))
        return None
    return previous


def _cleanup_one_previous(p: PreviousRun, config: Any, args: argparse.Namespace, boundary: str, audit: AuditLog) -> bool:
    """이전 계획 하나를 정리한다. 실패·보류·남은 자원이 있으면 True."""
    if p.audit_gap:                                      # 상태를 바꾼 뒤 감사 기록 단계에서 죽었을 수 있다 — 사람이 확인하기 전에는 자동 정리도 하지 않는다
        print(mask(f"계획 {p.plan_id}: 감사 기록이 끝나지 않아 자동 정리를 건너뜀 — 콘솔에서 확인한 뒤 --acknowledge-audit-gap {p.plan_id}"))
        return True
    if p.untagged:                                       # 태그가 빠진 자원이 있으면 이 계획은 자동으로 지우지 않는다 — v03은 세션 태그와 자원의 계획 ID가 다르면 종료·삭제를 거부하고(자동 리뷰 #78), 서버가 남은 채 의존 자원만 지우면 실패·잔여가 생긴다
        listed = [i for i in p.leftovers if i != UNKNOWN_LEFT_OVER]
        audit.append("executed", resource_id=p.plan_id, code="cleanup_previous:manual", details={"left": list(listed), "untagged": list(p.untagged)})
        print(mask(f"계획 {p.plan_id}: 태그가 빠진 자원이 있어 이 계획의 자원을 자동으로 지우지 않음 — 수동 정리 필요: {', '.join(listed)} (태그 없음: {', '.join(p.untagged)}) — 콘솔에서 이 계획의 자원이 맞는지 확인한 뒤 직접 지운다"))
        return True
    try:                                                 # 정책 v03: 종료·삭제는 **세션 태그 == 자원의 계획 ID**일 때만 되므로, 이전 계획마다 그 계획 ID로 역할을 다시 맡는다(MFA 코드를 계획마다 묻는다)
        p_aws = create_session(config, allow_real_calls=True if args.approve else None, purpose="start", session_tags={SESSION_TAG_KEY: p.plan_id})
        p_aws.require_valid()
    except SessionConfigError as exc:
        print(mask(f"계획 {p.plan_id}: 정리용 세션을 만들지 못했다 — {exc}"))
        return True
    p_cloud = Boto3Cloud(p_aws.region, session=p_aws.session, role_permissions_boundary=boundary)
    left, errors = sweep_run(p_cloud, p.plan_id, sleep=time.sleep, monotonic=time.monotonic,
                             created_ids=[i for i in p.created_ids if i not in (UNKNOWN_LEFT_OVER,)],
                             plan_kinds=p.kinds or None)                   # 종류를 모르면(p.kinds가 비어 있으면) None으로 넘겨 sweep_run이 안전하게 "DB를 쓴다"로 본다
    audit.append("executed", resource_id=p.plan_id, code="cleanup_previous:left" if left else "cleanup_previous:clean", details={"left": list(left), "errors": list(errors)})
    manual = [i for i in left if i in p.untagged and not i.startswith("i-")]
    print(mask(f"계획 {p.plan_id}: 남은 자원 {', '.join(left) if left else '없음'}" + (f" · 오류 {', '.join(errors)}" if errors else "")))
    if manual:
        print(mask(f"  수동 정리 필요(태그가 없어 자동으로 지우지 않음): {', '.join(manual)} — 콘솔에서 이 계획의 자원이 맞는지 확인한 뒤 직접 지운다"))
    return bool(left)


def _cleanup_previous_runs(previous: list[PreviousRun], config: Any, args: argparse.Namespace, boundary: str, audit: AuditLog) -> int:
    """`--cleanup-previous`: 이전 실행이 남긴 자원만 정리하고 종료 코드를 돌려준다(새 서버는 만들지 않는다)."""
    if not previous:
        print("정리할 이전 실행이 없다.")
        return 0
    print(mask(previous_runs_message(previous)))
    try:
        require_change_confirmation("[이전 시작 실행 정리] 위 목록의 이전 실행이 남긴 자원을 **지웁니다**: **계획 ID 태그가 붙은 자원**만. "
                                    "**태그가 빠진 서버·볼륨·보안 그룹·역할·프로파일이 하나라도 있는 계획은 그 계획의 자원을 하나도 자동으로 지우지 않고**(시작용 정책이 종료·삭제를 거부하고, 서버가 남은 채 의존 자원만 지우면 안 된다) 전체 목록을 수동 정리 대상으로 알립니다. 감사 기록이 끝나지 않은 계획은 건너뜁니다. 새 서버는 만들지 않습니다.")
    except ChangeNotConfirmed as exc:
        print(exc)
        return 1
    failed = False
    for p in previous:
        if _cleanup_one_previous(p, config, args, boundary, audit):
            failed = True
    return 2 if failed else 0


def _run_check_and_report(args: argparse.Namespace, dep: Deployment, cloud: Any, ssm: Any, aws: Any, audit: AuditLog, out_dir: Path, suffix: str,
                         clock: Callable[[], datetime], run_id: str, started: datetime) -> int:
    """새 계획의 의도 기록·승인을 준비하고 본 흐름을 실행한 뒤 결과 보고서를 쓴다. 합격하지 못하면 `StartCheckFailed`."""
    intents = FileIntentLog(out_dir / f"{INTENTS_STEM}{suffix}.json")
    intents.claim_guard = _audit_gap_guard(out_dir / f"l2_start_audit{suffix}.jsonl", clock)
    approval = make_approval(dep, request_id=f"req-{run_id}", approver="owner", policy_version="l2-start", now=started)
    plugin = None if args.no_plugin else make_plugin_check(aws.session, aws.region)
    rep = StartCheckReport(plan_id=dep.plan.plan_id)
    try:
        run_check(cloud=cloud, ssm=ssm, deployment=dep, approval=approval, audit=audit, intents=intents, now=datetime.now(UTC),   # 승인 뒤 시간이 흘렀으므로 지금 시각으로 게이트를 본다
                  policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), plugin_check=plugin, keep=args.keep, online_timeout=args.online_timeout, report=rep)
    except BaseException:                                           # Ctrl+C 같은 중단에도 만든 자원 목록이 보고서에 남게 한다
        rep.problems.append("실행이 중단되었다(정리가 끝나지 않았을 수 있다)")
        raise
    finally:
        (out_dir / f"l2_start{suffix}.md").write_text(report_markdown(rep, region=aws.region, started=started), encoding="utf-8")
    print(f"\n결과 기록: results/l2_start{suffix}.md — {'합격' if rep.passed else '합격 아님'}")
    if not rep.passed:
        raise StartCheckFailed("시작 시험이 합격하지 못했다 — results/l2_start*.md의 '문제점'을 확인한다")
    return 0


def _main(argv: list[str] | None, stack: contextlib.ExitStack) -> int:
    args = _build_arg_parser().parse_args(argv)

    started = datetime.now(UTC)
    run_id = uuid.uuid4().hex[:8]
    config = start_config_from_env()
    suffix = result_suffix(config.region)
    out_dir = Path("results")
    clock = lambda: datetime.now(UTC)
    if args.acknowledge_audit_gap:
        return acknowledge_audit_gap(out_dir / f"l2_start_audit{suffix}.jsonl", args.acknowledge_audit_gap, clock)
    plan_audit = AuditLog(clock)                                  # 계획 단계의 기록(파일은 확인·연결이 끝난 뒤에야 만든다 — 거절·점검 실패에 파일을 남기지 않는다)
    prep = build_deployment(started, run_id=run_id, audit=plan_audit)
    if not prep.ok:
        print(f"계획을 만들지 못했다: {prep.code} {prep.reasons}")
        return 2
    dep = prep.deployment
    assert dep is not None
    boundary = _print_request_and_settings(dep, config, args)
    if args.dry_run:
        print("\n--dry-run: AWS에 연결하지 않았다. 위 점검표에서 '없음'을 채운 뒤 --dry-run 없이 실행한다(docs/05_execution/guides/시작-시험-실행-가이드-20261127.md).")
        return 0
    if not boundary:
        print(f"{ENV_START_BOUNDARY}(권한 경계 정책 ARN)가 필요하다 — 시작용 정책은 권한 경계 없는 역할 생성을 거부한다. 실행하지 않았다.")
        return 2
    if not args.cleanup_previous:                                # 정리 모드는 아무것도 만들지 않는다 — 생성 확인 문구를 묻지 않고, 아래에서 지울 목록을 보여 준 뒤 정리 확인만 묻는다
        refused = _confirm_creation()
        if refused is not None:
            return refused
    aws, cloud, ssm = _open_session(config, args, dep, boundary)
    refused = _check_start_role(aws)                                # 신원 확인(읽기만): 시작용 역할이 아니면 아무것도 하지 않고 멈춘다 — 정리 모드에도 필요하다
    if refused is not None:
        return refused
    if not args.cleanup_previous:                                # 생성 전제(기본 VPC·서브넷·이미지) 점검은 **새 서버를 만들 때만** 한다 — 정리는 이것이 막혀도 해야 한다(과금 중인 자원이 남는다, 자동 리뷰 #77)
        refused = _creation_preflight(cloud)
        if refused is not None:
            return refused
    refused = _take_run_lock(out_dir, suffix, stack)
    if refused is not None:
        return refused
    audit = _open_audit(out_dir, suffix, clock, plan_audit)
    if audit is None:
        return 2
    previous = _blocking_previous_runs(cloud, out_dir, audit, suffix)
    if previous is None:
        return 2
    if args.cleanup_previous:
        return _cleanup_previous_runs(previous, config, args, boundary, audit)
    if previous:
        print(mask(previous_runs_message(previous)))
        return 2
    return _run_check_and_report(args, dep, cloud, ssm, aws, audit, out_dir, suffix, clock, run_id, started)


if __name__ == "__main__":
    raise SystemExit(main())
