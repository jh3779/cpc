"""기관 AWS 계정에서 **승인한 빈 보안 그룹 하나**를 지우는 실행기 — 기관 연결 실제 시험의 2단계(조회 → 승인 → 삭제 1회 → 잔여 0).

판정과 삭제는 제품 코드가 한다: 조회·삭제는 `org_session.OrgCloud`, 승인 판정은 `gate`, 실행과 의도 기록은 `executor.execute_delete`.
이 파일은 설정 검사, 대상 보여 주기, 승인 입력, 잔여 확인, 결과 기록만 맡는다. **실제 실행은 소유자의 명시 승인 뒤에만** 한다(DEC-006).

바꾸는 것은 `ec2:DeleteSecurityGroup` 하나다. 나머지는 브로커의 `sts:GetCallerIdentity`, 기관 읽기·삭제 역할 `sts:AssumeRole`,
읽기 역할의 EC2·CloudWatch 조회다. 아래 가운데 하나라도 어긋나면 삭제 역할을 맡지 않는다.
- 대상이 `env=test`·계획·만든 사람 태그를 모두 갖고, `keep=true`가 아니며, 쓰는 곳이 없다.
- 같은 계획의 다른 서버·디스크·스냅샷·보안 그룹이 없다(있으면 끝난 뒤 잔여 0이 될 수 없다). 제품의 목록이 빼는 기본 보안 그룹도 센다.
- 사람이 그룹 ID를 그대로 입력했다. 이 입력을 건너뛰는 옵션은 없다.
- 이 컴퓨터에서 만든 계획이고, 같은 계정·리전에서 이 시험이 하나만 돌고 있으며, 지난 삭제의 결과가 모두 확정됐다.

**한 계획은 만든 컴퓨터에서만 지운다.** 잠금과 의도 기록은 컴퓨터 안에만 있어서, 다른 컴퓨터는 지난 삭제의 결과를 모른다. 그래서 계획 ID는
이 실행기가 만들고(`--new-plan`) 그 컴퓨터의 기록 폴더에 묶는다. 다른 컴퓨터에서 새 계획을 만들어도 브로커 정책이 계획 하나의 삭제 세션만
허용하므로, 사람이 그 정책을 바꾸기 전에는 지우지 못한다. **지난 실행이 「결과 불명」이면 정책의 계획 ID를 바꾸지 않는다.**
한계: 기록 폴더를 지난 삭제 **이전** 상태로 되돌리면(디스크 통째 복원, 파일 일부 삭제) 그 삭제를 모른다. 컴퓨터 안의 기록만으로는 알아낼 수
없으므로, 계획을 만든 뒤 시험이 끝날 때까지 그 컴퓨터를 복원하지 않는다. 복원했다면 그 계획은 버리고 CloudTrail에서 삭제 기록부터 확인한다.

준비(사람이 한다 — 1단계 `l2_org_check`의 준비에 더해):
1. 계획 ID는 `--new-plan`으로 만든다(AWS 호출 없음). 만든 사람 ID: `python -c "import secrets; print('own_' + secrets.token_hex(8))"`
2. 브로커 역할의 권한을 `IAM정책-서비스브로커-기관삭제-v01.json`으로 바꾼다(빈칸: 기관 계정·접두어·계획 ID). 시험이 끝나면 되돌리거나 역할을 지운다.
3. 브로커 프로파일은 장기 키에서 시작하면 안 된다(DEC-006 ②, D-118 ②). `source_profile`로 `aws login`이나 SSO로 로그인한 프로파일을 쓴다.
   설치된 SDK가 `aws login`을 바로 읽지 못하면(awscrt 없음) 사이에 `credential_process = aws configure export-credentials --profile <로그인한 프로파일> --format process`
   한 줄짜리 프로파일을 둔다. 저장된 키·환경 변수·다른 명령에서 시작하거나, 한 프로파일에 자격을 얻는 방식이 둘 이상이거나, 로그인 설정이
   모자라면 AWS를 부르기 전에 멈춘다(`l2_org_check`는 아직 이 검사를 하지 않는다).
4. 저장소 밖 연결 설정(`org_check.json`)의 `issued_owner_ids`에 만든 사람 ID를 넣고 `l2_org_check`로 연결 점검을 다시 합격시킨다.
5. 기관 계정 콘솔(시드니)에서 빈 보안 그룹을 하나 만들고 태그 셋을 붙인다: `env=test`, `provision-id=<계획 ID>`, `<접두어>owner=<만든 사람 ID>`.

실행(`code/server_guard`에서, 환경 변수는 `l2_org_check`와 같다):
    PYTHONPATH=src python -m server_guard.l2_org_delete --new-plan                                                             # AWS 호출 없음
    PYTHONPATH=src python -m server_guard.l2_org_delete --group <sg-…> --plan <계획 ID> --owner <만든 사람 ID> --dry-run   # AWS 호출 없음
    PYTHONPATH=src python -m server_guard.l2_org_delete --group <sg-…> --plan <계획 ID> --owner <만든 사람 ID> --approve

결과: `results/l2_org_delete_<리전>_<UTC>.md`(계정 번호·External ID·ARN·그룹 ID 전체·만든 사람 ID를 적지 않는다). 첫 AWS 호출 전에 만든다.
의도·감사 기록은 저장소 밖 `~/.config/server-guard/org_delete/`에 남는다. 결과를 모르는 삭제가 거기 남아 있으면 다음 실행은 새로 지우지 않는다.
종료 코드 0 합격 · 1 불합격(보류·거부·결과 불명·잔여) · 2 지우지 않았거나 도중에 멈췄거나 결과를 기록하지 못함.

이 시험이 확인하지 않는 것: 연결 해제가 삭제를 기다리는지(연결 저장소는 이 실행만 쓰는 임시 파일이다), 태그가 다른 자원을 IAM이 거부하는지, 보안 그룹 밖의 종류.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import shlex
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable, Mapping

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import Session as BotocoreSession

from .audit import FileAuditLog
from .aws_session import AwsSession, RealCallNotApproved, SessionConfigError
from .boto3_cloud import Boto3Cloud
from .executor import UNRESOLVED_RESULTS, DurableIntentLog, ExecResult, execute_delete, resume
from .gate import Approval, Ledger
from .l2_org_check import ENV_BROKER_PROFILE, ENV_CHECK_FILE, CheckConfigError, CheckTarget, _broker_sts, _create, _finish, load_approved_target
from .l2_start_check import acquire_run_lock
from .org_access import OrgStore
from .org_aws import PLAN_ID_PATTERN, OrgAwsError, ServiceIdentityError
from .org_session import OrgCloud
from .port import AccessDenied, CloudError, CloudUnavailable, NotFound
from .shared_claims import ClaimConfigError, entry_claims, guard_entry
from .tag_digest import tag_digest

ENV_ALLOW_ORG_DELETE = "SERVER_GUARD_ALLOW_ORG_DELETE"   # 이 시험의 승인 표시 — 연결 점검(읽기 전용)의 승인 표시로는 열리지 않는다
SESSION_NAME = "cpc-org-delete"
OPERATOR = "owner"                                       # 이 실행기를 돌리고 그룹 ID를 입력하는 사람
POLICY_VERSION = "v1"
APPROVAL_TTL = timedelta(minutes=10)
KINDS = ("instance", "volume", "snapshot", "security_group")   # 잔여를 셀 종류 — 읽기 역할이 태그까지 읽을 수 있는 EC2 자원
SETTLE_ATTEMPTS, SETTLE_SECONDS = 6, 5.0                 # 지운 직후 조회에 잠깐 남아 보이는 것을 기다린다

_GROUP_ID = re.compile(r"sg-(?:[0-9a-f]{8}|[0-9a-f]{17})")


class NotDeleted(RuntimeError):
    """삭제를 시작하기 전에 멈췄다. 문구에 계정 번호·External ID·ARN을 싣지 않는다."""


@dataclass(frozen=True)
class DeleteRequest:
    target: CheckTarget
    region: str
    group_id: str
    plan_id: str
    owner_id: str = field(repr=False)


def load_request(*, config_path: Path, env: Mapping[str, str], group_id: str, plan_id: str, owner_id: str) -> DeleteRequest:
    """설정과 인자를 검사한다. AWS를 부르지 않는다."""
    target, region = load_approved_target(config_path, env)
    if not _GROUP_ID.fullmatch(group_id):
        raise CheckConfigError("--group은 보안 그룹 ID(sg-…) 하나여야 한다")
    if not PLAN_ID_PATTERN.fullmatch(plan_id):
        raise CheckConfigError("--plan은 plan-으로 시작하는 계획 ID여야 한다")
    if owner_id not in target.issued_owner_ids:
        raise CheckConfigError("--owner가 연결 설정의 issued_owner_ids에 없다 — 서비스가 발급한 만든 사람 ID만 쓴다")
    return DeleteRequest(target, region, group_id, plan_id, owner_id)


# ---- 브로커 자격의 출처 ----

_METHODS = {                                              # 프로파일이 자격을 얻는 방식과 그 설정. 둘 이상이면 SDK가 무엇을 고를지 여기서 장담하지 않는다
    "stored_key": ("aws_access_key_id", "aws_secret_access_key", "aws_session_token"),
    "role": ("role_arn", "source_profile", "credential_source", "web_identity_token_file"),
    "sso": ("sso_session", "sso_start_url", "sso_region", "sso_account_id", "sso_role_name"),
    "login": ("login_session",),
    "process": ("credential_process",),
}


_PASSED_ON = ("region", "mfa_serial", "role_session_name", "duration_seconds", "external_id")   # 자격의 출처를 바꾸지 않아 사본에 같이 옮기는 설정
Settings = dict[str, dict[str, str]]


@dataclass(frozen=True)
class CheckedSettings:
    """검사를 통과한 프로파일들과 그 로그인 설정. 여기 없는 것은 자격을 얻을 때 쓰지 않는다."""
    profiles: Settings
    sso_sessions: Settings


def require_keyless_profile(profile: str) -> CheckedSettings:
    """프로파일의 자격이 로그인(`aws login`·SSO)에서 시작할 때만 검사한 설정을 준다. 맡은 역할의 이름만으로는 장기 키로 맡았는지 알 수 없다.
    AWS를 부르지 않고 AWS 설정 파일만 읽는다. 첫 프로파일은 역할을 맡는 것이어야 한다(아니면 SDK가 서버·컨테이너 자격까지 찾는다)."""
    try:
        config = BotocoreSession().full_config
    except BotoCoreError as exc:
        raise CheckConfigError(f"AWS 설정 파일을 읽지 못했다({type(exc).__name__})") from None
    profiles, sso_sessions = config.get("profiles", {}), config.get("sso_sessions", {})
    name, seen = profile, {}                              # type: str | None, Settings
    while name is not None and name in profiles and name not in seen:
        settings = profiles[name]
        methods = [method for method, keys in _METHODS.items() if any(key in settings for key in keys)]
        if "stored_key" in methods:
            raise CheckConfigError(f"{ENV_BROKER_PROFILE}가 파일에 저장된 키에서 시작한다 — 로그인(aws login·SSO)한 프로파일을 원본으로 쓴다")
        if len(methods) != 1 or (not seen and methods != ["role"]):
            break
        seen[name] = _kept(settings, (*_METHODS[methods[0]], *_PASSED_ON))
        if _signs_in(methods[0], settings, sso_sessions):
            used = settings.get("sso_session")
            return CheckedSettings(seen, {used: _kept(sso_sessions[used], ("sso_start_url", "sso_region", "sso_registration_scopes"))} if used else {})
        name = _next_profile(methods[0], settings)
    raise CheckConfigError(f"{ENV_BROKER_PROFILE}가 로그인(aws login·SSO)에서 시작하는지 확인하지 못했다 — 역할 프로파일의 원본마다 방식 하나만, 빠짐없이 적는다")


def _signs_in(method: str, settings: Mapping[str, Any], sso_sessions: Mapping[str, Any]) -> bool:
    """로그인에 필요한 설정이 모두 있는가. 하나라도 모자라면 SDK는 말없이 다른 방식으로 넘어갈 수 있다."""
    if method == "login":
        return bool(settings["login_session"])
    if method != "sso":
        return False
    where = sso_sessions.get(settings["sso_session"], {}) if "sso_session" in settings else settings
    return all(settings.get(key) for key in ("sso_account_id", "sso_role_name")) and all(where.get(key) for key in ("sso_start_url", "sso_region"))


def _next_profile(method: str, settings: Mapping[str, Any]) -> str | None:
    """자격을 넘겨주는 다음 프로파일. 환경 변수나 토큰 파일에서 시작하는 역할은 출처를 따라갈 수 없다."""
    if method == "process":
        return _exported_profile(settings["credential_process"])
    if method == "role" and settings.get("role_arn") and not {"credential_source", "web_identity_token_file"} & set(settings):
        return settings.get("source_profile")
    return None


def _kept(settings: Mapping[str, Any], keys: tuple[str, ...]) -> dict[str, str]:
    return {key: settings[key] for key in keys if key in settings}


def _config_text(checked: CheckedSettings, path: Path) -> str:
    """검사한 설정만 담은 AWS 설정 파일. `aws` 명령은 따로 도는 프로그램이라, 그 명령에도 이 파일(`path`)만 읽으라고 적는다."""
    lines = []
    for kind, sections in (("profile", checked.profiles), ("sso-session", checked.sso_sessions)):
        for name, settings in sections.items():
            lines += [f"[{kind} {shlex.quote(name)}]", *(f"{key} = {_only_reading(path, value) if key == 'credential_process' else value}" for key, value in settings.items())]
    return "\n".join([*lines, ""])


def _only_reading(path: Path, command: str) -> str:
    source = shlex.quote(str(_exported_profile(command)))
    return f"env AWS_CONFIG_FILE={shlex.quote(str(path))} AWS_SHARED_CREDENTIALS_FILE={os.devnull} aws configure export-credentials --profile {source} --format process"


def _pinned_session(checked: CheckedSettings, folder: Path) -> BotocoreSession:
    """검사한 설정의 사본만 읽는 SDK 세션. 검사 뒤에 원래 파일이 바뀌어도 다른 자격을 고르지 않는다. `folder`는 실행이 끝날 때까지 있어야 한다."""
    path = folder / "aws-config"
    path.write_text(_config_text(checked, path), encoding="utf-8")
    session = BotocoreSession()
    session.set_config_variable("config_file", str(path))
    session.set_config_variable("credentials_file", os.devnull)
    copied = session.full_config
    without_command = lambda profiles: {name: {k: v for k, v in s.items() if k != "credential_process"} for name, s in profiles.items()}
    if without_command(copied.get("profiles", {})) != without_command(checked.profiles) or copied.get("sso_sessions", {}) != checked.sso_sessions:
        raise CheckConfigError("검사한 설정을 그대로 옮기지 못했다 — 프로파일 이름과 값을 단순하게 적는다")
    return session


def _exported_profile(command: Any) -> str | None:
    """`aws configure export-credentials --profile <이름> [--format process]`일 때만 그 이름. 다른 명령이 내는 자격은 출처를 알 수 없다."""
    try:
        words = shlex.split(command or "")
    except ValueError:
        return None
    if len(words) in (5, 7) and words[:4] == ["aws", "configure", "export-credentials", "--profile"] and words[5:] in ([], ["--format", "process"]):
        return words[4]
    return None


# ---- 클라우드 ----

class _RoleClouds:
    """역할마다 어댑터를 만들고, AWS로 **보낸** 요청을 (역할, 동작)으로 `sent`에 남긴다. SDK가 스스로 다시 보낸 것도 하나씩 센다."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self._reader: Boto3Cloud | None = None

    def __call__(self, session: AwsSession) -> Boto3Cloud:
        role = "delete" if str(session.role_arn).endswith("delete") else "read"

        def record(event_name: str, **_: Any) -> None:
            self.sent.append((role, event_name.rsplit(".", 1)[-1]))
        session.session.events.register("before-send.*.*", record)
        cloud = Boto3Cloud(session.region, session=session.session)
        if role == "delete":                              # 일시 오류에 같은 삭제를 다시 보내지 않는다 — 결과를 모르면 모른다고 남긴다
            cloud.ec2 = session.session.client("ec2", config=Config(retries={"total_max_attempts": 1, "mode": "standard"}))
        else:
            self._reader = cloud
        return cloud

    def default_groups(self, plan_id: str) -> list[str]:
        """이 계획의 태그가 붙은 기본 보안 그룹. 제품의 목록은 삭제 후보에서 빼려고 기본 그룹을 숨기므로 따로 읽는다."""
        if self._reader is None:
            raise CloudUnavailable("no_read_session")
        wanted = [{"Name": "group-name", "Values": ["default"]}, {"Name": "tag:provision-id", "Values": [plan_id]}]
        try:
            pages = self._reader.ec2.get_paginator("describe_security_groups").paginate(Filters=wanted)
            return [group["GroupId"] for page in pages for group in page["SecurityGroups"]]
        except (BotoCoreError, ClientError) as exc:
            raise CloudUnavailable(type(exc).__name__) from None


