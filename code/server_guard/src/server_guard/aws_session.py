"""AWS 리전·세션 생성 — 실제 AWS(L2)를 호출하는 스크립트가 공통으로 쓴다.

- **리전은 설정이다**: 인자 > 환경 변수 `SERVER_GUARD_REGION` > 기본 `ap-northeast-2`. 스크립트 안에 리전 문자열을 박아 두지 않는다
  (2026-11-26(목) 무료 플랜의 리전 제한으로 시험 환경이 시드니 `ap-southeast-2`에 만들어졌다).
- **역할 맡기(AssumeRole) + MFA**: 시험용 IAM 사용자는 역할을 맡을 권한만 있고(키는 `~/.aws`의 프로파일에 저장) 역할의 신뢰 정책이 MFA를 요구한다.
  이 모듈이 MFA 코드를 받아 임시 자격(최대 1시간)으로 세션을 만든다.
- **키·MFA 코드는 이 모듈이 읽거나 저장하거나 출력하지 않는다.** 액세스 키는 프로파일(`SERVER_GUARD_AWS_PROFILE`)에서 boto3가 읽고, MFA 코드는
  실행할 때 사람이 입력한다(환경 변수·파일·인자로 받지 않는다). 임시 자격은 `AwsSession.session` 안에만 있고 `repr`에도 나오지 않는다.
- **실제 AWS 호출 승인**: 이 세션으로 실제 AWS를 호출하게 되므로 소유자의 명시 승인(DEC-006)이 있어야 한다. 승인 표시(`SERVER_GUARD_ALLOW_REAL_AWS=1` 또는
  `allow_real_calls=True`)가 없으면 세션을 만들기 전, MFA 코드를 묻기 전에 중단한다.
- **역할·MFA 필수, 계정 확인**: 역할 ARN과 MFA 시리얼이 없으면 기본 AWS 자격으로 실행하지 않고 중단한다. **승인한 시험 계정 번호(`SERVER_GUARD_ACCOUNT_ID`)를 역할 ARN과 별도로 받아**,
  **역할 이름(`sg-cleanup-test`)과 리전(`ap-southeast-2`)도 승인 범위로 고정**하고 벗어나면 세션을 만들기 전에 중단한다(DEC-006 ⑤).
  ① 역할 ARN의 계정이 그 번호와 같지 않으면 **MFA 코드를 묻기 전에** 중단하고(다른 계정의 유효한 역할을 잘못 복사한 경우) ② 역할을 맡은 뒤 돌려받은 계정도 그 번호와 같은지 확인한다. 번호는 메시지·기록에 쓰지 않는다.
"""
from __future__ import annotations

import getpass
import json
from pathlib import Path
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

import boto3
from botocore.exceptions import BotoCoreError, ClientError

