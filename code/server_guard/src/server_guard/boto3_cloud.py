"""L1 어댑터 — boto3로 AWS(시험에서는 moto)에 같은 CloudPort 모양으로 말한다.

주의: 이 어댑터는 실제 AWS에 연결할 수도 있는 코드이지만, 이 저장소의 시험은 moto 안에서만 돌리며
자격증명도 가짜만 쓴다. 실제 연결(L2)은 별도 승인·최소 권한 키가 있을 때만 한다.
"""
from __future__ import annotations

import json  # noqa: F401 — 분리 전 모듈 최상위 이름 보존(하위 호환)
import re  # noqa: F401
import time
import uuid  # noqa: F401
from datetime import datetime, timedelta, timezone  # noqa: F401
from typing import Any, Callable, Iterable

import functools

import boto3
from botocore.exceptions import BotoCoreError, ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError  # noqa: F401

from .aws_session import DEFAULT_REGION
from .boto3_access import _AccessMixin
from .boto3_block_check import _BlockCheckMixin
from .boto3_common import (  # noqa: F401 — 공용 상수·헬퍼는 분리 전처럼 이 모듈에서도 보인다
    IAM_PATH, _BUSY, _DENIED, _EXISTS, _THROTTLE, _CommonMixin, _services, _statements,
)
from .boto3_compute import _ComputeMixin
from .boto3_db import _DbMixin
from .boto3_logs import _LogsMixin
from .model import (  # noqa: F401 — 분리 전 모듈 최상위 이름 보존(하위 호환)
    DbInstance, DbSnapshot, Event, Function, Instance, InstanceProfile, LogGroup, RestoreCheck, Resource, ResourceSpec, Role,
    SecurityGroup, Snapshot, Volume)
from .port import (  # noqa: F401
    DB_KINDS, METHODS, AccessDenied, AlreadyExists, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound, NotPermitted, NotSupported,
    PartiallyCreated, ResourceInUse,
)



def self_terminate_user_data(minutes: int) -> str:
    """서버가 처음 켜질 때 한 번: `minutes`분 뒤 꺼지도록 예약한다. 꺼지면 InstanceInitiatedShutdownBehavior=terminate로 종료된다."""
    return f"#!/bin/bash\n# CPC: 만든 뒤 {int(minutes)}분에 스스로 꺼지고 종료된다(웹 실제 배포 모드의 안전장치)\nshutdown -h +{int(minutes)} || true\n"

