"""PoC 공통 측정 도구: 경과 시간·CPU 시간(ms)·최대 메모리(MB). 못 잰 값은 0이 아니라 None이다."""
from __future__ import annotations

import time

import pytest

from server_guard import poc_measure


def test_returns_result_and_three_measurements():
    result, m = poc_measure.measure(lambda x: x + 1, 41)
    assert result == 42
    assert set(m) == {"elapsed_ms", "cpu_ms", "max_memory_mb"}


def test_elapsed_covers_waiting_but_cpu_does_not():
    _, m = poc_measure.measure(time.sleep, 0.2)
    assert m["elapsed_ms"] >= 190
    assert m["cpu_ms"] is None or m["cpu_ms"] < 150


@pytest.mark.parametrize("platform, raw, expected", [("darwin", 52_428_800, 50.0), ("linux", 51_200, 50.0)])
def test_peak_memory_unit_depends_on_platform(platform, raw, expected):
    assert poc_measure.peak_mb(raw, platform) == expected


def test_unmeasurable_memory_is_none(monkeypatch):
    monkeypatch.setattr(poc_measure, "resource", None)
    _, m = poc_measure.measure(lambda: None)
    assert m["max_memory_mb"] is None


def test_error_from_the_measured_function_is_not_swallowed():
    with pytest.raises(ZeroDivisionError):
        poc_measure.measure(lambda: 1 / 0)