DEFAULT_REGION = "ap-northeast-2"
ENV_REGION = "SERVER_GUARD_REGION"
ENV_PROFILE = "SERVER_GUARD_AWS_PROFILE"
ENV_ROLE_ARN = "SERVER_GUARD_ROLE_ARN"
ENV_MFA_SERIAL = "SERVER_GUARD_MFA_SERIAL"
ENV_ALLOW_REAL = "SERVER_GUARD_ALLOW_REAL_AWS"
ENV_ALLOW_A2A = "SERVER_GUARD_ALLOW_A2A"   # A2A 복원 시험(`a2a_aws`)의 **별도** 승인 표시 — DEC-006이 승인한 실행은 L2 다섯 종류뿐이라 `ENV_ALLOW_REAL`만으로는 A2A를 실행하지 않는다
ENV_A2A_PARENT = "SERVER_GUARD_A2A_PARENT"   # A2A 서비스(`--serve`)가 **확인·정책 검사를 마친 부모**에서만 시작됐다는 증표(`<부모 PID>:<일회용 토큰>`). 직접 실행에는 없다
ENV_ACCOUNT = "SERVER_GUARD_ACCOUNT_ID"   # 소유자가 승인한 시험 계정 번호(12자리) — 역할 ARN과 별도로 고정한다(저장소에 쓰지 않고 로컬 설정에만 둔다)
ENV_START_ROLE_ARN = "SERVER_GUARD_START_ROLE_ARN"   # **시작 시험**(`l2_start_check`)용 역할 ARN — 정리용 역할(`ENV_ROLE_ARN`)과 따로 둔다(권한 분리, S0 결정 9)
ENV_ALLOW_START = "SERVER_GUARD_ALLOW_START_AWS"   # 시작 시험의 **별도** 승인 표시. DEC-006이 승인한 역할은 정리용뿐이라 시작용 역할은 소유자가 DEC-006 보탬으로 승인한 **뒤에만** 1로 둔다(`ENV_ALLOW_REAL`로는 열리지 않는다)
ENV_START_BOUNDARY = "SERVER_GUARD_START_BOUNDARY_ARN"   # 시작용 정책이 접속용 역할 생성에 요구하는 권한 경계 정책 ARN
ENV_COMPARE_ROLE_ARN = "SERVER_GUARD_COMPARE_ROLE_ARN"   # **도구 비교 시험**(`l2_compare`, D-081)용 역할 ARN — 정리용·시작용과 따로 둔다(권한 분리)
ENV_ALLOW_COMPARE = "SERVER_GUARD_ALLOW_COMPARE_AWS"   # 비교 시험의 **별도** 승인 표시. 소유자가 비교 시험 범위를 결정 기록(D-081)으로 승인한 **뒤에만** 1로 둔다(다른 승인 표시로는 열리지 않는다)
APPROVED_COMPARE_ROLE_NAME = "sg-compare-test"   # 비교 시험용 역할 이름(승인 전에는 이 값이 있어도 `ENV_ALLOW_COMPARE` 없이는 쓰이지 않는다)
APPROVED_START_ROLE_NAME = "sg-start-test"     # 시작 시험용 역할 이름(소유자 승인 전에는 이 값이 있어도 `ENV_ALLOW_START` 없이는 쓰이지 않는다)
APPROVED_ROLE_NAME = "sg-cleanup-test"        # 소유자가 승인한 역할 이름(DEC-006 ⑤). 승인 범위를 넓히면 결정 기록을 먼저 고치고 이 값을 바꾼다
APPROVED_REGIONS = frozenset({"ap-southeast-2"})    # 승인한 리전(시드니, 이슈 #47)
MAX_SESSION_SECONDS = 3600            # 시험용 역할의 최대 세션(이슈 #47)
SESSION_NAME = "server-guard-l2"      # 감사 기록(CloudTrail)에 남는 역할 세션 이름
TESTER_USER_NAME = "sg-tester"         # 전용 시험 IAM 사용자 이름 — 신뢰 정책·CloudFormation 템플릿이 이 이름으로 고정이다(승인된 계약)

_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]")
_ROLE_ARN = re.compile(r"arn:aws:iam::[0-9]{12}:role/[\w+=,.@/-]{1,512}")
_MFA_SERIAL = re.compile(r"arn:aws:iam::[0-9]{12}:mfa/[\w+=,.@/-]{1,256}|[\w+=/:,.@-]{9,256}")   # 가상 MFA 기기 ARN 또는 하드웨어 일련번호
_TOKEN = re.compile(r"[0-9]{6}")
_ACCOUNT = re.compile(r"[0-9]{12}")


class SessionConfigError(ValueError):
    """설정이 틀렸다(리전 형식·ARN 형식·MFA 코드 형식·역할 맡기 실패). 메시지에 키·코드 값은 넣지 않는다."""


def require_profile(profile: str | None) -> str:
    """실제 AWS 호출에는 **전용 프로파일**이 필요하다 — 비어 있으면 AWS를 부르기 전에 중단한다. 프로파일을 안 주면 boto3가 기본 자격 체인(환경 변수 키·`default` 프로파일 등)으로
    넘어가 다른 사용자(예: 같은 계정의 관리자 자격)로 실행되고, 계정 번호 검사는 통과해 버린다(#130 자동 리뷰). 프로파일 이름 값은 메시지에 싣지 않는다."""
    if not profile:
        raise SessionConfigError(f"실제 AWS 호출에는 {ENV_PROFILE}(시험 사용자 `{TESTER_USER_NAME}` 전용 프로파일 이름)가 필요하다 — 기본 AWS 자격으로는 실행하지 않는다")
    return profile


