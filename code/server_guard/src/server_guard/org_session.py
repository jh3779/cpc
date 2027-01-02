"""등록된 기관 연결로만 조회하고 삭제하는 클라우드(WBS 1.1.2, D-117 ①·D-137 ⑥). 서버·명령줄에는 아직 연결하지 않았다.

`OrgCloud`는 기존 게이트·실행기가 쓰는 `CloudPort` 자리에 들어간다. 요청 하나(회원·기관·계획·리전)에 묶인다.
- 조회: 읽기 역할로만 한다. 부를 때마다 앞뒤로 소속과 연결을 권한 원본과 대조하고, 어긋나면 결과를 버린다(`org_read_guard.read_once`).
- 삭제: 실행기가 넘긴 재확인 함수가 있어야 한다. 재확인 → 계획·만든 사람 태그 대조 → 삭제 역할 맡기 → 태그 대조 → **연결 붙잡기** →
  연결 대조·재확인 → 시계 확인 → 호출 한 번 → 놓기. 붙잡은 동안의 연결 해제는 저장되지 않고 기다린다(오래 걸리면 해제 쪽이 실패하므로 다시 한다).
  삭제 역할은 요청마다 새로 맡고 보관하지 않는다.
- 승인: 승인을 만들 때와 게이트를 부를 때 모두 `policy_version()`이 준 값을 쓴다. 연결이 바뀌면 값이 달라져 게이트가 옛 승인을 거부한다.
- 백업: 백업 선택 스택을 넘긴 연결에서만 스냅샷을 만들고 잠근다. 스택 점검을 통과해야 하고, 요청마다 백업 역할을 새로 맡는다. 계획·만든 사람 태그는
  부르는 쪽이 아니라 서비스 기록에서 붙인다. 스택이 없으면 백업을 만들 수 없고, 백업이 없는 디스크는 게이트가 보류한다.
- 나머지 쓰기(중지·시작·태그·생성·복원 검사·보존 기간)는 거부한다. 기관 템플릿의 역할에 그 권한이 없거나 별도 승인 흐름이 없다.

호출 **전의** 실패는 모두 `NotPermitted`(아무 일도 없었다)이다. 삭제·백업·잠금을 부른 뒤의 오류 가운데 실행기가 모르는 것은 결과 불명으로 넘긴다.
부르는 쪽의 책임: 로그인한 사람을 `ReadBinding.member`에 넣는 것과 승인자의 권한 확인은 여기서 하지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, ContextManager

from .aws_session import SESSION_TAG_KEY
from .org_aws import MIN_SESSION_SECONDS, PLAN_ID_PATTERN, AwsSession, assume_org_role
from .org_backup import BackupStackCheck, OrgBackupStack, assume_backup_role
from .org_read_guard import ReadBinding, read_once, require_consistent, require_session
from .port import METHODS, AccessDenied, ClaimingDeletePort, CloudError, CloudTimeout, CloudUnavailable, NotPermitted, ResourceInUse

# 복원 검사 상태 조회(`restore_check_status`·`db_restore_check_status`)는 끝난 검사의 임시 자원을 지우므로 조회가 아니다.
READS = frozenset({
    "list_inventory", "get", "lookup_events", "access_events", "stop_events", "attach_events", "delete_calls", "recycle_bin_rules",
    "list_snapshots", "list_db_snapshots", "oldest_log_event", "security_group_users", "read_protection",
    "snapshot_lock",
})
_REFUSED_WRITES = frozenset(METHODS) - READS - {"delete", "create_snapshot", "lock_snapshot"}
_NO_TAGS: Mapping[str, str] = {}
_REQUEST_TAG = "cleanup-request-id"                       # `ensure_snapshot`이 스냅샷에 붙이는 요청 ID
_RENEW_BEFORE = timedelta(minutes=1)                      # 읽기 역할은 만료 1분 전부터 새로 맡는다


_log = logging.getLogger(__name__)


def _boto3_cloud(session: AwsSession) -> Any:
    """바꾸는 역할의 요청은 SDK가 다시 보내지 않는다. 응답을 잃은 삭제·스냅샷을 다시 보내면 결과를 잘못 읽거나 유료 백업이 둘 생긴다."""
    from botocore.config import Config

    from .boto3_cloud import Boto3Cloud
    cloud = Boto3Cloud(session.region, session=session.session)
    if not str(session.role_arn).endswith("read"):
        cloud.ec2 = session.session.client("ec2", config=Config(retries={"total_max_attempts": 1, "mode": "standard"}))
    return cloud


@contextmanager
def _nothing_changed_yet() -> Iterator[None]:
    """호출 전의 실패를 「아무 일도 없었다」로 옮긴다. 실행기의 거절은 그대로 넘기고, 원문에는 계정 번호가 있을 수 있어 종류만 남긴다."""
    try:
        yield
    except NotPermitted:
        raise
    except Exception as exc:
        raise NotPermitted(f"호출하기 전에 멈췄다({type(exc).__name__})") from None


@contextmanager
def _outcome_known_to_executor() -> Iterator[None]:
    """바꾸는 호출의 오류 가운데 실행기가 다루지 않는 것을 「반영됐는지 모름」으로 옮긴다. 날것으로 새면 의도만 남고 결과 기록이 빠진다."""
    try:
        yield
    except (CloudTimeout, CloudUnavailable, AccessDenied, NotPermitted, ResourceInUse):
        raise
    except Exception as exc:
        unknown = CloudTimeout(f"unmapped:{type(exc).__name__}")
        request_id = _provider_request_id(exc)
        if request_id:
            unknown.request_id = request_id               # type: ignore[attr-defined]  — 나중에 공급자 호출 기록과 대조한다
        raise unknown from None


def _provider_request_id(exc: Exception) -> str | None:
    """오류에 실린 요청 ID. 응답 모양이 예상과 다르면 없는 것으로 본다 — ID를 못 읽었다고 결과 불명 기록까지 잃으면 안 된다."""
    try:
        found = getattr(exc, "request_id", None) or exc.response["ResponseMetadata"]["RequestId"]  # type: ignore[attr-defined]
    except (AttributeError, KeyError, TypeError):
        return None
    return found if isinstance(found, str) else None


class OrgCloud(ClaimingDeletePort):
    def __init__(self, binding: ReadBinding, *, plan_id: str, region: str, resolve_plan: Callable[[str, str, str, str], ReadBinding | None],
                 plan_owner: Callable[[str, str], str], hold_connection: Callable[[ReadBinding, str], ContextManager[Callable[[], None]]],
                 sts: Any, session_name: str, backup: OrgBackupStack | None = None,
                 check_backup: Callable[[OrgBackupStack], BackupStackCheck] | None = None,
                 cloud_factory: Callable[[AwsSession], Any] = _boto3_cloud, now: Callable[[], datetime] | None = None) -> None:
        """resolve_plan(회원, 기관, 계정, 계획)은 지금 유효한 소속·연결을, plan_owner(기관, 계획)은 서비스가 기록한 만든 사람 ID를 준다.
        hold_connection(연결, 계획)은 `resolve_plan`과 **같은 권한 원본**의 읽기 임대다: 지금도 유효한 연결일 때만 열리고, 열려 있는 동안
        연결 해제·재연결·소속 회수가 저장되지 않아야 한다(`org_access.OrgStore.lease`). 열면서 「아직 붙잡고 있는가」를 확인하는 함수를
        준다 — 잠금이 풀렸거나 연결이 바뀌었으면 예외를 낸다. `sts`는 브로커 자격으로 만든 클라이언트다.
        backup은 이 계정의 백업 선택 스택이고 check_backup은 그 스택을 지금 점검한다(`org_backup.check_backup_stack`). 첫 백업·잠금 전에 한 번 부른다."""
        require_consistent(binding, region)
        if (backup is None) != (check_backup is None) or (backup is not None and backup.account != binding.account):
            raise PermissionError("invalid backup stack")
        if type(plan_id) is not str or not PLAN_ID_PATTERN.fullmatch(plan_id):
            raise PermissionError("invalid plan")
        self._binding, self._plan_id, self._region = binding, plan_id, region
        self._resolve_plan, self._plan_owner, self._hold_connection = resolve_plan, plan_owner, hold_connection
        self._sts, self._session_name, self._cloud_factory = sts, session_name, cloud_factory
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._backup, self._check_backup, self._backup_checked = backup, check_backup, False
        self._unsettled: dict[str, str | None] = {}        # 백업을 요청했지만 만들어졌는지 모르는 볼륨 → 그 요청 ID
        self._reader: tuple[AwsSession, Any] | None = None

    def __getattr__(self, name: str) -> Any:
        if name in READS:
            return partial(self._read, name)
        if name in _REFUSED_WRITES:
            return partial(self._refuse_write, name)
        raise AttributeError(name)

    def _resolve(self, member: str, org: str, account_id: str) -> ReadBinding | None:
        return self._resolve_plan(member, org, account_id, self._plan_id)

    def policy_version(self, base: str) -> str:
        """정책 버전에 이 연결의 지문을 붙인다. 다시 연결하면 External ID와 연결 버전이 새 값이라 지문도 달라진다."""
        b = self._binding
        named = json.dumps([b.org, b.account.account_id, self._region, b.connection_version, b.template, b.account.external_id])
        return f"{base}+{hashlib.sha256(named.encode()).hexdigest()[:32]}"

    # ---- 조회 ----
    def _assume_read(self, account: Any, region: str) -> AwsSession:
        if self._reader is None or self._reader[0].expires_at - self._now() <= _RENEW_BEFORE:
            session = assume_org_role(account, "read", sts=self._sts, session_name=self._session_name, region=region)
            self._reader = (session, self._cloud_factory(session))
        return self._reader[0]

    def _read(self, name: str, *args: Any, **kwargs: Any) -> Any:
        def consume(_session: AwsSession) -> Any:
            return getattr(self._reader[1], name)(*args, **kwargs)
        try:
            return read_once(self._binding, region=self._region, resolve=self._resolve, assume_read=self._assume_read,
                             consume=consume, now=self._now)
        except CloudError:
            raise
        except Exception as exc:                          # 연결 대조·역할 맡기 실패: 게이트가 「읽지 못했다」로 보류하게 한다
            raise AccessDenied(f"기관 연결로 읽지 못했다({type(exc).__name__})") from None

    @staticmethod
    def _refuse_write(name: str, *_args: Any, **_kwargs: Any) -> None:
        raise NotPermitted(f"기관 연결로는 하지 않는 조치다({name})")

    # ---- 삭제 ----
    def delete(self, resource_id: str, kind: str | None = None, *, recheck: Callable[..., None] | None = None) -> None:
        if recheck is None:
            raise NotPermitted("승인을 다시 확인할 수 없는 삭제는 하지 않는다")
        with _nothing_changed_yet():
            recheck()
            owner = self._plan_owner(self._binding.org, self._plan_id)
            self._require_recorded(resource_id, owner)
            account = self._binding.account
            session = assume_org_role(account, "delete", sts=self._sts, session_name=self._session_name, region=self._region,
                                      plan_id=self._plan_id, owner_ref=owner, duration_seconds=MIN_SESSION_SECONDS)
            deleter = self._cloud_factory(session)
            target = self._require_recorded(resource_id, owner)          # 역할을 맡는 동안 태그가 바뀌었을 수 있다
        with self._connection_held() as still_held:
            # 재확인하는 동안의 연결 해제는 임대가 막고, 그사이 임대를 잃었는지는 재확인 뒤에 임대에 직접 묻는다.
            # 바깥의 공용 선점은 마지막 확인(final=True)에서 동결 여부를 다시 본다 — 그 뒤에는 조회를 더하지 않는다.
            with _nothing_changed_yet():
                require_session(self._binding, self._resolve, session, region=self._region, role_arn=account.delete_role_arn, now=self._now)
                recheck()
                still_held()
                recheck(final=True)
            with _outcome_known_to_executor():
                deleter.delete(resource_id, target.kind)  # 방금 확인한 종류로 지운다 — 삭제 역할로는 종류를 다시 조회할 수 없다

    # ---- 백업 ----
    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        """만들어졌는지 모르는 요청은 이 연결에서 다시 보내지 않는다. 막 만든 스냅샷은 목록에 바로 보이지 않을 수 있어, 「안 보인다」는 만들어지지 않았다는 뜻이 아니다.
        그 요청의 스냅샷이 목록에 나타나면 결과를 안 것이다. 같은 요청이면 그 스냅샷을 돌려주고, 다른 요청이면 새로 만든다."""
        if volume_id in self._unsettled:
            lost = self._unsettled[volume_id]
            made = next((s.id for s in self.list_snapshots(volume_id) if lost is not None and s.tags.get(_REQUEST_TAG) == lost), None)
            if made is None:
                raise CloudTimeout("backup_result_unknown")
            del self._unsettled[volume_id]
            if (tags or {}).get(_REQUEST_TAG) == lost:
                return made

        def create(cloud: Any, plan_tags: dict[str, str]) -> str:
            self._unsettled[volume_id] = plan_tags.get(_REQUEST_TAG)
            try:
                snapshot_id = cloud.create_snapshot(volume_id, plan_tags)
            except (AccessDenied, NotPermitted, ResourceInUse):                 # 확실히 거절됐다
                del self._unsettled[volume_id]
                raise
            del self._unsettled[volume_id]
            return snapshot_id
        return self._with_backup_role("create_snapshot", volume_id, "volume", create, tags or {})

    def lock_snapshot(self, snapshot_id: str, days: int) -> None:
        self._with_backup_role("lock_snapshot", snapshot_id, "snapshot", lambda cloud, _tags: cloud.lock_snapshot(snapshot_id, days))

    def _with_backup_role(self, name: str, resource_id: str, kind: str, call: Callable[[Any, dict[str, str]], Any], tags: Mapping[str, str] = _NO_TAGS) -> Any:
        """이 계획의 자원 하나에만 백업 역할로 한 번 부른다. 백업은 원본을 바꾸지 않으므로 승인은 묻지 않는다."""
        if self._backup is None:
            self._refuse_write(name)
        with _nothing_changed_yet():
            owner = self._plan_owner(self._binding.org, self._plan_id)
            if self._require_recorded(resource_id, owner).kind != kind:
                raise NotPermitted(f"{kind}이 아니다")
            plan_tags = {SESSION_TAG_KEY: self._plan_id, self._binding.account.owner_tag_key: owner}
            if any(tags.get(key, value) != value for key, value in plan_tags.items()):
                raise NotPermitted("백업에 다른 계획·만든 사람을 적을 수 없다")
            self._require_checked_stack()
            session = assume_backup_role(self._backup, "backup", plan_id=self._plan_id, owner_ref=owner, sts=self._sts, session_name=self._session_name,
                                         region=self._region, duration_seconds=MIN_SESSION_SECONDS)
            writer = self._cloud_factory(session)
        with self._connection_held() as still_held:
            with _nothing_changed_yet():
                require_session(self._binding, self._resolve, session, region=self._region, role_arn=self._backup.role_arn("backup"), now=self._now)
                still_held()
            with _outcome_known_to_executor():
                return call(writer, {**tags, **plan_tags})

    def _require_checked_stack(self) -> None:
        """통과한 점검만 이 요청 동안 기억한다. 실패한 점검은 다음 백업 때 다시 한다."""
        if not self._backup_checked:
            if not self._check_backup(self._backup).ok:
                raise NotPermitted("백업 스택이 점검을 통과하지 못했다")
            self._backup_checked = True

    @contextmanager
    def _connection_held(self) -> Iterator[Callable[[], None]]:
        """연결을 붙잡지 못하면 부르지 않는다. 놓다가 난 오류는 기록만 한다 — 호출 결과가 이미 정해진 뒤라 결과를 바꾸면 안 된다."""
        with _nothing_changed_yet():
            held = self._hold_connection(self._binding, self._plan_id)
            still_held = held.__enter__()
        try:
            yield still_held
        finally:
            try:
                held.__exit__(None, None, None)
            except Exception as exc:
                _log.warning("기관 연결의 임대를 놓지 못했다: %s", type(exc).__name__)

    def _require_recorded(self, resource_id: str, owner: str) -> Any:
        resource = self.get(resource_id)
        if resource.tags.get("provision-id") != self._plan_id or resource.tags.get(self._binding.account.owner_tag_key) != owner:
            raise NotPermitted("자원의 계획·만든 사람 태그가 서비스 기록과 다르다")
        return resource
