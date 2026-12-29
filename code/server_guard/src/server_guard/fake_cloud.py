"""L0 FakeCloud — 메모리 안의 자원 저장소. 순수 상태 기계이며 권한·장애는 래퍼가 맡는다."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta
from typing import Any, Iterable

from .clock import SimClock
from .model import (
    ACCESS_EVENTS, ATTACH_EVENTS, FIRST_EVENT_TIME_UNKNOWN,
    DbInstance, DbSnapshot, Event, Function, Instance, InstanceProfile, LogGroup, OldestLogEvent, Resource, ResourceSpec, RestoreCheck,
    Role, SecurityGroup, Snapshot, SnapshotLock, Volume,
)
from .port import AlreadyExists, CloudError, NotFound, NotPermitted, NotSupported, ResourceInUse


# L1(Boto3Cloud._ON_REQUEST_ONLY)와 같은 이유로 접속용 종류는 기본 전체 조회에서 뺀다 — 요청했을 때만 보인다.
# (`function`은 L0가 기존부터 기본 조회에 넣어 왔고 L1은 뺀다 — 이번 범위가 아니라 그대로 둔다.)
_ACCESS_KINDS = frozenset({"security_group", "instance_profile"})


class FakeCloud:
    def __init__(
        self,
        clock: SimClock,
        snapshot_delay: timedelta = timedelta(minutes=10),
        restore_delay: timedelta = timedelta(minutes=20),
    ) -> None:
        self.clock = clock
        self.snapshot_delay = snapshot_delay
        self.restore_delay = restore_delay
        self._resources: dict[str, Resource] = {}
        self._events: list[Event] = []
        self._failed_calls: list[Event] = []         # 서비스가 거부한 삭제 호출(`error_code` 있음) — 삭제 이벤트가 아니라서 `_events`와 따로 둔다
        self._locks: dict[str, SnapshotLock] = {}
        self._tasks: dict[str, tuple[str, datetime]] = {}  # task_id -> (snapshot_id, ready_at)
        self._counters: dict[str, int] = {}
        self._sg_refs: dict[str, set[str]] = {}   # 보안 그룹 ID -> 그 그룹의 규칙이 가리키는 다른 그룹 ID들(참조당하는 그룹은 지울 수 없다)
        self._sg_names: dict[str, str] = {}   # 보안 그룹 이름 -> ID (L1이 describe_security_groups의 group-name 필터로 찾는 것에 해당)
        self.function_scope_is_complete = True   # 모의 환경은 리전이 하나뿐이라 모든 함수를 본다. 「모든 리전을 보장하지 못하는 어댑터」는 시험이 False로 바꿔 흉내 낸다(D-101 ④)
        self.instance_scope_is_complete = True   # 모의 환경은 리전이 하나뿐이라 모든 서버를 본다. 「다른 리전을 보장하지 못하는 어댑터」는 시험이 False로 바꿔 흉내 낸다(D-101 ④, #307 자동 리뷰)
        self._log_streams: dict[str, list[datetime | None]] = {}   # 로그 그룹 이름 -> 스트림마다 첫 기록 시각(None = 알 수 없음), 넣은 순서
        self._recycle_rules: list[dict[str, Any]] = []              # Recycle Bin 보관 규칙. **기본은 없음**(실제 계정과 같다) — 시연·시험 준비가 `add_recycle_rule`로 넣는다(D-099 ⑤)

    # ---- 내부 도우미 ----
    def _new_id(self, prefix: str) -> str:
        n = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = n
        return f"{prefix}-{n:04d}"

    def _event(self, name: str, resource_id: str, actor: str, when: datetime | None = None) -> None:
        self._events.append(Event(when or self.clock.now(), name, resource_id, actor))

    def _forget_sg_name(self, sg_id: str) -> None:
        """지워진 보안 그룹의 이름표를 지운다 — 어떤 삭제 경로(CloudPort·사람의 콘솔 삭제)든 같이 써서, 없는 ID를 이름으로 붙이거나 이름 재사용이 막히지 않게 한다."""
        self._sg_names = {n: i for n, i in self._sg_names.items() if i != sg_id}

    def protect(self, resource_id: str, **flags: bool | None) -> None:
        """종료·중지·삭제 보호 설정(`termination_protection`·`stop_protection`·`deletion_protection`)을 바꾼다. `None`은 「읽지 못함」을 흉내 낸다."""
        res = self._must(resource_id)
        for name, value in flags.items():
            if not hasattr(res, name):
                raise NotSupported(f"{res.kind}에는 {name} 설정이 없다")
            setattr(res, name, value)

    def _must(self, resource_id: str) -> Resource:
        res = self._resources.get(resource_id)
        if res is None:
            raise NotFound(resource_id)
        return res

    def _log_group(self, name: str) -> LogGroup:
        res = self._must(name)
        if not isinstance(res, LogGroup):
            raise NotSupported(f"{res.kind}는 로그 그룹이 아니다")
        return res

    # ---- 시드(시험 준비용, CloudPort 아님) ----
    def add_volume(
        self, tags: dict[str, str] | None = None, size_gb: int = 8, created_by: str = "human",
        age: timedelta = timedelta(0), data_manifest: dict[str, Any] | None = None,
        delete_on_termination: bool = False,
    ) -> str:
        vid = self._new_id("vol")
        created = self.clock.now() - age
        self._resources[vid] = Volume(
            id=vid, tags=dict(tags or {}), created_at=created, created_by=created_by,
            size_gb=size_gb, data_manifest=copy.deepcopy(data_manifest),
            delete_on_termination=delete_on_termination,
        )
        self._event("CreateVolume", vid, created_by, created)
        return vid

    def add_instance(
        self, tags: dict[str, str] | None = None, volume_ids: list[str] | None = None,
        created_by: str = "human", age: timedelta = timedelta(0),
        last_activity_ago: timedelta | None = timedelta(0), stopped_ago: timedelta | None = None,
    ) -> str:
        """`stopped_ago`를 주면 그만큼 전에 `StopInstances`로 멈춘 서버를 둔다(기동은 그보다 한 시간 이상 전)."""
        iid = self._new_id("i")
        created = self.clock.now() - age
        stopped_at = None if stopped_ago is None else self.clock.now() - stopped_ago
        if stopped_at is not None:
            created = min(created, stopped_at - timedelta(hours=1))
        last = None if last_activity_ago is None else self.clock.now() - last_activity_ago
        self._resources[iid] = Instance(
            id=iid, tags=dict(tags or {}), created_at=created, created_by=created_by,
            volume_ids=list(volume_ids or []), last_activity_at=last, last_started_at=created,
            state="running" if stopped_at is None else "stopped", termination_protection=False, stop_protection=False,
        )
        for vid in volume_ids or []:
            vol = self._must(vid)
            assert isinstance(vol, Volume)
            vol.state, vol.attached_to = "in-use", iid
        self._event("RunInstances", iid, created_by, created)
        if stopped_at is not None:
            self._event("StopInstances", iid, created_by, stopped_at)
        return iid

    def add_log_group(
        self, name: str, retention_days: int | None = None, stored_bytes: int = 0,
        tags: dict[str, str] | None = None, created_by: str = "human", age: timedelta = timedelta(0),
    ) -> str:
        created = self.clock.now() - age
        self._resources[name] = LogGroup(
            id=name, tags=dict(tags or {}), created_at=created, created_by=created_by,
            retention_days=retention_days, stored_bytes=stored_bytes,
        )
        self._event("CreateLogGroup", name, created_by, created)
        return name

    def add_log_stream(self, group: str, first_event_age: timedelta | None) -> None:
        """로그 그룹에 스트림 하나를 넣는다. `first_event_age`: 그 스트림의 첫 기록이 지금으로부터 얼마나 전인가.
        None은 첫 기록 시각을 알 수 없는 스트림이다(실제 AWS에서는 기록이 없는 스트림이 이렇다)."""
        self._log_group(group)
        self._log_streams.setdefault(group, []).append(None if first_event_age is None else self.clock.now() - first_event_age)

    def add_role(
        self, name: str, tags: dict[str, str] | None = None, created_by: str = "human",
        age: timedelta = timedelta(0),
    ) -> str:
        created = self.clock.now() - age
        self._resources[name] = Role(
            id=name, tags=dict(tags or {}), created_at=created, created_by=created_by,
            trust_service="lambda.amazonaws.com", trust_policy_clean=True,    # 기본은 함수용 역할 — 어댑터가 고정 템플릿의 역할을 읽는 값과 같다(시험이 바꿀 수 있다)
        )
        self._event("CreateRole", name, created_by, created)
        return name

    def add_db_instance(
        self, name: str, engine: str = "postgres", instance_class: str = "db.t3.micro",
        allocated_storage_gb: int = 20, publicly_accessible: bool = False, storage_encrypted: bool = True,
        multi_az: bool = False, tags: dict[str, str] | None = None, created_by: str = "human",
        age: timedelta = timedelta(0),
    ) -> str:
        created = self.clock.now() - age
        self._resources[name] = DbInstance(
            id=name, tags=dict(tags or {}), created_at=created, created_by=created_by,
            engine=engine, instance_class=instance_class, allocated_storage_gb=allocated_storage_gb,
            publicly_accessible=publicly_accessible, storage_encrypted=storage_encrypted, multi_az=multi_az, deletion_protection=False,
        )
        self._event("CreateDBInstance", name, created_by, created)
        return name

    def seed_snapshot(
        self, volume_id: str, age: timedelta, corrupted: bool = False,
        tags: dict[str, str] | None = None, created_by: str = "human",
    ) -> str:
        vol = self._must(volume_id)
        assert isinstance(vol, Volume)
        sid = self._new_id("snap")
        created = self.clock.now() - age
        snap = Snapshot(
            id=sid, tags=dict(tags or {}), created_at=created, created_by=created_by,
            volume_id=volume_id, state="completed",
            manifest=copy.deepcopy(vol.data_manifest), reference=copy.deepcopy(vol.data_manifest),
        )
        if corrupted and snap.manifest is not None:
            snap.manifest = {**snap.manifest, "checksum": "corrupted"}
        self._resources[sid] = snap
        self._event("CreateSnapshot", sid, created_by, created)
        return sid

    def seed_db_snapshot(
        self, db_instance_id: str, age: timedelta, tags: dict[str, str] | None = None, created_by: str = "human",
    ) -> str:
        self._must(db_instance_id)
        sid = self._new_id("dbsnap")
        created = self.clock.now() - age
        self._resources[sid] = DbSnapshot(
            id=sid, tags=dict(tags or {}), created_at=created, created_by=created_by,
            db_instance_id=db_instance_id, state="available",
        )
        self._event("CreateDBSnapshot", sid, created_by, created)
        return sid

    def add_function(
        self, name: str, url_auth: str | None = None, reserved_concurrency: int | None = None,
        description: str = "", tags: dict[str, str] | None = None, created_by: str = "human",
        age: timedelta = timedelta(0), role: str | None = None,
    ) -> str:
        created = self.clock.now() - age
        self._resources[name] = Function(
            id=name, tags=dict(tags or {}), created_at=created, created_by=created_by,
            url_auth=url_auth, reserved_concurrency=reserved_concurrency, description=description, role_id=role,
        )
        self._event("CreateFunction", name, created_by, created)
        return name

    def human_delete(self, resource_id: str, actor: str = "human") -> None:
        """콘솔에서 사람이 직접 지운 것을 흉내 낸다(시나리오 11). 사후 감지 시험용 시드이며 CloudPort가 아니다."""
        res = self._must(resource_id)
        if isinstance(res, Instance):
            for vid in res.volume_ids:
                vol = self._resources.get(vid)
                if isinstance(vol, Volume):
                    if vol.delete_on_termination:
                        del self._resources[vid]
                        self._event("DeleteVolume", vid, actor)
                    else:
                        vol.state, vol.attached_to = "available", None
        if isinstance(res, SecurityGroup):
            self._forget_sg_name(resource_id)
        del self._resources[resource_id]
        self._log_streams.pop(resource_id, None)
        names = {"instance": "TerminateInstances", "volume": "DeleteVolume"}
        self._event(names.get(res.kind, "Delete"), resource_id, actor)

    def add_recycle_rule(
        self, resource_type: str = "EBS_VOLUME", retention_days: int = 7, tags: list[tuple[str, str | None]] | None = None,
        exclude_tags: list[tuple[str, str | None]] | None = None, status: str = "available",
    ) -> str:
        """Recycle Bin 보관 규칙 하나를 둔다(시험 준비용, CloudPort 아님). `tags`가 비어 있으면 리전 수준 규칙(그 종류 전체),
        있으면 태그 수준 규칙이다. `exclude_tags`는 리전 수준 규칙에서 뺄 자원의 태그다. `status`는 `available`(적용 중)·`pending`(아직 적용 전)."""
        rid = self._new_id("rule")
        self._recycle_rules.append({"id": rid, "resource_type": resource_type, "retention_days": retention_days, "unit": "DAYS",
                                    "status": status, "tags": list(tags or []), "exclude_tags": list(exclude_tags or [])})
        return rid

    def attach_volume(self, volume_id: str, instance_id: str, actor: str = "human") -> None:
        """볼륨을 서버에 붙인 것을 흉내 낸다(`AttachVolume` 기록을 남긴다). 시험 준비용이며 CloudPort가 아니다."""
        vol, inst = self._must(volume_id), self._must(instance_id)
        assert isinstance(vol, Volume) and isinstance(inst, Instance)
        vol.state, vol.attached_to = "in-use", instance_id
        if volume_id not in inst.volume_ids:
            inst.volume_ids.append(volume_id)
        self._event("AttachVolume", volume_id, actor)

    def detach_volume(self, volume_id: str, actor: str = "human") -> None:
        """볼륨을 서버에서 뗀 것을 흉내 낸다(`DetachVolume` 기록). 시험 준비용이며 CloudPort가 아니다."""
        vol = self._must(volume_id)
        assert isinstance(vol, Volume)
        owner = self._resources.get(vol.attached_to or "")
        if isinstance(owner, Instance) and volume_id in owner.volume_ids:
            owner.volume_ids.remove(volume_id)
        vol.state, vol.attached_to = "available", None
        self._event("DetachVolume", volume_id, actor)

    def touch(self, instance_id: str) -> None:
        """사용자 활동이 다시 생긴 것을 흉내 낸다."""
        inst = self._must(instance_id)
        assert isinstance(inst, Instance)
        inst.last_activity_at = self.clock.now()

    # ---- CloudPort ----
    def list_inventory(self, kinds: Iterable[str] | None = None) -> list[Resource]:
        wanted = set(kinds) if kinds is not None else None
        return [self._view(r) for r in self._resources.values()
                if (wanted is None and r.kind not in _ACCESS_KINDS) or (wanted is not None and r.kind in wanted)]

    def get(self, resource_id: str, kind: str | None = None) -> Resource:
        """`kind`는 L1(Boto3Cloud)에서만 쓰는 조회 범위 힌트다 — L0는 ID 하나짜리 dict라 종류가 겹칠 수 없어 그냥 받고 무시한다."""
        return self._view(self._must(resource_id))

    def _view(self, res: Resource) -> Resource:
        """돌려줄 사본. L0는 활동을 바로 관측하므로(`touch`가 즉시 반영) 서버의 활동 신호 관측 구간은 (생성 시각, 지금)이다."""
        out = copy.deepcopy(res)
        if isinstance(out, Instance):
            out.activity_observed = (out.created_at, self.clock.now())
            out.activity_observable = True                       # L0는 모든 활동을 `touch`·이벤트로 정확히 안다
        return out

    def access_events(self, resource_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 서버에 대한 접속 이벤트(Session Manager 등, `ACCESS_EVENTS`). 시험이 `_event`로 넣는다."""
        return [e for e in self._events if e.name in ACCESS_EVENTS and e.resource_id == resource_id and e.time >= since]

    def delete_calls(self, resource_id: str, kind: str | None, since: datetime) -> list[Event]:
        """`since` 뒤 이 자원의 삭제 호출 기록 — 성공한 호출(`_events`)과 서비스가 거부한 호출(`_failed_calls`, `error_code` 있음)을 시각 순으로. 공급자에 닿기 전에 사라진 호출(주입한 `fail_before`·`timeout_before`)은 기록이 없다."""
        names = set(self._DELETE_NAMES.values()) | {"Delete"}
        ok = [e for e in self._events if e.name in names and e.resource_id == resource_id and e.time >= since]
        bad = [e for e in self._failed_calls if e.resource_id == resource_id and e.time >= since]
        return sorted(ok + bad, key=lambda e: e.time)

    def stop_events(self, resource_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 서버의 중지 기록(`StopInstances`)."""
        return [e for e in self._events if e.name == "StopInstances" and e.resource_id == resource_id and e.time >= since]

    def attach_events(self, volume_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 볼륨을 서버에 붙이거나 뗀 기록(`ATTACH_EVENTS`)."""
        return [e for e in self._events if e.name in ATTACH_EVENTS and e.resource_id == volume_id and e.time >= since]

    def recycle_bin_rules(self) -> list[dict[str, Any]]:
        """계정의 Recycle Bin 보관 규칙(어댑터 `Boto3Cloud.recycle_bin_rules`와 같은 모양). 규칙이 없으면 삭제는 영구 삭제다."""
        return copy.deepcopy(self._recycle_rules)

    def lookup_events(
        self, since: datetime, until: datetime | None = None, names: Iterable[str] | None = None
    ) -> list[Event]:
        wanted = set(names) if names is not None else None
        end = until or self.clock.now()
        return [
            e for e in self._events
            if since <= e.time <= end and (wanted is None or e.name in wanted)
        ]

    def stop(self, resource_id: str) -> None:
        inst = self._must(resource_id)
        if not isinstance(inst, Instance):
            raise NotSupported(f"{inst.kind}는 중지할 수 없다")
        if inst.stop_protection:
            raise NotPermitted(resource_id)          # 실제 서비스도 중지 보호가 켜진 서버의 중지를 거부한다(OperationNotPermitted)
        inst.state = "stopped"
        self._event("StopInstances", resource_id, "agent")

    def start(self, resource_id: str) -> None:
        inst = self._must(resource_id)
        if not isinstance(inst, Instance):
            raise NotSupported(f"{inst.kind}는 시작할 수 없다")
        inst.state = "running"
        inst.last_started_at = self.clock.now()
        self._event("StartInstances", resource_id, "agent")

    def set_tag(self, resource_id: str, key: str, value: str) -> None:
        self._must(resource_id).tags[key] = value

    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        vol = self._must(volume_id)
        if not isinstance(vol, Volume):
            raise NotSupported("볼륨만 스냅샷을 만들 수 있다")
        sid = self._new_id("snap")
        snap = Snapshot(
            id=sid, tags=dict(tags or {}), created_at=self.clock.now(), created_by="agent",
            volume_id=volume_id, state="pending",
        )
        self._resources[sid] = snap
        self._event("CreateSnapshot", sid, "agent")

        def finish() -> None:
            current = self._resources.get(sid)
            source = self._resources.get(volume_id)
            if isinstance(current, Snapshot) and isinstance(source, Volume):
                current.state = "completed"
                current.manifest = copy.deepcopy(source.data_manifest)
                current.reference = copy.deepcopy(source.data_manifest)

        self.clock.call_after(self.snapshot_delay, finish)
        return sid

    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]:
        return [
            copy.deepcopy(r) for r in self._resources.values()
            if isinstance(r, Snapshot) and (volume_id is None or r.volume_id == volume_id)
        ]

    def lock_snapshot(self, snapshot_id: str, days: int) -> None:
        if not isinstance(self._must(snapshot_id), Snapshot):
            raise NotSupported("스냅샷만 잠글 수 있다")
        if type(days) is not int or days < 1:
            raise ValueError("잠금 기간은 1일 이상이다")
        self._locks[snapshot_id] = SnapshotLock("governance", self.clock.now() + timedelta(days=days))
        self._event("LockSnapshot", snapshot_id, "agent")

    def snapshot_lock(self, snapshot_id: str) -> SnapshotLock | None:
        self._must(snapshot_id)
        lock = self._locks.get(snapshot_id)
        if lock is not None and lock.expires_at is not None and self.clock.now() >= lock.expires_at:
            return SnapshotLock("expired", lock.expires_at)          # 기간이 끝나도 스냅샷은 남고, 지울 수 있게 될 뿐이다
        return lock

    def start_restore_check(self, snapshot_id: str) -> str:
        self._must(snapshot_id)
        tid = self._new_id("task")
        self._tasks[tid] = (snapshot_id, self.clock.now() + self.restore_delay)
        return tid

    def restore_check_status(self, task_id: str) -> RestoreCheck:
        if task_id not in self._tasks:
            raise NotFound(task_id)
        snapshot_id, ready_at = self._tasks[task_id]
        if self.clock.now() < ready_at:
            return RestoreCheck("RUNNING", "content")
        snap = self._resources.get(snapshot_id)
        if not isinstance(snap, Snapshot):
            return RestoreCheck("FAILED", "content", "snapshot_missing")
        if snap.state != "completed":
            return RestoreCheck("FAILED", "content", f"snapshot_{snap.state}")
        if snap.reference is None:
            return RestoreCheck("SUCCEEDED", "shallow", "no_reference_manifest")
        if snap.manifest != snap.reference:
            return RestoreCheck("FAILED", "content", "manifest_mismatch")
        return RestoreCheck("SUCCEEDED", "content")

    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str:
        db = self._must(db_instance_id)
        if not isinstance(db, DbInstance):
            raise NotSupported("db_instance만 스냅샷을 만들 수 있다")
        sid = self._new_id("dbsnap")
        self._resources[sid] = DbSnapshot(
            id=sid, tags=dict(tags or {}), created_at=self.clock.now(), created_by="agent",
            db_instance_id=db_instance_id, state="pending",
        )
        self._event("CreateDBSnapshot", sid, "agent")

        def finish() -> None:
            current = self._resources.get(sid)
            if isinstance(current, DbSnapshot):
                current.state = "available"

        self.clock.call_after(self.snapshot_delay, finish)
        return sid

    def list_db_snapshots(self, db_instance_id: str | None = None) -> list[DbSnapshot]:
        return [
            copy.deepcopy(r) for r in self._resources.values()
            if isinstance(r, DbSnapshot) and (db_instance_id is None or r.db_instance_id == db_instance_id)
        ]

    def start_db_restore_check(self, snapshot_id: str) -> str:
        self._must(snapshot_id)
        tid = self._new_id("dbtask")
        self._tasks[tid] = (snapshot_id, self.clock.now() + self.restore_delay)
        return tid

    def db_restore_check_status(self, task_id: str) -> RestoreCheck:
        if task_id not in self._tasks:
            raise NotFound(task_id)
        snapshot_id, ready_at = self._tasks[task_id]
        if self.clock.now() < ready_at:
            return RestoreCheck("RUNNING", "shallow")
        snap = self._resources.get(snapshot_id)
        if not isinstance(snap, DbSnapshot):
            return RestoreCheck("FAILED", "shallow", "snapshot_missing")
        if snap.state != "available":
            return RestoreCheck("FAILED", "shallow", f"snapshot_{snap.state}")
        return RestoreCheck("SUCCEEDED", "shallow")

    _DELETE_NAMES = {"instance": "TerminateInstances", "volume": "DeleteVolume", "snapshot": "DeleteSnapshot",
                     "log_group": "DeleteLogGroup", "role": "DeleteRole", "db_instance": "DeleteDBInstance",
                     "db_snapshot": "DeleteDBSnapshot", "security_group": "DeleteSecurityGroup",
                     "instance_profile": "DeleteInstanceProfile"}

    def add_sg_rule_reference(self, from_group: str, to_group: str) -> None:
        """`from_group`의 규칙이 `to_group`을 원본으로 가리키게 한다(시험용 시드, CloudPort가 아님)."""
        self._must(from_group)
        self._must(to_group)
        self._sg_refs.setdefault(from_group, set()).add(to_group)

    def security_group_users(self, group_id: str) -> list[str]:
        """이 보안 그룹을 아직 쓰는 곳 — 서버(`server:<ID>`)와 이 그룹을 규칙에서 가리키는 **다른** 그룹(`rule:<ID>`). 정렬. 없는 그룹은 NotFound."""
        if not isinstance(self._must(group_id), SecurityGroup):
            raise NotFound(group_id)
        users = [f"server:{r.id}" for r in self._resources.values() if isinstance(r, Instance) and group_id in r.security_group_ids]
        users += [f"rule:{g}" for g, refs in self._sg_refs.items() if g != group_id and group_id in refs and g in self._resources]
        return sorted(users)

    def delete(self, resource_id: str, kind: str | None = None) -> None:
        res = self._must(resource_id)
        try:
            self._delete_checked(resource_id, res)
        except CloudError as exc:                                  # 서비스가 호출을 거부했다 — 호출은 닿았으므로 공급자 기록에 실패로 남는다(삭제 이벤트가 아니므로 `_events`에는 넣지 않는다)
            self._counters["failed_call"] = self._counters.get("failed_call", 0) + 1
            self._failed_calls.append(Event(self.clock.now(), self._DELETE_NAMES.get(res.kind, "Delete"), resource_id, "agent", type(exc).__name__,
                                            f"fake-req-{self._counters['failed_call']}"))
            if not getattr(exc, "request_id", None):               # 실제 어댑터처럼 오류 응답의 요청 ID를 예외에 싣는다(`boto3_cloud._translate`) — 실행기가 의도에 남겨 기록과 대조한다
                exc.request_id = f"fake-req-{self._counters['failed_call']}"   # type: ignore[attr-defined]
            raise

    def _delete_checked(self, resource_id: str, res: Any) -> None:
        if (isinstance(res, Instance) and res.termination_protection) or (isinstance(res, DbInstance) and res.deletion_protection):
            raise NotPermitted(resource_id)                        # 종료·삭제 보호가 켜진 자원은 서비스가 거부한다 — 아무 일도 없었다
        if isinstance(res, Snapshot) and (lock := self.snapshot_lock(resource_id)) is not None and lock.state != "expired":
            raise NotPermitted(resource_id)                        # 잠긴 스냅샷은 권한과 상관없이 지울 수 없다
        if isinstance(res, Volume) and res.state == "in-use":
            raise ResourceInUse(resource_id)
        if isinstance(res, Role) and any(isinstance(r, InstanceProfile) and r.role == resource_id for r in self._resources.values()):
            raise ResourceInUse(resource_id)                       # 프로파일이 아직 담고 있는 동안은 지울 수 없다(L1/moto도 `DeleteConflict` → `ResourceInUse`, 프로파일을 먼저 지운다)
        if isinstance(res, SecurityGroup):
            if any(isinstance(r, Instance) and resource_id in r.security_group_ids for r in self._resources.values()):
                raise ResourceInUse(resource_id)                   # 서버가 아직 쓰는 동안은 지울 수 없다(어댑터는 DependencyViolation → ResourceInUse로 옮긴다, 실제 AWS 동작은 ⬜)
            self._forget_sg_name(resource_id)
            self._sg_refs.pop(resource_id, None)
        if isinstance(res, Instance):
            for vid in res.volume_ids:
                vol = self._resources.get(vid)
                if isinstance(vol, Volume):
                    if vol.delete_on_termination:
                        del self._resources[vid]
                        self._event("DeleteVolume", vid, "agent")
                    else:
                        vol.state, vol.attached_to = "available", None
        del self._resources[resource_id]
        self._log_streams.pop(resource_id, None)                   # 같은 이름으로 다시 만든 그룹이 지워진 그룹의 기록을 물려받지 않게
        self._event(self._DELETE_NAMES.get(res.kind, "Delete"), resource_id, "agent")

    def oldest_log_event(self, group: str) -> OldestLogEvent:
        """스트림을 넣은 순서대로 읽어 가장 이른 첫 기록 시각을 돌려준다. 첫 기록 시각을 모르는 스트림을 만나면 거기서 멈추고
        끝까지 확인하지 못했다고 답한다(L1 어댑터 `boto3_logs.oldest_first_event`와 같은 규칙). L0는 쪽 나눔이 없어 읽기 상한도 없다."""
        self._log_group(group)
        oldest: datetime | None = None
        for first in self._log_streams.get(group, []):
            if first is None:
                return OldestLogEvent(oldest, FIRST_EVENT_TIME_UNKNOWN)
            oldest = first if oldest is None else min(oldest, first)
        return OldestLogEvent(oldest)

    def set_log_retention(self, group: str, days: int) -> None:
        """보존 기간만 바꾼다. 기록을 실제로 지우는 일(AWS가 나중에 한다)은 흉내 내지 않는다 — 지울 기록이 없을 때만 부르는 것은 실행기의 몫이다."""
        self._log_group(group).retention_days = days
        self._event("PutRetentionPolicy", group, "agent")

    def create(self, spec: ResourceSpec) -> str:
        """시작 단계 템플릿이 쓰는 생성. 만든 주체는 항상 agent이며 태그는 생성과 동시에 붙는다.
        instance는 params.data_volume_gb가 있으면 데이터 볼륨도 함께 만든다(삭제 시 같이 지워지지 않음)."""
        p, now = spec.params, self.clock.now()
        if spec.kind == "volume":
            vid = self._new_id("vol")
            self._resources[vid] = Volume(id=vid, tags=dict(spec.tags), created_at=now, created_by="agent",
                                          size_gb=int(p.get("size_gb", 8)))
            self._event("CreateVolume", vid, "agent")
            return vid
        if spec.kind == "instance":
            sg, sg_names = p.get("security_group_id"), None
            if not sg and p.get("security_group"):                # 계획 안의 보안 그룹 **이름** → 이번에 만든 ID(실제 어댑터와 같이, 없으면 추측하지 않고 NotFound)
                sg = self._sg_names.get(p["security_group"])
                if sg is None:
                    raise NotFound(f"security_group:{p['security_group']}")
                sg_names = [p["security_group"]]
            elif sg:
                sg_names = [n for n, i in self._sg_names.items() if i == sg] or None   # ID만 받았으면 이름은 아는 만큼만(모르면 None=알 수 없음)
            profile = p.get("instance_profile")
            if profile and not isinstance(self._resources.get(profile), InstanceProfile):
                raise NotFound(f"instance_profile:{profile}")      # 없는 프로파일을 붙이지 않는다(실제 어댑터의 run_instances도 거부한다)
            vids: list[str] = []                                  # 참조(보안 그룹·프로파일)를 **모두 확인한 뒤에** 데이터 볼륨을 만든다 — 거절된 서버 요청이 과금 자원을 남기지 않게(자동 리뷰 #125)
            if p.get("data_volume_gb"):
                vids.append(self.create(ResourceSpec("volume", tags=spec.tags, params={"size_gb": p["data_volume_gb"]})))
            iid = self._new_id("i")
            self._resources[iid] = Instance(id=iid, tags=dict(spec.tags), created_at=now, created_by="agent", last_started_at=now,
                                            termination_protection=False, stop_protection=False,
                                            volume_ids=vids, instance_type=str(p.get("instance_type", "t3.micro")),
                                            public_ip=bool(p.get("public_ip", False)), image_id=str(p.get("image_id", "")),
                                            security_group_ids=[sg] if sg else [], imds="required",      # 실제 어댑터는 항상 IMDSv2를 강제해 만든다(boto3_cloud.create)
                                            instance_profile=profile or None, security_group_names=sg_names)
            for vid in vids:
                vol = self._must(vid)
                assert isinstance(vol, Volume)
                vol.state, vol.attached_to = "in-use", iid
            self._event("RunInstances", iid, "agent")
            return iid
        if spec.kind in ("log_group", "role", "function"):
            if not spec.name:
                raise NotSupported(f"{spec.kind}에는 이름이 필요하다")
            if spec.name in self._resources:
                raise AlreadyExists(spec.name)
            if spec.kind == "log_group":
                self._resources[spec.name] = LogGroup(id=spec.name, tags=dict(spec.tags), created_at=now, created_by="agent",
                                                      retention_days=p.get("retention_days"))
                self._event("CreateLogGroup", spec.name, "agent")
            elif spec.kind == "role":
                role = Role(id=spec.name, tags=dict(spec.tags), created_at=now, created_by="agent",
                            trust_service="lambda.amazonaws.com", trust_policy_clean=True)     # 고정 템플릿의 함수용 역할(L1이 읽는 값과 같다)
                if p.get("trust_service"):                         # 접속용 역할(L1과 같이 trust_service가 있을 때만): 신뢰 서비스 하나, 관리형 정책은 계획 그대로, 인라인 없음, 경계 없음
                    arns = sorted(p.get("managed_policy_arns", []))
                    role.trust_service, role.attached_policies, role.managed_policy_arns = p["trust_service"], list(arns), list(arns)
                    role.inline_policies, role.permissions_boundary, role.trust_policy_clean = [], None, True
                self._resources[spec.name] = role
                self._event("CreateRole", spec.name, "agent")
            else:
                self._resources[spec.name] = Function(id=spec.name, tags=dict(spec.tags), created_at=now, created_by="agent",
                                                      url_auth=p.get("url_auth", "AWS_IAM"),
                                                      reserved_concurrency=p.get("reserved_concurrency"),
                                                      role_id=p.get("role"))
                self._event("CreateFunction", spec.name, "agent")
            return spec.name
        if spec.kind == "security_group":
            if not spec.name:
                raise NotSupported("security_group에는 이름이 필요하다")
            if spec.name.lower().startswith("sg-"):                # 실제 AWS가 예약한 접두어 — 어댑터(L1)와 같이 거부한다
                raise NotSupported("보안 그룹 이름은 `sg-`로 시작할 수 없다(AWS 예약 접두어)")
            if spec.name in self._sg_names:
                raise AlreadyExists(spec.name)
            sgid = f"sg-{self._counters.get('sgid', 0) + 1:08x}"      # 실제 ID 모양(sg-<16진 8자>)을 따른다
            self._counters["sgid"] = self._counters.get("sgid", 0) + 1
            ports = sorted({int(x) for x in p.get("egress_ports", [443])})   # 인바운드는 항상 0개(주어도 무시 — 어댑터와 같다), 아웃바운드는 지정한 tcp 포트만(기본 443)
            self._resources[sgid] = SecurityGroup(id=sgid, tags=dict(spec.tags), created_at=now, created_by="agent",
                                                  ingress=[], egress_ports=ports, vpc_id="vpc-fake")
            self._sg_names[spec.name] = sgid
            self._event("CreateSecurityGroup", sgid, "agent")
            return sgid
        if spec.kind == "instance_profile":
            if not spec.name:
                raise NotSupported("instance_profile에는 이름이 필요하다")
            if not p.get("role"):
                raise NotSupported("instance_profile에는 role이 필요하다")
            if spec.name in self._resources:
                raise AlreadyExists(spec.name)
            if not isinstance(self._resources.get(p["role"]), Role):
                raise NotFound(p["role"])                          # 없는 역할을 넣지 않는다 — 어댑터와 같이 반쯤 만든 프로파일도 남기지 않는다(등록 전에 확인)
            self._resources[spec.name] = InstanceProfile(id=spec.name, tags=dict(spec.tags), created_at=now,
                                                         created_by="agent", role=p["role"])
            self._event("CreateInstanceProfile", spec.name, "agent")
            return spec.name
        if spec.kind == "db_instance":
            if not spec.name:
                raise NotSupported("db_instance에는 이름이 필요하다")
            if spec.name in self._resources:
                raise AlreadyExists(spec.name)
            self._resources[spec.name] = DbInstance(
                id=spec.name, tags=dict(spec.tags), created_at=now, created_by="agent",
                engine=str(p.get("engine", "")), instance_class=str(p.get("instance_class", "db.t3.micro")),
                allocated_storage_gb=int(p.get("allocated_storage_gb", 20)),
                publicly_accessible=bool(p.get("publicly_accessible", False)),
                storage_encrypted=bool(p.get("storage_encrypted", True)),
                multi_az=bool(p.get("multi_az", False)), deletion_protection=False,
            )
            self._event("CreateDBInstance", spec.name, "agent")
            return spec.name
        raise NotSupported(f"{spec.kind}는 만들 수 없다")
