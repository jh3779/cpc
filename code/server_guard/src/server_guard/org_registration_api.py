"""기관 AWS 계정 연결의 등록 API(WBS 1.1.2, D-137 ①). `org_registration`의 흐름을 웹 경로로 연다.

서버에는 `org_registration_server`가 연결 저장(`org_connection_store`)과 함께 붙인다.
로그인을 켠 서버에만 붙인다. 앱의 미들웨어(`api.py`)가 로그인·Host·Origin을 먼저 확인하고 응답에 `no-store`를 붙인다.

- 요청한 사람이 그 기관의 담당인지와 로그인이 살아 있는지를 **저장소를 읽고 쓸 때마다** 다시 본다. 점검이 몇 초 걸리는 사이에
  권한이 회수되거나 로그아웃하면 저장하지 않는다. 확인하지 못하면 거부한다.
- 담당이 아닌 기관, 없는 기관, 없는 연결, 다른 기관의 연결은 모두 같은 404다.
- External ID는 등록을 기다리는 연결의 `stack_parameters`에만 싣는다(D-141 ④). 계정 번호는 끝 네 자리만 보여 준다.
- 기관마다 점검은 한 번에 하나만 돈다(이 프로세스 안에서). 점검 하나가 AWS를 여러 번 부른다.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import org_registration as reg
from .org_aws import (ORG_TEMPLATE_FILES, PURPOSES, TEMPLATE_VERSIONS, CloudAccountConflict, OrgAwsError, OrgCloudAccount, ServiceIdentityError,
                      prepare_check)
from .org_connect import OwnerIdDirectory
from .org_registration import Connection, ConnectionNotFound, ConnectionStateError, ConnectionStore, ConnectionStoreError
from .web_auth import SESSION_COOKIE, AuthConfigError, WebAuth

SESSION_NAME = "cpc-org-register"                          # 고객 계정의 CloudTrail에 남는 역할 세션 이름
_log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class IssueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag_prefix: str = Field(default="cpc-", max_length=16)


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region: str = Field(max_length=32)
    read_role_arn: str = Field(max_length=256)
    delete_role_arn: str = Field(max_length=256)
    tag_role_arn: str = Field(max_length=256)


class _Refused(OrgAwsError):
    """로그인이나 권한이 요청을 처리하는 사이에 바뀌었다."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


class _GuardedStore:
    """저장소를 부르기 직전마다 `checked`로 요청한 사람을 다시 확인하고 그 사람의 저장소를 받는다. 저장소가 약속을 어겨도 다른 기관의 연결은
    돌려주지 않는다."""

    def __init__(self, checked: Callable[[], ConnectionStore]) -> None:
        self._checked = checked

    def open_pending(self, new: Connection) -> Connection:
        return self._checked().open_pending(new)

    def get(self, org_ref: str, connection_id: str) -> Connection:
        found = self._checked().get(org_ref, connection_id)
        if found.org_ref != org_ref or found.connection_id != connection_id:
            raise ConnectionNotFound()
        return found

    def connections(self, org_ref: str) -> list[Connection]:
        return [row for row in self._checked().connections(org_ref) if row.org_ref == org_ref]

    def swap(self, new: Connection, *, expected_version: int) -> None:
        self._checked().swap(new, expected_version=expected_version)

    def check_started(self, current: Connection) -> Callable[[str], None]:
        return self._checked().check_started(current)

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        return self._checked().resolve(org_ref, account_id)


class _LazySts:
    """입력 검사를 통과해 역할을 맡을 때 비로소 브로커 신원을 얻는다."""

    def __init__(self, make: Callable[[], Any]) -> None:
        self._make = make

    def assume_role(self, **kwargs: Any) -> Any:
        return self._make().assume_role(**kwargs)


