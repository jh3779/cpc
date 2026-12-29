"""사례 폴더 안의 서비스 루트 확인(#417 PoC, 팀 합의 ⬜). 0안·1안(`poc_runner`)이 분석을 시작하기 전에 부른다.

service_root_in(case_dir, service_root) -> Path | None     None이면 `invalid_root`로 거절한다.

분석 도구는 받은 폴더 하나가 링크인지만 본다. 사례 폴더 밖을 가리키거나 중간 폴더가 링크인 경우는 여기서 막는다.
"""
from __future__ import annotations

from pathlib import Path

from .analyzer_rules import is_link_or_reparse_point

__all__ = ["service_root_in"]


def service_root_in(case_dir: str | Path, service_root: str | Path) -> Path | None:
    """확인한 서비스 루트의 실제 경로. `service_root`는 `case_dir` 기준 상대 경로이거나 그 아래의 절대 경로다.

    경로를 풀기 전에 정확히 `..`인 부분이 있으면 거절한다(`api..v2` 같은 이름은 받는다). `case_dir`부터 `service_root`까지의
    폴더는 링크가 아니어야 한다. `case_dir`의 위쪽은 보지 않는다(macOS의 임시 폴더는 링크 아래에 있다)."""
    try:
        case, wanted = Path(case_dir), Path(service_root)
        if ".." in wanted.parts or not _plain_folder(case):
            return None
        real = case.resolve()                                    # 글자만 줄이면 `링크/../사례`에서 다른 폴더를 고른다
        if wanted.is_absolute():
            base = next((base for base in (case.absolute(), real) if wanted.is_relative_to(base)), None)
            if base is None:
                return None
            wanted = wanted.relative_to(base)
        elif wanted.anchor:                                      # 윈도우의 `\\폴더`·`C:폴더`. 이어 붙이면 사례 폴더를 벗어난다
            return None
        current = real
        for part in wanted.parts:
            current = current / part
            if not _plain_folder(current):
                return None
        return current
    except (OSError, ValueError, TypeError):                     # 없는 폴더, 읽을 수 없는 자리, 널 문자
        return None


def _plain_folder(path: Path) -> bool:
    return not is_link_or_reparse_point(path.lstat()) and path.is_dir()
