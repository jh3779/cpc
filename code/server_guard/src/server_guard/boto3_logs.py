"""boto3 어댑터 — 로그 그룹·함수(Lambda) 읽기. 이 두 종류는 태그를 읽지 않는다(`Boto3Cloud.TAGS_NOT_READ`).
`Boto3Cloud`의 믹스인이다. `boto3_cloud`를 가져오지 않는다."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .boto3_common import _DENIED
from .model import Function, LogGroup
from .port import AccessDenied, CloudUnavailable


class _LogsMixin:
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
