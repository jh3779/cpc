"""기관 AWS 계정 연결 점검을 **실제 AWS**에 돌리는 실행기(`org_aws.check_connection`, D-137 ①). 읽기 전용이다.

부르는 것: 브로커 프로파일의 `sts:GetCallerIdentity`, 기관 **읽기 역할** `sts:AssumeRole`(External ID), 그 세션의 IAM 조회(Get·List)와 태그 조회.
삭제·태그 역할은 맡지 않고 아무것도 만들거나 바꾸지 않는다. **실제 호출은 소유자의 명시 승인 뒤에만** 한다(DEC-006).

준비(사람이 콘솔·로컬에서 한다 — 이 실행기는 만들지 않는다):
1. 브로커 역할: 템플릿은 **특정 역할의 ARN**만 받는다. 그 역할에는 기관 계정의 `<접두어>*` 역할에 대한 `sts:AssumeRole` 허용이 필요하다.
2. External ID: `python -c "from server_guard.org_aws import new_external_id; print(new_external_id())"`
3. 기관(시험) 계정에서 `docs/02_technical-design/policies/CFN템플릿-기관설정-v02.json`으로 스택을 만든다(ExternalId·TagPrefix·BrokerPrincipalArn).
4. 브로커 역할을 맡는 AWS 프로파일을 만든다(`role_arn`·`source_profile`, MFA를 요구하면 `mfa_serial` — 코드는 boto3가 실행 때 묻는다).
5. `org_check.example.json`을 **저장소 밖**(기본 `~/.config/server-guard/org_check.json`)에 복사해 채운다. `issued_owner_ids`는 첫 연결이면 빈 목록이다.

실행(`code/server_guard`에서):
    export SERVER_GUARD_REGION=ap-southeast-2 SERVER_GUARD_ACCOUNT_ID=<기관 계정 번호> SERVER_GUARD_BROKER_PROFILE=<브로커 프로파일>
    PYTHONPATH=src python -m server_guard.l2_org_check --dry-run     # AWS 호출 없이 설정만 검사
    PYTHONPATH=src python -m server_guard.l2_org_check --approve     # 실제 점검

결과: `results/l2_org_check_<리전>_<UTC>.md`(계정 번호·External ID·ARN을 적지 않는다). 종료 코드 0 합격 · 1 어긋남 · 2 설정 문제.
시험 계정에 `env` 같은 감시 태그가 붙은 자원이 남아 있고 `<접두어>owner`가 없으면 `tag_key_conflict`로 불합격이 나오는 것이 정상이다(D-117 ②).
"""
from __future__ import annotations

import argparse
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import APPROVED_REGIONS, ENV_ACCOUNT, RealCallNotApproved, SessionConfigError, resolve_region
from .org_aws import REPO_ROOT, ConnectionCheck, OrgAwsError, OrgCloudAccount, check_connection

ENV_ALLOW_ORG_CHECK = "SERVER_GUARD_ALLOW_ORG_CHECK"   # 이 점검의 승인 표시 — 다른 시험의 승인 표시로는 열리지 않는다
ENV_BROKER_PROFILE = "SERVER_GUARD_BROKER_PROFILE"     # 브로커 역할을 맡는 프로파일 — 비면 기본 자격으로 넘어가지 않고 멈춘다
ENV_CHECK_FILE = "SERVER_GUARD_ORG_CHECK_FILE"
SESSION_NAME = "cpc-org-check"

_ACCOUNT_FIELDS = ("org_ref", "account_id", "tag_prefix", "external_id", "read_role_arn", "delete_role_arn", "tag_role_arn", "template_version")
_FIELDS = frozenset(_ACCOUNT_FIELDS) | {"broker_principal_arn", "issued_owner_ids"}
_BROKER_ROLE = re.compile(r"arn:aws:iam::(?P<account>[0-9]{12}):role/(?:[A-Za-z0-9+=,.@_-]+/)*(?P<name>[A-Za-z0-9+=,.@_-]{1,64})")


class CheckConfigError(ValueError):
    """실행 설정이 틀렸다. 메시지에 계정 번호·External ID·ARN 값을 싣지 않는다."""


@dataclass(frozen=True)
class CheckTarget:
    account: OrgCloudAccount
    broker_principal_arn: str = field(repr=False)
    issued_owner_ids: frozenset[str] = field(repr=False)