def build_router(*, auth: WebAuth, store_for: Callable[[int], ConnectionStore], owners: OwnerIdDirectory, manages: Callable[[int, str], bool],
                 make_sts: Callable[[], Any], broker_principal_arn: str, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 iam_factory: Callable[..., Any] | None = None, tagging_factory: Callable[..., Any] | None = None) -> APIRouter:
    """`store_for(GitHub 숫자 ID)`는 그 사람이 쓰는 저장소다(`org_connection_store.RecordedConnectionStore`). 누가 바꿨는지는 그 저장소가 남긴다.
    `manages(GitHub 숫자 ID, 기관 ID)`는 그 사람이 지금 그 기관의 담당일 때만 참이고, 읽지 못하면 예외다.
    `make_sts`는 브로커 신원의 STS 클라이언트를 준다(`broker_sts.broker_sts_client`). 설정이 틀리면 여기서 예외가 나 서버가 뜨지 않는다."""
    if not auth.enabled:
        raise AuthConfigError("기관 연결 등록은 로그인을 켠 서버에서만 쓴다")
    _check_settings(broker_principal_arn)
    router = APIRouter(prefix="/api/org/{org}/aws-connections")
    checking: set[str] = set()
    lock = threading.Lock()

    def scope_of(request: Request, org: str) -> _GuardedStore:
        user, token = getattr(request.state, "user", None), request.cookies.get(SESSION_COOKIE)

        def checked() -> ConnectionStore:
            if user is None or auth.session_member(token) != user.github_id:
                raise _Refused(401, "로그인이 필요해요.")
            still_current = request.scope.get("cpc.require_current")     # 작업 프로세스 공용 세션 회수를 켠 서버(`web_session_guard`)
            if still_current is not None:
                try:
                    still_current()
                except PermissionError:
                    raise _Refused(403, "권한이 회수됐어요. 다시 로그인해 주세요.") from None
            if manages(user.github_id, org) is not True:
                raise ConnectionNotFound()
            return store_for(user.github_id)

        return _GuardedStore(checked)

    @contextmanager
    def one_check(org: str):
        with lock:
            if org in checking:
                raise ConnectionStateError("이 기관의 다른 연결을 점검하고 있다 — 끝난 뒤 다시 시도한다")
            checking.add(org)
        try:
            yield
        finally:
            with lock:
                checking.discard(org)

    def detail(connection: Connection) -> dict[str, Any]:
        waiting = connection.state == "pending"
        return {**_view(connection), "stack_parameters": reg.template_parameters(connection, broker_principal_arn) if waiting else None}

    @router.get("")
    def connections(org: str, request: Request) -> dict[str, Any]:
        with _answers():
            return {"connections": [_view(c) for c in scope_of(request, org).connections(org)]}

    @router.post("", openapi_extra=_body_schema(IssueIn))
    def issue(org: str, request: Request, raw: bytes | None = Depends(_raw_body)) -> dict[str, Any]:
        """등록 대기 연결과 스택 매개변수. 기다리는 연결이 이미 있으면 그것을 그대로 준다."""
        with _answers():
            scoped = scope_of(request, org)
            scoped.connections(org)                        # 담당이 아니면 입력이 맞는지도 알려 주지 않는다
            return detail(reg.issue(org, _parse(IssueIn, raw).tag_prefix, store=scoped))

    @router.get("/{connection_id}")
    def connection(org: str, connection_id: str, request: Request) -> dict[str, Any]:
        with _answers():
            return detail(scope_of(request, org).get(org, connection_id))

    @router.get("/{connection_id}/template")
    def template(org: str, connection_id: str, request: Request) -> FileResponse:
        """이 연결이 기대하는 버전의 기관 설정 템플릿."""
        with _answers():
            version = scope_of(request, org).get(org, connection_id).template_version
            path = ORG_TEMPLATE_FILES.get(version)
            if path is None:
                raise ConnectionStateError("이 연결의 템플릿 버전은 이제 쓰지 않는다 — 연결을 끊고 다시 연다")
            return FileResponse(path, media_type="application/json", filename=f"{version}.json")

    @router.post("/{connection_id}/register", openapi_extra=_body_schema(RegisterIn))
    def register(org: str, connection_id: str, request: Request, raw: bytes | None = Depends(_raw_body)) -> dict[str, Any]:
        """역할 셋을 점검하고 통과하면 쓸 수 있는 연결로 바꾼다. 어긋난 점이 있으면 200과 `ok: false`로 알리고 연결은 그대로 둔다."""
        with _answers():
            scoped = scope_of(request, org)
            scoped.get(org, connection_id)                 # 담당이 아닌 사람이 입력을 시험하거나 남의 기관의 점검 자리를 차지하지 못하게 먼저 본다
            body = _parse(RegisterIn, raw)
            with one_check(org):
                done = reg.register(org, connection_id, {p: getattr(body, f"{p}_role_arn") for p in PURPOSES}, region=body.region,
                                    store=scoped, owners=owners, sts=_LazySts(make_sts), broker_principal_arn=broker_principal_arn,
                                    session_name=SESSION_NAME, now=now(), iam_factory=iam_factory, tagging_factory=tagging_factory)
            seen = scoped.get(org, connection_id)          # 점검하는 사이 권한이 회수됐으면 결과도 내보내지 않는다
            if seen.version != done.connection.version:    # 끊고 다시 열었으면 이 결과는 지금 연결의 것이 아니다
                raise ConnectionStateError("그사이 연결이 바뀌었다 — 다시 시도한다")
            return {"ok": done.check.ok, "deploy_enabled": done.check.deploy_enabled, "connection": detail(seen),
                    "findings": [{"code": f.code, "purpose": f.purpose, "detail": f.detail} for f in done.check.findings]}

    @router.post("/{connection_id}/disconnect")
    def disconnect(org: str, connection_id: str, request: Request) -> dict[str, Any]:
        with _answers():
            return detail(reg.disconnect(org, connection_id, store=scope_of(request, org), now=now()))

    @router.post("/{connection_id}/reopen")
    def reopen(org: str, connection_id: str, request: Request) -> dict[str, Any]:
        """끊은 연결을 새 External ID로 다시 연다. 스택의 `ExternalId`도 새 값으로 바꿔야 한다."""
        with _answers():
            return detail(reg.reopen(org, connection_id, store=scope_of(request, org)))

    return router


