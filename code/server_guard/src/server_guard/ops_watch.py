"""운영 변경 알림의 저장: 감시 대상(배포 커밋과 지금 커밋), 알림, 변화 기록, 사용자 응답.

- 비교 규칙은 `ops_change`에 있다. 이 모듈은 저장만 하고 GitHub·클라우드를 부르지 않는다.
- 분석 결과는 항목의 상태·값·후보만 남긴다. 근거 경로와 줄, 환경변수의 값은 남기지 않는다.
- 「확인」만 비교 기준(baseline)을 옮긴다. 채택·보류·수정 요청은 응답만 기록한다.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from . import ops_change as oc
from .secret_values import redact_secrets

ACTIONS = ("adopt", "hold", "modify")
CLEARED = "cleared"
MAX_REASON = 500
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_watches (watch_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL,
    repo TEXT NOT NULL, branch TEXT NOT NULL, last_seen_sha TEXT NOT NULL, last_checked_at TEXT,
    baseline_sha TEXT NOT NULL, baseline_result TEXT NOT NULL, latest_sha TEXT, latest_result TEXT,
    revision INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ops_notices (notice_id TEXT PRIMARY KEY, watch_id TEXT NOT NULL, kind TEXT NOT NULL,
    change_key TEXT NOT NULL, fields TEXT NOT NULL, baseline_sha TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL, delivered_at TEXT, response TEXT, reason TEXT, responded_by TEXT, responded_at TEXT);
CREATE TABLE IF NOT EXISTS ops_history (seq INTEGER PRIMARY KEY AUTOINCREMENT, watch_id TEXT NOT NULL,
    baseline_sha TEXT NOT NULL, sha TEXT NOT NULL, observed_at TEXT NOT NULL, changes TEXT NOT NULL);
"""


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slim(result: Mapping[str, Any]) -> str:
    """저장용: 근거(파일 경로·줄)를 뺀다."""
    def option(item: Mapping[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if k != "evidence"}

    fields = {name: {"status": item.get("status"), "value": item.get("value"),
                     "candidates": [option(c) for c in item.get("candidates") or ()]}
              for name, item in result["fields"].items() if name in oc.FIELDS}
    errors = [{"code": e.get("code")} for e in result.get("errors") or ()]
    return json.dumps({"run_status": result.get("run_status"), "errors": errors, "fields": fields},
                      ensure_ascii=False, sort_keys=True)


def _changes(report: oc.ChangeReport) -> dict[str, Any]:
    rows = [{"field": c.field, "before": None if c.before is None else list(c.before), "after": list(c.after),
             "tentative": c.tentative} for c in report.design + report.config]
    return {"changes": rows, "unverified": list(report.unverified)}


class OpsWatchStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        with closing(self._connect()) as db, db:
            db.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def _watch(self, db: sqlite3.Connection, watch_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM ops_watches WHERE watch_id=?", (watch_id,)).fetchone()
        if row is None:
            raise NotFound(watch_id)
        return row

    def register(self, *, plan_id: str, user_id: str, repo: str, branch: str, baseline_sha: str,
                 result: Mapping[str, Any]) -> str:
        """계획 하나에 감시 대상 하나. 다시 등록하면 앞의 알림·기록을 지우고 새로 시작한다."""
        watch_id = uuid.uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT watch_id FROM ops_watches WHERE plan_id=?", (plan_id,)).fetchone()
            if old:
                for table in ("ops_notices", "ops_history", "ops_watches"):
                    db.execute(f"DELETE FROM {table} WHERE watch_id=?", (old["watch_id"],))
            db.execute("INSERT INTO ops_watches VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,0)",
                       (watch_id, plan_id, user_id, repo, branch, baseline_sha, None, baseline_sha, _slim(result)))
        return watch_id

    def apply_analysis(self, watch_id: str, sha: str, result: Mapping[str, Any]) -> None:
        """지금 커밋의 분석을 반영한다. 내용이 같으면 알림을 그대로 두고, 달라지면 새 알림으로 바꾼다."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            watch = self._watch(db, watch_id)
            base, stored, now = watch["baseline_sha"], _slim(result), _now()
            if (sha, stored) == (watch["latest_sha"], watch["latest_result"]):     # 같은 분석을 다시 저장하면 알림 상태를 그대로 둔다
                db.execute("UPDATE ops_watches SET last_seen_sha=?, last_checked_at=? WHERE watch_id=?", (sha, now, watch_id))
                return
            report = oc.compare(json.loads(watch["baseline_result"]), json.loads(stored))
            db.execute("UPDATE ops_watches SET latest_sha=?, latest_result=?, last_seen_sha=?, last_checked_at=?, revision=revision+1"
                       " WHERE watch_id=?", (sha, stored, sha, now, watch_id))           # 같은 커밋도 결과가 다르면 새 판
            wanted = {n.change_key: n for n in oc.notices(report, watch_id, base)}
            rows = db.execute("SELECT notice_id, kind, change_key FROM ops_notices WHERE watch_id=? AND status='open'",
                              (watch_id,)).fetchall()
            for row in rows:
                if row["change_key"] not in wanted and not (row["kind"] == CLEARED and not wanted):
                    db.execute("UPDATE ops_notices SET status='superseded' WHERE notice_id=?", (row["notice_id"],))
            have = {row["change_key"] for row in rows}
            new = [(n.kind, n.change_key, list(n.fields)) for key, n in wanted.items() if key not in have]
            if not wanted and not any(row["kind"] == CLEARED for row in rows) and self._delivered(db, watch_id, base):
                new.append((CLEARED, uuid.uuid4().hex, []))
            for kind, key, fields in new:
                db.execute("INSERT INTO ops_notices (notice_id, watch_id, kind, change_key, fields, baseline_sha, created_at, status)"
                           " VALUES (?,?,?,?,?,?,?,'open')",
                           (uuid.uuid4().hex, watch_id, kind, key, json.dumps(fields), base, now))
            changes = json.dumps(_changes(report), ensure_ascii=False, sort_keys=True)
            last = db.execute("SELECT changes FROM ops_history WHERE watch_id=? AND baseline_sha=? ORDER BY seq DESC LIMIT 1",
                              (watch_id, base)).fetchone()
            empty = json.dumps({"changes": [], "unverified": []}, sort_keys=True)
            if changes != (last["changes"] if last else empty):
                db.execute("INSERT INTO ops_history (watch_id, baseline_sha, sha, observed_at, changes) VALUES (?,?,?,?,?)",
                           (watch_id, base, sha, now, changes))

    def _delivered(self, db: sqlite3.Connection, watch_id: str, base: str) -> bool:
        """이 기준에서 `cleared`가 아닌 알림이 마지막 `cleared` 뒤에 전달된 적이 있는가."""
        row = db.execute("SELECT MAX(CASE WHEN kind!=? THEN delivered_at END) AS sent, MAX(CASE WHEN kind=? THEN created_at END) AS cleared"
                         " FROM ops_notices WHERE watch_id=? AND baseline_sha=?", (CLEARED, CLEARED, watch_id, base)).fetchone()
        return row["sent"] is not None and (row["cleared"] is None or row["sent"] > row["cleared"])

    def mark_delivered(self, notice_id: str) -> None:
        with closing(self._connect()) as db, db:
            if not db.execute("UPDATE ops_notices SET delivered_at=? WHERE notice_id=?", (_now(), notice_id)).rowcount:
                raise NotFound(notice_id)

    def acknowledge(self, watch_id: str, seen_sha: str, seen_revision: int) -> None:
        """사용자가 본 분석까지를 새 기준으로 삼는다. 그사이 커밋이나 분석 결과가 바뀌었으면 거부한다."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            watch = self._watch(db, watch_id)
            if (watch["latest_sha"], watch["revision"]) != (seen_sha, seen_revision):
                raise Conflict("changed")
            db.execute("UPDATE ops_watches SET baseline_sha=latest_sha, baseline_result=latest_result WHERE watch_id=?", (watch_id,))
            db.execute("UPDATE ops_notices SET status='confirmed' WHERE watch_id=? AND status='open'", (watch_id,))

    def respond(self, watch_id: str, notice_id: str, action: str, reason: str, user_id: str) -> None:
        reason = redact_secrets((reason or "").strip())[0][:MAX_REASON]
        if action not in ACTIONS or (action == "modify" and not reason):
            raise ValueError(action)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM ops_notices WHERE notice_id=? AND watch_id=?", (notice_id, watch_id)).fetchone()
            if row is None:
                raise NotFound(notice_id)
            if row["status"] != "open":
                raise Conflict(row["status"])
            db.execute("UPDATE ops_notices SET response=?, reason=?, responded_by=?, responded_at=? WHERE notice_id=?",
                       (action, reason, user_id, _now(), notice_id))

    def view(self, plan_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {"watch": None, "notices": [], "changes": [], "unverified": [], "still_unknown": [], "history": []}
        with closing(self._connect()) as db:
            watch = db.execute("SELECT * FROM ops_watches WHERE plan_id=?", (plan_id,)).fetchone()
            if watch is None:
                return out
            out["watch"] = {k: watch[k] for k in ("watch_id", "repo", "branch", "baseline_sha", "latest_sha", "revision", "last_checked_at")}
            if watch["latest_result"] is not None and (watch["latest_sha"], watch["latest_result"]) != (
                    watch["baseline_sha"], watch["baseline_result"]):
                report = oc.compare(json.loads(watch["baseline_result"]), json.loads(watch["latest_result"]))
                out.update(_changes(report), still_unknown=list(report.still_unknown))
            for row in db.execute("SELECT * FROM ops_notices WHERE watch_id=? AND status='open' ORDER BY created_at, kind",
                                  (watch["watch_id"],)):
                item = {k: row[k] for k in ("notice_id", "kind", "created_at", "response", "reason")}
                out["notices"].append({**item, "fields": json.loads(row["fields"])})
            for row in db.execute("SELECT * FROM ops_history WHERE watch_id=? ORDER BY seq", (watch["watch_id"],)):
                out["history"].append({"sha": row["sha"], "observed_at": row["observed_at"], **json.loads(row["changes"])})
        return out
