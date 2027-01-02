"""서비스 폴더 전체에서 API 호출과 개발용 중계 모으기(#417 B-05). 파일은 읽기만 하고 실행하지 않는다. 팀 합의 전 초안이다.

scan_api_evidence(project_root) -> ApiScan

약속:
- 파일 하나를 읽지 못해도 나머지는 계속 읽고, 읽지 못한 것을 `errors`에 `{"code", "path"}`로 남긴다. 코드 이름은 `db_env`와 같다.
- 읽었지만 다 알 수 없는 것은 `gaps`에 남긴다: 중계 설정의 일부를 읽지 못함(`proxy_unread`), 읽을 줄 모르는 화면 파일이 있음(`unsupported_file`, 처음 하나만).
- `errors`나 `gaps`가 있으면 `complete`가 False다. 이때 호출을 못 찾았어도 없다고 말할 수 없다.
- 비밀 파일(`.env*` 등)은 열지 않고, 링크와 하드링크 파일은 읽지 않는다(`read_safe_bytes`). 20KB가 넘는 파일은 `too_large`다.
- **시험용 파일은 읽지 않고 수만 센다**(`tests_skipped`). 가짜 주소가 섞이지 않게 하려는 것이다. 이름(`*.test.ts`)이나 폴더(`tests`)로 분명한 것만 뺀다.
  `mocks` 폴더는 시험용인지 분명하지 않아 읽는다. 이름이 `test`인 진짜 화면 폴더도 빠지므로 `tests_skipped`를 함께 봐야 한다.
- `project_root`가 허용된 범위 안인지는 부르는 쪽이 확인한다.
- 다른 파일에서 가져온 값과 객체는 여기서 읽는 파일 안에서만 따라간다(`api_modules`).
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .analyzer_rules import MAX_DIRS, is_link_or_reparse_point, is_secret_file, rel
from .api_evidence import ApiCall, find_api_calls
from .api_modules import ALIAS_FILES, Project, is_broken
from .api_proxy import ProxyRule, find_proxies
from .poc_fields import SKIPPED_DIRS
from .secret_values import redact_secrets
from .start_command import read_service_text

MAX_READ_FILES = 2000                                            # `db_env`와 같다
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "__mocks__", "e2e"})
_OTHER_DIRS = (SKIPPED_DIRS - _TEST_DIRS) | {".next", ".nuxt", ".output", ".svelte-kit", "coverage"}      # 내려받거나 만들어 낸 파일
_SOURCE = re.compile(r"\.[cm]?[jt]sx?$")
_UNSUPPORTED = (".vue", ".svelte", ".astro")
_TEST_FILE = re.compile(r"\.(?:test|spec|e2e-spec|cy)\.[cm]?[jt]sx?$")
_VITE_CONFIG = re.compile(r"^vite\.config\.[cm]?[jt]s$")

Problem = dict[str, Any]


@dataclass(frozen=True)
class FoundCall:
    path: str                                                    # 서비스 폴더 기준
    call: ApiCall


@dataclass(frozen=True)
class FoundProxy:
    path: str
    rule: ProxyRule


@dataclass(frozen=True)
class ApiScan:
    run_status: str                                              # success · partial_failure(읽지 못한 것이 있음) · failure(폴더를 열 수 없음)
    calls: tuple[FoundCall, ...] = ()
    proxies: tuple[FoundProxy, ...] = ()
    errors: tuple[Problem, ...] = ()
    gaps: tuple[Problem, ...] = ()
    files_read: int = 0
    tests_skipped: int = 0

    @property
    def complete(self) -> bool:
        return not self.errors and not self.gaps


@dataclass
class _Walk:
    files: list[str]
    errors: list[Problem]
    tests: int = 0
    unsupported: str | None = None


def scan_api_evidence(project_root: str | Path) -> ApiScan:
    if not _is_plain_dir(Path(project_root)):
        return ApiScan("failure", errors=(_problem("invalid_root"),))
    root = Path(project_root).resolve()
    walk = _collect(root)
    calls, proxies, gaps, read = [], [], [], 0
    texts: dict[str, str] = {}
    for path in walk.files:
        text, problem = read_service_text(root, path)
        if problem is None and (text is None or "\0" in text):   # 그사이 지워졌거나 글자 파일이 아니다
            problem = "unreadable"
        if problem or text is None:
            walk.errors.append(_problem(problem or "unreadable", path))
            continue
        texts[path] = text
    vite = [path for path in texts if _VITE_CONFIG.match(path.rpartition("/")[2].lower())]
    aliases: dict[str, str | None] = {}
    for name in ALIAS_FILES:                                     # 없는 것은 괜찮지만, 있는데 읽지 못하면 따라가지 못한 까닭을 남긴다
        aliases[name], problem = read_service_text(root, name)
        if problem or is_broken(aliases[name] or ""):
            walk.errors.append(_problem(problem or "parse_error", name))
    project = Project(texts, {**aliases, **texts}.get, vite)
    for path, text in texts.items():
        try:
            if path in vite:
                found = find_proxies(text, path, project)
                proxies += [FoundProxy(path, rule) for rule in found.rules]
                gaps += [] if found.complete else [_problem("proxy_unread", path)]
            else:
                calls += [FoundCall(path, call) for call in find_api_calls(text, path, project)]
            read += 1
        except (ValueError, LookupError, RecursionError):        # 파일 하나의 낯선 모양 때문에 전체를 멈추지 않는다
            walk.errors.append(_problem("parse_error", path))
    if walk.unsupported:
        gaps.append(_problem("unsupported_file", walk.unsupported))
    return ApiScan("partial_failure" if walk.errors else "success", tuple(calls), tuple(proxies), tuple(walk.errors), tuple(gaps), read, walk.tests)


def _collect(root: Path) -> _Walk:
    """읽을 파일을 얕은 폴더부터 이름순으로 모은다. 시험용 폴더는 수를 세려고 이름만 본다."""
    out, queue, seen, counted = _Walk([], []), [(root, False)], 0, 0
    while seen < len(queue):
        if seen >= MAX_DIRS:
            out.errors.append(_problem("explore_limit"))
            return out
        folder, testing = queue[seen]
        seen += 1
        try:
            with os.scandir(folder) as entries:
                children = sorted(entries, key=lambda entry: (entry.name.lower(), entry.name))
        except OSError:
            out.errors.append(_problem("unreadable", rel(root, folder)))
            continue
        for entry in children:
            name, child = entry.name.lower(), Path(entry.path)
            if _is_plain_dir(child):
                if name not in _OTHER_DIRS:
                    queue.append((child, testing or name in _TEST_DIRS))
                continue
            if is_secret_file(name) or not _SOURCE.search(name) and not name.endswith(_UNSUPPORTED) or not _is_file(entry):
                continue
            path = child.relative_to(root).as_posix()
            if testing or _TEST_FILE.search(name):
                out.tests += 1
            elif not path.isprintable() or "\\" in path or redact_secrets(path)[1]:      # 결과에 적을 수 없는 이름
                out.errors.append(_problem("unreadable"))
            elif name.endswith(_UNSUPPORTED):
                out.unsupported = out.unsupported or path
            elif counted >= MAX_READ_FILES:
                out.errors.append(_problem("explore_limit"))
                return out
            else:
                counted += 1
                out.files.append(path)
    return out


def _is_plain_dir(path: Path) -> bool:
    """링크가 아닌 진짜 폴더인지."""
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return False
    return stat.S_ISDIR(info.st_mode) and not is_link_or_reparse_point(info)


def _is_file(entry: os.DirEntry[str]) -> bool:
    """링크된 파일도 넣는다. 읽을 때 거절되고 `unsafe_file`로 남는다."""
    try:
        return entry.is_file()
    except OSError:
        return False


def _problem(code: str, path: str | None = None) -> Problem:
    return {"code": code, "path": path}