class Boto3Cloud(_ComputeMixin, _BlockCheckMixin, _LogsMixin, _AccessMixin, _DbMixin, _CommonMixin):
    TAGS_NOT_READ = frozenset({"log_group", "function"})    # 이 어댑터는 이 종류의 태그를 읽지 않는다(`_log_groups`·`_functions`가 `tags={}`) — 생성 뒤 재확인이 '없음'으로 오판하지 않는다(`provision.tags_not_read`). 읽으려면 `logs:ListTagsForLogGroup`·`lambda:ListTags` 권한이 필요하다 ⬜
    def __init__(self, region: str = DEFAULT_REGION, session: Any | None = None,
                 activity_cpu_threshold: float = 5.0, activity_lookback: timedelta = timedelta(days=14),
                 function_regions: Iterable[str] | None = None, role_permissions_boundary: str | None = None,
                 iam_wait_seconds: float = 60.0, sleep: Callable[[float], None] = time.sleep, self_terminate_minutes: int | None = None,
                 function_scope_is_complete: bool = False, instance_scope_is_complete: bool = False) -> None:
        s = session or boto3.Session(region_name=region)
        # 웹 실제 배포 모드(aws-start): 만든 서버가 켜진 뒤 이 시간(분)에 스스로 꺼지고 **종료**되게 한다(InstanceInitiatedShutdownBehavior=terminate).
        # 이 프로그램이 멈추거나 MFA를 못 받아도 서버 요금이 이어지지 않게 하는 AWS 쪽 안전장치다. None이면 하지 않는다.
        if self_terminate_minutes is not None and not (isinstance(self_terminate_minutes, int) and 5 <= self_terminate_minutes <= 240):
            raise ValueError("self_terminate_minutes는 5~240분이어야 한다")
        self.self_terminate_minutes = self_terminate_minutes
        # 접속용 역할 생성에 붙일 **권한 경계 정책 ARN**(시작용 IAM 정책이 요구한다, S0 0절 권한 상승 방어). 없으면 붙이지 않는다.
        self.role_permissions_boundary = role_permissions_boundary
        # 새 인스턴스 프로파일은 IAM 전파가 늦어 서버 생성이 "Invalid IAM Instance Profile"로 실패할 수 있다 — 이 시간(초)까지 다시 시도한다(실제 AWS 확인 ⬜)
        self.iam_wait_seconds, self._sleep = iam_wait_seconds, sleep
        self._session = s
        self.region = region
        # 역할 사용처 확인이 함수를 찾아볼 리전. 기본은 이 어댑터의 리전 하나(**다른 리전의 함수가 같은 역할을 쓰는 것은 확인하지 못한다**).
        # 여러 리전에 함수를 두는 계정이면 명시하라 — 한 리전이라도 조회에 실패하면 "확인 불가"로 보류된다.
        self.function_regions = tuple(function_regions) if function_regions else (region,)
        # 「`function_regions`가 이 계정에서 함수를 두는 **모든** 리전이다」라고 소유자가 알려 준 경우만 True(D-101 ④). 기본 False — 어댑터는 이를 스스로 증명하지 못하므로
        # Lambda용 역할의 삭제는 보류된다(`role_lambda_region_unverified`).
        self.function_scope_is_complete = function_scope_is_complete
        # 인스턴스 프로파일 삭제 게이트(D-101 ④)는 이 어댑터가 읽는 리전(`region`) 하나의 서버만 본다. 「서버를 두는 **모든** 리전을 본다」고 소유자가 알려 준 경우만 True —
        # 기본 False라 서버가 하나도 안 보여도 프로파일 삭제는 보류된다(`instance_profile_region_unverified`). 여러 리전을 읽는 기능은 아직 없다 ⬜
        self.instance_scope_is_complete = instance_scope_is_complete
        self.ec2, self.logs, self.iam = s.client("ec2"), s.client("logs"), s.client("iam")
        self.cw = s.client("cloudwatch")
        self.ct = s.client("cloudtrail")      # 접속 이벤트(Session Manager 등) 조회 — 정책 v03의 cloudtrail:LookupEvents
        self.ssm = s.client("ssm")
        self.lam = s.client("lambda")
        self.rbin = s.client("rbin")
        self.rds = s.client("rds")
        self.activity_cpu_threshold, self.activity_lookback = activity_cpu_threshold, activity_lookback
        self._checks: dict[str, RestoreCheck] = {}
        self._db_restore_tasks: dict[str, str] = {}   # db 복원 확인 task_id -> 아직 지우지 않은 임시 DB id(끝나면 _checks로 옮기고 지운다)
        self.stuck_restore_dbs: set[str] = set()       # 판정과 별도 추적: 임시 DB 삭제가 실패해 남아 과금 중인 것(정리 흐름이 따로 봐야 한다)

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
            self._delete_db_instance(resource_id)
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
                self._delete_db_instance(resource_id)
            elif isinstance(res, InstanceProfile):
                self._delete_instance_profile(resource_id)
            else:
                self._delete_role(resource_id)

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
                    "VolumeSize": int(p["data_volume_gb"]), "VolumeType": "gp3",
                    # 보통은 서버를 지워도 데이터 디스크를 남긴다(정리·백업 판단 대상). 스스로 꺼지는 서버(실제 배포 모드)는 같이 지운다 — 남아 과금되지 않게(#221 리뷰)
                    "DeleteOnTermination": self.self_terminate_minutes is not None}}]
            if p.get("instance_profile"):
                kw["IamInstanceProfile"] = {"Name": p["instance_profile"]}
            user_data: str | None = None
            if self.self_terminate_minutes is not None:
                kw["InstanceInitiatedShutdownBehavior"] = "terminate"
                user_data = self_terminate_user_data(self.self_terminate_minutes)
            if p.get("app"):                                                 # 앱 실행(R2): 정해진 틀의 시작 스크립트(값은 다시 검사한다)
                from .app_run import render_user_data
                app_script = render_user_data(p["app"])
                # 종료 예약을 먼저 걸고(앱 설치가 실패해도 50분 뒤 꺼진다) 그 뒤에 앱 스크립트 본문(첫 줄 #!/bin/bash 제외)을 잇는다
                user_data = app_script if user_data is None else user_data + app_script.split("\n", 1)[1]
            if user_data is not None:
                kw["UserData"] = user_data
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


