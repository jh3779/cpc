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
import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from botocore.exceptions import BotoCoreError, ClientError

from .audit import AuditLog
from .aws_session import (ENV_START_BOUNDARY, ChangeNotConfirmed, create_session, require_change_confirmation, result_suffix,
                          start_config_from_env)
from .boto3_cloud import Boto3Cloud
from .deployer import Deployment, make_approval, prepare_deployment, run_deployment
from .gate import Ledger
from .l2_demo import mask
from .port import CloudError, NotFound, ResourceInUse
from .provision import DESIGN_KINDS, FileIntentLog, ProvisionPolicy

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

    def delete_kind(kind: str) -> None:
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

    def note(msg: str) -> None:
        if msg not in errors:                                            # 반복 중 같은 오류를 계속 쌓지 않는다
            errors.append(msg)

    recorded_servers = [i for i in created_ids if str(i).startswith("i-")]      # 생성 때 기록한 서버 ID — 식별 태그가 빠진 서버도 찾는다(자동 리뷰 #64 3차)

    def find_servers() -> list[Any]:
        """이번 실행의 서버: 계획 ID 태그가 붙은 것 + **기록한 ID**로 아직 남아 있는 것(태그가 없어도). 태그만 보면 태그가 빠진 서버를 '없다'로 오인해 실행 중인 서버의 역할·프로파일을 먼저 지운다."""
        found = mine(["instance"])
        if recorded_servers:
            known = {r.id for r in found}
            found += [r for r in cloud.list_inventory(["instance"]) if r.id in recorded_servers and r.id not in known]
        return found

    def drain_instances() -> bool:
        """서버가 **사라질 때까지** 종료 요청과 조회를 상태 기반으로 반복한다(전체 제한 시간 `wait`). 조회가 일시적으로 실패했다가 회복돼도 다음 반복에서 종료 요청을 다시 보낸다.
        **서버가 사라진 것을 확인했을 때만 True**를 돌려준다. 제한 시간이 지났거나(종료 실패) 조회가 끝내 안 돼 확인하지 못했으면 False — 호출하는 쪽이 서버가 쓰는
        자원(디스크·프로파일·역할·보안 그룹)을 지우지 않고 보류한다(실행 중인 서버에서 역할·프로파일을 떼면 SSM 접근이 끊긴다)."""
        start = monotonic()
        while True:
            try:
                servers: list[Any] | None = find_servers()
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

    def step(label: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as exc:                                         # 한 단계의 실패가 다음 단계를 막지 않는다
            errors.append(f"{label}:{type(exc).__name__}")

    gone = {"ok": False}                                                 # 서버 종료를 **확인한** 경우에만 True — 예외·시간 초과·조회 불가는 모두 False(fail-closed)

    def drain_step() -> None:
        gone["ok"] = drain_instances()

    step("instance", drain_step)
    step("db_instance", lambda: delete_kind("db_instance"))     # EC2 서버와 직접 의존하지 않는다(보안 그룹만 같이 쓴다) — 서버가 안 지워져도 먼저 지운다
    for kind in ("volume", "instance_profile", "role", "security_group"):
        if gone["ok"]:
            step(kind, lambda k=kind: delete_kind(k))
        else:
            note(f"held:{kind}:server_not_terminated")                   # 서버가 남았거나 종료를 확인하지 못했다 — 의존 자원은 지우지 않고 남긴다
    plan_uses_db = plan_kinds is None or "db_instance" in plan_kinds   # 모르면(안 넘기면) 안전하게 "DB를 쓴다"로 본다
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
    if saw_unknown_kind:
        return [*left, UNKNOWN_LEFT_OVER], errors                      # 확인되지 않은 종류가 있으면(기존과 같이) 태그 빠진 자원 추가 확인 없이 바로 반환 — 이미 확인된 다른 종류의 결과는 버리지 않는다
    for rid in created_ids:                                              # 태그 조회만 믿지 않는다: 생성 때 기록한 ID가 아직 있으면(태그가 빠진 자원 포함) 남은 자원이다 — 지우지는 않고 알린다
        if rid in left:
            continue
        try:
            cloud.get(rid)
            left.append(rid)
        except NotFound:
            pass
        except Exception as exc:                                         # 있는지 없는지 모르면 정상으로 보지 않는다
            errors.append(f"final_get:{rid}:{type(exc).__name__}")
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="L2 C4 — 실제 AWS SSM 접속 1회(시작용 역할, 소유자 승인 뒤에만)")
    ap.add_argument("--dry-run", action="store_true", help="AWS에 연결하지 않고 계획·승인 요청문·점검표만 보인다")
    ap.add_argument("--approve", action="store_true", help="시작 시험 승인 표시(SERVER_GUARD_ALLOW_START_AWS=1과 같다)")
    ap.add_argument("--keep", action="store_true", help="정리하지 않고 남긴다(과금이 이어진다)")
    ap.add_argument("--no-plugin", action="store_true", help="터미널 입출력 확인을 건너뛴다")
    ap.add_argument("--online-timeout", type=float, default=600.0, help="SSM Online 대기 시간(초)")
    args = ap.parse_args(argv)

    started = datetime.now(UTC)
    run_id = uuid.uuid4().hex[:8]
    audit = AuditLog(lambda: datetime.now(UTC))
    prep = build_deployment(started, run_id=run_id, audit=audit)
    if not prep.ok:
        print(f"계획을 만들지 못했다: {prep.code} {prep.reasons}")
        return 2
    dep = prep.deployment
    assert dep is not None
    print("=" * 70, "\n승인 요청문(승인하면 아래 계획 그대로만 만든다)\n" + "=" * 70)
    print(mask(dep.request_text))
    config = start_config_from_env()
    boundary = os.environ.get(ENV_START_BOUNDARY)
    print("\n설정 점검(값은 출력하지 않는다): "
          f"시작용 역할 {'있음' if config.role_arn else '없음'} · MFA {'있음' if config.mfa_serial else '없음'} · 계정 {'있음' if config.expected_account else '없음'} · "
          f"리전 {config.region} · 권한 경계 {'있음' if boundary else '없음'} · 승인 표시 {'있음' if (args.approve or os.environ.get('SERVER_GUARD_ALLOW_START_AWS') == '1') else '없음'}")
    if args.dry_run:
        print("\n--dry-run: AWS에 연결하지 않았다. 위 점검표에서 '없음'을 채운 뒤 --dry-run 없이 실행한다(docs/05_execution/guides/시작-시험-실행-가이드-20261127.md).")
        return 0
    if not boundary:
        print(f"{ENV_START_BOUNDARY}(권한 경계 정책 ARN)가 필요하다 — 시작용 정책은 권한 경계 없는 역할 생성을 거부한다. 실행하지 않았다.")
        return 2
    try:
        require_change_confirmation(
            "[시작 시험(l2_start_check)] 위 계획대로 **실제 AWS(시드니)에 서버 1대·보안 그룹·IAM 역할·프로파일·데이터 디스크 1GB를 만들고**, SSM 세션을 1회 시작한 뒤, "
            "**이번에 만든 자원을 모두 지웁니다**(태그가 이번 계획 ID인 것만). 요금은 단가를 확인하지 못했고 서버는 몇 분 동안 켜집니다.")
    except ChangeNotConfirmed as exc:
        print(exc)
        return 1
    aws = create_session(config, allow_real_calls=True if args.approve else None, purpose="start")
    aws.require_valid()
    cloud = Boto3Cloud(aws.region, session=aws.session, role_permissions_boundary=boundary)
    ssm = cloud.ssm
    try:                                                         # 변경 전 사전 점검(읽기만): 신원·기본 VPC·서브넷·이미지 파라미터. 하나라도 안 되면 아무것도 만들지 않고 멈춘다
        arn = aws.session.client("sts").get_caller_identity()["Arn"]
        if "assumed-role/sg-start-test/" not in arn:
            print("맡은 역할이 시작용 역할(sg-start-test)이 아니다 — 실행하지 않았다")
            return 2
        preflight(cloud)
    except (CloudError, ClientError, BotoCoreError) as exc:
        print(mask(f"사전 점검에 실패해 아무것도 만들지 않았다: {type(exc).__name__} {exc}"))
        return 2
    out_dir = Path("results")
    out_dir.mkdir(exist_ok=True)
    intents = FileIntentLog(out_dir / f"l2_start_intents_{run_id}.json")
    approval = make_approval(dep, request_id=f"req-{run_id}", approver="owner", policy_version="l2-start", now=started)
    plugin = None if args.no_plugin else make_plugin_check(aws.session, aws.region)
    suffix = result_suffix(aws.region)
    rep = StartCheckReport(plan_id=dep.plan.plan_id)
    try:
        run_check(cloud=cloud, ssm=ssm, deployment=dep, approval=approval, audit=audit, intents=intents, now=datetime.now(UTC),   # 승인 뒤 시간이 흘렀으므로 지금 시각으로 게이트를 본다
                  policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), plugin_check=plugin, keep=args.keep, online_timeout=args.online_timeout, report=rep)
    except BaseException:                                           # Ctrl+C 같은 중단에도 만든 자원 목록이 보고서에 남게 한다
        rep.problems.append("실행이 중단되었다(정리가 끝나지 않았을 수 있다)")
        raise
    finally:
        (out_dir / f"l2_start{suffix}.md").write_text(report_markdown(rep, region=aws.region, started=started), encoding="utf-8")
        (out_dir / f"l2_start_audit{suffix}.jsonl").write_text("\n".join(audit.to_lines()) + "\n", encoding="utf-8")
    print(f"\n결과 기록: results/l2_start{suffix}.md — {'합격' if rep.passed else '합격 아님'}")
    if not rep.passed:
        raise StartCheckFailed("시작 시험이 합격하지 못했다 — results/l2_start*.md의 '문제점'을 확인한다")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