def verify_tester_identity(arn: str, account: str) -> None:
    """호출자 ARN이 승인 계정의 `user/sg-tester` **하나뿐**이어야 한다 — 같은 계정의 다른 사용자(관리자 등)로 정책 시뮬레이터가 성공해 `sg-tester`에게 필요한 권한이 있는 것처럼 기록되는 것을 막는다."""
    if arn != f"arn:aws:iam::{account}:user/{TESTER_USER_NAME}":
        raise SessionConfigError(f"호출자가 승인한 시험 사용자({TESTER_USER_NAME})가 아니다 — 프로파일 설정을 확인한다")


class RealCallNotApproved(RuntimeError):
    """실제 AWS 호출 승인이 없다(DEC-006) — MFA 코드를 묻거나 AWS를 부르기 전에 중단했다."""


def mark_verified_parent(*, env: Any = None, pid: int | None = None, now: float | None = None) -> str:
    """A2A 부모 프로세스가 **실행별 y/N 확인과 정책 검사를 통과한 뒤** 자식(서비스)에게 물려줄 증표를 만든다(`<자기 PID>:<일회용 토큰>:<발급 시각(초)>`)."""
    env = os.environ if env is None else env
    value = f"{os.getpid() if pid is None else pid}:{secrets.token_hex(8)}:{int(time.time() if now is None else now)}"
    env[ENV_A2A_PARENT] = value
    return value


def require_verified_parent(*, env: Mapping[str, str] | None = None, ppid: int | None = None, now: float | None = None) -> None:
    """A2A 서비스(`--serve`)는 **증표를 만든 부모가 직접 띄운 경우에만** 시작한다. 증표가 없거나 형식이 틀리거나 직접 부모가 증표의 PID가 아니면(셸에서 직접 실행, 증표만 복사) 세션·AWS 호출보다 먼저 거부한다.
    증표는 **역할 세션의 최대 시간(`MAX_SESSION_SECONDS`) 안에서만** 유효하다 — 승인한 부모가 끝난 뒤 그 PID가 재사용돼도 오래된 증표로는 시작하지 못한다(정경님 리뷰 #50)."""
    env = os.environ if env is None else env
    ppid = os.getppid() if ppid is None else ppid
    now = time.time() if now is None else now
    m = re.fullmatch(r"([0-9]{1,10}):([0-9a-f]{16}):([0-9]{1,12})", env.get(ENV_A2A_PARENT, ""))
    if not m or int(m.group(1)) != ppid or not (-60 <= now - int(m.group(3)) <= MAX_SESSION_SECONDS):
        raise RealCallNotApproved("A2A 서비스(--serve)는 직접 실행하지 않는다 — 확인(y/N)과 정책 검사를 마친 a2a_aws 실행이 띄운 경우에만 시작한다(DEC-006)")


def require_a2a_approval(*, approve: bool | None = None, env: Mapping[str, str] | None = None) -> None:
    """A2A 복원 시험은 L2 승인(`SERVER_GUARD_ALLOW_REAL_AWS`)과 **별도** 승인(`SERVER_GUARD_ALLOW_A2A=1` 또는 `--approve-a2a`)이 있어야 실행한다(자동 리뷰 #50).
    없으면 MFA 코드를 묻거나 AWS를 부르기 전에 `RealCallNotApproved`로 중단한다."""
    env = os.environ if env is None else env
    if not (approve or env.get(ENV_ALLOW_A2A) == "1"):
        raise RealCallNotApproved(f"A2A 복원 시험은 L2와 별도의 소유자 승인(DEC-006)이 필요하다 — 승인 뒤 {ENV_ALLOW_A2A}=1(또는 --approve-a2a)로 실행한다")


class SessionExpired(RuntimeError):
    """임시 자격의 남은 시간이 부족하다 — 다시 MFA 인증으로 세션을 만들어야 한다."""


class ChangeNotConfirmed(RuntimeError):
    """실제 변경이 있는 시험을 단독으로 실행했는데 사용자가 확인하지 않았다 — 세션을 만들기(MFA 코드 입력) 전에 중단한다."""


