"""웹 API(`api.py`)의 배포·정리 화면이 **무엇과 대화할지** 고르는 실행 백엔드.

`SERVER_GUARD_WEB_BACKEND`(서버 시작 때 한 번 읽는다):
- `mock`(기본, 설정이 없을 때): 지금까지의 스텁 그대로 — 메모리 상태만 바꾸고 게이트·클라우드를 부르지 않는다(D-069·D-073).
- `engine`: **실제 게이트·지문 대조·정리 파이프라인**을 가상 환경(`FakeCloud`) 위에서 돌린다. 실제 AWS는 부르지 않는다.
- `aws`: 같은 엔진을 **실제 AWS**(`Boto3Cloud`) 위에서 돌린다. 세션은 `aws_session`의 가드를 그대로 쓴다 — 승인 표시·역할 ARN·MFA 시리얼·
  승인 계정·리전이 맞지 않으면 **MFA 코드를 묻기 전에** 서버가 시작되지 않는다. MFA 코드는 서버를 띄운 터미널에서 사람이 입력한다(웹으로 받지 않는다).
  정리는 정리용 역할(`sg-cleanup-test`)로 한다. **배포(생성)는 aws 모드에서 닫혀 있다** — 배포가 중간에 끊겼을 때 재시작 복구를 끝낼 역할(인스턴스 프로파일·RDS 읽기)이 없어서다(#200 2차 리뷰, 실제 배포 시험은 `l2_start_check`).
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

import dataclasses
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, TypeVar

from .audit import AuditLog, AuditLogCorrupt
from .backup import BackupVerifier
from .clock import SimClock
from .deployer import Deployment, make_approval, recover_deployments, resume_deployment, run_deployment
from .gate import Ledger
from .ops_status import OpsReport, collect_ops_status
from .detectors import LEFTOVER_LOG_GROUP
from .executor import (
    RETENTION_ACTION, RETENTION_DAYS, RETENTION_SAFE_AGE, UNRESOLVED_RESULTS, DurableIntentLog, IntentLog, PowerMark, RetentionCode, ensure_snapshot, power_marks,
    resume, start_target_denial,
)
from .model import restore_depth_ok
from .extra_resources import (BLOCKING_REASONS, CHOICES, EXTRA_KIND_UNREADABLE, STATUS_BY_REASON, ExtraDecisions, ExtraResourceProposer, is_cpc_created)

EXTRA_REASONS = frozenset(STATUS_BY_REASON) | {EXTRA_KIND_UNREADABLE}      # 추가 자원 제안 항목의 사유 — 규칙 제안에는 없다
from .pipeline import ApprovalRequest, Item, Pipeline, RuleProposer, StepResult, restore_item, retention_item
from .port import CloudError, NotFound
from .provision import DESIGN_KINDS, CreateIntentLog, ProvisionPolicy
from .provision_expiry import RuleAndExpiryProposer

ENV_WEB_BACKEND = "SERVER_GUARD_WEB_BACKEND"
ENV_WEB_RESTORE_CHECK = "SERVER_GUARD_WEB_RESTORE_CHECK"   # engine 모드 선택: "content"면 격리 복원 검사(모의 포트)를 게이트에 연결한다
ENV_WEB_STATE_DIR = "SERVER_GUARD_WEB_STATE_DIR"   # aws 모드 필수: 감사 기록·삭제/생성 의도 기록을 남길 폴더(재시작 뒤 복구 근거, 저장소 밖 로컬 경로)
MODES = ("mock", "engine", "aws", "aws-start")
MODE_LABELS = {
    "mock": "모의 응답 · 실제 AWS 미연결 · 게이트 미실행",
    "engine": "가상 환경 · 실제 게이트 실행 · 실제 AWS 미연결",
    "aws": "실제 AWS · 실제 게이트 실행",
    "aws-start": "실제 AWS 배포 · 시작용 역할 · 실제 게이트 실행",
}
WEB_APPROVER = "owner"              # 웹 화면에서 승인한 사람(이 서버는 127.0.0.1 전용이라 소유자 본인으로 본다)
POLICY_VERSION = "web-v1"
SCOPE_TAG = ("env", "test")         # 정리 대상 범위(시험 태그) — 실제 AWS의 정리용 권한 정책과 같은 범위
MAX_REMEMBERED_PLANS = 100          # 서버가 기억하는 준비된 배포 수(오래된 것부터 버린다)
KST = timezone(timedelta(hours=9))
_Result = TypeVar("_Result", bound="StepResult | None")   # 운영 화면 조치 한 건의 결과(중지는 다시 제안에서 빠지면 None)
RetentionTargetDenial = Literal["not_a_leftover_log_group", "target_unavailable", "policy_not_allowed", RetentionCode.ALREADY_SET]


_ACCOUNT_NUMBER = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")


def _mask_account(text: str) -> str:
    return _ACCOUNT_NUMBER.sub("<ACCT>", str(text))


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


class VirtualWait:
    """가상 환경의 기다림: 실제로 잠들지 않고 숫자만 흘린다(가상 클라우드는 기다릴 필요가 없다 — 되돌리기가 실제 시간으로 몇 분씩 멈추지 않게)."""

    def __init__(self) -> None:
        self.t = 0.0

    def sleep(self, seconds: float) -> None:
        self.t += max(0.0, seconds)

    def monotonic(self) -> float:
        return self.t


class RealClock:
    """실제 시간. advance()는 실제로 잔다(파이프라인의 백업·복원 검사 대기가 이 위에서 돈다)."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def advance(self, delta: timedelta) -> None:
        time.sleep(max(0.0, delta.total_seconds()))


# ---------------------------------------------------------------- 배포
class SessionUnavailable(Exception):
    """배포용 세션을 만들지 못했다(MFA 실패·만료·거부 등) — 이때만 실행 칸을 되돌린다. 세션을 만든 뒤의 실패는 칸을 쓴 것으로 남긴다(#221 리뷰)."""


CONSOLE_IAM_USERS = "https://console.aws.amazon.com/iam/home#/users"
CONSOLE_IAM_ROLES = "https://console.aws.amazon.com/iam/home#/roles"
START_TEMPLATE_PATH = "docs/02_technical-design/policies/CFN템플릿-시작용-v01.json"   # 마법사(scripts/web_aws_setup.sh)의 TEMPLATE·STACK과 같다 — 시험이 대조
START_STACK_NAME = "sg-start-permissions"
_REGION_RE = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]")


def stack_console_link(region: str) -> str:
    """CloudFormation 「스택 생성」 콘솔 주소 — 리전 이름이 형식에 맞을 때만 주소에 넣고, 아니면 리전 없는 주소로 둔다."""
    if _REGION_RE.fullmatch(region or ""):
        return f"https://{region}.console.aws.amazon.com/cloudformation/home?region={region}#/stacks/create"
    return "https://console.aws.amazon.com/cloudformation/home#/stacks/create"


def _create_steps(region: str) -> str:
    return (f"AWS 콘솔에 관리자로 로그인해(리전 {region}) CloudFormation → 스택 생성 → 「템플릿 파일 업로드」에서 "
            f"저장소의 {START_TEMPLATE_PATH}를 올리고, 스택 이름 {START_STACK_NAME}로 만들어 주세요"
            f"(처음 한 번 · 약 2분 · 관리자 CLI 키는 필요 없어요 · 마지막 화면의 IAM 리소스 생성 확인란에 체크)")


WIZARD_ALT = "관리자 CLI 프로파일이 이미 있다면 터미널의 「bash scripts/web_aws_setup.sh」도 같은 스택을 만들어요."


def _setup_help(region: str) -> str:
    """역할이 **없을 때**(NoSuchEntity)의 할 일 — 콘솔 업로드가 먼저(관리자 콘솔 로그인 한 번, 관리자 CLI 키 불필요), 마법사는 대안
    (2026-12-04 소유자 지적: 관리자 CLI를 쓸 거면 굳이 CPC를 쓸 이유가 없다)."""
    return (f"{_create_steps(region)}. 만든 뒤 「다시 확인」을 누르면 돼요. 같은 이름의 정책(sg-start-boundary·sg-start-tester)이 남아 있으면 "
            f"스택이 이름이 겹쳐 실패해요 — 그때는 IAM에서 남은 것을 먼저 확인해요. {WIZARD_ALT}")


FIXED_IAM_NAMES = "역할 sg-start-test·정책 sg-start-boundary·sg-start-tester"   # 템플릿이 만드는 고정 이름(이름이 겹치면 스택이 실패한다)
START_GUIDE = "docs/05_execution/guides/시작-시험-실행-가이드-20261127.md 2-0"


def _access_denied_help(region: str) -> str:
    """테스터가 역할을 **읽지 못할 때**(AccessDenied 등) — 역할이 없을 수도, 테스터 권한만 빠졌을 수도, 손으로 만든 역할이 있을 수도 있다.
    스택 유무로는 가를 수 없으므로 고정 이름 셋이 **모두 없음**을 관리자가 IAM에서 확인한 뒤에만 새 스택으로 보낸다(#241 리뷰 2차)."""
    return (f"테스터 sg-tester가 역할을 읽지 못했어요. 관리자로 IAM에서 {FIXED_IAM_NAMES}가 있는지 먼저 봐 주세요. "
            f"셋 다 없으면: {_create_steps(region)}. 하나라도 있으면 새 스택은 이름이 겹쳐 실패해요 — 스택 {START_STACK_NAME}로 만든 것이면 "
            f"sg-tester에 sg-start-tester가 붙어 있는지 확인하고, 손으로 만든 것이면 사용처를 확인한 뒤 지우고 템플릿으로 다시 만들어요({START_GUIDE}). {WIZARD_ALT}")


def _existing_role_help() -> str:
    """역할은 **이미 있는데** 정책이 없거나 끝까지 확인하지 못했을 때 — 새 스택은 이름이 겹쳐 실패한다. CPC가 받는 역할은 템플릿 스택이 만든 것뿐이라
    손으로 정책만 붙이라고 하지 않는다(신뢰 정책까지 맞아야 하는데 연결 확인은 신뢰 정책을 읽지 않는다 — #241 리뷰 2차)."""
    return (f"역할이 이미 있어 새 스택을 만들면 이름이 겹쳐 실패해요. CPC가 쓰는 역할은 템플릿 스택 {START_STACK_NAME}이 만든 것뿐이에요(신뢰 정책·경계까지 맞아야 해서). "
            f"그 스택으로 만든 역할이면 CloudFormation의 드리프트 감지로 바뀐 곳을 보고 스택대로 되돌려요. 손으로 만든 역할이면 고치지 말고, "
            f"사용처를 확인한 뒤 지우고 템플릿으로 다시 만들어요({START_GUIDE}). 테스터 sg-tester에 읽기 권한(sg-start-tester)이 붙어 있는지도 확인해요.")


def _check(key: str, label: str, status: str, detail: str = "", help: str | None = None, link: str | None = None) -> dict[str, Any]:
    return {"key": key, "label": label, "status": status, "detail": detail, "help": help, "link": link}


def _start_connection_check_impl(config: Any) -> list[dict[str, Any]]:
    """실제 배포 모드의 **연결 확인** — 테스터 프로파일로 AWS를 **읽기만** 한다(MFA 없이, 아무것도 만들지 않음).
    ① 키가 유효한가(`sts:GetCallerIdentity`, 권한 불필요) ② 승인한 계정인가 ③ 역할을 맡을 수 있는 사용자(`sg-tester`)인가
    ④ 시작용 역할이 있고, 붙은 정책이 **저장소 정책과 같은가** — 인라인 정책 `sg-start-v03` 본문이 저장소 `IAM정책-시작용-v03.json`과 같고,
    다른 인라인 정책·관리형 정책이 하나도 없어야 한다(시작 시험 가이드 2-4의 합격 조건과 같은 `l2_start_policy_check.check_attachment`, 모든 쪽을 읽고
    읽지 못하면 합격으로 넘기지 않음 — #233 리뷰). 테스터 정책이 이 역할에만 `iam:ListRolePolicies`·`GetRolePolicy`·`ListAttachedRolePolicies`를 허용한다.
    권한 경계·MFA 장치는 테스터 권한으로 읽지 않으므로 「승인할 때 AWS가 확인」(unchecked)으로 둔다 — 확인하지 않은 것을 ✅로 말하지 않는다.
    응답·메시지에 계정 번호를 싣지 않는다(오류 원문도 싣지 않고 코드 이름만)."""
    from . import aws_session as aws
    from .l2_start_policy_check import DEFAULT_POLICY, START_POLICY_NAME, check_attachment
    from botocore.exceptions import BotoCoreError, ClientError
    role_name = config.role_arn.rsplit("/", 1)[-1]
    later = [_check("boundary", "권한 경계 sg-start-boundary", "unchecked", "승인할 때 AWS가 확인해요(테스터 권한으로는 읽지 않아요)."),
             _check("mfa", "MFA 장치", "unchecked", "승인할 때 요청서에 넣는 코드로 AWS가 확인해요.")]
    configure = f"터미널에서 「aws configure --profile {config.profile}」로 sg-tester 사용자의 접근 키를 넣어 주세요(키는 CPC가 받지 않아요)."

    def rest(*keys: str) -> list[dict[str, Any]]:
        labels = {"account": "승인한 계정", "tester": "역할을 맡을 사용자", "role": f"시작용 역할 {role_name}"}
        return [_check(k, labels[k], "unchecked", "앞 단계가 막혀 확인하지 않았어요.") for k in keys] + later

    try:
        session = aws.boto3.Session(profile_name=config.profile, region_name=config.region)
        ident = session.client("sts").get_caller_identity()
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "unknown")
        return [_check("credentials", f"프로파일 {config.profile}의 키", "fail", f"AWS가 키를 받지 않았어요({code}).", configure, CONSOLE_IAM_USERS)] + rest("account", "tester", "role")
    except BotoCoreError as exc:
        name = type(exc).__name__
        detail = ("프로파일이 없거나 키가 없어요." if name in ("ProfileNotFound", "NoCredentialsError", "PartialCredentialsError")
                  else f"AWS에 연결하지 못했어요({name}) — 인터넷 연결을 확인해 주세요.")
        return [_check("credentials", f"프로파일 {config.profile}의 키", "fail", detail, configure, CONSOLE_IAM_USERS)] + rest("account", "tester", "role")
    checks = [_check("credentials", f"프로파일 {config.profile}의 키", "ok", "AWS가 키를 확인했어요.")]
    if ident.get("Account") != config.expected_account:
        return checks + [_check("account", "승인한 계정", "fail", "이 키는 승인한 계정과 다른 계정의 키예요(번호는 보이지 않아요).",
                                "서버 설정(SERVER_GUARD_ACCOUNT_ID)과 같은 계정의 sg-tester 키를 프로파일에 넣어 주세요.", CONSOLE_IAM_USERS)] + rest("tester", "role")
    checks.append(_check("account", "승인한 계정", "ok", "승인한 계정이에요."))
    arn = str(ident.get("Arn", ""))
    if not arn.endswith(":user/sg-tester"):
        checks.append(_check("tester", "역할을 맡을 사용자", "fail", "시작용 역할은 IAM 사용자 sg-tester만 맡을 수 있어요(다른 사용자·root의 키예요).",
                             "IAM에서 sg-tester 사용자의 접근 키를 만들어 프로파일에 넣어 주세요.", CONSOLE_IAM_USERS))
    else:
        checks.append(_check("tester", "역할을 맡을 사용자", "ok", "sg-tester 사용자예요."))
    try:
        names = session.client("iam").list_role_policies(RoleName=role_name).get("PolicyNames", [])
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "unknown")
        if code == "NoSuchEntity":                               # 역할이 없다 → 새 스택(콘솔 업로드)
            checks.append(_check("role", f"시작용 역할 {role_name}", "fail", "역할이 없어요.", _setup_help(config.region), stack_console_link(config.region)))
        else:                                                    # 읽지 못했다 → 스택이 있는지부터(없으면 새 스택, 있으면 테스터 권한)
            checks.append(_check("role", f"시작용 역할 {role_name}", "fail", f"역할을 읽지 못했어요({code}) — 역할이 없거나 테스터 권한 정책(sg-start-tester)이 아직 없어요.",
                                 _access_denied_help(config.region), CONSOLE_IAM_ROLES))   # 먼저 IAM에서 고정 이름이 있는지 본다
        return checks + later
    except BotoCoreError as exc:
        checks.append(_check("role", f"시작용 역할 {role_name}", "fail", f"AWS에 연결하지 못했어요({type(exc).__name__}).", None, None))
        return checks + later
    if START_POLICY_NAME not in names:
        checks.append(_check("role", f"시작용 역할 {role_name}", "fail", f"역할은 있지만 시작용 정책 {START_POLICY_NAME}이 붙어 있지 않아요.", _existing_role_help(), CONSOLE_IAM_ROLES))
        return checks + later
    try:
        local = json.loads(DEFAULT_POLICY.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        checks.append(_check("role", f"시작용 역할 {role_name}", "fail", f"저장소의 시작용 정책 파일을 읽지 못해 비교하지 못했어요({type(exc).__name__})."))
        return checks + later
    att = check_attachment(local, iam=session.client("iam"), role=role_name, name=START_POLICY_NAME)
    why = "; ".join(_mask_account(d) for d in att.detail[:4])
    if att.status == "same":
        checks.append(_check("role", f"시작용 역할 {role_name}", "ok", f"역할의 정책이 저장소 정책({START_POLICY_NAME})과 같고 다른 정책은 붙어 있지 않아요."))
    elif att.status == "different":
        checks.append(_check("role", f"시작용 역할 {role_name}", "fail", f"역할에 붙은 정책이 저장소 정책과 달라요 — {why}",
                             _existing_role_help(), CONSOLE_IAM_ROLES))  # 이미 있는 역할 — 스택 역할은 드리프트대로, 손으로 만든 역할은 다시 만들기(#241 리뷰 3차)
    else:
        checks.append(_check("role", f"시작용 역할 {role_name}", "fail", f"역할의 정책을 끝까지 확인하지 못했어요 — {why}", _existing_role_help(), CONSOLE_IAM_ROLES))
    return checks + later


start_connection_check = _start_connection_check_impl          # 시험에서 바꿔 끼운다(실제 AWS를 읽지 않게)


class MfaRejected(Exception):
    """AWS가 역할 맡기를 거절했다(AccessDenied) — 대개 MFA 코드가 틀렸거나 이미 쓴 코드다. 화면에 「새 코드로 다시」를 안내한다."""


MFA_REJECTED_MESSAGE = ("MFA 코드가 맞지 않거나 이미 쓴 코드예요 — 인증 앱에 새 코드가 나오면 그 코드로 다시 해 주세요. "
                        "새 코드도 계속 거절되면 역할의 신뢰 정책이 다를 수 있어요 — 템플릿 스택으로 만든 역할인지 확인해 주세요.")   # AWS는 둘을 같은 AccessDenied로 준다
_SCREEN_MFA_CODE = re.compile(r"[0-9]{6}")                  # ASCII 숫자만(전각 숫자 등 유니코드 숫자는 받지 않는다)


def valid_mfa_code(code: Any) -> bool:
    return isinstance(code, str) and _SCREEN_MFA_CODE.fullmatch(code) is not None


class ScreenMfa:
    """aws-start: 화면에서 받은 MFA 코드를 **그 계획의 세션을 만들 때 한 번만** 쓴다.
    코드는 이 객체의 메모리에만 두고, 쓰거나 요청이 끝나면 바로 버린다 — 파일·기록·로그·응답에 남기지 않는다.
    화면이 코드를 주지 않았으면(옛 화면·서버를 켤 때·자동 정리) 예전처럼 서버 터미널에 묻는다."""

    def __init__(self, session_for: Callable[..., Any], live: Callable[[str], bool]) -> None:
        self._codes: dict[str, str] = {}
        self._lock = threading.Lock()
        self._session_for, self._live = session_for, live

    def take(self, plan_id: str) -> str | None:
        with self._lock:
            return self._codes.pop(plan_id, None)

    def offer(self, plan_id: str, code: str) -> None:
        if not valid_mfa_code(code):
            raise WebActionError(400, "MFA 코드는 숫자 6자리예요.")
        with self._lock:
            self._codes[plan_id] = code

    def withdraw(self, plan_id: str) -> None:
        with self._lock:
            self._codes.pop(plan_id, None)

    def needed(self, plan_id: str) -> bool:
        """이 계획의 배포 세션이 없거나 곧 끝나면 True — 화면이 되돌리기 전에 코드를 받는다."""
        return not self._live(plan_id)

    def prime(self, plan_id: str, code: str) -> None:
        """되돌리기 전에 세션을 **지금** 만든다(코드가 틀리면 지우기를 시작하지 않고 바로 알린다).
        배포 세션이 살아 있으면 `session_for`가 그 세션을 돌려주므로 코드는 쓰이지 않고 아래에서 버려진다."""
        self.offer(plan_id, code)
        try:
            self._session_for(plan_id, may_prompt=True)
        except WebActionError:
            raise
        except Exception as exc:
            raise WebActionError(503, MFA_REJECTED_MESSAGE if isinstance(exc, MfaRejected) else
                                 f"AWS 세션을 만들지 못했어요({type(exc).__name__}) — 지우기를 시작하지 않았어요.") from None
        finally:
            self.withdraw(plan_id)


class DeployStateStore:
    """실제 배포 모드: 이 서버가 실행한 배포의 기록(계획 ID·만든 자원 ID·종류·실행 시각·되돌리기 상태)을 파일 하나에 둔다.
    서버를 다시 켜도 「이번 배포 되돌리기」와 자동 정리가 이어지게 한다(#221 리뷰). 임시 파일 → fsync → 이름 바꾸기로 원자적으로 쓴다.
    계정 번호는 쓰지 않는다(자원 ID·상태만, 오류 문장은 가린 뒤)."""

    VERSION = 2

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, dict[str, Any]]:
        """없으면 빈 기록. 읽을 수 없거나 형식이 틀리면 예외 — 무엇을 만들었는지 모르는 채로 새로 시작하지 않는다."""
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] not in (1, self.VERSION) or not isinstance(data.get("plans"), dict)):
            raise ValueError("배포 기록 형식이 예상과 다르다")
        if data["version"] == 1:
            # 이전 파일은 읽기만 한다. 다음 원자적 저장부터 v2로 기록해 v1 실행기의 시작을 막는다.
            for plan in data["plans"].values():
                if not isinstance(plan, dict):
                    raise ValueError("invalid deployment")
                td = plan.get("teardown")
                if isinstance(td, dict) and td:
                    td.setdefault("ledger_pending", [])
        return data["plans"]

    def save(self, plans: dict[str, dict[str, Any]]) -> None:
        body = json.dumps({"version": self.VERSION, "plans": plans}, ensure_ascii=False, sort_keys=True).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".deploy-state-")
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(body)
                stream.flush()
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)
        if os.name == "posix":
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)


