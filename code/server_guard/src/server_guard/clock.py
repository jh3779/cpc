"""시험용 모의 시계. advance()로만 흐르고 예약된 콜백은 시간순으로 실행된다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

UTC = timezone.utc
EPOCH = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)


class SimClock:
    def __init__(self, start: datetime = EPOCH) -> None:
        self._now = start
        self._timers: list[tuple[datetime, int, Callable[[], None]]] = []
        self._seq = 0

    def now(self) -> datetime:
        return self._now

    def call_at(self, when: datetime, fn: Callable[[], None]) -> None:
        self._seq += 1
        self._timers.append((when, self._seq, fn))

    def call_after(self, delta: timedelta, fn: Callable[[], None]) -> None:
        self.call_at(self._now + delta, fn)

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError("시간은 거꾸로 흐르지 않는다")
        target = self._now + delta
        while True:
            due = sorted(t for t in self._timers if t[0] <= target)
            if not due:
                break
            item = due[0]
            self._timers.remove(item)
            self._now = max(self._now, item[0])
            item[2]()
        self._now = target
        return self._now