def _open_cloud(request: DeleteRequest, sts: Any, store_path: Path, clouds: _RoleClouds, now: Callable[[], datetime]) -> OrgCloud:
    """이 실행만 쓰는 연결 저장소를 만들고 제품의 기관 세션을 연다."""
    account = request.target.account
    store = OrgStore(store_path)
    store.init()
    store.connect(account.org_ref, account.account_id, account.tag_prefix, account.external_id, account.template_version, request.region)
    store.set_member(account.org_ref, OPERATOR, "admin", True)
    store.add_plan(account.org_ref, request.plan_id)
    binding = store.binding(OPERATOR, account.org_ref, account.account_id, request.plan_id)
    return OrgCloud(binding, plan_id=request.plan_id, region=request.region, resolve_plan=store.binding,
                    plan_owner=lambda _org, _plan: request.owner_id, hold_connection=lambda held, plan: store.lease(held, plan, lambda: True),
                    sts=sts, session_name=SESSION_NAME, cloud_factory=clouds, now=now)


def _in_plan(cloud: Any, clouds: _RoleClouds, request: DeleteRequest) -> list[str]:
    """이 계획의 태그가 붙었거나 대상 자신인 자원의 ID."""
    listed = [r.id for r in cloud.list_inventory(list(KINDS)) if r.id == request.group_id or r.tags.get("provision-id") == request.plan_id]
    return [*listed, *clouds.default_groups(request.plan_id)]


