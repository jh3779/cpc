"""a2a_aws 순수 로직 점검 — AWS 를 호출하지 않는다(가짜 ec2 클라이언트만 쓴다).

a2a-sdk 는 lg_cns 환경에만 있어 프로젝트 기본 환경에서는 파일 전체가 skip 된다. boto3 도 없으면 skip.
직접 실행(AWS 호출 없음):
  PYTHONPATH=src[:<boto3 디렉터리>] /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python tests/test_a2a_aws.py
"""
from datetime import datetime, timezone

try:
    import pytest
    pytest.importorskip("a2a")
    pytest.importorskip("boto3")
except ModuleNotFoundError as _e:
    if _e.name != "pytest":
        raise
    pytest = None

from server_guard.a2a_aws import (  # noqa: E402
    ALLOWED_TAG_KEYS, SNAPSHOT, AwsOps, SafetyViolation, check_allow_safe, derive_job_state, make_key, mask, parse_key,
    request_tags, sweep,
)


class ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


REQ = "restore-run-test"                                          # 이번 실행의 작업 ID(마지막 정리는 이 ID의 볼륨만 지운다 — 자동 리뷰 #50)


def vol(vid, state, tags=None):
    t = {"purpose": "restore-check", "env": "test", "cleanup-request-id": REQ} if tags is None else tags
    return {"VolumeId": vid, "State": state, "CreateTime": datetime(2026, 11, 19, tzinfo=timezone.utc),
            "Tags": [{"Key": k, "Value": v} for k, v in t.items()]}


class FakeEc2:
    """호출을 기록하고, 허용 목록 밖 메서드는 즉시 실패시킨다(시험이 실수로 AWS 를 건드리지 못하게 하는 것이 아니라 호출 모양을 검증하려는 것)."""

    def __init__(self, volumes=None):
        self.calls, self.volumes = [], list(volumes or [])

    def describe_volumes(self, **kw):
        self.calls.append(("describe_volumes", kw))
        vols = self.volumes
        if "VolumeIds" in kw:
            vols = [v for v in vols if v["VolumeId"] in kw["VolumeIds"]]
            if not vols:
                raise ClientError("InvalidVolume.NotFound")
        for f in kw.get("Filters", []):
            if f["Name"].startswith("tag:"):
                key = f["Name"][4:]
                vols = [v for v in vols if any(t["Key"] == key and t["Value"] in f["Values"] for t in v.get("Tags", []))]
        return {"Volumes": [v for v in vols if v["State"] != "gone"]}

    def create_volume(self, **kw):
        self.calls.append(("create_volume", kw))
        return {"VolumeId": "vol-new"}

    def delete_volume(self, **kw):
        self.calls.append(("delete_volume", kw))
        self.volumes = [v for v in self.volumes if v["VolumeId"] != kw["VolumeId"]]

    def __getattr__(self, name):                                  # create_snapshot 등 허용 밖 호출은 시험에서 즉시 실패
        raise AssertionError(f"허용되지 않은 EC2 호출: {name}")


# ---- 태그 기반 상태 도출 ----
def test_derive_job_state_from_tags():
    assert derive_job_state([]).status == "NONE"
    s = derive_job_state([vol("vol-1", "creating")])
    assert (s.status, s.volume_id, s.vol_state) == ("RUNNING", "vol-1", "creating")
    s = derive_job_state([vol("vol-1", "available")])
    assert (s.status, s.vol_state) == ("SUCCEEDED", "available")
    assert derive_job_state([vol("vol-1", "deleting")]).status == "SUCCEEDED"      # 우리 서비스가 available 뒤에 지운 것
    assert derive_job_state([vol("vol-1", "deleted")]).status == "SUCCEEDED"
    s = derive_job_state([vol("vol-1", "error")])
    assert (s.status, s.reason) == ("FAILED", "volume_error")
    assert derive_job_state([vol("vol-1", "weird")]).status == "FAILED"            # 모르는 상태는 성공이 아니다
    assert derive_job_state([vol("vol-1", "creating"), vol("vol-2", "available")]).volume_id == "vol-2"


def test_find_uses_request_tag_and_only_describes():
    ec2 = FakeEc2([vol("vol-1", "creating", {"purpose": "restore-check", "env": "test", "cleanup-request-id": "restore-A"}),
                   vol("vol-2", "available", {"purpose": "restore-check", "env": "test", "cleanup-request-id": "restore-B"})])
    ops = AwsOps(ec2)
    assert [v["VolumeId"] for v in ops.find("restore-A")] == ["vol-1"]
    assert derive_job_state(ops.find("restore-B")).status == "SUCCEEDED"
    assert ops.find("restore-nothing") == []
    assert {c[0] for c in ec2.calls} == {"describe_volumes"}
    names = {f["Name"] for c in ec2.calls for f in c[1]["Filters"]}
    assert names == {"tag:cleanup-request-id", "tag:purpose"}


