"""웹 화면의 작업 기록을 로컬 SQLite 파일이나 공용 DB에 남긴다. 서버를 다시 켜도 기록이 남는다.

이것은 **보여 주기용 기록**이다. 게이트의 감사 로그나 상태 복원이 아니며, 승인 판정과 정리는 이 기록을 읽지 않는다
(서버를 다시 켜면 보관하던 계획과 가상 환경은 사라지고 기록만 남는다).

- `SERVER_GUARD_WEB_DB`(파일 경로)를 줄 때만 저장한다. 경로를 줬는데 열지 못하면 서버를 시작하지 않는다.
- 로그인을 켜고 `SERVER_GUARD_DB`(공용 DB 주소)를 주면 공용 DB의 `history`에만 적고 읽는다. 파일로 넘어가지 않는다.
- 시작한 뒤 쓰기에 실패해도 화면의 동작은 막지 않는다(이미 끝난 작업을 실패로 바꾸지 않는다). 대신 `/api/history`가 실패를 알린다.
- 저장하지 않는 것: 역할 ARN·계정 번호(가린다)·분석한 폴더의 경로·프로젝트 파일의 원문(분석 근거 문장).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Mapping, TypedDict

from .db import ENV_DB, Database, retried

ENV_WEB_DB = "SERVER_GUARD_WEB_DB"
ENV_AUTH = "SERVER_GUARD_WEB_AUTH"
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


class HistoryReadError(RuntimeError):
    """배포에 필요한 기록을 읽을 수 없다."""


DeploymentStatus = Literal["deployed", "removing", "removed", "check_needed"]
_TEARDOWN_STATUS: dict[str, DeploymentStatus] = {
    "teardown_started": "removing",
    "teardown_running": "removing",
    "teardown_done": "removed",
    "teardown_left": "check_needed",
    "teardown_failed": "check_needed",
}


@dataclass(frozen=True)
class DeploymentEvent:
    plan_id: str
    at: str
    project: str
    status: str
    created_resources: bool


class DeploymentSummary(TypedDict):
    plan_id: str
    project: str
    deployed_at: str
    status: DeploymentStatus


def summarize_deployments(events: Iterable[DeploymentEvent]) -> list[DeploymentSummary]:
    """저장 순서의 배포 기록을 계획별로 묶어 최근 배포부터 반환한다."""
    first_at: dict[str, str] = {}
    summaries: dict[str, DeploymentSummary] = {}
    for row in events:
        if row.plan_id == "ops-view" or "<ACCT>" in row.plan_id:  # 과거 기록에서 원래 ID를 추측하지 않는다
            continue
        first_at.setdefault(row.plan_id, row.at)
        if row.created_resources:
            summaries[row.plan_id] = {
                "plan_id": row.plan_id,
                "project": row.project,
                "deployed_at": first_at[row.plan_id],
                "status": "deployed" if row.status == "created" else "check_needed",
            }
        elif row.plan_id in summaries and row.status in _TEARDOWN_STATUS:
            summaries[row.plan_id]["status"] = _TEARDOWN_STATUS[row.status]
        # 승인·보류·앱 응답 확인 기록은 기존 배포의 자원 상태를 바꾸지 않는다.

    return [summaries[plan_id] for plan_id in reversed(first_at) if plan_id in summaries]


def mask(text: str) -> str:
    def keep(m: re.Match[str]) -> str:
        if m["tail"] is None:
            return "<ACCT>"
        return f"plan-{_ACCOUNT_ONLY.sub('<ACCT>', m['name'])}-{m['tail']}"      # 시각·실행 ID만 남기고, 이름 부분의 12자리 숫자는 가린다(#214 리뷰)
    return _PLAN_ID_OR_ACCOUNT.sub(keep, _ARN.sub("<ARN>", text))


def shared_database(env: Mapping[str, str]) -> Database | None:
    """웹 서버가 기록을 둘 공용 DB. 로그인을 끈 서버(이 컴퓨터의 혼자 쓰는 서버)는 주소가 있어도 쓰지 않는다 — 기록의 주인이 없다."""
    url = env.get(ENV_DB, "").strip() if env.get(ENV_AUTH, "").strip() else ""
    return Database(url) if url else None


class HistoryStore:
    def __init__(self, path: Path | None = None, *, database: Database | None = None):
        self.path, self._database = path, database
        self._failures = (OSError, sqlite3.Error, TypeError, ValueError) if database is None else (Exception,)    # 드라이버마다 예외가 다르다
        self.read_error = ""                                          # 마지막 읽기 실패(다음 읽기가 성공하면 지운다)
        self.missed_writes = 0                                        # 놓친 기록 수 — 뒤 기록이 성공해도 지우지 않는다(서버를 다시 켤 때까지 알린다)
        self._last_write_error = ""
        if database is not None:
            try:
                self._rows("SELECT id FROM history LIMIT 1")
            except Exception as exc:                                 # 드라이버 문구에는 접속 정보가 들어 있을 수 있다
                raise HistoryConfigError(f"{ENV_DB}의 작업 기록 표를 읽지 못했다({type(exc).__name__})") from None
            return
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
        env = os.environ if env is None else env
        try:
            database = shared_database(env)
        except Exception as exc:
            raise HistoryConfigError(f"{ENV_DB}가 올바르지 않다({type(exc).__name__})") from None
        if database is not None:
            return cls(database=database)
        raw = env.get(ENV_WEB_DB, "").strip()
        return cls(Path(raw).expanduser() if raw else None)

    @property
    def enabled(self) -> bool:
        return self.path is not None or self._database is not None

    _factory: type[sqlite3.Connection] = sqlite3.Connection           # 시험이 느린 연결로 바꿔 끼운다

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5, factory=self._factory)   # 요청마다 새로 연다(요청은 여러 스레드에서 온다)

    def _rows(self, query: str, params: tuple = ()) -> list[tuple]:
        if self._database is not None:
            with self._database.transaction() as tx:
                return [tuple(row.values()) for row in tx.all(query, params)]
        with contextlib.closing(self._connect()) as db:
            return db.execute(query, params).fetchall()

    @property
    def write_error(self) -> str:
        return f"기록 {self.missed_writes}건을 저장하지 못했다(마지막: {self._last_write_error}) — 서버를 다시 켜기 전까지 이 알림은 남는다" if self.missed_writes else ""

    @property
    def last_error(self) -> str:
        return " · ".join(e for e in (self.write_error, self.read_error) if e)

    def record(self, kind: str, *, mode: str, project: str = "", plan_id: str = "", status: str = "",
               detail: Mapping[str, Any] | None = None, once: bool = False, github_id: int | None = None) -> None:
        """`once`: 같은 계획의 마지막 기록과 같을 때만 다시 쓰지 않는다. `github_id`: 로그인한 사용자(없으면 주인 없음)."""
        if kind not in KINDS:
            raise ValueError(f"모르는 기록 종류: {kind}")
        if not self.enabled:
            return
        try:
            row = (kind, mask(mode), mask(project), mask(plan_id), mask(status),
                   mask(json.dumps(dict(detail or {}), ensure_ascii=False, sort_keys=True, default=str)))
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if self._database is not None:
                self._record_shared(at, row, github_id, once)
                return
            with contextlib.closing(self._connect()) as db:
                db.isolation_level = None
                db.execute("BEGIN IMMEDIATE")                         # 확인과 쓰기를 한 번에: 같은 결과를 동시에 조회해도 한 줄만 남는다
                try:
                    latest = db.execute("SELECT kind, mode, project, plan_id, status, detail FROM history "
                                        "WHERE plan_id=? AND github_id IS ? ORDER BY id DESC LIMIT 1",
                                        (row[3], github_id)).fetchone() if once else None
                    if not (once and latest == row):
                        db.execute("INSERT INTO history (at, kind, mode, project, plan_id, status, detail, github_id) VALUES (?,?,?,?,?,?,?,?)",
                                   (at, *row, github_id))
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
        except self._failures as exc:
            self.missed_writes += 1
            self._last_write_error = type(exc).__name__
            print(f"⚠️ 웹 기록을 저장하지 못했다({type(exc).__name__}): {kind}")

    @retried
    def _record_shared(self, at: str, row: tuple, github_id: int | None, once: bool) -> None:
        with self._database.transaction() as tx:
            if once:                                                  # 사람의 행을 잠가, 같은 결과를 동시에 조회해도 한 줄만 남긴다
                tx.all("SELECT github_id FROM users WHERE github_id = ?" + tx.for_update, (github_id,))
                mine, args = ("IS NULL", ()) if github_id is None else ("= ?", (github_id,))
                latest = tx.one("SELECT kind, mode, project, plan_id, status, detail FROM history "
                                f"WHERE plan_id = ? AND github_id {mine} ORDER BY id DESC LIMIT 1", (row[3], *args))
                if latest is not None and tuple(latest.values()) == row:
                    return
            tx.insert("history", at=at, github_id=github_id, **dict(zip(("kind", "mode", "project", "plan_id", "status", "detail"), row)))

    def deployment_events(self, *, owner: int | None = None, owned_only: bool = False) -> list[DeploymentEvent]:
        """배포 줄과 같은 계획·소유자의 최근 설계 이름을 읽는다."""
        if not self.enabled:
            raise HistoryReadError("History is disabled")
        design_scope = "AND github_id = ?" if owned_only else ""
        deploy_scope = "AND deploy.github_id = ?" if owned_only else ""
        same = "<=>" if self._database is not None and self._database.mysql else "IS"     # 둘 다 비어 있어도 같다
        args = (owner, owner) if owned_only else ()
        query = f"""
            WITH latest_design AS (
                SELECT plan_id, github_id, MAX(id) AS id FROM history
                WHERE kind = 'design' AND plan_id <> '' AND project <> '' {design_scope}
                GROUP BY plan_id, github_id
            )
            SELECT deploy.plan_id, deploy.at, COALESCE(design.project, '') AS title, deploy.status, deploy.detail
            FROM history AS deploy
            LEFT JOIN latest_design AS latest
                ON latest.plan_id = deploy.plan_id AND latest.github_id {same} deploy.github_id
            LEFT JOIN history AS design ON design.id = latest.id
            WHERE deploy.kind = 'deploy' AND deploy.plan_id <> '' {deploy_scope}
            ORDER BY deploy.id
        """
        try:
            if self._database is not None:
                return [_deployment_event(*row) for row in self._rows(query, args)]
            uri = self.path.absolute().as_uri() + "?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, timeout=5, uri=True, factory=self._factory)) as db:
                return [_deployment_event(*row) for row in db.execute(query, args)]
        except (*self._failures, RecursionError) as exc:
            raise HistoryReadError("Deployment history is unavailable") from exc

    def recent(self, limit: int = 50, *, owner: int | None = None, owned_only: bool = False) -> list[dict[str, Any]]:
        """최근 것부터. `owned_only`면 `owner`의 기록만(로그인을 켠 서버: 주인 없는 옛 기록은 아무에게도 보이지 않는다). 읽지 못하면 빈 목록과 `read_error`."""
        if not self.enabled:
            return []
        try:
            where, args = ("WHERE github_id = ?", (owner,)) if owned_only else ("", ())
            rows = self._rows(f"SELECT id, at, kind, mode, project, plan_id, status, detail FROM history {where} ORDER BY id DESC LIMIT ?",
                              (*args, max(1, min(limit, MAX_LIMIT))))
            self.read_error = ""
            return [{"id": r[0], "at": r[1], "kind": r[2], "mode": r[3], "project": r[4], "plan_id": r[5], "status": r[6], "detail": json.loads(r[7])} for r in rows]
        except self._failures as exc:
            self.read_error = f"기록을 읽지 못했다({type(exc).__name__})"
            return []


def _deployment_event(plan_id: str, at: str, project: str, status: str, detail_json: str) -> DeploymentEvent:
    detail = json.loads(detail_json)
    if not isinstance(detail, dict):
        raise ValueError("Invalid deployment history detail")
    outcome = detail.get("status", status)
    if not isinstance(outcome, str):
        raise ValueError("Invalid deployment history status")
    # 구형 기록의 명시적 생성 완료는 인정하고, 자원 목록이 있으면 그 목록을 근거로 삼는다.
    created = detail.get("created")
    created_resources = (
        outcome == "created" if "created" not in detail
        else isinstance(created, list) and any(isinstance(resource, str) and resource for resource in created)
    )
    return DeploymentEvent(plan_id, at, project, outcome, created_resources)
