"""boto3 어댑터 — DB 인스턴스·DB 스냅샷 읽기와 DB 스냅샷 생성·복원 확인.
`Boto3Cloud`의 믹스인이다. `boto3_cloud`를 가져오지 않는다."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .expiry_day import expiry_day
from .model import DbInstance, DbSnapshot, RestoreCheck
from .port import CloudUnavailable, NotFound, NotPermitted
from .tag_keys import responsible_tag_key


class _DbMixin:
    def _db_instance_from(self, d: dict[str, Any]) -> DbInstance:
        tags = self._tags(self.rds.list_tags_for_resource(ResourceName=d["DBInstanceArn"]).get("TagList"))
        return DbInstance(
            id=d["DBInstanceIdentifier"], tags=tags, created_at=d["InstanceCreateTime"],
            engine=d.get("Engine", ""), instance_class=d.get("DBInstanceClass", ""),
            allocated_storage_gb=d.get("AllocatedStorage", 0),
            publicly_accessible=d.get("PubliclyAccessible", False),
            storage_encrypted=d.get("StorageEncrypted", False),
            multi_az=d.get("MultiAZ", False), state=d.get("DBInstanceStatus", ""),
            deletion_protection=d.get("DeletionProtection") if isinstance(d.get("DeletionProtection"), bool) else None,   # 응답에 없으면 「모름」(D-099 3번)
        )

    def _delete_db_instance(self, resource_id: str) -> None:
        """DB를 지운다. 삭제 보호 때문에 거부되면 `NotPermitted`(아무 일도 없었다)로 옮긴다. `InvalidParameterCombination`은 다른 검증 오류에도 쓰는 코드라
        **보호가 켜진 것을 다시 읽어 확인한 경우에만** 옮기고, 아니면 원래 오류를 그대로 낸다."""
        try:
            self.rds.delete_db_instance(DBInstanceIdentifier=resource_id, SkipFinalSnapshot=True)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "InvalidParameterCombination":
                protected = self._db_deletion_protected(resource_id)
                if protected is True:
                    raise NotPermitted("DeletionProtection") from exc
                if protected is None:                              # 다시 읽지 못했다 — 보호 때문인지 모른다. 「보호 없음」으로 읽고 원본 예외를 새게 하지 않는다(실행기가 결과 불명으로 기록한다)
                    raise CloudUnavailable("db_protection_unverified") from exc
            raise

    def _db_deletion_protected(self, resource_id: str) -> bool | None:
        """삭제 보호가 켜져 있는가 — True·False, 다시 읽지 못했으면 None(모름). 「읽지 못함」을 「꺼짐」으로 돌려주면 안 된다."""
        try:
            value = self.rds.describe_db_instances(DBInstanceIdentifier=resource_id)["DBInstances"][0].get("DeletionProtection")
        except (ClientError, BotoCoreError, KeyError, IndexError):
            return None
        return value if isinstance(value, bool) else None

    def _db_instances(self) -> list[DbInstance]:
        out: list[DbInstance] = []
        for page in self.rds.get_paginator("describe_db_instances").paginate():
            out.extend(self._db_instance_from(d) for d in page["DBInstances"])
        return out

    def _db_instance_detail(self, resource_id: str) -> DbInstance | None:
        try:
            r = self.rds.describe_db_instances(DBInstanceIdentifier=resource_id)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "DBInstanceNotFound":
                return None
            raise
        return self._db_instance_from(r["DBInstances"][0])

    def _db_instance_arn(self, resource_id: str) -> str | None:
        """RDS 식별자는 EC2처럼 접두어로 종류를 구분할 수 없어 존재 여부를 직접 조회한다."""
        try:
            r = self.rds.describe_db_instances(DBInstanceIdentifier=resource_id)
            return r["DBInstances"][0]["DBInstanceArn"]
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "DBInstanceNotFound":
                return None
            raise

    def _db_snapshots(self, db_instance_id: str | None = None) -> list[DbSnapshot]:
        kw: dict[str, Any] = {"SnapshotType": "manual"}   # 자동 백업(예약 스냅샷)은 이 어댑터가 모르는 것으로 두고 뺀다
        if db_instance_id is not None:
            kw["DBInstanceIdentifier"] = db_instance_id
        out: list[DbSnapshot] = []
        for page in self.rds.get_paginator("describe_db_snapshots").paginate(**kw):
            out.extend(self._db_snapshot_from(s) for s in page["DBSnapshots"])
        return out

    def _db_snapshot_from(self, s: dict[str, Any]) -> DbSnapshot:
        tags = self._tags(self.rds.list_tags_for_resource(ResourceName=s["DBSnapshotArn"]).get("TagList"))
        status = s.get("Status", "")
        state = status if status in ("available", "failed") else "pending"  # RDS는 creating·deleting 등 더 세분화하지만 게이트는 이 셋만 본다
        return DbSnapshot(id=s["DBSnapshotIdentifier"], tags=tags, created_at=s["SnapshotCreateTime"],
                          db_instance_id=s["DBInstanceIdentifier"], state=state)

    def _db_snapshot_detail(self, resource_id: str) -> DbSnapshot | None:
        """DB 스냅샷 한 건을 이름으로 직접 읽는다(전체 목록을 읽지 않는다). 없으면 None."""
        try:
            r = self.rds.describe_db_snapshots(DBSnapshotIdentifier=resource_id)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "DBSnapshotNotFound":
                return None
            raise
        return self._db_snapshot_from(r["DBSnapshots"][0]) if r["DBSnapshots"] else None

    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str:
        sid = f"sg-dbsnap-{uuid.uuid4().hex[:8]}"
        kw: dict[str, Any] = {"DBInstanceIdentifier": db_instance_id, "DBSnapshotIdentifier": sid}
        if tags:
            kw["Tags"] = [{"Key": k, "Value": v} for k, v in tags.items()]
        self.rds.create_db_snapshot(**kw)
        return sid

    def list_db_snapshots(self, db_instance_id: str | None = None) -> list[DbSnapshot]:
        return self._db_snapshots(db_instance_id)

    def start_db_restore_check(self, snapshot_id: str) -> str:
        """얕은 검증: 스냅샷에서 임시 DB 인스턴스 복원을 **요청**한다. RDS 복원은 수 분 걸리고 요청 직후 상태는 대개
        creating이라, 여기서 바로 판정하면 "요청이 접수됐는지"만 보고 "실제로 복원이 됐는지"는 보지 못한다
        (암호화 키 접근 상실 등 복원이 끝난 뒤에야 드러나는 실패를 놓친다). 최종 판정은 `db_restore_check_status`가
        실제 상태를 반복 조회해 내린다(디스크 쪽과 달리 RDS는 creating을 성공으로 볼 근거가 없다).
        **실제 AWS 권한은 아직 확인되지 않았다**(정리용 IAM 정책 v03에는 이 작업이 없다 ⬜, 모의 환경에서만 확인했다)."""
        tid = f"dbtask-{uuid.uuid4().hex[:8]}"
        try:
            snaps = self.rds.describe_db_snapshots(DBSnapshotIdentifier=snapshot_id)["DBSnapshots"]
        except ClientError as exc:
            self._checks[tid] = RestoreCheck("FAILED", "shallow", exc.response["Error"]["Code"])
            return tid
        if not snaps or snaps[0]["Status"] != "available":
            self._checks[tid] = RestoreCheck("FAILED", "shallow", "snapshot_not_available")
            return tid
        temp_id = f"sg-restore-{uuid.uuid4().hex[:8]}"
        # expires를 붙여둔다 — db_restore_check_status가 삭제에 실패해 stuck_restore_dbs에 남아도,
        # 기존 만료 정리 흐름(find_expired)이 expires 태그로 이 임시 DB를 잡아 과금이 무한정 이어지지 않게 한다
        expires = (expiry_day(datetime.now(timezone.utc)) + timedelta(days=1)).isoformat()
        try:
            self.rds.restore_db_instance_from_db_snapshot(
                DBInstanceIdentifier=temp_id, DBSnapshotIdentifier=snapshot_id, PubliclyAccessible=False,
                Tags=[{"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"},
                      {"Key": responsible_tag_key(), "Value": "server-guard"}, {"Key": "expires", "Value": expires}])
        except ClientError as exc:
            self._checks[tid] = RestoreCheck("FAILED", "shallow", exc.response["Error"]["Code"])
            return tid
        self._db_restore_tasks[tid] = temp_id   # 아직 끝나지 않았다 — db_restore_check_status가 완료될 때까지 RUNNING을 돌려준다
        return tid

    _DB_RESTORE_PENDING = {"creating", "backing-up", "configuring-enhanced-monitoring", "modifying", "starting"}

    def db_restore_check_status(self, task_id: str) -> RestoreCheck:
        if task_id in self._checks:          # 이미 끝났다(성공·실패 모두) — 임시 DB는 이미 지웠다
            return self._checks[task_id]
        temp_id = self._db_restore_tasks.get(task_id)
        if temp_id is None:
            raise NotFound(task_id)
        try:
            state = self.rds.describe_db_instances(DBInstanceIdentifier=temp_id)["DBInstances"][0]["DBInstanceStatus"]
        except ClientError as exc:
            self._checks[task_id] = RestoreCheck("FAILED", "shallow", exc.response["Error"]["Code"])
            del self._db_restore_tasks[task_id]
            return self._checks[task_id]
        if state in self._DB_RESTORE_PENDING:
            return RestoreCheck("RUNNING", "shallow")   # 아직 끝나지 않았다 — 임시 DB는 그대로 두고 다음에 다시 물어본다
        try:
            self.rds.delete_db_instance(DBInstanceIdentifier=temp_id, SkipFinalSnapshot=True)
        except ClientError:
            self.stuck_restore_dbs.add(temp_id)   # 판정과 별도로 추적한다(복원 성공·실패와 무관하게 과금이 이어질 수 있다)
        ok = state == "available"
        self._checks[task_id] = RestoreCheck("SUCCEEDED" if ok else "FAILED", "shallow", "" if ok else f"db_{state}")
        del self._db_restore_tasks[task_id]
        return self._checks[task_id]