def _timer(delay: float, fn: Callable[[], None]) -> Any:
    t = threading.Timer(max(0.0, delay), fn)
    t.daemon = True                                     # 기다리는 동안은 서버 종료를 막지 않는다(다시 켜면 기록에서 다시 건다). 지우는 일 자체는 종료를 기다린다
    t.start()
    return t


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
                 audit: AuditLog | None = None, intents_factory: Callable[[], CreateIntentLog] | None = None,
                 disabled_reason: str = "이 서버 설정에서는 배포(생성)를 하지 않아요.", ledger: Any | None = None,
                 expected_role_arn: str | None = None, reader_for: Callable[[str], Any] | None = None,
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
                 supported_kinds: tuple[str, ...] = DESIGN_KINDS, store: DeployStateStore | None = None,
                 auto_teardown_after: timedelta | None = None, schedule: Callable[[float, Callable[[], None]], Any] = _timer,
                 recheck_unknown: Callable[[str, Any], tuple[list[str], list[Any]]] | None = None,
                 app_checker: Callable[[str, str, str], dict[str, Any]] | None = None,
                 connection_check: Callable[[], list[dict[str, Any]]] | None = None) -> None:
        self._cloud_for = cloud_for
        self._connection_check = connection_check   # aws-start: 연결할 때 실제 AWS를 읽기만 해 확인한다(실패 항목이 있으면 연결하지 않는다)
        self._recheck_unknown = recheck_unknown      # aws-start: 복구에서 확정 못 한(unknown) 자원을 의도 기록·클라우드와 다시 대조한다 → (찾은 자원 ID, 아직 모르는 것)
        self._store = store                          # aws-start: 실행한 배포의 기록(재시작 뒤에도 되돌리기·자동 정리)
        self.auto_teardown_after = auto_teardown_after   # aws-start: 만든 뒤 이 시간이 지나면 서버가 스스로 되돌린다(D-091의 1시간 안 정리)
        self._schedule = schedule
        self.supported_kinds = supported_kinds       # 게이트가 받는 자원 종류(aws-start는 시작용 권한 v03이 만들고 지울 수 있는 것만)                  # None = 이 모드에서는 배포(생성)를 하지 않는다
        self._app_checker = app_checker              # aws-start: (계획 ID, 서버 ID, 한 줄 명령) → 서버 안에서 SSM 비대화형 세션으로 실행한 결과
        self.run_ledger = ledger                     # aws-start: 실행 상한 원장(web_deploy.DeployLedger) — 세션을 만들기 전에 한 칸을 쓴다
        self.expected_role_arn = expected_role_arn   # aws-start: 이 서버가 맡는 시작용 역할 — 화면에 붙여 넣은 ARN을 이것과 대조한다
        self._reader_for = reader_for                # aws-start: 이미 만든 세션으로만 읽는다(새 MFA를 묻지 않는다)
        self._sleep, self._monotonic = sleep, monotonic
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.disabled_reason = disabled_reason       # 배포를 닫은 이유(화면에 그대로 보인다)
        self._plans: OrderedDict[str, Deployment] = OrderedDict()
        self._state: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._persist_lock = threading.Lock()        # 기록 쓰기는 한 번에 하나 — 먼저 찍은 상태가 늦게 써져 나중 상태를 덮지 않게(#221 리뷰)
        self.ledger = Ledger()
        self.audit = audit if audit is not None else AuditLog(self._now)
        # 생성 의도 기록. aws 모드는 파일판(`FileIntentLog`)을 **요청마다 새로 연다**(파일판은 한 객체를 한 스레드에서만 쓴다) — 재시작 뒤 복구 근거
        shared = CreateIntentLog()
        self._intents_factory = intents_factory or (lambda: shared)
        self._store_broken = False                   # 실행 기록을 쓰지 못한 적이 있다 — 새 배포를 막는다(다시 켜야 풀린다)
        self._journal_lock = threading.Lock()
        self._replay_scheduled = False
        if store is not None:
            seen_attempts: set[str] = set()
            for plan_id, rec in store.load().items():
                td = dict(rec.get("teardown") or {})
                pending = td.get("ledger_pending", [])
                if not isinstance(pending, list):
                    raise ValueError("invalid teardown journal")
                for item in pending:
                    if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                            or not re.fullmatch("[0-9a-f]{32}", item["id"]) or item["id"] in seen_attempts
                            or item.get("outcome", "") not in (None, "done", "left", "failed", "unconfirmed")
                            or type(item.get("left_count")) is not int or item["left_count"] < 0
                            or not all(type(item.get(k)) is bool for k in ("intent_written", "auto", "audit_due", "note_due"))
                            or (item["outcome"] == "unconfirmed" and not self._valid_unconfirmed(item))):
                        raise ValueError("invalid teardown record")
                    seen_attempts.add(item["id"])
                    if item["outcome"] is None:
                        self._restore_teardown_result(plan_id, td, item)
                if td.get("status") == "running":            # 지우는 도중에 서버가 멈췄다 — 결과를 모르므로 다시 지울 대상이다
                    td = {**td, "status": "failed", "left": [], "errors": ["서버가 정리 도중 멈춤 — 다시 지워요"], "auto": bool(td.get("auto"))}
                interrupted = rec.get("phase") == "executing"   # 만드는 도중에 서버가 멈췄다 — 무엇이 만들어졌는지 모르니 바로 지울 대상이다
                if interrupted and not td:
                    td = {"status": "failed", "left": [], "errors": ["서버가 배포 도중 멈춤 — 만든 것을 지워요"], "auto": True}
                started = datetime.fromisoformat(rec.get("started_at") or rec["executed_at"])
                self._state[plan_id] = {"connected": False, "approval": "executed", "created": list(rec.get("created", [])),
                                        "kinds": list(rec.get("kinds", [])), "started_at": started, "phase": "executed",
                                        "executed_at": datetime.fromisoformat(rec["executed_at"]) if rec.get("executed_at") else started,
                                        "teardown": td or None, "unknown": list(rec.get("unknown") or []), "app": rec.get("app")}

            self.replay_teardown_records()

    def _restore_teardown_result(self, plan_id: str, td: dict[str, Any], item: dict[str, Any]) -> None:
        """시작 시 검증된 감사 원장에서 상태 파일에 빠진 결과를 찾는다. 세션 준비보다 먼저 실행한다."""
        rows = self.audit.for_request("teardown/" + item["id"])
        results = [row for row in rows if row.get("event") != "intent"]
        if not results:
            return  # 의도만으로 성공을 추정하지 않는다.
        if len(results) != 1:
            raise AuditLogCorrupt("conflicting teardown results")
        row = results[0]
        details = row.get("details")
        if row.get("code") == "deploy_teardown_unconfirmed":
            # 닫는 기록은 썼는데 상태 파일에 반영하기 전에 멈췄다. 지금 시도 자체는 이 기록으로 닫을 수 없다.
            closed = dict(item, outcome="unconfirmed", audit_due=False, note_due=False,
                          confirmed_by=details.get("confirmed_by") if isinstance(details, dict) else None)
            if (row.get("resource_id") != plan_id or row.get("event") != "held" or td.get("attempt_id") == item["id"]
                    or not self._valid_unconfirmed(closed)
                    or details != {"auto": item["auto"], "confirmed_by": closed["confirmed_by"]}):
                raise AuditLogCorrupt("inconsistent teardown result")
            if self._confirming_result(plan_id, closed["confirmed_by"], item["id"]) is True:
                item.update(closed)
            else:
                # 닫는 기록만 믿고 대기를 풀지 않는다. 근거는 기록 재생이 다시 읽는다 — 근거가 못 되면 대조 대상으로 남기고,
                # 원장을 읽지 못한 것이면 읽힐 때까지 기다린다(읽지 못했다고 사람의 대조로 넘기지 않는다).
                item.update(closed, audit_due=True)
            return
        outcomes = {"deploy_teardown_done": "done", "deploy_teardown_left": "left",
                    "deploy_teardown_failed": "failed"}
        outcome = outcomes.get(row.get("code"))
        if (not outcome or row.get("resource_id") != plan_id
                or row.get("event") != ("executed" if outcome == "done" else "held")
                or not isinstance(details, dict) or details.get("auto") is not item["auto"]
                or type(details.get("intent_written")) is not bool
                or type(details.get("left")) is not int or details["left"] < 0
                or (details["left"] > 0) != (outcome == "left")):
            raise AuditLogCorrupt("inconsistent teardown result")
        item.update(outcome=outcome, left_count=details["left"], intent_written=details["intent_written"],
                    audit_due=False)
        # 과거 시도는 기록만 보정한다. 더 나중 시도의 상태를 덮지 않는다.
        if td.get("attempt_id") != item["id"]:
            return
        td.update(status=outcome, auto=item["auto"], left=[], errors=[])
        td.pop("next_retry_at", None)
        if outcome == "left":
            td["left"] = [f"감사 원장에 남은 자원 {details['left']}건 — 상세 확인 필요"]
        elif outcome == "failed":
            td["errors"] = ["감사 원장에서 정리 실패 확인 — 잔여 자원 확인 필요"]

    @staticmethod
    def _valid_unconfirmed(item: dict[str, Any]) -> bool:
        """「결과 미확인」 항목은 잔여 수를 지어내지 않고, 자기 자신이 아닌 뒤 시도 하나를 근거로 가리킨다."""
        other = item.get("confirmed_by")
        return (isinstance(other, str) and re.fullmatch("[0-9a-f]{32}", other) is not None
                and other != item["id"] and item["left_count"] == 0 and item["note_due"] is False)

    @staticmethod
    def _close_interrupted(td: dict[str, Any]) -> None:
        """잠금을 쥔 채로 부른다. 지금 시도가 잔여 0으로 끝났으면, 결과를 모르는 채 중단된 앞선 시도를
        「결과 미확인」으로 닫을 차례에 올린다. 성공으로 적지 않고, 실행 기록에는 결과를 지어내지 않는다.

        결과가 없는데 쓸 기록도 없는 항목(`outcome`이 None, `audit_due`가 False)은 닫을 근거가 못 된다고
        이미 판정해 대조 대상으로 남긴 것이다. 다시 올리지 않는다."""
        current = td.get("attempt_id")
        if td.get("status") != "done" or not isinstance(current, str):
            return
        td["ledger_pending"] = [
            dict(x, outcome="unconfirmed", confirmed_by=current, audit_due=True, note_due=False)
            if x["outcome"] is None and x["audit_due"] and x["id"] != current else x
            for x in td.get("ledger_pending", [])]

    def _confirming_result(self, plan_id: str, attempt: str, closing: str) -> bool | None:
        """`closing` 시도를 닫는 기록의 근거: 같은 계획의 `attempt` 시도가 잔여 0으로 끝났다는 감사 기록 한 건.
        쓸 때와 다시 읽을 때 같이 쓴다.

        True = 있다.
        None = 아직 모른다 — 기다렸다가 기록 재생에서 다시 읽는다. 원장을 읽지 못했거나, 닫는 기록을 쓰기 전이고
               그 시도의 결과 기록이 아직 원장에 없는 경우다.
        False = 근거가 못 된다 — 사람이 대조한다. 결과 기록이 다른 계획의 것이거나 완료가 아니거나 잔여가 남았거나
                둘 이상인 경우, 그리고 닫는 기록은 이미 원장에 있는데 그것이 가리키는 결과 기록이 없는 경우다
                (닫는 기록은 근거를 확인한 뒤에만 쓰므로 기다려도 오지 않는다)."""
        request = "teardown/" + attempt
        try:
            recorded = self.audit.has_event("executed", request_id=request, code="deploy_teardown_done")
            results = [row for row in self.audit.for_request(request) if row.get("event") != "intent"]
            closed = not results and self.audit.has_event("held", request_id="teardown/" + closing,
                                                          code="deploy_teardown_unconfirmed")
        except (OSError, AuditLogCorrupt):
            if self._store is None:
                raise
            return None
        if not results:
            return False if closed else None
        details = results[0].get("details")
        return (recorded and len(results) == 1 and results[0].get("resource_id") == plan_id
                and isinstance(details, dict) and type(details.get("left")) is int and details["left"] == 0)

    def _try_teardown_audit(self, event: str, **kwargs: Any) -> bool:
        try:
            if "request_id" in kwargs:
                row = self.audit.append_once(event, **kwargs)
                return row["resource_id"] == kwargs["resource_id"] and row["details"] == kwargs["details"]
            self.audit.append(event, **kwargs)
            return True
        except (OSError, AuditLogCorrupt):
            if self._store is None:
                raise
            return False

    def replay_teardown_records(self) -> None:
        """클라우드 세션 없이 확정된 결과만 대조한다. 시도별 항목은 항상 교체한다."""
        from .web_deploy import LedgerError
        retry = False
        with self._journal_lock:
            with self._lock:
                for st in self._state.values():
                    if st.get("teardown"):
                        self._close_interrupted(st["teardown"])
                work = [(pid, item) for pid, st in self._state.items()
                        for item in (st.get("teardown") or {}).get("ledger_pending", [])
                        if item["outcome"] is not None]
            work.sort(key=lambda entry: entry[1]["outcome"] == "unconfirmed")   # 근거가 되는 결과를 먼저 쓴다(안정 정렬)
            for pid, item in work:
                outcome, attempt, left = item["outcome"], item["id"], item["left_count"]
                updated = dict(item)
                basis = (self._confirming_result(pid, item["confirmed_by"], attempt)
                         if item["audit_due"] and outcome == "unconfirmed" else None)
                if basis is False:
                    # 근거가 못 되는 결과를 가리킨다. 닫는 기록을 쓰지 않고 대조 대상으로 되돌린다(다시 올리지 않게 쓸 기록 없음으로 둔다).
                    updated = {k: v for k, v in item.items() if k != "confirmed_by"} | {"outcome": None, "audit_due": False}
                    with self._lock:
                        td = self._state[pid]["teardown"]
                        td["ledger_pending"] = [updated if x == item else x for x in td["ledger_pending"]]
                    continue
                if item["audit_due"] and outcome == "unconfirmed":
                    updated["audit_due"] = not (
                        basis and self._try_teardown_audit(
                            "held", request_id="teardown/" + attempt, resource_id=pid, code="deploy_teardown_unconfirmed",
                            details={"auto": item["auto"], "confirmed_by": item["confirmed_by"]}))
                elif item["audit_due"]:
                    updated["audit_due"] = not self._try_teardown_audit(
                        "executed" if outcome == "done" else "held", request_id="teardown/" + attempt,
                        resource_id=pid, code="deploy_teardown_" + outcome,
                        details={"left": left, "intent_written": item["intent_written"], "auto": item["auto"]})
                if item["note_due"] and self.run_ledger is not None:
                    try:
                        self.run_ledger.note_teardown_once(pid, attempt, outcome, left)
                        updated["note_due"] = False
                    except (LedgerError, OSError):
                        pass
                due = updated["audit_due"] or updated["note_due"]
                retry |= due
                with self._lock:
                    td = self._state[pid]["teardown"]
                    if item not in td["ledger_pending"]:
                        continue
                    td["ledger_pending"] = [updated if x == item else x for x in td["ledger_pending"]
                                            if x != item or due]
            if work and not self._persist():
                self._store_broken = True
            schedule = retry and not self._replay_scheduled
            if schedule:
                self._replay_scheduled = True
        if schedule:
            self._schedule(TEARDOWN_RETRY_SECONDS, self._retry_journal)

    def _retry_journal(self) -> None:
        with self._journal_lock:
            self._replay_scheduled = False
        self.replay_teardown_records()

    @property
    def intents(self) -> CreateIntentLog:
        return self._intents_factory()

    def blocked_reason(self) -> str | None:
        """확정하지 못한 배포가 의도 기록에 남아 있거나 실행 기록을 쓰지 못한 적이 있으면 그 사유."""
        if self._store_broken:
            return "배포 기록 파일에 쓰지 못한 적이 있어요 — 디스크·권한을 확인하고 서버를 다시 켜 주세요"
        left = self._intents_factory().unresolved()
        if left:
            return f"확정하지 못한 이전 배포가 {len(left)}건 있어요"
        return None

    @property
    def enabled(self) -> bool:
        return self._cloud_for is not None

    def remember(self, dep: Deployment) -> None:
        with self._lock:
            self._plans[dep.plan.plan_id] = dep
            self._plans.move_to_end(dep.plan.plan_id)
            while len(self._plans) > MAX_REMEMBERED_PLANS:
                old, _ = self._plans.popitem(last=False)
                if (self._state.get(old) or {}).get("approval") != "executed":   # 실행한 배포의 기록은 버리지 않는다(되돌리기·자동 정리 근거)
                    self._state.pop(old, None)

    def _state_for(self, plan_id: str) -> dict[str, Any]:
        return self._state.setdefault(plan_id, {"connected": False, "approval": "pending"})

    def connect(self, plan_id: str, role_arn: str) -> tuple[bool, list[dict[str, Any]]]:
        """역할을 대조하고(정해 둔 역할이 있으면 같아야 함), 연결 확인이 있으면 **실제로 읽어 본 결과**가 모두 실패 없이 나와야 연결한다.
        돌려주는 값: (연결됨, 확인 항목 목록). 확인에서 막히면 연결하지 않고 항목을 그대로 돌려준다(화면이 무엇을 고칠지 보여 준다)."""
        if not self.enabled:
            raise WebActionError(409, self.disabled_reason)
        if self.expected_role_arn is not None and not (isinstance(role_arn, str)
                                                       and hmac.compare_digest(role_arn.strip().encode(), self.expected_role_arn.encode())):
            raise WebActionError(400, "붙여 넣은 역할이 이 서버가 배포에 쓰는 시작용 역할과 달라요 — 서버 설정(SERVER_GUARD_START_ROLE_ARN)과 같은 ARN을 넣어 주세요.")
        checks = list(self._connection_check()) if self._connection_check is not None else []
        connected = not any(c.get("status") == "fail" for c in checks)
        with self._lock:
            self._state_for(plan_id)["connected"] = connected
        return connected, checks

    @property
    def start_role_name(self) -> str | None:
        """이 서버가 배포에 쓰는 시작용 역할의 **이름만**(계정 번호 없이). 정해 둔 역할이 없는 모드면 None."""
        return self.expected_role_arn.rsplit("/", 1)[-1] if self.expected_role_arn else None

    def connect_server_role(self, plan_id: str) -> tuple[bool, list[dict[str, Any]]]:
        """화면에서 ARN을 붙여 넣지 않고 이 서버의 시작용 역할로 연결한다 — 대조할 값이 서버 설정 하나뿐이라 결과는 같은 ARN을 붙여 넣은 것과 같다."""
        if self.expected_role_arn is None:
            raise WebActionError(400, "이 서버에는 정해 둔 시작용 역할이 없어요 — 역할 ARN을 붙여 넣어 주세요.")
        return self.connect(plan_id, self.expected_role_arn)

    def submit(self, plan_id: str, action: str, digest: str, fee_confirmed: bool, approver: str = WEB_APPROVER) -> DeployOutcome:
        with self._lock:
            state = self._state_for(plan_id)
            if action == "hold":
                if state["approval"] in ("executing", "executed"):
                    raise WebActionError(409, "이미 실행 중이거나 실행한 계획이에요 — 보류는 실행 전에만 할 수 있어요.")
                state["approval"] = "held"
                return DeployOutcome(None, True, "held", [], None)
            if action == "resume":
                if state["approval"] in ("executing", "executed"):
                    raise WebActionError(409, "이미 실행 중이거나 실행한 계획이에요.")
                state["approval"] = "pending"
                return DeployOutcome(None, False, "pending", [], None)
            if state["approval"] == "held":
                raise WebActionError(409, "보류 중이에요 — 먼저 검토를 다시 열어 주세요.")
            if state["approval"] in ("executing", "executed"):
                raise WebActionError(409, "이미 승인해 실행한 계획이에요 — 새로 준비해 주세요.")
            if not self.enabled:
                raise WebActionError(409, self.disabled_reason)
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
            blocked = self.blocked_reason()
            if blocked:
                raise WebActionError(409, f"{blocked} — 확정한 뒤 다시 승인해 주세요. 아무것도 만들지 않았어요.")
            if self.auto_teardown_after is not None:        # 실제 배포 모드: 한 번에 서버 한 대(D-091) — 지우지 않은 다른 배포가 있으면 받지 않는다(#221 리뷰)
                others = sorted(pid for pid, st in self._state.items() if pid != plan_id and (st.get("approval") == "executing" or (
                                st.get("approval") == "executed" and (st.get("teardown") or {}).get("status") != "done")))   # 실행 중인 다른 계획도(#221 리뷰)
                if others:
                    raise WebActionError(409, f"지우지 않은 배포({others[0]})가 있어요 — 「이번 배포 되돌리기」로 지운 뒤 다시 승인해 주세요"
                                              "(한 번에 서버 한 대). 아무것도 만들지 않았어요.")
            state["approval"] = "executing"             # 같은 계획의 두 번째 승인이 동시에 들어와도 한 번만 실행한다
        if self.run_ledger is not None:                     # 실행 상한: 세션(MFA)을 만들기 **전에** 한 칸을 쓴다(D-091)
            from .web_deploy import LedgerError, LedgerLimit
            try:
                self.run_ledger.reserve(plan_id)
            except LedgerLimit as exc:
                with self._lock:
                    state["approval"] = "pending"
                raise WebActionError(409, f"{exc} 아무것도 만들지 않았어요.") from None
            except LedgerError as exc:
                with self._lock:
                    state["approval"] = "pending"
                raise WebActionError(503, f"실행 원장을 읽거나 쓰지 못했어요({exc}) — 몇 번 실행했는지 알 수 없어 아무것도 만들지 않았어요.") from None
        with self._lock:                                    # 시작 기록: 클라우드를 부르기 **전에** 파일에 「만드는 중」과 시작 시각을 남긴다(#221 리뷰)
            state["started_at"], state["phase"] = self._now(), "executing"
            state["kinds"] = [sp.kind for sp in dep.plan.specs]
        if not self._persist():
            self._forget_start(plan_id, state)
            if self.run_ledger is not None:
                self._ledger_quiet("release", plan_id, why="state_write_failed")
            raise WebActionError(503, "배포 기록 파일에 쓰지 못해 시작하지 않았어요 — 아무것도 만들지 않았어요.")
        try:
            cloud = self._cloud_for(plan_id)
        except Exception as exc:                            # 아무것도 만들지 않았다. 원문(값이 섞일 수 있음) 대신 종류만
            self._forget_start(plan_id, state)
            why = type(exc.__cause__ or exc).__name__ if isinstance(exc, SessionUnavailable) else type(exc).__name__
            if self.run_ledger is not None and isinstance(exc, SessionUnavailable):   # 세션 자체를 못 만들었을 때만 칸을 되돌린다
                self._ledger_quiet("release", plan_id, why=why)
            elif self.run_ledger is not None:               # 세션은 만들었다(MFA를 썼다) — 칸은 쓴 것으로 남긴다
                self._ledger_quiet("finish", plan_id, outcome="connect_failed")
            if why == MfaRejected.__name__:
                raise WebActionError(503, f"{MFA_REJECTED_MESSAGE} 아무것도 만들지 않았어요.") from None
            raise WebActionError(503, f"클라우드 연결을 만들지 못했어요({why}) — 아무것도 만들지 않았어요.") from None
        run_now = self._now()                           # 세션 생성(aws: 사람의 MFA 입력)을 기다리는 동안 승인이 만료됐을 수 있다 — 실행 직전 시각으로 다시 본다
        if run_now >= dep.expires_at:
            self._forget_start(plan_id, state)
            raise WebActionError(400, "MFA 입력을 기다리는 동안 승인 요청이 만료됐어요 — 설계를 다시 준비해 주세요. 아무것도 만들지 않았어요.")
        approval = make_approval(dep, request_id=f"web-{plan_id}", approver=approver, policy_version=POLICY_VERSION, now=run_now)
        try:
            res = run_deployment(dep, cloud=cloud, ledger=self.ledger, audit=self.audit, approval=approval, now=run_now,
                                 policy_version=POLICY_VERSION, approvers=frozenset({approver}),
                                 policy=ProvisionPolicy(supported_kinds=self.supported_kinds), intents=self._intents_factory(), clock=self._now)
        except BaseException:
            unconfirmed = self._unconfirmed(plan_id)        # 잠금 밖에서 먼저 읽고, 아래에서 「실행함」과 **같은 잠금 안에서** 함께 바꾼다(#227 리뷰)
            with self._lock:
                state["approval"] = "executed"          # 실패해도 같은 승인으로 다시 실행하지 않는다(이미 만든 자원이 있을 수 있다)
                state["phase"] = "executed"
                state["executed_at"] = self._now()
                if unconfirmed:
                    state["unknown"] = sorted({str(x) for x in (state.get("unknown") or [])} | {UNCONFIRMED_MARK})
            if self._persist():
                self._arm_auto_teardown(plan_id)        # 일부만 만들었을 수 있다 — 자동 정리도 건다
            else:
                self._store_failed_after_run(plan_id)
            if self.run_ledger is not None:
                self._ledger_quiet("finish", plan_id, outcome="error")
            raise
        server = next((sp for sp in dep.plan.specs if sp.kind == "instance"), None)
        unconfirmed = self._unconfirmed(plan_id)
        with self._lock:
            state["approval"] = "executed"
            state["phase"] = "executed"
            state["created"] = list(res.created)
            state["executed_at"] = self._now()
            state["app"] = server.params.get("app") if server is not None else None
            if unconfirmed:
                state["unknown"] = sorted({str(x) for x in (state.get("unknown") or [])} | {UNCONFIRMED_MARK})
        if not self._persist():                         # 기록 없이 성공이라고 답하지 않는다 — 방금 만든 것을 바로 지우기 시작한다
            started = self._store_failed_after_run(plan_id)
            if self.run_ledger is not None:
                self._ledger_quiet("finish", plan_id, outcome="state_write_failed", created=len(res.created))
            if not started:
                raise WebActionError(503, "배포 기록을 저장하지 못해 정리를 시작하지 못했어요. 서버를 유지하고 저장소를 복구해 주세요.")
            raise WebActionError(500, "배포는 실행됐지만 배포 기록 파일에 쓰지 못해, 방금 만든 자원을 바로 지우기 시작했어요 — "
                                      "서버를 끄지 말고 「이번 배포 되돌리기」의 결과를 확인해 주세요.")
        self._arm_auto_teardown(plan_id)
        if self.run_ledger is not None:
            self._ledger_quiet("finish", plan_id, outcome=str(res.status).lower(), created=len(res.created))
        verdict = res.decision.verdict.value if res.decision is not None else None
        return DeployOutcome(verdict, False, str(res.status).lower(), list(res.created), res.detail or None)

    def _ledger_quiet(self, kind: str, plan_id: str, **info: Any) -> None:
        """원장의 마지막 줄(되돌림·결과). 쓰지 못하면 화면 응답을 바꾸지 않고 감사 기록에 남긴다 — 시작 칸은 이미 보수적으로 차감돼 있다."""
        from .web_deploy import LedgerError
        try:
            if kind == "release":
                self.run_ledger.release(plan_id, info.get("why", ""))
            else:
                self.run_ledger.note(kind, plan_id, **info)
        except LedgerError as exc:
            self.audit.append("held", resource_id=plan_id, code="deploy_ledger_write_failed", details={"event": kind, "error": str(exc)})

    # ---- 실행한 배포의 기록·자동 정리(aws-start) ----
    def _persist(self) -> bool:
        """시작했거나 실행한 배포의 기록을 파일에 쓴다. 성공하면 True. 쓰지 못하면 감사 기록에 남기고 False(호출한 쪽이 실패로 다룬다)."""
        if self._store is None:
            return True
        with self._persist_lock:                     # 상태 찍기와 파일 쓰기를 한 묶음으로: 찍은 순서 = 쓴 순서
            return self._persist_locked()

    def _persist_locked(self) -> bool:
        assert self._store is not None
        with self._lock:
            plans = {pid: {"created": list(st.get("created", [])), "kinds": list(st.get("kinds", [])),
                           "started_at": st["started_at"].isoformat(), "phase": st.get("phase", "executed"),
                           "executed_at": st["executed_at"].isoformat() if st.get("executed_at") else None, "teardown": st.get("teardown"),
                           "unknown": list(st.get("unknown") or []), "app": st.get("app")}
                     for pid, st in self._state.items() if st.get("started_at")}
        try:
            self._store.save(plans)
            return True
        except OSError as exc:
            self._try_teardown_audit("held", resource_id="", code="deploy_state_write_failed", details={"error": type(exc).__name__})
            return False

    def _unconfirmed(self, plan_id: str) -> bool:
        """이 계획의 생성 의도가 아직 확정 전인가(응답을 잃음 등). 그렇다면 정리가 지우기 전에 다시 대조해 찾은 것을 지우고 의도 기록을 확정할 때까지
        「완료」로 닫지 않는다(서버를 다시 켜지 않은 경우도, #227 리뷰). 대조할 수단이 없는 모드는 늘 거짓. 의도 기록을 못 읽으면 참(닫지 않는 쪽)."""
        if self._recheck_unknown is None:
            return False
        try:
            return plan_id in self._intents_factory().unresolved()
        except Exception:
            return True

    def _forget_start(self, plan_id: str, state: dict[str, Any]) -> None:
        """클라우드를 부르기 전에 멈췄다(세션 실패·승인 만료·기록 실패) — 시작 기록을 거두고 승인 전 상태로 돌린다."""
        with self._lock:
            state["approval"] = "pending"
            for key in ("started_at", "phase", "kinds"):
                state.pop(key, None)
        self._persist()

    def _store_failed_after_run(self, plan_id: str) -> bool:
        """만든 뒤 기록을 쓰지 못했다: 다시 켜면 근거가 없으니 새 배포를 막고 **지금 바로** 지우기 시작한다(#221 리뷰)."""
        self._store_broken = True
        self._try_teardown_audit("held", resource_id=plan_id, code="deploy_state_lost_teardown_now", details={})
        try:
            self.teardown(plan_id, auto=True)
            return True
        except WebActionError as exc:
            self._try_teardown_audit("held", resource_id=plan_id, code="deploy_auto_teardown_refused", details={"reason": exc.message})
            return False

    def adopt_recovered(self, plan_id: str, created: list[str], kinds: list[str], unknown: list[Any] = ()) -> None:
        """다시 켤 때 의도 기록에서 확정한 배포(만든 자원 ID)를 실행 기록에 넣는다 — 기록이 없던 배포도 되돌리기·자동 정리 대상이 된다(#221 리뷰)."""
        now = self._now()
        with self._lock:
            st = self._state.setdefault(plan_id, {"connected": False, "approval": "executed", "created": [], "kinds": list(kinds),
                                                  "started_at": now, "executed_at": now, "phase": "executed",
                                                  "teardown": {"status": "failed", "left": [], "errors": ["배포 도중 멈춘 것을 다시 켤 때 확정함 — 지워요"],
                                                               "auto": True}})
            st["created"] = sorted(set(st.get("created", [])) | set(created))
            st["kinds"] = sorted(set(st.get("kinds", [])) | set(kinds))
            st["unknown"] = [str(x) for x in unknown]    # 확정 못 한 자원 — 정리 뒤에도 다시 대조해 확정될 때까지 「완료」로 닫지 않는다(#221 리뷰)
        self._persist()

    def pending_teardowns(self) -> list[str]:
        with self._lock:
            return sorted(pid for pid, st in self._state.items()
                          if st.get("approval") == "executed" and (st.get("teardown") or {}).get("status") != "done")

    def auto_teardown_at(self, plan_id: str) -> datetime | None:
        """정리 기한 = **시작 기록 시각**(클라우드를 부르기 전, 첫 자원보다 앞선다) + `auto_teardown_after`(#221 리뷰: 배포가 끝난 시각이 아니라)."""
        with self._lock:
            st = self._state.get(plan_id) or {}
        base = st.get("started_at") or st.get("executed_at")
        if self.auto_teardown_after is None or not base or st.get("approval") != "executed":
            return None
        return base + self.auto_teardown_after

    def _arm_auto_teardown(self, plan_id: str) -> None:
        at = self.auto_teardown_at(plan_id)
        if at is not None:
            self._schedule((at - self._now()).total_seconds(), lambda: self._auto_teardown(plan_id))

    def _auto_teardown(self, plan_id: str) -> None:
        """정리 기한이 됐다: 아직 지우지 않았으면 서버가 지운다. 사람이 이미 지웠거나 지우는 중이면 아무것도 하지 않는다."""
        with self._lock:
            td = ((self._state.get(plan_id) or {}).get("teardown") or {}).get("status")
        if td in ("done", "running"):
            return
        self._try_teardown_audit("resumed", resource_id=plan_id, code="deploy_auto_teardown", details={"previous": td or "not_started"})
        try:
            self.teardown(plan_id, auto=True)
        except WebActionError as exc:
            self._try_teardown_audit("held", resource_id=plan_id, code="deploy_auto_teardown_refused", details={"reason": exc.message})

    def resume(self) -> list[str]:
        """서버를 다시 켰을 때: 지우지 않은 배포마다 — 기한이 지났거나 지우다 멈췄으면 바로, 아니면 기한에 — 정리를 건다. 건 계획 ID를 돌려준다."""
        armed: list[str] = []
        with self._lock:
            pending = [(pid, (st.get("teardown") or {}).get("status")) for pid, st in self._state.items()
                       if st.get("approval") == "executed" and (st.get("teardown") or {}).get("status") != "done"]
        for pid, status in pending:
            at = self.auto_teardown_at(pid)
            if at is None:
                continue
            delay = 0.0 if status == "failed" else max(0.0, (at - self._now()).total_seconds())
            self._schedule(delay, lambda pid=pid: self._auto_teardown(pid))
            armed.append(pid)
        return armed

    # ---- 이번 배포 되돌리기: 이 계획 ID 태그가 붙은 자원만, 의존 순서로(C4 시험의 sweep_run 그대로) ----
    def teardown(self, plan_id: str, *, auto: bool = False) -> dict[str, Any]:
        """이 서버가 실행한 배포의 자원을 지운다. 태그가 이 계획 ID가 아닌 자원은 보지도 않는다.
        서버 종료를 기다리느라 시간이 걸리므로 백그라운드로 돌리고, 상태는 `teardown_status`로 본다."""
        if not self.enabled:
            raise WebActionError(409, self.disabled_reason)
        with self._lock:
            state = self._state.get(plan_id)
            if state is None or state.get("approval") != "executed":
                raise WebActionError(409, "이 서버가 실행한 배포만 되돌릴 수 있어요.")
            current = state.get("teardown") or {}
            if current.get("status") == "running":
                raise WebActionError(409, "이미 되돌리는 중이에요.")
            if current.get("status") == "done":
                raise WebActionError(409, "이미 되돌린 배포예요.")
            state["teardown"] = {"status": "running", "left": [], "errors": [], "auto": auto, "attempts": int(current.get("attempts", 0))}
            attempt = secrets.token_hex(16)
            record = {"id": attempt, "outcome": None, "auto": auto, "left_count": 0, "intent_written": False,
                      "audit_due": True, "note_due": self.run_ledger is not None}
            if self._store is not None:
                state["teardown"].update(attempt_id=attempt, ledger_pending=[*current.get("ledger_pending", []), record])
            created, kinds = list(state.get("created", [])), list(state.get("kinds", []))
        if not self._persist():
            # 정리 시도 자체를 복구할 수 없으면 삭제 전에 멈춘다. 이전 시도의 보정은 보존한다.
            self._store_broken = True
            with self._lock:
                pending = [x for x in state["teardown"]["ledger_pending"] if x["id"] != attempt]
                failed = dict(current, status="failed", auto=auto, ledger_pending=pending,
                              errors=["정리 시작 기록 저장 실패 — 저장소 복구 후 다시 시도해 주세요."])
                count = int(current.get("attempts", 0)) + 1
                failed["attempts"] = count
                retry = auto and count <= TEARDOWN_MAX_RETRIES
                if retry:
                    failed["next_retry_at"] = (self._now() + timedelta(seconds=TEARDOWN_RETRY_SECONDS)).isoformat(timespec="seconds")
                else:
                    failed.pop("next_retry_at", None)
                state["teardown"] = failed
            if retry:
                self._schedule(TEARDOWN_RETRY_SECONDS, lambda: self._auto_teardown(plan_id))
            raise WebActionError(503, failed["errors"][0])
        written = False
        if self._store is not None:
            written = self._try_teardown_audit("intent", request_id="teardown/" + attempt, resource_id=plan_id,
                                               code="deploy_teardown_intent", details={"auto": auto})

        def work() -> None:
            from .l2_start_check import sweep_run
            try:
                cloud = self._cloud_for(plan_id)
                if "log_group" in kinds:                    # C4의 정리 함수는 로그 그룹을 다루지 않는다 — 이 계획 태그의 로그 그룹만 먼저 지운다(aws-start는 만들지 않는다)
                    for group in cloud.list_inventory(["log_group"]):
                        if group.tags.get("provision-id") == plan_id:
                            cloud.delete(group.id, "log_group")
                pre_errors: list[str] = []
                ids = list(created)                          # 이번 정리가 지울 자원 ID(재확인에서 찾은 것을 더한다)
                unconfirmed_now = self._unconfirmed(plan_id)   # 정리를 시작할 때 의도 기록을 직접 다시 본다 — 승인과 겹쳐 표시가 늦어도 건너뛰지 않게(#227 리뷰)
                with self._lock:
                    if unconfirmed_now:
                        state["unknown"] = sorted({str(x) for x in (state.get("unknown") or [])} | {UNCONFIRMED_MARK})
                    unknown = list(state.get("unknown") or [])
                if unknown and self._recheck_unknown is not None:   # 복구에서 확정 못 한 자원: **지우기 전에** 다시 대조해 찾은 것은 이번에 함께 지운다(#221 리뷰)
                    try:
                        found, unknown = self._recheck_unknown(plan_id, cloud)
                        found, unknown = [str(x) for x in found], list(unknown)
                        ids = sorted(set(ids) | set(found))
                        with self._lock:
                            state["created"] = sorted(set(state.get("created", [])) | set(found))
                            state["unknown"] = unknown
                    except Exception as exc:
                        pre_errors.append(f"확정 못 한 자원 재확인 실패({type(exc).__name__})")
                left, errors = sweep_run(cloud, plan_id, sleep=self._sleep, monotonic=self._monotonic, created_ids=ids, plan_kinds=kinds)
                left, errors = list(left), pre_errors + list(errors)
                if unknown:                                          # 아직 확정 못 한 것이 있으면 「완료」로 닫지 않는다 — 다음 시도에서 다시 대조한다
                    left.append(f"확정 못 한 자원 {len(unknown)}건 — 다시 확인해요")
                result: dict[str, Any] = {"status": "done" if not left else "left", "left": left,
                                          "errors": [_mask_account(e) for e in errors], "auto": auto}
            except Exception as exc:                        # 세션을 만들지 못함 등 — 무엇이 남았는지 모른다
                result = {"status": "failed", "left": [], "errors": [type(exc.__cause__ or exc).__name__], "auto": auto}
            if result["status"] != "done" and self.auto_teardown_after is not None:   # 다 지우지 못했다 — 서버가 켜져 있는 동안 다시 시도한다(#221 리뷰)
                attempts = int((current or {}).get("attempts", 0)) + 1
                result["attempts"] = attempts
                if attempts <= TEARDOWN_MAX_RETRIES:
                    result["next_retry_at"] = (self._now() + timedelta(seconds=TEARDOWN_RETRY_SECONDS)).isoformat(timespec="seconds")
            with self._lock:
                if self._store is not None:
                    completed = dict(record, outcome=result["status"], left_count=len(result["left"]), intent_written=written)
                    result.update(attempt_id=attempt, ledger_pending=[
                        completed if x["id"] == attempt else x for x in state["teardown"]["ledger_pending"]])
                    self._close_interrupted(result)   # 같은 잠금 안에서 — 끝난 직후의 조회가 「대조 필요」로 굳지 않는다
                state["teardown"] = result
            if not self._persist():
                self._store_broken = True
            if result.get("next_retry_at"):
                self._schedule(TEARDOWN_RETRY_SECONDS, lambda: self._auto_teardown(plan_id))
            elif result["status"] != "done" and self.auto_teardown_after is not None:
                self._try_teardown_audit("held", resource_id=plan_id, code="deploy_auto_teardown_gave_up", details={"attempts": result.get("attempts")})
            if self._store is not None:
                self.replay_teardown_records()
                return
            self.audit.append("executed" if result["status"] == "done" else "held", resource_id=plan_id, code=f"deploy_teardown_{result['status']}",
                              details={"left": len(result["left"])})
            if self.run_ledger is not None:
                self._ledger_quiet("teardown", plan_id, outcome=result["status"], left=len(result["left"]))
        # 지우는 일은 데몬이 아니다 — 서버를 정상 종료(Ctrl-C)하면 끝날 때까지 기다린다. 강제로 죽으면 「지우는 중」 기록으로 다시 켤 때 이어서 지운다
        threading.Thread(target=work, name=f"teardown-{plan_id}", daemon=False).start()
        return self.teardown_status(plan_id)

    def teardown_status(self, plan_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._state.get(plan_id) or {}
            td = state.get("teardown") or {}
            executed_at = state.get("executed_at")
            out = {"status": td.get("status", "not_started"), "left": list(td.get("left", [])), "errors": list(td.get("errors", [])),
                   "executed_at": executed_at.isoformat(timespec="seconds") if executed_at else None,
                   "can_teardown": state.get("approval") == "executed", "auto": bool(td.get("auto")),
                   "next_retry_at": td.get("next_retry_at"), "attempts": int(td.get("attempts", 0)), "has_app": False}
            pending = [x for x in td.get("ledger_pending", [])
                       if not (td.get("status") == "running" and x["outcome"] is None and x["id"] == td.get("attempt_id"))]
            warning = None
            if any(x["outcome"] is None for x in pending):
                warning = "reconcile_required"
            elif pending:
                warning = "audit_pending" if any(x["audit_due"] for x in pending) else "note_pending"
            out.update(ledger_pending=bool(pending), ledger_warning=warning)
        at = self.auto_teardown_at(plan_id)
        out["auto_teardown_at"] = at.isoformat(timespec="seconds") if at else None
        out["has_app"] = self._app_of(plan_id) is not None
        return out

    def _app_of(self, plan_id: str) -> dict[str, Any] | None:
        with self._lock:
            st = self._state.get(plan_id) or {}
        if "app" in st:                                       # 실행한 배포는 기록에 남긴 값(서버를 다시 켜도 앱 확인이 된다)
            return st["app"]
        dep = self._plans.get(plan_id)
        server = next((s for s in dep.plan.specs if s.kind == "instance"), None) if dep is not None else None
        return server.params.get("app") if server is not None else None

    # ---- 앱 응답 확인(R2): 서버 안에서 서비스 상태와 HTTP 응답을 한 번 본다(읽기만) ----
    def app_check(self, plan_id: str) -> dict[str, Any]:
        from .app_run import check_command
        with self._lock:
            state = dict(self._state.get(plan_id) or {})
        app = self._app_of(plan_id)
        if state.get("approval") != "executed":
            raise WebActionError(409, "이 서버가 실행한 배포만 확인할 수 있어요.")
        if app is None:
            return {"status": "no_app", "service": None, "http": None, "message": "이 배포에는 앱 실행이 없어요(서버만 만들었어요)."}
        if (state.get("teardown") or {}).get("status") in ("running", "done"):
            return {"status": "gone", "service": None, "http": None, "message": "이미 되돌린 배포예요."}
        server_id = next((c for c in state.get("created", []) if isinstance(c, str) and c.startswith("i-")), None)
        if self._app_checker is None or server_id is None:
            return {"status": "not_available", "service": None, "http": None, "message": "가상 환경에는 실제 서버가 없어 앱을 확인할 수 없어요."}
        out = self._app_checker(plan_id, server_id, check_command(app))
        if out.get("status") == "no_plugin":
            return {"status": "no_plugin", "service": None, "http": None,
                    "message": "이 컴퓨터에 session-manager-plugin이 없어 확인하지 못했어요 — `brew install --cask session-manager-plugin` 뒤 다시 눌러 주세요."}
        if out.get("error") or out.get("returncode") not in (0, None):   # 확인 명령 자체가 실패했다(권한·CLI·시간 초과) — 준비 중이 아니다(#223 리뷰)
            why = out.get("error") or f"종료 코드 {out.get('returncode')}"
            return {"status": "check_failed", "service": None, "http": None,
                    "message": f"서버 안에서 확인 명령을 실행하지 못했어요({why}) — SSM 접속이 되는지 확인해야 해요."}
        text = str(out.get("stdout", ""))
        marker = re.search(r"CPC-SERVICE=([a-z-]*)", text)
        if marker is None:
            return {"status": "check_failed", "service": None, "http": None, "message": "확인 결과 줄을 받지 못했어요 — 다시 눌러 주세요."}
        service = marker[1]
        http = (re.search(r"CPC-HTTP=([0-9]{3})", text) or [None, None])[1]
        executed_at = state.get("executed_at")
        long_ago = executed_at is not None and (self._now() - executed_at) > APP_SETUP_GRACE
        if service == "active" and (app.get("port") is None or (http is not None and http != "000")):
            status, message = "ok", "앱이 실행 중이에요" + (f"(HTTP {http})" if http else "(포트를 몰라 HTTP 응답은 보지 않았어요)") + "."
        elif service in ("activating", "inactive", "") and not long_ago:
            status, message = "starting", "아직 준비 중이에요 — 설치에 몇 분 걸려요. 잠시 뒤 다시 눌러 주세요."
        else:
            status = "failed"
            message = (f"만든 지 {int(APP_SETUP_GRACE.total_seconds() // 60)}분이 지났는데 앱 서비스가 {service or '없음'} 상태예요"
                       if long_ago and service != "active" else f"앱 서비스 상태가 {service}이고 HTTP 응답이 {http or '없음'}이에요")
            message += " — 서버의 /var/log/cpc-app-setup.log를 확인해야 해요."
        return {"status": status, "service": service, "http": http, "message": message}

    def reader(self, plan_id: str) -> Any:
        """aws-start 운영 조회: 이 계획을 배포할 때 만든 세션이 살아 있을 때만 읽는다(새 MFA를 묻지 않는다)."""
        if self._reader_for is None:
            raise WebActionError(409, "이 모드에는 운영 조회가 없어요.")
        return self._reader_for(plan_id)


# ---------------------------------------------------------------- 정리
class _WebChannel:
    """웹 승인 채널: **승인할 때 화면에 보인 대상**(`approved`)이면 승인, 아니면 보류로 **즉시** 답한다(실제 시계에서 무응답 대기로 잠들지 않게)."""

    def __init__(self) -> None:
        self.approved: frozenset[str] = frozenset()
        self.approver = WEB_APPROVER                       # 승인한 사람(로그인을 켠 서버는 로그인 사용자)
        self.asked: list[ApprovalRequest] = []
        self._rid: dict[str, str] = {}

    def ask(self, req: ApprovalRequest) -> None:
        self.asked.append(req)
        self._rid[req.request_id] = req.resource_id

    def answer(self, request_id: str) -> tuple[str, str] | None:
        rid = self._rid.get(request_id)
        return ("approve", self.approver) if rid is not None and rid in self.approved else ("hold", self.approver)


def v03_allows(item: Item, resource: Any) -> bool:
    """정리용 IAM 정책 v03(·r1)이 허용하는 조치만 참(`docs/02_technical-design/policies/IAM정책-v03.json`):
    `env=test` 서버의 중지·시작(`StopStartOnlyEnvTestInstances` — 시작은 운영 화면의 되돌리기, D-089)과, `purpose=restore-check` 태그가 붙은 볼륨의 삭제
    (`DeleteOnlyRestoreCheckTempVolumes`, 그 밖의 `DeleteVolume`은 `DenyDeleteVolumeExceptRestoreCheckTemp`가 명시 거부)뿐이다. 로그 그룹 삭제·서버 종료·스냅샷 삭제는
    정책에 없거나 거부다. aws 모드는 이 밖의 조치를 **제안하지도 승인받지도 않는다**(백업·승인을 다 하고도 권한 거부로 끝나는 흐름을 만들지 않는다)."""
    if item.action in ("stop", "start"):
        return item.kind == "instance"
    if item.action == "delete":
        return item.kind == "volume" and resource.tags.get("purpose") == "restore-check"
    return False


class _ScopedProposer:
    """규칙 제안 중 **시험 태그(`env=test`) 자원**만 남긴다. 읽지 못한 자원은 빼고(추측하지 않음), 태그가 다르면 뺀다.
    `allow`(aws 모드: `v03_allows`)를 주면 그 권한 정책이 허용하는 조치만 남긴다(정리 제안·유지·경고처럼 조치가 없는 항목도 aws 모드에서는 뺀다)."""

    def __init__(self, inner: Any | None = None, allow: Callable[[Item, Any], bool] | None = None, extra: ExtraResourceProposer | None = None) -> None:
        if extra is not None and allow is not None:
            raise ValueError("추가 자원 확인은 권한 정책 필터(aws 모드)와 함께 쓰지 않는다 — 아직 engine 모드만 지원한다")
        self.inner = inner or RuleProposer()
        self.idle_for = getattr(self.inner, "idle_for", None)
        self.allow = allow
        self.extra = extra

    def propose(self, cloud: Any, now: datetime, active: set[str]) -> list[Item]:
        out = []
        for it in self.inner.propose(cloud, now, active):
            try:
                r = cloud.get(it.resource_id, it.kind)
            except CloudError:
                continue
            if r.tags.get(SCOPE_TAG[0]) != SCOPE_TAG[1]:
                continue
            if self.extra is not None and not is_cpc_created(r.tags):
                continue                                                  # 추가 자원은 규칙 제안이 아니라 소유자 확인(`ExtraResourceProposer`)으로만 후보가 된다(#330 5절 1)
            if self.allow is not None and not (it.label == "cleanup" and self.allow(it, r)):
                continue
            out.append(it)
        if self.extra is not None:
            out.extend(self.extra.propose(cloud, now, active))
        return out


class _OnlyTargets:
    """승인 뒤 실행에서 쓰는 제안자: 바탕 제안자의 결과 중 **승인한 대상**만 넘긴다."""

    def __init__(self, inner: Any, targets: frozenset[str] | set[str]) -> None:
        self.inner, self.targets = inner, frozenset(targets)
        self.idle_for = getattr(inner, "idle_for", None)

    def propose(self, cloud: Any, now: datetime, active: set[str]) -> list[Item]:
        return [it for it in self.inner.propose(cloud, now, active) if it.resource_id in self.targets]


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
    approved_by: str = ""                 # 화면에 보일 승인자 이름
    targets: frozenset[str] = frozenset()  # 지금(또는 마지막) 실행이 다루는 승인 대상 — 실행 중에는 예전 결과 대신 「실행 중」으로 보인다
    results: dict[str, StepResult] = field(default_factory=dict)
    ops_results: dict[str, StepResult] = field(default_factory=dict)   # 운영 화면 조치의 서버별 마지막 결과(D-089) — 위의 정리 승인 상태와 따로 둔다
    error: str | None = None
    extra: ExtraResourceProposer | None = None        # 추가 자원 확인(engine 모드) — 확인은 이 정리 세션 안에만 있다(메모리, K-34)
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass(frozen=True)
class ExtraRow:
    """화면에 보일 추가 자원 하나(#330 4절). `digest`는 확인 요청에 되돌려 보내는 값(읽지 못한 자원은 None)."""
    resource_id: str
    kind: str
    tags: tuple[tuple[str, str], ...]          # 뜻을 아는 태그만
    unrecognized_tag_keys: tuple[str, ...]
    digest: str | None
    decision: str | None                       # 지금 지문에 유효한 확인("cleanup"·"keep"), 없으면 None
    status: str


@dataclass(frozen=True)
class ExtraStatus:
    rows: list[ExtraRow]
    unreadable_kinds: list[str]
    backup_blocked: bool


def kind_and_id(kind: str, resource_id: str) -> str:
    """화면에 보이는 자원 이름(종류 + ID). 정리·운영 화면이 같은 이름을 쓰게 한 곳에서 만든다."""
    return f"{KIND_KO.get(kind, kind)} {resource_id}"


def display_name(it: Item | StepResult) -> str:
    return kind_and_id(it.kind, it.resource_id)


class CleanupBackend:
    """계획 ID마다 정리 세션 하나: 계획(제안) → 백업·복원 검사 → 웹 승인 → 파이프라인(게이트·실행기) → 결과(클라우드 재조회)."""

    def __init__(self, world_for: Callable[[str], tuple[Any, Any]], *, background: bool = False,
                 backup_poll: timedelta = timedelta(minutes=1), backup_max_wait: timedelta = timedelta(hours=2),
                 before_call: Callable[[], None] | None = None, allow: Callable[[Item, Any], bool] | None = None,
                 audit: AuditLog | None = None, intents_path: str | os.PathLike[str] | None = None,
                 backup_intents_path: str | os.PathLike[str] | None = None, request_tag: str = "", extras: bool = False,
                 guard_cloud: Callable[[str, Any], Any] | None = None,
                 audit_for: Callable[[str, Any], AuditLog] | None = None,
                 verifier_for: Callable[[str, Any, Any], BackupVerifier] | None = None,
                 content_intents_path: str | os.PathLike[str] | None = None) -> None:
        if extras and allow is not None:
            raise ValueError("추가 자원 확인은 권한 정책 필터(aws 모드)와 함께 쓰지 않는다 — 아직 engine 모드만 지원한다")
        self.extras = extras                 # engine 모드: CPC가 만들지 않은 자원은 소유자가 자원마다 확인하기 전에는 후보가 아니다(#330)
        self._world_for = world_for          # plan_id → (cloud, clock)
        self._guard_cloud = guard_cloud      # 공용 선점이 설정되면 삭제 호출 앞에 선점을 건다(`shared_claims`)
        self._audit_for = audit_for          # engine 모드(기록 폴더 설정): 계획마다 감사 기록 파일
        self._verifier_for = verifier_for    # engine 모드(content 검사): 복원 검증기. None이면 `BackupVerifier`
        self.content_intents_path = content_intents_path   # content 검사의 의도 기록. 검사를 껐어도 열린 것이 있으면 막는다
        self._background = background        # aws 모드: 오래 걸리는 백업·실행을 요청 밖(스레드)에서 돌리고 화면은 상태를 다시 묻는다
        self._backup_poll, self._backup_max_wait = backup_poll, backup_max_wait
        self._before_call = before_call or (lambda: None)   # aws 모드: 실제 호출 전 세션 만료 확인
        self.allow = allow                   # aws 모드: 권한 정책이 허용하는 조치만(`v03_allows`)
        self.audit = audit                   # aws 모드: 즉시 저장되는 감사 기록(`FileAuditLog`) — 모든 세션이 같은 파일에 잇는다. None이면 세션마다 메모리 기록
        self.intents_path = intents_path     # aws 모드: 삭제 의도 기록 파일(`DurableIntentLog`) — 세션마다 같은 파일을 따로 연다. None이면 메모리
        self.backup_intents_path = backup_intents_path   # aws 모드: 백업 호출(스냅샷 생성·복원 검사 임시 볼륨) 의도 기록 파일. None이면 메모리
        self._mem_backup = IntentLog()
        self._seq = 0
        self.ledger = Ledger()               # 쓴 승인(재시작 복구로 확정된 것 포함) — 모든 세션이 같이 본다
        self.request_tag = request_tag       # 요청 ID에 서버 인스턴스를 넣어, 재시작 뒤 같은 계획 ID의 요청이 지난 실행의 선점과 겹치지 않게
        self.unresolved: list[str] = []      # 시작 때 복구로도 확정하지 못한 이전 삭제(시작 감사 기록용 — 차단은 `blocked_reason`이 파일로 한다)
        self.recovery_error: str | None = None
        self._sessions: dict[str, CleanupSession] = {}
        self._lock = threading.Lock()

    def _intents(self) -> IntentLog:
        return DurableIntentLog(self.intents_path) if self.intents_path is not None else IntentLog()

    def _backup_intents(self) -> IntentLog:
        return DurableIntentLog(self.backup_intents_path) if self.backup_intents_path is not None else self._mem_backup

    def recover(self, cloud: Any) -> dict[str, str]:
        """서버 시작 때(요청을 받기 전) 지난 실행이 남긴 의도를 클라우드와 대조해 확정한다.
        - 삭제 의도: `executor.resume`(사라졌으면 실행된 것, 남아 있으면 호출 표시가 없을 때만 그 승인을 닫고 표시가 있으면 `UNKNOWN_CALL_OUTCOME`으로 열어 둠, 읽지 못하면 `UNKNOWN`)
        - 스냅샷 호출: 요청 태그(`cleanup-request-id`)로 찾은 스냅샷 ID를 감사에 남기고 닫는다.
        - 복원 검사 호출: 그 요청 ID가 태그(`cleanup-request-id`)로 달린 임시 볼륨만 우리 것으로 보고 각각 추적 기록을 남긴다(`restore_temp`).
        - 남은 임시 볼륨(`restore_temp`): 정확한 ID로 지우고, 클라우드에서 사라졌거나 삭제 중일 때만 닫는다. 못 지우면 남겨 새 실행을 막는다.
        읽지 못하면 의도를 남겨 새 실행을 막는다. 감사 기록을 먼저 쓰고 의도를 닫는다."""
        out: dict[str, str] = {}
        try:
            out.update(resume(cloud, self.ledger, self._intents(), audit=self.audit))
        except Exception as exc:
            self.recovery_error = type(exc).__name__
        self.unresolved = [rid for rid, r in out.items() if r in UNRESOLVED_RESULTS]
        log = self._backup_intents()
        for e in [x for x in log.pending() if x["action"] != "restore_temp"]:
            rid, target = e["request_id"], e["resource_id"]
            try:
                if e["action"] == "snapshot":
                    found = sorted(sn.id for sn in cloud.list_snapshots(target) if sn.tags.get("cleanup-request-id") == rid)
                    details: dict[str, Any] = {"action": "snapshot", "snapshots": found}
                    result = "BACKUP_FOUND" if found else "BACKUP_NOT_FOUND"
                else:
                    mine = sorted(self._temps_of(cloud, rid))                     # 이 요청의 태그가 달린 임시 볼륨만(다른 작업의 것은 목록에 있어도 보지 않는다)
                    for t in mine:
                        self._track_temp(rid, t, self.audit)
                    details, result = {"action": "restore_check", "temp_volumes": mine}, "TEMP_VOLUMES_TRACKED"
            except CloudError:
                out[rid] = "UNKNOWN"
                self.unresolved.append(rid)
                continue
            if self.audit is not None:
                self.audit.append("resumed", request_id=rid, resource_id=target, code="backup_resumed", details={**details, "result": result})
            log.done(rid)
            out[rid] = result
        for e in [x for x in log.pending() if x["action"] == "restore_temp"]:
            out[e["request_id"]] = self._resolve_temp(cloud, e["request_id"], e["resource_id"], self.audit)
            if out[e["request_id"]] == "TEMP_LEFT":
                self.unresolved.append(e["request_id"])
        return out

    @staticmethod
    def _temps_of(cloud: Any, rid: str) -> set[str]:
        """복원 검사 요청 `rid`가 만든 임시 볼륨(요청 태그 `cleanup-request-id`가 정확히 같고 `env=test`·`purpose=restore-check`) 중 지우는 중이 아닌 것.
        목록 차이로 가리지 않는다 — 그 사이 다른 작업이 만든 임시 볼륨을 이 요청 것으로 보지 않게(#200 4차)."""
        return {r.id for r in cloud.list_inventory(["volume"])
                if r.tags.get("cleanup-request-id") == rid and r.tags.get("purpose") == "restore-check"
                and r.tags.get(SCOPE_TAG[0]) == SCOPE_TAG[1] and getattr(r, "state", "") not in ("deleting", "deleted")}

    def _track_temp(self, rid: str, temp_id: str, audit: Any) -> str:
        """남은 임시 볼륨을 **실제 ID로** 추적 기록에 올린다(지워질 때까지 열려 있다)."""
        trid = f"{rid}-tmp-{temp_id}"
        self._backup_intents().claim(trid, "restore_temp", temp_id)
        if audit is not None:
            audit.append("held", request_id=trid, resource_id=temp_id, code="restore_temp_left", details={"restore_check": rid})
        return trid

    def _resolve_temp(self, cloud: Any, trid: str, temp_id: str, audit: Any) -> str:
        """남은 임시 볼륨을 정확한 ID로 지운다. 클라우드에서 사라졌거나 삭제 중으로 확인될 때만 추적을 닫는다. 우리 임시 볼륨 태그가 아니면 지우지 않는다."""
        log = self._backup_intents()

        def gone_or_deleting() -> bool:
            try:
                r = cloud.get(temp_id, "volume")
            except NotFound:
                return True
            return getattr(r, "state", "") in ("deleting", "deleted")
        try:
            if gone_or_deleting():
                result = "TEMP_GONE"
            else:
                r = cloud.get(temp_id, "volume")
                owner = trid.rsplit("-tmp-", 1)[0]                         # 이 임시 볼륨을 만든 복원 검사 요청 ID
                if (r.tags.get("cleanup-request-id") != owner or r.tags.get("purpose") != "restore-check"
                        or r.tags.get(SCOPE_TAG[0]) != SCOPE_TAG[1]):            # 요청 태그까지 정확히 같아야 우리 것 — 아니면 지우지 않는다
                    if audit is not None:
                        audit.append("held", request_id=trid, resource_id=temp_id, code="restore_temp_not_ours")
                    return "TEMP_LEFT"
                if audit is not None:
                    audit.append("intent", request_id=trid, resource_id=temp_id, code="restore_temp_delete")
                cloud.delete(temp_id, "volume")
                if not gone_or_deleting():
                    if audit is not None:
                        audit.append("held", request_id=trid, resource_id=temp_id, code="restore_temp_still_there")
                    return "TEMP_LEFT"
                result = "TEMP_DELETED"
        except CloudError as exc:
            if audit is not None:
                audit.append("held", request_id=trid, resource_id=temp_id, code="restore_temp_delete_failed", details={"error": type(exc).__name__})
            return "TEMP_LEFT"
        if audit is not None:
            audit.append("executed", request_id=trid, resource_id=temp_id, code=f"restore_temp:{result}")
        log.done(trid)
        return result

    def blocked_reason(self) -> str | None:
        """결과를 확정하지 못한 삭제 의도가 기록 파일에 남아 있으면 그 사유. 시작 복구가 `UNKNOWN`으로 남긴 것·복구가 실패한 것·다른 실행이 진행 중인 것이
        모두 파일의 `intent`로 남으므로 이 한 곳에서 걸린다(메모리 기록을 쓰는 engine 모드는 해당 없음)."""
        if self.intents_path is not None:
            left = self._intents().pending()
            if left:
                return f"결과를 확정하지 못한 삭제 의도가 {len(left)}건 남아 있어요"
        if self.backup_intents_path is not None:
            left = self._backup_intents().pending()
            if left:
                return f"결과를 확정하지 못한 백업 호출이 {len(left)}건 남아 있어요"
        if self.content_intents_path is not None:
            left = DurableIntentLog(self.content_intents_path).pending()
            if left:
                return f"끝나지 않은 복원 검사가 {len(left)}건 남아 있어요"
        return None

    # -- 세션 --
    def session(self, plan_id: str) -> CleanupSession:
        with self._lock:
            s = self._sessions.get(plan_id)
            if s is not None:
                return s
            self._guard()
            cloud, clock = self._world_for(plan_id)
            channel = _WebChannel()
            tag = f"{self.request_tag}-" if self.request_tag else ""
            audit = self.audit
            if audit is None and self._audit_for is not None:
                try:
                    audit = self._audit_for(plan_id, clock)
                except (AuditLogCorrupt, OSError) as exc:                  # 기록을 읽지 못하면 아무것도 실행하지 않는다
                    raise WebActionError(503, f"감사 기록을 열지 못했어요({type(exc).__name__}).") from None
            if audit is None:
                audit = AuditLog(clock.now)
            extra = ExtraResourceProposer(ExtraDecisions(audit=audit, approvers=frozenset({WEB_APPROVER}))) if self.extras else None
            executing = self._guard_cloud(plan_id, cloud) if self._guard_cloud is not None else cloud
            pipeline = Pipeline(cloud=executing, clock=clock, channel=channel, audit=audit,
                                verifier=BackupVerifier(cloud, clock.now) if self._verifier_for is None else self._verifier_for(plan_id, cloud, clock),
                                ledger=self.ledger, intents=self._intents(),
                                proposer=_ScopedProposer(RuleAndExpiryProposer(RuleProposer()), allow=self.allow, extra=extra), approvers=frozenset({WEB_APPROVER}), policy_version=POLICY_VERSION,
                                backup_poll=self._backup_poll, backup_max_wait=self._backup_max_wait, auto_stop_on_timeout=False,
                                request_prefix=f"web-{tag}{plan_id}")
            s = CleanupSession(plan_id, cloud, pipeline, channel, extra=extra)
            try:
                s.items = pipeline.proposer.propose(cloud, clock.now(), set())
            except CloudError as exc:
                raise WebActionError(503, f"대상을 읽지 못했어요({type(exc).__name__}).") from None
            self._sessions[plan_id] = s
            return s

    def read_world(self, plan_id: str) -> tuple[Any, Any]:
        """운영 현황(읽기 전용)이 볼 클라우드와 시계. 이 계획의 정리 세션이 있으면 같은 것을 본다(승인 결과가 바로 보이게). 세션은 새로 만들지 않는다."""
        self._guard()
        with self._lock:
            s = self._sessions.get(plan_id)
        if s is not None:
            return s.cloud, s.pipeline.clock
        return self._world_for(plan_id)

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
            blocked = self.blocked_reason()
            if blocked:
                raise WebActionError(409, f"{blocked} — 확정한 뒤 다시 시도해 주세요.")
            self._guard()
            if s.extra is not None:                                    # 다시 읽은 목록으로 확인한다 — 화면을 연 뒤 새로 생긴 추가 자원도 막는다
                if any(it.reason in BLOCKING_REASONS for it in self._refresh_extras(s).items):
                    raise WebActionError(409, "추가로 찾은 자원을 정리·보존으로 확인하기 전에는 백업을 만들 수 없어요.")
            s.backup = "loading"

            def work() -> None:
                try:
                    s.backup = "done" if self._backup_all(s) else "failed"
                except Exception:
                    s.backup = "failed"                 # 어떤 오류든 「진행 중」에 멈춰 있지 않게(그다음 승인도 막힌다)
                    raise
            self._run(s, work)
        return s

    # -- 추가 자원 확인(#330) --
    def _refresh_extras(self, s: CleanupSession) -> Any:
        """추가 자원 부분만 다시 읽어 정리 목록에 반영한다(규칙이 세션을 열 때 만든 항목은 그대로 둔다 — 운영 화면에서 멈춘 서버처럼 이미 다룬 항목이 사라지지 않게).
        후보(삭제) 집합이 달라졌으면 끝난 백업을 처음으로 되돌린다(이전 백업이 새 후보를 덮는다고 보지 않는다). 읽은 결과(`ExtraAssessment`)를 돌려준다."""
        a = self._assess_raw(s)
        before = {it.resource_id for it in self.deletes(s)}
        s.items = [it for it in s.items if it.reason not in EXTRA_REASONS] + list(a.items)
        if {it.resource_id for it in self.deletes(s)} != before and s.backup != "idle":
            s.backup = "idle"
        return a

    def _assess_raw(self, s: CleanupSession) -> Any:
        assert s.extra is not None
        try:
            return s.extra.assess(s.cloud)
        except CloudError as exc:
            raise WebActionError(503, f"추가 자원을 읽지 못했어요({type(exc).__name__}).") from None

    def _require_extras(self, plan_id: str) -> CleanupSession:
        if not self.extras:
            raise WebActionError(409, "이 모드에서는 추가 자원 확인을 지원하지 않아요.")
        return self.session(plan_id)

    def _extra_status_of(self, s: CleanupSession, a: Any) -> ExtraStatus:
        assert s.extra is not None
        rows: list[ExtraRow] = []
        for it in a.items:
            status = STATUS_BY_REASON.get(it.reason)
            if status is None:                                       # 종류 전체를 읽지 못한 항목은 자원 행이 아니라 `unreadable_kinds`로 나간다
                continue
            e = a.found.get(it.resource_id)
            d = s.extra.decisions.get(it.resource_id)
            valid = d is not None and e is not None and d.digest == e.digest
            rows.append(ExtraRow(it.resource_id, it.kind, e.recognized if e else (), e.unrecognized if e else (), e.digest if e else None,
                                 d.choice if valid else None, status))
        rows.sort(key=lambda r: (r.kind, r.resource_id))
        return ExtraStatus(rows, sorted(a.unreadable_kinds), any(it.reason in BLOCKING_REASONS for it in a.items))

    def extra_status(self, plan_id: str) -> ExtraStatus:
        """추가 자원 목록. 승인했거나 실행 중인 세션은 정리 목록을 바꾸지 않는다(그때의 상태를 그대로 두고 지금 읽은 값만 보여 준다)."""
        s = self._require_extras(plan_id)
        with s.lock:
            self._guard()
            a = self._assess_raw(s) if (s.running or s.approval == "approved") else self._refresh_extras(s)
            return self._extra_status_of(s, a)

    def confirm_extra(self, plan_id: str, resource_id: str, kind: str, choice: str, digest: str, approver: str) -> ExtraStatus:
        """자원 하나를 정리·보존으로 확인한다. 화면에 보여 준 지문과 지금 다시 읽은 지문이 같을 때만 저장한다(다르면 409 — 그 사이 태그가 바뀜)."""
        s = self._require_extras(plan_id)
        assert s.extra is not None
        if choice not in CHOICES:
            raise WebActionError(400, "choice는 cleanup 또는 keep이어야 해요.")
        with s.lock:
            if s.running or s.approval == "approved":
                raise WebActionError(409, "백업이나 승인이 진행 중이어서 확인을 바꿀 수 없어요.")
            self._guard()
            e = self._assess_raw(s).found.get(resource_id)
            if e is None or e.kind != kind:
                raise WebActionError(404, "추가 자원이 아니거나 이미 없어졌어요.")
            if e.digest != digest:
                raise WebActionError(409, "그 사이 태그가 바뀌었어요 — 목록을 다시 확인해 주세요.")
            decisions = s.extra.decisions
            decisions.approvers = frozenset({approver})              # 확인하는 사람은 웹에서 인증된 승인자(파이프라인의 승인자와 같은 사람)
            try:
                decisions.confirm(e, choice, approver)
            except OSError:
                raise WebActionError(503, "확인을 감사 기록에 남기지 못했어요 — 다시 시도해 주세요.") from None
            return self._extra_status_of(s, self._refresh_extras(s))

    def _backup_all(self, s: CleanupSession) -> bool:
        """삭제 대상의 볼륨마다 스냅샷 → 복원 검사를 한다. **과금 호출(스냅샷 생성·복원 검사의 임시 볼륨) 직전에 의도와 감사 기록을 먼저 저장**하고,
        저장하지 못하면 호출하지 않는다(`OSError`가 그대로 올라가 백업은 실패). 이렇게 준비해 두면 승인 뒤 파이프라인(`_prepare_backup`)은
        완료된 스냅샷과 이미 요청한 복원 검사를 그대로 써서 새 과금 호출을 하지 않는다. 하나라도 통과하지 못하면 False."""
        ok = True
        for it in self.deletes(s):
            try:
                vids = s.pipeline._volumes_of(it.resource_id, it.kind)
            except CloudError:
                ok = False
                continue
            for vid in vids:
                try:
                    if not self._snapshot(s, vid) or not self._restore_check(s, vid):
                        ok = False
                except CloudError:                            # 권한 거부·응답 유실·수집 실패 모두 — 백업이 됐다고 보지 않는다
                    ok = False
        return ok

    def _record(self, s: CleanupSession, kind: str, target: str, details: dict[str, Any] | None = None) -> str:
        """호출 전 기록: 의도(파일, fsync) → 감사(파일, fsync). 둘 중 하나라도 저장하지 못하면 예외로 멈춘다(호출하지 않는다)."""
        self._seq += 1
        tag = f"{self.request_tag}-" if self.request_tag else ""
        rid = f"web-{tag}{s.plan_id}-{'bk' if kind == 'snapshot' else 'rc'}-{target}-{self._seq}"
        if not self._backup_intents().claim(rid, kind, target):
            raise WebActionError(409, "같은 백업 요청 ID가 이미 기록돼 있어요.")
        s.pipeline.audit.append("intent", request_id=rid, resource_id=target, code=f"backup_{kind}", details=details or {})
        return rid

    def _done(self, s: CleanupSession, rid: str, kind: str, target: str, details: dict[str, Any]) -> None:
        s.pipeline.audit.append("executed", request_id=rid, resource_id=target, code=f"backup_{kind}", details=details)
        self._backup_intents().done(rid)

    def _source_hold(self, s: CleanupSession, rid: str, target: str) -> bool:
        """원본 확인 단계에서 호출하지 않은 요청만 보류 기록 후 닫는다."""
        s.pipeline.audit.append("held", request_id=rid, resource_id=target, code="backup_source_unavailable")
        self._backup_intents().done(rid)
        return False

    def _snapshot(self, s: CleanupSession, vid: str) -> bool:
        v = s.pipeline.verifier
        st = v.status(vid)
        if st is not None and st.age <= s.pipeline.max_backup_age:   # 게이트가 받아 줄 만큼 새 스냅샷이 있다 → 새로 만들지 않는다(오래됐으면 새로 만든다, #200 3차 ②)
            return True
        if any(sn.state != "completed" for sn in s.cloud.list_snapshots(vid)):   # 만드는 중인 스냅샷이 있다(재시작 전 요청 등) → 중복으로 만들지 않고 다음에 다시
            return False
        rid = self._record(s, "snapshot", vid)
        source = getattr(v, "source_ledger", None)
        if source is not None:
            try:
                captured = source.capture(vid, rid)
            except CloudError:
                return self._source_hold(s, rid, vid)
        sid = ensure_snapshot(s.cloud, vid, rid)
        self._done(s, rid, "snapshot", vid, {"snapshot": sid})
        complete = s.pipeline._await(lambda: (x := v.status(vid)) is not None and x.snapshot_id == sid, self._backup_max_wait)
        if complete and source is not None:
            source.complete(captured, sid)
        return complete

    def _restore_check(self, s: CleanupSession, vid: str) -> bool:
        v = s.pipeline.verifier
        st = v.status(vid)
        if st is None:
            return False
        if st.check is None:                                  # 아직 요청하지 않았다 → 임시 볼륨을 만드는 호출이다
            rid = self._record(s, "restore_check", st.snapshot_id)
            requested = v.request(vid, request_id=rid, snapshot_id=st.snapshot_id)   # 기록한 그 스냅샷만(D-123 ④). 어댑터가 지원하면 임시 볼륨에 이 요청 ID를 태그로 단다
            if requested is None and getattr(v, "source_ledger", None) is not None:
                return self._source_hold(s, rid, st.snapshot_id)
            try:
                left = sorted(self._temps_of(s.cloud, rid))   # 지우지 못하고 남은 이 요청의 임시 볼륨(요청 태그로 찾은 실제 ID)
            except CloudError:
                return False                                  # 남았는지 모른다 → 호출 의도를 열어 둔 채 실패(재시작 복구가 요청 태그로 다시 찾는다)
            tracked = [(self._track_temp(rid, t, s.pipeline.audit), t) for t in left]
            self._done(s, rid, "restore_check", st.snapshot_id, {"volume": vid, "leftover_temp_volumes": left})
            if any(self._resolve_temp(s.cloud, trid, t, s.pipeline.audit) == "TEMP_LEFT" for trid, t in tracked):
                return False                                  # 못 지운 임시 볼륨은 추적 기록에 남아 새 실행을 막는다
        s.pipeline._await(lambda: (x := v.status(vid)) is not None and x.check is not None and x.check.status != "RUNNING", self._backup_max_wait)
        st = v.status(vid)
        s.pipeline.audit.append("proposed", resource_id=vid, code="backup_prepared", details={"status": s.pipeline._backup_note([vid])})
        return (st is not None and st.check is not None and st.check.status == "SUCCEEDED"
                and restore_depth_ok(st.check.level, s.pipeline.required_restore_depth))   # 게이트가 보류할 깊이면 승인 단계로 보내지 않는다(D-067 ②)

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
    def submit(self, plan_id: str, action: str, checked: bool, context: str, approver: str = WEB_APPROVER, approver_label: str = WEB_APPROVER) -> CleanupSession:
        s = self.session(plan_id)
        with s.lock:
            if action in ("hold", "resume") and s.running:      # 실행을 시작한 뒤에는 멈출 수 없다 — 보류가 성공한 것처럼 답하지 않는다
                raise WebActionError(409, "이미 실행 중이에요 — 보류는 실행 전에만 할 수 있어요. 결과 화면에서 확인해 주세요.")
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
            blocked = self.blocked_reason()
            if blocked:
                raise WebActionError(409, f"{blocked} — 확정한 뒤 다시 승인해 주세요.")
            if context == "retry":
                targets = {rid for rid, r in s.results.items() if r.outcome != "EXECUTED"}
                if not targets:
                    raise WebActionError(409, "다시 시도할 항목이 없어요.")
            else:
                if s.approval == "approved":
                    raise WebActionError(409, "이미 승인한 정리예요 — 실패 항목은 재검토에서 다시 승인해 주세요.")
                targets = {it.resource_id for it in s.items if it.label == "cleanup"} - self.stopped_by_us(s)   # 운영 화면 등에서 이미 멈춘 서버는 다시 다루지 않는다
            self._guard()
            s.channel.approved = frozenset(targets)
            s.channel.approver = approver
            s.pipeline.approvers = frozenset({approver})     # 게이트가 확인하는 승인자도 같은 사람
            s.approved_by = approver_label
            s.targets = frozenset(targets)
            s.approval, s.approved_at = "approved", datetime.now(timezone.utc)   # 화면에 보이는 승인 시각은 실제 시각(가상 환경의 모의 시계가 아니라)

            def work() -> None:
                # 이번 실행은 **승인한 대상만** 다룬다: 그 사이 새로 나타난 후보는 제안하지도 않는다. 파이프라인은 승인을 묻기 전에
                # 삭제 후보의 백업부터 만들므로, 새 후보를 넘기면 기록 없는 스냅샷(과금 호출)이 생긴다(#200 2차 리뷰 ①).
                base = s.pipeline.proposer
                s.pipeline.proposer = _OnlyTargets(base, targets)
                start = len(s.pipeline.results)
                try:
                    s.pipeline.run()
                finally:
                    s.pipeline.proposer = base
                for r in s.pipeline.results[start:]:
                    if r.resource_id in targets or r.resource_id not in s.results:
                        s.results[r.resource_id] = r
            self._run(s, work)
        return s

    # -- 결과 --
    def is_running(self, s: CleanupSession) -> bool:
        """백그라운드(aws) 실행이 아직 끝나지 않았는가 — 결과 응답에 그대로 실어 화면이 끝날 때까지 다시 묻게 한다."""
        return s.running

    def result_rows(self, s: CleanupSession) -> list[dict[str, Any]]:
        rows = []
        marks = power_marks(s.pipeline.audit.entries)
        stopped = self.stopped_by_us(s)
        for it in s.items:
            r = s.results.get(it.resource_id)
            if s.running and (r is None or it.resource_id in s.targets):     # 실행 중인 대상은 예전 결과(예: 지난 실패)를 보이지 않는다
                status, detail = "실행 중", "결과를 기다려요"
            elif marks.get(it.resource_id) is PowerMark.STARTED and (r is None or r.action == "stop"):   # 중지한 뒤 운영 화면에서 되돌렸다
                status, detail = self._confirm_started(s, it)
                detail = f"{detail} · {OPS_RESTARTED_NOTE}"
            elif r is None and it.resource_id in stopped:
                status, detail = self._confirm_stopped(s, it)
                detail = f"{detail} · {OPS_STOPPED_OUTSIDE_APPROVAL}"
            elif r is None:
                status, detail = "실행 전", "아직 결과가 없어요"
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

    def _confirm_stopped(self, s: CleanupSession, r: Item | StepResult) -> tuple[str, str]:
        try:
            got = s.cloud.get(r.resource_id, r.kind)
        except CloudError as exc:
            return "중지 확인 중", f"재조회 실패({type(exc).__name__})"
        state = str(getattr(got, "state", ""))
        return ("중지됨", "클라우드 재조회에서 stopped") if state == "stopped" else ("중지 확인 중", f"상태 {state or '-'}")

    def _confirm_started(self, s: CleanupSession, r: Item | StepResult) -> tuple[str, str]:
        """클라우드가 실행 중이라고 다시 읽어 줄 때만 「다시 시작됨」. 읽지 못하면 완료로 보지 않는다."""
        try:
            got = s.cloud.get(r.resource_id, r.kind)
        except CloudError as exc:
            return "시작 확인 중", f"재조회 실패({type(exc).__name__})"
        state = str(getattr(got, "state", ""))
        return ("다시 시작됨", "클라우드 재조회에서 running") if state == "running" else ("시작 확인 중", f"상태 {state or '-'}")

    def _confirm_retention(self, s: CleanupSession, r: StepResult) -> tuple[str, str]:
        """클라우드가 목표 보존 기간을 다시 읽어 줄 때만 「보존 기간 N일」. 읽지 못하면 완료로 보지 않는다."""
        try:
            days = s.cloud.get(r.resource_id, r.kind).retention_days
        except CloudError as exc:
            return OPS_RETENTION_CHECKING, f"재조회 실패({type(exc).__name__})"
        if days == RETENTION_DAYS:
            return OPS_RETENTION_SET, f"클라우드 재조회에서 보존 기간 {RETENTION_DAYS}일"
        return OPS_RETENTION_CHECKING, f"보존 기간 {days if days is not None else '없음'}"

    def remaining_lines(self, s: CleanupSession) -> list[str]:
        if s.running:                                          # 실행 중에는 남은 자원·비용을 단정하지 않는다
            return ["실행 중이에요 — 끝나면 남은 자원과 비용을 보여 줘요."]
        stopped = self.stopped_by_us(s)
        left = [it for it in s.items if it.label == "cleanup" and it.resource_id not in stopped and not (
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

    # -- 운영 화면 조치(D-089) --
    def stops(self, s: CleanupSession) -> list[Item]:
        """이 세션의 정리 제안 중 중지 항목(`deletes`와 짝)."""
        return [it for it in s.items if it.label == "cleanup" and it.action == "stop"]

    def stopped_by_us(self, s: CleanupSession) -> frozenset[str]:
        """이 세션의 제안 중 감사 기록상 **우리가 마지막으로 중지한** 서버(운영 화면 중지·정리 승인 모두 같은 기록에 남는다)."""
        marks = power_marks(s.pipeline.audit.entries)
        return frozenset(it.resource_id for it in s.items if marks.get(it.resource_id) is PowerMark.STOPPED_BY_US)

    def restart_targets(self, s: CleanupSession) -> list[str]:
        """다시 시작할 수 있는 서버: 이 백엔드의 감사 기록상 **우리가 마지막으로 멈춘** 서버 중 대상 조건(`executor.start_target_denial`)과
        권한 정책(aws 모드 `v03_allows`)을 통과하는 것. 감사 기록은 aws 모드면 기록 폴더의 파일(서버를 다시 띄워도 남는다), engine 모드면 이 세션의 기록이다."""
        marks = power_marks(s.pipeline.audit.entries)
        return [rid for rid, mark in sorted(marks.items()) if mark is PowerMark.STOPPED_BY_US and self._start_refusal(s, rid, marks) is None]

    def _start_refusal(self, s: CleanupSession, resource_id: str, marks: Mapping[str, PowerMark]) -> str | None:
        code = start_target_denial(s.cloud, resource_id, marks, scope=SCOPE_TAG)
        if code is not None or self.allow is None:
            return code
        try:
            allowed = self.allow(restore_item(resource_id), s.cloud.get(resource_id))
        except CloudError:
            return "target_unavailable"
        return None if allowed else "policy_not_allowed"

    def ops_stop_targets(self, s: CleanupSession) -> list[Item]:
        """운영 화면에서 하나씩 중지할 수 있는 서버: 이 세션의 중지 제안(aws 모드는 이미 `v03_allows`로 걸렀다) 중 아직 우리가 멈추지 않은 것."""
        done = self.stopped_by_us(s)
        return [it for it in self.stops(s) if it.resource_id not in done]

    def ops_blocked_reason(self, s: CleanupSession, action: OpsAction) -> str | None:
        """지금 이 세션에서 운영 화면 조치를 받지 않는 이유(정리 승인과 같은 조건 — 실행 중·보류·확정 못 한 기록).
        보류는 이 계획의 제안을 새로 실행하는 조치(중지·보존 기간 설정)만 막는다 — 다시 시작은 이미 한 중지를 되돌리는 것이라 정리 검토의 보류와 상관없다."""
        if s.running:
            return OPS_BUSY
        if action != "start" and s.approval == "held":
            return OPS_HELD
        blocked = self.blocked_reason()
        return f"{blocked} — 확정한 뒤 다시 시도해 주세요." if blocked else None

    @staticmethod
    def _require_ops_target(session: CleanupSession, rid: str, kind: str, reason: str) -> None:
        """세션 잠금 안에서 실제 조치 대상의 현재 소속을 다시 읽는다."""
        plan_id = session.plan_id
        if not plan_id or plan_id == "ops-view":
            raise WebActionError(409, reason)
        try:
            target = session.cloud.get(rid, kind)
        except CloudError:
            raise WebActionError(409, reason) from None
        if target.tags.get("env") != "test" or target.tags.get("provision-id") != plan_id:
            raise WebActionError(409, reason)

    def ops_stop(self, plan_id: str, resource_id: str, approver: str = WEB_APPROVER) -> OpsOutcome:
        """운영 화면에서 서버 하나를 중지한다. 대상은 이 세션의 중지 제안뿐이고, 정리와 같은 경로(다시 제안 → 승인 → `stop_denial` → `execute_stop_traced` → 감사)를
        그 서버 하나에 대해 돌린다. 정리 승인 상태(승인·대상·결과)는 바꾸지 않는다."""
        s = self.session(plan_id)
        with s.lock:
            self._refuse_if_blocked(s, "stop")
            self._require_ops_target(s, resource_id, "instance", OPS_NOT_STOP_TARGET)
            if resource_id not in {it.resource_id for it in self.stops(s)}:
                raise WebActionError(409, OPS_NOT_STOP_TARGET)
            if resource_id in self.stopped_by_us(s):
                raise WebActionError(409, OPS_ALREADY_STOPPED)
            self._guard()
            r = self._run_ops(s, resource_id, approver, lambda p: next((x for x in p.run() if x.resource_id == resource_id), None))
            if r is None:                                       # 실행 직전 다시 제안했을 때 빠졌다(다시 쓰기 시작함 등) — 아무것도 바꾸지 않았다
                raise WebActionError(409, OPS_NO_LONGER_PROPOSED)
            return self._ops_outcome(s, r)

    def ops_start(self, plan_id: str, resource_id: str, approver: str = WEB_APPROVER) -> OpsOutcome:
        """이 백엔드가 중지한 서버 하나를 다시 시작한다(되돌리기). 대상은 `restart_targets`의 규칙을 통과한 서버뿐이고, 파이프라인의 시작 경로
        (승인 → `start_denial` → `execute_start` → 감사)를 거친다. 정리 승인 상태는 바꾸지 않는다."""
        s = self.session(plan_id)
        with s.lock:
            self._refuse_if_blocked(s, "start")
            self._require_ops_target(s, resource_id, "instance", OPS_NOT_RESTART_TARGET)
            code = self._start_refusal(s, resource_id, power_marks(s.pipeline.audit.entries))
            if code is not None:
                raise WebActionError(409, f"{OPS_NOT_RESTART_TARGET} ({ops_reason(code)})")
            self._guard()
            return self._ops_outcome(s, self._run_ops(s, resource_id, approver, lambda p: p.run_start(resource_id)))

    def retention_targets(self, s: CleanupSession) -> list[Item]:
        """보존 기간을 정할 수 있는 로그 그룹(되돌릴 수 없는 조치, D-089 ④): `_retention_refusal`을 통과한 이 세션의 정리 제안."""
        return [it for it in s.items if self._retention_refusal(s, it.resource_id) is None]

    def _retention_refusal(self, s: CleanupSession, resource_id: str) -> RetentionTargetDenial | None:
        """보존 기간 설정 대상이 아닌 이유의 첫 코드(없으면 None) — 목록과 실행 요청이 같은 규칙을 쓴다.
        ① 이 세션의 정리 제안 중 「함수를 지운 뒤 남은 로그 그룹」(`detectors.find_leftovers`, 시험 태그 범위는 `_ScopedProposer`가 이미 걸렀다)
        ② 지금 보존 기간이 **없음**(`l2_leftovers.run_retention`과 같은 앞 조건 — 값이 있으면 묻지도 않는다. 줄이면 그만큼 기록이 지워진다)
        ③ 권한 정책(aws 모드 `v03_allows`)이 허용. 생산자 함수·가장 오래된 기록은 승인 뒤 실행기가 쓰기 직전에 다시 본다(이 목록은 그 판정을 미리 하지 않는다)."""
        if not any(it.resource_id == resource_id and it.kind == "log_group" and it.label == "cleanup" and it.reason == LEFTOVER_LOG_GROUP
                   for it in s.items):
            return "not_a_leftover_log_group"
        try:
            group = s.cloud.get(resource_id, "log_group")
        except CloudError:
            return "target_unavailable"
        if group.retention_days is not None:
            return RetentionCode.ALREADY_SET
        if self.allow is not None and not self.allow(retention_item(resource_id), group):
            return "policy_not_allowed"
        return None

    def ops_retention(self, plan_id: str, resource_id: str, approver: str = WEB_APPROVER) -> OpsOutcome:
        """로그 그룹 하나의 보존 기간을 `RETENTION_DAYS`로 정한다(되돌릴 수 없음). 대상은 `_retention_refusal`을 통과한 그룹뿐이고,
        파이프라인의 보존 기간 경로(승인 → `execute_set_retention`: 재확인 → 세션 의도 기록에 선점 → 한 번 쓰기 → 다시 읽기 → 감사)를 거친다.
        의도 기록은 정리와 같은 세션 기록이라 aws 모드에서는 정리 의도 파일이다 — 결과를 모르면 남아 새 조치를 막고, 서버 시작 복구(`recover`)가 확정한다."""
        s = self.session(plan_id)
        with s.lock:
            self._refuse_if_blocked(s, "retention")
            self._require_ops_target(s, resource_id, "log_group", OPS_NOT_RETENTION_TARGET)
            code = self._retention_refusal(s, resource_id)
            if code is not None:
                raise WebActionError(409, OPS_NOT_RETENTION_TARGET)
            self._guard()
            return self._ops_outcome(s, self._run_ops(s, resource_id, approver, lambda p: p.run_retention(resource_id)))

    def _refuse_if_blocked(self, s: CleanupSession, action: OpsAction) -> None:
        reason = self.ops_blocked_reason(s, action)
        if reason:
            raise WebActionError(409, reason)

    def _run_ops(self, s: CleanupSession, resource_id: str, approver: str, run: Callable[[Pipeline], _Result]) -> _Result:
        """세션 파이프라인의 사본으로 **이 서버 하나만** 다룬다: 제안은 이 서버만(`_OnlyTargets`), 채널은 이 서버만 승인한다.
        클라우드·감사·의도 기록·장부는 세션 것을 그대로 써(감사 체인이 하나로 이어진다) 세션의 채널·제안자·승인 상태는 건드리지 않는다."""
        channel = _WebChannel()
        channel.approved, channel.approver = frozenset({resource_id}), approver
        p = dataclasses.replace(s.pipeline, channel=channel, proposer=_OnlyTargets(s.pipeline.proposer, {resource_id}),
                                expected_plan_id=s.plan_id,
                                approvers=frozenset({approver}), results=[])
        try:
            r = run(p)
        except CloudError as exc:
            raise WebActionError(503, f"클라우드를 읽지 못했어요({type(exc).__name__}) — 결과를 확정하지 못했어요. 운영 현황을 다시 조회해 주세요.") from None
        except OSError:                                        # 감사 기록 저장 실패(aws 모드 `FileAuditLog`) — 호출 전이면 실행하지 않았고, 뒤라면 결과를 확정하지 못했다
            raise WebActionError(503, OPS_AUDIT_UNSAVED) from None
        finally:
            s.pipeline.request_seq = p.request_seq             # 요청 ID는 세션 하나의 순번을 이어 쓴다(정리 승인의 요청 ID와 겹치지 않게)
        if r is not None:
            s.ops_results[resource_id] = r
        return r

    def _ops_outcome(self, s: CleanupSession, r: StepResult) -> OpsOutcome:
        """성공(`ok`)은 실행기가 EXECUTED라고 한 때만이고, 보이는 상태는 클라우드를 다시 읽어 정한다. 거부·결과 불명은 사유 코드와 함께 실패로 보인다."""
        if r.outcome == "EXECUTED":
            confirm = {"stop": self._confirm_stopped, "start": self._confirm_started, RETENTION_ACTION: self._confirm_retention}[r.action]
            status, detail = confirm(s, r)
        else:
            status, detail = OPS_STATUS_NOT_OK.get(r.outcome, OPS_NOT_DONE_STATUS), ops_reason(r.code or r.outcome)
        return OpsOutcome(r.resource_id, r.action, r.outcome, r.code, r.outcome == "EXECUTED", status, detail)


# ---------------------------------------------------------------- 운영 화면 조치(D-089)
# D-049의 읽기 전용 운영 현황은 그대로 두고, 조치는 아래 목록이 허락한 대상에만 받는다. 목록은 서버가 정한다(화면이 계산하지 않는다).
EXPIRY_FLAGS = frozenset({"expired", "expiring_soon"})   # `ops_status.FLAG_KO`의 만료 표시 — 정리 제안(`RuleAndExpiryProposer`)에 오르지 않은 만료 자원(범위 밖·읽지 못한 것 등)은 따로 알린다
OpsAction = Literal["stop", "start", "retention"]
OPS_MOCK_REFUSAL = "모의(mock) 모드에는 운영 화면 조치가 없어요 — engine 또는 aws 모드의 서버에서 해 주세요."
# aws-start는 정리용 역할 없이 배포와 그 배포의 되돌리기만 연다(`_make_aws_start_backend`, D-084) — 조치는 정리용 역할로 하므로 이 모드의 사유로 거절한다
OPS_START_REFUSAL = ("이 서버(실제 배포 모드)에는 운영 화면 조치가 없어요 — 정리용 역할 없이 배포와 그 배포의 되돌리기만 열어 두었어요. "
                     "이번 배포가 만든 자원은 배포 화면의 「이번 배포 되돌리기」로 지워 주세요.")
OPS_BUSY = "정리 작업이 진행 중이에요 — 끝난 뒤 다시 시도해 주세요."
OPS_HELD = "이 계획의 정리가 보류 중이에요 — 정리 화면에서 검토를 다시 연 뒤 시도해 주세요."
OPS_NOT_STOP_TARGET = "이 계획의 정리 제안에 있는 중지 대상이 아니에요 — 운영 화면은 제안된 서버만 중지해요."
OPS_ALREADY_STOPPED = "이 서버는 이미 중지했어요."
OPS_NO_LONGER_PROPOSED = "다시 확인해 보니 지금은 방치 후보가 아니어서 중지하지 않았어요 — 운영 현황을 다시 조회해 주세요."
OPS_STOPPED_OUTSIDE_APPROVAL = "정리 승인 밖에서 이미 중지(운영 화면 등) — 이번 승인에서 제외"
OPS_NOT_RESTART_TARGET = "다시 시작할 수 있는 서버가 아니에요 — 이 백엔드가 중지한 서버만 되돌려요."
OPS_RESTARTED_NOTE = "중지한 뒤 운영 화면에서 되돌림"
OPS_NOT_RETENTION_TARGET = "보존 기간을 정할 수 있는 로그 그룹이 아니에요 — 운영 화면은 서버가 고른 그룹만 다뤄요."
OPS_RETENTION_SET = f"보존 기간 {RETENTION_DAYS}일"
OPS_RETENTION_CHECKING = "보존 기간 확인 중"
ALREADY_STOPPED_LABEL = "이미 중지함(이번 승인 제외)"
OPS_NOT_DONE_STATUS = "실행하지 않음"
OPS_AUDIT_UNSAVED = "감사·의도 기록을 저장하지 못했어요 — 결과를 확정하지 못했어요. 기록 폴더를 확인한 뒤 운영 현황을 다시 조회해 주세요."
OPS_STATUS_NOT_OK = {"UNKNOWN": "결과 모름 · 확인 필요"}   # 결과를 모르면 「실행하지 않음」이라고도 단정하지 않는다
OPS_CODE_KO = {                                        # 거부·보류 사유 코드의 화면 문구(판정은 실행기·파이프라인이 코드로 한다)
    "unauthorized_approver": "승인한 사람이 허용된 승인자가 아니에요.",
    "resource_mismatch": "승인한 대상과 실행 대상이 달라요.",
    "action_mismatch": "승인한 조치와 실행할 조치가 달라요.",
    "approval_expired": "승인이 만료됐어요.",
    "target_unavailable": "대상을 다시 읽지 못했어요 — 상태를 모르니 실행하지 않았어요.",
    "out_of_scope": "시험 태그(env=test) 범위의 자원이 아니에요.",
    "activity_unknown": "승인 뒤 사용 여부를 확인하지 못했어요 — 쓰는 중일 수 있어 중지하지 않았어요.",
    "activity_after_approval": "승인 뒤 사용 흔적이 있어 중지하지 않았어요.",
    "activity_unobservable": "기록되지 않는 접속 경로(키 페어 SSH 등)가 있어 「쓰지 않음」을 확인할 수 없어요 — 중지하지 않았어요.",
    "evidence_mismatch": "제안 근거가 지금 상태와 맞지 않아 실행하지 않았어요.",
    "not_stopped_by_us": "이 백엔드가 중지한 기록이 없어요(남이 멈췄거나 이미 되돌렸어요).",
    "not_stopped": "서버가 지금 멈춰 있지 않아요(누군가 이미 켰을 수 있어요).",
    "policy_not_allowed": "권한 정책이 허용하지 않는 조치예요.",
    "not_a_leftover_log_group": "이 계획의 정리 제안에 있는 「함수를 지운 뒤 남은 로그 그룹」이 아니에요.",
    RetentionCode.APPROVAL_REUSED: "같은 승인 요청이 이미 쓰였어요 — 다시 쓰지 않았어요.",
    RetentionCode.POLICY_VERSION_CHANGED: "승인한 뒤 정책 버전이 바뀌었어요 — 실행하지 않았어요.",
    RetentionCode.TARGET_MISSING: "대상을 찾지 못했어요(이미 지워졌을 수 있어요).",
    RetentionCode.NOT_A_LOG_GROUP: "로그 그룹이 아니에요.",
    RetentionCode.GUARD_DENIED: "재확인에 필요한 읽기가 권한으로 거부됐어요 — 바꾸지 않았어요.",
    RetentionCode.GUARD_UNKNOWN: "재확인에 필요한 읽기에 실패했어요 — 바꾸지 않았어요.",
    RetentionCode.ALREADY_SET: "보존 기간이 이미 정해져 있어요 — 누군가 정한 값은 바꾸지 않아요(줄이면 그만큼 기록이 지워져요).",
    RetentionCode.PRODUCER_ACTIVE: "이 그룹에 기록을 쓰는 함수가 아직 있어요 — 과거 시각의 기록이 들어와 지워질 수 있어 바꾸지 않았어요.",
    RetentionCode.PRODUCER_UNKNOWN: "기록을 쓰는 함수가 없는지 확인하지 못했어요 — 바꾸지 않았어요.",
    RetentionCode.OLDER_DATA_PROTECTED: f"{RETENTION_SAFE_AGE.days}일보다 오래된 기록이 있거나 끝까지 확인하지 못했어요 — 지워질 수 있어 바꾸지 않았어요.",
    RetentionCode.WRITE_DENIED: "권한 정책이 쓰기를 거부했어요 — 바뀌지 않았어요.",
    RetentionCode.UNCONFIRMED: "쓴 뒤 다시 읽은 값이 목표와 달라요 — 성공으로 보지 않아요. 운영 현황을 다시 조회해 주세요.",
    RetentionCode.UNKNOWN: "보존 기간 설정 결과를 확인하지 못했어요 — 성공으로 보지 않아요. 서버를 다시 시작하면 상태를 읽어 확정해요.",
    "DENIED": "권한 정책이 거부했어요.",
    "UNKNOWN": "결과를 확인하지 못했어요 — 성공으로 보지 않아요. 운영 현황을 다시 조회해 주세요.",
}


def ops_reason(code: str) -> str:
    return OPS_CODE_KO.get(code, f"사유 코드 {code}")


@dataclass(frozen=True)
class OpsTarget:
    id: str
    name: str


@dataclass(frozen=True)
class OpsActions:
    """운영 화면이 버튼을 그릴 대상. 화면은 이 목록에 없는 자원에는 조치 버튼을 그리지 않는다."""
    cleanup_candidates: tuple[OpsTarget, ...]     # 정리 제안(정리 화면과 같은 규칙) — 「정리 검토로 이동」
    expiry_not_proposed: tuple[OpsTarget, ...]    # 만료(임박) 표시가 있지만 정리 제안에는 없는 자원
    stoppable: tuple[OpsTarget, ...]              # 하나씩 중지할 수 있는 서버(`CleanupBackend.ops_stop_targets`)
    stop_blocked_reason: str | None               # 지금 중지를 받지 않는 이유(있으면 버튼을 막는다)
    restartable: tuple[OpsTarget, ...]            # 다시 시작할 수 있는 서버(`CleanupBackend.restart_targets`)
    start_blocked_reason: str | None              # 지금 다시 시작을 받지 않는 이유(보류는 해당 없음)
    retention_targets: tuple[OpsTarget, ...]      # 보존 기간을 정할 수 있는 로그 그룹(`CleanupBackend.retention_targets`, 되돌릴 수 없음)
    retention_blocked_reason: str | None          # 지금 보존 기간 설정을 받지 않는 이유


@dataclass(frozen=True)
class OpsOutcome:
    """운영 화면 조치 하나의 결과. `ok`는 실행기가 EXECUTED라고 한 때만 참이다."""
    resource_id: str
    action: str
    outcome: str
    code: str
    ok: bool
    status: str
    detail: str


def _target(it: Item) -> OpsTarget:
    return OpsTarget(it.resource_id, display_name(it))


# ---------------------------------------------------------------- 조립
@dataclass
class WebBackend:
    mode: str
    deploy: DeployBackend | None = None        # mock이면 None(스텁 그대로)
    cleanup: CleanupBackend | None = None
    mfa: ScreenMfa | None = None               # aws-start만: 화면에서 받은 MFA 코드(메모리에만, 한 번 쓰고 버린다)
    # 서버 인스턴스 ID(시작할 때마다 새로). 화면은 위험 작업 직전에 모드·인스턴스를 다시 받아 함께 보내고, 서버는 자기 것과 다르면 거부한다 —
    # 화면을 열어 둔 채 서버를 다른 모드로 다시 띄웠을 때 옛 표기를 믿고 승인하는 것을 막는다.
    instance: str = field(default_factory=lambda: secrets.token_hex(8))

    @property
    def label(self) -> str:
        return MODE_LABELS[self.mode]

    @property
    def deploy_enabled(self) -> bool:
        """배포(생성)를 받는가 — mock은 스텁이 받고, engine은 가상 환경에서 받고, aws는 복구 역할 준비 전이라 닫혀 있다. 화면은 이 값으로 연결·승인 버튼을 막는다."""
        return self.deploy is None or self.deploy.enabled

    @property
    def deploy_blocked_reason(self) -> str | None:
        return None if self.deploy_enabled else self.deploy.disabled_reason  # type: ignore[union-attr]

    @property
    def start_role_name(self) -> str | None:
        return self.deploy.start_role_name if self.deploy is not None else None

    @property
    def mfa_on_screen(self) -> bool:
        """화면에서 MFA 코드를 받는가(aws-start) — 받지 않는 모드에 코드를 보내면 거절한다."""
        return self.mfa is not None

    def ops_report(self, plan_id: str) -> OpsReport:
        """운영 현황(D-049, 읽기 전용). mock은 보여 줄 실제 값이 없으므로 지어내지 않고 거절한다.
        aws-start는 그 계획을 배포할 때 만든 세션으로만 읽는다(새 MFA를 묻지 않는다, 세션이 끝났으면 거절)."""
        if self.mode == "aws-start" and self.deploy is not None:
            cloud = self.deploy.reader(plan_id)
            try:
                return collect_ops_status(cloud, datetime.now(timezone.utc), scope=SCOPE_TAG, plan_id=plan_id)
            except Exception as exc:
                raise WebActionError(502, f"운영 현황을 읽지 못했어요({type(exc).__name__}).") from None
        if self.cleanup is None:
            raise WebActionError(409, "모의(mock) 모드에는 운영 현황이 없어요 — engine 또는 aws 모드의 서버에서 조회해 주세요.")
        try:
            cloud, clock = self.cleanup.read_world(plan_id)
            return collect_ops_status(cloud, clock.now(), scope=SCOPE_TAG, plan_id=None if plan_id == "ops-view" else plan_id)
        except WebActionError:
            raise
        except Exception as exc:                                    # 원문에는 계정 번호가 든 ARN이 있을 수 있어 종류만 알린다
            raise WebActionError(502, f"운영 현황을 읽지 못했어요({type(exc).__name__}).") from None

    def _ops_cleanup(self) -> CleanupBackend:
        if self.cleanup is None:                                    # 정리 백엔드가 없는 모드는 mock과 aws-start뿐 — 사유가 달라 문구도 나눈다
            raise WebActionError(409, OPS_START_REFUSAL if self.mode == "aws-start" else OPS_MOCK_REFUSAL)
        return self.cleanup

    def ops_actions(self, plan_id: str) -> OpsActions:
        """운영 화면의 조치 대상(D-089). 정리 화면과 **같은 계획 세션**의 제안에서 고른다(읽기만 — 세션이 없으면 제안을 읽어 만든다)."""
        cb = self._ops_cleanup()
        s = cb.session(plan_id)
        report = self.ops_report(plan_id)
        visible = {(i.kind, i.id) for i in report.items}
        proposals = [it for it in s.items if it.label == "cleanup" and (it.kind, it.resource_id) in visible]
        proposed = {it.resource_id for it in proposals}
        return OpsActions(
            cleanup_candidates=tuple(_target(it) for it in proposals),
            expiry_not_proposed=tuple(OpsTarget(i.id, kind_and_id(i.kind, i.id)) for i in report.items
                                      if EXPIRY_FLAGS & set(i.flags) and i.id not in proposed),
            stoppable=tuple(_target(it) for it in cb.ops_stop_targets(s) if (it.kind, it.resource_id) in visible),
            stop_blocked_reason=cb.ops_blocked_reason(s, "stop"),
            restartable=tuple(OpsTarget(rid, kind_and_id("instance", rid)) for rid in cb.restart_targets(s) if ("instance", rid) in visible),
            start_blocked_reason=cb.ops_blocked_reason(s, "start"),
            retention_targets=tuple(_target(it) for it in cb.retention_targets(s) if (it.kind, it.resource_id) in visible),
            retention_blocked_reason=cb.ops_blocked_reason(s, "retention"))

    def ops_stop(self, plan_id: str, resource_id: str, approver: str = WEB_APPROVER) -> OpsOutcome:
        """운영 화면에서 서버 하나 중지(`CleanupBackend.ops_stop`). 모의 모드는 성공처럼 답하지 않고 거절한다."""
        return self._ops_cleanup().ops_stop(plan_id, resource_id, approver)

    def ops_start(self, plan_id: str, resource_id: str, approver: str = WEB_APPROVER) -> OpsOutcome:
        """이 백엔드가 중지한 서버 하나 다시 시작(`CleanupBackend.ops_start`). 모의 모드는 성공처럼 답하지 않고 거절한다."""
        return self._ops_cleanup().ops_start(plan_id, resource_id, approver)

    def ops_retention(self, plan_id: str, resource_id: str, approver: str = WEB_APPROVER) -> OpsOutcome:
        """로그 그룹 하나의 보존 기간 설정(`CleanupBackend.ops_retention`, 되돌릴 수 없음). 모의 모드는 성공처럼 답하지 않고 거절한다."""
        return self._ops_cleanup().ops_retention(plan_id, resource_id, approver)

    def check_client(self, expected_mode: str | None, server_instance: str | None) -> None:
        """위험 작업(배포 승인·정리 백업·정리 승인)의 요청이 **지금 이 서버**의 모드·인스턴스를 보고 보낸 것인지 확인한다.
        engine·aws는 둘 다 필수이고 같아야 한다. mock은 보내지 않아도 되지만(기존 스텁 호환) 보냈다면 같아야 한다."""
        if self.mode == "mock" and expected_mode is None and server_instance is None:
            return
        same_mode = isinstance(expected_mode, str) and hmac.compare_digest(expected_mode, self.mode)
        same_instance = isinstance(server_instance, str) and hmac.compare_digest(server_instance, self.instance)
        if not (same_mode and same_instance):
            raise WebActionError(409, "서버 실행 모드가 화면이 본 것과 달라요(서버가 다시 시작됐을 수 있어요) — 화면을 새로 고쳐 모드를 확인한 뒤 다시 승인해 주세요.")


def engine_world(plan_id: str, *, with_extra: bool = False, manifest: Mapping[str, Any] | None = None) -> tuple[Any, Any]:
    """가상 환경의 정리 무대(`cleanup_demo`와 같은 모양): 방치 서버(붙은 볼륨 포함)·안 붙은 방치 볼륨·데이터가 있는 로그 그룹(모두 `env=test`, CPC가 만든 표시 있음)과
    `with_extra`면 CPC가 만들지 않은 볼륨 하나(`env=test`, 표시 없음 — 추가 자원)를 더한다(추가 자원 확인을 켠 engine 모드의 무대).
    정책 래퍼(`PolicyEnforcedCloud` + 시험 정책)로 감싸 실제 AWS의 권한 거부와 같은 모양을 낸다."""
    from .demo import MANIFEST
    from .fake_cloud import FakeCloud
    from .wrappers import Policy, PolicyEnforcedCloud
    if manifest is not None:                 # content 검사: 볼륨에 담긴 파일 목록을 복원 검사가 계산할 수 있는 모양으로 둔다
        MANIFEST = dict(manifest)
    clock = SimClock()
    fake = FakeCloud(clock)
    fake.add_recycle_rule()   # 시연 준비: 모의 클라우드는 실제 계정처럼 기본 보관 규칙이 없다 — 리전 수준 규칙 하나를 둔다(D-099 ⑤)
    d = timedelta
    made = {"env": "test", "created-by": "agent", "provision-id": plan_id}      # CPC가 만든 자원의 표시(추가 자원이 아니다) — 이 무대의 자원은 CPC가 만든 것으로 둔다
    attached = fake.add_volume(tags=dict(made), age=d(days=12), data_manifest=MANIFEST)
    fake.add_volume(tags=dict(made), age=d(days=15), data_manifest=MANIFEST)
    fake.add_instance(tags=dict(made), volume_ids=[attached], last_activity_ago=d(days=3))
    fake.add_log_group(f"/aws/lambda/{plan_id[:40]}-test", stored_bytes=4096, tags=dict(made))
    if with_extra:
        fake.add_volume(tags={"env": "test", "owner": "someone"}, age=d(days=20), data_manifest=MANIFEST)   # CPC가 만들지 않은 자원 — 추가 자원 확인에서 소유자가 고른다
    fake.add_volume(tags={"env": "prod"}, age=d(days=30), data_manifest=MANIFEST)          # 범위 밖(시험 태그 아님) — 계획에 나오면 안 된다
    return PolicyEnforcedCloud(fake, Policy.sandbox()), clock


def make_backend(env: Mapping[str, str] | None = None, *, token_provider: Callable[[], str] | None = None, sts: Any | None = None,
                 recovery_cloud: Callable[[Any], Any] | None = None, start_cloud_factory: Callable[..., Any] | None = None,
                 deploy_options: Mapping[str, Any] | None = None, restore_port_factory: Callable[[], Any] | None = None) -> WebBackend:
    """서버 시작 때 한 번 부른다. 알 수 없는 모드는 `WebBackendConfigError`, aws 모드의 승인·설정 문제는 `aws_session`의 예외로 **세션을 만들기 전에** 멈춘다.
    `token_provider`·`sts`·`recovery_cloud`는 시험용(가짜 MFA 입력·가짜 STS·가짜 읽기 클라우드)이다."""
    env = os.environ if env is None else env
    mode = resolve_mode(env)
    restore_check = env.get(ENV_WEB_RESTORE_CHECK, "")
    if restore_check and mode != "engine":
        raise WebBackendConfigError(f"{ENV_WEB_RESTORE_CHECK}는 engine 모드에서만 쓴다(실제 격리 복원 어댑터는 연결돼 있지 않다)")
    if mode == "mock":
        return WebBackend("mock")
    if mode == "engine":
        from .clock import SimClock as _Sim
        from .fake_cloud import FakeCloud
        deploy_cloud = FakeCloud(_Sim())                 # 서버가 살아 있는 동안 하나: 만든 자원이 남아 다음 배포의 한도·중복 검사에 보인다
        wait = VirtualWait()
        backend = WebBackend("engine", DeployBackend(lambda _pid: deploy_cloud, sleep=wait.sleep, monotonic=wait.monotonic), None)
        backend.cleanup = _engine_cleanup(env, backend.instance, restore_check, restore_port_factory)
        return backend
    if mode == "aws-start":
        return _make_aws_start_backend(env, token_provider=token_provider, sts=sts, cloud_factory=start_cloud_factory, deploy_options=deploy_options or {})
    return _make_aws_backend(env, token_provider=token_provider, sts=sts, recovery_cloud=recovery_cloud)


def _engine_cleanup(env: Mapping[str, str], instance: str, restore_check: str, port_factory: Callable[[], Any] | None) -> CleanupBackend:
    """engine 모드의 정리 백엔드. 기록 폴더가 있으면 감사·의도를 파일에 남기고, `content` 검사를 켜면 복원 검증기를 바꾼다(`engine_state`)."""
    guard_cloud = _claim_guard(env, lambda pid: f"engine/{pid}")
    raw = env.get(ENV_WEB_STATE_DIR, "")
    if restore_check not in ("", "content"):
        raise WebBackendConfigError(f"{ENV_WEB_RESTORE_CHECK}에 모르는 값이 있다 — 비우거나 content를 쓴다")
    if not raw:
        if restore_check:
            raise WebBackendConfigError(f"{ENV_WEB_RESTORE_CHECK}를 켜려면 {ENV_WEB_STATE_DIR}가 필요하다 — 호출 상한과 중단 기록을 남겨야 한다")
        return CleanupBackend(lambda pid: engine_world(pid, with_extra=True), extras=True, guard_cloud=guard_cloud)

    from .engine_state import DEMO_MANIFEST, EngineState, MixedState, open_state_dir
    try:
        state_dir = open_state_dir(Path(raw).expanduser(), (AUDIT_FILE, CLEANUP_INTENTS_FILE, BACKUP_INTENTS_FILE, DEPLOY_INTENTS_FILE))
    except MixedState as exc:
        raise WebBackendConfigError(str(exc)) from None
    except OSError as exc:
        raise WebBackendConfigError(f"{ENV_WEB_STATE_DIR}에 기록을 저장할 수 없다({type(exc).__name__}) — 서버를 시작하지 않는다") from None
    content = restore_check == "content"
    state = EngineState(state_dir, instance=instance, content=content, port_factory=port_factory)
    cleanup_intents, backup_intents = state_dir / CLEANUP_INTENTS_FILE, state_dir / BACKUP_INTENTS_FILE
    DurableIntentLog(cleanup_intents)
    DurableIntentLog(backup_intents)
    manifest = DEMO_MANIFEST if content else None
    return CleanupBackend(lambda pid: engine_world(pid, with_extra=True, manifest=manifest), extras=True, guard_cloud=guard_cloud,
                          audit_for=state.audit_for, verifier_for=state.verifier_for if content else None,
                          intents_path=cleanup_intents, backup_intents_path=backup_intents,
                          content_intents_path=state.content_intents, request_tag=instance)


def _claim_guard(env: Mapping[str, str], namespace: Callable[[str], str]) -> Callable[[str, Any], Any] | None:
    """SERVER_GUARD_CLAIM_*가 있으면 삭제 클라우드를 공용 선점으로 감싼다. 없으면 None(지금 동작)."""
    from .shared_claims import ClaimingCloud, open_checked
    claims = open_checked(env)
    if claims is None:
        return None
    return lambda plan_id, cloud: ClaimingCloud(cloud, claims, namespace(plan_id))


def prepare_state_dir(env: Mapping[str, str]) -> Path:
    """aws 모드의 기록 폴더를 확인한다 — **MFA를 묻기 전에**: 설정이 없거나, 만들 수 없거나, 쓸 수 없으면(`fsync`까지 시험) 서버를 시작하지 않는다."""
    raw = env.get(ENV_WEB_STATE_DIR, "")
    if not raw:
        raise WebBackendConfigError(f"aws 모드에는 {ENV_WEB_STATE_DIR}(감사·의도 기록 폴더)가 필요하다 — 기록 없이 실제 AWS를 바꾸지 않는다")
    path = Path(raw).expanduser()
    from .engine_state import claim_state_dir

    try:
        owner = claim_state_dir(path, "aws")          # 기록 파일을 열기 **전에** 폴더의 주인이 된다(새 폴더도 여기서 만든다)
        fd, tmp = tempfile.mkstemp(dir=path, prefix=".write-check-")
        try:
            os.write(fd, b"ok")
            os.fsync(fd)
        finally:
            os.close(fd)
            os.unlink(tmp)
    except OSError as exc:
        raise WebBackendConfigError(f"{ENV_WEB_STATE_DIR}에 기록을 저장할 수 없다({type(exc).__name__}) — 서버를 시작하지 않는다") from None
    if owner != "aws":
        raise WebBackendConfigError(f"{ENV_WEB_STATE_DIR}에 engine 모드의 모의 기록이 있다 — 실제 AWS 기록은 다른 폴더에 남긴다")
    return path


AUDIT_FILE = "web_audit.jsonl"
CLEANUP_INTENTS_FILE = "web_cleanup_intents.json"
BACKUP_INTENTS_FILE = "web_backup_intents.json"
AWS_DEPLOY_CLOSED = ("aws 모드 배포는 닫혀 있어요 — 배포가 중간에 끊겼을 때 재시작 복구를 끝낼 역할(인스턴스 프로파일·RDS 읽기 권한)이 "
                     "아직 없어서예요(#200 2차 리뷰). 실제 배포 시험은 시작 시험 도구(l2_start_check)로 해요.")


def _make_aws_backend(env: Mapping[str, str], *, token_provider: Any, sts: Any, recovery_cloud: Callable[[Any], Any] | None = None) -> WebBackend:
    """aws 모드: **정리만** 연다. 배포(생성)는 재시작 복구를 끝낼 역할이 준비될 때까지 닫는다(fail-closed, 시작용 승인 표시가 있어도) —
    정리용 역할(v03)은 표준 SSM 계획이 만드는 인스턴스 프로파일·RDS를 읽지 못해, 배포가 중간에 끊기면 남은 생성 의도를 확정할 수 없다."""
    from . import aws_session as aws
    from .audit import FileAuditLog
    # ① 기록 먼저(MFA 전): 폴더·감사 기록·의도 기록을 열지 못하면 시작하지 않는다(깨진 기록은 AuditLogCorrupt·IntentLogUnreadable로 멈춘다)
    state_dir = prepare_state_dir(env)
    guard_cloud = _claim_guard(env, lambda _pid: f"aws/{cleanup_session.region}")   # 설정이 틀리면 MFA 전에 멈춘다(이름은 호출 때 읽는다)
    clock = RealClock()
    audit = FileAuditLog(state_dir / AUDIT_FILE, clock.now)
    cleanup_intents = state_dir / CLEANUP_INTENTS_FILE
    DurableIntentLog(cleanup_intents)
    backup_intents = state_dir / BACKUP_INTENTS_FILE
    DurableIntentLog(backup_intents)
    # ② 정리용 세션: 승인 표시·역할·MFA·계정·리전이 맞지 않으면 MFA 코드를 묻기 전에 예외로 멈춘다(서버가 뜨지 않는다)
    # 운영자 설정으로 고정한다. 요청의 plan_id로 역할 범위를 넓히지 않는다.
    power_plan = env.get("SERVER_GUARD_WEB_POWER_PLAN_ID", "")
    cleanup_session = aws.create_session(aws.config_from_env(env), token_provider=token_provider, sts=sts, env=env,
                                         web_power_plan=power_plan)
    cleanup_session.require_valid()
    backend = WebBackend("aws")

    def cloud_and_clock(_plan_id: str) -> tuple[Any, Any]:
        from .boto3_cloud import Boto3Cloud
        cleanup_session.require_valid()
        return Boto3Cloud(cleanup_session.region, session=cleanup_session.session), RealClock()

    def web_allows(item: Item, resource: Any) -> bool:
        if item.action in ("stop", "start"):
            if not power_plan or resource.tags.get("provision-id") != power_plan:
                return False
        return v03_allows(item, resource)

    cleanup = CleanupBackend(cloud_and_clock, background=True, backup_poll=timedelta(seconds=15), backup_max_wait=timedelta(minutes=15),
                             before_call=cleanup_session.require_valid, allow=web_allows, audit=audit, intents_path=cleanup_intents,
                             backup_intents_path=backup_intents, request_tag=backend.instance, guard_cloud=guard_cloud)
    deploy = DeployBackend(None, audit=audit, disabled_reason=AWS_DEPLOY_CLOSED)
    # ③ 요청을 받기 전에 지난 실행의 미완료 삭제·백업 호출을 확정한다(읽기만). 남은 것이 없으면 클라우드를 부르지 않는다.
    if DurableIntentLog(cleanup_intents).pending() or DurableIntentLog(backup_intents).pending():
        if recovery_cloud is not None:
            reader = recovery_cloud(cleanup_session)
        else:
            from .boto3_cloud import Boto3Cloud
            reader = Boto3Cloud(cleanup_session.region, session=cleanup_session.session)
        cleanup.recover(reader)
    audit.append("resumed", resource_id="", code="web_server_started",          # 시작·복구 결과를 감사 체인에 남긴다(저장 실패면 예외로 서버가 뜨지 않는다)
                 details={"instance": backend.instance, "cleanup_blocked": cleanup.blocked_reason() is not None, "deploy_enabled": False,
                          "start_approval_ignored": env.get(aws.ENV_ALLOW_START) == "1", "cleanup_unresolved": list(cleanup.unresolved),
                          "recovery_errors": [cleanup.recovery_error] if cleanup.recovery_error else []})
    backend.deploy, backend.cleanup = deploy, cleanup
    return backend


# ---------------------------------------------------------------- aws-start: 실제 AWS 배포(시작용 역할, D-091 초안)
DEPLOY_INTENTS_FILE = "web_deploy_intents.json"
# 시작용 권한 정책 v03이 만들고 지울 수 있는 것: 서버와 SSM 접속용 자원(C4에서 실제로 검증한 범위). 로그 그룹·DB는 권한 밖이다
START_KINDS = ("instance", "security_group", "role", "instance_profile")
START_DESIGN_KINDS = ("instance",)                                   # 설계서에 적을 수 있는 종류(접속용 3종은 코드가 덧붙인다)
START_SESSION_MARGIN = timedelta(minutes=5)
UNCONFIRMED_MARK = "생성 결과 확인 전"           # 의도 기록이 확정 전인 배포에 붙이는 「확정 못 한 자원」 표시
AUTO_TEARDOWN_AFTER = timedelta(minutes=50)   # 만든 뒤 50분: 배포 세션(약 1시간)이 살아 있는 동안, D-091의 「1시간 안 정리」보다 먼저
DEPLOY_STATE_FILE = "web_deploy_state.json"
APP_SETUP_GRACE = timedelta(minutes=10)        # 앱 설치에 넉넉히 주는 시간 — 지나도 꺼져 있으면 「준비 중」이 아니라 실패로 본다
SELF_TERMINATE_MINUTES = 50                     # 실제 배포 모드의 서버는 켜진 뒤 50분에 **스스로 꺼지고 종료된다**(AWS 쪽 안전장치 — 이 서버가 멈춰도 요금이 이어지지 않게)
TEARDOWN_RETRY_SECONDS = 120                    # 다 지우지 못한 정리는 2분마다 다시 시도한다
TEARDOWN_MAX_RETRIES = 30                       # 최대 30번(약 1시간) — 그 뒤에는 감사 기록에 「포기」를 남기고 사람이 확인한다


class _ConfigChecked(Exception):
    """설정 확인용: MFA 코드를 묻기 직전까지 모든 검사를 통과했다(실제로는 묻지 않는다)."""


def _no_mfa() -> str:
    raise _ConfigChecked()


def _make_aws_start_backend(env: Mapping[str, str], *, token_provider: Any, sts: Any, cloud_factory: Callable[..., Any] | None = None,
                            deploy_options: Mapping[str, Any] | None = None) -> WebBackend:
    """aws-start 모드: **배포(생성)와 그 배포의 되돌리기만** 연다. 정리 화면은 닫는다(정리용 역할은 승인된 팀 계정에서만 열린다, D-084).
    - 서버를 시작할 때(MFA를 묻기 전에): 기록 폴더, 시작용 승인 표시·역할·MFA·계정·리전·권한 경계, 웹 배포 승인 파일(D-091)·실행 원장을 확인한다. 하나라도 틀리면 시작하지 않는다.
    - 승인할 때: 원장에 한 칸을 쓴 뒤 **그 계획 ID를 세션 태그로 단 시작용 세션**을 만든다(서버 터미널에서 MFA 입력). 세션은 계획별로 들고 있다가
      운영 조회와 되돌리기에 다시 쓴다 — 세션이 끝나는 시각(약 1시간)이 곧 정리 기한이다. 끝났으면 되돌리기는 MFA를 다시 묻는다.
    - 서버를 다시 켰을 때 확정하지 못한 배포가 기록에 있으면, 새 배포를 받기 전에 그 계획의 세션(MFA)으로 대조해 확정한다. 확정하지 못하면 배포를 막는다.
    - 실행한 배포는 기록 파일(`DEPLOY_STATE_FILE`)에 남기고, 만든 뒤 `AUTO_TEARDOWN_AFTER`가 지나면 서버가 스스로 되돌린다(D-091의 1시간 안 정리).
      다시 켰을 때 기한이 지났거나 지우다 멈춘 배포는 바로 이어서 지운다(그 계획의 세션이 없으면 MFA를 묻는다).
    - `deploy_options`는 시험용(가상 시계·타이머)이다."""
    from . import aws_session as aws
    from .audit import FileAuditLog
    from .provision import FileIntentLog
    from .web_deploy import DeployApprovalError, DeployLedger
    state_dir = prepare_state_dir(env)
    config = aws.start_config_from_env(env)
    boundary = (env.get(aws.ENV_START_BOUNDARY) or "").strip()
    if not boundary:
        raise WebBackendConfigError(f"aws-start 모드에는 {aws.ENV_START_BOUNDARY}(시작용 정책이 요구하는 권한 경계 정책 ARN)가 필요하다")
    try:
        aws.create_session(config, token_provider=_no_mfa, sts=sts, env=env, purpose="start", session_tags={aws.SESSION_TAG_KEY: "plan-startup-check"})
    except _ConfigChecked:
        pass                                                         # 승인 표시·역할 이름·계정·리전·프로파일 검사를 모두 통과했다(MFA는 묻지 않았다)
    try:
        ledger = DeployLedger.from_env(env, config.expected_account)
    except DeployApprovalError as exc:
        raise WebBackendConfigError(str(exc)) from None
    clock = RealClock()
    audit = FileAuditLog(state_dir / AUDIT_FILE, clock.now)
    intents_path = state_dir / DEPLOY_INTENTS_FILE
    FileIntentLog(intents_path).unresolved()                         # 읽을 수 없으면 IntentLogCorrupt로 멈춘다(무시하고 새로 시작하지 않는다)
    sessions: dict[str, Any] = {}
    lock = threading.Lock()

    def make_cloud(session: Any) -> Any:
        if cloud_factory is not None:
            return cloud_factory(session=session, boundary=boundary)
        from .boto3_cloud import Boto3Cloud
        return Boto3Cloud(session.region, session=session.session, role_permissions_boundary=boundary, self_terminate_minutes=SELF_TERMINATE_MINUTES)

    def session_for(plan_id: str, *, may_prompt: bool) -> Any:
        with lock:
            current = sessions.get(plan_id)
            if current is not None:
                try:
                    current.require_valid(margin=START_SESSION_MARGIN)
                    return current
                except aws.SessionExpired:
                    sessions.pop(plan_id, None)
            if not may_prompt:
                raise WebActionError(409, "이 계획을 배포할 때 만든 AWS 세션이 끝났어요 — 운영 조회는 세션이 살아 있는 동안만 돼요. 되돌리기는 MFA를 다시 입력하면 할 수 있어요.")

            def token() -> str:                                      # 화면이 준 코드가 있으면 그것을 한 번 쓰고, 없으면 서버 터미널에 묻는다
                code = screen_mfa.take(plan_id)
                if code is not None:
                    return code
                print(f"\n[CPC aws-start] 계획 {plan_id}의 시작용 세션을 만듭니다 — MFA 코드를 입력해 주세요.")
                return (token_provider or aws._prompt_token)()
            try:
                created = aws.create_session(config, token_provider=token, sts=sts, env=env, purpose="start",
                                             session_tags={aws.SESSION_TAG_KEY: plan_id})
            except aws.SessionConfigError as exc:
                if "AccessDenied" in str(exc):                       # AWS가 거절 — 대개 틀린·이미 쓴 MFA 코드(화면에 그렇게 안내한다)
                    raise MfaRejected() from exc
                raise
            sessions[plan_id] = created
            return created

    def app_checker(plan_id: str, server_id: str, command: str) -> dict[str, Any]:
        """배포 때 만든 세션(새 MFA 없음)의 임시 자격으로 `aws ssm start-session --document-name AWS-StartNonInteractiveCommand`를 한 번 부른다.
        시작용 정책 v03이 허용한 문서이고, 서버 태그(env=test·created-by=agent)가 맞을 때만 열린다. 임시 자격은 하위 프로세스 환경 변수로만 넘긴다."""
        import json as _json
        import shutil
        import subprocess
        aws_cli, plugin = shutil.which("aws"), shutil.which("session-manager-plugin")
        if not aws_cli or not plugin:
            return {"status": "no_plugin"}
        session = session_for(plan_id, may_prompt=False)
        creds = session.session.get_credentials().get_frozen_credentials()
        run_env = {**os.environ, "AWS_ACCESS_KEY_ID": creds.access_key, "AWS_SECRET_ACCESS_KEY": creds.secret_key, "AWS_SESSION_TOKEN": creds.token,
                   "AWS_DEFAULT_REGION": session.region, "AWS_PAGER": ""}
        run_env.pop("AWS_PROFILE", None)
        try:
            out = subprocess.run([aws_cli, "ssm", "start-session", "--target", server_id, "--document-name", "AWS-StartNonInteractiveCommand",
                                  "--parameters", _json.dumps({"command": [command]}), "--region", session.region],
                                 env=run_env, capture_output=True, text=True, timeout=90)
        except (subprocess.TimeoutExpired, OSError) as exc:
            return {"status": "ran", "stdout": "", "error": type(exc).__name__}
        return {"status": "ran", "stdout": out.stdout, "returncode": out.returncode}

    def live(plan_id: str) -> bool:                                 # 잠금 없이 읽는다 — 터미널 MFA를 기다리는 동안에도 상태 조회가 멈추지 않게
        current = sessions.get(plan_id)
        if current is None:
            return False
        try:
            current.require_valid(margin=START_SESSION_MARGIN)
        except aws.SessionExpired:
            return False
        return True

    screen_mfa = ScreenMfa(session_for, live)

    def cloud_for(plan_id: str) -> Any:
        try:
            session = session_for(plan_id, may_prompt=True)
        except Exception as exc:                                     # 세션 자체를 못 만들었다 — 이때만 실행 칸을 되돌린다
            raise SessionUnavailable(type(exc).__name__) from exc
        return make_cloud(session)                                   # 여기서 실패하면 세션(MFA)은 이미 썼다 — 칸은 쓴 것으로 남긴다

    try:
        store = DeployStateStore(state_dir / DEPLOY_STATE_FILE)
        store.load()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WebBackendConfigError(f"배포 기록({DEPLOY_STATE_FILE})을 읽지 못했다({type(exc).__name__}) — 무엇을 만들었는지 모른 채 시작하지 않는다") from None
    wait_sleep = dict(deploy_options or {}).get("sleep", time.sleep)  # 의도 기록 재조회도 배포와 같은 대기 함수로(실제 서버는 time.sleep, 시험은 가상 시계)
    deploy = DeployBackend(cloud_for, audit=audit, app_checker=app_checker,
                           intents_factory=lambda: FileIntentLog(intents_path), ledger=ledger, expected_role_arn=config.role_arn, supported_kinds=START_KINDS,
                           reader_for=lambda pid: make_cloud(session_for(pid, may_prompt=False)), store=store, auto_teardown_after=AUTO_TEARDOWN_AFTER,
                           connection_check=lambda: start_connection_check(config),
                           **{"recheck_unknown": lambda pid, cloud: (lambda r: (list(r.created), list(r.unknown)))(
                                  resume_deployment(pid, cloud=cloud, intents=FileIntentLog(intents_path), audit=audit, sleep=wait_sleep)),
                              **dict(deploy_options or {})})
    pending = FileIntentLog(intents_path).unresolved()
    if pending:                                                      # 지난 실행이 확정하지 못한 배포 — 그 계획의 세션으로 대조해 확정한다(새로 만들지 않는다)
        try:
            recovered = recover_deployments(FileIntentLog(intents_path), cloud=make_cloud(session_for(sorted(pending)[0], may_prompt=True)), audit=audit,
                                            sleep=wait_sleep)
            for pid, res in recovered.items():               # 확정한 결과를 실행 기록으로 옮긴다 — 되돌리기·자동 정리 대상이 된다(#221 리뷰)
                if res.created or res.unknown:
                    deploy.adopt_recovered(pid, list(res.created), [], unknown=list(res.unknown))
        except Exception as exc:                                     # 확정하지 못하면 기록이 남아 있으므로 blocked_reason이 새 배포를 막는다
            audit.append("held", resource_id="", code="deploy_recovery_failed", details={"error": type(exc).__name__})
    for pid in deploy.pending_teardowns():                           # 지우지 않은 배포가 있으면 **시작할 때** 그 계획의 세션을 만든다(MFA) — 못 만들면 시작하지 않는다
        try:                                                          # (사람 없이 기다리다 기한을 넘기지 않게. AWS 쪽에서는 서버가 만든 뒤 스스로 꺼진다, #223 리뷰)
            session_for(pid, may_prompt=True)
        except Exception as exc:
            raise WebBackendConfigError(f"지우지 않은 배포({pid})가 있어 그 계획의 MFA 세션이 필요한데 만들지 못했다({type(exc).__name__}) — "
                                        "서버를 다시 켜고 MFA 코드를 넣어 주세요(서버는 만든 뒤 스스로 꺼지도록 만들어져 있다)") from None
    armed = deploy.resume()                                          # 지우지 않은 배포의 자동 정리를 다시 건다(기한이 지났거나 지우다 멈췄으면 바로)
    backend = WebBackend("aws-start")
    audit.append("resumed", resource_id="", code="web_server_started",
                 details={"instance": backend.instance, "mode": "aws-start", "deploy_enabled": True,
                          "deploy_unresolved": len(FileIntentLog(intents_path).unresolved()), "starts_used": ledger.used(), "starts_limit": ledger.limit,
                          "auto_teardown_armed": len(armed)})
    backend.deploy = deploy
    backend.mfa = screen_mfa
    return backend
