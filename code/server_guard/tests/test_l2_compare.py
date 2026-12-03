"""도구 비교 시험 하네스(`l2_compare.py`) 시험 — **실제 AWS를 호출하지 않는다**(가짜 클라이언트·가짜 시계·moto만 쓴다).

확인하는 것: ① 드라이런은 세션을 만들지 않는다 ② 단계가 선언하지 않은 AWS 호출은 나가기 전에 막힌다 ③ 우리 쪽 구현(`Boto3Cloud`)이 부르는 API가 계획에 모두 선언돼 있다
④ 단계 논리(지표 계산·건너뜀·시간 상한) ⑤ 실패해도 만든 것을 반대 순서로 정리하고 못 지운 것을 남은 자원으로 보고한다 ⑥ 보고서에 비밀이 없다.
한계: 실제 AWS의 응답 모양·지연은 모른다(⬜) — 첫 실제 실행이 이 시험이 대신하지 못하는 부분이다.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard import l2_compare as lc
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.detectors import find_leftovers
from server_guard.model import LogGroup, Volume


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def clock(self) -> lc.Clock:
        return lc.Clock(monotonic=lambda: self.t, sleep=self._sleep)

    def _sleep(self, s: float) -> None:
        self.t += s


def err(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


def rejected(code: str) -> ClientError:
    """AWS가 **분명히 거절한** 응답(4xx) — 자원이 만들어지지 않았다."""
    return ClientError({"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "Op")


def make_ctx(fc: FakeClock, clients: dict, **kw) -> lc.Ctx:
    logs: list[str] = []
    ctx = lc.Ctx(clients=lambda n: clients[n], region="ap-southeast-2", run_id="ab12cd34", clock=fc.clock(), log=logs.append, account="123456789012", **kw)
    ctx.logs = logs                                                          # type: ignore[attr-defined]
    return ctx


# ------------------------------------------------------------------ ① 드라이런·② 호출 차단
def test_a_dry_run_prints_the_plan_and_never_opens_a_session(capsys):
    def boom(**_kw):
        raise AssertionError("드라이런이 세션을 만들었다")
    assert lc.main([], session_factory=boom) == 0
    out = capsys.readouterr().out
    assert "드라이런" in out and all(f"## {s}" in out for s in lc.STEPS) and "AWS 호출 없음" in out


def test_an_unknown_step_is_refused_before_anything_else(capsys):
    assert lc.main(["--steps", "nuke_everything"]) == 2


def test_steps_always_run_in_the_safe_order_whatever_order_they_are_given(capsys):
    lc.main(["--steps", "alarm_stop,explorer"])
    out = capsys.readouterr().out
    assert out.index("## explorer") < out.index("## alarm_stop")


@mock_aws
def test_the_guard_blocks_calls_a_step_did_not_declare_and_lets_declared_ones_through(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    sess = boto3.Session(region_name="ap-southeast-2")
    guard = lc.ActionGuard()
    guard.attach(sess)
    ec2 = sess.client("ec2")
    guard.set_step("alarm_stop")
    ec2.describe_instances()                                                 # 선언됨
    with pytest.raises(lc.UndeclaredApiCall, match="ec2:DescribeVolumes"):
        ec2.describe_volumes()                                               # 알람 단계는 볼륨 조회를 선언하지 않았다
    sess.client("sts").get_caller_identity()                                 # 권한이 필요 없는 계정 확인은 항상 허용
    guard.set_step(None)
    with pytest.raises(lc.UndeclaredApiCall):
        ec2.describe_instances()                                             # 단계 밖에서는 아무것도 못 한다
    assert guard.calls["ec2:DescribeInstances"] == 1


@mock_aws
def test_the_guard_stops_the_call_before_it_reaches_aws(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    sess = boto3.Session(region_name="ap-southeast-2")
    guard = lc.ActionGuard()
    guard.attach(sess)
    guard.set_step("explorer")
    ec2 = sess.client("ec2")
    ec2.create_volume(AvailabilityZone="ap-southeast-2a", Size=1)
    with pytest.raises(lc.UndeclaredApiCall):
        ec2.terminate_instances(InstanceIds=["i-0123456789abcdef0"])        # 탐색 단계는 종료를 선언하지 않았다
    assert "ec2:TerminateInstances" not in guard.calls                        # 훅이 막아 호출이 집계에도 안 들어갔다


# ------------------------------------------------------------------ ③ 우리 쪽 구현이 부르는 API가 계획에 선언돼 있다
@mock_aws
def test_our_side_calls_of_each_step_are_all_declared_in_its_plan(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    sess = boto3.Session(region_name="ap-southeast-2")
    guard = lc.ActionGuard()
    guard.attach(sess)
    ec2, logs = sess.client("ec2"), sess.client("logs")
    guard.set_step("explorer")
    vid = ec2.create_volume(AvailabilityZone="ap-southeast-2a", Size=1)["VolumeId"]
    sid = ec2.create_snapshot(VolumeId=vid)["SnapshotId"]
    logs.create_log_group(logGroupName="/sgcmp-x/y")
    cloud = Boto3Cloud(region="ap-southeast-2", session=sess)
    inv = cloud.list_inventory(["volume", "snapshot", "log_group"])             # explorer의 「우리 수집」
    assert {r.id for r in inv} >= {vid, sid, "/sgcmp-x/y"}

    guard.set_step("cfn_delete")
    class Restricted:
        def list_inventory(self, kinds=None):
            return cloud.list_inventory([k for k in (kinds or ["log_group", "volume"]) if k != "role"])
    find_leftovers(Restricted(), datetime.now(timezone.utc), set())            # cfn_delete의 「우리 잔존물 탐지」

    guard.set_step("backup_restore")
    cloud.start_restore_check(sid)                                             # backup_restore의 「우리 복원 검사」(스냅샷 생성은 단계의 선언 호출)
    guard.set_step("alarm_stop")
    inst = sess.client("ec2").run_instances(ImageId="ami-12c6146b", MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    cloud.stop(inst)                                                           # alarm_stop의 「우리 중지」


# ------------------------------------------------------------------ ④ 단계 논리(가짜 클라이언트·가짜 시계)
class FakeEc2:
    def __init__(self, fc: FakeClock, *, vol_ready=10.0, snap_ready=60.0):
        self.fc, self.vol_ready, self.snap_ready = fc, vol_ready, snap_ready
        self.vols: dict[str, float] = {}
        self.meta: dict[str, dict] = {}
        self.snaps: dict[str, tuple[float, str]] = {}
        self.deleted: list[str] = []
        self.n = 0
        self.inst: dict[str, tuple[float, str]] = {}                           # id → (바뀐 시각, 상태)
        self.stop_at: dict[str, float] = {}

    def _id(self, p):
        self.n += 1
        return f"{p}-{self.n:04d}"

    def create_volume(self, **kw):
        v = self._id("vol")
        self.vols[v] = self.fc.t
        self.meta[v] = kw
        return {"VolumeId": v}

    def _matches(self, v, f):
        kw = self.meta.get(v, {})
        if f["Name"] == "snapshot-id":
            return kw.get("SnapshotId") in f["Values"]
        key = f["Name"].split(":", 1)[1]
        return any(t["Key"] == key and t["Value"] in f["Values"] for spec in kw.get("TagSpecifications", []) for t in spec["Tags"])

    def describe_volumes(self, VolumeIds=None, Filters=None, **_kw):
        if Filters:
            VolumeIds = [v for v in self.vols if all(self._matches(v, f) for f in Filters)]
            if not VolumeIds:
                return {"Volumes": []}
        vols = []
        for v in VolumeIds or list(self.vols):
            if v not in self.vols:
                raise err("InvalidVolume.NotFound")
            vols.append({"VolumeId": v, "State": "available" if self.fc.t - self.vols[v] >= self.vol_ready else "creating", "Size": 1})
        return {"Volumes": vols}

    def delete_volume(self, VolumeId):
        if VolumeId not in self.vols:
            raise err("InvalidVolume.NotFound")
        del self.vols[VolumeId]
        self.deleted.append(VolumeId)

    def create_snapshot(self, VolumeId, **_kw):
        s = self._id("snap")
        self.snaps[s] = (self.fc.t, VolumeId)
        return {"SnapshotId": s}

    def describe_snapshots(self, SnapshotIds=None, Filters=None, **_kw):
        out = []
        for s, (born, vol) in self.snaps.items():
            if SnapshotIds and s not in SnapshotIds:
                continue
            if Filters and not any(vol in f["Values"] for f in Filters if f["Name"] == "volume-id"):
                continue
            out.append({"SnapshotId": s, "VolumeId": vol, "VolumeSize": 1, "State": "completed" if self.fc.t - born >= self.snap_ready else "pending"})
        return {"Snapshots": out}

    def delete_snapshot(self, SnapshotId):
        if SnapshotId not in self.snaps:
            raise err("InvalidSnapshot.NotFound")
        del self.snaps[SnapshotId]
        self.deleted.append(SnapshotId)

    def create_tags(self, **_kw):
        return {}

    def run_instances(self, **kw):
        i = self._id("i")
        self.inst[i] = (self.fc.t, "pending")
        return {"Instances": [{"InstanceId": i}]}

    def describe_instances(self, InstanceIds):
        i = InstanceIds[0]
        born, st = self.inst[i]
        if st == "pending" and self.fc.t - born >= 20:
            st = "running"
        if i in self.stop_at and self.fc.t >= self.stop_at[i] and st == "running":
            st = "stopped"
        if st == "terminating" and self.fc.t - born >= 5:
            st = "terminated"
        self.inst[i] = (born if st != "running" else born, st)
        return {"Reservations": [{"Instances": [{"State": {"Name": st}}]}]}

    def start_instances(self, InstanceIds):
        i = InstanceIds[0]
        self.inst[i] = (self.fc.t - 100, "pending")
        self.stop_at.pop(i, None)

    def stop_instances(self, InstanceIds):
        self.stop_at[InstanceIds[0]] = self.fc.t + 12

    def terminate_instances(self, InstanceIds):
        self.inst[InstanceIds[0]] = (self.fc.t, "terminating")


class FakeLogs:
    def __init__(self):
        self.groups: set[str] = set()

    def create_log_group(self, logGroupName):
        self.groups.add(logGroupName)

    def delete_log_group(self, logGroupName):
        if logGroupName not in self.groups:
            raise err("ResourceNotFoundException")
        self.groups.discard(logGroupName)

    def describe_log_groups(self, logGroupNamePrefix=""):
        return {"logGroups": [{"logGroupName": g} for g in sorted(self.groups) if g.startswith(logGroupNamePrefix)]}


class FakeRex:
    def __init__(self, fc: FakeClock, ec2: FakeEc2, logs: FakeLogs, *, indexes=None, lag=None):
        self.fc, self.ec2, self.logs = fc, ec2, logs
        self.indexes = indexes or []
        self.lag = lag or {"ec2:volume": 40.0, "ec2:snapshot": 90.0}          # logs:log-group은 일부러 안 보이게(누락 사례)
        self.index_born: float | None = -1000.0 if self.indexes else None       # 이미 있는 인덱스는 처음부터 ACTIVE
        self.index_arn = "arn:aws:resource-explorer-2:ap-southeast-2:123456789012:index/x"
        self.deleted: list[str] = []

    def list_indexes(self):
        return {"Indexes": self.indexes}

    def create_index(self):
        self.index_born = self.fc.t
        self.index_arn = "arn:aws:resource-explorer-2:ap-southeast-2:123456789012:index/x"
        return {"Arn": self.index_arn}

    def get_index(self):
        return {"Arn": self.index_arn, "State": "ACTIVE" if self.fc.t - (self.index_born or 0) >= 30 else "CREATING"}

    def create_view(self, **kw):
        return {"View": {"ViewArn": "arn:aws:resource-explorer-2:ap-southeast-2:123456789012:view/v/1"}}

    def delete_view(self, ViewArn):
        self.deleted.append("view")

    def delete_index(self, Arn):
        self.deleted.append("index")
        self.deleted_index_arn = Arn

    def search(self, QueryString, ViewArn, MaxResults, NextToken=None):
        rtype = QueryString.split(":", 1)[1]
        res = []
        if rtype == "ec2:volume":
            res = [{"Arn": f"arn:aws:ec2:ap-southeast-2:123456789012:volume/{v}"} for v, born in self.ec2.vols.items() if self.fc.t - born >= self.lag["ec2:volume"]]
        if rtype == "ec2:snapshot":
            res = [{"Arn": f"arn:aws:ec2:ap-southeast-2:123456789012:snapshot/{s}"} for s, (born, _) in self.ec2.snaps.items() if self.fc.t - born >= self.lag["ec2:snapshot"]]
        return {"Resources": res}


class FakeCloud:
    """우리 쪽 구현 대역: 목록·복원 검사·중지."""
    def __init__(self, ec2: FakeEc2, logs: FakeLogs, fc: FakeClock):
        self.ec2, self.logs, self.fc = ec2, logs, fc

    def list_inventory(self, kinds=None):
        inv = [SimpleNamespace(id=v) for v in self.ec2.vols] + [SimpleNamespace(id=s) for s in self.ec2.snaps] + [SimpleNamespace(id=g) for g in self.logs.groups]
        self.fc.t += 0.5
        return inv

    def start_restore_check(self, snapshot_id):
        self.fc.t += 3.0
        return "task-1"

    def restore_check_status(self, task_id):
        return SimpleNamespace(status="SUCCEEDED", level="shallow", reason="")

    def stop(self, iid):
        self.ec2.stop_instances([iid])


def test_the_explorer_step_measures_visibility_delay_and_flags_what_never_shows_up():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    rex = FakeRex(fc, ec2, logs)
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex}, cloud_factory=lambda: FakeCloud(ec2, logs, fc))
    r = lc.step_explorer(ctx)
    assert r.ok and r.metrics["index_ready_s"] >= 30
    seen = r.metrics["explorer_visible_s"]
    assert seen["ec2:volume"] is not None and seen["ec2:snapshot"] is not None and seen["logs:log-group"] is None
    assert r.metrics["explorer_missing"] == ["logs:log-group"]
    assert all(r.metrics["ours_found"].values()) and r.metrics["ours_list_s"] < 5
    assert all(v is not None and v < 5 for v in r.metrics["ours_visible_s"].values())   # 우리 수집은 만든 직후 첫 조회에서 본다(재는 값)


def test_the_explorer_delay_is_measured_from_each_resources_own_creation_not_after_all_were_made():
    """실제 AWS 셋째 실행(a1dadd77)의 값은 **측정이 틀렸다**: 볼륨 → 스냅샷(완료까지 대기) → 로그 그룹을 다 만든 뒤에야 조회를 시작해, 볼륨의 45.3초는 지연이 아니라
    첫 조회까지의 시간이었고 우리 수집은 맨 끝에 한 번만 불렀다. 지연이 짧은 자원은 짧게 재야 한다."""
    fc = FakeClock()
    ec2, logs = FakeEc2(fc, vol_ready=40.0, snap_ready=300.0), FakeLogs()      # 스냅샷은 완료까지 오래 걸린다
    rex = FakeRex(fc, ec2, logs, indexes=[{"Region": "ap-southeast-2", "Arn": "arn:x"}], lag={"ec2:volume": 10.0, "ec2:snapshot": 20.0})
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex}, cloud_factory=lambda: FakeCloud(ec2, logs, fc))
    m = lc.step_explorer(ctx).metrics
    assert 10 <= m["explorer_visible_s"]["ec2:volume"] <= 20                    # 40초(볼륨 available)나 스냅샷 완료를 기다린 시간이 섞이지 않는다
    assert 20 <= m["explorer_visible_s"]["ec2:snapshot"] <= 30                  # 만들기 호출부터 잰다(완료 300초를 기다리지 않는다)
    assert m["ours_visible_s"]["ec2:volume"] < 5 and m["ours_visible_s"]["ec2:snapshot"] < 5
    assert "ec2:snapshot" not in m["explorer_first_check"] and "ec2:volume" not in m["explorer_first_check"]


def test_a_resource_found_on_the_very_first_check_is_marked_as_only_an_upper_bound():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    rex = FakeRex(fc, ec2, logs, indexes=[{"Region": "ap-southeast-2", "Arn": "arn:x"}], lag={"ec2:volume": 0.0, "ec2:snapshot": 60.0})
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex})
    m = lc.step_explorer(ctx).metrics
    assert m["explorer_first_check"] == ["ec2:volume"]


def test_our_side_of_the_backup_step_uses_its_own_fresh_volume():
    """AWS Backup이 먼저 스냅샷을 뜬 볼륨에서 우리 스냅샷을 뜨면 EBS 증분 스냅샷이라 우리 쪽이 유리하다 — 각자 새 볼륨에서 잰다."""
    fc = FakeClock()
    ec2 = FakeEc2(fc, snap_ready=30)
    bk = FakeBackup(fc, ec2)
    backed, snapped = [], []
    start, snap = bk.start_backup_job, ec2.create_snapshot
    bk.start_backup_job = lambda **kw: (backed.append(kw["ResourceArn"].rsplit("/", 1)[-1]), start(**kw))[1]
    ec2.create_snapshot = lambda **kw: (snapped.append(kw["VolumeId"]), snap(**kw))[1]
    ctx = make_ctx(fc, {"ec2": ec2, "backup": bk}, backup_role_arn="arn:aws:iam::123456789012:role/sg-compare-backup", cloud_factory=lambda: FakeCloud(ec2, FakeLogs(), fc))
    assert lc.step_backup_restore(ctx).ok
    assert len(backed) == 1 and len(snapped) == 1 and backed[0] != snapped[0]
    assert ctx.run_cleanup() == [] and ec2.vols == {} and ec2.snaps == {}


def test_the_explorer_step_uses_an_index_that_was_already_there_without_creating_or_deleting_it():
    """실제 AWS 첫 실행(2026-12-03(목))에서 이 계정에는 인덱스가 이미 있었다 — 그 인덱스는 만들지도 지우지도 않고, 이번 실행의 보기·자원만 만들고 지운다."""
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    rex = FakeRex(fc, ec2, logs, indexes=[{"Region": "ap-southeast-2", "Arn": "arn:x"}])
    created = []
    orig = rex.create_index
    rex.create_index = lambda: (created.append(1), orig())[1]
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex}, cloud_factory=lambda: FakeCloud(ec2, logs, fc))
    r = lc.step_explorer(ctx)
    assert r.ok and not r.skipped and created == []                         # 인덱스를 새로 만들지 않았다
    assert r.metrics["index_existing"] is True and "index_ready_s" not in r.metrics
    assert ctx.run_cleanup() == []
    assert rex.deleted == ["view"]                                           # 지운 것은 이번 실행의 보기뿐(인덱스는 그대로)
    assert ec2.vols == {} and ec2.snaps == {} and logs.groups == set()


def test_the_alarm_step_measures_alarm_latency_and_our_stop_latency_separately():
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    state = {"alarm_at": None}

    class Cw:
        def put_metric_alarm(self, **kw):
            assert kw["AlarmActions"] == ["arn:aws:automate:ap-southeast-2:ec2:stop"]
            assert kw["Dimensions"][0]["Value"].startswith("i-")
            state["alarm_at"] = fc.t + 330
            state["iid"] = kw["Dimensions"][0]["Value"]

        def describe_alarms(self, AlarmNames):
            fired = fc.t >= state["alarm_at"]
            if fired:
                ec2.stop_at.setdefault(state["iid"], fc.t + 45)                 # 알람이 울린 뒤 45초 만에 중지
            return {"MetricAlarms": [{"StateValue": "ALARM" if fired else "OK"}]}

        def delete_alarms(self, AlarmNames):
            state["deleted"] = True

    ssm = SimpleNamespace(get_parameter=lambda Name: {"Parameter": {"Value": "ami-1234"}})
    ctx = make_ctx(fc, {"ec2": ec2, "cloudwatch": Cw(), "ssm": ssm}, cloud_factory=lambda: FakeCloud(ec2, FakeLogs(), fc))
    r = lc.step_alarm_stop(ctx)
    m = r.metrics
    assert r.ok and 330 <= m["alarm_fire_s"] < 360 and 40 <= m["alarm_to_stopped_s"] <= 75
    assert m["alarm_total_s"] == pytest.approx(m["alarm_fire_s"] + m["alarm_to_stopped_s"], abs=1.0)
    assert m["ours_stop_s"] > 0 and state["deleted"]
    assert ctx.run_cleanup() == [] and ec2.inst[state["iid"]][1] in ("terminating", "terminated")


class FakeCf:
    def __init__(self, fc: FakeClock, ec2: FakeEc2, logs: FakeLogs, *, fail_create=False, fail_delete=False):
        self.fc, self.ec2, self.logs, self.fail_create, self.fail_delete = fc, ec2, logs, fail_create, fail_delete
        self.stack: dict | None = None

    def create_stack(self, StackName, TemplateBody, Tags):
        tpl = json.loads(TemplateBody)
        assert tpl["Resources"]["VolRetain"]["DeletionPolicy"] == "Retain" and tpl["Resources"]["VolSnapshot"]["DeletionPolicy"] == "Snapshot"
        assert "DeletionPolicy" not in tpl["Resources"]["VolDelete"]
        assert {t["Key"] for t in Tags} == {"purpose", "compare-run-id"}
        phys = {k: self.ec2.create_volume()["VolumeId"] for k in ("VolRetain", "VolSnapshot", "VolDelete")}
        phys["LogRetain"] = tpl["Resources"]["LogRetain"]["Properties"]["LogGroupName"]
        self.logs.create_log_group(phys["LogRetain"])
        self.stack = {"born": self.fc.t, "phys": phys, "deleting": None}
        self.stack_phys = phys

    def describe_stacks(self, StackName):
        if self.stack is None:
            raise err("ValidationError")
        if self.stack["deleting"] is not None:
            if self.fail_delete and self.fc.t - self.stack["deleting"] >= 20:
                return {"Stacks": [{"StackStatus": "DELETE_FAILED"}]}                  # 자원 하나가 못 지워져 멈춘다(재시도 전까지 그대로)
            if self.fc.t - self.stack["deleting"] >= 60:
                phys = self.stack["phys"]
                self.ec2.vols.pop(phys["VolDelete"], None)                        # Delete 정책만 지워진다(이미 없어도 실패하지 않는다)
                self.ec2.vols.pop(phys["VolSnapshot"], None)                      # Snapshot 정책의 볼륨은 지운다(스냅샷은 삭제를 시작할 때 뜬다)
                self.stack = None
                raise err("ValidationError")
            return {"Stacks": [{"StackStatus": "DELETE_IN_PROGRESS"}]}
        status = "CREATE_FAILED" if self.fail_create else ("CREATE_COMPLETE" if self.fc.t - self.stack["born"] >= 40 else "CREATE_IN_PROGRESS")
        return {"Stacks": [{"StackStatus": status}]}

    def describe_stack_events(self, StackName):
        """실제 CloudFormation처럼 최신 이벤트가 먼저 온다: 스택 단위 요약 문장이 맨 앞, 자원 단위 실제 사유가 그 뒤에 있다(실행 55274000에서 확인)."""
        reason = "Resource handler returned message: You are not authorized to perform this operation. User: arn:aws:sts::123456789012:assumed-role/sg-compare-test/x (ec2:CreateSnapshot)"
        return {"StackEvents": [
            {"LogicalResourceId": StackName, "ResourceType": "AWS::CloudFormation::Stack", "ResourceStatus": "DELETE_FAILED",
             "ResourceStatusReason": "The following resource(s) failed to delete: [VolSnapshot]. "},
            {"LogicalResourceId": "VolSnapshot", "ResourceType": "AWS::EC2::Volume", "ResourceStatus": "DELETE_FAILED", "ResourceStatusReason": reason},
            {"LogicalResourceId": "VolDelete", "ResourceType": "AWS::EC2::Volume", "ResourceStatus": "DELETE_COMPLETE"}]}

    def describe_stack_resources(self, StackName):
        if self.stack is None:
            raise err("ValidationError")
        return {"StackResources": [{"LogicalResourceId": k, "PhysicalResourceId": v} for k, v in self.stack["phys"].items()]}

    def delete_stack(self, StackName):
        if self.stack:
            vid = self.stack["phys"]["VolSnapshot"]
            if self.stack["deleting"] is None and vid in self.ec2.vols and not self.fail_delete:
                self.ec2.create_snapshot(vid)                                  # 실제 CloudFormation처럼 삭제를 시작하면서 스냅샷을 뜬다
            self.stack["deleting"] = self.fc.t


def test_the_cfn_step_counts_what_survives_a_stack_delete_and_records_our_rules_both_ways():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc, snap_ready=0), FakeLogs()
    cf = FakeCf(fc, ec2, logs)
    class Cloud(FakeCloud):
        def list_inventory(self, kinds=None):
            now = datetime.now(timezone.utc) - timedelta(minutes=5)                      # 실제 AWS의 created_at은 항상 과거다
            return ([Volume(id=v, tags={}, created_at=now, state="available", size_gb=1) for v in ec2.vols]
                    + [LogGroup(id=g, tags={}, created_at=now, retention_days=None, stored_bytes=0) for g in logs.groups])
    ctx = make_ctx(fc, {"cloudformation": cf, "ec2": ec2, "logs": logs}, cloud_factory=lambda: Cloud(ec2, logs, fc))
    r = lc.step_cfn_delete(ctx)
    m = r.metrics
    assert r.ok and m["stack_create_s"] >= 40 and m["stack_delete_s"] >= 60
    assert m["after_delete"]["volume_VolRetain"] is True and m["after_delete"]["volume_VolDelete"] is False
    assert m["after_delete"]["snapshots_of_VolSnapshot"] == 1 and m["after_delete"]["log_group_retained"] is True
    assert m["leftover_count"] == 3                                       # Retain 볼륨 + Snapshot 스냅샷 + Retain 로그 그룹
    assert set(m["ours_detect"]) == {"default", "relaxed"}
    assert m["ours_detect"]["default"]["flagged"] == [] and m["ours_detect"]["default"]["recall"] == "0/3"      # 기본 규칙은 방금 만든 자원·다른 접두어를 잔존물로 보지 않는다
    retained_vol = cf.stack_phys["VolRetain"]
    assert sorted(m["ours_detect"]["relaxed"]["flagged"]) == sorted([retained_vol, cf.stack_phys["LogRetain"]])   # 완화하면 볼륨·로그 그룹은 잡고
    assert m["ours_detect"]["relaxed"]["recall"] == "2/3"                 # 스냅샷은 우리 규칙의 대상이 아니다(알려진 한계)
    assert ctx.run_cleanup() == [] and ec2.vols == {} and ec2.snaps == {} and logs.groups == set()


class FakeBackup:
    def __init__(self, fc: FakeClock, ec2: FakeEc2):
        self.fc, self.ec2 = fc, ec2
        self.vaults: dict[str, list[str]] = {}
        self.jobs: dict[str, float] = {}
        self.deleted_rp = 0

    def create_backup_vault(self, BackupVaultName):
        self.vaults[BackupVaultName] = []

    def start_backup_job(self, BackupVaultName, ResourceArn, IamRoleArn, IdempotencyToken):
        assert ResourceArn.startswith("arn:aws:ec2:ap-southeast-2:123456789012:volume/vol-")
        self.jobs["b"] = self.fc.t
        return {"BackupJobId": "b"}

    def describe_backup_job(self, BackupJobId):
        done = self.fc.t - self.jobs["b"] >= 150
        if done:
            self.vaults[next(iter(self.vaults))] = ["rp-arn"]
        return {"State": "COMPLETED" if done else "RUNNING", "RecoveryPointArn": "rp-arn"}

    def get_recovery_point_restore_metadata(self, BackupVaultName, RecoveryPointArn):
        return {"RestoreMetadata": {"volumeType": "gp3", "availabilityZone": "ap-southeast-2b"}, "ResourceType": "EBS"}

    def start_restore_job(self, RecoveryPointArn, Metadata, IamRoleArn, ResourceType, IdempotencyToken):
        assert Metadata["availabilityZone"] == "ap-southeast-2a"             # 복원 위치는 우리가 정한 가용 영역으로 바꿔 넘긴다
        self.jobs["r"] = self.fc.t
        self.created = self.ec2.create_volume()["VolumeId"]
        return {"RestoreJobId": "r"}

    def describe_restore_job(self, RestoreJobId):
        done = self.fc.t - self.jobs["r"] >= 90
        return {"Status": "COMPLETED" if done else "RUNNING", "CreatedResourceArn": f"arn:aws:ec2:ap-southeast-2:123456789012:volume/{self.created}"}

    def list_recovery_points_by_backup_vault(self, BackupVaultName):
        return {"RecoveryPoints": [{"RecoveryPointArn": rp} for rp in self.vaults.get(BackupVaultName, [])]}

    def delete_recovery_point(self, BackupVaultName, RecoveryPointArn):
        self.vaults[BackupVaultName].remove(RecoveryPointArn)
        self.deleted_rp += 1

    def delete_backup_vault(self, BackupVaultName):
        assert not self.vaults[BackupVaultName], "복구 지점이 남은 금고는 못 지운다(정리 순서 위반)"
        del self.vaults[BackupVaultName]


def test_the_backup_step_times_aws_jobs_and_both_depths_of_our_restore_check():
    fc = FakeClock()
    ec2 = FakeEc2(fc, snap_ready=30)
    bk = FakeBackup(fc, ec2)
    ctx = make_ctx(fc, {"ec2": ec2, "backup": bk}, backup_role_arn="arn:aws:iam::123456789012:role/sg-compare-backup", cloud_factory=lambda: FakeCloud(ec2, FakeLogs(), fc))
    r = lc.step_backup_restore(ctx)
    m = r.metrics
    assert r.ok and 150 <= m["aws_backup_job_s"] < 180 and 90 <= m["aws_restore_job_s"] < 120
    assert m["aws_total_s"] == pytest.approx(m["aws_backup_job_s"] + m["aws_restore_job_s"], abs=0.2)
    assert m["ours_check_verdict_s"] < 10 and m["ours_check_verdict"] == "SUCCEEDED/shallow"   # 우리 판정은 빠르지만 얕다
    assert m["ours_check_reason"] == ""
    assert m["ours_restore_available_s"] >= 10 and m["ours_total_s"] == pytest.approx(m["ours_snapshot_s"] + m["ours_restore_available_s"], abs=0.2)
    assert ctx.run_cleanup() == [] and bk.vaults == {} and bk.deleted_rp == 1
    assert ec2.vols == {} and ec2.snaps == {}


def test_a_failure_after_the_aws_backup_timings_keeps_those_timings_in_the_report():
    """실제 AWS 일곱째 실행(09666828): AWS Backup 백업·복원 시간은 이미 쟀는데 그 뒤 우리 쪽 볼륨 생성이 거부되어 **잰 값이 보고서에서 사라졌다**(실패 때 새 결과를 만들었다)."""
    fc = FakeClock()
    ec2 = FakeEc2(fc, snap_ready=30)
    real_create = ec2.create_volume

    def deny_from_snapshot(**kw):
        if "SnapshotId" in kw:
            raise rejected("UnauthorizedOperation")
        return real_create(**kw)
    ec2.create_volume = deny_from_snapshot                                   # type: ignore[method-assign]
    bk = FakeBackup(fc, ec2)
    ctx = make_ctx(fc, {"ec2": ec2, "backup": bk}, backup_role_arn="arn:aws:iam::123456789012:role/sg-compare-backup", cloud_factory=lambda: FakeCloud(ec2, FakeLogs(), fc))
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert not r.ok and "UnauthorizedOperation" in r.error
    assert 150 <= r.metrics["aws_backup_job_s"] < 180 and 90 <= r.metrics["aws_restore_job_s"] < 120 and "aws_total_s" in r.metrics
    assert any("부분 값" in n for n in r.notes)
    assert r.leftovers == [] and ec2.vols == {} and ec2.snaps == {}           # 정리는 그대로 된다


def test_the_error_text_in_the_report_hides_account_numbers():
    fc = FakeClock()
    ec2 = FakeEc2(fc)

    def deny(**kw):
        raise RuntimeError("User: arn:aws:sts::123456789012:assumed-role/sg-compare-test/x is not authorized on arn:aws:ec2:ap-southeast-2::snapshot/snap-0123456789ab")
    ec2.create_volume = deny                                                 # type: ignore[method-assign]
    ctx = make_ctx(fc, {"ec2": ec2, "backup": FakeBackup(fc, ec2)}, backup_role_arn="arn:aws:iam::123456789012:role/sg-compare-backup")
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert "123456789012" not in r.error and "<ACCT>" in r.error and "snap-0123456789ab" in r.error      # 자원 이름·ID는 남긴다
    assert lc.mask_account("a 1234567890123 b") == "a 1234567890123 b"       # 13자리 이상 숫자는 건드리지 않는다


def test_a_step_that_fails_before_measuring_anything_has_no_partial_note():
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    ctx = make_ctx(fc, {"ec2": ec2, "backup": FakeBackup(fc, ec2)}, backup_role_arn="")
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert not r.ok and r.metrics == {} and r.notes == []


def test_the_backup_step_needs_the_service_role_before_it_creates_anything():
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    ctx = make_ctx(fc, {"ec2": ec2, "backup": FakeBackup(fc, ec2)}, backup_role_arn="")
    with pytest.raises(lc.SessionConfigError):
        lc.step_backup_restore(ctx)
    assert ec2.vols == {}


# ------------------------------------------------------------------ ⑤ 실패해도 정리한다 · 남은 자원을 보고한다 · 시간 상한
def test_a_failed_step_cleans_up_in_reverse_order_and_stops_the_run(monkeypatch):
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    cf = FakeCf(fc, ec2, logs, fail_create=True)
    ctx = make_ctx(fc, {"cloudformation": cf, "ec2": ec2, "logs": logs})
    guard = lc.ActionGuard()
    confirmed: list[str] = []
    results = lc.run_steps(ctx, ["cfn_delete", "alarm_stop"], guard=guard, confirm=lambda n, p: confirmed.append(n))
    assert [r.name for r in results] == ["cfn_delete"] and not results[0].ok and "CREATE_FAILED" in results[0].error
    assert confirmed == ["cfn_delete"]                                         # 실패한 뒤 단계는 확인도 묻지 않는다
    assert results[0].leftovers == []
    assert guard.allowed == lc.ALWAYS_ALLOWED                                  # 끝나면 모든 호출을 다시 막는다


def test_a_resource_that_cannot_be_cleaned_up_is_reported_as_left_over():
    fc = FakeClock()
    ctx = make_ctx(fc, {})
    ctx.on_cleanup("볼륨 vol-1", lambda: (_ for _ in ()).throw(err("VolumeInUse")))
    ctx.on_cleanup("로그 그룹 /g", lambda: None)
    left = ctx.run_cleanup()
    assert left == ["볼륨 vol-1 (VolumeInUse)"]
    assert any("정리: 로그 그룹" in m for m in ctx.logs)                       # 하나가 실패해도 나머지는 계속한다


def test_the_total_time_cap_skips_the_remaining_steps_without_asking():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": FakeRex(fc, ec2, logs, indexes=[{"Region": "ap-southeast-2"}])})
    fc.t = 10_000
    asked: list[str] = []
    results = lc.run_steps(ctx, ["explorer"], confirm=lambda n, p: asked.append(n), max_seconds=0.0)
    assert results[0].skipped and asked == []


def test_poll_gives_up_at_its_deadline_instead_of_waiting_forever():
    fc = FakeClock()
    with pytest.raises(lc.Timeout):
        lc.poll(lambda: False, clock=fc.clock(), timeout=60, interval=15, what="아무 일")
    assert 60 <= fc.t <= 75


# ------------------------------------------------------------------ ⑥ 보고서
def test_the_report_lists_leftovers_and_carries_no_account_number_or_key():
    r1 = lc.StepResult("explorer", ok=True, metrics={"x": 1.5})
    r2 = lc.StepResult("cfn_delete", ok=False, error="Timeout: 스택 삭제", leftovers=["볼륨 vol-1(VolRetain) (VolumeInUse)"])
    md = lc.report_markdown([r1, r2], region="ap-southeast-2", started=datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc), run_id="ab12cd34")
    assert "VolumeInUse" in md and "❌ Timeout" in md and "없음 ✅" in md
    assert not re.search(r"(?<!\d)\d{12}(?!\d)", md) and "AKIA" not in md and "SECRET" not in md.upper().replace("SECRETS", "")


def test_the_cfn_template_declares_the_three_deletion_behaviours_and_a_retained_log_group():
    tpl = json.loads(lc.build_template("ap-southeast-2a", "ab12cd34"))
    res = tpl["Resources"]
    assert res["VolRetain"]["DeletionPolicy"] == "Retain" and res["VolSnapshot"]["DeletionPolicy"] == "Snapshot" and "DeletionPolicy" not in res["VolDelete"]
    assert res["LogRetain"]["DeletionPolicy"] == "Retain" and res["LogRetain"]["Properties"]["LogGroupName"].startswith("/sgcmp-ab12cd34/")
    assert all(r["Properties"]["Size"] == 1 for k, r in res.items() if k.startswith("Vol"))     # 비용을 1GiB로 고정


@pytest.mark.parametrize("exc", [lc.SessionConfigError("설정이 틀렸다"), lc.RealCallNotApproved("승인이 없다")])
def test_a_failed_session_is_reported_as_one_clear_line_not_a_traceback(capsys, exc, tmp_path):
    def factory(**_kw):
        raise exc
    assert lc.main(["--approve", "--account", "personal", "--steps", "explorer"], env=_personal_env(tmp_path), session_factory=factory) == 2
    out = capsys.readouterr().out
    assert str(exc) in out and "Traceback" not in out and "AWS 호출 없음" in out


# ------------------------------------------------------------------ 실행 중 안전 장치(만료·중단)
def test_an_interrupt_still_runs_the_cleanup_and_then_propagates(monkeypatch):
    fc = FakeClock()
    ctx = make_ctx(fc, {})
    cleaned: list[str] = []

    def runner(c):
        c.on_cleanup("볼륨 vol-1", lambda: cleaned.append("vol-1"))
        raise KeyboardInterrupt
    monkeypatch.setitem(lc.RUNNERS, "explorer", runner)
    with pytest.raises(KeyboardInterrupt):
        lc.run_steps(ctx, ["explorer"], confirm=lambda n, p: None)
    assert cleaned == ["vol-1"]                                               # Ctrl-C로 멈춰도 만든 것은 지운다


def test_a_step_is_not_started_when_the_session_is_about_to_expire(monkeypatch):
    fc = FakeClock()
    ctx = make_ctx(fc, {})
    started: list[str] = []
    monkeypatch.setitem(lc.RUNNERS, "explorer", lambda c: (started.append("explorer"), lc.StepResult("explorer", ok=True))[1])
    monkeypatch.setitem(lc.RUNNERS, "cfn_delete", lambda c: (started.append("cfn_delete"), lc.StepResult("cfn_delete", ok=True))[1])
    calls = {"n": 0}

    def check():
        calls["n"] += 1
        if calls["n"] == 2:
            raise lc.SessionExpired("임시 자격이 곧 만료된다")
    results = lc.run_steps(ctx, ["explorer", "cfn_delete"], confirm=lambda n, p: None, before_step=check)
    assert started == ["explorer"] and results[0].ok
    assert results[1].skipped and "만료" in results[1].skipped                 # 만료 임박이면 시작하지 않고 새 세션으로 다시 하라고 알린다


def test_main_checks_the_session_expiry_with_a_margin_before_every_step(monkeypatch, tmp_path):
    seen: list = []

    class Sess:
        session = None

        def require_valid(self, *, margin, now=None):
            seen.append(margin)

    class Boto:
        events = SimpleNamespace(register=lambda *a, **k: None)

        def client(self, name):
            return SimpleNamespace(get_caller_identity=lambda: {"Account": "123456789012"})
    sess = Sess()
    sess.session = Boto()
    monkeypatch.setitem(lc.RUNNERS, "explorer", lambda c: lc.StepResult("explorer", ok=True))
    monkeypatch.setattr("server_guard.boto3_cloud.Boto3Cloud", lambda **kw: None)
    rc = lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path)], env=_personal_env(tmp_path), session_factory=lambda **kw: sess, confirm=lambda n, p: None,
                 clock=FakeClock().clock())
    assert rc == 0 and seen and seen[0] >= lc.MIN_SESSION_MARGIN


def test_main_reports_an_interrupt_in_one_line_with_how_to_find_leftovers(monkeypatch, tmp_path, capsys):
    class Boto:
        events = SimpleNamespace(register=lambda *a, **k: None)

        def client(self, name):
            return SimpleNamespace(get_caller_identity=lambda: {"Account": "123456789012"})
    monkeypatch.setitem(lc.RUNNERS, "explorer", lambda c: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr("server_guard.boto3_cloud.Boto3Cloud", lambda **kw: None)
    rc = lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path)], env=_personal_env(tmp_path), session_factory=lambda **kw: SimpleNamespace(session=Boto()),
                 confirm=lambda n, p: None, clock=FakeClock().clock())
    out = capsys.readouterr().out
    assert rc == 130 and "sgcmp-" in out and "compare-run-id" in out and "Traceback" not in out


# ------------------------------------------------------------------ 실제 AWS 셋째 실행이 드러낸 결함: DELETE_FAILED를 못 알아채고 15분 기다림·사유를 안 보여 줌
def test_a_stack_delete_that_fails_is_detected_at_once_and_reports_why_not_after_a_timeout():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc, snap_ready=0), FakeLogs()
    cf = FakeCf(fc, ec2, logs, fail_delete=True)
    ctx = make_ctx(fc, {"cloudformation": cf, "ec2": ec2, "logs": logs})
    with pytest.raises(RuntimeError) as e:
        lc.step_cfn_delete(ctx)
    msg = str(e.value)
    assert "DELETE_FAILED" in msg and "VolSnapshot" in msg and "ec2:CreateSnapshot" in msg      # 어느 자원이 왜 막혔는지
    assert fc.t < 400                                                                           # 900초 시간 초과까지 기다리지 않았다


def test_a_stack_create_failure_also_reports_the_reason():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    cf = FakeCf(fc, ec2, logs, fail_create=True)
    ctx = make_ctx(fc, {"cloudformation": cf, "ec2": ec2, "logs": logs})
    with pytest.raises(RuntimeError, match="CREATE_FAILED.*VolSnapshot|CREATE_FAILED.*not authorized"):
        lc.step_cfn_delete(ctx)


def test_a_long_error_message_is_kept_long_enough_to_show_the_denied_action_and_resource():
    fc = FakeClock()
    ctx = make_ctx(fc, {})
    long_msg = "UnauthorizedOperation: You are not authorized to perform this operation. User: arn:aws:sts::123456789012:assumed-role/sg-compare-test/x is not authorized to perform: ec2:CreateSnapshot on resource: arn:aws:ec2:ap-southeast-2::snapshot/* because no identity-based policy allows the ec2:CreateSnapshot action"
    import server_guard.l2_compare as mod
    mod.RUNNERS["explorer"] = lambda c: (_ for _ in ()).throw(RuntimeError(long_msg))
    try:
        results = lc.run_steps(ctx, ["explorer"], confirm=lambda n, p: None)
    finally:
        mod.RUNNERS["explorer"] = mod.step_explorer
    assert "ec2:CreateSnapshot on resource" in results[0].error and "because no identity-based policy" in results[0].error


def test_the_failure_reason_prefers_the_resource_level_event_over_the_stack_summary():
    fc = FakeClock()
    cf = FakeCf(fc, FakeEc2(fc), FakeLogs())
    reason = lc._stack_reason(cf, "sgcmp-x-stack")
    assert "VolSnapshot" in reason and "ec2:CreateSnapshot" in reason and "The following resource(s) failed" not in reason.split("|")[0]


# ------------------------------------------------------------------ #203 자동 리뷰: 어디서 실패·중단돼도 「정리했다」 아니면 「남았다」고 말한다
def _backup_ctx(fc, ec2, bk, cloud=None, **kw):
    return make_ctx(fc, {"ec2": ec2, "backup": bk}, backup_role_arn="arn:aws:iam::123456789012:role/sg-compare-backup",
                    cloud_factory=(lambda: cloud) if cloud else None, **kw)


class LeakyCloud(FakeCloud):
    """`Boto3Cloud.start_restore_check`처럼: 임시 볼륨을 만든 뒤 삭제에 실패하면 오류를 삼키고 FAILED만 남긴다(볼륨 ID는 버린다)."""
    def __init__(self, ec2, logs, fc, *, raises=None):
        super().__init__(ec2, logs, fc)
        self.raises = raises
        self.leaked = None

    def start_restore_check(self, snapshot_id):
        self.leaked = self.ec2.create_volume(SnapshotId=snapshot_id, TagSpecifications=[{"ResourceType": "volume", "Tags": [{"Key": "purpose", "Value": "restore-check"}]}])["VolumeId"]
        if self.raises:
            raise self.raises
        return "task-1"

    def restore_check_status(self, task_id):
        return SimpleNamespace(status="FAILED", level="shallow", reason="RequestLimitExceeded")


def test_a_temporary_volume_our_restore_check_failed_to_delete_is_removed_and_the_step_fails():
    fc = FakeClock()
    ec2 = FakeEc2(fc, snap_ready=30)
    cloud = LeakyCloud(ec2, FakeLogs(), fc)
    (r,) = lc.run_steps(_backup_ctx(fc, ec2, FakeBackup(fc, ec2), cloud), ["backup_restore"], confirm=lambda n, p: None)
    assert not r.ok and "RequestLimitExceeded" in r.error and r.leftovers == []
    assert cloud.leaked not in ec2.vols and ec2.vols == {}


def test_a_temporary_restore_check_volume_that_cannot_be_deleted_is_reported_with_its_id():
    fc = FakeClock()
    ec2 = FakeEc2(fc, snap_ready=30)
    cloud = LeakyCloud(ec2, FakeLogs(), fc)
    real = ec2.delete_volume

    def stubborn(VolumeId):
        if VolumeId == cloud.leaked:
            raise rejected("UnauthorizedOperation")
        return real(VolumeId=VolumeId)
    ec2.delete_volume = stubborn                                             # type: ignore[method-assign]
    (r,) = lc.run_steps(_backup_ctx(fc, ec2, FakeBackup(fc, ec2), cloud), ["backup_restore"], confirm=lambda n, p: None)
    assert not r.ok and any(cloud.leaked in x for x in r.leftovers)


def test_an_interrupt_inside_our_restore_check_still_removes_its_temporary_volume():
    fc = FakeClock()
    ec2 = FakeEc2(fc, snap_ready=30)
    cloud = LeakyCloud(ec2, FakeLogs(), fc, raises=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        lc.run_steps(_backup_ctx(fc, ec2, FakeBackup(fc, ec2), cloud), ["backup_restore"], confirm=lambda n, p: None)
    assert ec2.vols == {}


@pytest.mark.parametrize("which", ["describe_backup_job", "describe_restore_job"])
def test_an_interrupt_while_an_aws_backup_job_is_running_waits_for_it_and_removes_what_it_made(which, tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    bk = FakeBackup(fc, ec2)
    real, hit = getattr(bk, which), []

    def interrupt_once(**kw):
        if not hit:
            hit.append(1)
            raise KeyboardInterrupt
        return real(**kw)
    setattr(bk, which, interrupt_once)
    ctx = _backup_ctx(fc, ec2, bk, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    with pytest.raises(KeyboardInterrupt):
        lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert ec2.vols == {} and bk.vaults == {}                                  # 나중에 생긴 복구 지점·복원 볼륨까지 지웠다
    assert lc.IntentLog.read_open(tmp_path / "i.jsonl") == []


def test_a_restore_job_that_never_finishes_is_reported_by_its_job_id_and_stays_recorded(tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    bk = FakeBackup(fc, ec2)
    bk.describe_restore_job = lambda RestoreJobId: {"Status": "RUNNING"}
    ctx = _backup_ctx(fc, ec2, bk, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None, max_seconds=100000)
    assert not r.ok and any("복원 작업과 복원된 볼륨 r (" in x for x in r.leftovers)
    (left,) = lc.IntentLog.read_open(tmp_path / "i.jsonl")
    assert left["kind"] == "restore_job" and left["job_id"] == "r" and left["token"] == "rab12cd34"


def test_the_intent_is_on_disk_before_the_restore_job_is_requested(tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    bk = FakeBackup(fc, ec2)
    seen = []
    real = bk.start_restore_job
    bk.start_restore_job = lambda **kw: (seen.extend(lc.IntentLog.read_open(tmp_path / "i.jsonl")), real(**kw))[1]
    lc.step_backup_restore(_backup_ctx(fc, ec2, bk, intents=lc.IntentLog(tmp_path / "i.jsonl")))
    jobs = [x for x in seen if x["kind"].endswith("_job")]
    assert [x["kind"] for x in jobs] == ["backup_job", "restore_job"] and "job_id" not in jobs[1]


@pytest.mark.parametrize("failure,left_open", [(TimeoutError("read timeout"), True), (rejected("InvalidParameterValueException"), False)])
def test_a_job_request_without_an_answer_is_reported_but_a_clear_rejection_is_not(failure, left_open, tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    bk = FakeBackup(fc, ec2)

    def fail(**kw):
        raise failure
    bk.start_restore_job = fail
    ctx = _backup_ctx(fc, ec2, bk, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert not r.ok and bool(r.leftovers) is left_open
    assert bool(lc.IntentLog.read_open(tmp_path / "i.jsonl")) is left_open


@pytest.mark.parametrize("failure,reported", [(TimeoutError("read timeout"), True), (rejected("UnauthorizedOperation"), False)])
def test_a_create_call_without_an_answer_is_never_reported_as_nothing_left(failure, reported):
    fc = FakeClock()
    ec2 = FakeEc2(fc)

    def fail(**kw):
        raise failure
    ec2.create_volume = fail                                                 # type: ignore[method-assign]
    (r,) = lc.run_steps(_backup_ctx(fc, ec2, FakeBackup(fc, ec2)), ["backup_restore"], confirm=lambda n, p: None)
    assert any("확인 필요" in x and "ab12cd34" in x for x in r.leftovers) is reported


@pytest.mark.parametrize("interrupt_at", ["create", "delete"])
def test_an_interrupted_stack_leaves_none_of_its_retained_resources_or_its_snapshot(interrupt_at):
    fc = FakeClock()
    ec2, logs = FakeEc2(fc, snap_ready=0), FakeLogs()
    cf = FakeCf(fc, ec2, logs)
    real, hit = cf.describe_stacks, []

    def interrupt_once(StackName):
        wanted = cf.stack is not None and (cf.stack["deleting"] is not None) == (interrupt_at == "delete")
        if wanted and not hit:
            hit.append(1)
            raise KeyboardInterrupt
        return real(StackName=StackName)
    cf.describe_stacks = interrupt_once                                      # type: ignore[method-assign]
    ctx = make_ctx(fc, {"cloudformation": cf, "ec2": ec2, "logs": logs})
    with pytest.raises(KeyboardInterrupt):
        lc.run_steps(ctx, ["cfn_delete"], confirm=lambda n, p: None)
    assert ec2.vols == {} and ec2.snaps == {} and logs.groups == set()


def test_the_total_time_cap_stops_waiting_and_creating_inside_a_step_but_still_cleans_up(tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    bk = FakeBackup(fc, ec2)                                                  # 백업 작업은 150초가 걸린다
    restores = []
    bk.start_restore_job = lambda **kw: restores.append(1)
    ctx = _backup_ctx(fc, ec2, bk, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None, max_seconds=60)
    assert not r.ok and "상한" in r.error and restores == []                     # 상한 뒤에는 새로 만들지 않는다
    assert r.leftovers == [] and ec2.vols == {} and bk.vaults == {}             # 정리는 상한을 넘겨서라도 끝까지 한다
    assert 150 <= fc.t < 400                                                   # 측정 대기는 60초에서 끊기고, 그 뒤는 정리가 작업 완료를 기다린 시간이다


def test_main_refuses_a_new_run_while_an_earlier_job_is_unaccounted_for(tmp_path, capsys):
    log = lc.IntentLog(tmp_path / "compare_intents.jsonl")
    iid = log.open("restore_job", run_id="deadbeef", token="rdeadbeef")
    log.update(iid, job_id="job-123")

    def boom(**_kw):
        raise AssertionError("세션을 만들었다")
    assert lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path)], env=_personal_env(tmp_path), session_factory=boom) == 3
    out = capsys.readouterr().out
    assert "job-123" in out and "deadbeef" in out and "--ack-open-intents" in out
    with pytest.raises(AssertionError, match="세션"):                              # 사람이 확인했다고 하면 닫고 진행한다
        lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path), "--ack-open-intents"], env=_personal_env(tmp_path), session_factory=boom)
    assert lc.IntentLog.read_open(tmp_path / "compare_intents.jsonl") == []


def test_an_unreadable_intent_file_stops_the_run(tmp_path, capsys):
    (tmp_path / "compare_intents.jsonl").write_text("{broken\n", encoding="utf-8")
    assert lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path)], env=_personal_env(tmp_path), session_factory=lambda **kw: None) == 3
    assert "읽지 못" in capsys.readouterr().out


# ------------------------------------------------------------------ #203 2차 리뷰: 생성 성공 직후의 중단·프로세스 종료, 남의 인덱스
class Torn(dict):
    """AWS는 성공했는데 응답에서 ID를 꺼내는 순간 중단된 것처럼 군다."""
    def __getitem__(self, key):
        raise KeyboardInterrupt


def test_an_interrupt_between_a_successful_create_and_reading_its_id_is_still_reported(tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    real = ec2.create_volume
    ec2.create_volume = lambda **kw: Torn(real(**kw))                          # type: ignore[method-assign]
    ctx = _backup_ctx(fc, ec2, FakeBackup(fc, ec2), intents=lc.IntentLog(tmp_path / "i.jsonl"))
    with pytest.raises(KeyboardInterrupt):
        lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert any("정리 실패: 생성 여부 확인 필요" in m and "ab12cd34" in m for m in ctx.logs)
    (left,) = lc.IntentLog.read_open(tmp_path / "i.jsonl")
    assert left["kind"] == "volume" and left["run_id"] == "ab12cd34"


def _step_world(step, fc, tmp_path):
    ec2, logs = FakeEc2(fc, snap_ready=0), FakeLogs()
    if step == "backup_restore":
        ctx = _backup_ctx(fc, ec2, FakeBackup(fc, ec2), FakeCloud(ec2, logs, fc), intents=lc.IntentLog(tmp_path / "i.jsonl"))
        return ctx, {"volume", "backup_vault", "backup_job", "restore_job", "snapshot", "restore_check"}
    if step == "explorer":
        rex = FakeRex(fc, ec2, logs)
        ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex}, intents=lc.IntentLog(tmp_path / "i.jsonl"))
        return ctx, {"explorer_index", "explorer_view", "volume", "log_group", "snapshot"}
    ctx = make_ctx(fc, {"cloudformation": FakeCf(fc, ec2, logs), "ec2": ec2, "logs": logs}, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    return ctx, {"stack"}


@pytest.mark.parametrize("step", ["explorer", "cfn_delete", "backup_restore"])
def test_everything_a_step_creates_is_on_disk_until_its_cleanup_is_confirmed(step, tmp_path):
    """프로세스가 죽으면 정리는 돌지 않는다 — 그때 남는 것은 디스크의 의도 기록뿐이다."""
    fc = FakeClock()
    ctx, kinds = _step_world(step, fc, tmp_path)
    lc.RUNNERS[step](ctx)                                                      # 정리를 부르지 않는다 = 여기서 프로세스가 죽었다
    assert {x["kind"] for x in lc.IntentLog.read_open(tmp_path / "i.jsonl")} == kinds
    assert ctx.run_cleanup() == [] and lc.IntentLog.read_open(tmp_path / "i.jsonl") == []


def test_the_alarm_step_records_the_server_and_the_alarm_before_asking_for_them(tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)
    seen = []
    real = ec2.run_instances
    ec2.run_instances = lambda **kw: (seen.extend(x["kind"] for x in lc.IntentLog.read_open(tmp_path / "i.jsonl")), real(**kw))[1]

    class Cw:
        def put_metric_alarm(self, **kw):
            seen.extend(x["kind"] for x in lc.IntentLog.read_open(tmp_path / "i.jsonl"))
            raise TimeoutError("read timeout")

        def delete_alarms(self, AlarmNames):
            return {}
    ssm = SimpleNamespace(get_parameter=lambda Name: {"Parameter": {"Value": "ami-1"}})
    ctx = make_ctx(fc, {"ec2": ec2, "cloudwatch": Cw(), "ssm": ssm}, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    (r,) = lc.run_steps(ctx, ["alarm_stop"], confirm=lambda n, p: None)
    assert seen == ["instance", "instance", "alarm"] and not r.ok and r.leftovers == []
    assert lc.IntentLog.read_open(tmp_path / "i.jsonl") == []


def test_an_unanswered_index_request_never_deletes_an_index_someone_else_made(tmp_path):
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    rex = FakeRex(fc, ec2, logs)

    def timeout_while_someone_else_creates():
        rex.index_born, rex.index_arn = fc.t, "arn:aws:resource-explorer-2:ap-southeast-2:123456789012:index/someone-else"
        raise TimeoutError("read timeout")
    rex.create_index = timeout_while_someone_else_creates                      # type: ignore[method-assign]
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex}, intents=lc.IntentLog(tmp_path / "i.jsonl"))
    (r,) = lc.run_steps(ctx, ["explorer"], confirm=lambda n, p: None)
    assert "index" not in rex.deleted and any("확인 필요" in x and "인덱스" in x for x in r.leftovers)
    assert [x["kind"] for x in lc.IntentLog.read_open(tmp_path / "i.jsonl")] == ["explorer_index"]


def test_only_the_index_arn_from_our_own_response_is_deleted():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    rex = FakeRex(fc, ec2, logs)
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex})
    lc.step_explorer(ctx)
    mine, rex.index_arn = rex.index_arn, "arn:aws:resource-explorer-2:ap-southeast-2:123456789012:index/later"
    assert ctx.run_cleanup() == [] and rex.deleted_index_arn == mine


def test_a_second_run_in_the_same_folder_is_refused_while_one_is_running(tmp_path, capsys):
    import fcntl
    with (tmp_path / "compare.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def boom(**_kw):
            raise AssertionError("세션을 만들었다")
        assert lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path), "--ack-open-intents"], env=_personal_env(tmp_path), session_factory=boom) == 3
    assert "다른 실행" in capsys.readouterr().out
    with pytest.raises(AssertionError, match="세션"):                              # 끝난 뒤에는 다시 실행할 수 있다
        lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path)], env=_personal_env(tmp_path), session_factory=boom)


# ------------------------------------------------------------------ #203 3차 리뷰(선택): 400번대라도 처리 여부를 모르는 오류 코드는 거절로 치지 않는다
def _http400(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": 400}}, "Op")


@pytest.mark.parametrize("code,left_open", [("RequestTimeout", True), ("RequestTimeoutException", True), ("RequestExpired", True),
                                            ("InternalError", True), ("InvalidParameterValue", False)])
def test_a_400_that_does_not_say_whether_the_request_was_processed_keeps_the_record_open(code, left_open, tmp_path):
    fc = FakeClock()
    ec2 = FakeEc2(fc)

    def fail(**kw):
        raise _http400(code)
    ec2.create_volume = fail                                                 # type: ignore[method-assign]
    ctx = _backup_ctx(fc, ec2, FakeBackup(fc, ec2), intents=lc.IntentLog(tmp_path / "i.jsonl"))
    (r,) = lc.run_steps(ctx, ["backup_restore"], confirm=lambda n, p: None)
    assert bool(r.leftovers) is left_open and bool(lc.IntentLog.read_open(tmp_path / "i.jsonl")) is left_open


# ------------------------------------------------------------------ 계정 종류: 보고서 표기와 실제 계정이 어긋나지 않게(팀 계정 시험 준비)
TEAM, OTHER = "1" * 12, "2" * 12


def _team_env(tmp_path, configured, approved=TEAM, approval="default"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "approved_team_account_id"
    if approved is not None:
        f.write_text(approved + "\n", encoding="utf-8")
    a = tmp_path / "team_compare_approval.json"
    if approval is not None:
        body = {"decision": "D-086", "account": TEAM, "approved_by": "owner", "max_starts": 5} if approval == "default" else approval
        a.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
    return {"SERVER_GUARD_ACCOUNT_ID": configured, "SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE": str(f), "SERVER_GUARD_TEAM_COMPARE_APPROVAL_FILE": str(a)}


def _personal_env(tmp_path):
    return _team_env(tmp_path / "cfg", OTHER)


def _no_session(**_kw):
    raise AssertionError("세션을 만들었다")


def test_a_real_run_must_say_which_kind_of_account_it_is(tmp_path, capsys):
    assert lc.main(["--approve", "--steps", "explorer", "--out-dir", str(tmp_path)], session_factory=_no_session, env={}) == 2
    assert "--account" in capsys.readouterr().out


@pytest.mark.parametrize("kind,configured,approved,why", [("team", OTHER, TEAM, "승인된 팀 계정이 아니다"), ("team", TEAM, None, "승인된 팀 계정 번호 파일이 없다"),
                                                          ("personal", TEAM, TEAM, "팀 계정이다")])
def test_the_declared_account_kind_must_match_the_configured_account(kind, configured, approved, why, tmp_path, capsys):
    rc = lc.main(["--approve", "--account", kind, "--steps", "explorer", "--out-dir", str(tmp_path / "o")], session_factory=_no_session,
                 env=_team_env(tmp_path, configured, approved))
    out = capsys.readouterr().out
    assert rc == 2 and why in out and TEAM not in out and OTHER not in out        # 번호는 출력하지 않는다


@pytest.mark.parametrize("kind,configured,label", [("team", TEAM, "팀 시험 계정"), ("personal", OTHER, "소유자 개인 계정")])
def test_the_report_names_the_account_kind_that_was_checked(kind, configured, label, monkeypatch, tmp_path):
    class Boto:
        events = SimpleNamespace(register=lambda *a, **k: None)

        def client(self, name):
            return SimpleNamespace(get_caller_identity=lambda: {"Account": configured})
    seen = []
    monkeypatch.setitem(lc.RUNNERS, "explorer", lambda c: (seen.append(c.shared_account), lc.StepResult("explorer", ok=True))[1])
    monkeypatch.setattr("server_guard.boto3_cloud.Boto3Cloud", lambda **kw: None)
    rc = lc.main(["--approve", "--account", kind, "--steps", "explorer", "--out-dir", str(tmp_path / "o")],
                 session_factory=lambda **kw: SimpleNamespace(session=Boto()), confirm=lambda n, p: None, clock=FakeClock().clock(),
                 env=_team_env(tmp_path, configured))
    (report,) = (tmp_path / "o").glob("tool_compare_*.md")
    text = report.read_text(encoding="utf-8")
    assert rc == 0 and f"실제 AWS({label}, " in text and configured not in text and seen == [kind == "team"]


def test_in_a_shared_account_the_explorer_step_never_creates_an_index():
    fc = FakeClock()
    ec2, logs = FakeEc2(fc), FakeLogs()
    rex = FakeRex(fc, ec2, logs)                                               # 이 리전에 인덱스가 없다
    rex.create_index = lambda: (_ for _ in ()).throw(AssertionError("공유 계정에 인덱스를 만들었다"))
    ctx = make_ctx(fc, {"ec2": ec2, "logs": logs, "resource-explorer-2": rex}, shared_account=True)
    r = lc.step_explorer(ctx)
    assert r.skipped and "인덱스" in r.skipped and ec2.vols == {} and logs.groups == set() and ctx.run_cleanup() == []


# ------------------------------------------------------------------ #210 자동 리뷰: 계정 종류·승인·횟수 상한은 실패하면 닫힌다
@pytest.mark.parametrize("approved,configured", [(None, TEAM), ("abc", TEAM), (TEAM, "")])
def test_a_personal_run_is_refused_unless_the_team_account_file_proves_it_is_another_account(approved, configured, tmp_path, capsys):
    rc = lc.main(["--approve", "--account", "personal", "--steps", "explorer", "--out-dir", str(tmp_path / "o")], session_factory=_no_session,
                 env=_team_env(tmp_path, configured, approved))
    assert rc == 2 and "AWS 호출 없음" in capsys.readouterr().out


def _team_run(tmp_path, monkeypatch, *, out="o", approval="default", factory=None, runner=None):
    class Boto:
        events = SimpleNamespace(register=lambda *a, **k: None)

        def client(self, name):
            return SimpleNamespace(get_caller_identity=lambda: {"Account": TEAM})
    monkeypatch.setitem(lc.RUNNERS, "explorer", runner or (lambda c: lc.StepResult("explorer", ok=True)))
    monkeypatch.setattr("server_guard.boto3_cloud.Boto3Cloud", lambda **kw: None)
    return lc.main(["--approve", "--account", "team", "--steps", "explorer", "--out-dir", str(tmp_path / out)],
                   session_factory=factory or (lambda **kw: SimpleNamespace(session=Boto())), confirm=lambda n, p: None, clock=FakeClock().clock(),
                   env=_team_env(tmp_path, TEAM, approval=approval))


@pytest.mark.parametrize("approval", [None, "{broken", {"decision": "D-081", "account": TEAM, "approved_by": "owner", "max_starts": 5},
                                      {"decision": "D-086", "account": OTHER, "approved_by": "owner", "max_starts": 5},
                                      {"decision": "D-086", "account": TEAM, "approved_by": " ", "max_starts": 5},
                                      {"decision": "D-086", "account": TEAM, "approved_by": "owner", "max_starts": 6},
                                      {"decision": "D-086", "account": TEAM, "approved_by": "owner", "max_starts": True}])
def test_a_team_run_needs_the_recorded_approval(approval, tmp_path, monkeypatch, capsys):
    assert _team_run(tmp_path, monkeypatch, approval=approval, factory=_no_session) == 2
    out = capsys.readouterr().out
    assert "승인" in out and TEAM not in out


def test_the_team_start_limit_survives_restarts_and_other_result_folders(tmp_path, monkeypatch, capsys):
    two = {"decision": "D-086", "account": TEAM, "approved_by": "owner", "max_starts": 2}
    assert _team_run(tmp_path, monkeypatch, out="a", approval=two) == 0 and _team_run(tmp_path, monkeypatch, out="b", approval=two) == 0
    assert _team_run(tmp_path, monkeypatch, out="c", approval=two, factory=_no_session) == 2
    assert "상한" in capsys.readouterr().out
    ledger = [json.loads(x) for x in (tmp_path / "team_compare_ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["event"] for x in ledger] == ["start", "finish", "start", "finish"] and TEAM not in json.dumps(ledger)


def test_a_session_that_never_opened_does_not_use_up_a_start_but_an_interrupt_does(tmp_path, monkeypatch):
    one = {"decision": "D-086", "account": TEAM, "approved_by": "owner", "max_starts": 1}

    def bad_mfa(**_kw):
        raise lc.SessionConfigError("MFA 코드가 올바르지 않다")
    assert _team_run(tmp_path, monkeypatch, approval=one, factory=bad_mfa) == 2

    def interrupted(c):
        raise KeyboardInterrupt
    assert _team_run(tmp_path, monkeypatch, approval=one, runner=interrupted) == 130
    assert _team_run(tmp_path, monkeypatch, out="again", approval=one, factory=_no_session) == 2
    last = json.loads((tmp_path / "team_compare_ledger.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert last["event"] == "finish" and last["outcome"] == "interrupted"


def test_two_team_runs_cannot_overlap_and_a_broken_ledger_stops_them(tmp_path, monkeypatch, capsys):
    import fcntl
    ledger = tmp_path / "team_compare_ledger.jsonl"
    with ledger.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert _team_run(tmp_path, monkeypatch, factory=_no_session) == 2
    ledger.write_text("{broken\n", encoding="utf-8")
    assert _team_run(tmp_path, monkeypatch, factory=_no_session) == 2
    assert "원장" in capsys.readouterr().out


# ------------------------------------------------------------------ #210 3차 리뷰: 원장의 기록과 차감
def _ledger(tmp_path):
    return [json.loads(x) for x in (tmp_path / "team_compare_ledger.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("region", ["ap-southeast-2 x", "SYDNEY"])
def test_a_bad_region_setting_stops_before_aws_and_does_not_use_up_a_start(region, tmp_path, capsys):
    env = {**_team_env(tmp_path, TEAM), "SERVER_GUARD_REGION": region}
    rc = lc.main(["--approve", "--account", "team", "--steps", "explorer", "--out-dir", str(tmp_path / "o")], session_factory=_no_session, env=env)
    assert rc == 2 and "AWS 호출 없음" in capsys.readouterr().out
    assert [x["event"] for x in _ledger(tmp_path)] == ["start", "released"]


@pytest.mark.parametrize("failure", [RuntimeError("boom"), KeyboardInterrupt()])
def test_anything_that_fails_before_a_session_exists_returns_the_start(failure, tmp_path, monkeypatch):
    def factory(**_kw):
        raise failure
    with pytest.raises(type(failure)):
        _team_run(tmp_path, monkeypatch, factory=factory)
    assert [x["event"] for x in _ledger(tmp_path)] == ["start", "released"]


class _CountingGuard(lc.ActionGuard):
    """AWS를 부른 것처럼 호출 집계를 미리 채운다(가짜 세션은 이벤트를 내지 않는다)."""
    def __init__(self):
        super().__init__()
        self.calls["ec2:CreateVolume"] = 2


def test_the_ledger_keeps_the_aws_calls_even_when_the_report_cannot_be_saved(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lc, "ActionGuard", _CountingGuard)
    real = lc.Path.write_text

    def full_disk(self, *a, **k):
        if self.name.startswith("tool_compare"):
            raise OSError("No space left on device")
        return real(self, *a, **k)
    monkeypatch.setattr(lc.Path, "write_text", full_disk)
    rc = _team_run(tmp_path, monkeypatch)
    out = capsys.readouterr().out
    assert rc != 0 and "저장하지 못했다" in out and "| explorer |" in out                      # 보고 내용은 화면에 남는다
    last = _ledger(tmp_path)[-1]
    assert last["event"] == "finish" and last["calls"] == {"ec2:CreateVolume": 2} and "report" in last["outcome"]


def test_the_ledger_keeps_the_aws_calls_when_the_run_crashes_unexpectedly(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "ActionGuard", _CountingGuard)

    class Boto:
        events = SimpleNamespace(register=lambda *a, **k: None)

        def client(self, name):
            def boom():
                raise ConnectionError("network down")
            return SimpleNamespace(get_caller_identity=boom)
    with pytest.raises(ConnectionError):
        _team_run(tmp_path, monkeypatch, factory=lambda **kw: SimpleNamespace(session=Boto()))
    last = _ledger(tmp_path)[-1]
    assert last["event"] == "finish" and last["outcome"] == "error" and last["calls"] == {"ec2:CreateVolume": 2}


# ------------------------------------------------------------------ 원장의 호출 줄: 보내기 전에 쓰고, 못 쓰면 새로 만들지 않는다
def _model(action):
    service, operation = action.split(":")
    return SimpleNamespace(service_model=SimpleNamespace(service_name=service), name=operation)


def _hooked_run(tmp_path, monkeypatch, body, **kw):
    """팀 실행 안에서 `send("ec2:CreateVolume")`이 가드의 before-call 훅을 그대로 지난다."""
    hooks = []

    class Boto:
        events = SimpleNamespace(register=lambda name, fn: hooks.append(fn))

        def client(self, name):
            return SimpleNamespace(get_caller_identity=lambda: {"Account": TEAM})

    def runner(c):
        body(lambda action: hooks[0](model=_model(action)))
        return lc.StepResult("explorer", ok=True)
    return _team_run(tmp_path, monkeypatch, runner=runner, factory=lambda **_: SimpleNamespace(session=Boto()), **kw)


def test_each_aws_call_is_on_disk_before_it_is_sent(tmp_path, monkeypatch):
    seen = []

    def body(send):
        send("ec2:CreateVolume")
        seen.extend(_ledger(tmp_path))                                      # 훅이 돌아온 시점 = 요청이 나가기 직전
    assert _hooked_run(tmp_path, monkeypatch, body) == 0
    assert seen[-1]["event"] == "call" and seen[-1]["action"] == "ec2:CreateVolume" and TEAM not in json.dumps(seen)


@pytest.mark.parametrize("broken", ["write", "fsync"])
def test_a_broken_ledger_stops_new_resources_but_not_the_cleanup(broken, tmp_path, monkeypatch, capsys):
    def full(*a, **k):
        raise OSError("No space left on device")

    def body(send):
        with monkeypatch.context() as m:
            if broken == "write":
                m.setattr(lc.TeamRunLedger, "_write", full)
            else:
                m.setattr(lc.os, "fsync", full)
            with pytest.raises(lc.LedgerWriteError):
                send("ec2:CreateVolume")
            for action in ("ec2:DescribeVolumes", "ec2:DeleteVolume", "ec2:CreateTags"):
                send(action)
        with pytest.raises(lc.LedgerWriteError):                            # 디스크가 돌아와도 이 실행에서는 다시 만들지 않는다
            send("ec2:CreateVolume")
    assert _hooked_run(tmp_path, monkeypatch, body) != 0
    out = capsys.readouterr().out
    assert "원장" in out and '"ec2:DeleteVolume": 1' in out
    last = _ledger(tmp_path)[-1]
    assert last["event"] == "finish" and last["ledger_incomplete"] is True
    assert last["calls"] == {"ec2:DescribeVolumes": 1, "ec2:DeleteVolume": 1, "ec2:CreateTags": 1}


def test_a_failing_last_ledger_line_prints_the_calls_and_fails_the_run(tmp_path, monkeypatch, capsys):
    real = lc.TeamRunLedger._write

    def no_finish(self, event, **info):
        if event == "finish":
            raise OSError("I/O error")
        real(self, event, **info)
    monkeypatch.setattr(lc.TeamRunLedger, "_write", no_finish)
    assert _hooked_run(tmp_path, monkeypatch, lambda send: send("ec2:CreateVolume")) != 0
    assert '"ec2:CreateVolume": 1' in capsys.readouterr().out
    assert [e["event"] for e in _ledger(tmp_path)] == ["start", "call"]


def test_a_team_run_does_not_start_when_the_ledger_cannot_be_written(tmp_path, monkeypatch, capsys):
    def full(*a, **k):
        raise OSError("No space left on device")
    monkeypatch.setattr(lc.TeamRunLedger, "_write", full)
    assert _team_run(tmp_path, monkeypatch, factory=_no_session) == 2
    assert "원장" in capsys.readouterr().out


def test_call_lines_are_not_counted_as_starts(tmp_path, monkeypatch):
    two = {"decision": "D-086", "account": TEAM, "approved_by": "owner", "max_starts": 2}
    body = lambda send: [send("ec2:CreateVolume") for _ in range(3)]
    assert [_hooked_run(tmp_path, monkeypatch, body, out=o, approval=two) for o in "ab"] == [0, 0]
    assert _team_run(tmp_path, monkeypatch, out="c", approval=two, factory=_no_session) == 2


def test_only_reads_deletes_stops_and_cleanup_tags_may_go_out_unrecorded():
    blocked = {a for p in lc.PLANS.values() for a in p.actions if not lc.may_run_unrecorded(a)}
    assert blocked == {"backup:CreateBackupVault", "backup:StartBackupJob", "backup:StartRestoreJob", "cloudformation:CreateStack", "cloudwatch:PutMetricAlarm",
                       "ec2:CreateSnapshot", "ec2:CreateVolume", "ec2:RunInstances", "ec2:StartInstances", "logs:CreateLogGroup",
                       "resource-explorer-2:CreateIndex", "resource-explorer-2:CreateView"}
    assert not lc.may_run_unrecorded("ec2:SomethingNew")                    # 모르는 호출은 막는 쪽
    assert lc._definitely_rejected(lc.LedgerWriteError("x"))                # 보내지 않았으므로 의도 기록을 닫는다
