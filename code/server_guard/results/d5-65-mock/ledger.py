"""Persistent #65 mock reservations. No network transport is provided."""
import json
import sqlite3
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from plan import CAPS, MODEL, SETTINGS, canonical, digest, sha

APPLICATION = 65051
SCHEMA = 1


class Blocked(RuntimeError):
    pass


def utc():
    return datetime.now(timezone.utc).isoformat()


def check_plan(bundle):
    if (digest(bundle.plan) != bundle.identity or
        digest(bundle.cases) != bundle.plan["evaluation_cases_sha256"]):
        raise Blocked("plan identity mismatch")


class Ledger:
    def __init__(self, directory, ledger_id, bundle):
        self.directory = Path(directory).absolute()
        if self.directory.resolve() != self.directory:
            raise Blocked("ledger must be at its canonical path")
        self.path = self.directory / "ledger.sqlite"
        if not ledger_id.startswith("d5-65-mock-"):
            raise Blocked("wrong ledger namespace")
        try:
            UUID(ledger_id.removeprefix("d5-65-mock-"))
        except ValueError:
            raise Blocked("invalid ledger identity") from None
        self.ledger_id = ledger_id
        self.bundle = bundle
        self.jobs = {job["job_id"]: job for job in bundle.plan["jobs"]}
        self.identity = canonical(dict(path=str(self.path), schema=SCHEMA,
                                       experiment="d5-65-mock", ledger_id=ledger_id,
                                       plan=bundle.identity, caps=CAPS, approval="ED-04e mock only"))

    @classmethod
    def initialize(cls, directory, bundle):
        check_plan(bundle)
        ledger = cls(directory, f"d5-65-mock-{uuid4()}", bundle)
        # A surviving directory prevents accidental reinitialization after DB loss.
        ledger.directory.mkdir(mode=0o700)
        with sqlite3.connect(ledger.path) as db:
            db.executescript(f"""
                PRAGMA application_id={APPLICATION};
                PRAGMA user_version={SCHEMA};
                PRAGMA synchronous=FULL;
                CREATE TABLE meta (identity TEXT NOT NULL, created TEXT NOT NULL, stop TEXT);
                CREATE TABLE calls (
                    seq INTEGER PRIMARY KEY, job TEXT UNIQUE NOT NULL,
                    stage TEXT NOT NULL CHECK(stage IN ('base','dev')),
                    reserved TEXT NOT NULL, requested_model TEXT NOT NULL,
                    original_prompt_sha256 TEXT NOT NULL, sent_prompt_sha256 TEXT NOT NULL,
                    completed TEXT, result TEXT
                );
            """)
            db.execute("INSERT INTO meta VALUES (?, ?, NULL)", (ledger.identity, utc()))
        return ledger

    @contextmanager
    def transaction(self):
        check_plan(self.bundle)
        if not self.path.is_file() or self.path.resolve() != self.path:
            raise Blocked("ledger missing or redirected")
        db = None
        try:
            mode = self.path.stat().st_mode
            if not (mode & stat.S_IRUSR and mode & stat.S_IWUSR):
                raise Blocked("ledger owner permissions do not allow read/write")
            # Serialize transient SQLite writer contention. A held lock still
            # closes the request path when this bounded wait expires.
            db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=1,
                                 isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION or
                db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA or
                db.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
                raise Blocked("invalid ledger")
            meta = db.execute("SELECT * FROM meta").fetchall()
            if len(meta) != 1 or meta[0]["identity"] != self.identity:
                raise Blocked("ledger identity mismatch")
            yield db, meta[0]
            db.commit()
        except (sqlite3.Error, OSError):
            raise Blocked("ledger unavailable") from None
        finally:
            if db is not None:
                db.close()

    def reserve(self, job_id, payload, *, dev_approval=None, official_mock_complete=False):
        with self.transaction() as (db, meta):
            job = self.jobs.get(job_id)
            if job is None or job not in self.bundle.plan["jobs"]:
                raise Blocked("unplanned job")
            if (payload["model"] != MODEL or
                payload["response_format"] != {"type": "json_object"} or
                payload["max_completion_tokens"] != SETTINGS["max_completion_tokens"] or
                len(payload["messages"]) != 1 or payload["messages"][0]["role"] != "user" or
                sha(payload["messages"][0]["content"]) != job["sent_prompt_sha256"]):
                raise Blocked("payload identity mismatch")
            if meta["stop"]:
                raise Blocked("execution stopped")
            if db.execute("SELECT 1 FROM calls WHERE job=?", (job_id,)).fetchone():
                raise Blocked("job already reserved")
            rows = db.execute("SELECT stage, result FROM calls").fetchall()
            stage = job["stage"]
            count = sum(row["stage"] == stage for row in rows)
            if count >= CAPS[stage] or len(rows) >= sum(CAPS.values()):
                raise Blocked("reservation cap")
            if any(row["result"] is None for row in rows):
                raise Blocked("unresolved prior reservation")
            if stage == "dev":
                complete = sum(row["stage"] == "base" and row["result"] is not None
                               for row in rows) == CAPS["base"]
                if not (complete and official_mock_complete is True and
                        dev_approval == "synthetic-dev-fixture"):
                    raise Blocked("mock development gate")
            cursor = db.execute(
                "INSERT INTO calls(job,stage,reserved,requested_model,original_prompt_sha256,"
                "sent_prompt_sha256) VALUES(?,?,?,?,?,?)",
                (job_id, stage, utc(), MODEL, job["original_prompt_sha256"], job["sent_prompt_sha256"]),
            )
            seq = cursor.lastrowid
        return seq

    def complete(self, seq, result):
        with self.transaction() as (db, _):
            cursor = db.execute("UPDATE calls SET completed=?, result=? WHERE seq=? AND result IS NULL",
                                (utc(), canonical(result), seq))
            if cursor.rowcount != 1:
                raise Blocked("invalid completion")
            if result["status"] == "E":
                db.execute("UPDATE meta SET stop=?", (result["error_code"],))

    def export(self):
        with self.transaction() as (db, meta):
            calls = []
            for row in db.execute("SELECT * FROM calls ORDER BY seq"):
                item = dict(row)
                result = json.loads(item.pop("result") or "null")
                item.update(returned_model=result["returned_model"] if result else None,
                            usage=result["usage"] if result else None,
                            state=result["status"] if result else "unknown",
                            raw_sha256=result["raw_sha256"] if result else None,
                            error_code=result["error_code"] if result else None)
                calls.append(item)
            return dict(mock=True, ledger_id=self.ledger_id, plan=self.bundle.identity,
                        created=meta["created"], stop=meta["stop"], calls=calls,
                        reserved={stage: sum(c["stage"] == stage for c in calls) for stage in CAPS},
                        total=len(calls), unknown_usage=sum(c["usage"] is None for c in calls))

    def results(self):
        with self.transaction() as (db, _):
            saved = {row["job"]: dict(row) for row in db.execute(
                "SELECT job, requested_model, reserved, completed, result FROM calls")}
        rows = []
        for job in self.bundle.plan["jobs"]:
            record = saved.get(job["job_id"])
            if record is None:
                outcome = dict(status="U", error_code="not_reserved")
                metadata = dict(requested_model=None, reserved=None, completed=None)
            else:
                response = record.pop("result")
                outcome = json.loads(response) if response is not None else dict(
                    status="U", error_code="reserved_unknown")
                metadata = {key: record[key] for key in ("requested_model", "reserved", "completed")}
            rows.append(dict(job, expected_reply=self.bundle.cases[job["case_id"]]["expected"],
                             **metadata, **outcome))
        return rows
