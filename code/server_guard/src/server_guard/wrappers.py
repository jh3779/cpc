"""권한(IAM 흉내)과 장애 주입 래퍼. 어떤 백엔드(FakeCloud·Boto3Cloud)에도 씌울 수 있다."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .model import Instance, LogGroup
from .port import METHODS, AccessDenied, CloudTimeout, CloudUnavailable


@dataclass(frozen=True)
class Policy:
    """시험 C에서 실측한 최소 권한 정책(v01)과 같은 모양. sandbox()는 모의 환경 전용."""
    scope: tuple[str, str] = ("env", "test")
    log_group_prefixes: tuple[str, ...] = ()   # 태그가 없는 로그 그룹의 범위(이름 접두어)
    allowed_tag_keys: frozenset[str] = frozenset({"cleanup-status", "cleanup-request-id"})
    allow_snapshot: bool = False
    allow_delete: bool = False
    allow_create: bool = False     # 시작 단계 템플릿이 자원을 만들 수 있는가. v01(실제 권한 모사)은 만들 수 없다
    allow_retention: bool = False  # 로그 그룹 보존 기간을 정할 수 있는가. v01에는 없고 v03·v04가 `/aws/lambda/guard-test-*`에만 준다(logs:PutRetentionPolicy)

    @classmethod
    def v01(cls) -> "Policy":
        return cls()

    @classmethod
    def sandbox(cls) -> "Policy":
        return cls(allow_snapshot=True, allow_delete=True, allow_create=True, allow_retention=True)


class PolicyEnforcedCloud:
    def __init__(self, inner: Any, policy: Policy) -> None:
        self._inner, self.policy = inner, policy

    def _in_scope(self, resource_id: str) -> bool:
        from .gate import in_scope
        return in_scope(self._inner.get(resource_id), self.policy.scope, self.policy.log_group_prefixes)

    def _deny(self, action: str, resource_id: str) -> AccessDenied:
        return AccessDenied(f"{action} on {resource_id}")

    def stop(self, resource_id: str) -> None:
        res = self._inner.get(resource_id)
        if not isinstance(res, Instance) or not self._in_scope(resource_id):
            raise self._deny("stop", resource_id)
        self._inner.stop(resource_id)

    def start(self, resource_id: str) -> None:
        res = self._inner.get(resource_id)
        if not isinstance(res, Instance) or not self._in_scope(resource_id):
            raise self._deny("start", resource_id)
        self._inner.start(resource_id)

    def set_tag(self, resource_id: str, key: str, value: str) -> None:
        res = self._inner.get(resource_id)
        if (not isinstance(res, Instance) or not self._in_scope(resource_id)
                or key not in self.policy.allowed_tag_keys):
            raise self._deny("create_tags", resource_id)
        self._inner.set_tag(resource_id, key, value)

    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        if not self.policy.allow_snapshot or not self._in_scope(volume_id):
            raise self._deny("create_snapshot", volume_id)
        return self._inner.create_snapshot(volume_id, tags)

    def lock_snapshot(self, snapshot_id: str, days: int) -> None:
        if not self.policy.allow_snapshot or not self._in_scope(snapshot_id):
            raise self._deny("lock_snapshot", snapshot_id)
        self._inner.lock_snapshot(snapshot_id, days)

    def start_restore_check(self, snapshot_id: str) -> str:
        if not self.policy.allow_snapshot:
            raise self._deny("restore_check", snapshot_id)
        return self._inner.start_restore_check(snapshot_id)

    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str:
        if not self.policy.allow_snapshot or not self._in_scope(db_instance_id):
            raise self._deny("create_db_snapshot", db_instance_id)
        return self._inner.create_db_snapshot(db_instance_id, tags)

    def start_db_restore_check(self, snapshot_id: str) -> str:
        if not self.policy.allow_snapshot:
            raise self._deny("db_restore_check", snapshot_id)
        return self._inner.start_db_restore_check(snapshot_id)

    def delete(self, resource_id: str, kind: str | None = None) -> None:
        if not self.policy.allow_delete or not self._in_scope(resource_id):
            raise self._deny("delete", resource_id)
        self._inner.delete(resource_id, kind)

    def set_log_retention(self, group: str, days: int) -> None:
        """범위 안(삭제 쪽 `in_scope`와 같은 규칙: 태그 또는 로그 그룹 이름 접두어)의 **로그 그룹에만** 허용한다."""
        res = self._inner.get(group)
        if not self.policy.allow_retention or not isinstance(res, LogGroup) or not self._in_scope(group):
            raise self._deny("put_retention_policy", group)
        self._inner.set_log_retention(group, days)

    def create(self, spec: Any) -> str:
        """생성 시 태그 조건(실제 AWS의 aws:RequestTag 조건 모사): 허용 범위 태그 없이는 만들 수 없다.
        로그 그룹은 태그가 없는 것이 보통이라 이름 접두어로도 범위를 정한다(삭제 쪽 in_scope와 같은 규칙)."""
        in_tag_scope = spec.tags.get(self.policy.scope[0]) == self.policy.scope[1]
        in_prefix = spec.kind == "log_group" and any(spec.name.startswith(p) for p in self.policy.log_group_prefixes if p)
        if not self.policy.allow_create or not (in_tag_scope or in_prefix):
            raise self._deny("create", spec.name or spec.kind)
        return self._inner.create(spec)

    def __getattr__(self, name: str) -> Any:  # 조회 계열은 그대로 통과
        return getattr(self._inner, name)


@dataclass
class _Fault:
    method: str
    kind: str  # drop_response(반영 후 응답 유실) | fail_before(반영 전 실패) | timeout_before(반영 전 요청 유실)
    remaining: int
    skip: int = 0
    resource_id: str | None = None   # 지정하면 첫 인자가 이 자원인 호출에만 적용


@dataclass
class FaultInjectingCloud:
    inner: Any
    faults: list[_Fault] = field(default_factory=list)
    calls: dict[str, int] = field(default_factory=dict)

    def inject(self, method: str, kind: str, times: int = 1, skip: int = 0, resource_id: str | None = None) -> None:
        if method not in METHODS or kind not in ("drop_response", "fail_before", "timeout_before"):
            raise ValueError((method, kind))
        self.faults.append(_Fault(method, kind, times, skip, resource_id))

    def _take(self, method: str, args: tuple = ()) -> str | None:
        for f in self.faults:
            if f.method != method or f.remaining <= 0:
                continue
            if f.resource_id is not None and (not args or args[0] != f.resource_id):
                continue
            if f.skip > 0:
                f.skip -= 1
                return None
            f.remaining -= 1
            return f.kind
        return None

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.inner, name)
        if name not in METHODS or not callable(target):
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls[name] = self.calls.get(name, 0) + 1
            kind = self._take(name, args)
            if kind == "fail_before":
                raise CloudUnavailable(f"{name}: 반영 전 실패(주입)")
            if kind == "timeout_before":   # 요청이 사라졌는데 호출자는 반영 여부를 모른다
                raise CloudTimeout(f"{name}: 요청 유실(주입, 반영되지 않음)")
            result = target(*args, **kwargs)
            if kind == "drop_response":
                raise CloudTimeout(f"{name}: 응답 유실(주입, 요청은 반영됨)")
            return result

        return call
