"""서비스 브로커 신원으로 STS 클라이언트를 만든다(D-118 ②, IAM Roles Anywhere — 장기 키 없음).

서버에 둔 **인증서와 개인 키**로 AWS 자격 도우미(`aws_signing_helper credential-process`)를 불러 브로커 역할의 임시 자격을 받고,
그 자격만 쓰는 STS 클라이언트를 돌려준다. `org_aws.assume_org_role`·`check_connection`의 `sts` 인자가 이것이다.

- 자격은 메모리에만 둔다. 도우미의 `update`(디스크에 씀)와 `serve`(같은 서버의 모든 프로세스가 받아 감)는 쓰지 않는다.
- 주변 자격(환경 변수·기본 프로파일·인스턴스 자격)으로 넘어가지 않는다. 도우미가 실패하면 예외다.
- 만료 15분 전부터 botocore가 도우미를 다시 부르고, 그때부터는 새로 받지 못하면 요청을 보내지 않는다(인증서가 만료·폐기되면 여기서 멈춘다).
- 설정 파일·도우미·인증서·개인 키는 이 사용자와 관리자만 바꿀 수 있는 경로에 있어야 한다(위 폴더까지 본다, 심볼릭 링크는 받지 않는다).
- 돌려주기 전에 `GetCallerIdentity`로 설정한 브로커 역할이 맞는지 확인한다.

설정 파일은 저장소 밖 JSON(권한 600)이고 키는 `BrokerIdentity`의 필드와 같다. 메시지·`repr`에는 계정 번호·ARN·경로·도우미의 출력을 싣지 않는다.
Roles Anywhere를 쓸지는 시험(`docs/06_qa-release/서비스-신원-시험-절차서-20261219.md`) 뒤에 확정한다. 실제 호출은 작업별 승인 뒤에만 한다(DEC-006).
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config
from botocore.credentials import RefreshableCredentials
from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import Session as BotocoreSession

from .org_aws import REGION_PATTERN, REPO_ROOT

REFRESH_BEFORE_SECONDS = 900    # 만료까지 이만큼 남으면 새로 받는다. botocore 기본값은 10분 전까지 갱신 실패를 넘기므로 시도와 필수 기준을 같게 둔다
MIN_SESSION_SECONDS = 1800      # 도우미 하한(900초)이면 받자마자 갱신 대상이라 부를 때마다 새로 받는다
MAX_SESSION_SECONDS = 43200     # 도우미 상한(12시간). 실제 길이는 Roles Anywhere 프로필·역할 설정이 더 줄일 수 있다
HELPER_TIMEOUT_SECONDS = 20

_ROLE = re.compile(r"arn:aws:iam::(?P<account>[0-9]{12}):role/(?:[A-Za-z0-9+=,.@_-]+/)*(?P<name>[A-Za-z0-9+=,.@_-]{1,64})")
_ANYWHERE = r"arn:aws:rolesanywhere:(?P<region>[a-z0-9-]+):(?P<account>[0-9]{{12}}):{kind}/[A-Za-z0-9-]{{1,64}}"
_TRUST_ANCHOR = re.compile(_ANYWHERE.format(kind="trust-anchor"))
_PROFILE = re.compile(_ANYWHERE.format(kind="profile"))


class BrokerIdentityError(RuntimeError):
    """브로커 신원을 쓸 수 없다. 메시지에 계정 번호·ARN·경로·도우미의 출력을 싣지 않는다."""


@dataclass(frozen=True)
class BrokerIdentity:
    """브로커 신원 설정. 경로는 모두 절대 경로, 세 ARN은 같은 계정이고 신뢰 앵커·프로필은 `region`에 있어야 한다."""

    helper: str = field(repr=False)
    certificate: str = field(repr=False)
    private_key: str = field(repr=False)
    trust_anchor_arn: str = field(repr=False)
    profile_arn: str = field(repr=False)
    role_arn: str = field(repr=False)
    region: str
    session_seconds: int = 3600

    def __post_init__(self) -> None:
        for name in ("helper", "certificate", "private_key"):
            value = getattr(self, name)
            if not isinstance(value, str) or "\0" in value or not os.path.isabs(value):
                raise BrokerIdentityError(f"{name}은 절대 경로여야 한다")
        if not isinstance(self.region, str) or not REGION_PATTERN.fullmatch(self.region):
            raise BrokerIdentityError("리전 형식이 올바르지 않다")
        seconds = self.session_seconds
        if type(seconds) is not int or not MIN_SESSION_SECONDS <= seconds <= MAX_SESSION_SECONDS:
            raise BrokerIdentityError(f"세션 기간은 {MIN_SESSION_SECONDS}~{MAX_SESSION_SECONDS}초다")
        matches = {}
        for name, pattern in (("trust_anchor_arn", _TRUST_ANCHOR), ("profile_arn", _PROFILE), ("role_arn", _ROLE)):
            value = getattr(self, name)
            matches[name] = pattern.fullmatch(value) if isinstance(value, str) else None
            if matches[name] is None:
                raise BrokerIdentityError(f"{name} 형식이 올바르지 않다")
        if len({m["account"] for m in matches.values()}) != 1:
            raise BrokerIdentityError("신뢰 앵커·프로필·역할이 같은 브로커 계정에 있지 않다")
        if {matches["trust_anchor_arn"]["region"], matches["profile_arn"]["region"]} != {self.region}:
            raise BrokerIdentityError("신뢰 앵커·프로필이 설정한 리전에 있지 않다")


def load_broker_identity(path: str | Path) -> BrokerIdentity:
    """저장소 밖 설정 파일을 읽는다. 키가 모자라거나 모르는 키가 있으면 거부한다."""
    path = Path(path).expanduser().absolute()
    if path.resolve().is_relative_to(REPO_ROOT):
        raise BrokerIdentityError("브로커 설정 파일은 저장소 밖에 둔다(계정 번호가 들어간다)")
    _require_file(str(path), "브로커 설정 파일", private=True)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise BrokerIdentityError("브로커 설정 파일을 읽지 못했다") from None
    except (ValueError, RecursionError):
        raise BrokerIdentityError("브로커 설정 파일이 JSON이 아니다") from None
    names = {f.name for f in fields(BrokerIdentity)}
    if not isinstance(data, dict) or set(data) - names or names - set(data) - {"session_seconds"}:
        raise BrokerIdentityError("브로커 설정 파일의 키가 다르다")
    return BrokerIdentity(**data)


def _require_file(path: str, label: str, *, private: bool = False, executable: bool = False) -> None:
    """이 사용자나 관리자만 바꿀 수 있는 일반 파일인지 본다. `private`이면 다른 사용자가 읽을 수도 없어야 한다.
    위 폴더에 다른 사용자가 쓸 수 있으면 확인한 뒤 다른 파일로 갈아 끼울 수 있으므로, 맨 위 폴더부터 차례로 함께 본다(접근 제어 목록(ACL)은 보지 않는다)."""
    try:
        folders = [os.lstat(folder) for folder in reversed(Path(path).parents)]
        info = os.lstat(path)
    except OSError:
        raise BrokerIdentityError(f"{label}을(를) 찾지 못했다") from None
    if not all(stat.S_ISDIR(f.st_mode) for f in folders) or not stat.S_ISREG(info.st_mode):
        raise BrokerIdentityError(f"{label}이(가) 일반 파일이 아니거나 경로에 심볼릭 링크가 있다 — 링크 없는 실제 경로를 적는다")
    for folder in folders:                               # 스티키 폴더(/tmp 등)에서는 남의 항목을 지우거나 이름을 바꾸지 못한다
        if folder.st_uid not in (0, os.geteuid()) or folder.st_mode & 0o022 and not folder.st_mode & stat.S_ISVTX:
            raise BrokerIdentityError(f"{label}이(가) 놓인 폴더를 다른 사용자가 바꿀 수 있다")
    if info.st_uid not in (0, os.geteuid()) or info.st_mode & (0o077 if private else 0o022):
        raise BrokerIdentityError(f"{label}의 소유자나 권한이 너무 열려 있다")
    if executable and not os.access(path, os.X_OK):
        raise BrokerIdentityError(f"{label}을(를) 실행할 수 없다")


def fetch_broker_credentials(identity: BrokerIdentity, *, run: Callable[..., Any] = subprocess.run) -> dict[str, str]:
    """도우미를 한 번 불러 임시 자격을 받는다(botocore 갱신 함수가 받는 모양). 파일과 위 폴더의 권한은 부를 때마다 다시 본다."""
    _require_file(identity.helper, "자격 도우미", executable=True)
    _require_file(identity.certificate, "인증서")
    _require_file(identity.private_key, "개인 키", private=True)
    command = [identity.helper, "credential-process",
               "--certificate", identity.certificate, "--private-key", identity.private_key,
               "--trust-anchor-arn", identity.trust_anchor_arn, "--profile-arn", identity.profile_arn,
               "--role-arn", identity.role_arn, "--region", identity.region,
               "--session-duration", str(identity.session_seconds)]
    try:
        done = run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=HELPER_TIMEOUT_SECONDS, check=False,
                   env={"PATH": "/usr/bin:/bin"})        # 서비스의 환경 변수(다른 비밀값·프록시·AWS 설정)를 넘기지 않는다
    except subprocess.TimeoutExpired:
        raise BrokerIdentityError("자격 도우미가 제시간에 끝나지 않았다") from None
    except OSError as exc:
        raise BrokerIdentityError(f"자격 도우미를 실행하지 못했다({type(exc).__name__})") from None
    if done.returncode != 0:
        raise BrokerIdentityError(f"자격 도우미가 실패했다(종료 코드 {done.returncode})")
    try:
        data = json.loads(done.stdout)
        keys = [data[name] for name in ("AccessKeyId", "SecretAccessKey", "SessionToken")]
        expires = datetime.fromisoformat(data["Expiration"])
        valid = data["Version"] == 1 and all(isinstance(k, str) and k for k in keys) and expires.utcoffset() is not None
    except (ValueError, KeyError, TypeError, RecursionError):
        valid = False
    if not valid:
        raise BrokerIdentityError("자격 도우미의 응답이 알던 모양이 아니다")
    if (expires - datetime.now(timezone.utc)).total_seconds() <= REFRESH_BEFORE_SECONDS:
        raise BrokerIdentityError("받은 자격이 만료됐거나 유효 기간이 너무 짧다 — Roles Anywhere 프로필과 역할의 세션 기간을 확인한다")
    return {"access_key": keys[0], "secret_key": keys[1], "token": keys[2], "expiry_time": expires.isoformat()}


def broker_sts_client(identity: BrokerIdentity, *, fetch: Callable[[BrokerIdentity], dict[str, str]] = fetch_broker_credentials,
                      client_factory: Callable[..., Any] | None = None) -> Any:
    """브로커 역할의 STS 클라이언트. 호출자가 설정한 브로커 역할이 아니면 돌려주지 않는다."""
    refresh = lambda: fetch(identity)
    credentials = RefreshableCredentials.create_from_metadata(metadata=refresh(), refresh_using=refresh, method="broker-roles-anywhere",
                                                                 advisory_timeout=REFRESH_BEFORE_SECONDS, mandatory_timeout=REFRESH_BEFORE_SECONDS)
    sts = (client_factory or _sts_client)(credentials, identity.region)
    try:
        caller = str(sts.get_caller_identity().get("Arn", ""))
    except ClientError as exc:
        raise BrokerIdentityError(f"브로커 신원을 확인하지 못했다: {exc.response.get('Error', {}).get('Code', 'unknown')}") from None
    except BotoCoreError as exc:
        raise BrokerIdentityError(f"브로커 신원을 확인하지 못했다: {type(exc).__name__}") from None
    role = _ROLE.fullmatch(identity.role_arn)
    if not re.fullmatch(rf"arn:aws:sts::{role['account']}:assumed-role/{re.escape(role['name'])}/[A-Za-z0-9+=,.@_-]+", caller):
        raise BrokerIdentityError("받은 자격의 호출자가 설정한 브로커 역할이 아니다")
    return sts


def _sts_client(credentials: Any, region: str) -> Any:
    """주어진 자격만 쓰는 리전 STS 클라이언트. 주소를 못 박아 환경 변수·설정 파일의 엔드포인트가 끼어들지 못하게 한다."""
    core = BotocoreSession()
    core._credentials = credentials                       # botocore에 갱신형 자격을 넣는 공개 방법이 없다(set_credentials는 고정 키만 받는다)
    return boto3.Session(botocore_session=core, region_name=region).client(
        "sts", endpoint_url=f"https://sts.{region}.amazonaws.com",
        config=Config(connect_timeout=5, read_timeout=10, retries={"mode": "standard", "total_max_attempts": 3}))