# 기본 전체 조회에서 빼는 종류(요청했을 때만 읽는다). db_instance·db_snapshot은 #114(A안)로 더했다 — #58이 DB를 기본 조회에 넣은 뒤, RDS 읽기 권한이 없는 자격
# (정리용 v03·시작용 v03에는 `rds:` 문이 없다)에서 종류를 안 좁힌 `list_inventory()`가 AccessDenied로 **전체째** 실패했다. DB가 필요한 호출부는 종류를 명시해서
# 읽는다(provision.py: 생성 상한·생성 직전 ID 집합·만료 탐지). 어댑터에 DB 종류를 더하면 여기에 넣을지 먼저 정한다.
_ON_REQUEST_ONLY = frozenset({"function", "security_group", "instance_profile", "db_instance", "db_snapshot"})


def _translate(exc: Exception) -> Exception | None:
    """botocore 예외를 CloudPort 예외로 바꾼다. 실행기·게이트는 CloudPort 예외만 안다(바꾸지 않으면 거부·장애가 예외로 새어 나간다).
    공급자가 **오류 응답**을 돌려줬다면 그 요청 ID를 `request_id`로 붙인다 — 실행기가 결과 불명의 삭제 의도에 남겨 두고 나중에 공급자 호출 기록과 대조한다(응답이 없던 시간 초과·연결 실패에는 없다)."""
    mapped = _translate_kind(exc)
    if mapped is not None and isinstance(exc, ClientError):
        rid = exc.response.get("ResponseMetadata", {}).get("RequestId")
        if isinstance(rid, str) and rid:
            mapped.request_id = rid                          # type: ignore[attr-defined]
    return mapped


translate_error = _translate                        # `boto3_*` 밖의 모듈이 쓰는 이름


def _translate_kind(exc: Exception) -> Exception | None:
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _DENIED:
            return AccessDenied(code)
        if code == "OperationNotPermitted":
            return NotPermitted(code)          # 호출이 거부돼 아무 일도 없었다(종료·중지 보호 등, D-099 3번) — 분류하지 않으면 날것의 예외로 샌다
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


# 쓴 뒤 다시 읽어 확정하는 되돌릴 수 없는 쓰기. 변환표에 없는 SDK 오류도 「반영됐는지 모름」(CloudTimeout)으로 바꿔 실행기가 재확인과
# 결과 불명 감사를 거치게 한다 — 날것의 예외로 새면 의도 기록만 남고 결과 기록이 빠진다(#220 자동 리뷰). 다른 메서드는 그대로 낸다.
_UNKNOWN_ON_UNMAPPED = frozenset({"set_log_retention", "lock_snapshot"})
# 아무것도 바꾸지 않는 조회. 도중에 연결이 닫히는 등 응답을 받지 못했으면(BotoCoreError) 이유와 상관없이 「읽지 못함」이다. 쓰기는 반영됐을 수 있어 여기 넣지 않는다.
_READS = frozenset({"list_inventory", "get", "lookup_events", "list_snapshots", "list_db_snapshots", "oldest_log_event", "snapshot_lock"})


def _wrap(fn, *, unmapped_is_unknown: bool = False, reads: bool = False):
    @functools.wraps(fn)
    def inner(self, *a, **kw):
        try:
            return fn(self, *a, **kw)
        except Exception as exc:
            mapped = _translate(exc)
            if mapped is None and unmapped_is_unknown and isinstance(exc, (ClientError, BotoCoreError)):
                mapped = CloudTimeout(f"unmapped:{type(exc).__name__}")
            if mapped is None and reads and isinstance(exc, BotoCoreError):
                mapped = CloudUnavailable(f"unmapped:{type(exc).__name__}")
            if mapped is None:
                raise
            raise mapped from exc
    return inner


for _name in METHODS:
    if hasattr(Boto3Cloud, _name):
        setattr(Boto3Cloud, _name, _wrap(getattr(Boto3Cloud, _name), unmapped_is_unknown=_name in _UNKNOWN_ON_UNMAPPED, reads=_name in _READS))
