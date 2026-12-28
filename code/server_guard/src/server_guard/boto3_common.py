"""boto3 어댑터 공용 상수·헬퍼 — 자원 종류별 믹스인 모듈(`boto3_compute`·`boto3_logs`·`boto3_access`·`boto3_db`)과 `boto3_cloud`가 함께 쓴다.
이 모듈은 `boto3_cloud`를 가져오지 않는다(순환 import 금지). `boto3_cloud`가 아래 이름을 다시 내보낸다."""
from __future__ import annotations

import json
from typing import Any, Callable

from botocore.exceptions import ClientError

from .port import PartiallyCreated


def _statements(doc: Any) -> list[dict[str, Any]]:
    """역할 신뢰 정책 문서(boto3는 이미 dict로 돌려준다, 문자열이면 파싱)의 Statement 목록."""
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except ValueError:
            return []
    st = doc.get("Statement", []) if isinstance(doc, dict) else []
    return [st] if isinstance(st, dict) else [x for x in st if isinstance(x, dict)]


def _services(statement: dict[str, Any]) -> list[str]:
    pr = statement.get("Principal", {})
    sv = pr.get("Service") if isinstance(pr, dict) else None
    return [sv] if isinstance(sv, str) else [x for x in (sv or []) if isinstance(x, str)]


IAM_PATH = "/server-guard/"       # 접속용 역할·인스턴스 프로파일이 사는 경로 이름공간 — 시작용 정책 v02가 이 경로의 자원만 다룬다(이미 있던 같은 이름 모양의 자원을 건드리지 못하게, 리뷰 #64 3-1)


_DENIED = {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "UnauthorizedAccess", "AuthFailure"}
_BUSY = {"VolumeInUse", "DependencyViolation", "DeleteConflict", "ResourceInUseException", "IncorrectState",
         "IncorrectInstanceState", "InvalidInstanceID.NotFound_state",
         "InvalidDBInstanceState", "InvalidDBSnapshotState"}   # 상태가 맞지 않아 조치할 수 없음(예: 이미 종료 중)
_EXISTS = {"ResourceAlreadyExistsException", "EntityAlreadyExists", "EntityAlreadyExistsException",
           "DBInstanceAlreadyExists", "DBSnapshotAlreadyExists"}
_THROTTLE = {"Throttling", "ThrottlingException", "RequestLimitExceeded", "ServiceUnavailable", "InternalError",
             "InternalFailure", "RequestThrottled", "LimitExceededException"}
THROTTLE_CODES = frozenset(_THROTTLE)              # `boto3_*` 밖의 모듈이 쓰는 이름


class _CommonMixin:
    """여러 믹스인이 `self._tags`·`self._undo`로 부르는 공용 메서드."""
    # ---- 변환 ----
    @staticmethod
    def _tags(items: list[dict[str, str]] | None) -> dict[str, str]:
        return {t["Key"]: t["Value"] for t in items or []}

    @staticmethod
    def _undo(resource_id: str, cause: Exception, rollback: Callable[[], Any]) -> None:
        """뒤 설정이 실패한 뒤 방금 만든 자원을 되돌린다. 되돌리기가 **성공하거나 이미 없으면** 아무것도 하지 않는다(호출한 곳이 원래 오류를 다시 올린다).
        되돌리기까지 실패하면(어떤 이유든) 자원이 남았을 수 있으므로 **만든 ID를 담은 `PartiallyCreated`**를 올린다 — 원래 오류로 덮어 '만들어지지 않았다'로 오인하지 않게."""
        try:
            rollback()
        except Exception as exc:                                              # noqa: BLE001 — 되돌리기 실패의 모든 이유(거부·장애·시간 초과)를 같은 상태로 다룬다
            if isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in ("NoSuchEntity", "InvalidGroup.NotFound", "InvalidGroupId.NotFound"):
                return                                                        # 이미 없다 = 남은 것이 없다
            code = cause.response.get("Error", {}).get("Code", "") if isinstance(cause, ClientError) else type(cause).__name__
            raise PartiallyCreated(resource_id, code or "unknown") from cause
