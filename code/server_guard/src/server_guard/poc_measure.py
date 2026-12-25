"""#417 PoC 공통 측정 도구: 경과 시간(ms)·CPU 시간(ms)·최대 메모리(MB).

measure(fn, *args, **kwargs) -> (fn의 결과, {"elapsed_ms", "cpu_ms", "max_memory_mb"})

- 못 잰 값은 None이다(0은 「측정했는데 0」).
- CPU 시간은 이 프로세스의 것이다. 자식 프로세스는 포함하지 않는다.
- 최대 메모리는 `ru_maxrss`라 **프로세스가 산 동안의 최고값**이다. 사례×방식마다 새 프로세스에서 재야 서로 섞이지 않는다.
- `ru_maxrss` 단위는 macOS가 바이트, Linux가 KB다. `resource` 모듈이 없는 환경(Windows)은 None이다.
"""
from __future__ import annotations

import sys
import time
from collections.abc import Callable
from typing import Any

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]


def peak_mb(raw: int, platform: str) -> float:
    return round(raw / (1024 * 1024 if platform == "darwin" else 1024), 1)


def measure(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[Any, dict[str, float | None]]:
    cpu_started, started = time.process_time(), time.perf_counter()
    result = fn(*args, **kwargs)
    elapsed, cpu = time.perf_counter() - started, time.process_time() - cpu_started
    memory = None if resource is None else peak_mb(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, sys.platform)
    return result, {"elapsed_ms": round(elapsed * 1000), "cpu_ms": round(cpu * 1000), "max_memory_mb": memory}