def require_change_confirmation(message: str, *, ask: Callable[[str], str] | None = None) -> None:
    """실제 변경 시험을 **단독 실행**할 때 실행마다 y/N을 묻는다(DEC-006 ⑤). 실행기(`l2_run_all`)가 세션을 공유해 부를 때는 실행기가 이미 물었으므로 부르지 않는다.
    y/yes가 아니면 `ChangeNotConfirmed`를 낸다. 세션 생성·MFA 코드 입력보다 먼저 부른다."""
    answer = (ask or input)(f"{message} 계속할까요? (y/N): ")
    if answer.strip().lower() not in ("y", "yes"):
        raise ChangeNotConfirmed("실제 변경이 있는 시험이라 확인(y)이 필요하다 — 실행하지 않았다")


def resolve_region(explicit: str | None = None, env: Mapping[str, str] | None = None) -> str:
    """인자 > 환경 변수 > 기본값 순으로 리전을 정하고 형식을 검사한다(오타가 엉뚱한 리전을 부르지 않게)."""
    env = os.environ if env is None else env
    region = explicit or env.get(ENV_REGION) or DEFAULT_REGION
    if not _REGION.fullmatch(region):
        raise SessionConfigError(f"리전 형식이 올바르지 않다: {region!r}")
    return region


def result_suffix(region: str) -> str:
    """결과 파일 이름에 붙일 리전 꼬리표 — 기본(서울)이면 비어 있고, 다른 리전이면 `_<리전>`. 기존 서울 기록(`l2_run.md` 등)을 덮어쓰지 않게 한다
    (2026-11-26(목) 시드니 첫 통합 흐름이 서울 기록을 덮어써서 원본을 git에서 복원해야 했다)."""
    return "" if region == DEFAULT_REGION else f"_{region}"


def region_az(region: str, letter: str = "a") -> str:
    """가용 영역 이름(예: ap-southeast-2 → ap-southeast-2a). 리전에 그 영역이 있는지는 확인하지 않는다."""
    if not _REGION.fullmatch(region) or not re.fullmatch(r"[a-z]", letter):
        raise SessionConfigError("리전·가용 영역 형식이 올바르지 않다")
    return f"{region}{letter}"


@dataclass(frozen=True)
class SessionConfig:
    region: str
    profile: str | None = None            # ~/.aws의 프로파일 이름(키는 거기에만 있다)
    role_arn: str | None = None           # 있으면 이 역할을 맡는다(실제 AWS 호출)
    mfa_serial: str | None = None
    expected_account: str | None = None   # 승인한 시험 계정 번호 — 역할 ARN과 독립적으로 고정한 값(실제 호출 세션에서 필수)


def config_from_env(env: Mapping[str, str] | None = None, *, region: str | None = None) -> SessionConfig:
    env = os.environ if env is None else env
    role = env.get(ENV_ROLE_ARN) or None
    mfa = env.get(ENV_MFA_SERIAL) or None
    if role is not None and not _ROLE_ARN.fullmatch(role):
        raise SessionConfigError("역할 ARN 형식이 올바르지 않다")
    if mfa is not None and not _MFA_SERIAL.fullmatch(mfa):
        raise SessionConfigError("MFA 시리얼 형식이 올바르지 않다")
    account = env.get(ENV_ACCOUNT) or None
    if account is not None and not _ACCOUNT.fullmatch(account):
        raise SessionConfigError("승인 계정 번호 형식이 올바르지 않다(숫자 12자리)")
    return SessionConfig(region=resolve_region(region, env), profile=env.get(ENV_PROFILE) or None, role_arn=role, mfa_serial=mfa, expected_account=account)