# ---- 단계 ----

def _review(cloud: Any, clouds: _RoleClouds, request: DeleteRequest) -> Any:
    """지워도 되는 대상인지 보고 돌려준다. 하나라도 어긋나면 승인을 묻지 않는다."""
    try:
        group = cloud.get(request.group_id)
    except NotFound:
        raise NotDeleted("대상 보안 그룹이 이 리전에 없다") from None
    wanted = {"env": "test", "provision-id": request.plan_id, request.target.account.owner_tag_key: request.owner_id}
    wrong = sorted(key for key, value in wanted.items() if group.tags.get(key) != value)
    if wrong:
        raise NotDeleted(f"대상의 태그가 없거나 다르다: {', '.join(wrong)}")
    if group.tags.get("keep") == "true":
        raise NotDeleted("대상에 보존 표시(keep=true)가 있다")
    users = cloud.security_group_users(group.id)
    if users:
        raise NotDeleted(f"빈 보안 그룹이 아니다 — 쓰는 곳 {len(users)}개")
    others = [rid for rid in _in_plan(cloud, clouds, request) if rid != group.id]
    if others:
        raise NotDeleted(f"같은 계획의 다른 자원이 {len(others)}개 있다 — 대상 하나만 둔 계획으로 시험한다")
    return group


def _approve(group: Any, request: DeleteRequest, cloud: OrgCloud, audit: FileAuditLog, *, ask: Callable[[str], str], now: Callable[[], datetime]) -> Approval:
    """사람이 그룹 ID를 그대로 입력해야 승인이다. 승인은 방금 보여 준 태그와 지금 연결에 묶인다."""
    request_id = f"req-{uuid.uuid4().hex}"
    audit.append("owner_asked", request_id=request_id, resource_id=group.id, code="delete")
    try:
        typed = ask(f"지울 대상: 보안 그룹 {group.id} (계획 {request.plan_id}, 쓰는 곳 0개)\n되돌릴 수 없다. 지우려면 그룹 ID를 그대로 입력한다: ")
    except EOFError:
        typed = ""
    if typed.strip() != group.id:
        audit.append("denied", request_id=request_id, resource_id=group.id, actor=OPERATOR, code="owner_deny")
        raise NotDeleted("그룹 ID가 입력되지 않아 승인하지 않은 것으로 본다")
    issued = now()
    approval = Approval(request_id, group.id, "delete", OPERATOR, issued, issued + APPROVAL_TTL, cloud.policy_version(POLICY_VERSION),
                        target_tag_digest=tag_digest(group))
    audit.append("approval_issued", request_id=request_id, resource_id=group.id, actor=OPERATOR, code="delete")
    return approval


