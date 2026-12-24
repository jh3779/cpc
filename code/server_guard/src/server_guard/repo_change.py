"""저장소의 머리(커밋)가 이전에 본 것과 달라졌는지, 달라졌다면 「문서만」인지 「코드·설정이 바뀌었는지」를 규칙으로 가른다(추가 기능 ①②③, 2026-12-23 결정).

- 판정은 **바뀐 파일 경로만** 본다(모델 호출 없음). 문서로 확실한 것만 「문서」이고, 애매하면 「코드」로 센다 — 놓치는 쪽이 더 나쁘다.
- 바뀐 파일을 다 못 받았거나(잘림) 이전 커밋을 비교할 수 없으면(강제 푸시 등) 「코드」로 센다.
- GitHub 비교 상태가 `ahead`(이전 머리가 지금 머리의 조상)일 때만 경로로 판정한다. 갈라졌거나(`diverged`) 되돌아갔거나(`behind`) 모르는 상태이면 세 점 비교가 한쪽 갈래의 변화만 보여 줄 수 있어 「코드」로 센다.
- 이 모듈은 읽기만 한다: `check_head_change`는 저장하지 않는다. 분석을 마친 쪽이 `RepoHeadStore.save`로 「본 머리」를 갱신한다
  (분석이 실패했는데 먼저 갱신해 버리면 다음에 변화를 놓친다).
- 저장은 `repo_heads` 표(저장소·브랜치 → 마지막으로 본 머리 SHA, 본 시각). 표 정의는 팀 ERD 문서에 추가했다.
- GitHub 호출은 `web_github`의 고정 주소 방식(`api.github.com`)만 쓴다.
"""
from __future__ import annotations

import posixpath
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .web_github import RepoError, RepoSource, valid_full_name

FIRST_SEEN = "first_seen"        # 이전에 본 머리가 없다 — 비교할 것이 없다
UNCHANGED = "unchanged"          # 머리가 같다
DOCS_ONLY = "docs_only"          # 바뀐 파일이 모두 문서
CODE_CHANGED = "code_changed"    # 문서가 아닌 파일이 바뀌었거나, 확실히 가를 수 없다

_DOC_EXTENSIONS = frozenset({".md", ".markdown", ".rst", ".adoc"})      # `.txt`는 뺀다 — `requirements.txt`는 의존성이다
_DOC_NAMES = frozenset({"license", "licence", "notice", "authors", "contributors", "changelog", "readme"})   # 확장자 없는 이름
_SCHEMA = "CREATE TABLE IF NOT EXISTS repo_heads (full_name TEXT NOT NULL, branch TEXT NOT NULL, head_sha TEXT NOT NULL, seen_at TEXT NOT NULL, PRIMARY KEY (full_name, branch))"


class RepoHeadStoreError(RuntimeError):
    """「본 머리」 저장소를 읽거나 쓰지 못했다 — 호출한 쪽이 요청을 거부한다."""


@dataclass(frozen=True)
class HeadChange:
    kind: str
    current: str
    previous: str | None = None
    paths: tuple[str, ...] = ()
    reason: str = ""                 # 사람이 읽을 이유(「코드」로 센 까닭 등)


def is_doc_path(path: str) -> bool:
    """문서로 확실한 경로만 True: 문서 확장자(`.md`·`.rst` 등) 파일, 또는 확장자 없는 알려진 문서 이름(`LICENSE`·`CHANGELOG` 등).
    점으로 시작하는 폴더(`.github/`·`.claude/` 등) 안의 파일은 문서 확장자여도 동작을 바꿀 수 있어 문서로 보지 않는다."""
    norm = posixpath.normpath(path.replace("\\", "/")).lstrip("/")
    if norm in ("", ".") or norm.startswith(".."):
        return False
    parts = norm.split("/")
    if any(p.startswith(".") for p in parts[:-1]):
        return False                                   # `.github/`·`.claude/` 같은 설정 폴더는 문서 확장자여도 동작을 바꿀 수 있다
    name = parts[-1]
    stem, ext = posixpath.splitext(name.lower())
    return ext in _DOC_EXTENSIONS or (not ext and stem in _DOC_NAMES)


