"""기관이 바꾼 일(담당자 등록, 과정 설정)을 DB에 저장하면서 감사 기록 `org_changed`를 함께 남긴다(이슈 #603).

- 확정하기 직전에 기록하고, 기록하지 못하면 저장하지 않는다. 변경 한 번은 한 줄이다.
- 기록한 뒤 오류가 나면 DB를 다시 읽는다. 저장됐으면 성공으로 보고, 아니면 `cancelled`, 알 수 없으면 `result_unknown`을 잇는다.
  그 사이 프로세스가 죽거나 이 기록도 남기지 못해 어긋나면 DB를 기준으로 본다.
- 저장을 시도할 때마다 새 번호를 `request_id`에 넣는다. 번호가 같은 줄이 한 시도의 기록과 그 결과다.
- 기록에는 서비스가 만든 번호와 바뀐 값만 넣는다. 이름·계정 이름·이메일은 넣지 않는다(D-123 ⑦).
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar
from uuid import uuid4

from .audit import FileAuditLog
from .db import Database, Duplicate, Transaction, is_deadlock

AUDIT_FILE = "org_audit.jsonl"
_ATTEMPTS = 5
T = TypeVar("T")


class ResultUnknown(Exception):
    """저장됐는지 확인하지 못했다. 문장은 그대로 보여 줘도 된다."""


class OrgAudit:
    def __init__(self, database: Database, log: FileAuditLog | None) -> None:
        self._database, self._log = database, log

    def change(self, code: str, fn: Callable[[Transaction, str], tuple[T, dict[str, Any] | None]],
               saved: Callable[[T], bool | None], *, unknown: str) -> T:
        """`fn(tx, 시도 번호)`가 바꾼 것을 저장하고 `code`로 기록한다. 다른 쓰기와 겹치거나 교착하면 처음부터 다시 한다.

        `fn`은 (돌려줄 값, 기록할 내용)을 준다. 내용이 None이면 바뀐 것이 없어 남기지 않는다.
        시도 번호는 그 기록의 `request_id`다. 변경과 함께 DB에 적어 두면 `saved`가 내 저장인지 가릴 수 있다.
        `saved(돌려줄 값)`은 그 변경이 지금 DB에 있는지다. 알 수 없으면 None을 준다. `unknown`은 그때 보여 줄 문장이다.
        """
        if self._log is None:
            raise RuntimeError("감사 기록 없이는 바꾸지 않는다")
        for attempt in range(_ATTEMPTS):
            details, number = None, uuid4().hex
            try:
                with self._database.transaction() as tx:
                    result, details = fn(tx, number)
                    if details is not None:
                        self._record(code, number, details)
                return result
            except BaseException as error:
                if details is not None:
                    done = self._settle(code, number, details, lambda: saved(result))
                    if done is None:
                        raise ResultUnknown(unknown) from error
                    if done and isinstance(error, Exception):
                        return result
                if attempt == _ATTEMPTS - 1 or not (isinstance(error, Duplicate) or is_deadlock(error)):
                    raise
        raise AssertionError("닿지 않는다")

    def _settle(self, code: str, number: str, details: dict[str, Any],
                saved: Callable[[], bool | None]) -> bool | None:
        """오류가 난 변경이 실제로 저장됐는지 보고, 저장되지 않았거나 모르면 앞 기록에 이어 남긴다."""
        try:
            done = saved()
        except Exception:                                            # noqa: BLE001 — 읽지 못한 것도 결과다
            done = None
        if not done:
            try:
                self._record("result_unknown" if done is None else "cancelled", number, {**details, "of_code": code})
            except Exception:                                        # noqa: BLE001 — 원래 오류를 알린다
                pass
        return done

    def _record(self, code: str, number: str, details: dict[str, Any]) -> None:
        self._log.append("org_changed", request_id=number, actor="human", code=code, details=details)
