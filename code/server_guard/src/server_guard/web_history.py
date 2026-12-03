"""웹 화면의 작업 기록을 로컬 SQLite 파일에 남긴다(표준 라이브러리만). 서버를 다시 켜도 기록이 남는다.

이것은 **보여 주기용 기록**이다. 게이트의 감사 로그나 상태 복원이 아니며, 승인 판정과 정리는 이 파일을 읽지 않는다
(서버를 다시 켜면 보관하던 계획과 가상 환경은 사라지고 기록만 남는다).

- `SERVER_GUARD_WEB_DB`(파일 경로)를 줄 때만 저장한다. 경로를 줬는데 열지 못하면 서버를 시작하지 않는다.
- 시작한 뒤 쓰기에 실패해도 화면의 동작은 막지 않는다(이미 끝난 작업을 실패로 바꾸지 않는다). 대신 `/api/history`가 실패를 알린다.
- 저장하지 않는 것: 역할 ARN·계정 번호(가린다)·분석한 폴더의 경로·프로젝트 파일의 원문(분석 근거 문장).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ENV_WEB_DB = "SERVER_GUARD_WEB_DB"
KINDS = ("analysis", "design", "deploy", "cleanup_backup", "cleanup_approval", "cleanup_result")
MAX_LIMIT = 200

_SCHEMA = """CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL, mode TEXT NOT NULL,
    project TEXT NOT NULL, plan_id TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL)"""

_ARN = re.compile(r"arn:aws[a-z-]*:[^\s\"',]*")
# 서버가 만든 계획 ID(`plan-<이름>-<YYYYMMDDhhmm>-<16진수>`)의 12자리 시각만 남기고, 그 밖의 12자리 숫자는 계정 번호로 보고 가린다.
# 시각은 실제 날짜·시각 범위여야 한다(월 01~12, 일 01~31, 시 00~23, 분 00~59) — `plan-`만 붙인 임의 값은 남기지 않는다(#214 리뷰).
_STAMP = r"20[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])(?:[01][0-9]|2[0-3])[0-5][0-9]"
_PLAN_ID_OR_ACCOUNT = re.compile(rf"plan-(?P<name>[a-z0-9-]*?)-(?P<tail>{_STAMP}-[0-9a-f]{{6,}})|(?<![0-9])[0-9]{{12}}(?![0-9])")
_ACCOUNT_ONLY = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")


class HistoryConfigError(RuntimeError):
    """기록 파일을 쓰겠다고 설정했는데 열지 못한다."""


def mask(text: str) -> str:
    def keep(m: re.Match[str]) -> str:
        if m["tail"] is None:
            return "<ACCT>"
        return f"plan-{_ACCOUNT_ONLY.sub('<ACCT>', m['name'])}-{m['tail']}"      # 시각·실행 ID만 남기고, 이름 부분의 12자리 숫자는 가린다(#214 리뷰)
    return _PLAN_ID_OR_ACCOUNT.sub(keep, _ARN.sub("<ARN>", text))


class HistoryStore:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.read_error = ""                                          # 마지막 읽기 실패(다음 읽기가 성공하면 지운다)
        self.missed_writes = 0                                        # 놓친 기록 수 — 뒤 기록이 성공해도 지우지 않는다(서버를 다시 켤 때까지 알린다)
        self._last_write_error = ""
        if path is None:
            return
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with contextlib.closing(self._connect()) as db, db:
                db.execute(_SCHEMA)
                if "github_id" not in {r[1] for r in db.execute("PRAGMA table_info(history)")}:     # 로그인 전에 만든 파일: 열만 더한다(기존 행은 주인 없음)
                    db.execute("ALTER TABLE history ADD COLUMN github_id INTEGER")
            os.chmod(path, 0o600)
        except (OSError, sqlite3.Error) as exc:
            raise HistoryConfigError(f"{ENV_WEB_DB} 파일을 열지 못했다({type(exc).__name__}) — 경로를 확인하거나 설정을 지운다") from None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "HistoryStore":
        raw = (os.environ if env is None else env).get(ENV_WEB_DB, "").strip()
        return cls(Path(raw).expanduser() if raw else None)

    @property
    def enabled(self) -> bool:
        return self.path is not None

    _factory: type[sqlite3.Connection] = sqlite3.Connection           # 시험이 느린 연결로 바꿔 끼운다

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5, factory=self._factory)   # 요청마다 새로 연다(요청은 여러 스레드에서 온다)

    @property
    def write_error(self) -> str:
        return f"기록 {self.missed_writes}건을 저장하지 못했다(마지막: {self._last_write_error}) — 서버를 다시 켜기 전까지 이 알림은 남는다" if self.missed_writes else ""

    @property
    def last_error(self) -> str:
        return " · ".join(e for e in (self.write_error, self.read_error) if e)

    def record(self, kind: str, *, mode: str, project: str = "", plan_id: str = "", status: str = "",
               detail: Mapping[str, Any] | None = None, once: bool = False, github_id: int | None = None) -> None:
        """`once`: 같은 종류·계획·상태·내용이 이미 있으면 다시 쓰지 않는다(화면이 결과를 되풀이해 조회한다). `github_id`: 로그인한 사용자(없으면 주인 없음)."""
        if kind not in KINDS:
            raise ValueError(f"모르는 기록 종류: {kind}")
        if not self.enabled:
            return
        try:
            row = (kind, mask(mode), mask(project), mask(plan_id), mask(status),
                   mask(json.dumps(dict(detail or {}), ensure_ascii=False, sort_keys=True, default=str)))
            with contextlib.closing(self._connect()) as db:
                db.isolation_level = None
                db.execute("BEGIN IMMEDIATE")                         # 확인과 쓰기를 한 번에: 같은 결과를 동시에 조회해도 한 줄만 남는다
                try:
                    if not (once and db.execute("SELECT 1 FROM history WHERE kind=? AND mode=? AND project=? AND plan_id=? AND status=? AND detail=? "
                                                "AND github_id IS ? LIMIT 1", (*row, github_id)).fetchone()):
                        db.execute("INSERT INTO history (at, kind, mode, project, plan_id, status, detail, github_id) VALUES (?,?,?,?,?,?,?,?)",
                                   (datetime.now(timezone.utc).isoformat(timespec="seconds"), *row, github_id))
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
        except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
            self.missed_writes += 1
            self._last_write_error = type(exc).__name__
            print(f"⚠️ 웹 기록을 저장하지 못했다({type(exc).__name__}): {kind}")

    def recent(self, limit: int = 50, *, owner: int | None = None, owned_only: bool = False) -> list[dict[str, Any]]:
        """최근 것부터. `owned_only`면 `owner`의 기록만(로그인을 켠 서버: 주인 없는 옛 기록은 아무에게도 보이지 않는다). 읽지 못하면 빈 목록과 `read_error`."""
        if not self.enabled:
            return []
        try:
            with contextlib.closing(self._connect()) as db:
                where, args = ("WHERE github_id = ?", (owner,)) if owned_only else ("", ())
                rows = db.execute(f"SELECT id, at, kind, mode, project, plan_id, status, detail FROM history {where} ORDER BY id DESC LIMIT ?",
                                  (*args, max(1, min(limit, MAX_LIMIT)))).fetchall()
            self.read_error = ""
            return [{"id": r[0], "at": r[1], "kind": r[2], "mode": r[3], "project": r[4], "plan_id": r[5], "status": r[6], "detail": json.loads(r[7])} for r in rows]
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.read_error = f"기록을 읽지 못했다({type(exc).__name__})"
            return []