def load_target(path: Path) -> CheckTarget:
    """저장소 밖 설정 파일을 읽는다. 키가 모자라거나 더 있으면 거부한다(빠뜨린 값이 기본값으로 넓어지지 않게)."""
    path = Path(path).expanduser()
    if path.resolve().is_relative_to(REPO_ROOT):
        raise CheckConfigError("설정 파일은 저장소 밖에 둔다(계정 번호·External ID가 들어간다)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise CheckConfigError(f"설정 파일을 읽지 못했다({ENV_CHECK_FILE} 또는 --config)") from None
    except ValueError:
        raise CheckConfigError("설정 파일이 JSON이 아니다") from None
    if not isinstance(data, dict):
        raise CheckConfigError("설정 파일은 JSON 객체여야 한다")
    missing, extra = _FIELDS - set(data), set(data) - _FIELDS
    if missing or extra:
        raise CheckConfigError(f"설정 파일의 키가 다르다 — 빠짐: {sorted(missing) or '없음'}, 모르는 키 {len(extra)}개")
    broker = data["broker_principal_arn"]
    if not isinstance(broker, str) or not _BROKER_ROLE.fullmatch(broker):
        raise CheckConfigError("브로커 신원은 IAM 역할 ARN이어야 한다(템플릿이 역할 ARN만 받는다)")
    owners = data["issued_owner_ids"]
    if not isinstance(owners, list) or not all(isinstance(o, str) for o in owners):
        raise CheckConfigError("issued_owner_ids는 문자열 목록이어야 한다(첫 연결은 빈 목록)")
    return CheckTarget(OrgCloudAccount(**{k: data[k] for k in _ACCOUNT_FIELDS}), broker, frozenset(owners))


def _broker_sts(session_factory: Callable[..., Any], profile: str, region: str, broker_principal_arn: str) -> Any:
    """브로커 프로파일의 STS 클라이언트. 호출자가 설정의 브로커 역할이 아니면(관리자 사용자·다른 역할) 돌려주지 않는다."""
    try:
        sts = session_factory(profile_name=profile, region_name=region).client("sts")
        caller = str(sts.get_caller_identity().get("Arn", ""))
    except ClientError as exc:
        raise CheckConfigError(f"브로커 신원을 확인하지 못했다: {exc.response.get('Error', {}).get('Code', 'unknown')}") from None
    except BotoCoreError as exc:
        raise CheckConfigError(f"브로커 신원을 확인하지 못했다: {type(exc).__name__}") from None
    broker = _BROKER_ROLE.fullmatch(broker_principal_arn)
    expected = rf"arn:aws:sts::{broker['account']}:assumed-role/{re.escape(broker['name'])}/[A-Za-z0-9+=,.@_-]+"
    if not re.fullmatch(expected, caller):
        raise CheckConfigError(f"{ENV_BROKER_PROFILE}의 호출자가 설정의 브로커 역할이 아니다 — 점검하지 않는다")
    return sts


def _report(target: CheckTarget, result: ConnectionCheck, *, region: str, now: datetime) -> str:
    account = target.account
    lines = [
        "# 기관 연결 점검 — 실제 AWS (읽기 전용)", "",
        f"실행 {now:%Y-%m-%d %H:%M:%S} UTC · 리전 {region} · 템플릿 {account.template_version} · 태그 접두어 {account.tag_prefix} · "
        f"발급 owner ID {len(target.issued_owner_ids)}개", "",
        "계정 번호·External ID·ARN은 적지 않는다.", "",
        f"## 결과: {'합격' if result.ok else '불합격'}", "",
        f"- 조회한 역할: {', '.join(result.checked_roles) or '없음'}",
        f"- 태그 키 충돌 검사: {'끝까지 함' if result.tags_checked else '끝까지 하지 못함'}",
    ]
    if result.findings:
        lines += ["", "| 코드 | 역할 | 내용 |", "|---|---|---|"]
        lines += [f"| `{f.code}` | {f.purpose or '-'} | {f.detail.replace('|', '/')} |" for f in result.findings]
    lines += ["", "## 이 점검이 확인하지 않는 것", "",
              "- 삭제·태그 역할을 실제로 맡아 보기, IAM이 정책을 그렇게 평가하는지(허용·거부 시험)",
              "- 다른 리전의 태그, 서비스 제어 정책 등 계정 밖 정책, 권한 경계", ""]
    text = "\n".join(lines).replace(account.external_id, "<EXTERNAL_ID>")
    return re.sub(r"[0-9]{12}", "<ACCT>", text)


def _write_new(out_dir: Path, stem: str, text: str) -> Path:
    """이전 결과를 덮어쓰지 않는다 — 같은 이름이 있으면 번호를 붙인다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        path = out_dir / (f"{stem}.md" if number == 1 else f"{stem}_{number}.md")
        try:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(text)
            return path
        except FileExistsError:
            number += 1


def run(*, config_path: Path, env: Mapping[str, str], approve: bool, dry_run: bool, out_dir: Path,
        session_factory: Callable[..., Any] = boto3.Session, checker: Callable[..., ConnectionCheck] = check_connection,
        now: datetime | None = None, say: Callable[[str], None] = print) -> int:
    """설정 검사 → (dry-run이면 끝) → 승인 → 브로커 신원 확인 → 점검 → 결과 기록. 앞 단계가 어긋나면 뒤를 부르지 않는다."""
    target = load_target(config_path)
    region = resolve_region(env=env)
    if region not in APPROVED_REGIONS:
        raise CheckConfigError(f"승인한 리전({', '.join(sorted(APPROVED_REGIONS))})이 아니다 — SERVER_GUARD_REGION을 확인한다")
    if env.get(ENV_ACCOUNT) != target.account.account_id:     # 설정 파일과 따로 고정 — 다른 계정의 연결 기록을 잘못 복사한 경우를 막는다
        raise CheckConfigError(f"{ENV_ACCOUNT}(점검을 승인한 계정 번호)가 없거나 설정 파일의 계정과 다르다")
    if dry_run:
        say(f"설정 검사 통과(AWS 호출 없음): 리전 {region}, 템플릿 {target.account.template_version}, "
            f"접두어 {target.account.tag_prefix}, 발급 owner ID {len(target.issued_owner_ids)}개")
        return 0
    if not (approve or env.get(ENV_ALLOW_ORG_CHECK) == "1"):
        raise RealCallNotApproved(f"실제 AWS(읽기 전용) 호출이다 — 소유자의 명시 승인(DEC-006) 뒤 {ENV_ALLOW_ORG_CHECK}=1(또는 --approve)로 실행한다")
    profile = env.get(ENV_BROKER_PROFILE)
    if not profile:
        raise CheckConfigError(f"{ENV_BROKER_PROFILE}가 필요하다 — 기본 AWS 자격으로는 실행하지 않는다")
    sts = _broker_sts(session_factory, profile, region, target.broker_principal_arn)
    result = checker(target.account, sts=sts, broker_principal_arn=target.broker_principal_arn, session_name=SESSION_NAME,
                     region=region, issued_owner_ids=target.issued_owner_ids)
    now = now or datetime.now(timezone.utc)
    path = _write_new(Path(out_dir), f"l2_org_check_{region}_{now:%Y%m%dT%H%M%SZ}", _report(target, result, region=region, now=now))
    codes = ", ".join(sorted({f.code for f in result.findings}))
    say(f"{'합격' if result.ok else '불합격'}{f' ({codes})' if codes else ''} → {path}")
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="기관 AWS 계정 연결 점검(읽기 전용, 소유자 승인 뒤에만)")
    ap.add_argument("--config", default=None, help=f"연결 설정 파일(저장소 밖). 기본 {ENV_CHECK_FILE} 또는 ~/.config/server-guard/org_check.json")
    ap.add_argument("--approve", action="store_true", help=f"{ENV_ALLOW_ORG_CHECK}=1과 같은 승인 표시")
    ap.add_argument("--dry-run", action="store_true", help="AWS를 부르지 않고 설정만 검사한다")
    args = ap.parse_args(argv)
    config = args.config or os.environ.get(ENV_CHECK_FILE) or Path.home() / ".config/server-guard/org_check.json"
    try:
        return run(config_path=Path(config), env=os.environ, approve=args.approve, dry_run=args.dry_run, out_dir=Path("results"))
    except (CheckConfigError, OrgAwsError, RealCallNotApproved, SessionConfigError) as exc:
        print(f"점검하지 않았다: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
