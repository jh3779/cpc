"""만료일의 날짜 — `expires` 태그는 한국 시간으로 그날 끝까지 유효하다. 다른 모듈을 가져오지 않는다.

태그가 2027-01-08이면 한국 시간 2027-01-09 0시에 만료된다. 시계는 UTC로 흐르므로 `now.date()`를 그대로 쓰면 한국 시간 0~9시에
하루 전 날짜가 나온다. 태그를 만드는 곳, 생성 게이트, 만료 탐지, 남은 날 계산은 모두 여기서 날짜를 얻는다(한 곳만 다르면 하루가 어긋난다).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def expiry_day(at: datetime) -> date:
    """그 시각의 한국 날짜. 시간대가 없는 시각은 실행하는 컴퓨터에 따라 날짜가 달라지므로 받지 않는다."""
    if at.utcoffset() is None:
        raise ValueError("expiry_day needs a timezone-aware datetime")
    return at.astimezone(KST).date()
