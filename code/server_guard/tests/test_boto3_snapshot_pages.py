"""AWS 스냅샷 목록은 **모든 페이지**를 읽는다 — #256 자동 리뷰(필수 보완): `DescribeSnapshots`를 한 번만 부르면 다음 페이지(NextToken)의
스냅샷을 조용히 놓쳐, 원본 볼륨이 사라진 스냅샷 묻기 규칙(`find_orphan_snapshots`)과 삭제 전 백업 재사용 확인(`executor` → `list_snapshots`)이
뒤쪽 페이지를 보지 못한다. 볼륨 목록(`_volumes`)은 이미 페이지를 끝까지 읽는다.

대역 EC2 클라이언트는 botocore 페이지 넘김과 같은 방식(NextToken)으로 응답한다 — 한 번만 부르면 첫 페이지만 받는다."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from moto import mock_aws

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.detectors import ORPHAN_SNAPSHOT, find_orphan_snapshots

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _snap(sid: str, vol: str, tags: dict[str, str] | None = None) -> dict[str, Any]:
    return {"SnapshotId": sid, "VolumeId": vol, "StartTime": T0, "State": "completed",
            "Tags": [{"Key": k, "Value": v} for k, v in (tags or {}).items()]}


class _PagedEc2:
    """스냅샷 두 페이지·볼륨 한 페이지. 호출 인자를 기록해 필터·소유자 제한이 모든 페이지에 붙는지 본다."""

    def __init__(self, snapshot_pages: list[list[dict[str, Any]]], volumes: list[dict[str, Any]]) -> None:
        self.snapshot_pages, self.volumes = snapshot_pages, volumes
        self.snapshot_calls: list[dict[str, Any]] = []

    def describe_snapshots(self, NextToken: str | None = None, **kw: Any) -> dict[str, Any]:
        self.snapshot_calls.append(dict(kw, NextToken=NextToken))
        i = int(NextToken or 0)
        page = [s for s in self.snapshot_pages[i]
                if not kw.get("Filters") or s["VolumeId"] in kw["Filters"][0]["Values"]]
        out: dict[str, Any] = {"Snapshots": page}
        if i + 1 < len(self.snapshot_pages):
            out["NextToken"] = str(i + 1)
        return out

    def describe_volumes(self, NextToken: str | None = None, **kw: Any) -> dict[str, Any]:
        return {"Volumes": self.volumes}

    def get_paginator(self, name: str) -> Any:
        call = getattr(self, name)

        class _Paginator:
            def paginate(self, **kw: Any):
                token = None
                while True:
                    page = call(NextToken=token, **kw) if token else call(**kw)
                    yield page
                    token = page.get("NextToken")
                    if not token:
                        return
        return _Paginator()


def _cloud(ec2: _PagedEc2) -> Boto3Cloud:
    with mock_aws():
        cloud = Boto3Cloud(region="ap-southeast-2")
    cloud.ec2 = ec2
    return cloud


LIVE_VOL = {"VolumeId": "vol-live", "Tags": [], "CreateTime": T0, "Size": 1, "State": "available",
            "AvailabilityZone": "ap-southeast-2a", "Attachments": []}


def test_orphan_snapshot_on_the_second_page_is_found():
    ec2 = _PagedEc2([[_snap("snap-p1", "vol-live")], [_snap("snap-p2-orphan", "vol-gone")]], [LIVE_VOL])
    found = find_orphan_snapshots(_cloud(ec2), T0)
    assert [(f.resource_id, f.reason) for f in found] == [("snap-p2-orphan", ORPHAN_SNAPSHOT)]
    assert len(ec2.snapshot_calls) == 2
    assert all(c["OwnerIds"] == ["self"] for c in ec2.snapshot_calls)       # 다음 페이지도 우리 계정 것만


def test_snapshot_listing_returns_every_page():
    ec2 = _PagedEc2([[_snap("snap-a", "vol-1")], [_snap("snap-b", "vol-2")], [_snap("snap-c", "vol-1")]], [])
    assert [s.id for s in _cloud(ec2).list_inventory(["snapshot"])] == ["snap-a", "snap-b", "snap-c"]


def test_backup_lookup_by_volume_sees_later_pages():
    """삭제 전 백업 재사용 확인(`executor`의 `existing()`)이 쓰는 볼륨별 조회도 뒤 페이지의 같은 요청 백업을 본다 — 못 보면 백업을 또 만든다."""
    ec2 = _PagedEc2([[_snap("snap-other", "vol-x")],
                     [_snap("snap-backup", "vol-1", {"cleanup-request-id": "req-1"})]], [])
    snaps = _cloud(ec2).list_snapshots("vol-1")
    assert [s.id for s in snaps] == ["snap-backup"]
    assert all(c["Filters"] == [{"Name": "volume-id", "Values": ["vol-1"]}] for c in ec2.snapshot_calls)   # 필터가 모든 페이지에 붙는다


def test_a_failed_snapshot_is_not_read_as_still_in_progress():
    states = ["completed", "pending", "error", "recovering"]
    ec2 = _PagedEc2([[_snap(f"snap-{s}", "vol-live") | {"State": s} for s in states]], [LIVE_VOL])
    assert [s.state for s in _cloud(ec2).list_snapshots("vol-live")] == ["completed", "pending", "error", "pending"]