def _count_leftovers(cloud: Any, clouds: _RoleClouds, request: DeleteRequest, *, attempts: int, sleep: Callable[[float], None]) -> int | None:
    """남은 자원 수. 0이 될 때까지 몇 번 다시 읽고, 마지막 조회가 실패하면 None(모름)이다 — 읽지 못한 것은 0이 아니다."""
    left: int | None = None
    for attempt in range(attempts):
        if attempt:
            sleep(SETTLE_SECONDS)
        try:
            left = len(_in_plan(cloud, clouds, request))
        except CloudError:
            left = None
        if left == 0:
            break
    return left


def _verdict(result: ExecResult, deletes: int, left: int | None) -> tuple[bool, str]:
    code = result.decision.code if result.decision is not None else ""
    if result.status == "UNKNOWN":
        return False, f"결과 불명({code})"
    if result.status != "EXECUTED":
        return False, f"불합격({result.status} — {code})"
    if deletes != 1:
        return False, f"불합격(삭제 호출 {deletes}회)"
    if left is None:
        return False, "불합격(잔여를 확인하지 못함)"
    return (True, "합격") if left == 0 else (False, f"불합격(잔여 {left}개)")


# ---- 기록 ----

def _document(request: DeleteRequest, *, started: datetime, status: str, body: list[str]) -> str:
    """결과 파일 본문. 가릴 값은 마지막에 한 번 더 바꾼다."""
    account = request.target.account
    text = "\n".join([
        "# 기관 계정의 승인 삭제 1회 — 실제 AWS", "",
        f"시작 {started:%Y-%m-%d %H:%M:%S} UTC · 리전 {request.region} · 템플릿 {account.template_version} · 대상 보안 그룹 1개", "",
        "계정 번호·External ID·ARN·그룹 ID 전체·만든 사람 ID는 적지 않는다.", "",
        f"## 결과: {status}", "", *body, ""])
    for secret, shown in ((account.external_id, "<EXTERNAL_ID>"), (request.owner_id, "<OWNER>"), (request.group_id, f"sg-…{request.group_id[-4:]}")):
        text = text.replace(secret, shown)
    return re.sub(r"[0-9]{12}", "<ACCT>", text)


