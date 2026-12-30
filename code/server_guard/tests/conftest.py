from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.backup import BackupVerifier, DbBackupVerifier
from server_guard.clock import SimClock
from server_guard.executor import IntentLog
from server_guard.fake_cloud import FakeCloud
from server_guard.gate import Approval, Ledger
from server_guard.stop_proof import stop_proof_tags
from server_guard.wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud

MANIFEST = {"rows": 1000, "checksum": "abc123"}


class World:
    """Fake → Policy → Fault 순으로 씌운 시험 세계. 시드는 self.fake로, 호출은 self.cloud로."""

    def __init__(self, policy: Policy | None = None, recycle_bin: bool = True) -> None:
        self.clock = SimClock()
        self.fake = FakeCloud(self.clock)
        if recycle_bin:                      # 모의 클라우드는 실제 계정처럼 기본 규칙이 없다 — 시험 준비가 리전 수준 규칙 하나를 넣는다(D-099 ⑤). 없는 경우는 `World(recycle_bin=False)`
            self.fake.add_recycle_rule()
        self.cloud = FaultInjectingCloud(PolicyEnforcedCloud(self.fake, policy or Policy.sandbox()))
        self.verifier = BackupVerifier(self.cloud, self.clock.now)
        self.db_verifier = DbBackupVerifier(self.cloud, self.clock.now)
        self.ledger = Ledger()
        self.intents = IntentLog()
        self.approvers = frozenset({"owner"})
        self.policy_version = "v1"
        self.max_backup_age = timedelta(hours=24)

    def instance_with_volume(self, tags=None, last_activity_ago=timedelta(days=2), root=False, stopped_ago=timedelta(days=2)):
        t = {"env": "test"} if tags is None else tags
        vid = self.fake.add_volume(tags=t, data_manifest=MANIFEST, delete_on_termination=root)
        iid = self.fake.add_instance(tags=t, volume_ids=[vid], last_activity_ago=last_activity_ago, stopped_ago=stopped_ago)   # 삭제는 멈춘 서버만(D-099) — 실행 중이 필요하면 None
        return iid, vid

    def backup(self, vid, age=timedelta(hours=1), corrupted=False, verify=True, locked=True):
        owner = self.fake._resources.get(self.fake._resources[vid].attached_to)
        tags = stop_proof_tags(owner) if owner is not None else {}              # 멈춘 서버의 백업은 CPC가 뜬 것처럼 태그를 단다
        sid = self.fake.seed_snapshot(vid, age=age, corrupted=corrupted, tags=tags)
        if verify:
            self.verifier.request(vid)
            self.clock.advance(timedelta(minutes=21))   # 복원 검사 지연보다 길게
        if locked:
            self.fake.lock_snapshot(sid, 14)            # 정리 흐름은 승인을 묻기 전에 잠근다(D-149 ①)
        return sid

    def db_backup(self, db_id, age=timedelta(hours=1), verify=True):
        sid = self.fake.seed_db_snapshot(db_id, age=age)
        if verify:
            self.db_verifier.request(db_id)
            self.clock.advance(timedelta(minutes=21))   # 복원 검사 지연보다 길게
        return sid

    def approval(self, rid, action="delete", **over):
        res = self.fake._resources.get(rid)
        base = dict(target_started_at=res.last_started_at if getattr(res, "state", None) == "stopped" and res.kind == "instance" else None,
                    request_id=f"req-{rid}", resource_id=rid, action=action, approver="owner",
                    issued_at=self.clock.now(), expires_at=self.clock.now() + timedelta(hours=1),
                    policy_version=self.policy_version)
        base.update(over)
        return Approval(**base)

    def gate(self, approval, resource_id, action="delete"):
        return dict(verifier=self.verifier, db_verifier=self.db_verifier, approval=approval, resource_id=resource_id,
                    action=action, now=self.clock.now(), policy_version=self.policy_version, approvers=self.approvers,
                    max_backup_age=self.max_backup_age)


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def v01_world() -> World:
    return World(Policy.v01())


@pytest.fixture(autouse=True)
def _approved_team_account_file(tmp_path_factory, monkeypatch):
    """정리 세션은 저장소 밖 「승인된 팀 계정 번호」 파일과 정확히 같아야 열린다(#201, D-084). 시험은 모두 가짜 번호 123456789012를 쓰므로
    그 번호를 담은 임시 파일을 가리킨다 — 실제 홈 폴더의 파일은 읽지 않는다. 이 검사 자체는 tests/test_aws_session_team_account.py가 따로 겨눈다."""
    f = tmp_path_factory.mktemp("team-acct") / "approved_team_account_id"
    f.write_text("123456789012\n")
    monkeypatch.setenv("SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE", str(f))


def keep_extras(client, plan_id, guard, headers=None, choice="keep"):
    """engine 모드의 정리 흐름은 CPC가 만들지 않은 자원(추가 자원)을 소유자가 확인하기 전에는 백업을 만들지 않는다(#330) — 이 시험이 보려는 흐름으로 가기 전에 확인해 둔다."""
    body = client.get(f"/api/cleanup/{plan_id}/extra", headers=headers).json()
    for it in body["items"]:
        if it["status"] in ("unconfirmed", "changed"):
            r = client.post(f"/api/cleanup/{plan_id}/extra", json={"resourceId": it["resourceId"], "kind": it["kind"], "choice": choice, "digest": it["digest"], **guard},
                            headers=headers)
            assert r.status_code == 200, r.text
