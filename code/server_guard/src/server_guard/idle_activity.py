"""서버를 마지막으로 쓴 때를 CPU·네트워크 통신량·접속 기록 세 가지로 정한다. 읽기만 한다.

셋 중 가장 늦은 때가 마지막으로 쓴 때다. 그래서 셋이 모두 조용해야 방치가 된다. 하나라도 읽지 못하면 「모름」(None)이다.
켠 지 3일이 안 된 서버는 방치일 수 없어 통신량과 접속 기록을 읽지 않는다.
- CPU: 어댑터가 읽은 `Instance.last_activity_at`(1시간 평균 5% 이상, 최근 6시간은 5분 최댓값 5% 이상)
- 통신량: CloudWatch `NetworkIn`+`NetworkOut`의 24시간 합이 5MB 이상인 날. AWS의 유휴 서버 기준과 같은 5MB다
- 접속: 어댑터의 `access_events`(Session Manager·EC2 Instance Connect·직렬 콘솔)
[알려진 한계] 14일 안만 본다. 키 파일로 접속해 잠깐 작업한 것은 접속 기록에 없다. 실제 AWS에서 통신량 기준을 재 보지 않았다.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from .discord_watchdog import IDLE_FOR
from .model import Instance

LOOKBACK = timedelta(days=14)
NETWORK_BYTES_PER_DAY = 5 * 1024 * 1024
_DAY = timedelta(days=1)


def _network_used(cloudwatch: Any, instance_id: str, now: datetime) -> tuple[bool, datetime | None]:
    """(읽었는가, 통신량이 기준 이상이었던 마지막 날의 끝). 최근 3일의 기록이 있고, 그 구간마다 받은 것과 보낸 것이 다 있어야 읽은 것으로 친다."""
    totals: dict[datetime, float] = {}
    recent: list[set[datetime]] = []                      # 지표마다 최근 구간의 시작 시각
    for metric in ("NetworkIn", "NetworkOut"):
        response = cloudwatch.get_metric_statistics(
            Namespace="AWS/EC2", MetricName=metric, Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
            StartTime=now - LOOKBACK, EndTime=now, Period=int(_DAY.total_seconds()), Statistics=["Sum"])
        points = response.get("Datapoints", [])
        recent.append({point["Timestamp"] for point in points if point["Timestamp"] >= now - IDLE_FOR - timedelta(minutes=5)})
        for point in points:
            totals[point["Timestamp"]] = totals.get(point["Timestamp"], 0.0) + point["Sum"]
    received, sent = recent
    if received != sent or len(received) < IDLE_FOR.days:  # 한쪽만 있는 구간은 합이 작아져 조용해 보인다
        return False, None
    busy = [started for started, total in totals.items() if total >= NETWORK_BYTES_PER_DAY]
    return True, min(max(busy) + _DAY, now) if busy else None


def last_used(cloud: Any, cloudwatch: Any, servers: Sequence[Instance], now: datetime) -> dict[str, datetime | None]:
    """서버 ID마다 마지막으로 쓴 때. 통신량이나 접속 기록을 읽지 못했으면 None이다. 켜져 있지 않거나 CPU 기록이 없는 서버는 넣지 않는다."""
    used: dict[str, datetime | None] = {}
    for server in servers:
        if server.state != "running" or server.last_activity_at is None:
            continue
        if now - server.created_at < IDLE_FOR:           # `created_at`은 마지막으로 켠 때다(`LaunchTime`)
            used[server.id] = max(server.created_at, server.last_activity_at)
            continue
        try:
            read, network = _network_used(cloudwatch, server.id, now)
            accesses = cloud.access_events(server.id, now - LOOKBACK)
        except Exception:                                # 어댑터가 바꾸지 않은 SDK 오류도 이 서버만 「모름」으로 둔다
            read = False
        used[server.id] = None
        if read:
            used[server.id] = max([server.last_activity_at, *([network] if network else []), *(e.time for e in accesses)])
    return used


__all__ = ["LOOKBACK", "NETWORK_BYTES_PER_DAY", "last_used"]
