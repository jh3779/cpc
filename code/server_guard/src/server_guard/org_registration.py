"""기관 AWS 계정 연결의 등록 흐름(WBS 1.1.2, D-137 ①·⑥). 저장 방식과 웹 경로에 묶지 않는다.

1. `issue`: 서비스가 이 연결만의 External ID를 발급한다. 담당 기관 관리자는 `template_parameters`의 값으로 기관 설정 템플릿 스택을 만든다.
2. `register`: 관리자가 넣은 역할 ARN 셋으로 `org_aws.check_connection`을 돌리고, **통과했을 때만** 그 계정을 그 기관에 묶는다.
   통과 전에는 계정 번호를 저장하지 않는다 — 먼저 적기만 해서 남의 계정을 선점하지 못하게, 그리고 어떤 계정이 이미 다른 기관에
   연결됐는지를 그 계정의 관리자가 아닌 사람이 알아내지 못하게(그 거부는 점검을 통과한 뒤에만 나온다).
3. `disconnect`·`reopen`: 끊은 연결은 풀리지 않는다. 다시 열면 External ID를 새로 발급하고 같은 계정으로만 다시 등록한다.

요청은 언제나 「기관 → 그 기관의 연결」로만 찾는다. 다른 기관의 연결 ID는 없는 것과 같은 오류다.

부르는 쪽의 책임: 요청한 사람이 `org_ref` 기관의 관리자인지는 여기서 확인하지 않는다. External ID는 그 관리자에게만 보여 주고 기록에
남기지 않는다(D-141 ④). 공용 DB 저장은 `org_connection_store`다. 여기의 메모리 구현은 시험과 로컬용이다.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol, TypeVar
from uuid import uuid4

from .org_aws import (PURPOSES, TEMPLATE_VERSIONS, CloudAccountConflict, ConnectionCheck, OrgAwsError, OrgCloudAccount,
                      check_connection, new_external_id)
from .org_connect import OwnerIdDirectory

T = TypeVar("T")
NOT_FOUND = "이 기관의 연결이 아니다"


class ConnectionNotFound(OrgAwsError):
    """그 기관의 연결이 아니다. 없는 연결과 다른 기관의 연결을 가르지 않는다."""

    def __init__(self) -> None:
        super().__init__(NOT_FOUND)


class ConnectionStateError(OrgAwsError):
    """지금 연결의 상태와 맞지 않는 요청이다(이미 등록함·그사이 바뀜·접두어가 다름)."""


class ConnectionStoreError(OrgAwsError):
    """연결이나 발급 owner ID를 읽거나 저장하지 못했다. 요청이 틀린 것은 아니다."""


@dataclass(frozen=True)
class Connection:
    """연결 하나. `account`는 점검을 통과해 쓸 수 있을 때만 있고, `account_id`는 한 번 묶인 뒤에는 끊거나 다시 열어도 남는다."""

    connection_id: str
    org_ref: str
    tag_prefix: str
    template_version: str
    external_id: str = field(repr=False)
    version: int = 1                                     # 바뀔 때마다 1씩 오른다. 이 값으로 끊김·재발급 뒤의 옛 요청을 가른다
    account_id: str | None = field(default=None, repr=False)
    account: OrgCloudAccount | None = None
    region: str | None = None
    checked_at: datetime | None = None
    disconnected_at: datetime | None = None

    @property
    def state(self) -> str:
        if self.disconnected_at is not None:
            return "disconnected"
        return "pending" if self.account is None else "usable"


@dataclass(frozen=True)
class Registration:
    """등록 시도의 결과. `check.ok`가 거짓이면 `connection`은 그대로 등록 대기다."""

    connection: Connection
    check: ConnectionCheck


class ConnectionStore(Protocol):
    """연결 저장의 약속. 각 함수는 한 번에 끝나거나 아무것도 바꾸지 않는다."""

    def open_pending(self, new: Connection) -> Connection:
        """그 기관에 아직 계정이 묶인 적 없는 등록 대기 연결이 있으면 그것을, 없으면 `new`를 넣어 돌려준다. 그 기관의 태그 접두어가
        이미 정해졌는데 `new`와 다르면 `ConnectionStateError` — 접두어는 기관마다 하나고 끊은 연결의 것도 센다(D-117 ④, DB에서는 `institutions.tag_prefix`)."""

    def get(self, org_ref: str, connection_id: str) -> Connection:
        """그 기관의 연결. 없거나 다른 기관의 것이면 `ConnectionNotFound`."""

    def connections(self, org_ref: str) -> list[Connection]:
        """그 기관의 연결 전부."""

    def swap(self, new: Connection, *, expected_version: int) -> None:
        """저장된 연결의 판이 `expected_version`일 때만 바꾼다(아니면 `ConnectionStateError`). 다른 연결이 이미 묶은 계정 번호나 쓰고 있는
        External ID면 `CloudAccountConflict` — 끊은 연결의 계정 번호도 묶인 것으로 센다. 계정이 묶인 적 없는 등록 대기는 기관마다
        하나뿐이다 — 이 변경으로 둘이 되면 `ConnectionStateError`."""

    def check_started(self, current: Connection) -> Callable[[str], None]:
        """`current`를 점검하느라 AWS를 부르기 직전에 부른다. 예외를 내면 점검하지 않는다. 주는 함수에는 점검의 결과를 넘긴다 —
        `passed`(통과), `failed`(어긋난 점이 있음), `error`(끝내지 못함)."""

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        """그 기관이 지금 쓸 수 있는 연결의 기록. 등록 대기·끊김·다른 기관이면 `OrgAwsError`(어느 쪽인지 가르지 않는다)."""


def issue(org_ref: str, tag_prefix: str, *, store: ConnectionStore) -> Connection:
    """등록 대기 연결과 External ID를 준다. 이미 기다리는 연결이 있으면 그것을 돌려준다 — 스택을 만드는 중에 다시 눌러도 값이 바뀌지 않는다.
    기다리는 연결이 이제 받지 않는 템플릿 버전이면 `ConnectionStateError`."""
    new = Connection(connection_id=uuid4().hex, org_ref=org_ref, tag_prefix=tag_prefix, template_version=max(TEMPLATE_VERSIONS),
                     external_id=new_external_id())
    _account(new, {p: f"arn:aws:iam::{'0' * 12}:role/{tag_prefix}{p}" for p in PURPOSES})     # 기관 ID·접두어의 모양을 저장 전에 본다
    found = _call(lambda: store.open_pending(new), "연결을 저장하지 못했다")
    found = _own(found, org_ref)
    require_current_template(found)
    return found


def require_current_template(connection: Connection) -> None:
    """서버가 이제 받지 않는 템플릿 버전의 연결이면 멈춘다. 그 버전의 스택을 만들어도 점검을 통과하지 못한다."""
    if connection.template_version not in TEMPLATE_VERSIONS:
        raise ConnectionStateError("이 연결의 템플릿 버전은 이제 쓰지 않는다 — 연결을 끊고 다시 연다")


def template_parameters(connection: Connection, broker_principal_arn: str) -> dict[str, str]:
    """관리자가 스택을 만들 때 넣을 매개변수. 등록 대기일 때만 준다."""
    if connection.state != "pending":
        raise ConnectionStateError("등록을 기다리는 연결이 아니다")
    require_current_template(connection)
    return {"ExternalId": connection.external_id, "TagPrefix": connection.tag_prefix, "BrokerPrincipalArn": broker_principal_arn}


def register(org_ref: str, connection_id: str, role_arns: Mapping[str, str], *, region: str, store: ConnectionStore,
             owners: OwnerIdDirectory, sts: Any, broker_principal_arn: str, session_name: str, now: datetime,
             iam_factory: Callable[..., Any] | None = None, tagging_factory: Callable[..., Any] | None = None) -> Registration:
    """역할 ARN 셋(`read`·`delete`·`tag`)을 점검하고 통과하면 쓸 수 있는 연결로 바꾼다. 점검하는 사이 연결이 바뀌었으면 저장하지 않는다."""
    _aware(now)
    current = _get(store, org_ref, connection_id)
    if current.state != "pending":
        raise ConnectionStateError("등록을 기다리는 연결이 아니다")
    require_current_template(current)
    account = _account(current, role_arns)
    if current.account_id not in (None, account.account_id):
        raise OrgAwsError("다시 연 연결은 처음 묶었던 계정으로만 등록한다 — 다른 계정은 새 연결로 등록한다")
    issued = _call(lambda: owners.issued_owner_ids(org_ref), "발급 owner ID를 읽지 못해 점검을 시작하지 않았다")
    if _get(store, org_ref, connection_id) != current:       # 그사이 끊겼으면 역할을 맡지 않는다
        raise ConnectionStateError("그사이 연결이 바뀌었다 — 다시 시도한다")
    finish = _call(lambda: store.check_started(current), "점검을 시작한다는 기록을 남기지 못해 점검하지 않았다")
    try:
        check = check_connection(account, sts=sts, broker_principal_arn=broker_principal_arn, session_name=session_name, region=region,
                                 iam_factory=iam_factory, tagging_factory=tagging_factory, issued_owner_ids=issued)
    except BaseException:
        with suppress(Exception):                        # 기록하지 못해도 원래 오류를 알린다
            finish("error")
        raise
    _call(lambda: finish("passed" if check.ok else "failed"), "점검의 결과를 남기지 못했다")
    if not check.ok:
        return Registration(current, check)
    return Registration(_swap(store, current, account=account, account_id=account.account_id, region=region, checked_at=now), check)


def disconnect(org_ref: str, connection_id: str, *, store: ConnectionStore, now: datetime) -> Connection:
    """연결을 끊는다. 이미 끊었으면 그대로 돌려준다. 점검은 역할을 맡기 직전에 연결을 다시 읽지만, 그 확인을 막 지난 요청과 이미 받은
    임시 자격까지 거두지는 못한다(자격은 만료될 때까지 남는다). 고객 계정의 역할·스택은 관리자가 지운다."""
    _aware(now)
    current = _get(store, org_ref, connection_id)
    return current if current.state == "disconnected" else _swap(store, current, disconnected_at=now)


def reopen(org_ref: str, connection_id: str, *, store: ConnectionStore) -> Connection:
    """끊은 연결을 새 External ID로 다시 등록 대기로 돌린다(D-137 ⑥ 「연결을 다시 만들면 새로 발급한다」)."""
    current = _get(store, org_ref, connection_id)
    if current.state != "disconnected":
        raise ConnectionStateError("끊은 연결만 다시 연다")
    return _swap(store, current, account=None, region=None, checked_at=None, disconnected_at=None,
                 external_id=new_external_id(), template_version=max(TEMPLATE_VERSIONS))


class InMemoryConnectionStore:
    """메모리 구현 — 시험과 로컬용. 프로세스가 끝나면 사라진다."""

    def __init__(self) -> None:
        self._rows: dict[str, Connection] = {}
        self._lock = threading.Lock()

    def open_pending(self, new: Connection) -> Connection:
        with self._lock:
            mine = [row for row in self._rows.values() if row.org_ref == new.org_ref]
            if any(row.tag_prefix != new.tag_prefix for row in mine):
                raise ConnectionStateError("이 기관의 태그 접두어와 다르다 — 접두어는 정한 뒤 바꾸지 않는다")
            for row in mine:
                if _never_bound(row):
                    return row
            if new.connection_id in self._rows:
                raise CloudAccountConflict("이미 있는 연결 ID다")
            self._unique(new)
            self._rows[new.connection_id] = new
            return new

    def get(self, org_ref: str, connection_id: str) -> Connection:
        with self._lock:
            row = self._rows.get(connection_id)
        if row is None or row.org_ref != org_ref:
            raise ConnectionNotFound()
        return row

    def connections(self, org_ref: str) -> list[Connection]:
        with self._lock:
            return [row for row in self._rows.values() if row.org_ref == org_ref]

    def swap(self, new: Connection, *, expected_version: int) -> None:
        with self._lock:
            row = self._rows.get(new.connection_id)
            if row is None or row.org_ref != new.org_ref:
                raise ConnectionNotFound()
            if row.version != expected_version or new.version != expected_version + 1:
                raise ConnectionStateError("그사이 연결이 바뀌었다 — 다시 시도한다")
            if _never_bound(new) and any(_never_bound(r) for r in self._rows.values()
                                         if r.org_ref == new.org_ref and r.connection_id != new.connection_id):
                raise ConnectionStateError("이미 등록을 기다리는 새 연결이 있다 — 그 연결로 등록하거나 먼저 끊는다")
            self._unique(new)
            self._rows[new.connection_id] = new

    def check_started(self, current: Connection) -> Callable[[str], None]:
        return lambda _outcome: None

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        for row in self.connections(org_ref):
            if row.state == "usable" and row.account_id == account_id:
                return row.account
        raise OrgAwsError("이 기관에 연결된 계정이 아니다")

    def _unique(self, new: Connection) -> None:
        others = [row for row in self._rows.values() if row.connection_id != new.connection_id]
        if any(row.external_id == new.external_id for row in others):
            raise CloudAccountConflict("이 External ID는 다른 연결이 쓰고 있다 — 연결마다 새로 발급한다")
        if new.account_id is not None and any(row.account_id == new.account_id for row in others):
            raise CloudAccountConflict("이 AWS 계정은 이미 다른 연결에 묶여 있다")


def _never_bound(row: Connection) -> bool:
    """계정이 묶인 적 없는 등록 대기 — `open_pending`이 다시 돌려주는 연결."""
    return row.state == "pending" and row.account_id is None


def _account(connection: Connection, role_arns: Mapping[str, str]) -> OrgCloudAccount:
    """입력한 ARN 셋을 이 연결의 External ID·접두어와 합친다. 같은 계정·템플릿 이름인지는 `OrgCloudAccount`가 본다."""
    if not isinstance(role_arns, Mapping) or set(role_arns) != set(PURPOSES) or not all(isinstance(a, str) for a in role_arns.values()):
        raise OrgAwsError("역할 ARN은 read·delete·tag 셋을 모두 넣는다")
    parts = role_arns["read"].split(":")
    return OrgCloudAccount(org_ref=connection.org_ref, account_id=parts[4] if len(parts) == 6 else "", tag_prefix=connection.tag_prefix,
                           external_id=connection.external_id, template_version=connection.template_version,
                           **{f"{p}_role_arn": role_arns[p] for p in PURPOSES})


def _get(store: ConnectionStore, org_ref: str, connection_id: str) -> Connection:
    found = _call(lambda: store.get(org_ref, connection_id), "연결을 읽지 못했다")
    if found.connection_id != connection_id:
        raise ConnectionNotFound()
    return _own(found, org_ref)


def _own(found: Connection, org_ref: str) -> Connection:
    if found.org_ref != org_ref:                         # 저장 구현이 약속을 어겨도 다른 기관의 External ID를 내보내지 않는다
        raise ConnectionNotFound()
    return found


def _swap(store: ConnectionStore, current: Connection, **changes: Any) -> Connection:
    new = replace(current, version=current.version + 1, **changes)
    _call(lambda: store.swap(new, expected_version=current.version), "연결을 저장하지 못했다")
    return new


def _call(work: Callable[[], T], message: str) -> T:
    """저장소의 오류 문구에는 계정 번호·External ID가 섞일 수 있어 잇지 않는다."""
    try:
        return work()
    except OrgAwsError:
        raise
    except Exception:
        raise ConnectionStoreError(message) from None


def _aware(now: datetime) -> None:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise OrgAwsError("시각에는 시간대가 있어야 한다")