def _calls_table(sent: list[tuple[str, str]]) -> list[str]:
    counted = {call: sent.count(call) for call in sent}
    return ["", "| 역할 | 보낸 AWS 요청 | 횟수 |", "|---|---|---|", *(f"| {role} | {name} | {n} |" for (role, name), n in counted.items())]


def _reason(exc: BaseException) -> str:
    """보여도 되는 문구만 싣는다. 다른 예외의 문구에는 무엇이 들었는지 모른다."""
    return str(exc) if isinstance(exc, (NotDeleted, CheckConfigError, ServiceIdentityError, AccessDenied)) else type(exc).__name__


def _state_path(state_dir: Path, account_id: str, region: str) -> Path:
    """계정·리전마다 따로 두는 기록 폴더. 다른 계정의 의도를 이 계정에서 찾아 「사라졌다」로 확정하지 않게 한다."""
    return Path(state_dir) / hashlib.sha256(f"{account_id}/{region}".encode()).hexdigest()[:16]


def _register_plan(state: Path, plan_id: str) -> None:
    """계획을 이 기록 폴더에 묶는다. 파일 자신의 번호(inode)를 적어, 폴더를 다른 곳에 복사한 것과 원래 것을 구분한다."""
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / f"{plan_id}.plan").open("x", encoding="utf-8") as made:
        made.write(str(os.fstat(made.fileno()).st_ino))


