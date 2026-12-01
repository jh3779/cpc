"""A2A 실험 모듈(`a2a_real`·`a2a_extra`·`a2a_aws`)이 결과표에 쓰는 공통 서식 — 세 곳에 같은 함수가 복사돼 있던 것을 한 곳으로 모았다(2026-12-01(화) 구조 감사).
`statistics`만 쓰고 A2A SDK·boto3를 import하지 않는다(그래서 SDK가 없어도 불러와진다)."""
from __future__ import annotations

import statistics


def fmt(v: list[float | None]) -> str:
    nums = [x for x in v if x is not None]
    held = len(v) - len(nums)
    s = f"{min(nums):.1f} / {statistics.median(nums):.1f} / {max(nums):.1f}" if nums else "-"
    return s + (f" (HELD {held}/{len(v)})" if held else "")