@dataclass
class AwsSession:
    session: Any = field(repr=False)                  # boto3.Session — 임시 자격이 들어 있으므로 repr에 싣지 않는다
    region: str
    expires_at: datetime | None = None                # 임시 자격 만료 시각(역할 없이 만든 세션은 None)
    role_arn: str | None = None

    def __repr__(self) -> str:
        return f"AwsSession(region={self.region!r}, role={'yes' if self.role_arn else 'no'}, expires_at={self.expires_at})"

    def require_valid(self, *, margin: timedelta = timedelta(minutes=5), now: datetime | None = None) -> None:
        """임시 자격이 곧 만료되면(기본 5분 미만) 예외를 낸다 — 긴 시험을 시작하기 전에 부른다."""
        if self.expires_at is None:
            return
        now = now or datetime.now(timezone.utc)
        if self.expires_at - now < margin:
            raise SessionExpired(f"임시 자격이 곧 만료된다({self.expires_at}) — 다시 MFA 인증으로 세션을 만든다")


def _account_of(arn: str) -> str:
    """ARN의 계정 번호 칸(다섯째). 형식이 아니면 빈 문자열."""
    parts = arn.split(":")
    return parts[4] if len(parts) > 5 and parts[4].isascii() and parts[4].isdigit() else ""


def _prompt_token() -> str:
    return getpass.getpass("MFA 코드(6자리, 화면에 보이지 않음): ")


SESSION_TAG_KEY = "provision-id"                                         # 시작용 세션 태그의 키(승인한 계획 ID) — 정책 v03이 `자원의 같은 태그 == 세션 태그`일 때만 종료·삭제를 허용한다(#64 후속)
_SESSION_TAG_VALUE = re.compile(r"plan-[A-Za-z0-9_.-]{1,200}")


_PURPOSES = {                                                              # 세션 목적 → (승인 표시 환경 변수, 승인한 역할 이름)
    "cleanup": (ENV_ALLOW_REAL, APPROVED_ROLE_NAME),
    "start": (ENV_ALLOW_START, APPROVED_START_ROLE_NAME),
    "compare": (ENV_ALLOW_COMPARE, APPROVED_COMPARE_ROLE_NAME),
}


def validate_session_tags(session_tags: Mapping[str, str] | None, purpose: str) -> list[dict[str, str]]:
    """직접 전달한 세션 태그를 `AssumeRole`의 `Tags` 모양으로 바꾼다. **시작용 세션만**, 키는 `provision-id` 하나, 값은 계획 ID 모양일 때만 받는다(MFA 코드를 묻기 전에 걸러낸다)."""
    if not session_tags:
        return []
    if purpose != "start":
        raise SessionConfigError("세션 태그는 시작용 세션에서만 쓴다")
    if set(session_tags) != {SESSION_TAG_KEY}:
        raise SessionConfigError(f"세션 태그 키는 {SESSION_TAG_KEY} 하나만 허용한다")
    value = session_tags[SESSION_TAG_KEY]
    if not isinstance(value, str) or not _SESSION_TAG_VALUE.fullmatch(value):
        raise SessionConfigError("세션 태그 값이 계획 ID 모양이 아니다")
    return [{"Key": SESSION_TAG_KEY, "Value": value}]


ENV_APPROVED_TEAM_ACCOUNT_FILE = "SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE"   # 승인된 팀 시험 계정 번호 파일(저장소 밖, 설정 파일과 따로) — 기본 ~/.config/server-guard/approved_team_account_id


def require_approved_team_account(expected_account: str, env: Mapping[str, str]) -> None:
    """정리 세션의 계정이 **저장소 밖에 따로 둔 승인 팀 계정 번호**와 정확히 같아야 한다 — 설정(`SERVER_GUARD_ACCOUNT_ID`)과 역할 ARN이 서로 맞기만 하면
    통과하던 것을 막는다(개인 계정·승인되지 않은 다른 계정). 파일이 없거나 형식이 틀리거나 다르면 MFA 코드를 묻기 전에 멈춘다. 번호는 메시지에 싣지 않는다."""
    if read_approved_team_account(env) != expected_account:
        raise SessionConfigError("설정 계정이 승인된 팀 계정이 아니다 — 개인 계정·다른 계정에서는 정리 시험을 하지 않는다(D-084)")


