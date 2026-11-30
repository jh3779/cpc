"""L1 어댑터 — boto3로 AWS(시험에서는 moto)에 같은 CloudPort 모양으로 말한다.

주의: 이 어댑터는 실제 AWS에 연결할 수도 있는 코드이지만, 이 저장소의 시험은 moto 안에서만 돌리며
자격증명도 가짜만 쓴다. 실제 연결(L2)은 별도 승인·최소 권한 키가 있을 때만 한다.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

import functools

import boto3
from botocore.exceptions import BotoCoreError, ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from .aws_session import DEFAULT_REGION
from .model import (DbInstance, DbSnapshot, Event, Function, Instance, InstanceProfile, LogGroup, RestoreCheck, Resource, ResourceSpec, Role,
                    SecurityGroup, Snapshot, Volume)
from .port import (
    DB_KINDS, METHODS, AccessDenied, AlreadyExists, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound, NotSupported,
    PartiallyCreated, ResourceInUse,
)


class Boto3Cloud:
    TAGS_NOT_READ = frozenset({"log_group", "function"})    # 이 어댑터는 이 종류의 태그를 읽지 않는다(`_log_groups`·`_functions`가 `tags={}`) — 생성 뒤 재확인이 '없음'으로 오판하지 않는다(`provision.tags_not_read`). 읽으려면 `logs:ListTagsForLogGroup`·`lambda:ListTags` 권한이 필요하다 ⬜
    def __init__(self, region: str = DEFAULT_REGION, session: Any | None = None,
                 activity_cpu_threshold: float = 5.0, activity_lookback: timedelta = timedelta(days=14),
                 function_regions: Iterable[str] | None = None, role_permissions_boundary: str | None = None,
                 iam_wait_seconds: float = 60.0, sleep: Callable[[float], None] = time.sleep) -> None:
        s = session or boto3.Session(region_name=region)
        # 접속용 역할 생성에 붙일 **권한 경계 정책 ARN**(시작용 IAM 정책이 요구한다, S0 0절 권한 상승 방어). 없으면 붙이지 않는다.
        self.role_permissions_boundary = role_permissions_boundary
        # 새 인스턴스 프로파일은 IAM 전파가 늦어 서버 생성이 "Invalid IAM Instance Profile"로 실패할 수 있다 — 이 시간(초)까지 다시 시도한다(실제 AWS 확인 ⬜)
        self.iam_wait_seconds, self._sleep = iam_wait_seconds, sleep
        self._session = s
        self.region = region
        # 역할 사용처 확인이 함수를 찾아볼 리전. 기본은 이 어댑터의 리전 하나(**다른 리전의 함수가 같은 역할을 쓰는 것은 확인하지 못한다**).
        # 여러 리전에 함수를 두는 계정이면 명시하라 — 한 리전이라도 조회에 실패하면 "확인 불가"로 보류된다.
        self.function_regions = tuple(function_regions) if function_regions else (region,)
        self.ec2, self.logs, self.iam = s.client("ec2"), s.client("logs"), s.client("iam")
        self.cw = s.client("cloudwatch")
        self.ssm = s.client("ssm")
        self.lam = s.client("lambda")
        self.rbin = s.client("rbin")
        self.rds = s.client("rds")
        self.activity_cpu_threshold, self.activity_lookback = activity_cpu_threshold, activity_lookback
        self._checks: dict[str, RestoreCheck] = {}
        self._db_restore_tasks: dict[str, str] = {}   # db 복원 확인 task_id -> 아직 지우지 않은 임시 DB id(끝나면 _checks로 옮기고 지운다)
        self.stuck_restore_dbs: set[str] = set()       # 판정과 별도 추적: 임시 DB 삭제가 실패해 남아 과금 중인 것(정리 흐름이 따로 봐야 한다)

    # ---- 삭제 취소 기능(EBS Recycle Bin) 규칙 조회: 승인 요청에 "삭제하면 복구 가능한가"를 근거로 보이기 위한 읽기 전용 조회 ----
    def recycle_bin_rules(self) -> list[dict[str, Any]]:
        """계정의 Recycle Bin 보존 규칙(EBS_VOLUME·EBS_SNAPSHOT·EC2_IMAGE). 규칙이 없으면 삭제는 영구 삭제다. 조회가 거부되면 AccessDenied.
        규칙은 태그 범위일 수 있으나 여기서는 범위 일치를 확인하지 않는다(⚠ 있다/없다만 안내)."""
        out: list[dict[str, Any]] = []
        try:
            for rt in ("EBS_VOLUME", "EBS_SNAPSHOT", "EC2_IMAGE"):
                token: str | None = None
                while True:
                    kw: dict[str, Any] = {"ResourceType": rt}
                    if token:
                        kw["NextToken"] = token
                    r = self.rbin.list_rules(**kw)
                    for rule in r.get("Rules", []):
                        per = rule.get("RetentionPeriod", {})
                        out.append({"resource_type": rt, "retention_days": per.get("RetentionPeriodValue"),
                                    "unit": per.get("RetentionPeriodUnit", "DAYS")})
                    token = r.get("NextToken")
                    if not token:
                        break
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            raise (AccessDenied(code) if code in _DENIED else CloudUnavailable(code)) from e
        return out

    # ---- 변환 ----
    @staticmethod
    def _tags(items: list[dict[str, str]] | None) -> dict[str, str]:
        return {t["Key"]: t["Value"] for t in items or []}

    def _last_activity(self, instance_id: str, launch: datetime) -> datetime | None:
        """CloudWatch CPU로 마지막 활동 시각을 추정한다(방치 판정의 유일한 신호 — 정책 v03의 cloudwatch 조회 권한 필요).
        - 지표 조회가 거부되거나 데이터포인트가 전혀 없으면 None(추정하지 않는다 → 탐지기가 후보로 올리지 않음)
        - 임계값 이상인 가장 최근 구간의 시각 / 조회 기간 내 활동이 없으면 max(시작 시각, 조회 기간 시작)(= 적어도 그만큼 방치)"""
        now = datetime.now(timezone.utc)
        try:
            r = self.cw.get_metric_statistics(
                Namespace="AWS/EC2", MetricName="CPUUtilization", Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
                StartTime=now - self.activity_lookback, EndTime=now, Period=3600, Statistics=["Average"])
        except ClientError:
            return None
        points = r.get("Datapoints", [])
        if not points:
            return None
        active = [p["Timestamp"] for p in points if p["Average"] >= self.activity_cpu_threshold]
        floor = max(launch, now - self.activity_lookback)
        return max(active) if active else floor

    def _instances(self, ids: list[str] | None = None) -> list[Instance]:
        out: list[Instance] = []
        kw: dict[str, Any] = {"InstanceIds": ids} if ids else {}
        for page in self.ec2.get_paginator("describe_instances").paginate(**kw):
            for rsv in page["Reservations"]:
                for i in rsv["Instances"]:
                    if i["State"]["Name"] == "terminated":
                        continue
                    vols = [b["Ebs"]["VolumeId"] for b in i.get("BlockDeviceMappings", []) if "Ebs" in b]
                    state = i["State"]["Name"]
                    last = self._last_activity(i["InstanceId"], i["LaunchTime"]) if state == "running" else None
                    sgs = sorted({g["GroupId"] for g in i.get("SecurityGroups", [])}
                                 | {g["GroupId"] for n in i.get("NetworkInterfaces", []) for g in n.get("Groups", [])})
                    sg_names = sorted({g.get("GroupName", "") for g in i.get("SecurityGroups", [])} | {g.get("GroupName", "") for n in i.get("NetworkInterfaces", []) for g in n.get("Groups", [])} - {""})
                    prof_arn = (i.get("IamInstanceProfile") or {}).get("Arn", "")
                    out.append(Instance(id=i["InstanceId"], tags=self._tags(i.get("Tags")),
                                        created_at=i["LaunchTime"], state=state, volume_ids=vols, last_activity_at=last,
                                        instance_type=i.get("InstanceType", ""), public_ip="PublicIpAddress" in i,
                                        image_id=i.get("ImageId", ""), security_group_ids=sgs,
                                        imds=i.get("MetadataOptions", {}).get("HttpTokens"),         # 응답에 없으면 None(알 수 없음)
                                        instance_profile=prof_arn.rsplit("/", 1)[-1] if prof_arn else None, security_group_names=sg_names))
        return out

    def _volumes(self, ids: list[str] | None = None) -> list[Volume]:
        out: list[Volume] = []
        kw: dict[str, Any] = {"VolumeIds": ids} if ids else {}
        for page in self.ec2.get_paginator("describe_volumes").paginate(**kw):
            for v in page["Volumes"]:
                att = v.get("Attachments") or []
                out.append(Volume(id=v["VolumeId"], tags=self._tags(v.get("Tags")), created_at=v["CreateTime"],
                                  size_gb=v["Size"], state=v["State"], az=v["AvailabilityZone"],
                                  attached_to=att[0]["InstanceId"] if att else None))
        return out

    def _snapshots(self, volume_id: str | None = None, ids: list[str] | None = None) -> list[Snapshot]:
        kw: dict[str, Any] = {"OwnerIds": ["self"]}
        if volume_id:
            kw["Filters"] = [{"Name": "volume-id", "Values": [volume_id]}]
        if ids:
            kw["SnapshotIds"] = ids
        out: list[Snapshot] = []
        for s in self.ec2.describe_snapshots(**kw)["Snapshots"]:
            out.append(Snapshot(id=s["SnapshotId"], tags=self._tags(s.get("Tags")), created_at=s["StartTime"],
                                volume_id=s.get("VolumeId", ""),
                                state="completed" if s["State"] == "completed" else "pending"))
        return out

    def _log_groups(self, name: str | None = None) -> list[LogGroup]:
        out: list[LogGroup] = []
        kw: dict[str, Any] = {"logGroupNamePrefix": name} if name else {}     # 정확히 하나만 찾을 때도 접두어 일치라 아래서 이름을 다시 맞춰본다
        for page in self.logs.get_paginator("describe_log_groups").paginate(**kw):
            for g in page["logGroups"]:
                if name and g["logGroupName"] != name:
                    continue
                out.append(LogGroup(id=g["logGroupName"], tags={},
                                    created_at=datetime.fromtimestamp(g["creationTime"] / 1000, tz=timezone.utc),
                                    retention_days=g.get("retentionInDays"), stored_bytes=g.get("storedBytes", 0)))
        return out

    def _functions(self) -> list[Function]:
        """함수 목록과 각 함수가 쓰는 역할 이름(`lambda:ListFunctions`가 필요, 정리용 정책 v03에 있음). 역할 삭제 게이트의 사용처 확인이 쓴다."""
        out: list[Function] = []
        try:
            for rg in self.function_regions:
                client = self.lam if rg == self.region else self._session.client("lambda", region_name=rg)
                for page in client.get_paginator("list_functions").paginate():
                    for f in page["Functions"]:
                        role_arn = f.get("Role") or ""
                        try:
                            created = datetime.strptime(f["LastModified"], "%Y-%m-%dT%H:%M:%S.%f%z")
                        except (KeyError, ValueError):
                            created = datetime.min.replace(tzinfo=timezone.utc)
                        name = f["FunctionName"] if rg == self.region else f"{f['FunctionName']}@{rg}"   # 다른 리전의 같은 이름과 구분
                        out.append(Function(id=name, tags={}, created_at=created,
                                            role_id=role_arn.rsplit("/", 1)[-1] if "/" in role_arn else None))
        except (ClientError, BotoCoreError) as exc:   # 변환표에 없는 코드도 포함해 모두 CloudError로 — 호출자(게이트)가 "확인 못 함 = 보류"로 다루게 한다
            code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else ""
            raise (AccessDenied(code) if code in _DENIED else CloudUnavailable(code or type(exc).__name__)) from exc
        return out

    def _roles(self) -> list[Role]:
        out: list[Role] = []
        for page in self.iam.get_paginator("list_roles").paginate():
            for r in page["Roles"]:
                tags = self._tags(self.iam.list_role_tags(RoleName=r["RoleName"]).get("Tags"))
                out.append(Role(id=r["RoleName"], tags=tags, created_at=r["CreateDate"]))
        return out

    # ---- 접속용 자원(보안 그룹·인스턴스 프로파일·역할 상세): 생성 뒤 재확인이 S0 9절 속성 이름으로 읽는다 ----
    _SG_ID = re.compile(r"sg-[0-9a-f]{8}(?:[0-9a-f]{9})?")      # 실제 보안 그룹 ID(우리 자원 이름은 `sg-<프로젝트>-…`라 이 모양이 아니다)

    def _sg_from(self, g: dict[str, Any]) -> SecurityGroup:
        tags = self._tags(g.get("Tags"))
        ports: set[int] = set()
        for perm in g.get("IpPermissionsEgress", []):
            if perm.get("IpProtocol") == "-1":
                ports.add(-1)                                    # 전체 허용
            elif perm.get("IpProtocol") == "tcp" and perm.get("FromPort") == perm.get("ToPort"):
                ports.add(int(perm["FromPort"]))
            else:
                ports.add(-2)                                    # 포트 범위·다른 프로토콜 — 계획의 `[443]`과 다르게 보이도록 표시
        ingress = [{"protocol": x.get("IpProtocol"), "from": x.get("FromPort"), "to": x.get("ToPort")} for x in g.get("IpPermissions", [])]
        return SecurityGroup(id=g["GroupId"], tags=tags, created_at=datetime.now(timezone.utc), created_by=tags.get("created-by", "human"),
                             ingress=ingress, egress_ports=sorted(ports), vpc_id=g.get("VpcId", ""))

    def _security_groups(self, ids: list[str] | None = None) -> list[SecurityGroup]:
        kw: dict[str, Any] = {"GroupIds": ids} if ids else {}
        out: list[SecurityGroup] = []
        for page in self.ec2.get_paginator("describe_security_groups").paginate(**kw):
            out.extend(self._sg_from(g) for g in page["SecurityGroups"] if g.get("GroupName") != "default")
        return out

    def _paged(self, call: Callable[..., dict[str, Any]], items_key: str, name_key: str, **kw: Any) -> list[str] | None:
        """IAM 목록을 **모든 페이지** 읽어 이름(또는 ARN) 목록을 돌려준다. 목록이 잘렸는데(`IsTruncated`) 다음 쪽 표시(`Marker`)가 없거나 쪽이 너무 많으면 None(알 수 없음) —
        일부만 읽고 '정상'으로 보지 않는다."""
        out: list[str] = []
        marker: str | None = None
        for _ in range(50):
            resp = call(**kw, **({"Marker": marker} if marker else {}))
            out.extend(x[name_key] for x in resp.get(items_key, []))
            if not resp.get("IsTruncated"):
                return sorted(out)
            marker = resp.get("Marker")
            if not marker:
                return None
        return None

    @staticmethod
    def _trust_is_clean(doc: Any, service: str | None) -> bool | None:
        """신뢰 정책이 `Allow` + `sts:AssumeRole` + 단일 `Service` 주체 하나(= `service`)뿐인가. 조건·다른 주체(AWS·Federated)·다른 동작·여러 문장이 있으면 False. 읽지 못하면 None."""
        sts = _statements(doc)
        if not sts:
            return None
        if len(sts) != 1 or service is None:
            return False
        st = sts[0]
        acts = st.get("Action")
        acts = [acts] if isinstance(acts, str) else acts
        pr = st.get("Principal")
        return (st.get("Effect") == "Allow" and acts == ["sts:AssumeRole"] and "Condition" not in st and "NotPrincipal" not in st
                and isinstance(pr, dict) and set(pr) == {"Service"} and _services(st) == [service])

    def _role_detail(self, name: str) -> Role:
        r = self.iam.get_role(RoleName=name)["Role"]
        tags = self._tags(self.iam.list_role_tags(RoleName=name).get("Tags"))
        arns = self._paged(self.iam.list_attached_role_policies, "AttachedPolicies", "PolicyArn", RoleName=name)
        inline = self._inline_policies(name)
        services = {pr for st in _statements(r.get("AssumeRolePolicyDocument")) for pr in _services(st)}
        trust = next(iter(services)) if len(services) == 1 else None
        boundary = (r.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn")
        return Role(id=name, tags=tags, created_at=r["CreateDate"], created_by=tags.get("created-by", "human"),
                    attached_policies=list(arns or []), trust_service=trust, managed_policy_arns=arns, inline_policies=inline,
                    permissions_boundary=boundary, trust_policy_clean=self._trust_is_clean(r.get("AssumeRolePolicyDocument"), trust))

    def _inline_policies(self, name: str) -> list[str] | None:
        """인라인 정책 이름(모든 페이지). `ListRolePolicies`는 이름 문자열 목록을 돌려준다.
        **이 권한이 없으면(정리용 v03 자격이 그렇다) 예외를 내지 않고 None(알 수 없음)을 돌려준다** — 시작 기능이 추가한 이 조회가 기존 정리 기능(`get`·게이트·근거 재검증)을 깨면 안 된다
        (리뷰 #64 재검토 2-1). 값을 쓰는 쪽(시작용 생성 뒤 재확인)은 None을 정상으로 보지 않고 확인 불가로 처리한다. 다른 오류는 그대로 올린다."""
        out: list[str] = []
        marker: str | None = None
        for _ in range(50):
            try:
                resp = self.iam.list_role_policies(RoleName=name, **({"Marker": marker} if marker else {}))
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in _DENIED:
                    return None
                raise
            out.extend(resp.get("PolicyNames", []))
            if not resp.get("IsTruncated"):
                return sorted(out)
            marker = resp.get("Marker")
            if not marker:
                return None
        return None

    def _profile_detail(self, name: str) -> InstanceProfile:
        p = self.iam.get_instance_profile(InstanceProfileName=name)["InstanceProfile"]
        tags = self._tags(p.get("Tags"))                          # `GetInstanceProfile` 응답에 태그가 들어 있다(별도 `ListInstanceProfileTags` 권한·호출이 필요 없다)
        roles = [x["RoleName"] for x in p.get("Roles", [])]
        return InstanceProfile(id=name, tags=tags, created_at=p["CreateDate"], created_by=tags.get("created-by", "human"),
                               role=roles[0] if len(roles) == 1 else None)

    def _instance_profiles(self) -> list[InstanceProfile]:
        return [self._profile_detail(p["InstanceProfileName"])
                for page in self.iam.get_paginator("list_instance_profiles").paginate() for p in page["InstanceProfiles"]]

    def _db_instance_from(self, d: dict[str, Any]) -> DbInstance:
        tags = self._tags(self.rds.list_tags_for_resource(ResourceName=d["DBInstanceArn"]).get("TagList"))
        return DbInstance(
            id=d["DBInstanceIdentifier"], tags=tags, created_at=d["InstanceCreateTime"],
            engine=d.get("Engine", ""), instance_class=d.get("DBInstanceClass", ""),
            allocated_storage_gb=d.get("AllocatedStorage", 0),
            publicly_accessible=d.get("PubliclyAccessible", False),
            storage_encrypted=d.get("StorageEncrypted", False),
            multi_az=d.get("MultiAZ", False), state=d.get("DBInstanceStatus", ""),
        )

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

    def _identify_named(self, resource_id: str) -> Resource:
        """`sg-`로 시작하는 이름을 역할·인스턴스 프로파일·DB 인스턴스·DB 스냅샷 중 하나로 식별한다. 하나씩 먼저 찾은 것을 바로 돌려주면
        get()이 고른 종류와 delete()·set_tag()가 실제로 조치하는 종류가 어긋날 수 있어(#58 리뷰), 셋 다 찾아보고
        정확히 하나만 일치할 때만 돌려준다. 둘 이상 겹치면 추측하지 않고 AmbiguousResource로 보류한다."""
        found: list[Resource] = []
        try:
            found.append(self._role_detail(resource_id))
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "NoSuchEntity":
                raise
        try:
            found.append(self._profile_detail(resource_id))
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "NoSuchEntity":
                raise
        db = self._db_instance_detail(resource_id)
        if db is not None:
            found.append(db)
        snap = self._db_snapshot_detail(resource_id)           # `sg-dbsnap-…`은 우리가 고른 접두어일 뿐이라(#60 리뷰) 스냅샷도 같은 판정에 넣는다
        if snap is not None:
            found.append(snap)
        if len(found) > 1:
            raise AmbiguousResource(resource_id)
        if not found:
            raise NotFound(resource_id)
        return found[0]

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

    # ---- CloudPort ----
    def list_inventory(self, kinds: Iterable[str] | None = None) -> list[Resource]:
        wanted = set(kinds) if kinds is not None else None
        parts = {"instance": self._instances, "volume": self._volumes, "snapshot": self._snapshots,
                 "log_group": self._log_groups, "role": self._roles, "function": self._functions,
                 "security_group": self._security_groups, "instance_profile": self._instance_profiles,
                 "db_instance": self._db_instances, "db_snapshot": self._db_snapshots}
        out: list[Resource] = []
        for kind, fn in parts.items():
            # 함수·접속용 자원(보안 그룹·인스턴스 프로파일)·DB(db_instance·db_snapshot)는 **요청했을 때만** 읽는다(기본 전체 조회에 넣으면 해당 권한이 없는 자격의 `get`이 모두 깨진다
            # — 정리용 v03에는 `lambda:ListFunctions`·`iam:ListInstanceProfiles`·`rds:Describe*` 같은 권한이 없다)
            if (wanted is None and kind not in _ON_REQUEST_ONLY) or (wanted is not None and kind in wanted):
                out.extend(fn())
        return out

    def get(self, resource_id: str, kind: str | None = None) -> Resource:
        """한 자원을 읽는다. 보안 그룹·인스턴스 프로파일·역할은 **직접 조회**한다(전체 목록을 읽지 않는다 — 접속용 자원은 기본 목록에 없고, 역할은 상세 속성이 필요하다).
        IAM 역할 이름과 RDS 식별자는 서로 다른 네임스페이스라 같은 문자열일 수 있다 — **첫 일치**를 돌려주면
        게이트가 본 자원과 delete()·set_tag()가 실제로 조치하는 자원이 어긋날 수 있어, 모호하면 추측하지 않고 실패한다.

        `kind`는 호출하는 쪽이 종류를 이미 알 때 쓰는 힌트다(예: 생성 직후 재확인 — 방금 만든 게 뭔지는 호출한 쪽이 안다).
        role·instance_profile·db_instance 중 하나를 넘기면 그 종류만 직접 조회해 **다른 두 종류는 아예 묻지 않는다**(#58 리뷰 R01 —
        역할/프로파일만 확인하면 되는데 DB까지 조회해 RDS 권한이 없으면 깨지던 문제). 모르면(기본값 `None`) 기존처럼 셋 다 맞춰 본다."""
        if kind == "role":
            return self._role_detail(resource_id)
        if kind == "instance_profile":
            return self._profile_detail(resource_id)
        if kind == "db_instance":
            db = self._db_instance_detail(resource_id)
            if db is None:
                raise NotFound(resource_id)
            return db
        if self._SG_ID.fullmatch(resource_id):
            found = self._security_groups([resource_id])
            if found:
                return found[0]
            raise NotFound(resource_id)
        if resource_id.startswith("sg-"):                         # `sg-<프로젝트>-…` 이름: 역할·인스턴스 프로파일·DB 인스턴스가 같은 이름일 수 있다
            return self._identify_named(resource_id)
        # 접두어로 종류가 **명확한** 나머지(인스턴스·볼륨·스냅샷·로그 그룹)는 어댑터에 그 자원 하나만 직접 묻는다(list_inventory를
        # 거치지 않는다) — 종류를 안 좁힌 전체 조회로 떨어지면 불필요하게 많은 종류를 읽는다(#114 전에는 db_instance까지 내부적으로 물어, RDS 권한이 없으면 이
        # 자원들의 존재 확인마저 깨졌다 — `inspect_previous_runs`가 기록한 서버 ID를 이 경로로 재확인하다 드러났다. 지금은 기본 조회에서 DB를 빼 그 위험이 줄었지만 직접 조회가 더 좁다).
        if resource_id.startswith("i-"):
            found = self._instances([resource_id])
        elif resource_id.startswith("vol-"):
            found = self._volumes([resource_id])
        elif resource_id.startswith("snap-"):
            found = self._snapshots(ids=[resource_id])
        elif resource_id.startswith("/"):
            found = self._log_groups(resource_id)
        else:
            # 그 외(예: 함수)는 종류를 좁힐 근거가 없어 기존처럼 전체를 본다. DB는 기본 조회에 없으므로(#114) **명시해서 함께 읽는다** — IAM 역할 이름과 RDS 식별자가 같을 수
            # 있어, DB를 빼면 같은 이름의 역할만 보고 모호함을 놓친다(#58 리뷰). DB를 못 읽으면(RDS 권한 없음) 모호하지 않다고 확인할 수 없으므로 추측하지 않고 AccessDenied로 실패한다(설계 의도).
            found = [r for r in self.list_inventory() + self.list_inventory(list(DB_KINDS)) if r.id == resource_id]
        matches = [r for r in found if r.id == resource_id]
        if len(matches) > 1:
            raise AmbiguousResource(resource_id)
        if not matches:
            raise NotFound(resource_id)
        return matches[0]

    def lookup_events(self, since: datetime, until: datetime | None = None,
                      names: Iterable[str] | None = None) -> list[Event]:
        raise NotSupported("moto에서는 CloudTrail 생성 이력을 시험하지 않는다(L2에서 실측 필요)")

    def stop(self, resource_id: str) -> None:
        self.ec2.stop_instances(InstanceIds=[resource_id])

    def start(self, resource_id: str) -> None:
        self.ec2.start_instances(InstanceIds=[resource_id])

    def set_tag(self, resource_id: str, key: str, value: str) -> None:
        if resource_id.startswith(("i-", "vol-", "snap-")):
            self.ec2.create_tags(Resources=[resource_id], Tags=[{"Key": key, "Value": value}])
        elif resource_id.startswith("/"):
            raise NotSupported("로그 그룹 태그는 이 어댑터에서 다루지 않는다")
        else:
            # get()과 같은 판정을 재사용한다 — `sg-dbsnap-` 같은 우리 쪽이 고른 접두어는 AWS가 강제하는 형식이
            # 아니라서(i-·vol-·snap-와 다름), DB 인스턴스 이름이 우연히 그렇게 시작하면 접두어만으로는 틀릴 수 있다
            res = self.get(resource_id)
            if isinstance(res, DbSnapshot):
                arn = self.rds.describe_db_snapshots(DBSnapshotIdentifier=resource_id)["DBSnapshots"][0]["DBSnapshotArn"]
                self.rds.add_tags_to_resource(ResourceName=arn, Tags=[{"Key": key, "Value": value}])
            elif isinstance(res, DbInstance):
                arn = self._db_instance_arn(resource_id)
                self.rds.add_tags_to_resource(ResourceName=arn, Tags=[{"Key": key, "Value": value}])
            elif isinstance(res, InstanceProfile):
                self.iam.tag_instance_profile(InstanceProfileName=resource_id, Tags=[{"Key": key, "Value": value}])
            else:
                self.iam.tag_role(RoleName=resource_id, Tags=[{"Key": key, "Value": value}])

    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        kw: dict[str, Any] = {"VolumeId": volume_id}
        if tags:   # 빈 태그 목록은 거부될 수 있어 태그가 있을 때만 넘긴다
            kw["TagSpecifications"] = [{"ResourceType": "snapshot",
                                        "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}]
        return self.ec2.create_snapshot(**kw)["SnapshotId"]

    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]:
        return self._snapshots(volume_id)

    def start_restore_check(self, snapshot_id: str) -> str:
        """얕은 검증(L2와 같은 수준): 스냅샷이 completed인지, 같은 크기 볼륨을 만들 수 있는지 확인하고 지운다."""
        tid = f"task-{uuid.uuid4().hex[:8]}"
        snaps = self.ec2.describe_snapshots(SnapshotIds=[snapshot_id])["Snapshots"]
        if not snaps or snaps[0]["State"] != "completed":
            self._checks[tid] = RestoreCheck("FAILED", "shallow", "snapshot_not_completed")
            return tid
        s = snaps[0]
        az = f"{self.region}a"
        try:
            vol = self.ec2.create_volume(
                SnapshotId=snapshot_id, AvailabilityZone=az, Size=s["VolumeSize"],
                TagSpecifications=[{"ResourceType": "volume", "Tags": [   # 정책 v02: 태그 없이는 생성·삭제 모두 거부
                    {"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"}]}])
            state = self.ec2.describe_volumes(VolumeIds=[vol["VolumeId"]])["Volumes"][0]["State"]
            self.ec2.delete_volume(VolumeId=vol["VolumeId"])
            ok = state in ("available", "creating")
            self._checks[tid] = RestoreCheck("SUCCEEDED" if ok else "FAILED", "shallow", "" if ok else f"volume_{state}")
        except ClientError as exc:
            self._checks[tid] = RestoreCheck("FAILED", "shallow", exc.response["Error"]["Code"])
        return tid

    def restore_check_status(self, task_id: str) -> RestoreCheck:
        if task_id not in self._checks:
            raise NotFound(task_id)
        return self._checks[task_id]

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
        expires = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
        try:
            self.rds.restore_db_instance_from_db_snapshot(
                DBInstanceIdentifier=temp_id, DBSnapshotIdentifier=snapshot_id, PubliclyAccessible=False,
                Tags=[{"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"},
                      {"Key": "owner", "Value": "server-guard"}, {"Key": "expires", "Value": expires}])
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

    def _delete_instance_profile(self, resource_id: str) -> None:
        for x in self.iam.get_instance_profile(InstanceProfileName=resource_id)["InstanceProfile"].get("Roles", []):
            self.iam.remove_role_from_instance_profile(InstanceProfileName=resource_id, RoleName=x["RoleName"])
        self.iam.delete_instance_profile(InstanceProfileName=resource_id)

    def _delete_role(self, resource_id: str) -> None:
        # 프로파일이 아직 이 역할을 담고 있으면 **정책을 떼기 전에** 거부한다 — 먼저 떼고 `DeleteConflict`가 나면 역할이 SSM 정책 없이 남는다(자동 리뷰 #125).
        # `iam:ListInstanceProfilesForRole`은 시작용 정책 v03이 이미 허용한다(`ReadInventoryAndRecheck`). 읽을 권한이 없으면 확인하지 못한 채 기존 순서로 간다.
        try:
            held = self.iam.list_instance_profiles_for_role(RoleName=resource_id).get("InstanceProfiles", [])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in _DENIED:
                raise
            held = []
        if held:
            raise ResourceInUse(resource_id)
        for p in self.iam.list_attached_role_policies(RoleName=resource_id)["AttachedPolicies"]:
            self.iam.detach_role_policy(RoleName=resource_id, PolicyArn=p["PolicyArn"])
        self.iam.delete_role(RoleName=resource_id)

    def delete(self, resource_id: str, kind: str | None = None) -> None:
        if resource_id.startswith("i-"):
            self.ec2.terminate_instances(InstanceIds=[resource_id])
        elif resource_id.startswith("vol-"):
            self.ec2.delete_volume(VolumeId=resource_id)
        elif resource_id.startswith("snap-"):
            self.ec2.delete_snapshot(SnapshotId=resource_id)
        elif resource_id.startswith("/"):
            self.logs.delete_log_group(logGroupName=resource_id)
        elif self._SG_ID.fullmatch(resource_id):
            self.ec2.delete_security_group(GroupId=resource_id)             # 서버가 아직 쓰는 동안은 `DependencyViolation` → `ResourceInUse`(호출자가 종료를 기다린다)
        elif kind == "role":
            self._delete_role(resource_id)
        elif kind == "instance_profile":
            self._delete_instance_profile(resource_id)
        elif kind == "db_instance":
            self.rds.delete_db_instance(DBInstanceIdentifier=resource_id, SkipFinalSnapshot=True)
        else:
            # 종류를 모르면 get()과 같은 판정(sg- 이름은 _identify_named)을 재사용한다 — 독자적으로 먼저 종류를 추측하면(이전
            # 방식: 인스턴스 프로파일을 역할보다 먼저 확인) 게이트가 확인한 자원과 실제로 지워지는 자원이 어긋날 수 있다
            # (예: 같은 이름의 역할·인스턴스 프로파일, 역할·DB — #58 리뷰)
            # get()과 같은 판정을 재사용한다 — `sg-dbsnap-` 같은 우리 쪽이 고른 접두어는 AWS가 강제하는 형식이
            # 아니라서(i-·vol-·snap-와 다름), DB 인스턴스 이름이 우연히 그렇게 시작하면 접두어만으로는 틀릴 수 있다.
            # 독자적으로 RDS 존재부터 확인하던 이전 방식도 같은 이유로 게이트가 확인한 자원과 어긋날 수 있었다
            res = self.get(resource_id)
            if isinstance(res, DbSnapshot):
                self.rds.delete_db_snapshot(DBSnapshotIdentifier=resource_id)
            elif isinstance(res, DbInstance):
                self.rds.delete_db_instance(DBInstanceIdentifier=resource_id, SkipFinalSnapshot=True)
            elif isinstance(res, InstanceProfile):
                self._delete_instance_profile(resource_id)
            else:
                self._delete_role(resource_id)

    def _default_vpc(self) -> str:
        vpcs = self.ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}])["Vpcs"]
        if not vpcs:
            raise NotSupported("기본 VPC가 없다. 보안 그룹을 만들 VPC를 알 수 없다")
        return vpcs[0]["VpcId"]

    def _sg_id_by_name(self, name: str) -> str:
        found = self.ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": [name]}])["SecurityGroups"]
        if len(found) != 1:
            raise NotFound(f"security_group:{name}")                  # 같은 이름이 둘이거나 없으면 어느 것인지 알 수 없다 — 추측해서 붙이지 않는다
        return found[0]["GroupId"]

    def create(self, spec: ResourceSpec) -> str:
        """시작 단계 템플릿이 쓰는 생성(L1). 태그는 생성과 동시에 붙인다.
        인스턴스 구성: IMDSv2 필수, **공인 IP는 params.public_ip(기본 False)에 따라 네트워크 인터페이스에서 명시**한다(설정이 없으면 기본 서브넷이
        공인 IP를 붙인다 — moto 실측). 이미지는 params.image_id, 없으면 SSM 파라미터(Amazon Linux 2023 최신)로 고르고 **못 읽으면 임의 이미지로
        대신하지 않고 NotSupported**. 서브넷은 params.subnet_id, 없으면 기본 서브넷. 보안 그룹은 params.security_group_id를 그대로 적용하며
        **자동으로 만들지 않는다**(지정이 없으면 계정 기본 SG). 함수(Lambda) 생성은 이 어댑터에서 시험하지 않는다."""
        p = spec.params
        tags = [{"Key": k, "Value": v} for k, v in spec.tags.items()]   # moto는 빈 태그 목록을 거부 → 있을 때만 넘긴다

        def tag_spec(rtype: str) -> list[dict[str, Any]]:
            return [{"ResourceType": rtype, "Tags": tags}] if tags else []

        if spec.kind == "volume":
            return self.ec2.create_volume(AvailabilityZone=p.get("az", f"{self.region}a"), Size=int(p.get("size_gb", 8)),
                                          VolumeType="gp3", TagSpecifications=tag_spec("volume"))["VolumeId"]
        if spec.kind == "instance":
            nic: dict[str, Any] = {"DeviceIndex": 0, "AssociatePublicIpAddress": bool(p.get("public_ip", False)),
                                   "SubnetId": p.get("subnet_id") or self._default_subnet()}
            if p.get("security_group_id"):
                nic["Groups"] = [p["security_group_id"]]
            elif p.get("security_group"):                                    # 계획 안의 보안 그룹 **이름** → 이번에 만든 실제 ID(같은 이름이 하나일 때만)
                nic["Groups"] = [self._sg_id_by_name(p["security_group"])]
            kw: dict[str, Any] = {"ImageId": p.get("image_id") or self._latest_image(),
                                  "InstanceType": p.get("instance_type", "t3.micro"), "MinCount": 1,
                                  "MaxCount": 1, "MetadataOptions": {"HttpTokens": "required"}, "NetworkInterfaces": [nic],
                                  "TagSpecifications": tag_spec("instance") + tag_spec("volume")}
            if p.get("data_volume_gb"):
                kw["BlockDeviceMappings"] = [{"DeviceName": "/dev/sdf", "Ebs": {
                    "VolumeSize": int(p["data_volume_gb"]), "VolumeType": "gp3", "DeleteOnTermination": False}}]
            if p.get("instance_profile"):
                kw["IamInstanceProfile"] = {"Name": p["instance_profile"]}
            return self._run_instances(kw)
        if spec.kind == "log_group":
            self.logs.create_log_group(logGroupName=spec.name, **({"tags": spec.tags} if spec.tags else {}))
            if p.get("retention_days"):
                self.logs.put_retention_policy(logGroupName=spec.name, retentionInDays=int(p["retention_days"]))
            return spec.name
        if spec.kind == "role":
            service = p.get("trust_service", "lambda.amazonaws.com")        # 고정 템플릿의 함수용 역할은 인자가 없어 lambda, 접속용 역할은 ec2
            trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}]}
            kw_role: dict[str, Any] = {"RoleName": spec.name, "AssumeRolePolicyDocument": json.dumps(trust), "Tags": tags}
            if spec.params.get("trust_service"):                           # 접속용 역할만 경로 이름공간에 만든다(고정 템플릿의 함수용 역할은 기존대로 루트 경로)
                kw_role["Path"] = IAM_PATH
            if self.role_permissions_boundary:
                kw_role["PermissionsBoundary"] = self.role_permissions_boundary
            self.iam.create_role(**kw_role)
            try:
                for arn in p.get("managed_policy_arns", []):                  # 정책은 게이트가 고정한 ARN(SSM 1개)만 온다 — 여기서 더 걸러 내지는 않는다(게이트의 몫)
                    self.iam.attach_role_policy(RoleName=spec.name, PolicyArn=arn)
            except Exception as exc:
                self._undo(spec.name, exc, lambda: self.iam.delete_role(RoleName=spec.name))   # 반쯤 만든 역할을 남기지 않는다 — 되돌리기까지 실패하면 만들어진 ID를 담아 PartiallyCreated
                raise
            return spec.name
        if spec.kind == "security_group":
            if spec.name.lower().startswith("sg-"):                       # AWS가 예약한 접두어 — 실제 AWS는 거부하고 moto는 받아들이므로 호출 전에 막는다(시험으로 못 잡는 결함, #47 Moreumi 님 지적)
                raise NotSupported("보안 그룹 이름은 `sg-`로 시작할 수 없다(AWS 예약 접두어)")
            sg = self.ec2.create_security_group(GroupName=spec.name, Description="server-guard access (no inbound)", VpcId=self._default_vpc(),
                                                TagSpecifications=tag_spec("security-group"))["GroupId"]
            try:
                # 새 보안 그룹은 인바운드 0개이고 아웃바운드는 전체 허용이다 → 전체 허용을 지우고 지정한 tcp 포트(기본 443)만 연다
                self.ec2.revoke_security_group_egress(GroupId=sg, IpPermissions=[{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
                ports = [int(x) for x in p.get("egress_ports", [443])]
                if ports:
                    self.ec2.authorize_security_group_egress(GroupId=sg, IpPermissions=[
                        {"IpProtocol": "tcp", "FromPort": x, "ToPort": x, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]} for x in ports])
            except Exception as exc:
                self._undo(sg, exc, lambda: self.ec2.delete_security_group(GroupId=sg))
                raise
            return sg
        if spec.kind == "instance_profile":
            self.iam.create_instance_profile(InstanceProfileName=spec.name, Path=IAM_PATH, Tags=tags)
            try:
                self.iam.add_role_to_instance_profile(InstanceProfileName=spec.name, RoleName=p["role"])
            except Exception as exc:
                self._undo(spec.name, exc, lambda: self.iam.delete_instance_profile(InstanceProfileName=spec.name))
                raise
            return spec.name
        if spec.kind == "db_instance":
            if not spec.name:
                raise NotSupported("db_instance에는 이름이 필요하다")
            kw: dict[str, Any] = {
                "DBInstanceIdentifier": spec.name, "Engine": p.get("engine", ""),
                "DBInstanceClass": p.get("instance_class", "db.t3.micro"),
                "AllocatedStorage": int(p.get("allocated_storage_gb", 20)),
                "PubliclyAccessible": bool(p.get("publicly_accessible", False)),
                "StorageEncrypted": bool(p.get("storage_encrypted", True)),
                "MultiAZ": bool(p.get("multi_az", False)),
                # 관리형 비밀(ManageMasterUserPassword) — 비밀번호는 어디에도 남기지 않는다(S0 5절)
                "MasterUsername": "app_admin", "ManageMasterUserPassword": True,
            }
            if tags:
                kw["Tags"] = tags
            return self.rds.create_db_instance(**kw)["DBInstance"]["DBInstanceIdentifier"]
        raise NotSupported(f"{spec.kind} 생성은 이 어댑터에서 다루지 않는다")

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

    def _run_instances(self, kw: dict[str, Any]) -> str:
        """서버를 만든다. 방금 만든 인스턴스 프로파일은 IAM 전파가 늦어 "Invalid IAM Instance Profile"로 거부될 수 있으므로 `iam_wait_seconds`까지 다시 시도한다
        (실제 AWS 확인 ⬜ — moto는 바로 받아들인다). 다른 오류는 그대로 올린다."""
        waited = 0.0
        while True:
            try:
                return self.ec2.run_instances(**kw)["Instances"][0]["InstanceId"]
            except ClientError as exc:
                err = exc.response.get("Error", {})
                retryable = err.get("Code") == "InvalidParameterValue" and "Invalid IAM Instance Profile" in err.get("Message", "")
                if not retryable or waited >= self.iam_wait_seconds:
                    raise
                self._sleep(5.0)
                waited += 5.0

    _AL2023_PARAM = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"

    def _latest_image(self) -> str:
        """Amazon Linux 2023 최신 이미지(SSM 공개 파라미터). 못 읽으면 임의 이미지로 대신하지 않는다."""
        try:
            return self.ssm.get_parameter(Name=self._AL2023_PARAM)["Parameter"]["Value"]
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in _DENIED:
                raise AccessDenied(code) from exc
            raise NotSupported(f"이미지 파라미터를 읽지 못해({code}) 이미지를 고를 수 없다. params.image_id가 필요하다") from exc

    def _default_subnet(self) -> str:
        subs = self.ec2.describe_subnets(Filters=[{"Name": "default-for-az", "Values": ["true"]}])["Subnets"]
        if not subs:
            raise NotSupported("기본 서브넷이 없다. params.subnet_id가 필요하다")
        return sorted(s["SubnetId"] for s in subs)[0]


# 기본 전체 조회에서 빼는 종류(요청했을 때만 읽는다). db_instance·db_snapshot은 #114(A안)로 더했다 — #58이 DB를 기본 조회에 넣은 뒤, RDS 읽기 권한이 없는 자격
# (정리용 v03·시작용 v03에는 `rds:` 문이 없다)에서 종류를 안 좁힌 `list_inventory()`가 AccessDenied로 **전체째** 실패했다. DB가 필요한 호출부는 종류를 명시해서
# 읽는다(provision.py: 생성 상한·생성 직전 ID 집합·만료 탐지). 어댑터에 DB 종류를 더하면 여기에 넣을지 먼저 정한다.
_ON_REQUEST_ONLY = frozenset({"function", "security_group", "instance_profile", "db_instance", "db_snapshot"})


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


def _translate(exc: Exception) -> Exception | None:
    """botocore 예외를 CloudPort 예외로 바꾼다. 실행기·게이트는 CloudPort 예외만 안다(바꾸지 않으면 거부·장애가 예외로 새어 나간다)."""
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _DENIED:
            return AccessDenied(code)
        if code in _BUSY:
            return ResourceInUse(code)
        if code in _EXISTS:
            return AlreadyExists(code)
        if code in _THROTTLE:
            return CloudUnavailable(code)
        if code.endswith((".NotFound", "NotFoundException")) or code in (
            "NoSuchEntity", "ResourceNotFoundException", "DBInstanceNotFound", "DBSnapshotNotFound",
        ):
            return NotFound(code)
        return None
    if isinstance(exc, ReadTimeoutError):
        return CloudTimeout("read_timeout")         # 요청이 반영됐는지 알 수 없다
    if isinstance(exc, (ConnectTimeoutError, EndpointConnectionError)):
        return CloudUnavailable("connect_failed")   # 요청이 닿지 않았다
    return None


def _wrap(fn):
    @functools.wraps(fn)
    def inner(self, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except Exception as exc:
            mapped = _translate(exc)
            if mapped is None:
                raise
            raise mapped from exc
    return inner


for _name in METHODS:
    if hasattr(Boto3Cloud, _name):
        setattr(Boto3Cloud, _name, _wrap(getattr(Boto3Cloud, _name)))
