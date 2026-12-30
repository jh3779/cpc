"""`content` 검증기(`content_check.py`)용 모의 격리 복원 — **실제 AWS를 부르지 않는다**. 스냅샷을 임시 볼륨으로 복원하고 읽기 전용 임시 서버가 목록을 계산해 태그로 돌려주는 흐름을
메모리에서 흉내 낸다. 시험이 실패를 끼워 넣을 수 있게 속성으로 동작을 바꾼다(실제 어댑터는 S5, 소유자 승인 뒤 — DEC-006)."""
from __future__ import annotations

from typing import Any, Iterable

from .manifest import build_manifest


class MockIsolatedRestore:
    def __init__(self, entries: Iterable[tuple[str, int, str]], *, fail_restore: Exception | None = None, fail_launch: Exception | None = None,
                 never_ready: bool = False, read_error: Exception | None = None, raw_result: str | None = None, fail_delete: Exception | None = None,
                 fail_list: Exception | None = None, delete_is_noop: bool = False, crash_after_launch: type[BaseException] | None = None) -> None:
        self._entries = list(entries)
        self.fail_restore, self.fail_launch, self.never_ready, self.read_error = fail_restore, fail_launch, never_ready, read_error
        self.raw_result, self.fail_delete, self.fail_list = raw_result, fail_delete, fail_list
        self.delete_is_noop, self.crash_after_launch = delete_is_noop, crash_after_launch
        self._res: dict[str, tuple[str, dict[str, str]]] = {}
        self._created: dict[str, set[tuple[str, str]]] = {}
        self._n = 0
        self.calls: list[tuple[str, str]] = []
        self.created_tags: list[tuple[str, dict[str, str]]] = []

    def _new(self, prefix: str, kind: str, tags: dict[str, str]) -> str:
        self._n += 1
        rid = f"{prefix}-tmp-{self._n}"
        self._res[rid] = (kind, dict(tags))
        self.created_tags.append((kind, dict(tags)))
        return rid

    def restore_volume(self, snapshot_id: str, tags: dict[str, str]) -> str:
        self.calls.append(("restore_volume", snapshot_id))
        if self.fail_restore is not None:
            raise self.fail_restore
        rid = self._new("vol", "volume", tags)
        self._created.setdefault(tags["cleanup-request-id"], set()).add(("volume", rid))
        return rid

    def launch_checker(self, volume_id: str, tags: dict[str, str]) -> str:
        self.calls.append(("launch_checker", volume_id))
        if self.fail_launch is not None:
            raise self.fail_launch
        iid = self._new("i", "instance", tags)
        self._created.setdefault(tags["cleanup-request-id"], set()).add(("instance", iid))
        if self.crash_after_launch is not None:
            raise self.crash_after_launch()
        return iid

    def read_result(self, checker_id: str) -> str | None:
        self.calls.append(("read_result", checker_id))
        if self.read_error is not None:
            raise self.read_error
        if self.never_ready:
            return None
        if self.raw_result is not None:
            return self.raw_result
        m = build_manifest(self._entries)
        return f"files={m['files']};bytes={m['bytes']};checksum={m['checksum']}"

    def list_temps(self, request_id: str) -> list[tuple[str, str]]:
        self.calls.append(("list_temps", request_id))
        if self.fail_list is not None:
            raise self.fail_list
        return sorted((kind, rid) for rid, (kind, tags) in self._res.items() if tags.get("cleanup-request-id") == request_id)

    def created_temps(self, request_id):
        # 공급자 생성 이력 대역. 태그만 같은 외부 자원은 포함하지 않는다.
        return frozenset(self._created.get(request_id, ()))

    def nothing_created(self, request_id):
        return False                                       # 모의는 거절 기록을 남기지 않는다

    def confirmed_absent(self, kind, resource_id):
        return resource_id not in self._res

    def delete_temp(self, kind: str, resource_id: str) -> None:
        self.calls.append(("delete_temp", resource_id))
        if self.fail_delete is not None:
            raise self.fail_delete
        if not self.delete_is_noop:
            self._res.pop(resource_id, None)

    # 시험·진단용
    def live(self) -> list[str]:
        return sorted(self._res)

    def add_foreign(self, tags: dict[str, Any]) -> str:
        return self._new("vol", "volume", tags)