def read_approved_team_account(env: Mapping[str, str]) -> str:
    """저장소 밖 승인 팀 계정 번호. 파일이 없거나 형식이 틀리면 예외 — 「읽지 못함」을 「다른 계정」으로 치지 않는다. 번호는 메시지에 싣지 않는다."""
    path = Path(env.get(ENV_APPROVED_TEAM_ACCOUNT_FILE) or os.environ.get(ENV_APPROVED_TEAM_ACCOUNT_FILE) or Path.home() / ".config/server-guard/approved_team_account_id")   # 호스트 설정이라 넘겨받은 env에 없으면 프로세스 환경에서도 찾는다
    try:
        approved = path.read_text(encoding="utf-8").strip()
    except OSError:
        raise SessionConfigError(f"승인된 팀 계정 번호 파일이 없다({ENV_APPROVED_TEAM_ACCOUNT_FILE} 또는 ~/.config/server-guard/approved_team_account_id) — 정리 시험은 승인된 팀 계정에서만 한다(D-084)") from None
    if not _ACCOUNT.fullmatch(approved):
        raise SessionConfigError("승인된 팀 계정 번호 파일의 형식이 올바르지 않다(숫자 12자리 한 줄)")
    return approved


def create_session(config: SessionConfig, *, token_provider: Callable[[], str] | None = None, sts: Any | None = None,
                   allow_real_calls: bool | None = None, env: Mapping[str, str] | None = None, purpose: str = "cleanup",
                   session_tags: Mapping[str, str] | None = None, web_power_plan: str | None = None) -> AwsSession:
    """실제 AWS 호출용 세션을 만든다. 순서: ① **승인 표시** 없으면 중단 ② **역할 ARN·MFA 시리얼이 모두 있어야 한다**(기본 프로파일 자격으로는 만들지 않는다 —
    잘못된 계정의 자원을 건드리는 것을 막는다) ③ MFA로 역할을 맡고, 돌려받은 **계정이 역할 ARN의 계정과 같은지 확인**한 뒤 임시 자격 세션을 돌려준다.
    `web_power_plan`은 정리 역할의 웹 전용 설정이다. 빈 값은 중지·시작을 닫고 지정한 계획은 세션 정책과 태그로 제한한다.
    `sts`는 시험용(가짜 클라이언트)이다. `session_tags`(시작용만): 역할을 맡을 때 세션 태그를 붙인다 — 신뢰 정책 v02가 `sts:TagSession`을 허용해야 한다(없으면 맡기 단계에서 거부된다)."""
    env = os.environ if env is None else env
    if purpose not in _PURPOSES:
        raise SessionConfigError("세션 목적이 올바르지 않다")
    tags = validate_session_tags(session_tags, purpose)
    if web_power_plan is not None:
        if purpose != "cleanup" or not isinstance(web_power_plan, str):
            raise SessionConfigError("웹 운영 계획은 정리용 역할에서만 지정한다")
        if web_power_plan:
            if not re.fullmatch(r"plan-[A-Za-z0-9_.-]{1,95}", web_power_plan):
                raise SessionConfigError("웹 운영 계획 ID가 올바르지 않다")
            tags = [{"Key": SESSION_TAG_KEY, "Value": web_power_plan}]
    approval_env, role_name = _PURPOSES[purpose]                            # 시작·비교 시험은 **자기 승인 표시·자기 역할**만 쓴다(서로 열어 주지 않는다)
    approved = allow_real_calls if allow_real_calls is not None else env.get(approval_env) == "1"
    if not approved:
        raise RealCallNotApproved(f"이 세션은 실제 AWS 호출로 이어진다 — 소유자의 명시 승인(DEC-006{' 보탬' if purpose != 'cleanup' else ''}) 뒤 {approval_env}=1(또는 --approve)로 실행한다")
    if not config.role_arn or not config.mfa_serial:
        role_var = ENV_COMPARE_ROLE_ARN if purpose == "compare" else ENV_ROLE_ARN        # 비교 시험은 자기 역할 변수를 알려 준다(정리용 변수 이름으로 헷갈리지 않게)
        raise SessionConfigError(f"실제 AWS 호출 세션에는 {role_var}·{ENV_MFA_SERIAL} 설정(시험 계정의 MFA 역할)이 필요하다 — 기본 AWS 자격으로는 실행하지 않는다")
    if not _ROLE_ARN.fullmatch(config.role_arn) or not _MFA_SERIAL.fullmatch(config.mfa_serial):
        raise SessionConfigError("역할 ARN 또는 MFA 시리얼 형식이 올바르지 않다")
    if not config.expected_account:
        raise SessionConfigError(f"실제 AWS 호출 세션에는 {ENV_ACCOUNT}(승인한 시험 계정 번호 12자리)가 필요하다 — 역할 ARN과 별도로 고정해, 다른 계정의 역할을 잘못 복사한 경우를 막는다")
    if not _ACCOUNT.fullmatch(config.expected_account):
        raise SessionConfigError("승인 계정 번호 형식이 올바르지 않다(숫자 12자리)")
    require_profile(config.profile)                                          # 전용 프로파일이 없으면 기본 자격 체인으로 넘어간다 — MFA 코드를 묻기 전에 멈춘다
    if _account_of(config.role_arn) != config.expected_account:             # MFA 코드를 묻기 전에, 맡기 전에 멈춘다(번호는 메시지에 싣지 않는다)
        raise SessionConfigError("역할 ARN의 계정이 승인한 시험 계정과 다르다 — 역할 ARN 설정을 확인한다")
    if config.role_arn.rsplit("/", 1)[-1] != role_name:                      # 승인 범위(DEC-006 ⑤): 같은 계정이라도 승인하지 않은 역할로는 시작하지 않는다(정리용 역할로 시작 시험을, 시작용 역할로 정리 시험을 하지 못한다)
        raise SessionConfigError(f"승인한 역할({role_name})이 아니다 — 역할 ARN 설정을 확인한다")
    if config.region not in APPROVED_REGIONS:                                # 승인 범위: 시드니 리전뿐(다른 리전의 자원은 승인 대상이 아니다)
        raise SessionConfigError(f"승인한 리전({', '.join(sorted(APPROVED_REGIONS))})이 아니다 — SERVER_GUARD_REGION 설정을 확인한다")
    if purpose == "cleanup":                                                 # 정리 세션은 **승인된 팀 계정**에서만(D-084: 개인 계정에도 같은 이름 역할이 있다, #201 자동 리뷰 4차)
        require_approved_team_account(config.expected_account, env)

    token = (token_provider or _prompt_token)()
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise SessionConfigError("MFA 코드는 숫자 6자리여야 한다")           # 입력값은 메시지에 싣지 않는다

    base = boto3.Session(profile_name=config.profile, region_name=config.region)
    client = sts if sts is not None else base.client("sts")
    try:
        extra: dict[str, Any] = {"Tags": tags} if tags else {}
        if web_power_plan is not None:
            extra["Policy"] = _web_power_policy(web_power_plan)
        resp = client.assume_role(RoleArn=config.role_arn, RoleSessionName=SESSION_NAME, DurationSeconds=MAX_SESSION_SECONDS,
                                  SerialNumber=config.mfa_serial, TokenCode=token, **extra)
    except ClientError as exc:
        raise SessionConfigError(f"역할 맡기 실패: {exc.response.get('Error', {}).get('Code', 'unknown')}") from None
    except BotoCoreError as exc:
        raise SessionConfigError(f"역할 맡기 실패: {type(exc).__name__}") from None
    creds = resp["Credentials"]
    assumed_account = _account_of(resp.get("AssumedRoleUser", {}).get("Arn", ""))
    if not assumed_account or assumed_account != config.expected_account:   # 실제로 맡은 역할의 계정이 승인한 계정과 다르면 임시 자격을 쓰지 않고 중단한다
        raise SessionConfigError("역할 맡기 결과의 계정이 승인한 시험 계정과 다르다 — 설정을 확인한다")
    session = boto3.Session(aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                            aws_session_token=creds["SessionToken"], region_name=config.region)
    return AwsSession(session, config.region, creds.get("Expiration"), config.role_arn)


