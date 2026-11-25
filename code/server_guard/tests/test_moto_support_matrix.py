"""B6 — CloudPort 메서드 12개가 moto 위의 Boto3Cloud에서 각각 동작하는지 점검한다. 지원 안 되는 곳이 L1로 알 수 없는 범위다."""
import pytest
from moto import mock_aws

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.model import ResourceSpec
from server_guard.port import METHODS, NotSupported
from test_contract_l0_vs_l1 import MotoBackend


def test_moto_support_matrix(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        b = MotoBackend(); c: Boto3Cloud = b.cloud
        i, v = b.instance({"env": "test"}), b.volume({"env": "test"})
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        sid = c.create_snapshot(v, {"env": "test"})
        task = c.start_restore_check(sid)
        calls = {
            "list_inventory": lambda: c.list_inventory(["instance", "volume"]),
            "get": lambda: c.get(i),
            "lookup_events": lambda: c.lookup_events(now - timedelta(days=1)),
            "stop": lambda: c.stop(i), "start": lambda: c.start(i),
            "set_tag": lambda: c.set_tag(i, "cleanup-status", "pending"),
            "create_snapshot": lambda: c.create_snapshot(v, {"env": "test"}),
            "list_snapshots": lambda: c.list_snapshots(v),
            "start_restore_check": lambda: c.start_restore_check(sid),
            "restore_check_status": lambda: c.restore_check_status(task),
            "delete": lambda: c.delete(v) if False else c.delete(sid),
            "create": lambda: c.create(ResourceSpec("log_group", "/sg/matrix/app", {"env": "test"})),
        }
        assert set(calls) == set(METHODS)
        status = {}
        for name, fn in calls.items():
            try:
                fn(); status[name] = "supported"
            except NotSupported:
                status[name] = "NotSupported"
        assert status.pop("lookup_events") == "NotSupported"      # CloudTrail 이력은 L2에서만
        assert set(status.values()) == {"supported"}, status
