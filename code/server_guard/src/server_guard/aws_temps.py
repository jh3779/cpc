"""CPC가 잠깐 만들었다가 지우는 AWS 자원의 공통 규칙(설계 5-4). 임시 볼륨·임시 서버·대조용 스냅샷에 쓴다.

- 만든 것만 지운다. 생성 요청은 부르기 전에 `CreationJournal`에 남기고, 삭제는 그 기록에 있는 ID만 한다.
- 생성 결과를 모르면 `created_temps`가 None을 돌려준다. 시간이 지났다는 이유로 「만들어지지 않았다」고 하지 않는다.
- 만든 직후에는 조회가 「없음」을 돌려줄 수 있다. 삭제가 받아들여진 기록이 있는 자원만 「없음」을 종료로 읽는다.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .backup import TEMP_MARK
from .boto3_cloud import translate_error
from .boto3_common import THROTTLE_CODES
from .port import CloudError, CloudTimeout, CloudUnavailable, NotFound, NotPermitted
from .restore_journal import CreationJournal

SETTLED_AFTER = timedelta(minutes=20)              # 이보다 오래된 요청만 「실패 기록만 있음」을 결론으로 쓴다 🟡
REQUEST_TAG, TOKEN_TAG, PLAN_TAG = "cleanup-request-id", "creation-token", "provision-id"
GONE_SECONDS, POLL_SECONDS = 300, 5


@dataclass(frozen=True)
class _Kind:
    create_event: str                              # CloudTrail에 남는 생성·삭제 호출의 이름
    delete_event: str
    describe: str
    listed: str                                    # 조회 응답의 목록 이름
    id: str
    ended: str                                     # 끝난 자원이 조회에 남아 있을 때의 상태


_KINDS = {
    "volume": _Kind("CreateVolume", "DeleteVolume", "describe_volumes", "Volumes", "VolumeId", "deleted"),
    "instance": _Kind("RunInstances", "TerminateInstances", "describe_instances", "Reservations", "InstanceId", "terminated"),
    "snapshot": _Kind("CreateSnapshot", "DeleteSnapshot", "describe_snapshots", "Snapshots", "SnapshotId", "deleted"),
}


@contextmanager
def aws_errors() -> Iterator[None]:
    """SDK 오류와 예상 밖 응답을 포트의 오류로 바꾼다. 원문에는 계정 번호가 있을 수 있어 코드만 남긴다."""
    try:
        yield
    except CloudError:
        raise
    except ClientError as exc:
        raise (translate_error(exc) or CloudUnavailable(exc.response.get("Error", {}).get("Code", "unknown"))) from exc
    except BotoCoreError as exc:
        raise (translate_error(exc) or CloudUnavailable(type(exc).__name__)) from exc
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise CloudUnavailable(f"unexpected_response:{type(exc).__name__}") from exc


def _surely_refused(exc: Exception) -> bool:
    """요청 자체가 거절돼 아무것도 만들어지지 않았다. 5xx·한도 초과·응답 없음은 만들어졌을 수 있다."""
    if not isinstance(exc, ClientError):
        return False
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
    return 400 <= status < 500 and exc.response.get("Error", {}).get("Code") not in THROTTLE_CODES


def tag_spec(resource_type: str, tags: dict[str, str]) -> dict[str, Any]:
    return {"ResourceType": resource_type, "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


def temp_mark(plan_id: str) -> str:
    """임시 자원의 `provision-id` 값. 검사 역할은 이 값이 붙은 것만 쓰고 지운다(`IAM정책-기관백업-검사-v01.json`).
    `purpose`는 학생이 자기 원본에도 붙일 수 있어 근거가 못 된다. 이 키는 학생 정책이 쓰기를 막고, 원본의 값(계획 ID)과도 다르다."""
    return f"{TEMP_MARK}{plan_id}"


def creation_note(token: str) -> str:
    """`CreateSnapshot`에는 토큰 칸이 없다. 설명에 적어 호출 기록에서도 이 요청을 찾는다."""
    return f"cpc-temp {token}"


def _made_by(token: str, body: dict[str, Any]) -> bool:
    asked = body.get("requestParameters") or {}
    return asked.get("clientToken") == token or asked.get("description") == creation_note(token)


def _created_id(kind: str, body: dict[str, Any]) -> str:
    answer = body["responseElements"]
    return answer["instancesSet"]["items"][0]["instanceId"] if kind == "instance" else answer[f"{kind}Id"]


class AwsTemps:
    """`cloud`는 검사 역할의 세션으로 만든 `Boto3Cloud`다. `plan_id`는 그 세션의 `provision-id` 태그와 같아야 한다."""

    def __init__(self, cloud: Any, journal: CreationJournal, *, plan_id: str, now: Callable[[], datetime] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if not plan_id:
            raise ValueError("plan_id가 없다")
        self._mark = temp_mark(plan_id)
        self._ec2, self._trail, self._journal = cloud.ec2, cloud._trail, journal
        # 만들기는 자동 재시도 없이 한 번만 보낸다. 재시도는 원장에 예약하지 않은 유료 호출이 된다.
        self._once = cloud._session.client("ec2", config=Config(retries={"total_max_attempts": 1, "mode": "standard"}))
        self._now, self._sleep = now or (lambda: datetime.now(timezone.utc)), sleep

    def _create(self, kind: str, tags: dict[str, str], call: Callable[[str, dict[str, str]], str]) -> str:
        """요청을 남긴 뒤 한 번 부른다. 토큰으로 찾는 조회는 서버에만 있어 토큰을 태그로도 붙인다."""
        token = self._journal.request(tags[REQUEST_TAG], kind, self._now())
        with aws_errors():
            try:
                resource_id = call(token, {**tags, PLAN_TAG: self._mark, TOKEN_TAG: token})
            except ClientError as exc:
                if _surely_refused(exc):
                    self._journal.update(token, "refused")
                raise
        if type(resource_id) is not str or not resource_id:
            raise CloudTimeout("created_without_id")
        self._journal.update(token, "created", resource_id)
        return resource_id

    def created_temps(self, request_id: str) -> frozenset[tuple[str, str]] | None:
        out = set()
        for row in self._journal.rows(request_id):
            if row["state"] == "requested" and not self._resolve(row):
                return None
            if row["resource_id"]:
                out.add((row["kind"], row["resource_id"]))
        return frozenset(out)

    def nothing_created(self, request_id: str) -> bool:
        rows = self._journal.rows(request_id)
        return bool(rows) and all(r["state"] == "refused" for r in rows)

    def _resolve(self, row: dict[str, Any]) -> bool:
        """응답을 잃은 생성 요청의 결과를 찾아 `row`와 기록을 고친다. 아직 모르면 False."""
        kind, token = row["kind"], row["token"]
        key = "client-token" if kind == "instance" else f"tag:{TOKEN_TAG}"
        made = self._search(kind, [{"Name": key, "Values": [token]}], ended=True)
        asked = datetime.fromisoformat(row["at"])
        if not made:
            events = self._trail(_KINDS[kind].create_event, asked - timedelta(minutes=5), lambda body: _made_by(token, body))
            with aws_errors():
                calls = [json.loads(e["CloudTrailEvent"]) for e in events]
                made = [_created_id(kind, c) for c in calls if not c.get("errorCode")]
            if not made:
                if not calls or self._now() - asked < SETTLED_AFTER:
                    return False                                          # 기록이 늦게 보일 수 있다
                self._journal.update(token, "refused")
                return True
        if len(set(made)) != 1:
            return False
        self._journal.update(token, "created", made[0])
        row["resource_id"] = made[0]
        return True

    def confirmed_absent(self, kind: str, resource_id: str) -> bool:
        state = self._state(kind, resource_id)
        if state is not None:
            return state == _KINDS[kind].ended
        row = self._row(kind, resource_id)
        return row is not None and (row["state"] == "deleted" or self._delete_recorded(row))

    def _delete_recorded(self, row: dict[str, Any]) -> bool:
        """삭제가 받아들여진 뒤 기록하기 전에 멈췄으면 호출 기록이 근거다. 시간이 지났다는 것은 근거가 아니다."""
        def this_one(body: dict[str, Any]) -> bool:
            if body.get("errorCode"):
                return False                                              # 실패 기록에는 요청 정보가 없을 수 있어 먼저 거른다
            asked = body.get("requestParameters") or {}
            ids = [i["instanceId"] for i in asked["instancesSet"]["items"]] if row["kind"] == "instance" else [asked.get(f"{row['kind']}Id")]
            return row["resource_id"] in ids
        with aws_errors():
            return bool(self._trail(_KINDS[row["kind"]].delete_event, datetime.fromisoformat(row["at"]), this_one))

    # ---- 지우기 ----
    def delete_temp(self, kind: str, resource_id: str) -> None:
        """지우고 사라질 때까지 기다린다. 볼륨은 서버가 끝나 떨어진 뒤에만 지울 수 있다."""
        row = self._row(kind, resource_id)
        if row is None:
            raise NotPermitted("이 검사가 만든 자원이 아니다")
        if kind == "volume":
            self._wait(lambda: self._state(kind, resource_id) != "in-use", GONE_SECONDS, "volume_in_use")
        with aws_errors():
            if kind == "instance":
                self._ec2.terminate_instances(InstanceIds=[resource_id])
            elif kind == "volume":
                self._ec2.delete_volume(VolumeId=resource_id)
            else:
                self._ec2.delete_snapshot(SnapshotId=resource_id)
        self._journal.update(row["token"], "deleted")
        self._wait(lambda: self.confirmed_absent(kind, resource_id), GONE_SECONDS, "temp_not_gone")

    # ---- 조회 ----
    def _row(self, kind: str, resource_id: str) -> dict[str, Any] | None:
        return next((r for r in self._journal.rows() if (r["kind"], r["resource_id"]) == (kind, resource_id)), None)

    def _state(self, kind: str, resource_id: str) -> str | None:
        """지금 상태. 조회에 없으면 None(없어졌다는 뜻이 아니다)."""
        k = _KINDS[kind]
        try:
            with aws_errors():
                item = getattr(self._ec2, k.describe)(**{f"{k.id}s": [resource_id]})[k.listed][0]
                return item["Instances"][0]["State"]["Name"] if kind == "instance" else item["State"]
        except NotFound:
            return None

    def _search(self, kind: str, filters: list[dict[str, Any]], *, ended: bool = False) -> list[str]:
        """조건에 맞는 자원 ID. 끝난 서버는 `ended`일 때만 넣는다."""
        k = _KINDS[kind]
        with aws_errors():
            found = [item for page in self._ec2.get_paginator(k.describe).paginate(Filters=filters) for item in page[k.listed]]
            if kind == "instance":
                found = [i for r in found for i in r["Instances"] if ended or i["State"]["Name"] != k.ended]
            return [item[k.id] for item in found]

    def _wait(self, done: Callable[[], bool], seconds: int, reason: str) -> None:
        for _ in range(seconds // POLL_SECONDS):
            if done():
                return
            self._sleep(POLL_SECONDS)
        if not done():
            raise CloudTimeout(reason)
