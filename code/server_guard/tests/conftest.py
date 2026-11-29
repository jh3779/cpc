from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
import json

import pytest

from server_guard.backup import BackupVerifier
from server_guard.clock import SimClock
from server_guard.executor import IntentLog
from server_guard.fake_cloud import FakeCloud
from server_guard.gate import Approval, Ledger
from server_guard.model import ResourceSpec
from server_guard.provision import DESIGN_TEMPLATE_ID, ProvisionPlan, tag_specs
from server_guard.wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud

MANIFEST = {"rows": 1000, "checksum": "abc123"}


class World:
    """Fake → Policy → Fault 순으로 씌운 시험 세계. 시드는 self.fake로, 호출은 self.cloud로."""

    def __init__(self, policy: Policy | None = None) -> None:
        self.clock = SimClock()
        self.fake = FakeCloud(self.clock)
        self.cloud = FaultInjectingCloud(PolicyEnforcedCloud(self.fake, policy or Policy.sandbox()))
        self.verifier = BackupVerifier(self.cloud, self.clock.now)
        self.ledger = Ledger()
        self.intents = IntentLog()
        self.approvers = frozenset({"owner"})
        self.policy_version = "v1"
        self.max_backup_age = timedelta(hours=24)

    def instance_with_volume(self, tags=None, last_activity_ago=timedelta(days=2), root=False):
        t = {"env": "test"} if tags is None else tags
        vid = self.fake.add_volume(tags=t, data_manifest=MANIFEST, delete_on_termination=root)
        iid = self.fake.add_instance(tags=t, volume_ids=[vid], last_activity_ago=last_activity_ago)
        return iid, vid

    def backup(self, vid, age=timedelta(hours=1), corrupted=False, verify=True):
        sid = self.fake.seed_snapshot(vid, age=age, corrupted=corrupted)
        if verify:
            self.verifier.request(vid)
            self.clock.advance(timedelta(minutes=21))   # 복원 검사 지연보다 길게
        return sid

    def approval(self, rid, action="delete", **over):
        base = dict(request_id=f"req-{rid}", resource_id=rid, action=action, approver="owner",
                    issued_at=self.clock.now(), expires_at=self.clock.now() + timedelta(hours=1),
                    policy_version=self.policy_version)
        base.update(over)
        return Approval(**base)

    def gate(self, approval, resource_id, action="delete"):
        return dict(verifier=self.verifier, approval=approval, resource_id=resource_id, action=action,
                    now=self.clock.now(), policy_version=self.policy_version, approvers=self.approvers,
                    max_backup_age=self.max_backup_age)


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def v01_world() -> World:
    return World(Policy.v01())

class _CreationSafetySupport:
    """Inputs and observation helpers for the creation safety tests."""

    PROJECT = "case-app"
    RUN_ID = "case0001"
    OWNER = "synthetic-owner"
    PURPOSE = "creation-safety-case"

    def design(self):
        return {
            "project": self.PROJECT, "ttl_days": 3, "access": "none",
            "resources": [
                {"kind": "instance", "params": {"instance_type": "t3.micro",
                    "data_volume_gb": 8, "public_ip": False, "imds": "required"}},
                {"kind": "log_group", "params": {"retention_days": 14}},
            ],
        }


    def direct_plan(self, now):
        """Construct a designed_config plan WITHOUT calling the designer.
        Match the baseline conversion contract; the positive control checks equivalence.
        """
        pid = f"plan-{self.PROJECT}-{now:%Y%m%d%H%M}-{self.RUN_ID}"
        tags = {"env": "test", "owner": self.OWNER, "purpose": self.PURPOSE,
                "expires": (now.date() + timedelta(days=3)).isoformat(),
                "created-by": "agent", "provision-id": pid}
        specs = [
            ResourceSpec("instance", "", dict(tags), {"instance_type": "t3.micro",
                "data_volume_gb": 8, "public_ip": False, "imds": "required"}),
            ResourceSpec("log_group", f"/sg/{self.PROJECT}-{self.RUN_ID}/app", dict(tags),
                         {"retention_days": 14}),
        ]
        tag_specs(pid, specs)
        return ProvisionPlan(pid, DESIGN_TEMPLATE_ID, self.PROJECT, tags, specs, now)


    @staticmethod
    def inventory(world):
        return sorted([asdict(r) for r in world.fake.list_inventory()], key=lambda r: (r["kind"], r["id"]))


    @staticmethod
    def record(case, **observations):
        print("SG_OBSERVATION " + json.dumps({"case": case, **observations}, default=str,
                                              ensure_ascii=False, sort_keys=True))


@pytest.fixture
def creation_safety_support() -> _CreationSafetySupport:
    return _CreationSafetySupport()
