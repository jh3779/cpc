"""기관 AWS 계정 연결의 자격 층(WBS 1.1.2, D-137 — 기관 모드 먼저).

기관(기관 모드) 또는 사용자 본인(개인·소규모 팀 모드)이 자기 AWS 계정에 기관 설정 템플릿 v01
(`docs/02_technical-design/기관-설정-템플릿-초안-20261219.md`)로 역할 셋을 만들면, 서비스는 그 역할을 **AssumeRole + External ID**로 맡아
일한다. 액세스 키는 받지도 저장하지도 않는다(D-117 ①, D-137 ③).

이 모듈이 맡는 것:
- `OrgCloudAccount`: 한 기관의 연결 기록. 템플릿이 만드는 모양만 받는다 — 같은 계정의 `<접두어>read|delete|tag` 역할 셋(경로 없음),
  접두어·External ID는 템플릿 매개변수의 `AllowedPattern`과 같은 규칙, 템플릿 버전은 아는 값만.
- `assume_org_role`: 연결 기록의 한 역할을 맡아 임시 자격 세션(`AwsSession`)을 만든다. 읽기 역할은 세션 태그 없이, 삭제·태그 역할은
  `provision-id`(계획 ID)와 `<접두어>owner`(서비스가 발급한 불투명 ID) **둘 다**를 붙여 맡는다 — 템플릿 신뢰 정책이 이 두 키만 받고,
  삭제 정책이 둘 중 하나라도 없으면 거부한다(D-117 ①·④). 어긋난 입력은 STS를 부르기 **전에** 막는다.
- `CloudAccountStore`: 연결 기록 저장의 약속. **한 기관의 요청은 그 기관에 연결된 계정으로만 풀리고**(`resolve`), **한 AWS 계정은 한
  기관에만 연결된다**(`put`). 공용 DB의 표·DDL은 `Moreumi` 님 담당(D-131 ①)이라 여기서는 메모리 구현만 두고, DB 쪽 구현이 같은 약속을 따른다.

이 모듈이 하지 않는 것(후속):
- **STS 클라이언트를 스스로 만들지 않는다.** 서비스 브로커 신원(D-118 ②, Roles Anywhere 우선 시험 ⬜)이 정해지기 전이라, 호출하는 쪽이
  브로커 자격으로 만든 STS 클라이언트를 넘겨야 한다. 주변 자격(기본 프로파일·환경 변수)으로 넘어가는 경로는 일부러 두지 않았다.
- 실제 AWS 호출(DEC-006 — 작업별 승인), 웹 API 연결(`api.py`의 로그인 서버 거부 `check_startup` 풀기는 사용자→기관 소속 정보가 생긴 뒤),
  연결 점검(읽기 역할로 정책·버전 대조), 허용 리전 제한(템플릿 문서 「리전·계정」 ⬜), 세션 이름 규칙(소유 대조 게이트 설계의 미결 항목).

메시지·`repr`에는 계정 번호와 External ID를 싣지 않는다(기존 `aws_session`과 같은 규칙). External ID는 AWS 문서상 비밀값은 아니지만
기관마다 추측할 수 없게 발급하는 값(D-118 ④)이라 화면·기록에 흘리지 않는다.
"""
from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import SESSION_TAG_KEY, AwsSession

PURPOSES = ("read", "delete", "tag")                    # 템플릿 v01의 역할 셋 — 이름은 `<접두어><목적>`
TAGGED_PURPOSES = frozenset({"delete", "tag"})          # 세션 태그(계획·owner)를 붙여 맡는 역할(신뢰 정책에 `sts:TagSession`이 있는 쪽)
TEMPLATE_VERSIONS = frozenset({"org-setup-v01"})        # 이 코드가 아는 템플릿 버전(템플릿 출력 `TemplateVersion`) — 새 버전은 정책 대조를 갖춘 뒤 더한다
MIN_SESSION_SECONDS = 900                               # STS 하한
MAX_SESSION_SECONDS = 3600                              # 템플릿 `MaxSessionDuration`, 역할 연쇄 상한(D-118 ②)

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


class OrgAwsError(ValueError):
    """연결 기록·역할 맡기 요청이 약속과 어긋난다. 메시지에 계정 번호·External ID를 싣지 않는다."""


