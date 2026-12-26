"""engine 전용 원본 원장. 스냅샷에서 원본 기준을 역으로 채우지 않는다."""
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import sqlite3

from .content_gate import RestoreEvidence, manifest_key
from .port import CloudUnavailable

EVIDENCE_FILE = "web_source_evidence.sqlite3"


@contextmanager
def _transaction(path, *, create=False):
    try:
        url = Path(path).resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        with closing(sqlite3.connect(url, uri=True, timeout=3)) as db, db:
            yield db
    except (sqlite3.Error, OSError, OverflowError, ValueError):
        raise CloudUnavailable("source ledger unavailable") from None


def initialize(path):
    with _transaction(path, create=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS source_evidence (
            generation INTEGER PRIMARY KEY AUTOINCREMENT,
            instance TEXT NOT NULL, plan TEXT NOT NULL, backup TEXT NOT NULL,
            account TEXT NOT NULL, region TEXT NOT NULL, volume TEXT NOT NULL,
            captured TEXT NOT NULL, expires TEXT NOT NULL, algorithm TEXT NOT NULL,
            files INTEGER NOT NULL, size INTEGER NOT NULL, checksum TEXT NOT NULL,
            snapshot TEXT, completed TEXT, request TEXT,
            UNIQUE(instance,plan,backup), UNIQUE(instance,plan,snapshot),
            UNIQUE(instance,plan,request))""")


class EngineEvidence:
    """계획과 모의 서버 실행을 함께 고정한다. 재시작 시 같은 자원 번호라도 이전 결과를 쓰지 않는다."""

    def __init__(self, path, instance, plan, cloud, clock, account, region):
        self.path, self.instance, self.plan = path, instance, plan
        self.cloud, self.clock, self.account, self.region = cloud, clock, account, region
        self._sources = {}
        self._bound = {}

    def _manifest(self, volume):
        original = self.cloud.get(volume)
        key = manifest_key(getattr(original, "data_manifest", None))
        if original.id != volume or original.kind != "volume" or not key or not key[0]:
            raise CloudUnavailable("source manifest unavailable")
        return key

    def capture(self, volume, backup):
        files, size, checksum = self._manifest(volume)
        now = self.clock.now()
        expires = now + timedelta(hours=24)
        row = (self.instance, self.plan, backup, self.account, self.region, volume,
               now.isoformat(), expires.isoformat(), "manifest-v1", files, size, checksum)
        with _transaction(self.path) as db:
            gen = db.execute("""INSERT INTO source_evidence
                (instance,plan,backup,account,region,volume,captured,expires,algorithm,files,size,checksum)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", row).lastrowid
        return gen, now, expires, row

    def complete(self, captured, snapshot):
        gen, now, expires, row = captured
        end = self.clock.now()
        with _transaction(self.path) as db:
            changed = db.execute("""UPDATE source_evidence SET snapshot=?,completed=?
                WHERE generation=? AND instance=? AND plan=? AND backup=? AND snapshot IS NULL""",
                                 (snapshot, end.isoformat(), gen, *row[:3]))
            if changed.rowcount != 1:
                raise CloudUnavailable("source capture missing")
        proof = RestoreEvidence("", gen, self.account, self.region, row[5], snapshot,
                                now, end, expires, *row[8:])
        self._sources[snapshot] = proof, row

    def bind(self, volume, snapshot, request):
        if snapshot not in self._sources or type(request) is not str or not request.strip():
            raise CloudUnavailable("source not captured")
        proof, row = self._sources[snapshot]
        if proof.volume_id != volume:
            raise CloudUnavailable("source mismatch")
        with _transaction(self.path) as db:
            changed = db.execute("""UPDATE source_evidence SET request=?
                WHERE generation=? AND instance=? AND plan=? AND snapshot=? AND request IS NULL""",
                                 (request, proof.generation, self.instance, self.plan, snapshot))
            if changed.rowcount != 1:
                raise CloudUnavailable("source already bound or missing")
        proof = replace(proof, request_id=request)
        self._bound[request] = proof, row
        return proof

    def resolve(self, request):
        proof, row = self._bound[request]
        with _transaction(self.path) as db:
            current = db.execute("""SELECT instance,plan,backup,account,region,volume,captured,
                expires,algorithm,files,size,checksum,snapshot,completed,request
                FROM source_evidence WHERE generation=?""", (proof.generation,)).fetchone()
        expected = (*row, proof.snapshot_id, proof.completed_at.isoformat(), request)
        if current != expected or self._manifest(proof.volume_id) != row[-3:]:
            raise CloudUnavailable("source evidence changed")
        return proof
