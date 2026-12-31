"""운영 변경 알림의 저장: 감시 대상(배포 커밋과 지금 커밋), 알림, 변화 기록, 사용자 응답.

- 비교 규칙은 `ops_change`에 있다. 이 모듈은 저장만 하고 GitHub·클라우드를 부르지 않는다.
- 분석 결과는 항목의 상태·값·후보만 남긴다. 근거 경로와 줄, 환경변수의 값은 남기지 않는다.
- 로그인을 켜고 `SERVER_GUARD_DB`를 준 서버는 공용 DB의 같은 이름 표를 쓴다. 고치는 일은 감시 대상의 행을 먼저 잠그고 시작한다
  (MySQL은 잠근 뒤에 읽어야 앞 사람이 저장한 값을 본다. SQLite는 쓰기가 한 줄로 선다).
- 「확인」만 비교 기준(baseline)을 옮긴다. 채택·보류·수정 요청은 응답만 기록한다.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from . import ops_change as oc
from .db import Database, retried
from .secret_values import redact_secrets

ACTIONS = ("adopt", "hold", "modify")
CLEARED = "cleared"
MAX_REASON = 500
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_watches (watch_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL,
    repo TEXT NOT NULL, branch TEXT NOT NULL, last_seen_sha TEXT NOT NULL, last_checked_at TEXT,
    baseline_sha TEXT NOT NULL, baseline_result TEXT NOT NULL, latest_sha TEXT, latest_result TEXT,
    revision INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'active', pending_sha TEXT, pending_since TEXT,
    is_public INTEGER NOT NULL DEFAULT 0, head_observed_at TEXT, deployed_sha TEXT NOT NULL, backend TEXT);
CREATE TABLE IF NOT EXISTS ops_notices (notice_id TEXT PRIMARY KEY, watch_id TEXT NOT NULL, kind TEXT NOT NULL,
    change_key TEXT NOT NULL, fields TEXT NOT NULL, baseline_sha TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL, delivered_at TEXT, response TEXT, reason TEXT, responded_by TEXT, responded_at TEXT,
    superseded_at TEXT);
CREATE TABLE IF NOT EXISTS ops_history (seq INTEGER PRIMARY KEY AUTOINCREMENT, watch_id TEXT NOT NULL,
    baseline_sha TEXT NOT NULL, sha TEXT NOT NULL, observed_at TEXT NOT NULL, changes TEXT NOT NULL);
"""
# #510으로 만든 파일에는 없는 칸. 공용 DB(MySQL)로 옮기면 DDL이 대신한다(임시 SQLite 코드).
_ADDED_COLUMNS = (("ops_watches", "state", "TEXT NOT NULL DEFAULT 'active'"), ("ops_watches", "pending_sha", "TEXT"),
                  ("ops_watches", "pending_since", "TEXT"), ("ops_watches", "is_public", "INTEGER NOT NULL DEFAULT 0"),
                  ("ops_watches", "head_observed_at", "TEXT"), ("ops_watches", "deployed_sha", "TEXT"), ("ops_watches", "backend", "TEXT"),
                  ("ops_notices", "superseded_at", "TEXT"))
ACTIVE = "active"
UNREACHABLE = "unreachable"                 # 404: 비공개 전환과 삭제를 가를 수 없다
CLOSED = "closed"                           # 배포를 되돌렸거나 가상 환경이 꺼져 서버가 없다 — 다시 열지 않는다. 알림과 기록은 남긴다
REPLACED_FOR = timedelta(hours=24)          # 대체된 알림의 보고를 기다리는 시간(대체된 때부터, 근거를 잰 값은 아니다)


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