def classify_paths(paths: Iterable[str]) -> str:
    items = list(paths)
    if items and all(is_doc_path(p) for p in items):
        return DOCS_ONLY
    return CODE_CHANGED


class RepoHeadStore:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        try:
            with self._connect() as db:
                db.execute(_SCHEMA)
        except (OSError, sqlite3.Error) as exc:
            raise RepoHeadStoreError(f"본 머리 저장소를 열지 못했다({type(exc).__name__})") from None

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def get(self, full_name: str, branch: str) -> str | None:
        try:
            with self._connect() as db:
                row = db.execute("SELECT head_sha FROM repo_heads WHERE full_name = ? AND branch = ?", (full_name, branch)).fetchone()
        except sqlite3.Error as exc:
            raise RepoHeadStoreError(f"본 머리를 읽지 못했다({type(exc).__name__})") from None
        return row[0] if row else None

    def save(self, full_name: str, branch: str, head_sha: str, *, now: datetime | None = None) -> None:
        seen = (now or datetime.now(timezone.utc)).isoformat()
        try:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO repo_heads (full_name, branch, head_sha, seen_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(full_name, branch) DO UPDATE SET head_sha = excluded.head_sha, seen_at = excluded.seen_at",
                    (full_name, branch, head_sha, seen))
        except sqlite3.Error as exc:
            raise RepoHeadStoreError(f"본 머리를 저장하지 못했다({type(exc).__name__})") from None


def check_head_change(source: RepoSource, store: RepoHeadStore, full_name: str, branch: str, *, token: str | None) -> HeadChange:
    """지금 머리와 이전에 본 머리를 비교해 바뀐 종류를 돌려준다. **저장하지 않는다**(분석을 마친 쪽이 `store.save`를 부른다)."""
    if not valid_full_name(full_name):
        raise RepoError(400, "저장소 이름은 「계정/저장소」 형식이어야 해요.")
    current = source.head_commit(full_name, branch, token=token)
    previous = store.get(full_name, branch)
    if previous is None:
        return HeadChange(FIRST_SEEN, current, reason="이전에 본 머리가 없다")
    if previous == current:
        return HeadChange(UNCHANGED, current, previous)
    compare = getattr(source, "changed_files", None)
    if compare is None:
        return HeadChange(CODE_CHANGED, current, previous, reason="바뀐 파일을 가져올 수 없는 소스라 코드 변경으로 센다")
    try:
        comparison = compare(full_name, previous, current, token=token)
    except RepoError as exc:
        if exc.status == 413:
            return HeadChange(CODE_CHANGED, current, previous, reason="GitHub 비교 응답이 크기 상한을 넘었다 — 코드 변경으로 센다")
        if exc.status in (404, 422):
            return HeadChange(CODE_CHANGED, current, previous, reason="이전 커밋을 비교할 수 없다(강제 푸시 등) — 코드 변경으로 센다")
        raise
    paths = comparison.paths
    if comparison.status != "ahead":
        return HeadChange(CODE_CHANGED, current, previous, tuple(paths), f"두 커밋의 관계가 「이전 머리가 지금 머리의 조상」이 아니다(상태 {comparison.status or '모름'}) — 코드 변경으로 센다")
    if comparison.truncated:
        return HeadChange(CODE_CHANGED, current, previous, tuple(paths), "바뀐 파일이 많아 다 받지 못했다 — 코드 변경으로 센다")
    kind = classify_paths(paths)
    reason = "바뀐 파일이 모두 문서다" if kind == DOCS_ONLY else ("바뀐 파일이 없다(커밋만 다르다) — 코드 변경으로 센다" if not paths else "문서가 아닌 파일이 바뀌었다")
    return HeadChange(kind, current, previous, tuple(paths), reason)