def start_config_from_env(env: Mapping[str, str] | None = None, *, region: str | None = None) -> SessionConfig:
    """시작 시험용 설정: 역할 ARN만 `SERVER_GUARD_START_ROLE_ARN`에서 읽고 나머지(MFA·계정·프로파일·리전)는 정리용과 같다. 정리용 역할 ARN은 읽지 않는다."""
    env = os.environ if env is None else env
    base = config_from_env(env, region=region)
    role = env.get(ENV_START_ROLE_ARN) or None
    if role is not None and not _ROLE_ARN.fullmatch(role):
        raise SessionConfigError("시작용 역할 ARN 형식이 올바르지 않다")
    return SessionConfig(region=base.region, profile=base.profile, role_arn=role, mfa_serial=base.mfa_serial, expected_account=base.expected_account)


def start_session_from_env(*, plan_id: str, region: str | None = None, token_provider: Callable[[], str] | None = None, sts: Any | None = None,
                           env: Mapping[str, str] | None = None) -> AwsSession:
    """시작 시험(`l2_start_check`)의 진입점: **시작용 역할**과 **시작 시험의 별도 승인 표시**(`SERVER_GUARD_ALLOW_START_AWS`)로 세션을 만든다.
    **`plan_id`(승인한 계획 ID)가 필수다** — 시작용 정책 v03은 세션 태그(`provision-id`)가 없으면 보안 그룹 규칙 변경·종료·삭제를 거부하므로, 태그 없는 세션은 보안 그룹만 만들고 실패해 잔여물을 남긴다(자동 리뷰 #78)."""
    return create_session(start_config_from_env(env, region=region), token_provider=token_provider, sts=sts, env=env, purpose="start",
                          session_tags={SESSION_TAG_KEY: plan_id})