class _Found(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return self


class _Shared:
    """공용 DB의 트랜잭션을 아래 문장들이 쓰는 모양(`execute(...).fetchone()`)으로 바꾼다."""

    def __init__(self, tx):
        self._tx = tx

    def execute(self, statement: str, params: tuple = ()) -> _Found:
        if statement.startswith("SELECT"):
            return _Found(self._tx.all(statement, params))
        self._tx.execute(statement, params)
        return _Found()


class OpsWatchStore:
    def __init__(self, path: Path | None = None, *, database: Database | None = None):
        self._database = database
        self._lock = " FOR UPDATE" if database is not None and database.mysql else ""
        if database is not None:
            return
        self.path = Path(path)
        with closing(self._connect()) as db, db:
            db.executescript(_SCHEMA)
            for table, name, ddl in _ADDED_COLUMNS:
                try:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _reading(self):
        if self._database is not None:
            with self._database.transaction() as tx:
                yield _Shared(tx)
            return
        with closing(self._connect()) as db:
            yield db

    @contextmanager
    def _writing(self):
        if self._database is not None:
            with self._database.transaction() as tx:
                yield _Shared(tx)
            return
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _watch(self, db, watch_id: str) -> Mapping[str, Any]:
        """감시 대상의 행을 잠그고 읽는다."""
        row = db.execute("SELECT * FROM ops_watches WHERE watch_id=?" + self._lock, (watch_id,)).fetchone()
        if row is None:
            raise NotFound(watch_id)
        return row

    @retried
    def register(self, *, plan_id: str, user_id: str, repo: str, branch: str, baseline_sha: str,
                 result: Mapping[str, Any], public: bool = False, backend: str | None = None) -> str:
        """계획 하나에 감시 대상 하나. 승인은 계획마다 한 번만 실행되므로 같은 계획의 등록이 또 오면 반복 요청으로 본다:
        저장소와 브랜치가 같으면 있던 감시 번호와 기록을 그대로 두고, 다르면 지우지 않고 `Conflict`로 거절한다.
        `deployed_sha`는 처음 배포한 커밋이라 여기서 한 번만 적는다(`baseline_sha`는 「확인」하면 옮겨진다).

        `backend`는 등록한 서버의 실행 방식(`engine`·`aws-start` 등)이다. 계획 ID는 프로젝트 이름으로 만들어져 실행 방식을 가리지 못한다.

        `public`이 참인 저장소만 봇의 확인 목록에 나간다. 모르면 거짓이다(비공개 저장소 이름이 봇에 나가지 않게)."""
        watch_id = uuid.uuid4().hex
        with self._writing() as db:
            old = db.execute("SELECT watch_id, repo, branch FROM ops_watches WHERE plan_id=?", (plan_id,)).fetchone()
            if old:
                if (old["repo"], old["branch"]) != (repo, branch):
                    raise Conflict("other_repo")
                return old["watch_id"]
            values = dict(watch_id=watch_id, plan_id=plan_id, repo=repo, branch=branch, last_seen_sha=baseline_sha, baseline_sha=baseline_sha,
                          baseline_result=_slim(result), revision=0, state=ACTIVE, is_public=int(public), deployed_sha=baseline_sha, backend=backend)
            if self._database is None:                               # 공용 DB는 만든 사람을 plan_owners에서 읽는다
                values["user_id"] = user_id
            db.execute(f"INSERT INTO ops_watches ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
        return watch_id

    @retried
    def apply_analysis(self, watch_id: str, sha: str, result: Mapping[str, Any], *,
                       baseline: tuple[str, Mapping[str, Any]] | None = None, seen: bool = True) -> None:
        """지금 커밋의 분석을 반영한다. 내용이 같으면 알림을 그대로 두고, 달라지면 새 알림으로 바꾼다.

        `baseline`(기준 커밋, 그 커밋을 다시 분석한 성공 결과)을 주면 일부 실패로 남은 기준을 같은 저장에서 채운다. 따로 먼저 채우면
        옛 분석과 비교한 「변화가 사라짐」이 지금 커밋의 분석이 끝나기 전에 봇에 나갈 수 있다. 기준이 그사이 옮겨졌으면 채우지 않는다.
        `seen`이 거짓이면(기준을 다시 분석해야 했는데 실패했다) 비교와 알림만 하고 본 커밋과 기다리던 커밋은 그대로 둔다.

        분석이 실패(일부 실패 포함)했으면 「확인하지 못함」 알림까지만 만들고 본 커밋(`last_seen_sha`)과 기다리던 커밋은 그대로 둔다.
        성공했으면 기다리던 커밋(`pending_sha`)을 비운다. 남겨 두면 브랜치가 그 커밋으로 되돌아갔을 때 봇의 보고가 중복으로 걸러진다."""
        with self._writing() as db:
            watch = self._watch(db, watch_id)
            base, stored, now = watch["baseline_sha"], _slim(result), _now()
            base_result, filled = watch["baseline_result"], False
            if baseline is not None and baseline[0] == base and json.loads(base_result).get("run_status") != "success":
                base_result, filled = _slim(baseline[1]), True
                db.execute("UPDATE ops_watches SET baseline_result=? WHERE watch_id=?", (base_result, watch_id))
            db.execute("UPDATE ops_watches SET last_checked_at=? WHERE watch_id=?", (now, watch_id))
            if seen and result.get("run_status") == "success":
                db.execute("UPDATE ops_watches SET last_seen_sha=?, pending_sha=NULL, pending_since=NULL WHERE watch_id=?", (sha, watch_id))
            if (sha, stored) == (watch["latest_sha"], watch["latest_result"]) and not filled:     # 같은 분석을 다시 저장하면 알림 상태를 그대로 둔다
                return
            db.execute("UPDATE ops_watches SET latest_sha=?, latest_result=?, revision=revision+1 WHERE watch_id=?",
                       (sha, stored, watch_id))                                    # 같은 커밋도 결과가 다르면 새 판
            self._compare(db, watch_id, base, base_result, sha, stored, now)

    def _compare(self, db, watch_id: str, base: str, base_result: str, sha: str, stored: str, now: str) -> None:
        """기준과 지금 분석을 비교해 열린 알림과 변화 기록을 맞춘다."""
        report = oc.compare(json.loads(base_result), json.loads(stored))
        wanted = {n.change_key: n for n in oc.notices(report, watch_id, base)}
        rows = db.execute("SELECT notice_id, kind, change_key FROM ops_notices WHERE watch_id=? AND status='open'",
                          (watch_id,)).fetchall()
        for row in rows:
            if row["change_key"] not in wanted and not (row["kind"] == CLEARED and not wanted):
                db.execute("UPDATE ops_notices SET status='superseded', superseded_at=? WHERE notice_id=?", (now, row["notice_id"]))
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

    def _delivered(self, db, watch_id: str, base: str) -> bool:
        """이 기준에서 `cleared`가 아닌 알림이 마지막 `cleared` 뒤에 전달된 적이 있는가. 「확인」 앞의 알림은 세지 않는다."""
        row = db.execute("SELECT MAX(CASE WHEN kind!=? THEN delivered_at END) AS sent, MAX(CASE WHEN kind=? THEN created_at END) AS cleared"
                         " FROM ops_notices WHERE watch_id=? AND baseline_sha=? AND status!='confirmed'", (CLEARED, CLEARED, watch_id, base)).fetchone()
        return row["sent"] is not None and (row["cleared"] is None or row["sent"] > row["cleared"])

    @retried
    def mark_delivered(self, notice_id: str) -> None:
        """전달 성공 보고를 기록한다(처음 한 번만. 같은 보고가 다시 와도 시각과 알림을 늘리지 않는다).

        보내는 사이에 변화가 사라져 이미 대체된 알림이면, 지금 변화가 정말 없는지 확인해 `cleared`를 한 번 만든다.
        사용자가 「확인」해 닫은 알림이나 변화가 남아 있는 경우는 그대로 둔다."""
        with self._reading() as db:                                  # 알림의 감시 대상은 바뀌지 않는다
            found = db.execute("SELECT watch_id FROM ops_notices WHERE notice_id=?", (notice_id,)).fetchone()
        if found is None:
            raise NotFound(notice_id)
        with self._writing() as db:
            self._watch(db, found["watch_id"])
            row = db.execute("SELECT watch_id, kind, status, delivered_at FROM ops_notices WHERE notice_id=?", (notice_id,)).fetchone()
            if row["delivered_at"] is not None:
                return
            now = _now()
            db.execute("UPDATE ops_notices SET delivered_at=? WHERE notice_id=?", (now, notice_id))
            if row["status"] == "superseded" and row["kind"] != CLEARED:
                self._clear_if_resolved(db, row["watch_id"], now)

    def _clear_if_resolved(self, db, watch_id: str, now: str) -> None:
        watch = self._watch(db, watch_id)
        if watch["latest_result"] is None:
            return
        base = watch["baseline_sha"]
        report = oc.compare(json.loads(watch["baseline_result"]), json.loads(watch["latest_result"]))
        if oc.notices(report, watch_id, base):                                                 # 변화가 아직 남아 있다
            return
        if db.execute("SELECT 1 FROM ops_notices WHERE watch_id=? AND kind=? AND status='open'", (watch_id, CLEARED)).fetchone():
            return
        if self._delivered(db, watch_id, base):
            db.execute("INSERT INTO ops_notices (notice_id, watch_id, kind, change_key, fields, baseline_sha, created_at, status)"
                       " VALUES (?,?,?,?,?,?,?,'open')", (uuid.uuid4().hex, watch_id, CLEARED, uuid.uuid4().hex, "[]", base, now))

    # ----- 「새 커밋 확인」이 쓰는 것(`ops_connect`) -----

    def target(self, plan_id: str) -> dict[str, Any] | None:
        """확인할 저장소. `retry`는 마지막 분석이 실패로 끝나 커밋이 그대로여도 다시 분석할지다.
        `refill`은 비교 기준이 아직 배포한 커밋이고 그 분석이 일부 실패로 남아, 기준부터 다시 분석할지다.
        `compared`는 기준과 비교한 분석이 이미 있는지, `latest_sha`는 그 분석이 맞는 마지막 커밋이다(문서만 바뀐 커밋이면 함께 옮긴다)."""
        with self._reading() as db:
            row = db.execute("SELECT watch_id, repo, branch, state, last_seen_sha, baseline_sha, baseline_result, latest_sha, latest_result, deployed_sha"
                             " FROM ops_watches WHERE plan_id=?", (plan_id,)).fetchone()
        if row is None:
            return None
        latest = json.loads(row["latest_result"]) if row["latest_result"] is not None else {}
        return {**{k: row[k] for k in ("watch_id", "repo", "branch", "state", "last_seen_sha", "baseline_sha", "latest_sha")},
                "retry": latest.get("run_status") in ("failure", "partial_failure"),
                "refill": row["baseline_sha"] == row["deployed_sha"] and json.loads(row["baseline_result"]).get("run_status") != "success",
                "compared": row["latest_result"] is not None}

    @retried
    def refill_baseline(self, watch_id: str, sha: str, result: Mapping[str, Any]) -> None:
        """일부 실패로 남은 기준을 **같은 커밋**의 성공한 분석으로 바꾸고, 비교해 둔 분석이 있으면 알림을 다시 맞춘다.

        그사이 사용자가 「확인」해 기준이 옮겨졌으면 그대로 둔다. 비교 결과가 달라지므로 판(`revision`)을 올려 옛 화면의 「확인」을 거부한다."""
        with self._writing() as db:
            watch, stored = self._watch(db, watch_id), _slim(result)
            if watch["baseline_sha"] != sha or json.loads(watch["baseline_result"]).get("run_status") == "success":
                return
            db.execute("UPDATE ops_watches SET baseline_result=? WHERE watch_id=?", (stored, watch_id))
            if watch["latest_result"] is not None:
                db.execute("UPDATE ops_watches SET revision=revision+1 WHERE watch_id=?", (watch_id,))
                self._compare(db, watch_id, sha, stored, watch["latest_sha"], watch["latest_result"], _now())

    @retried
    def hide(self, watch_id: str) -> None:
        """비공개로 바뀐 저장소: 뒤의 확인이 실패하더라도 이름이 봇에 나가지 않게 바로 뺀다."""
        with self._writing() as db:
            db.execute("UPDATE ops_watches SET is_public=0 WHERE watch_id=?", (watch_id,))

    @retried
    def record_repo(self, watch_id: str, *, public: bool | None, was: str | None = None) -> None:
        """조회한 공개 여부. 볼 수 있으면 `active`로 되돌리고, 볼 수 없으면(None) `unreachable`로 둔다. `closed`는 되돌리지 않는다.
        `was`(확인을 시작할 때의 상태)를 주면 그사이 상태가 바뀌었을 때 덮지 않는다 — 분석하는 동안 봇이 404를 보고했을 수 있다."""
        with self._writing() as db:
            if public is None:
                db.execute("UPDATE ops_watches SET state=? WHERE watch_id=? AND state<>?", (UNREACHABLE, watch_id, CLOSED))
            else:
                db.execute("UPDATE ops_watches SET state=?, is_public=? WHERE watch_id=? AND state<>? AND state=COALESCE(?, state)",
                           (ACTIVE, int(public), watch_id, CLOSED, was))

    @retried
    def close(self, plan_id: str) -> None:
        """배포를 되돌려 서버가 없어졌다: 봇의 확인 목록과 보낼 알림에서 뺀다. 감시 대상이 없는 계획이면 아무것도 하지 않는다."""
        with self._writing() as db:
            db.execute("UPDATE ops_watches SET state=? WHERE plan_id=?", (CLOSED, plan_id))

    @retried
    def close_backend(self, backend: str) -> None:
        """이 실행 방식의 서버가 모두 사라졌다(메모리 안의 가상 환경을 다시 켰다): 그 방식으로 등록한 것만 멈춘다."""
        with self._writing() as db:
            db.execute("UPDATE ops_watches SET state=? WHERE backend=?", (CLOSED, backend))

    @retried
    def record_head(self, watch_id: str, *, seen: str | None = None) -> None:
        """커밋을 읽은 시각. `seen`을 주면(분석할 변화가 없는 커밋) 그 커밋까지 본 것으로 하고 기다리던 커밋을 비운다.

        비교해 둔 분석이 있으면 그 커밋(`latest_sha`)도 함께 옮긴다. 코드가 같아 분석이 그대로 맞고, 두면 확인할 때마다 두 커밋을 또 비교한다."""
        with self._writing() as db:
            db.execute("UPDATE ops_watches SET last_checked_at=? WHERE watch_id=?", (_now(), watch_id))
            if seen is not None:
                db.execute("UPDATE ops_watches SET last_seen_sha=?, latest_sha=CASE WHEN latest_result IS NULL THEN NULL ELSE ? END,"
                           " pending_sha=NULL, pending_since=NULL WHERE watch_id=?", (seen, seen, watch_id))

    # ----- 봇 창구가 쓰는 것(GitHub를 부르지 않는다) -----

    def public_active(self) -> list[dict[str, str]]:
        """봇이 확인할 공개 저장소. 상태가 `active`이고 공개로 등록된 것만."""
        with self._reading() as db:
            rows = db.execute("SELECT watch_id, repo, branch, last_seen_sha FROM ops_watches WHERE state=? AND is_public=1"
                              " ORDER BY watch_id", (ACTIVE,)).fetchall()
        return [{k: row[k] for k in ("watch_id", "repo", "branch", "last_seen_sha")} for row in rows]

    @retried
    def report_head(self, watch_id: str, head_sha: str | None, observed_at: datetime) -> str:
        """봇이 본 새 커밋을 접수한다. `accepted`·`duplicate`·`closed`.

        접수만으로 `last_seen_sha`를 옮기지 않는다(분석이 끝난 뒤에 서버가 옮긴다). 대기 시작 시각은 서버 시계로 잰다.
        마지막으로 받은 커밋보다 먼저 본 커밋이 늦게 닿으면(`head_observed_at`) 대기를 바꾸지 않고 `duplicate`로 답한다. 확인 성공
        보고(`last_checked_at`)는 같은 조회의 커밋보다 먼저 닿을 수 있어 이 비교에 쓰지 않는다. 두 시계가 어긋나 새 보고가
        걸러져도 봇이 다음 주기에 다시 보고한다. 커밋을 읽은 것도 확인이라 `last_checked_at`을 앞으로만 옮긴다.
        `head_sha`가 없으면 404 보고다: 곧바로 `unreachable`로 바꿔 확인 목록에서 뺀다(비공개로 바뀐 저장소의 이름이 계속 나가지
        않게). 그보다 나중에 확인에 성공했으면 바꾸지 않고 `duplicate`로 답한다. `is_public`은 그대로 두고, 저장소를 다시 볼 수
        있을 때 `active`로 되돌리는 일은 서버의 재조회가 맡는다(`record_repo`: 사용자가 「새 커밋 확인」을 누를 때. 자동 재조회는 아직 없음)."""
        with self._writing() as db:
            row = db.execute("SELECT state, is_public, last_seen_sha, pending_sha, last_checked_at, head_observed_at"
                             " FROM ops_watches WHERE watch_id=?" + self._lock, (watch_id,)).fetchone()
            if row is None or row["state"] != ACTIVE or not row["is_public"]:
                return "closed"
            seen_at = min(observed_at.astimezone(timezone.utc), datetime.now(timezone.utc))
            checked_at = datetime.fromisoformat(row["last_checked_at"]) if row["last_checked_at"] else None
            newest = checked_at if head_sha is None else (
                datetime.fromisoformat(row["head_observed_at"]) if row["head_observed_at"] else None)
            if newest is not None and seen_at < newest:
                return "duplicate"
            if head_sha is None:
                db.execute("UPDATE ops_watches SET state=? WHERE watch_id=?", (UNREACHABLE, watch_id))
                return "accepted"
            db.execute("UPDATE ops_watches SET head_observed_at=?, last_checked_at=? WHERE watch_id=?",
                       (seen_at.isoformat(), max(seen_at, checked_at or seen_at).isoformat(), watch_id))
            if head_sha == (row["pending_sha"] or row["last_seen_sha"]):               # 직전에 접수한 커밋
                return "duplicate"
            db.execute("UPDATE ops_watches SET pending_sha=?, pending_since=? WHERE watch_id=?", (head_sha, _now(), watch_id))
            return "accepted"

    @retried
    def record_checks(self, watch_ids: list[str], checked_at: datetime) -> None:
        """조회에 성공한 대상의 마지막 확인 시각을 적는다. 닫혔거나 모르는 대상은 건너뛰고, 시각은 뒤로 가지 않으며 미래로 가지 않는다."""
        when = min(checked_at.astimezone(timezone.utc), datetime.now(timezone.utc))
        with self._writing() as db:
            for watch_id in sorted(set(watch_ids)):                  # 두 보고가 겹쳐도 같은 순서로 잠근다
                row = db.execute("SELECT last_checked_at FROM ops_watches WHERE watch_id=? AND state=? AND is_public=1" + self._lock,
                                 (watch_id, ACTIVE)).fetchone()
                if row is None:
                    continue
                if row["last_checked_at"] is None or datetime.fromisoformat(row["last_checked_at"]) < when:
                    db.execute("UPDATE ops_watches SET last_checked_at=? WHERE watch_id=?", (when.isoformat(), watch_id))

    def bot_notices(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """봇에 줄 (보낼 알림, 보고만 되찾을 알림). 공개 저장소의, 전송 성공 보고가 없는 알림만 준다.

        한 번의 조회로 읽어 나누므로, 읽는 동안 404가 처리돼도 한 알림이 두 목록에 함께 들어가지 않는다.
        - 보낼 알림: `active`인 저장소의 열린 알림. 볼 수 없다는 알림(`unwatchable`)만 `unreachable`이어도 보낸다.
        - 되찾을 알림: 최근 대체됐거나, 저장소를 볼 수 없거나 배포를 되돌려 보류한 알림. 봇이 보낸 직후 꺼졌는지 채널에서 찾는 용도라
          저장소 이름 없이 ID와 만든 시각만 준다. 보류한 알림은 `active`로 돌아오면 보낼 알림에 다시 나온다.
        비공개 저장소의 알림과 사용자가 확인한 알림은 어느 쪽에도 없다(운영 화면에서만 보인다)."""
        since = datetime.now(timezone.utc) - REPLACED_FOR
        with self._reading() as db:
            rows = db.execute("SELECT n.notice_id, n.kind, w.repo, n.change_key, n.created_at, n.status, n.superseded_at, w.state"
                              " FROM ops_notices n JOIN ops_watches w ON w.watch_id=n.watch_id"
                              " WHERE n.status IN ('open', 'superseded') AND n.delivered_at IS NULL AND w.is_public=1"
                              " ORDER BY n.created_at, n.notice_id").fetchall()
        send, look_up = [], []
        for row in rows:
            if row["status"] == "open" and (row["state"] == ACTIVE or (row["kind"] == "unwatchable" and row["state"] != CLOSED)):
                send.append({k: row[k] for k in ("notice_id", "kind", "repo", "change_key", "created_at")})
            elif row["status"] == "open" or datetime.fromisoformat(row["superseded_at"] or row["created_at"]) >= since:
                look_up.append({k: row[k] for k in ("notice_id", "created_at")})
        return send, look_up

    def has_notice(self, notice_id: str) -> bool:
        with self._reading() as db:
            return db.execute("SELECT 1 FROM ops_notices WHERE notice_id=?", (notice_id,)).fetchone() is not None

    @retried
    def acknowledge(self, watch_id: str, seen_sha: str, seen_revision: int) -> None:
        """사용자가 본 분석까지를 새 기준으로 삼는다. 그사이 커밋이나 분석 결과가 바뀌었으면 거부한다."""
        with self._writing() as db:
            watch = self._watch(db, watch_id)
            if (watch["latest_sha"], watch["revision"]) != (seen_sha, seen_revision):
                raise Conflict("changed")
            db.execute("UPDATE ops_watches SET baseline_sha=latest_sha, baseline_result=latest_result WHERE watch_id=?", (watch_id,))
            # 이미 대체된 알림도 닫는다. 같은 커밋을 다시 분석했으면 기준의 커밋 ID가 그대로라 ID만으로는 앞 기준의 알림을 가릴 수 없다.
            db.execute("UPDATE ops_notices SET status='confirmed' WHERE watch_id=? AND status IN ('open', 'superseded')", (watch_id,))

    @retried
    def respond(self, watch_id: str, notice_id: str, action: str, reason: str, user_id: str) -> None:
        reason = redact_secrets((reason or "").strip())[0][:MAX_REASON]
        if action not in ACTIONS or (action == "modify" and not reason):
            raise ValueError(action)
        with self._writing() as db:
            self._watch(db, watch_id)
            row = db.execute("SELECT status FROM ops_notices WHERE notice_id=? AND watch_id=?", (notice_id, watch_id)).fetchone()
            if row is None:
                raise NotFound(notice_id)
            if row["status"] != "open":
                raise Conflict(row["status"])
            who, person = ("responded_by", user_id) if self._database is None else ("responded_by_github_id", int(user_id.removeprefix("github:")))
            db.execute(f"UPDATE ops_notices SET response=?, reason=?, {who}=?, responded_at=? WHERE notice_id=?",
                       (action, reason, person, _now(), notice_id))

    def view(self, plan_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {"watch": None, "notices": [], "changes": [], "unverified": [], "still_unknown": [], "history": []}
        with self._reading() as db:
            watch = db.execute("SELECT * FROM ops_watches WHERE plan_id=?", (plan_id,)).fetchone()
            if watch is None:
                return out
            out["watch"] = {k: watch[k] for k in ("watch_id", "repo", "branch", "baseline_sha", "latest_sha", "revision", "last_checked_at", "state")}
            out["watch"]["is_public"] = bool(watch["is_public"])    # 화면이 「자동 확인 안 함」과 「볼 수 없음」을 가려 안내한다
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
