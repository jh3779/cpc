"""격리 복원이 만든 임시 자원의 생성 기록(D-149 ④, 설계 5-4). 클라우드를 부르지 않는다.

생성 요청마다 한 줄이고, **부르기 전에** 저장한다. 응답을 잃어도 줄에 남은 `token`으로 그 요청이 만든 자원을 찾는다.
태그만 보고는 「만들지 않았다」와 「아직 안 보인다」를 구분할 수 없어서 이 기록이 따로 필요하다."""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from .port import CloudUnavailable
from .restore_budget import DurableRecords, RestoreCheckBudget


class CreationJournal(DurableRecords):
    REQUIRED_KEYS = frozenset({"token", "request_id", "kind", "at", "state", "resource_id"})

    def request(self, request_id: str, kind: str, at: datetime) -> str:
        """생성을 부르기 전에 남긴다. 저장하지 못하면 예외가 나가 부르지 않는다."""
        token = uuid.uuid4().hex
        with self._records() as records:
            records.append({"token": token, "request_id": request_id, "kind": kind, "at": at.isoformat(), "state": "requested", "resource_id": None})
        return token

    def update(self, token: str, state: str, resource_id: str | None = None) -> None:
        """`created`(ID를 앎) · `refused`(만들어지지 않음이 확실) · `deleted`(삭제 요청이 받아들여짐)."""
        with self._records() as records:
            row = next(r for r in records if r["token"] == token)
            row["state"], row["resource_id"] = state, resource_id or row["resource_id"]

    def rows(self, request_id: str | None = None) -> list[dict[str, Any]]:
        with self._records() as records:
            return [dict(r) for r in records if request_id in (None, r["request_id"])]

    @contextmanager
    def _records(self) -> Iterator[list[dict[str, Any]]]:
        """저장소 오류를 포트의 오류로 바꾼다. 읽지 못한 기록을 빈 기록으로 다루지 않는다."""
        try:
            with self._transaction() as records:
                yield records
        except (OSError, RestoreCheckBudget) as exc:
            raise CloudUnavailable("creation_journal_unavailable") from exc