def compare_config_from_env(env: Mapping[str, str] | None = None, *, region: str | None = None) -> SessionConfig:
    """비교 시험용 설정: 역할 ARN만 `SERVER_GUARD_COMPARE_ROLE_ARN`에서 읽고 나머지(MFA·계정·프로파일·리전)는 정리용과 같다. 정리용·시작용 역할 ARN은 읽지 않는다."""
    env = os.environ if env is None else env
    base = config_from_env(env, region=region)
    role = env.get(ENV_COMPARE_ROLE_ARN) or None
    if role is not None and not _ROLE_ARN.fullmatch(role):
        raise SessionConfigError("비교용 역할 ARN 형식이 올바르지 않다")
    return SessionConfig(region=base.region, profile=base.profile, role_arn=role, mfa_serial=base.mfa_serial, expected_account=base.expected_account)


def compare_session_from_env(*, region: str | None = None, token_provider: Callable[[], str] | None = None, sts: Any | None = None,
                             env: Mapping[str, str] | None = None) -> AwsSession:
    """도구 비교 시험(`l2_compare`)의 진입점: **비교용 역할**과 **비교 시험의 별도 승인 표시**(`SERVER_GUARD_ALLOW_COMPARE_AWS`)로 세션을 만든다. 세션 태그는 쓰지 않는다."""
    return create_session(compare_config_from_env(env, region=region), token_provider=token_provider, sts=sts, env=env, purpose="compare")


def session_from_env(*, region: str | None = None, token_provider: Callable[[], str] | None = None, sts: Any | None = None) -> AwsSession:
    """L2 스크립트의 한 줄 진입점: 환경 변수 설정으로 세션을 만든다(`SERVER_GUARD_*`는 모듈 머리글 참고)."""
    return create_session(config_from_env(region=region), token_provider=token_provider, sts=sts)


def _web_power_policy(plan_id: str) -> str:
    """STS 세션 정책으로 기존 역할의 중지·시작 권한을 한 계획으로 제한한다."""
    actions = ["ec2:StopInstances", "ec2:StartInstances"]
    statements = [{"Effect": "Allow", "NotAction": actions, "Resource": "*"}]
    if plan_id:
        statements.append({
            "Effect": "Allow", "Action": actions, "Resource": "arn:aws:ec2:*:*:instance/*",
            "Condition": {"StringEquals": {
                "aws:ResourceTag/env": "test",
                "aws:PrincipalTag/provision-id": plan_id,
                "aws:ResourceTag/provision-id": "${aws:PrincipalTag/provision-id}",
            }},
        })
    return json.dumps({"Version": "2012-10-17", "Statement": statements}, separators=(",", ":"))
