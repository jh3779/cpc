"""boto3 어댑터 — 로그 그룹·함수(Lambda) 읽기와 로그 그룹 보존 기간 쓰기. 이 두 종류는 태그를 읽지 않는다(`Boto3Cloud.TAGS_NOT_READ`).
`Boto3Cloud`의 믹스인이다. `boto3_cloud`를 가져오지 않는다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .boto3_common import _DENIED
from .model import FIRST_EVENT_TIME_UNKNOWN, TOO_MANY_STREAMS, Function, LogGroup, OldestLogEvent
from .port import AccessDenied, CloudError, CloudUnavailable, NotFound

MAX_STREAM_PAGES = 5            # 스트림 목록은 한 쪽에 50개 — 250개를 넘으면 다 확인하지 않고 「끝까지 확인 못 함」으로 답한다(끝없이 읽지 않는다)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def oldest_first_event(logs: Any, group: str) -> OldestLogEvent:
    """로그 그룹의 스트림을 쪽마다 읽어 가장 이른 첫 기록 시각(`firstEventTimestamp`)을 찾는다(`logs:DescribeLogStreams`).
    첫 기록 시각이 없는 스트림을 만나면 거기서 멈추고, `MAX_STREAM_PAGES`쪽을 넘으면 더 읽지 않는다 — 둘 다 「끝까지 확인 못 함」이다.
    저장 용량(`storedBytes`)은 갱신이 늦어 「비었다」는 근거로 쓰지 않는다.
    botocore 예외는 바꾸지 않고 그대로 낸다 — 어댑터 메서드(`oldest_log_event`)가 CloudPort 예외로 바꾼다."""
    oldest: datetime | None = None
    token: str | None = None
    for _ in range(MAX_STREAM_PAGES):
        resp = logs.describe_log_streams(logGroupName=group, **({"nextToken": token} if token else {}))
        for st in resp.get("logStreams", []):
            ms = st.get("firstEventTimestamp")              # 스트림 생성 시각으로 대체하지 않는다 — 생성 시각은 그 안에 든 기록의 시각이 아니다
            if ms is None:
                return OldestLogEvent(oldest, FIRST_EVENT_TIME_UNKNOWN)
            first = _EPOCH + timedelta(milliseconds=ms)     # 정수 연산 — 밀리초 경계가 부동소수 반올림으로 흔들리지 않는다
            oldest = first if oldest is None else min(oldest, first)
        token = resp.get("nextToken")
        if not token:
            return OldestLogEvent(oldest)
    return OldestLogEvent(oldest, TOO_MANY_STREAMS)


def _read_error(exc: ClientError | BotoCoreError) -> CloudError:
    """읽기 실패를 CloudPort 예외로 — 권한 거부는 AccessDenied, 없는 그룹은 NotFound, 그 밖(변환표에 없는 코드·SDK 오류 포함)은 모두 CloudUnavailable.
    호출자(보존 기간 재확인)는 「확인 못 함 = 보류」로 다룬다. 날것의 botocore 예외가 실행기로 새지 않게 한다."""
    code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else ""
    if code in _DENIED:
        return AccessDenied(code)
    if code == "ResourceNotFoundException":
        return NotFound(code)
    return CloudUnavailable(code or type(exc).__name__)


class _LogsMixin:
    def oldest_log_event(self, group: str) -> OldestLogEvent:
        """`oldest_first_event`를 이 어댑터의 클라이언트로 부르고, 읽기 실패는 모두 CloudPort 예외로 바꾼다(`_read_error`)."""
        try:
            return oldest_first_event(self.logs, group)
        except (ClientError, BotoCoreError) as exc:
            raise _read_error(exc) from exc

    def set_log_retention(self, group: str, days: int) -> None:
        """`logs:PutRetentionPolicy`. 실패는 포트 공통 변환(`boto3_cloud._translate`)이 바꾼다 — 응답 유실과 변환표에 없는 SDK 오류는 CloudTimeout이라
        실행기가 다시 읽어 확정한다(`boto3_cloud._UNKNOWN_ON_UNMAPPED`)."""
        self.logs.put_retention_policy(logGroupName=group, retentionInDays=days)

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