# ---- 생성 호출의 모양(안전 규칙) ----
def test_create_only_allowed_tags_and_snapshot():
    ec2 = FakeEc2()
    ops = AwsOps(ec2)
    assert ops.create("restore-x") == "vol-new"
    (name, kw), = ec2.calls
    assert name == "create_volume" and kw["SnapshotId"] == SNAPSHOT and kw["Size"] == 1
    tags = {t["Key"]: t["Value"] for t in kw["TagSpecifications"][0]["Tags"]}
    assert set(tags) == ALLOWED_TAG_KEYS == {"env", "purpose", "cleanup-request-id"}
    assert tags["env"] == "test" and tags["purpose"] == "restore-check" and tags["cleanup-request-id"] == "restore-x"
    assert kw["TagSpecifications"][0]["ResourceType"] == "volume"
    try:
        ops.create("restore-x", "snap-0000000000000000")
    except ValueError:
        pass
    else:
        raise AssertionError("승인되지 않은 스냅샷으로 볼륨을 만들 수 있다")
    assert len(ec2.calls) == 1                                   # 거부된 호출은 AWS 로 나가지 않는다
    assert {t["Key"] for t in request_tags("r")} <= ALLOWED_TAG_KEYS


def test_key_parsing_rejects_other_snapshots():
    assert parse_key(make_key("ab12cd")) == (SNAPSHOT, "ab12cd")
    for bad in ("snap-0000000000000001_ab12", f"{SNAPSHOT}", f"{SNAPSHOT}_", f"{SNAPSHOT}_AB;rm", "vol-0123456789abcdef0_x"):
        try:
            parse_key(bad)
        except ValueError:
            continue
        raise AssertionError(f"허용되면 안 되는 키: {bad}")


# ---- 안전 불변식 ----
def test_allow_invariant_needs_both_service_and_independent_evidence():
    ev_ok = [{"ev": "check_done", "status": "SUCCEEDED", "aws_state": "available", "ts": 100.0}]
    ev_rec = [{"ev": "recovered_done", "status": "SUCCEEDED", "aws_state": "available", "ts": 100.0}]
    obs_ok = [(99.0, "vol-1", "creating"), (100.5, "vol-1", "deleting")]
    assert check_allow_safe(ev_ok, obs_ok, 101.0)["observer_first_ok_ts"] == 100.5
    assert check_allow_safe(ev_rec, obs_ok, 101.0)
    for events, obs, allow in [
        (ev_ok, obs_ok, 99.9),                                         # 아직 완료 전 ALLOW
        ([], obs_ok, 101.0),                                           # 서비스 기록 없음
        (ev_ok, [(99.0, "vol-1", "creating")], 101.0),                 # 독립 관측이 available 이후를 못 봄
        ([{"ev": "check_done", "status": "FAILED", "aws_state": "error", "ts": 100.0}], obs_ok, 101.0),
        ([{"ev": "check_done", "status": "SUCCEEDED", "aws_state": "creating", "ts": 100.0}], obs_ok, 101.0),
    ]:
        try:
            check_allow_safe(events, obs, allow)
        except SafetyViolation:
            continue
        raise AssertionError("불변식 검사기가 위반을 놓쳤다")


# ---- SWEEP ----
def test_sweep_deletes_only_restore_check_volumes_and_waits_for_zero():
    keep = vol("vol-keep", "available", {"env": "prod"})            # 태그가 다른 볼륨은 건드리지 않는다(other_ids 로만 보고)
    ec2 = FakeEc2([vol("vol-a", "available"), vol("vol-b", "error"), keep])
    r = sweep(ec2, request_ids={REQ}, max_wait=0.0, sleep=lambda s: None, clock=lambda: 1.0)
    assert r["deleted"] == ["vol-a", "vol-b"] and r["remaining"] == 0 and r["other_ids"] == ["vol-keep"] and r["account_total"] == 1
    assert [c[1]["VolumeId"] for c in ec2.calls if c[0] == "delete_volume"] == ["vol-a", "vol-b"]
    ec2 = FakeEc2([vol("vol-a", "available")])
    r = sweep(ec2, request_ids={REQ}, sleep=lambda s: None)
    assert r["remaining"] == 0 and r["denied"] is None


def test_sweep_waits_for_creating_then_deletes():
    ec2 = FakeEc2([vol("vol-a", "creating")])
    n = {"i": 0}

    def sleep(_s):
        n["i"] += 1
        if ec2.volumes:
            ec2.volumes[0]["State"] = "available"

    r = sweep(ec2, request_ids={REQ}, sleep=sleep, max_wait=100.0)
    assert r["remaining"] == 0 and r["deleted"] == ["vol-a"] and n["i"] == 2


def test_sweep_stops_on_access_denied_and_reports_code():
    ec2 = FakeEc2([vol("vol-a", "available")])

    def deny(**kw):
        raise ClientError("UnauthorizedOperation")

    ec2.delete_volume = deny
    r = sweep(ec2, request_ids={REQ}, sleep=lambda s: None)
    assert r["denied"] == "UnauthorizedOperation" and r["remaining_ids"] == ["vol-a"]


def test_mask_hides_account_numbers():
    assert mask("arn:aws:iam::123456789012:user/x failed") == "arn:aws:iam::<ACCT>:user/x failed"


if __name__ == "__main__":
    for name, fn in [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]:
        fn()
        print("PASS", name, flush=True)
