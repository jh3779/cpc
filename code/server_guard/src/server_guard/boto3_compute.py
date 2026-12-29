"""boto3 어댑터 — 서버(인스턴스)·디스크(볼륨)·스냅샷·삭제 취소 기능(Recycle Bin) 읽기·조치, 서버 생성 보조(이미지·서브넷·재시도).
`Boto3Cloud`의 믹스인이다(`self.ec2` 등 클라이언트와 `self._tags`는 `Boto3Cloud`가 준다). `boto3_cloud`를 가져오지 않는다."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .boto3_common import _DENIED
from .model import ACCESS_EVENTS, ATTACH_EVENTS, Event, Instance, RestoreCheck, Snapshot, SnapshotLock, Volume
from .port import AccessDenied, CloudUnavailable, NotFound, NotSupported


def _params(body: dict[str, Any]) -> dict[str, Any]:
    """CloudTrail 본문의 `requestParameters`. 객체가 아니면 예상 밖 응답이다."""
    params = body.get("requestParameters") or {}
    if not isinstance(params, dict):
        raise TypeError("requestParameters")
    return params


# 삭제 호출 기록을 읽는 방법을 확인한 종류 → (CloudTrail 이벤트 이름, 요청에서 대상을 찾는 곳). 그 밖의 종류는 읽지 않는다(`delete_calls`).
_DELETE_CALLS: dict[str, tuple[str, str]] = {"instance": ("TerminateInstances", "instance"), "volume": ("DeleteVolume", "volume")}


class _ComputeMixin:
    # ---- 삭제 취소 기능(EBS Recycle Bin) 규칙 조회: 승인 요청에 "삭제하면 복구 가능한가"를 근거로 보이기 위한 읽기 전용 조회 ----
    def recycle_bin_rules(self) -> list[dict[str, Any]]:
        """계정의 Recycle Bin 보존 규칙(EBS_VOLUME·EBS_SNAPSHOT·EC2_IMAGE). 규칙이 없으면 삭제는 영구 삭제다. 조회가 거부되면 AccessDenied.
        각 규칙은 `resource_type`·`retention_days`·`unit`과 함께 — **볼륨 규칙에 한해** — `id`·`status`(`available`=적용 중)·`tags`(규칙이 보관하는 태그 쌍, 비어 있으면
        리전 수준)·`exclude_tags`를 싣는다. 목록 조회(`list_rules`)는 범위와 상태를 주지 않아 규칙마다 `get_rule`(새 읽기 권한 `rbin:GetRule`, 실제 AWS ⬜)을 부른다.
        그것을 읽지 못한 규칙은 `status`·`tags`·`exclude_tags`가 None(**모름**)이고 게이트는 보류한다 — 「범위 없음」으로 읽지 않는다."""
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
                        per = rule["RetentionPeriod"] if isinstance(rule.get("RetentionPeriod"), dict) else {}
                        entry: dict[str, Any] = {"resource_type": rt, "retention_days": per.get("RetentionPeriodValue"),
                                                 "unit": per.get("RetentionPeriodUnit", None if rt == "EBS_VOLUME" else "DAYS")}
                        if rt == "EBS_VOLUME":
                            entry.update(self._volume_rule_scope(rule.get("Identifier")))
                        out.append(entry)
                    token = r.get("NextToken")
                    if not token:
                        break
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            raise (AccessDenied(code) if code in _DENIED else CloudUnavailable(code)) from e
        return out

    def _volume_rule_scope(self, identifier: str | None) -> dict[str, Any]:
        """볼륨 보관 규칙 하나의 (id, 상태, 태그 범위, 제외 태그). 읽지 못하면 상태·범위를 None으로 둔다(모름)."""
        unknown: dict[str, Any] = {"id": identifier, "status": None, "tags": None, "exclude_tags": None}
        if not identifier:
            return unknown
        try:
            r = self.rbin.get_rule(Identifier=identifier)
            pairs = lambda key: [(t["ResourceTagKey"], t.get("ResourceTagValue")) for t in r.get(key) or []]   # noqa: E731 — 값이 없는 쌍은 None(게이트가 보류)
            return {"id": identifier, "status": r["Status"], "tags": pairs("ResourceTags"), "exclude_tags": pairs("ExcludeResourceTags")}
        except (ClientError, BotoCoreError, KeyError, TypeError):
            return unknown

    RECENT_ACTIVITY_PERIOD = timedelta(minutes=5)          # 기본 모니터링의 CPU 지표 간격
    RECENT_ACTIVITY_WINDOW = timedelta(hours=6)             # 승인 유효 시간(기본 3시간)보다 넉넉하게

    def _last_activity(self, instance_id: str, launch: datetime) -> datetime | None:
        return self._activity(instance_id, launch)[0]

    def _activity(self, instance_id: str, launch: datetime) -> tuple[datetime | None, tuple[datetime, datetime] | None]:
        """CloudWatch CPU로 (마지막 활동 시각, 활동 신호가 빈틈없이 덮는 구간)을 추정한다(정책 v03의 cloudwatch 조회 권한 필요).
        마지막 활동 시각(방치 판정):
        - 지표 조회가 거부되거나 데이터포인트가 전혀 없으면 None(추정하지 않는다 → 탐지기가 후보로 올리지 않음)
        - 임계값 이상인 가장 최근 구간의 시각 / 조회 기간 내 활동이 없으면 max(시작 시각, 조회 기간 시작)(= 적어도 그만큼 방치)
        승인 뒤 활동 재개(#162 자동 리뷰 2차): 1시간 **평균**은 승인 직후의 짧은 사용을 묻어 버리므로, 최근 구간을 5분 단위 **최댓값**으로
        다시 본다. 임계값을 넘은 5분 구간은 그 구간의 **끝**을 활동 시각으로 잡고(승인 시각과 겹치면 승인 뒤로 본다), 마지막 데이터포인트부터
        거꾸로 빈틈 없이 이어진 구간을 관측 구간으로 돌려준다 — 데이터가 늦거나 빠지면 관측 구간이 짧아져 중지 직전 재확인이 보류한다."""
        now = datetime.now(timezone.utc)
        dims = [{"Name": "InstanceId", "Value": instance_id}]
        try:
            r = self.cw.get_metric_statistics(
                Namespace="AWS/EC2", MetricName="CPUUtilization", Dimensions=dims,
                StartTime=now - self.activity_lookback, EndTime=now, Period=3600, Statistics=["Average"])
        except ClientError:
            return None, None
        points = r.get("Datapoints", [])
        last: datetime | None = None
        if points:
            active = [p["Timestamp"] for p in points if p["Average"] >= self.activity_cpu_threshold]
            last = max(active) if active else max(launch, now - self.activity_lookback)
        step = self.RECENT_ACTIVITY_PERIOD
        try:
            r2 = self.cw.get_metric_statistics(
                Namespace="AWS/EC2", MetricName="CPUUtilization", Dimensions=dims, StartTime=now - self.RECENT_ACTIVITY_WINDOW,
                EndTime=now, Period=int(step.total_seconds()), Statistics=["Maximum"])
            recent = sorted(r2.get("Datapoints", []), key=lambda p: p["Timestamp"])
        except ClientError:
            recent = []                                           # 관측 구간을 모른다 → 중지 직전 재확인이 보류
        if not recent:
            return last, None
        hot = [min(p["Timestamp"] + step, now) for p in recent if p["Maximum"] >= self.activity_cpu_threshold]
        if hot:
            last = max(hot) if last is None else max(last, max(hot))
        start = recent[-1]["Timestamp"]
        for p in reversed(recent[:-1]):
            if start - p["Timestamp"] > step + timedelta(seconds=1):  # 빈틈 — 그 앞은 이어진 관측이 아니다
                break
            start = p["Timestamp"]
        return last, (start, min(recent[-1]["Timestamp"] + step, now))

    def read_protection(self, instance_id: str) -> tuple[bool | None, bool | None]:
        """(종료 보호, 중지 보호) — **보호 확인이 필요한 곳(삭제 게이트·사전 보류·중지 재확인)만** 부른다. `get()`은 읽지 않는다(서버 조회마다 호출이 두 번 늘고, 보호가
        필요 없는 흐름(시작 흐름 등)의 권한 범위까지 넓어진다 — 시작용 정책 시험이 잡았다). 읽지 못했거나 불리언이 아니면 None(모름) — 「보호 없음」으로 읽지 않는다(D-099 3번).
        새 읽기 권한 `ec2:DescribeInstanceAttribute`가 필요하다(정리용 정책에는 아직 없다, 정책 변경은 별도 확인 ⬜)."""
        out: list[bool | None] = []
        for attribute, key in (("disableApiTermination", "DisableApiTermination"), ("disableApiStop", "DisableApiStop")):
            try:
                value = self.ec2.describe_instance_attribute(InstanceId=instance_id, Attribute=attribute)[key]["Value"]
            except (ClientError, BotoCoreError, KeyError, TypeError):
                value = None
            out.append(value if isinstance(value, bool) else None)
        return out[0], out[1]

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
                    last, observed = self._activity(i["InstanceId"], i["LaunchTime"]) if state == "running" else (None, None)
                    sgs = sorted({g["GroupId"] for g in i.get("SecurityGroups", [])}
                                 | {g["GroupId"] for n in i.get("NetworkInterfaces", []) for g in n.get("Groups", [])})
                    sg_names = sorted({g.get("GroupName", "") for g in i.get("SecurityGroups", [])} | {g.get("GroupName", "") for n in i.get("NetworkInterfaces", []) for g in n.get("Groups", [])} - {""})
                    prof_arn = (i.get("IamInstanceProfile") or {}).get("Arn", "")
                    key_name = i.get("KeyName") or None
                    out.append(Instance(id=i["InstanceId"], tags=self._tags(i.get("Tags")),
                                        created_at=i["LaunchTime"], last_started_at=i["LaunchTime"], state=state, volume_ids=vols, last_activity_at=last, activity_observed=observed,
                                        instance_type=i.get("InstanceType", ""), public_ip="PublicIpAddress" in i,
                                        image_id=i.get("ImageId", ""), security_group_ids=sgs,
                                        imds=i.get("MetadataOptions", {}).get("HttpTokens"),         # 응답에 없으면 None(알 수 없음)
                                        instance_profile=prof_arn.rsplit("/", 1)[-1] if prof_arn else None, security_group_names=sg_names,
                                        key_name=key_name))
        ingress = self._sg_ingress({g for inst in out for g in inst.security_group_ids})
        for inst in out:
            if inst.key_name:
                inst.activity_observable = False                  # 키 페어 SSH는 기록되지 않는다
            elif ingress is None or any(g not in ingress for g in inst.security_group_ids):
                inst.activity_observable = None                   # 보안 그룹을 읽지 못했다 — 알 수 없음
            else:
                inst.activity_observable = not any(ingress[g] for g in inst.security_group_ids)
        return out

    def _sg_ingress(self, sg_ids: set[str]) -> dict[str, bool] | None:
        """보안 그룹 ID → 인바운드 규칙이 하나라도 있는가. 조회가 거부·실패하면 None(정리용 정책 v03에는 `ec2:DescribeSecurityGroups`가 없고 `IAM정책-v03-r1.json`에 추가했다 — 계정 적용 전까지 보류 ⬜)."""
        if not sg_ids:
            return {}
        try:
            out: dict[str, bool] = {}
            for page in self.ec2.get_paginator("describe_security_groups").paginate(GroupIds=sorted(sg_ids)):
                for g in page["SecurityGroups"]:
                    out[g["GroupId"]] = bool(g.get("IpPermissions"))
            return out
        except (ClientError, BotoCoreError):
            return None

    def access_events(self, resource_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 서버에 대한 접속 이벤트(CloudTrail: Session Manager·EC2 Instance Connect·직렬 콘솔). 조회가 거부되면 AccessDenied,
        그 밖의 실패는 CloudUnavailable — 부르는 쪽(중지 직전 재확인·삭제 게이트)은 둘 다 「모름」으로 보류한다. CloudTrail은 보통 몇 분 늦게 보인다 ⬜.
        대상 필드(`target`·`instanceId`)를 읽을 수 없는 기록(없음·`null`·문자열 아님)이 조회 구간에 **하나라도** 있으면 다른 서버의 것일 수 있어도 대상을 가릴 수 없으므로 CloudUnavailable이다 —
        그 구간 동안 모든 서버가 보류될 수 있다(실패-폐쇄의 대가, 실제 AWS에서 이런 기록이 얼마나 나오는지는 ⬜)."""
        def matches(field: str) -> Callable[[dict[str, Any]], bool]:
            def this_server(body: dict[str, Any]) -> bool:
                target = _params(body)[field]                         # 없으면 KeyError — 대상을 읽지 못한 기록을 「다른 서버의 기록」으로 넘기지 않는다(#293 자동 리뷰)
                if not isinstance(target, str):
                    raise TypeError(field)
                return target == resource_id
            return this_server
        return [Event(e["EventTime"], name, resource_id, e.get("Username", ""))
                for name, field in ACCESS_EVENTS.items() for e in self._trail(name, since, matches(field))]

    def stop_events(self, resource_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 서버를 실제로 중지시킨 `StopInstances` 호출(CloudTrail, 실패한 호출 제외). 오류 변환은 `access_events`와 같다.
        남는 한계: 서버 안에서 끈 경우(OS 종료)는 호출 기록이 없고, 조회는 최근 90일까지라 그보다 오래전에 멈춘 서버는 기록이 안 보인다 —
        둘 다 삭제 게이트가 보류한다(D-099 ④, 실제 AWS ⬜)."""
        def stopped_it(body: dict[str, Any]) -> bool:
            if body.get("errorCode"):
                return False
            items = _params(body)["instancesSet"]["items"]
            if not isinstance(items, list):
                raise TypeError("items")
            return any(x.get("instanceId") == resource_id for x in items)
        return [Event(e["EventTime"], "StopInstances", resource_id, e.get("Username", ""))
                for e in self._trail("StopInstances", since, stopped_it)]

    def attach_events(self, volume_id: str, since: datetime) -> list[Event]:
        """`since` 뒤 이 볼륨을 서버에 붙이거나 뗀 호출(CloudTrail `AttachVolume`·`DetachVolume`, 실패한 호출 제외). 오류 변환은 `access_events`와 같다.
        CloudTrail은 몇 분 늦게 보일 수 있고 조회는 최근 90일까지다(D-099 안전망, 실제 AWS ⬜)."""
        def this_volume(body: dict[str, Any]) -> bool:
            if body.get("errorCode"):
                return False
            vid = _params(body)["volumeId"]                           # 없으면 KeyError — 읽지 못한 기록을 「다른 볼륨의 기록」으로 넘기지 않는다(#292 자동 리뷰)
            if not isinstance(vid, str):
                raise TypeError("volumeId")
            return vid == volume_id
        return [Event(e["EventTime"], name, volume_id, e.get("Username", ""))
                for name in ATTACH_EVENTS for e in self._trail(name, since, this_volume)]

    def delete_calls(self, resource_id: str, kind: str | None, since: datetime) -> list[Event]:
        """`since` 뒤 이 자원에 대한 삭제 호출 기록(CloudTrail `TerminateInstances`·`DeleteVolume`) — 성공한 호출과 실패한 호출(`error_code`)을 모두 돌려준다.
        결과 불명 삭제의 해제 증거를 코드가 검증하는 데 쓴다(D-067 ①, A-3b): 실패 기록이 있어야 「실패 확인」, 아무 기록도 없어야 「기다린 뒤 기록 없음」.
        요청 필드를 확인한 종류(서버·볼륨)만 지원한다 — 그 밖의 종류는 `NotSupported`(해제를 닫지 않는다). 읽지 못한 기록은 「없음」이 아니라 예외다.
        남는 한계: CloudTrail은 몇 분 늦게 보이고 조회는 90일까지다(실제 AWS ⬜)."""
        spec = _DELETE_CALLS.get(kind or "")
        if spec is None:
            raise NotSupported(f"{kind or '종류 없음'}의 삭제 호출 기록은 읽는 방법을 아직 확인하지 못했다")
        name, field = spec

        def this_resource(body: dict[str, Any]) -> bool:
            params = _params(body)
            if field == "instance":
                items = params["instancesSet"]["items"]               # 없으면 KeyError — 대상을 읽지 못한 기록을 「다른 자원의 기록」으로 넘기지 않는다
                if not isinstance(items, list):
                    raise TypeError("items")
                return any(x.get("instanceId") == resource_id for x in items)
            vid = params["volumeId"]
            if not isinstance(vid, str):
                raise TypeError("volumeId")
            return vid == resource_id

        out: list[Event] = []
        for e in self._trail(name, since, this_resource):
            body = json.loads(e.get("CloudTrailEvent") or "{}")
            if "errorCode" not in body:
                code = None                                           # 키가 없으면 성공한 호출
            elif isinstance(body["errorCode"], str) and body["errorCode"].strip():
                code = body["errorCode"]                              # 비어 있지 않은 문자열이면 실패한 호출
            else:                                                     # 숫자·객체·빈 값 — 실패 증거로도 성공 기록으로도 읽지 않는다(#305 자동 리뷰)
                raise CloudUnavailable("cloudtrail_unparseable:errorCode")
            req = body.get("requestID")
            out.append(Event(e["EventTime"], name, resource_id, e.get("Username", ""), code, req if isinstance(req, str) and req else None))
        return out

    def _trail(self, event_name: str, since: datetime, wanted: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        """CloudTrail에서 `since` 뒤 이름이 `event_name`인 이벤트를 모두 읽어 `wanted`(본문 판정)가 참인 것만 돌려준다.
        끝까지 읽지 못했거나 응답 모양이 다르면 일부만 돌려주지 않고 예외를 낸다."""
        out: list[dict[str, Any]] = []
        token: str | None = None
        try:
            while True:
                kw: dict[str, Any] = {"LookupAttributes": [{"AttributeKey": "EventName", "AttributeValue": event_name}],
                                      "StartTime": since, "EndTime": datetime.now(timezone.utc)}
                if token:
                    kw["NextToken"] = token
                r = self.ct.lookup_events(**kw)
                for e in r.get("Events", []):
                    if wanted(json.loads(e.get("CloudTrailEvent") or "{}")):
                        e["EventTime"]                                     # 시각이 없는 응답은 읽은 것으로 치지 않는다
                        out.append(e)
                token = r.get("NextToken")
                if not token:
                    return out
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            raise (AccessDenied(code) if code in _DENIED else CloudUnavailable(code)) from e
        except BotoCoreError as e:                                # 연결·시간 초과 — 「기록 없음」이 아니라 「모름」(#162 자동 리뷰 4차)
            raise CloudUnavailable(type(e).__name__) from e
        except (ValueError, KeyError, TypeError, AttributeError) as e:   # 응답 형식이 예상과 다르다 — 읽은 척하지 않는다
            raise CloudUnavailable(f"cloudtrail_unparseable:{type(e).__name__}") from e

    def _volumes(self, ids: list[str] | None = None) -> list[Volume]:
        out: list[Volume] = []
        kw: dict[str, Any] = {"VolumeIds": ids} if ids else {}
        for page in self.ec2.get_paginator("describe_volumes").paginate(**kw):
            for v in page["Volumes"]:
                att = v.get("Attachments") or []
                out.append(Volume(id=v["VolumeId"], tags=self._tags(v.get("Tags")), created_at=v["CreateTime"],
                                  size_gb=v["Size"], state=v["State"], az=v["AvailabilityZone"],
                                  attached_to=att[0]["InstanceId"] if att else None,
                                  delete_on_termination=bool(att) and att[0].get("DeleteOnTermination", True)))   # 서버를 지우면 함께 지워지는가(모르면 지워진다고 본다 — 안전망이 더 엄격한 쪽)
        return out

    def _snapshots(self, volume_id: str | None = None, ids: list[str] | None = None) -> list[Snapshot]:
        kw: dict[str, Any] = {"OwnerIds": ["self"]}
        if volume_id:
            kw["Filters"] = [{"Name": "volume-id", "Values": [volume_id]}]
        if ids:
            kw["SnapshotIds"] = ids
        out: list[Snapshot] = []
        # 모든 페이지를 읽는다(#256 자동 리뷰) — 한 번만 부르면 NextToken 뒤 스냅샷(원본 없는 스냅샷·같은 요청의 기존 백업)을 조용히 놓친다
        for page in self.ec2.get_paginator("describe_snapshots").paginate(**kw):
            for s in page["Snapshots"]:
                out.append(Snapshot(id=s["SnapshotId"], tags=self._tags(s.get("Tags")), created_at=s["StartTime"],
                                    volume_id=s.get("VolumeId", ""),
                                    state=s["State"] if s["State"] in ("completed", "error") else "pending"))   # 실패한 스냅샷을 진행 중으로 읽으면 끝나지 않을 백업을 기다린다
        return out

    def stop(self, resource_id: str) -> None:
        self.ec2.stop_instances(InstanceIds=[resource_id])

    def start(self, resource_id: str) -> None:
        self.ec2.start_instances(InstanceIds=[resource_id])

    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str:
        kw: dict[str, Any] = {"VolumeId": volume_id}
        if tags:   # 빈 태그 목록은 거부될 수 있어 태그가 있을 때만 넘긴다
            kw["TagSpecifications"] = [{"ResourceType": "snapshot",
                                        "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}]
        return self.ec2.create_snapshot(**kw)["SnapshotId"]

    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]:
        return self._snapshots(volume_id)

    def lock_snapshot(self, snapshot_id: str, days: int) -> None:
        """거버넌스 모드로 잠근다(D-149 ①) — 기관 관리자만 풀 수 있다. 이미 잠긴 거버넌스 스냅샷은 기간을 지금부터 다시 센다. 실제 AWS ⬜."""
        self.ec2.lock_snapshot(SnapshotId=snapshot_id, LockMode="governance", LockDuration=days)

    def snapshot_lock(self, snapshot_id: str) -> SnapshotLock | None:
        """잠금 상태. 응답에 이 스냅샷이 없으면 잠기지 않은 것이다. 응답 모양이 다르거나 다른 스냅샷이 섞여 오면 「잠기지 않음」으로 읽지 않는다."""
        try:
            found = self.ec2.describe_locked_snapshots(SnapshotIds=[snapshot_id])["Snapshots"]
            if not found:
                return None
            if len(found) != 1 or found[0]["SnapshotId"] != snapshot_id:
                raise ValueError("other_snapshot")
            return SnapshotLock(found[0]["LockState"], found[0].get("LockExpiresOn"))
        except (KeyError, TypeError, ValueError) as exc:
            raise CloudUnavailable(f"snapshot_lock_unparseable:{type(exc).__name__}") from exc

    # 복원 검사 임시 볼륨에 요청 태그(`cleanup-request-id`)를 실을 수 있다 — 호출자가 「이 요청이 만든 임시 볼륨」을 목록 차이가 아니라 태그로 찾는다(#200 4차).
    # 정리용 정책 v03·r1의 `RestoreCheckCreateTempVolumeFromEnvTestSnapshot`이 이 태그 키를 허용한다.
    supports_restore_request_tag = True

    def start_restore_check(self, snapshot_id: str, request_id: str | None = None) -> str:
        """얕은 검증(L2와 같은 수준): 스냅샷이 completed인지, 같은 크기 볼륨을 만들 수 있는지 확인하고 지운다.
        `request_id`를 주면 임시 볼륨에 `cleanup-request-id` 태그를 함께 단다(주지 않으면 지금까지와 같은 태그 두 개)."""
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
                    {"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"},
                    *([{"Key": "cleanup-request-id", "Value": request_id}] if request_id else [])]}])
            state = self.ec2.describe_volumes(VolumeIds=[vol["VolumeId"]])["Volumes"][0]["State"]
            self.ec2.delete_volume(VolumeId=vol["VolumeId"])
            ok = state in ("available", "creating")
            self._checks[tid] = self._deepen(s["VolumeId"], snapshot_id, RestoreCheck("SUCCEEDED" if ok else "FAILED", "shallow", "" if ok else f"volume_{state}"))   # 블록 검사는 켠 경우에만(기본 꺼짐, boto3_block_check)
        except ClientError as exc:
            self._checks[tid] = RestoreCheck("FAILED", "shallow", exc.response["Error"]["Code"])
        return tid

    def restore_check_status(self, task_id: str) -> RestoreCheck:
        if task_id not in self._checks:
            raise NotFound(task_id)
        return self._checks[task_id]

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