async def _raw_body(request: Request) -> bytes | None:
    """JSON이라고 밝힌 본문. 아니면 `None`이고, 거부는 담당을 확인한 뒤 `_parse`가 한다."""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    return await request.body() if media_type == "application/json" else None


def _parse(model: type[T], raw: bytes | None) -> T:
    """FastAPI에 맡기면 담당인지 보기 전에 422가 나가므로, 담당을 확인한 뒤 여기서 검사한다. 응답에서 입력값을 빼는 일은 앱의 422 처리가 한다."""
    if raw is None:
        raise RequestValidationError([{"type": "content_type", "loc": ("body",), "msg": "Content-Type은 application/json이어야 해요."}])
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        raise RequestValidationError([{**e, "loc": ("body", *e["loc"])} for e in exc.errors()]) from None


def _body_schema(model: type[BaseModel]) -> dict[str, Any]:
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": model.model_json_schema()}}}}


def _check_settings(broker_principal_arn: str) -> None:
    """점검이 거부할 서버 설정(브로커 ARN·템플릿 원본)을 시작할 때 찾는다 — 관리자의 입력 오류로 보이지 않게."""
    for version in TEMPLATE_VERSIONS:
        sample = OrgCloudAccount(org_ref="org_settings_check", account_id="0" * 12, tag_prefix="cpc-", external_id=reg.new_external_id(),
                                 template_version=version, **{f"{p}_role_arn": f"arn:aws:iam::{'0' * 12}:role/cpc-{p}" for p in PURPOSES})
        prepare_check(sample, broker_principal_arn=broker_principal_arn, issued_owner_ids=frozenset())


def _view(connection: Connection) -> dict[str, Any]:
    return {"connection_id": connection.connection_id, "state": connection.state, "version": connection.version,
            "template_version": connection.template_version, "tag_prefix": connection.tag_prefix, "region": connection.region,
            "account_last4": None if connection.account_id is None else connection.account_id[-4:],
            "checked_at": connection.checked_at, "disconnected_at": connection.disconnected_at}


@contextmanager
def _answers():
    """흐름의 예외를 HTTP 응답으로 바꾼다. 분류하지 못한 예외의 문구에는 계정 정보가 섞일 수 있어 싣지도 기록하지도 않는다."""
    try:
        yield
    except RequestValidationError:
        raise
    except _Refused as exc:
        raise HTTPException(exc.status, str(exc)) from None
    except ConnectionNotFound:
        raise HTTPException(404, "그 연결을 찾을 수 없어요.") from None
    except (ConnectionStateError, CloudAccountConflict) as exc:
        raise HTTPException(409, str(exc)) from None
    except ServiceIdentityError as exc:                    # 문구에는 AWS 오류 코드만 있다
        _log.warning("서비스 신원으로 기관 역할을 맡지 못했다: %s", exc)
        raise HTTPException(503, "지금은 처리할 수 없어요. 잠시 뒤 다시 시도해 주세요.") from None
    except ConnectionStoreError:
        raise HTTPException(503, "지금은 처리할 수 없어요. 잠시 뒤 다시 시도해 주세요.") from None
    except OrgAwsError as exc:
        raise HTTPException(422, str(exc)) from None
    except Exception as exc:                               # noqa: BLE001
        _log.warning("기관 연결 요청 실패: %s", type(exc).__name__)
        raise HTTPException(503, "지금은 처리할 수 없어요. 잠시 뒤 다시 시도해 주세요.") from None