def _registered(state: Path, plan_id: str) -> bool:
    try:
        with (state / f"{plan_id}.plan").open(encoding="utf-8") as made:
            return made.read() == str(os.fstat(made.fileno()).st_ino)
    except (OSError, ValueError):
        return False


# ---- 실행 ----

def new_plan(*, config_path: Path, env: Mapping[str, str], state_dir: Path, say: Callable[[str], None] = print) -> int:
    """이 컴퓨터에서만 지울 수 있는 계획 ID를 만든다. AWS를 부르지 않는다."""
    target, region = load_approved_target(config_path, env)
    plan_id = f"plan-stage2-{secrets.token_hex(8)}"
    _register_plan(_state_path(state_dir, target.account.account_id, region), plan_id)
    say(f"계획 {plan_id} — 이 컴퓨터에서만 지울 수 있다. 지난 실행(다른 컴퓨터 포함)의 결과가 모두 확정된 뒤에 브로커 정책의 계획 ID를 이 값으로 바꾼다")
    return 0


def run(*, config_path: Path, env: Mapping[str, str], group_id: str, plan_id: str, owner_id: str, approve: bool, dry_run: bool, out_dir: Path,
        state_dir: Path, session_factory: Callable[..., Any] = boto3.Session, ask: Callable[[str], str] = input,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), sleep: Callable[[float], None] = time.sleep,
        say: Callable[[str], None] = print) -> int:
    """설정·자격 출처 검사 → 계획 확인 → (dry-run이면 끝) → 실행 승인 → 실행 잠금 → **시작 기록** → 브로커 확인 → 지난 의도 확정 → 조회 → 그룹 ID 입력 → 삭제 → 잔여 확인 → 완료 기록."""
    request = load_request(config_path=config_path, env=env, group_id=group_id, plan_id=plan_id, owner_id=owner_id)
    profile = env.get(ENV_BROKER_PROFILE)
    if not profile:
        raise CheckConfigError(f"{ENV_BROKER_PROFILE}가 필요하다 — 기본 AWS 자격으로는 실행하지 않는다")
    checked = require_keyless_profile(profile)
    state = _state_path(state_dir, request.target.account.account_id, request.region)
    if not _registered(state, request.plan_id):
        raise CheckConfigError("이 컴퓨터에서 만든 계획이 아니다 — 계획을 만든(--new-plan) 컴퓨터에서 실행한다. 여기서는 지난 삭제의 결과를 알 수 없다")
    if dry_run:
        say(f"설정 검사 통과(AWS 호출 없음): 리전 {request.region}, 템플릿 {request.target.account.template_version}, 대상 보안 그룹 1개")
        return 0
    if not (approve or env.get(ENV_ALLOW_ORG_DELETE) == "1"):
        raise RealCallNotApproved(f"실제 AWS에서 자원을 지운다 — 소유자의 명시 승인(DEC-006) 뒤 {ENV_ALLOW_ORG_DELETE}=1(또는 --approve)로 실행한다")
    claims = entry_claims()
    lock = acquire_run_lock(state / "run.lock")           # 지난 의도 확정부터 결과 기록까지 — 겹치면 앞 실행의 결과를 모른 채 다른 그룹을 지울 수 있다
    if lock is None:
        raise CheckConfigError("같은 계정·리전에서 이 시험이 이미 실행 중이다 — 끝난 뒤 다시 실행한다")
    try:
        return _run_locked(request, profile=profile, claims=claims, state=state, out_dir=out_dir,
                           session_factory=session_factory, checked=checked, ask=ask, now=now, sleep=sleep, say=say)
    finally:
        lock.release()