class CloudAccountConflict(OrgAwsError):
    """한 AWS 계정을 두 기관에 연결하려 했다(D-117 ④ 「한 계정에는 서비스 인스턴스 하나만」)."""


def new_external_id() -> str:
    """기관마다 새 External ID를 발급한다 — 서비스가 추측할 수 없는 값(D-118 ④). 43자 URL 안전 문자라 템플릿 AllowedPattern 안이다."""
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class OrgCloudAccount:
    """한 기관의 AWS 계정 연결 기록(템플릿 v01 출력 + 서비스가 발급한 값). 만들 때 모양을 모두 검사하고, 틀리면 만들어지지 않는다."""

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


def assume_org_role(account: OrgCloudAccount, purpose: str, *, sts: Any, session_name: str, region: str,
                    plan_id: str | None = None, owner_ref: str | None = None,
                    duration_seconds: int = MAX_SESSION_SECONDS) -> AwsSession:
    """연결 기록의 `purpose` 역할을 External ID로 맡아 임시 자격 세션을 돌려준다.

    순서: ① 입력 검사(목적·세션 태그·세션 이름·리전·기간 — 어긋나면 STS를 부르지 않는다) ② 주입받은 `sts`로 `AssumeRole`
    ③ 돌려받은 신원이 **연결한 계정의 그 역할**인지 확인(아니면 임시 자격을 버린다). `sts`는 브로커 자격으로 만든 클라이언트여야 한다."""
    if purpose not in PURPOSES:
        raise OrgAwsError("역할 목적은 read·delete·tag 중 하나다")
    tags = _session_tags(account, purpose, plan_id, owner_ref)
    if not isinstance(session_name, str) or not _SESSION_NAME.fullmatch(session_name):
        raise OrgAwsError("세션 이름은 2~64자 영문·숫자·+=,._-만 쓴다(이메일·이름을 넣지 않는다)")
    if not isinstance(region, str) or not REGION_PATTERN.fullmatch(region):
        raise OrgAwsError("리전 형식이 올바르지 않다")
    if not isinstance(duration_seconds, int) or not MIN_SESSION_SECONDS <= duration_seconds <= MAX_SESSION_SECONDS:
        raise OrgAwsError("세션 기간은 900~3600초다(역할 연쇄 상한 1시간)")
    if sts is None:
        raise OrgAwsError("브로커 STS 클라이언트가 없다 — 주변 자격으로 역할을 맡지 않는다")

    role_arn = account.role_arn(purpose)
    extra: dict[str, Any] = {"Tags": tags} if tags else {}
    try:
        resp = sts.assume_role(RoleArn=role_arn, RoleSessionName=session_name, DurationSeconds=duration_seconds,
                               ExternalId=account.external_id, **extra)
    except ClientError as exc:
        raise OrgAwsError(f"기관 역할 맡기 실패: {exc.response.get('Error', {}).get('Code', 'unknown')}") from None
    except BotoCoreError as exc:
        raise OrgAwsError(f"기관 역할 맡기 실패: {type(exc).__name__}") from None

    m = _ASSUMED_ARN.fullmatch(str(resp.get("AssumedRoleUser", {}).get("Arn", "")))
    if not m or m["account"] != account.account_id or m["name"] != f"{account.tag_prefix}{purpose}":
        raise OrgAwsError("맡은 결과가 연결한 계정의 요청한 역할이 아니다 — 임시 자격을 쓰지 않는다")
    creds = resp.get("Credentials") or {}
    if not all(isinstance(creds.get(k), str) and creds.get(k) for k in ("AccessKeyId", "SecretAccessKey", "SessionToken")):
        raise OrgAwsError("역할 맡기 응답에 임시 자격이 없다")
    session = boto3.Session(aws_access_key_id=creds["AccessKeyId"], aws_secret_access_key=creds["SecretAccessKey"],
                            aws_session_token=creds["SessionToken"], region_name=region)
    return AwsSession(session, region, creds.get("Expiration"), role_arn)


class CloudAccountStore(Protocol):
    """연결 기록 저장의 약속. DB 구현(D-131, `Moreumi` 님 담당 DAL)도 같은 동작을 지켜야 한다."""

    def put(self, account: OrgCloudAccount) -> None:
        """연결을 넣거나 같은 기관의 같은 계정 연결을 바꾼다. 그 계정이 다른 기관에 연결돼 있으면 `CloudAccountConflict`."""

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
