"""기관 AWS 계정 연결의 자격 층(WBS 1.1.2, D-137 — 기관 모드 먼저).

기관(기관 모드) 또는 사용자 본인(개인·소규모 팀 모드)이 자기 AWS 계정에 기관 설정 템플릿 v07
(`docs/02_technical-design/기관-설정-템플릿-초안-20261219.md`)로 역할 셋을 만들면, 서비스는 그 역할을 **AssumeRole + External ID**로 맡아
일한다. 액세스 키는 받지도 저장하지도 않는다(D-117 ①, D-137 ③).

이 모듈이 맡는 것:
- `OrgCloudAccount`: 한 기관의 연결 기록. 템플릿이 만드는 모양만 받는다 — 같은 계정의 `<접두어>read|delete|tag` 역할 셋(경로 없음),
  접두어·External ID는 템플릿 매개변수의 `AllowedPattern`과 같은 규칙, 템플릿 버전은 아는 값만.
- `assume_org_role`: 연결 기록의 한 역할을 맡아 임시 자격 세션(`AwsSession`)을 만든다. 읽기 역할은 세션 태그 없이, 삭제·태그 역할은
  `provision-id`(계획 ID)와 `<접두어>owner`(서비스가 발급한 불투명 ID) **둘 다**를 붙여 맡는다 — 템플릿 신뢰 정책이 이 두 키만 받고,
  삭제 정책이 둘 중 하나라도 없으면 거부한다(D-117 ①·④). 어긋난 입력은 STS를 부르기 **전에** 막는다.
- `check_connection`: **읽기 역할만** 맡아 세 역할을 조회하고 템플릿 v07 모양과 대조한다(역할 존재·ARN, `<접두어>template-version` 태그,
  신뢰 정책이 브로커 하나·External ID 조건·세션 태그 두 키로만 열려 있고 브로커의 소스 신원을 받는지). 결과는 화면에 보여 줄 수 있는 `ConnectionCheck`이고
  어긋남이 하나라도 있으면 `ok`가 거짓이다. 권한 정책은 인라인 정책이 템플릿의 그 하나뿐이고 본문이 같은지, 관리형 정책이 붙지 않았는지까지 본다
  (v02에서 읽기 역할에 세 역할의 정책 조회 권한을, v03에서 세 역할에 `sts:SetSourceIdentity` 허용을 더했다).
  v04부터 있는 선택 항목(배포 역할·서버용 역할·인스턴스 프로파일)은 있으면 같은 방식으로 대조하고, 둘 다 없으면 꺼진 것으로 본다
  (`ConnectionCheck.deploy_enabled`). 배포 역할은 이 버전에서 잠겨 있다 — 신뢰 정책이 모든 주체를 거부한다(후속이 연다).
- `CloudAccountStore`: 연결 기록 저장의 약속. **한 기관의 요청은 그 기관에 연결된 계정으로만 풀리고**(`resolve`), **한 AWS 계정은 한
  기관에만 연결된다**(`put`). 공용 DB의 표·DDL은 `Moreumi` 님 담당(D-131 ①)이라 여기서는 메모리 구현만 두고, DB 쪽 구현이 같은 약속을 따른다.

이 모듈이 하지 않는 것(후속):
- **STS 클라이언트를 스스로 만들지 않는다.** 서비스 브로커 신원(D-118 ②, Roles Anywhere 우선 시험 ⬜)이 정해지기 전이라, 호출하는 쪽이
  브로커 자격으로 만든 STS 클라이언트를 넘겨야 한다. 주변 자격(기본 프로파일·환경 변수)으로 넘어가는 경로는 일부러 두지 않았다.
- 실제 AWS 호출(DEC-006 — 작업별 승인), 웹 API 연결(`api.py`의 로그인 서버 거부 `check_startup` 풀기는 사용자→기관 소속 정보가 생긴 뒤),
  허용 리전 제한(템플릿 문서 「리전·계정」 ⬜), 세션 이름 규칙(소유 대조 게이트 설계의 미결 항목).

메시지·`repr`에는 계정 번호와 External ID를 싣지 않는다(기존 `aws_session`과 같은 규칙). External ID는 AWS 문서상 비밀값은 아니지만
연결마다 추측할 수 없게 발급하는 값(D-118 ④, D-137 ⑥)이라 화면·기록에 흘리지 않는다.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import unquote

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import SESSION_TAG_KEY, AwsSession

PURPOSES = ("read", "delete", "tag")                    # 템플릿의 역할 셋 — 이름은 `<접두어><목적>`
TAGGED_PURPOSES = frozenset({"delete", "tag"})   # 세션 태그(계획·owner)를 붙여 맡는 역할(신뢰 정책에 `sts:TagSession`이 있는 쪽)
REPO_ROOT = Path(__file__).resolve().parents[4]          # code/server_guard/src/server_guard/이 파일 → 저장소 루트
ORG_TEMPLATE_FILES = {                                   # 이 코드가 아는 템플릿 버전 → 그 버전의 템플릿 원본(연결 점검이 권한 정책 본문을 여기서 만들어 대조한다)
    "org-setup-v07": REPO_ROOT / "docs/02_technical-design/policies/CFN템플릿-기관설정-v07.json",
}                                                        # v01(정책 조회 권한 없음)·v02(소스 신원 허용이 없어 인증서로 얻은 브로커 세션이 맡지 못한다)·v03(배포 부분을 점검할 권한 없음)·v04(보안 그룹의 사용처를 볼 권한 없음 — 삭제 게이트가 늘 보류한다)·v05(CloudTrail 기록과 휴지통 규칙을 볼 권한 없음 — 볼륨 삭제 게이트가 늘 보류한다)·v06(삭제 역할이 백업 스냅샷을 지울 수 있고, 백업 잠금을 볼 권한이 없다)은 받지 않는다
TEMPLATE_VERSIONS = frozenset(ORG_TEMPLATE_FILES)       # 템플릿 출력 `TemplateVersion` — 새 버전은 정책 대조를 갖춘 뒤 더한다
_ROLE_RESOURCES = {"read": "ReadRole", "delete": "DeleteRole", "tag": "TagRole", "deploy": "DeployRole", "server": "ServerRole"}   # 템플릿 안의 역할 자원 이름
_DEPLOY_ROLES = ("deploy", "server")                    # 선택 항목(EnableDeploy) — 켰을 때만 있다. `server`는 브로커가 아니라 EC2가 맡는다
MIN_SESSION_SECONDS = 900                               # STS 하한
MAX_SESSION_SECONDS = 3600                              # 템플릿 `MaxSessionDuration`, 역할 연쇄 상한(D-118 ②)

# `AssumeRole` 실패 가운데 기관의 계정이 이유일 수 있는 것(역할이 없음·신뢰 정책·External ID, 그 리전의 STS를 끔). 나머지는 서비스 쪽 실패로 본다.
# 접근 거부에는 브로커 역할의 권한이 모자란 경우도 섞이지만 AWS 응답으로는 가를 수 없다.
_REFUSED_BY_ORG = frozenset({"AccessDenied", "AccessDeniedException", "RegionDisabled", "RegionDisabledException"})   # AWS 문서와 SDK의 표기가 달라 둘 다 받는다

_ACCOUNT = re.compile(r"[0-9]{12}")
PLAN_ID_PATTERN = re.compile(r"plan-[A-Za-z0-9_.-]{1,200}")        # 계획 ID(`provision-id` 세션 태그 값) — `aws_session`의 시작용 세션 태그와 같은 규칙(시험이 둘을 대조한다)
REGION_PATTERN = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]")          # 리전 형식 — `aws_session`과 같은 규칙(시험이 대조한다). 허용 리전 제한은 아직 정하지 않았다 ⬜
_TAG_PREFIX = re.compile(r"[a-z][a-z0-9-]{1,4}-")                     # 템플릿 매개변수 TagPrefix의 AllowedPattern(3~6자, 끝은 `-`)
_EXTERNAL_ID = re.compile(r"[A-Za-z0-9+=,.@:/_-]{16,128}")           # 템플릿 매개변수 ExternalId의 AllowedPattern
_OPAQUE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}")        # 서비스가 발급하는 불투명 ID(기관·사람). 형식은 발급하는 쪽(D-122 3.1)이 정하기 전의 잠정 규칙 🟡 —
                                                                     # `@`(이메일)·공백을 막고, 감사 원장 예약 값(`service`·`all`·`system` 등, 7자 이하)과 겹치지 않게 8자 이상
_SESSION_NAME = re.compile(r"[A-Za-z0-9+=,._-]{2,64}")               # AWS RoleSessionName 문자 집합에서 `@`를 뺐다 — 세션 이름은 CloudTrail에 남으므로 이메일을 넣지 못하게
_ROLE_ARN = re.compile(r"arn:aws:iam::(?P<account>[0-9]{12}):role/(?P<name>[A-Za-z0-9+=,.@_-]{1,64})")   # 템플릿은 경로 없이 역할을 만든다
_ASSUMED_ARN = re.compile(r"arn:aws:sts::(?P<account>[0-9]{12}):assumed-role/(?P<name>[A-Za-z0-9+=,.@_-]{1,64})/[A-Za-z0-9+=,.@_-]{2,64}")
_BROKER_ARN = re.compile(r"arn:aws:iam::[0-9]{12}:(?:role|user)/(?:[A-Za-z0-9+=,.@_-]+/)*[A-Za-z0-9+=,.@_-]{1,64}")   # 브로커 신원 — 계정 루트·`*`는 받지 않는다


class OrgAwsError(ValueError):
    """연결 기록·역할 맡기 요청이 약속과 어긋난다. 메시지에 계정 번호·External ID를 싣지 않는다."""


class ServiceIdentityError(OrgAwsError):
    """역할 맡기가 기관의 설정이 아닌 이유로 실패했다(서비스 자격 만료·네트워크·AWS 장애). 점검 결과로 내지 않는다."""


class CloudAccountConflict(OrgAwsError):
    """한 AWS 계정을 두 기관에 연결하려 했다(D-117 ④ 「한 계정에는 서비스 인스턴스 하나만」)."""


def new_external_id() -> str:
    """AWS 계정 연결마다 새 External ID를 발급한다(D-137 ⑥) — 서비스가 추측할 수 없는 값(D-118 ④). 43자 URL 안전 문자라 템플릿 AllowedPattern 안이다."""
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class OrgCloudAccount:
    """한 기관의 AWS 계정 연결 기록(템플릿 출력 + 서비스가 발급한 값). 만들 때 모양을 모두 검사하고, 틀리면 만들어지지 않는다."""

    org_ref: str                                        # 서비스가 발급한 불투명 기관 ID
    account_id: str = field(repr=False)                 # AWS 계정 번호 12자리 — repr에 싣지 않는다
    tag_prefix: str
    external_id: str = field(repr=False)
    read_role_arn: str = field(repr=False)
    delete_role_arn: str = field(repr=False)
    tag_role_arn: str = field(repr=False)
    template_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.org_ref, str) or not _OPAQUE_ID.fullmatch(self.org_ref):
            raise OrgAwsError("기관 ID가 서비스 발급 ID 모양이 아니다")
        if not isinstance(self.account_id, str) or not _ACCOUNT.fullmatch(self.account_id):
            raise OrgAwsError("계정 번호 형식이 올바르지 않다(숫자 12자리)")
        if not isinstance(self.tag_prefix, str) or not _TAG_PREFIX.fullmatch(self.tag_prefix):
            raise OrgAwsError("태그 접두어가 템플릿 규칙(소문자로 시작, 3~6자, 끝은 '-')에 맞지 않다")
        if not isinstance(self.external_id, str) or not _EXTERNAL_ID.fullmatch(self.external_id):
            raise OrgAwsError("External ID가 템플릿 규칙(16~128자, 허용 문자)에 맞지 않다")
        if self.template_version not in TEMPLATE_VERSIONS:
            raise OrgAwsError("알지 못하는 템플릿 버전이다 — 아는 버전의 템플릿으로 다시 연결한다")
        for purpose in PURPOSES:
            m = _ROLE_ARN.fullmatch(getattr(self, f"{purpose}_role_arn") or "")
            if not m:
                raise OrgAwsError(f"{purpose} 역할 ARN 형식이 올바르지 않다(경로 없는 IAM 역할 ARN)")
            if m["account"] != self.account_id:
                raise OrgAwsError(f"{purpose} 역할이 연결한 계정의 역할이 아니다")
            if m["name"] != f"{self.tag_prefix}{purpose}":
                raise OrgAwsError(f"{purpose} 역할 이름이 템플릿이 만드는 이름(접두어+{purpose})이 아니다")

    def role_arn(self, purpose: str) -> str:
        if purpose not in PURPOSES:
            raise OrgAwsError("역할 목적은 read·delete·tag 중 하나다")
        return getattr(self, f"{purpose}_role_arn")

    @property
    def owner_tag_key(self) -> str:
        return f"{self.tag_prefix}owner"


def _session_tags(account: OrgCloudAccount, purpose: str, plan_id: str | None, owner_ref: str | None) -> list[dict[str, str]]:
    """목적에 맞는 세션 태그. 읽기는 없음, 삭제·태그는 계획·owner 둘 다(하나라도 없거나 모양이 틀리면 거부)."""
    if purpose not in TAGGED_PURPOSES:
        if plan_id is not None or owner_ref is not None:
            raise OrgAwsError("읽기 역할에는 세션 태그를 붙이지 않는다(템플릿 신뢰 정책이 받지 않는다)")
        return []
    if plan_id is None or owner_ref is None:
        raise OrgAwsError("삭제·태그 역할은 계획 ID와 owner ID를 둘 다 세션 태그로 붙여야 한다")
    if not isinstance(plan_id, str) or not PLAN_ID_PATTERN.fullmatch(plan_id):
        raise OrgAwsError("계획 ID 모양이 아니다")
    if not isinstance(owner_ref, str) or not _OPAQUE_ID.fullmatch(owner_ref):
        raise OrgAwsError("owner 값이 서비스 발급 ID 모양이 아니다(이름·이메일은 쓰지 않는다)")
    return [{"Key": SESSION_TAG_KEY, "Value": plan_id}, {"Key": account.owner_tag_key, "Value": owner_ref}]


def _check_call_inputs(*, sts: Any, session_name: Any, region: Any, duration_seconds: Any) -> None:
    """역할 맡기 호출 인자 검사 — 어긋나면 STS를 부르기 전에 `OrgAwsError`."""
    if not isinstance(session_name, str) or not _SESSION_NAME.fullmatch(session_name):
        raise OrgAwsError("세션 이름은 2~64자 영문·숫자·+=,._-만 쓴다(이메일·이름을 넣지 않는다)")
    if not isinstance(region, str) or not REGION_PATTERN.fullmatch(region):
        raise OrgAwsError("리전 형식이 올바르지 않다")
    if not isinstance(duration_seconds, int) or not MIN_SESSION_SECONDS <= duration_seconds <= MAX_SESSION_SECONDS:
        raise OrgAwsError("세션 기간은 900~3600초다(역할 연쇄 상한 1시간)")
    if sts is None:
        raise OrgAwsError("브로커 STS 클라이언트가 없다 — 주변 자격으로 역할을 맡지 않는다")


def assume_org_role(account: OrgCloudAccount, purpose: str, *, sts: Any, session_name: str, region: str,
                    plan_id: str | None = None, owner_ref: str | None = None,
                    duration_seconds: int = MAX_SESSION_SECONDS) -> AwsSession:
    """연결 기록의 `purpose` 역할을 External ID로 맡아 임시 자격 세션을 돌려준다.

    순서: ① 입력 검사(목적·세션 태그·세션 이름·리전·기간 — 어긋나면 STS를 부르지 않는다) ② 주입받은 `sts`로 `AssumeRole`
    ③ 돌려받은 신원이 **연결한 계정의 그 역할**인지 확인(아니면 임시 자격을 버린다). `sts`는 브로커 자격으로 만든 클라이언트여야 한다."""
    if purpose not in PURPOSES:
        raise OrgAwsError("역할 목적은 read·delete·tag 중 하나다")
    tags = _session_tags(account, purpose, plan_id, owner_ref)
    return assume_named_role(account, purpose, tags, sts=sts, session_name=session_name, region=region, duration_seconds=duration_seconds)


def assume_named_role(account: OrgCloudAccount, purpose: str, tags: list[dict[str, str]], *, sts: Any, session_name: str, region: str,
                      duration_seconds: int) -> AwsSession:
    """`<접두어><purpose>` 역할을 맡는 마지막 단계(위의 ②·③). 목적과 세션 태그는 부르는 쪽이 먼저 검사한다(`assume_org_role`, `org_backup.assume_backup_role`)."""
    _check_call_inputs(sts=sts, session_name=session_name, region=region, duration_seconds=duration_seconds)
    role_arn = f"arn:aws:iam::{account.account_id}:role/{account.tag_prefix}{purpose}"
    extra: dict[str, Any] = {"Tags": tags} if tags else {}
    try:
        resp = sts.assume_role(RoleArn=role_arn, RoleSessionName=session_name, DurationSeconds=duration_seconds,
                               ExternalId=account.external_id, **extra)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "unknown")
        raise (OrgAwsError if code in _REFUSED_BY_ORG else ServiceIdentityError)(f"기관 역할 맡기 실패: {code}") from None
    except BotoCoreError as exc:
        raise ServiceIdentityError(f"기관 역할 맡기 실패: {type(exc).__name__}") from None

    m = _ASSUMED_ARN.fullmatch(str(resp.get("AssumedRoleUser", {}).get("Arn", "")))
    if not m or m["account"] != account.account_id or m["name"] != f"{account.tag_prefix}{purpose}":
        raise OrgAwsError("맡은 결과가 연결한 계정의 요청한 역할이 아니다 — 임시 자격을 쓰지 않는다")
    creds = resp.get("Credentials") or {}
    if not all(isinstance(creds.get(k), str) and creds.get(k) for k in ("AccessKeyId", "SecretAccessKey", "SessionToken")):
        raise OrgAwsError("역할 맡기 응답에 임시 자격이 없다")
    expires_at = creds.get("Expiration")
    if not isinstance(expires_at, datetime) or expires_at.utcoffset() is None or expires_at <= datetime.now(timezone.utc):
        raise OrgAwsError("임시 자격의 만료 시각을 확인할 수 없거나 이미 만료됐다")
    session = boto3.Session(aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                            aws_session_token=creds["SessionToken"], region_name=region)
    return AwsSession(session, region, expires_at, role_arn)


# ---- 연결 점검(읽기 역할로 템플릿 모양 대조) ----

CHECK_CODES = frozenset({
    "assume_failed",               # 읽기 역할을 맡지 못했다(신뢰 정책·External ID·브로커 신원 문제) — 나머지 점검은 하지 않는다
    "role_missing",                # 그 역할이 계정에 없다
    "read_denied",                 # 읽기 역할로 역할·정책을 조회할 수 없다(템플릿의 `iam:GetRole`·정책 조회 허용이 빠졌다)
    "iam_error",                   # 그 밖의 조회 오류(오류 코드만 남긴다)
    "role_shape_unexpected",       # 조회 응답이 알던 모양이 아니다
    "role_arn_mismatch",           # 조회한 ARN이 연결 기록과 다르다(경로가 붙었거나 다른 역할)
    "version_tag_missing",         # `<접두어>template-version` 태그가 없다
    "version_mismatch",            # 그 태그 값이 연결 기록의 템플릿 버전과 다르다
    "trust_unreadable",            # 신뢰 정책 문서를 읽을 수 없다
    "trust_extra_principal",       # 허용 문장에 브로커 말고 다른 주체가 있다(혼동된 대리인 위험)
    "trust_extra_action",          # 허용 문장에 `sts:AssumeRole`·`sts:TagSession` 말고 다른 동작(또는 와일드카드·NotAction)이 있다
    "trust_no_assume",             # 브로커가 그 역할을 맡을 허용 문장이 없다
    "trust_no_external_id",        # `sts:AssumeRole` 허용에 `StringEquals sts:ExternalId` 조건이 없다
    "trust_external_id_mismatch",  # 그 조건 값이 연결 기록의 External ID와 다르다
    "trust_tag_session_on_read",   # 읽기 역할이 세션 태그를 받는다(템플릿과 다르다)
    "trust_no_tag_session",        # 삭제·태그 역할에 `sts:TagSession` 허용이 없다(계획·owner 태그를 붙일 수 없다)
    "trust_no_source_identity",    # 브로커의 `sts:SetSourceIdentity`를 조건 없이 허용하는 문장이 없다(브로커 세션에 붙은 소스 신원 때문에 맡기가 거부된다)
    "trust_deny_blocks",           # 거부 문장이 브로커의 역할 맡기·세션 태그·소스 신원을 막을 수 있다(명시적 거부가 허용보다 앞선다)
    "trust_tag_keys_mismatch",     # `sts:TagSession` 허용이 `provision-id`·`<접두어>owner` 두 키로만 묶여 있지 않다
    "trust_deploy_open",           # 배포 역할의 신뢰 정책이 모든 주체를 거부하는 모양이 아니다(이 버전은 아무도 맡지 못해야 한다)
    "trust_mismatch",              # 백업 스택의 신뢰 정책이 템플릿과 다르다(`org_backup`)
    "network_missing",             # 검사용 서브넷·보안 그룹이 없다(`org_backup`)
    "network_unreadable",          # 검사용 네트워크를 끝까지 읽지 못했다(`org_backup`)
    "network_open",                # 검사용 네트워크가 열려 있거나 서로 다른 VPC다(`org_backup`)
    "trust_server_mismatch",       # 서버용 역할의 신뢰 정책이 EC2 하나만 허용하는 모양이 아니다
    "profile_missing",             # 배포를 켰는데 서버용 인스턴스 프로파일이 없다
    "profile_mismatch",            # 그 프로파일에 서버용 역할 하나만 들어 있지 않거나 ARN이 다르다
    "policy_inline_mismatch",      # 인라인 정책이 템플릿의 그 하나(이름)뿐이 아니다 — 더 있거나 이름이 다르다
    "policy_attached",             # 관리형 정책이 붙어 있다(템플릿은 붙이지 않는다 — 권한이 넓어질 수 있다)
    "policy_mismatch",             # 인라인 정책 본문이 템플릿과 다르다
    "tag_key_conflict",            # 감시 키가 붙었는데 `<접두어>owner`가 없거나 서비스가 발급한 owner ID가 아닌 자원이 있다 — 사람이 확인한다(D-117 ②)
    "tag_check_incomplete",        # 태그 키 조회를 끝까지 못 했다(권한·오류·응답 모양·쪽 넘김 상한) — 미검증
})
_MAX_PAGES = 20                     # 정책·태그 목록 쪽 넘김 상한 — 넘으면 조회 오류로 본다(실패-폐쇄)
WATCHED_TAG_KEYS = ("env", "provision-id", "expires", "keep", "delete-lock")   # 서비스가 뜻을 붙이는 키(학생 정책이 막는 키) — `<접두어>owner`와 함께 감시
_ALLOWED_TRUST_ACTIONS = frozenset({"sts:assumerole", "sts:tagsession", "sts:setsourceidentity"})


@dataclass(frozen=True)
class CheckFinding:
    """점검에서 어긋난 한 가지. `detail`에는 계정 번호·External ID·브로커 ARN을 싣지 않는다."""

    code: str
    purpose: str | None
    detail: str


@dataclass(frozen=True)
class ConnectionCheck:
    """연결 점검 결과. 어긋남이 하나도 없고 **세 역할을 모두 조회했고 태그 키 충돌 검사도 끝까지 했고 배포 부분이 켜졌는지도 알 때만** `ok`다(실패-폐쇄)."""

    findings: tuple[CheckFinding, ...]
    checked_roles: tuple[str, ...]
    tags_checked: bool = False
    deploy_enabled: bool | None = None                  # 배포 부분(선택 항목)이 켜졌는가 — None은 끝까지 알아내지 못함

    @property
    def ok(self) -> bool:
        return not self.findings and self.checked_roles == PURPOSES and self.tags_checked is True and self.deploy_enabled is not None


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _ci_get(mapping: Any, key: str) -> Any:
    """조건 키는 대소문자를 가리지 않는다(IAM 규칙)."""
    if not isinstance(mapping, dict):
        return None
    for k, v in mapping.items():
        if isinstance(k, str) and k.lower() == key.lower():
            return v
    return None


def _trust_document(raw: Any) -> list[dict[str, Any]] | None:
    """신뢰 정책 문장 목록. boto3는 보통 사전으로 풀어 주지만, URL 인코딩 문자열로 와도 읽는다. 못 읽으면 None."""
    doc = raw
    if isinstance(raw, str):
        try:
            doc = json.loads(unquote(raw))
        except ValueError:
            return None
    if not isinstance(doc, dict):
        return None
    statements = _as_list(doc.get("Statement"))
    if not statements or not all(isinstance(st, dict) for st in statements):
        return None
    return statements


def _only_broker(principal: Any, broker: str) -> bool:
    if not isinstance(principal, dict) or set(principal) != {"AWS"}:
        return False
    return _as_list(principal["AWS"]) == [broker]


def _single_value(value: Any) -> Any:
    values = _as_list(value)
    return values[0] if len(values) == 1 else None


_BROKER_ACTIONS = ("sts:assumerole", "sts:tagsession", "sts:setsourceidentity")


def _deny_may_block(st: dict[str, Any], broker: str) -> bool:
    """이 거부 문장이 브로커의 `sts:AssumeRole`·`sts:TagSession`·`sts:SetSourceIdentity`에 걸릴 수 있는가. 모르면 걸린다고 본다(실패-폐쇄).
    걸리지 않는다고 보는 것: 다른 특정 주체만 대상(브로커 계정 전체를 가리키는 `:root`·계정 번호는 브로커를 포함한다), 세 동작과 무관한 동작만 대상, 조건이 「HTTPS가 아닐 때」(`Bool aws:SecureTransport=false`) 하나뿐."""
    if "NotPrincipal" in st:
        excluded = st["NotPrincipal"].get("AWS") if isinstance(st["NotPrincipal"], dict) else None
        if broker in _as_list(excluded):
            return False
    else:
        principal = st.get("Principal")
        aws = principal.get("AWS") if isinstance(principal, dict) else None
        broker_account = broker.split(":")[4]                               # 계정 주체(`:root`·12자리)는 그 계정의 모든 주체 — 브로커도 걸린다
        covers_broker = {"*", broker, broker_account, f"arn:aws:iam::{broker_account}:root"}
        if principal != "*" and not covers_broker & {a for a in _as_list(aws) if isinstance(a, str)}:
            return False
    if "NotAction" in st:
        patterns = [a.lower() for a in _as_list(st["NotAction"]) if isinstance(a, str)]
        if all(any(fnmatchcase(act, p) for p in patterns) for act in _BROKER_ACTIONS):
            return False
    else:
        patterns = [a.lower() for a in _as_list(st.get("Action")) if isinstance(a, str)]
        if patterns and not any(fnmatchcase(act, p) for act in _BROKER_ACTIONS for p in patterns):
            return False
    condition = st.get("Condition")
    if isinstance(condition, dict) and set(condition) == {"Bool"} and isinstance(condition["Bool"], dict) \
            and len(condition["Bool"]) == 1 and str(_ci_get(condition["Bool"], "aws:SecureTransport")).lower() == "false":
        return False
    return True


def _trust_findings(statements: list[dict[str, Any]], account: OrgCloudAccount, purpose: str, broker: str) -> list[CheckFinding]:
    found: dict[str, str] = {}
    grants_assume = grants_tag = grants_source_identity = False
    expected_keys = {SESSION_TAG_KEY, account.owner_tag_key}
    for st in statements:
        effect = st.get("Effect")
        if effect == "Deny":
            if _deny_may_block(st, broker):             # 명시적 거부는 허용보다 앞선다 — 브로커의 맡기·세션 태그·소스 신원에 걸릴 수 있으면 실패로 본다
                found.setdefault("trust_deny_blocks", "거부 문장이 서비스 브로커의 역할 맡기·세션 태그·소스 신원을 막을 수 있다")
            continue
        if effect != "Allow":
            found.setdefault("trust_unreadable", "신뢰 정책 문장의 Effect가 Allow·Deny가 아니다")
            continue
        if "NotPrincipal" in st or not _only_broker(st.get("Principal"), broker):
            found.setdefault("trust_extra_principal", "신뢰 정책이 서비스 브로커 말고 다른 주체에게도 열려 있다")
        if "NotAction" in st:
            found.setdefault("trust_extra_action", "신뢰 정책에 NotAction 허용이 있다(사실상 다른 동작을 연다)")
            actions: list[str] = ["*"]
        else:
            actions = [a.lower() for a in _as_list(st.get("Action")) if isinstance(a, str)]
            if not actions or len(actions) != len(_as_list(st.get("Action"))):
                found.setdefault("trust_unreadable", "신뢰 정책 문장의 Action을 읽을 수 없다")
                continue
            if any(a not in _ALLOWED_TRUST_ACTIONS for a in actions):
                found.setdefault("trust_extra_action", "신뢰 정책이 역할 맡기·세션 태그·소스 신원 말고 다른 동작도 허용한다")
        condition = st.get("Condition") if isinstance(st.get("Condition"), dict) else {}
        if "sts:setsourceidentity" in actions and "Condition" not in st and _only_broker(st.get("Principal"), broker):
            grants_source_identity = True              # 조건이 붙으면 브로커에게 실제로 열리는지 알 수 없어 허용으로 세지 않는다(템플릿에는 조건이 없다)
        if any(fnmatchcase("sts:assumerole", a) for a in actions):
            grants_assume = True
            value = _single_value(_ci_get(condition.get("StringEquals"), "sts:ExternalId"))
            if not isinstance(value, str):
                found.setdefault("trust_no_external_id", "역할 맡기 허용에 External ID 일치 조건(StringEquals)이 없다")
            elif not secrets.compare_digest(value, account.external_id):
                found.setdefault("trust_external_id_mismatch", "신뢰 정책의 External ID가 연결 기록과 다르다")
        if any(fnmatchcase("sts:tagsession", a) for a in actions):
            grants_tag = True
            if purpose not in TAGGED_PURPOSES:
                found.setdefault("trust_tag_session_on_read", "읽기 역할이 세션 태그를 받는다(템플릿은 받지 않는다)")
                continue
            keys = _as_list(_ci_get(condition.get("ForAllValues:StringEquals"), "aws:TagKeys"))
            not_null = str(_ci_get(condition.get("Null"), "aws:TagKeys")).lower() == "false"
            if not not_null or not all(isinstance(k, str) for k in keys) or set(keys) != expected_keys:
                found.setdefault("trust_tag_keys_mismatch", "세션 태그 허용이 계획 ID·owner 두 키로만 묶여 있지 않다")
    if not grants_assume:
        found.setdefault("trust_no_assume", "서비스 브로커가 이 역할을 맡을 허용 문장이 없다")
    if purpose in TAGGED_PURPOSES and not grants_tag:
        found.setdefault("trust_no_tag_session", "세션 태그를 받아야 하는 역할에 그 허용이 없다")
    if not grants_source_identity:
        found.setdefault("trust_no_source_identity", "서비스 브로커의 소스 신원(sts:SetSourceIdentity)을 조건 없이 허용하는 문장이 없다")
    return [CheckFinding(code, purpose, detail) for code, detail in found.items()]


def _role_findings(iam: Any, account: OrgCloudAccount, purpose: str, broker: str,
                   expected: tuple[str, dict[str, Any]]) -> tuple[list[CheckFinding], bool]:
    """한 역할 조회·대조. (어긋남 목록, 조회에 성공해 대조까지 했는지)."""
    name = f"{account.tag_prefix}{purpose}"
    try:
        resp = iam.get_role(RoleName=name)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", "unknown"))
        if code == "NoSuchEntity":
            return [CheckFinding("role_missing", purpose, "이 역할이 계정에 없다 — 템플릿 스택을 확인한다")], False
        if code in ("AccessDenied", "AccessDeniedException"):
            return [CheckFinding("read_denied", purpose, "읽기 역할로 이 역할을 조회할 수 없다(iam:GetRole 허용 확인)")], False
        return [CheckFinding("iam_error", purpose, f"역할 조회 실패: {code}")], False
    except BotoCoreError as exc:
        return [CheckFinding("iam_error", purpose, f"역할 조회 실패: {type(exc).__name__}")], False
    role = resp.get("Role") if isinstance(resp, dict) else None
    if not isinstance(role, dict):
        return [CheckFinding("role_shape_unexpected", purpose, "역할 조회 응답이 알던 모양이 아니다")], False

    findings: list[CheckFinding] = []
    if role.get("Arn") != f"arn:aws:iam::{account.account_id}:role/{name}":     # 연결 기록의 세 ARN도 이 모양만 받는다(`OrgCloudAccount`)
        findings.append(CheckFinding("role_arn_mismatch", purpose, "조회한 역할 ARN이 연결 기록과 다르다"))
    tags = role.get("Tags") if isinstance(role.get("Tags"), list) else []   # 태그가 없는 역할은 `Tags` 키 자체가 없다
    version_key = f"{account.tag_prefix}template-version"
    versions = [t.get("Value") for t in tags if isinstance(t, dict) and t.get("Key") == version_key]
    if not versions:
        findings.append(CheckFinding("version_tag_missing", purpose, f"{version_key} 태그가 없다"))
    elif versions != [account.template_version]:
        findings.append(CheckFinding("version_mismatch", purpose, "템플릿 버전 태그가 연결 기록과 다르다 — 같은 버전으로 다시 연결한다"))
    statements = _trust_document(role.get("AssumeRolePolicyDocument"))
    if statements is None:
        findings.append(CheckFinding("trust_unreadable", purpose, "신뢰 정책 문서를 읽을 수 없다"))
    elif purpose in _FIXED_TRUST:
        statement, code, detail = _FIXED_TRUST[purpose]
        if [{k: v for k, v in st.items() if k != "Sid"} for st in statements] != [statement]:
            findings.append(CheckFinding(code, purpose, detail))
    else:
        findings.extend(_trust_findings(statements, account, purpose, broker))
    policy_findings, policies_examined = _policy_findings(iam, name, purpose, expected)
    findings.extend(policy_findings)
    return findings, policies_examined


_FIXED_TRUST = {                                          # 브로커가 맡지 않는 역할 — 신뢰 정책이 이 문장 하나와 똑같아야 한다: (문장, 코드, 설명)
    "deploy": ({"Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "sts:AssumeRole"}, "trust_deploy_open",
               "이 버전의 배포 역할은 아무도 맡을 수 없어야 한다 — 신뢰 정책이 템플릿과 다르다"),
    "server": ({"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}, "trust_server_mismatch",
               "서버용 역할은 EC2만 맡을 수 있어야 한다 — 신뢰 정책이 템플릿과 다르다"),
}


def _deploy_findings(iam: Any, account: OrgCloudAccount, broker: str,
                     expected: dict[str, tuple[str, dict[str, Any]]]) -> tuple[list[CheckFinding], bool | None]:
    """배포 부분(선택 항목) 대조. (어긋남, 켜졌는가). 두 역할이 **모두 「없음」으로 확인될 때만** 꺼짐이고, 조회 오류나 하나만 있는 상태는 `None`이다."""
    results = {role: _role_findings(iam, account, role, broker, expected[role]) for role in _DEPLOY_ROLES}
    if all([f.code for f in found] == ["role_missing"] for found, _ in results.values()):
        return [], False
    findings = [f for found, _ in results.values() for f in found]
    if not all(examined for _, examined in results.values()):
        return findings, None
    profile_finding = _profile_finding(iam, account)
    return (findings, True) if profile_finding is None else ([*findings, profile_finding], None)


def _profile_finding(iam: Any, account: OrgCloudAccount) -> CheckFinding | None:
    """서버용 인스턴스 프로파일에 서버용 역할 하나만 들어 있는지 본다."""
    name = f"{account.tag_prefix}server"
    try:
        resp = iam.get_instance_profile(InstanceProfileName=name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "NoSuchEntity":
            return CheckFinding("profile_missing", "server", "서버용 인스턴스 프로파일이 없다 — 템플릿 스택을 확인한다")
        return _iam_call_finding(exc, "server", "인스턴스 프로파일을 조회")
    except BotoCoreError as exc:
        return _iam_call_finding(exc, "server", "인스턴스 프로파일을 조회")
    profile = resp.get("InstanceProfile") if isinstance(resp, dict) else None
    roles = profile.get("Roles") if isinstance(profile, dict) else None
    arn = f"arn:aws:iam::{account.account_id}"
    if (not isinstance(roles, list) or [r.get("Arn") if isinstance(r, dict) else None for r in roles] != [f"{arn}:role/{name}"]
            or profile.get("Arn") != f"{arn}:instance-profile/{name}"):
        return CheckFinding("profile_mismatch", "server", "인스턴스 프로파일에 서버용 역할 하나만 들어 있지 않다 — 스택을 템플릿 그대로 다시 만든다")
    return None


def _iam_call_finding(exc: Exception, purpose: str, what: str) -> CheckFinding:
    if isinstance(exc, ClientError):
        code = str(exc.response.get("Error", {}).get("Code", "unknown"))
        if code in ("AccessDenied", "AccessDeniedException"):
            return CheckFinding("read_denied", purpose, f"점검하는 역할로 {what}할 수 없다(템플릿의 정책 조회 허용 확인)")
        return CheckFinding("iam_error", purpose, f"{what} 실패: {code}")
    return CheckFinding("iam_error", purpose, f"{what} 실패: {type(exc).__name__}")


def _list_all(call: Callable[..., Any], key: str, role_name: str) -> list[Any]:
    """`IsTruncated`·`Marker` 쪽 넘김을 끝까지 따라간다. 모양이 어긋나거나 상한을 넘으면 `ValueError`."""
    items: list[Any] = []
    marker = None
    for _ in range(_MAX_PAGES):
        resp = call(RoleName=role_name, **({"Marker": marker} if marker else {}))
        page = resp.get(key) if isinstance(resp, dict) else None
        if not isinstance(page, list):
            raise ValueError("목록 응답 모양이 다르다")
        items.extend(page)
        if not resp.get("IsTruncated"):
            return items
        marker = resp.get("Marker")
        if not isinstance(marker, str) or not marker:
            raise ValueError("다음 쪽 표지가 없다")
    raise ValueError("쪽 넘김 상한을 넘었다")


def _policy_doc(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(unquote(raw))
        except ValueError:
            return None
    return raw


def _policy_findings(iam: Any, role_name: str, purpose: str, expected: tuple[str, dict[str, Any]]) -> tuple[list[CheckFinding], bool]:
    """인라인 정책은 템플릿의 그 하나(이름·본문 일치)뿐이고 관리형 정책은 없어야 한다. (어긋남, 끝까지 조회했는지)."""
    expected_name, expected_doc = expected
    try:
        names = _list_all(iam.list_role_policies, "PolicyNames", role_name)
        attached = _list_all(iam.list_attached_role_policies, "AttachedPolicies", role_name)
    except (ClientError, BotoCoreError) as exc:
        return [_iam_call_finding(exc, purpose, "정책 목록을 조회")], False
    except ValueError:
        return [CheckFinding("role_shape_unexpected", purpose, "정책 목록 응답이 알던 모양이 아니다")], False
    findings: list[CheckFinding] = []
    if attached:
        findings.append(CheckFinding("policy_attached", purpose, f"관리형 정책 {len(attached)}개가 붙어 있다 — 템플릿은 붙이지 않는다"))
    if names != [expected_name]:
        findings.append(CheckFinding("policy_inline_mismatch", purpose,
                                     f"인라인 정책이 템플릿의 {expected_name} 하나뿐이 아니다(지금 {len(names)}개)"))
    if expected_name in names:
        try:
            resp = iam.get_role_policy(RoleName=role_name, PolicyName=expected_name)
        except (ClientError, BotoCoreError) as exc:
            return findings + [_iam_call_finding(exc, purpose, "정책 본문을 조회")], False
        actual = _policy_doc(resp.get("PolicyDocument")) if isinstance(resp, dict) else None
        if actual != expected_doc:
            findings.append(CheckFinding("policy_mismatch", purpose, f"{expected_name} 본문이 템플릿과 다르다 — 스택을 템플릿 그대로 다시 만든다"))
    return findings, True


_SUB_VAR = re.compile(r"\$\{(!?)([^}]+)\}")


def _cfn_resolve(node: Any, params: dict[str, str]) -> Any:
    """템플릿의 `Ref`·`Fn::Sub`·`Fn::Join`을 연결 기록 값으로 푼다(이 템플릿이 정책에 쓰는 함수는 이 셋뿐). 모르는 함수·변수는 `KeyError`."""
    if isinstance(node, dict):
        if len(node) == 1:
            ((fn, arg),) = node.items()
            if fn == "Ref":
                return params[arg]
            if fn == "Fn::Sub":
                return _SUB_VAR.sub(lambda m: "${" + m[2] + "}" if m[1] else params[m[2]], arg)
            if fn == "Fn::Join":
                sep, parts = arg
                return sep.join(_cfn_resolve(p, params) for p in parts)
            if fn.startswith("Fn::"):
                raise KeyError(fn)
        return {k: _cfn_resolve(v, params) for k, v in node.items()}
    if isinstance(node, list):
        return [_cfn_resolve(v, params) for v in node]
    return node


@lru_cache(maxsize=4)
def _load_template(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _expected_policies(account: OrgCloudAccount, broker: str) -> dict[str, tuple[str, dict[str, Any]]]:
    """연결 기록의 템플릿 버전 원본에서 역할별 (인라인 정책 이름, 본문)을 만든다. 원본을 못 읽으면 `OrgAwsError`(서버 설정 문제)."""
    path = ORG_TEMPLATE_FILES.get(account.template_version)
    try:
        template = _load_template(path) if path is not None else None
        params = {"TagPrefix": account.tag_prefix, "AWS::AccountId": account.account_id,
                  "ExternalId": account.external_id, "BrokerPrincipalArn": broker}
        out: dict[str, tuple[str, dict[str, Any]]] = {}
        for purpose, rid in _ROLE_RESOURCES.items():
            (policy,) = template["Resources"][rid]["Properties"]["Policies"]
            doc = _cfn_resolve(policy["PolicyDocument"], params)
            doc = json.loads(doc) if isinstance(doc, str) else doc
            if not isinstance(policy["PolicyName"], str) or not isinstance(doc, dict):
                raise ValueError
            out[purpose] = (policy["PolicyName"], doc)
        return out
    except (OSError, ValueError, KeyError, TypeError):
        raise OrgAwsError("템플릿 원본에서 권한 정책을 만들 수 없다 — 서버의 템플릿 파일을 확인한다") from None


def _default_iam(session: AwsSession) -> Any:
    return session.session.client("iam")


def _default_tagging(session: AwsSession) -> Any:
    return session.session.client("resourcegroupstaggingapi", region_name=session.region)


def _paged(call: Callable[..., Any], key: str, **kwargs: Any) -> list[Any]:
    """태그 API의 `PaginationToken` 쪽 넘김을 끝까지 따라간다(빈 표지 = 끝). 모양이 어긋나거나 상한을 넘으면 `ValueError`."""
    items: list[Any] = []
    token = ""
    for _ in range(_MAX_PAGES):
        resp = call(**kwargs, PaginationToken=token)
        page = resp.get(key) if isinstance(resp, dict) else None
        if not isinstance(page, list):
            raise ValueError("목록 응답 모양이 다르다")
        items.extend(page)
        token = resp.get("PaginationToken", "")
        if not isinstance(token, str):
            raise ValueError("다음 쪽 표지 모양이 다르다")
        if not token:
            return items
    raise ValueError("쪽 넘김 상한을 넘었다")


def _tag_findings(tagging: Any, tag_prefix: str, issued_owner_ids: frozenset[str]) -> tuple[list[CheckFinding], bool]:
    """점검 지역의 태그 키 충돌(D-117 ②, 소유자 선택 2026-12-22(화)·12-23(수)).

    감시 키는 `WATCHED_TAG_KEYS`와 `<접두어>owner`이고 대소문자를 무시해 찾는다. 그 키가 붙었는데 `<접두어>owner`(정확히 그 이름)가 없거나
    **그 값이 서비스가 이 기관에 발급한 owner ID(`issued_owner_ids`)가 아닌** 자원이 있으면 키마다 `tag_key_conflict` 하나를 낸다. 기관이 연결
    전부터 같은 키를 자기 뜻(담당자 이름 등)으로 쓰던 자원을 걸러내기 위해서다(자동 리뷰 `b37390dd`). 첫 연결은 발급 목록이 비어 감시 키가
    붙은 자원이 모두 충돌이고, 연결 뒤 다시 점검하면 서비스가 발급한 owner를 단 우리 자원은 걸리지 않는다. 조회를 끝까지 못 하면
    `tag_check_incomplete` 하나와 함께 완료 아님(미검증)을 돌려준다. 자원 ARN·계정 번호·기관이 적은 태그 값은 싣지 않는다."""
    owner_key = f"{tag_prefix}owner"
    watched = {k.lower() for k in WATCHED_TAG_KEYS} | {owner_key.lower()}
    try:
        keys = _paged(tagging.get_tag_keys, "TagKeys")
        if not all(isinstance(k, str) for k in keys):
            raise ValueError("태그 키 모양이 다르다")
        findings: list[CheckFinding] = []
        for key in sorted({k for k in keys if k.lower() in watched}):
            mappings = _paged(tagging.get_resources, "ResourceTagMappingList", TagFilters=[{"Key": key}], ResourcesPerPage=100)
            without_owner = 0
            for mapping in mappings:
                tags = mapping.get("Tags") if isinstance(mapping, dict) else None
                if not isinstance(tags, list) or not all(isinstance(t, dict) and isinstance(t.get("Key"), str) for t in tags):
                    raise ValueError("자원 태그 모양이 다르다")
                names = {t["Key"]: t.get("Value") for t in tags}
                if key not in names:
                    raise ValueError("찾은 자원에 그 키가 없다")
                if names.get(owner_key) not in issued_owner_ids:
                    without_owner += 1
            if without_owner:
                findings.append(CheckFinding("tag_key_conflict", None,
                                             f"`{key}` 태그가 붙었는데 `{owner_key}`가 없거나 서비스가 발급한 값이 아닌 자원 {without_owner}개 — 서비스가 그 키에 뜻을 붙이므로 사람이 확인한다"))
        return findings, True
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", "unknown"))
        hint = "(읽기 역할의 `tag:GetTagKeys`·`tag:GetResources` 허용 확인)" if code in ("AccessDenied", "AccessDeniedException") else ""
        detail = f"태그 키를 조회하지 못했다: {code}{hint}"
    except BotoCoreError as exc:
        detail = f"태그 키를 조회하지 못했다: {type(exc).__name__}"
    except (ValueError, TypeError, AttributeError) as exc:
        detail = f"태그 조회 응답을 끝까지 읽지 못했다: {exc}"
    return [CheckFinding("tag_check_incomplete", None, detail + " — 충돌 여부를 모르므로 미검증으로 둔다")], False


def prepare_check(account: OrgCloudAccount, *, broker_principal_arn: str,
                  issued_owner_ids: frozenset[str] | set[str]) -> tuple[frozenset[str], dict[str, tuple[str, dict[str, Any]]]]:
    """`check_connection`이 AWS를 부르기 전에 하는 설정 검사(브로커 ARN·발급 owner ID·템플릿 원본). 어긋나면 `OrgAwsError`.
    실행기의 설정 검사(`l2_org_check --dry-run`)도 같은 함수를 써서, 점검이 거부할 설정이 그 검사를 통과하지 않게 한다."""
    if not isinstance(broker_principal_arn, str) or not _BROKER_ARN.fullmatch(broker_principal_arn):
        raise OrgAwsError("브로커 신원은 IAM 역할·사용자 ARN이어야 한다(계정 루트·와일드카드 불가)")
    if not isinstance(issued_owner_ids, (set, frozenset)) or not all(
            isinstance(o, str) and _OPAQUE_ID.fullmatch(o) for o in issued_owner_ids):
        raise OrgAwsError("발급 owner ID는 서비스 발급 ID 모양의 문자열 집합이어야 한다(첫 연결은 빈 집합)")
    return frozenset(issued_owner_ids), _expected_policies(account, broker_principal_arn)


def check_connection(account: OrgCloudAccount, *, sts: Any, broker_principal_arn: str, session_name: str, region: str,
                     iam_factory: Callable[[AwsSession], Any] | None = None,
                     tagging_factory: Callable[[AwsSession], Any] | None = None,
                     issued_owner_ids: frozenset[str] | set[str]) -> ConnectionCheck:
    """연결 기록이 실제 계정의 템플릿(v07) 역할과 맞는지 **읽기 역할만** 맡아 점검한다(D-137 ①, 1.1.2).

    ① 인자 검사(어긋나면 `OrgAwsError`, 아무것도 부르지 않는다) ② 읽기 역할을 External ID로 맡는다 — 기관 쪽이 거부하면 `assume_failed`
    하나만 내고 끝낸다(서비스 자격 만료·네트워크처럼 기관 탓이 아닌 실패는 `ServiceIdentityError`) ③ 그 세션의 IAM으로 세 역할을 `GetRole`해 ARN·`<접두어>template-version` 태그·신뢰 정책을 대조한다
    ④ 역할마다 인라인 정책 목록·관리형 정책 목록(쪽 넘김 끝까지)과 인라인 정책 본문을 연결 기록의 템플릿 버전 원본(`ORG_TEMPLATE_FILES`)에서
    만든 본문과 비교한다. 원본을 못 읽으면 아무것도 부르기 전에 `OrgAwsError`다 ⑤ 같은 읽기 세션으로 `region`(한 지역)의 태그 키 충돌을
    본다(`_tag_findings`, D-117 ②) — 역할이 어긋나도 이 검사는 한다. 끝까지 못 보면 미검증이라 `ok`가 나오지 않는다
    ⑥ 배포 부분(선택 항목)이 있으면 ③·④와 같은 방식으로 대조한다(`_deploy_findings`) — 켜졌는지 모르면 `ok`가 나오지 않는다.
    `issued_owner_ids`는 서비스가 이 기관에 발급한 owner ID 집합이다(첫 연결은 빈 집합). 기본값이 없다 — 빠뜨려 검사가 넓어지지 않게.

    점검하지 않는 것: 권한 경계(좁히기만 한다), 서비스 제어 정책 등 계정 밖 정책, 다른 지역과 태그 API가 다루지 않는 자원의 태그,
    삭제·태그 역할을 실제로 맡아 보기(계획·owner 태그가 있어야 하고 승인 전 삭제 자격을 만들지 않는다), IAM이 정책을 실제로 그렇게
    평가하는지(실제 계정 시험 ⬜, DEC-006). 결과는 화면에 보여 줄 수 있게 계정 번호·External ID·브로커 ARN을 싣지 않는다."""
    issued, expected = prepare_check(account, broker_principal_arn=broker_principal_arn, issued_owner_ids=issued_owner_ids)
    _check_call_inputs(sts=sts, session_name=session_name, region=region, duration_seconds=MIN_SESSION_SECONDS)
    try:
        session = assume_org_role(account, "read", sts=sts, session_name=session_name, region=region,
                                  duration_seconds=MIN_SESSION_SECONDS)
    except ServiceIdentityError:
        raise
    except OrgAwsError as exc:
        return ConnectionCheck((CheckFinding("assume_failed", "read", str(exc)),), ())
    iam = (iam_factory or _default_iam)(session)
    findings: list[CheckFinding] = []
    checked: list[str] = []
    for purpose in PURPOSES:
        role_findings, examined = _role_findings(iam, account, purpose, broker_principal_arn, expected[purpose])
        findings.extend(role_findings)
        if examined:
            checked.append(purpose)
    deploy_findings, deploy_enabled = _deploy_findings(iam, account, broker_principal_arn, expected)
    findings.extend(deploy_findings)
    tag_findings, tags_checked = _tag_findings((tagging_factory or _default_tagging)(session), account.tag_prefix, issued)
    findings.extend(tag_findings)
    return ConnectionCheck(tuple(findings), tuple(checked), tags_checked, deploy_enabled)


class CloudAccountStore(Protocol):
    """연결 기록 저장의 약속. DB 구현(D-131, `Moreumi` 님 담당 DAL)도 같은 동작을 지켜야 한다."""

    def put(self, account: OrgCloudAccount) -> None:
        """연결을 넣거나 같은 기관의 같은 계정 연결을 바꾼다. 그 계정이 다른 기관에 연결돼 있거나, 그 External ID를 다른 계정의 연결이 쓰고 있으면 `CloudAccountConflict`(D-137 ⑥ 연결마다 다른 값)."""

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        """그 기관에 연결된 그 계정의 기록. 없거나 다른 기관의 계정이면 `OrgAwsError`(어느 쪽인지 메시지로 가르지 않는다)."""

    def list_for_org(self, org_ref: str) -> list[OrgCloudAccount]:
        """그 기관의 연결 목록."""


class InMemoryCloudAccountStore:
    """메모리 구현 — 시험과 로그인을 끈 로컬 서버용. 프로세스가 끝나면 사라진다."""

    def __init__(self) -> None:
        self._by_account: dict[str, OrgCloudAccount] = {}
        self._lock = threading.Lock()

    def put(self, account: OrgCloudAccount) -> None:
        if not isinstance(account, OrgCloudAccount):
            raise OrgAwsError("연결 기록이 아니다")
        with self._lock:
            current = self._by_account.get(account.account_id)
            if current is not None and current.org_ref != account.org_ref:
                raise CloudAccountConflict("이 AWS 계정은 이미 다른 기관에 연결돼 있다")
            if any(other.external_id == account.external_id for account_id, other in self._by_account.items()
                   if account_id != account.account_id):
                raise CloudAccountConflict("이 External ID는 다른 연결이 쓰고 있다 — 연결마다 새로 발급한다")
            self._by_account[account.account_id] = account

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        with self._lock:
            account = self._by_account.get(account_id)
        if account is None or account.org_ref != org_ref:
            raise OrgAwsError("이 기관에 연결된 계정이 아니다")
        return account

    def list_for_org(self, org_ref: str) -> list[OrgCloudAccount]:
        with self._lock:
            return [a for a in self._by_account.values() if a.org_ref == org_ref]