def _run_locked(request: DeleteRequest, *, profile: str, claims: Any, state: Path, out_dir: Path, session_factory: Callable[..., Any],
                checked: CheckedSettings, ask: Callable[[str], str], now: Callable[[], datetime], sleep: Callable[[float], None], say: Callable[[str], None]) -> int:
    """실행 잠금을 쥔 채 도는 부분. 시작 기록부터는 멈춰도 예외 대신 「중단」으로 남긴다."""
    audit = FileAuditLog(state / "audit.jsonl", now)
    intents, ledger = DurableIntentLog(state / "intents.json"), Ledger()

    started, clouds, body = now(), _RoleClouds(), []      # type: datetime, _RoleClouds, list[str]
    document = lambda status, lines: _document(request, started=started, status=status, body=lines)
    path = _create(Path(out_dir), f"l2_org_delete_{request.region}_{started:%Y%m%dT%H%M%SZ}",
                   document("시작함 — 끝나지 않음", ["이 문구가 남아 있으면 끝나기 전에 멈춘 것이다. 삭제 호출이 있었을 수 있다 — 콘솔에서 대상을 확인한다."]))
    try:
        with tempfile.TemporaryDirectory(prefix="cpc-org-delete-") as private:
            pinned = partial(session_factory, botocore_session=_pinned_session(checked, Path(private)))
            sts = _broker_sts(pinned, profile, request.region, request.target.broker_principal_arn)
            cloud = _open_cloud(request, sts, Path(private) / "org.db", clouds, now)
            if UNRESOLVED_RESULTS & set(resume(cloud, ledger, intents, audit=audit).values()):
                raise NotDeleted("지난 실행의 삭제 결과를 아직 모른다 — 콘솔과 CloudTrail에서 확인하고, 기록 폴더는 지우지 않는다")
            group = _review(cloud, clouds, request)
            body.append("- 조회: 대상 1개, 태그 일치, 쓰는 곳 0개, 같은 계획의 다른 자원 0개")
            approval = _approve(group, request, cloud, audit, ask=ask, now=now)
            body.append("- 승인: 그룹 ID를 직접 입력함")
            result = execute_delete(cloud=guard_entry(cloud, claims, f"aws/{request.region}"), ledger=ledger, intents=intents, audit=audit,
                                    dispatch_now=now, verifier=None, approval=approval, resource_id=group.id, action="delete", now=now(),
                                    policy_version=cloud.policy_version(POLICY_VERSION), approvers=frozenset({OPERATOR}),
                                    max_backup_age=timedelta(hours=24))
            deletes = clouds.sent.count(("delete", "DeleteSecurityGroup"))
            body.append(f"- 삭제: {result.status}, 삭제 호출 {deletes}회")
            left = _count_leftovers(cloud, clouds, request, attempts=SETTLE_ATTEMPTS if result.status == "EXECUTED" else 1, sleep=sleep)
            body.append(f"- 잔여({'·'.join(KINDS)}): {'확인하지 못함' if left is None else f'{left}개'}")
            body.append(f"- 감사 기록: {'해시 체인 정상' if not audit.verify() else '해시 체인 이상'}")
    except (Exception, KeyboardInterrupt) as exc:         # Ctrl+C로 멈춰도 어느 기록을 볼지 알린다
        reason = _reason(exc)
        sent = any(role == "delete" for role, _ in clouds.sent)
        after = "삭제 호출이 나갔다 — 콘솔에서 대상을 확인한다" if sent else "삭제 호출은 없었다"
        note = ""
        try:
            _finish(path, document("중단", [*body, f"- 이유: {reason}", f"- {after}", *_calls_table(clouds.sent)]))
        except OSError:
            note = " (중단을 기록하지 못해 시작 기록만 남았다)"
        say(f"중단: {reason} — {after} → {path}{note}")
        return 2
    ok, verdict = _verdict(result, deletes, left)
    try:
        _finish(path, document(verdict, [*body, *_calls_table(clouds.sent)]))
    except OSError as exc:
        say(f"시험은 끝났지만 결과를 기록하지 못했다({type(exc).__name__}): {verdict} — 시작 기록만 남았다: {path}")
        return 2
    say(f"{verdict} → {path}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="기관 AWS 계정에서 승인한 빈 보안 그룹 하나를 지우는 시험(소유자 승인 뒤에만)")
    ap.add_argument("--config", default=None, help=f"연결 설정 파일(저장소 밖). 기본 {ENV_CHECK_FILE} 또는 ~/.config/server-guard/org_check.json")
    ap.add_argument("--group", help="지울 보안 그룹 ID")
    ap.add_argument("--plan", help="그 그룹의 provision-id 태그 값(이 컴퓨터에서 --new-plan으로 만든 것)")
    ap.add_argument("--owner", help="그 그룹의 <접두어>owner 태그 값(issued_owner_ids에 있어야 한다)")
    ap.add_argument("--approve", action="store_true", help=f"{ENV_ALLOW_ORG_DELETE}=1과 같은 실행 승인. 지우기 전의 그룹 ID 입력은 따로 받는다")
    ap.add_argument("--dry-run", action="store_true", help="AWS를 부르지 않고 설정만 검사한다")
    ap.add_argument("--new-plan", action="store_true", help="계획 ID를 하나 만들고 끝낸다(AWS 호출 없음). 다른 인자는 --config만 같이 쓴다")
    args = ap.parse_args(argv)
    target = (args.group, args.plan, args.owner)
    if args.new_plan and (any(value is not None for value in target) or args.approve or args.dry_run):
        ap.error("--new-plan은 삭제 인자와 함께 쓰지 않는다")
    if not args.new_plan and None in target:
        ap.error("--group, --plan, --owner가 모두 필요하다")
    private = Path.home() / ".config/server-guard"
    config_path, state_dir = Path(args.config or os.environ.get(ENV_CHECK_FILE) or private / "org_check.json"), private / "org_delete"
    try:
        if args.new_plan:
            return new_plan(config_path=config_path, env=os.environ, state_dir=state_dir)
        return run(config_path=config_path, env=os.environ, group_id=args.group, plan_id=args.plan, owner_id=args.owner, approve=args.approve,
                   dry_run=args.dry_run, out_dir=Path("results"), state_dir=state_dir)
    except (CheckConfigError, ClaimConfigError, OrgAwsError, RealCallNotApproved, SessionConfigError) as exc:
        print(f"지우지 않았다: {exc}")
        return 2
    except Exception as exc:   # 시작 기록을 만들기 전의 오류라 AWS를 부르지 않았다. 문구에 무엇이 들었는지 몰라 종류만 보인다
        print(f"시작하지 못했다: {type(exc).__name__} — AWS를 부르지 않았다")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
