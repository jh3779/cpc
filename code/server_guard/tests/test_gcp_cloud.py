"""GCP 어댑터 시험 — 실제 GCP 없이, 가짜 전송(Compute·IAM·Service Usage REST의 필요한 부분만 흉내)으로 가드·자원 변환·오류 분류와
**고치지 않은 게이트·실행기·백업 검증기**가 이 어댑터 위에서 같은 판정을 내는지 확인한다(D-082).

불변 조건
1. 가드가 하나라도 어긋나면(승인 표시·프로젝트 정확 일치·가장 계정·영역) 토큰을 받기 전·전송을 부르기 전에 멈춘다.
2. 이름이 `sg-`로 시작하지 않는 자원을 바꾸는 호출은 전송을 부르기 전에 거부한다.
3. 바꾸는 호출의 5xx·429·3xx·응답 유실은 「반영 여부 모름」(`CloudTimeout`)이다 — 성공으로도 「안 됨」으로도 세지 않는다.
4. 오류 메시지에 프로젝트 ID·응답 본문 문구가 들어가지 않는다.
5. 서비스 계정 사용처는 확인할 수 없는 서비스가 켜져 있으면 「모름」(게이트 보류)이다.
6. 끝까지 읽지 못한 목록을 전체 목록으로 쓰지 않는다.
7. 리디렉션을 따라가지 않는다(인증 헤더가 다른 주소로 가지 않는다) — 진짜 로컬 HTTP 서버로 확인.
8. 만들기는 서버·디스크만이다. 서버 본문은 닫혀 있다(공인 IP 없음·서버에 클라우드 자격 없음·프로젝트 SSH 키 막음·정한 이미지).
   허용 목록 밖의 종류·인자·값은 이름을 알리기 전·전송을 부르기 전에 거부한다. 태그는 라벨 글자 제한으로 바뀌어도 원래 값으로 다시 읽히고,
   만든 뒤 라벨이 바뀌면 바뀐 라벨이 이긴다."""
from __future__ import annotations

import http.server
import json
import re
import threading
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import gcp_cloud
from server_guard.backup import BackupVerifier
from server_guard.executor import IntentLog, execute_delete, execute_stop, stop_denial
from server_guard.gate import Approval, Ledger, Verdict, evaluate_delete
from server_guard.gcp_cloud import GCP, GcpCloud, GcpConfig, GcpGuardError, config_from_env
from server_guard.model import ResourceSpec
from server_guard.port import (AccessDenied, AlreadyExists, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound, NotSupported,
                               ResourceInUse)

PROJ = "sg-unit-proj-01"
SA = f"sg-tester@{PROJ}.iam.gserviceaccount.com"
ZONE = "asia-northeast3-a"
ENV = {"SERVER_GUARD_ALLOW_REAL_GCP": "1", "SERVER_GUARD_GCP_PROJECT": PROJ, "SERVER_GUARD_GCP_IMPERSONATE": SA}
NOW = datetime(2026, 12, 3, 3, 0, tzinfo=timezone.utc)


def _ts(dt: datetime) -> str:
    return dt.isoformat()


class FakeGcp:
    """필요한 REST 경로만 흉내 낸다. 작업(operation)은 바로 DONE으로 돌려준다(오류를 심을 수 있다)."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[tuple[str, str, dict | None]] = []
        self.instances: dict[str, dict] = {}
        self.disks: dict[str, dict] = {}
        self.snapshots: dict[str, dict] = {}
        self.accounts: dict[str, dict] = {}
        self.services = ["compute.googleapis.com", "iam.googleapis.com", "logging.googleapis.com"]
        self.fail: dict[tuple[str, str], tuple[int, dict]] = {}     # (메서드, 경로 정규식) → 응답
        self.op_error: dict[tuple[str, str], str] = {}               # (메서드, 경로 정규식) → 작업 오류 코드
        self.page_size = 1000
        self.endless_pages = False

    # 준비 도우미
    def disk(self, name, labels=None, size=10, users=()):
        self.disks[name] = {"name": name, "labels": dict(labels or {}), "sizeGb": str(size), "status": "READY",
                            "creationTimestamp": _ts(NOW - timedelta(days=10)), "labelFingerprint": "fp",
                            "users": [f"https://x/projects/{PROJ}/zones/{ZONE}/instances/{u}" for u in users],
                            "selfLink": f"https://x/projects/{PROJ}/zones/{ZONE}/disks/{name}"}

    def instance(self, name, labels=None, disks=(), sa=None, status="RUNNING"):
        self.instances[name] = {"name": name, "labels": dict(labels or {}), "status": status, "labelFingerprint": "fp",
                                "creationTimestamp": _ts(NOW - timedelta(days=3)), "machineType": f"zones/{ZONE}/machineTypes/e2-micro",
                                "disks": [{"source": f"https://x/projects/{PROJ}/zones/{ZONE}/disks/{d}"} for d in disks],
                                "serviceAccounts": [{"email": sa}] if sa else [], "networkInterfaces": [{}]}

    def account(self, email, description=""):
        self.accounts[email] = {"email": email, "description": description}

    def snapshot(self, name, disk, *, age=timedelta(hours=1), status="READY", zone=ZONE, size=10, description=""):
        self.snapshots[name] = {"name": name, "status": status, "diskSizeGb": str(size), "labels": {}, "labelFingerprint": "fp",
                                "creationTimestamp": _ts(NOW - age), "description": description,
                                "sourceDisk": f"https://x/projects/{PROJ}/zones/{zone}/disks/{disk}"}

    # 전송
    def __call__(self, method, url, body, token, timeout):
        assert token == "tok", "가장 토큰으로만 부른다"
        path = url.split("googleapis.com", 1)[1]
        self.calls.append((method, path))
        self.bodies.append((method, path, body))
        for (m, pat), resp in self.fail.items():
            if m == method and re.search(pat, path):
                return resp
        p = path.split("?", 1)[0]
        q = dict(x.split("=", 1) for x in path.split("?", 1)[1].split("&")) if "?" in path else {}
        z = f"/compute/v1/projects/{PROJ}/zones/{ZONE}"
        g = f"/compute/v1/projects/{PROJ}/global"

        def op():
            for (m, pat), code in self.op_error.items():
                if m == method and re.search(pat, p):
                    return 200, {"name": "op-1", "status": "DONE", "zone": f"zones/{ZONE}", "error": {"errors": [{"code": code}]}}
            return 200, {"name": "op-1", "status": "DONE", "zone": f"zones/{ZONE}"}

        def page(items, key="items"):
            if self.endless_pages:
                return 200, {key: items[:1], "nextPageToken": "more"}
            return 200, {key: items}

        if method == "GET" and p == f"{z}/instances":
            return page(list(self.instances.values()))
        if method == "GET" and p == f"/compute/v1/projects/{PROJ}/aggregated/instances":
            return 200, {"items": {f"zones/{ZONE}": {"instances": list(self.instances.values())}}}
        if method == "GET" and p == f"{z}/disks":
            return page(list(self.disks.values()))
        if method == "GET" and p == f"{g}/snapshots":
            return page(list(self.snapshots.values()))
        if method == "GET" and p == f"/v1/projects/{PROJ}/serviceAccounts":
            return page(list(self.accounts.values()), "accounts")
        if method == "GET" and p == f"/v1/projects/{PROJ}/services":
            return 200, {"services": [{"config": {"name": s}} for s in self.services]}
        m = re.fullmatch(rf"{z}/instances/([^/]+)(/(stop|start|setLabels))?", p)
        if m:
            inst = self.instances.get(m.group(1))
            if inst is None:
                return 404, {"error": {"errors": [{"reason": "notFound"}], "message": f"projects/{PROJ} not found"}}
            if method == "GET":
                return 200, inst
            if m.group(3) == "stop":
                inst["status"] = "TERMINATED"
            if m.group(3) == "start":
                inst["status"] = "RUNNING"
            if m.group(3) == "setLabels":
                inst["labels"] = body["labels"]
            return op()
        m = re.fullmatch(rf"{z}/disks/([^/]+)(/(createSnapshot|setLabels))?", p)
        if m:
            d = self.disks.get(m.group(1))
            if d is None:
                return 404, {"error": {"errors": [{"reason": "notFound"}]}}
            if method == "GET":
                return 200, d
            if method == "DELETE":
                if d["users"]:
                    return 400, {"error": {"errors": [{"reason": "resourceInUseByAnotherResource"}]}}
                res = op()
                if "error" not in res[1]:
                    del self.disks[m.group(1)]
                return res
            if m.group(3) == "createSnapshot":
                res = op()
                if "error" not in res[1]:
                    self.snapshot(body["name"], m.group(1), age=timedelta(0), size=int(d["sizeGb"]), description=body.get("description", ""))
                    self.snapshots[body["name"]]["labels"] = body["labels"]
                return res
            if m.group(3) == "setLabels":
                d["labels"] = body["labels"]
                return op()
        if method == "POST" and p == f"{z}/instances":
            if body["name"] in self.instances:
                return 409, {"error": {"errors": [{"reason": "alreadyExists"}]}}
            res = op()
            if "error" not in res[1]:
                names = []
                for d in body.get("disks", []):
                    init = d.get("initializeParams", {})
                    dname = init.get("diskName") or body["name"]
                    self.disk(dname, init.get("labels"), size=int(init.get("diskSizeGb", 10)), users=(body["name"],))
                    self.disks[dname]["description"] = init.get("description", "")        # 공식 문서: disks[].initializeParams.description(만들 때 주는 선택 설명)
                    names.append(dname)
                self.instance(body["name"], body.get("labels"), disks=names)
                self.instances[body["name"]]["description"] = body.get("description", "")
            return res
        if method == "POST" and p == f"{z}/disks" and "sourceSnapshot" not in body:
            if body["name"] in self.disks:
                return 409, {"error": {"errors": [{"reason": "alreadyExists"}]}}
            res = op()
            if "error" not in res[1]:
                self.disk(body["name"], body.get("labels"), size=int(body["sizeGb"]))
                self.disks[body["name"]]["description"] = body.get("description", "")
            return res
        if method == "POST" and p == f"{z}/disks":
            snap = self.snapshots.get(body["sourceSnapshot"].rsplit("/", 1)[-1])
            if snap is None:
                return 404, {"error": {"errors": [{"reason": "notFound"}]}}
            res = op()
            if "error" not in res[1]:
                self.disk(body["name"], body.get("labels"), size=int(snap["diskSizeGb"]))
            return res
        m = re.fullmatch(rf"{g}/snapshots/([^/]+)", p)
        if m:
            s = self.snapshots.get(m.group(1))
            if s is None:
                return 404, {"error": {"errors": [{"reason": "notFound"}]}}
            if method == "GET":
                return 200, s
            if method == "DELETE":
                del self.snapshots[m.group(1)]
                return op()
        m = re.fullmatch(rf"/v1/projects/{PROJ}/serviceAccounts/([^/]+)", p)
        if m:
            a = self.accounts.get(m.group(1))
            if a is None:
                return 404, {"error": {"errors": [{"reason": "notFound"}]}}
            if method == "GET":
                return 200, a
            if method == "DELETE":
                del self.accounts[m.group(1)]
                return 200, {}
        if method == "POST" and p.endswith("/operations/op-1/wait"):
            return 200, {"name": "op-1", "status": "DONE"}
        return 400, {"error": {"errors": [{"reason": "unhandled"}]}}


def make(fake=None, **kw):
    fake = fake or FakeGcp()
    return GcpCloud(config_from_env(PROJ, ENV), transport=fake, token=lambda: "tok", sleep=lambda s: None, **kw), fake


# ---- 1. 가드 -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("change", [
    {"SERVER_GUARD_ALLOW_REAL_GCP": ""}, {"SERVER_GUARD_ALLOW_REAL_GCP": "true"},
    {"SERVER_GUARD_GCP_PROJECT": ""}, {"SERVER_GUARD_GCP_PROJECT": "other-project-1"},
    {"SERVER_GUARD_GCP_IMPERSONATE": ""}, {"SERVER_GUARD_GCP_IMPERSONATE": f"owner@{PROJ}.iam.gserviceaccount.com"},
    {"SERVER_GUARD_GCP_IMPERSONATE": "sg-tester@other-project-1.iam.gserviceaccount.com"},
    {"SERVER_GUARD_GCP_IMPERSONATE": "someone@example.com"},
    {"SERVER_GUARD_GCP_ZONE": "us-central1-a"}, {"SERVER_GUARD_GCP_ZONE": "asia-northeast3-a/../x"},
])
def test_any_guard_mismatch_stops_before_token_or_network(change):
    env = {**ENV, **change}
    with pytest.raises(GcpGuardError) as e:
        config_from_env(PROJ, env)
    assert PROJ not in str(e.value) and "other-project-1" not in str(e.value)


def test_project_argument_must_equal_the_approved_project_exactly():
    with pytest.raises(GcpGuardError):
        config_from_env(PROJ + "x", ENV)
    with pytest.raises(GcpGuardError):
        config_from_env(PROJ.upper(), {**ENV, "SERVER_GUARD_GCP_PROJECT": PROJ})


def test_adapter_needs_a_guarded_config_and_never_asks_for_a_token_at_construction():
    with pytest.raises(GcpGuardError):
        GcpCloud({"project": PROJ}, transport=FakeGcp(), token=lambda: "tok")   # type: ignore[arg-type]
    asked = []
    GcpCloud(config_from_env(PROJ, ENV), transport=FakeGcp(), token=lambda: asked.append(1) or "tok")
    assert asked == []


def test_a_config_built_without_the_guard_is_refused():
    from server_guard.gcp_cloud import GcpConfig as C
    with pytest.raises(GcpGuardError):
        GcpCloud(C(project=PROJ, impersonate=SA), transport=FakeGcp(), token=lambda: "tok")


def test_run_labels_go_on_snapshots_and_restore_disks():
    fake = FakeGcp()
    fake.disk("sg-ok", {"env": "test"})
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=fake, token=lambda: "tok", run_labels={"sg-run": "abcd1234"})
    from server_guard.executor import ensure_snapshot
    snap = ensure_snapshot(cloud, "sg-ok", "req-1")
    assert fake.snapshots[snap]["labels"]["sg-run"] == "abcd1234"
    task = cloud.start_restore_check(snap)
    assert fake.disks[task]["labels"]["sg-run"] == "abcd1234"


def test_names_are_announced_before_the_create_call():
    fake = FakeGcp()
    fake.disk("sg-ok", {"env": "test"})
    order = []

    def transport(method, url, body, token, timeout):
        if method == "POST" and (url.endswith("/createSnapshot") or url.endswith("/disks")):
            order.append(("call", body["name"]))
        return fake(method, url, body, token, timeout)
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=transport, token=lambda: "tok",
                     before_create=lambda kind, name: order.append(("note", name)))
    from server_guard.executor import ensure_snapshot
    snap = ensure_snapshot(cloud, "sg-ok", "req-1")
    task = cloud.start_restore_check(snap)
    assert order == [("note", snap), ("call", snap), ("note", task), ("call", task)]


def test_repr_does_not_reveal_project_or_account():
    cloud, _ = make()
    assert PROJ not in repr(cloud) and SA not in repr(cloud) and PROJ not in repr(cloud.cfg)


# ---- 2. 이름 가드 --------------------------------------------------------------------------------------
@pytest.mark.parametrize("call", [
    lambda c: c.stop("web-1"), lambda c: c.start("web-1"), lambda c: c.set_tag("web-1", "k", "v"),
    lambda c: c.create_snapshot("data-1"), lambda c: c.start_restore_check("snap-1"), lambda c: c.delete("data-1"),
    lambda c: c.delete("data-1", "volume"), lambda c: c.delete(f"owner@{PROJ}.iam.gserviceaccount.com", "role"),
    lambda c: c.delete("sgx-1", "volume"), lambda c: c.delete("SG-1", "volume"),
])
def test_mutations_outside_the_sg_prefix_are_refused_before_any_call(call):
    cloud, fake = make()
    with pytest.raises(AccessDenied):
        call(cloud)
    assert fake.calls == []


# ---- 3. 자원 변환 --------------------------------------------------------------------------------------
def test_inventory_maps_instances_disks_snapshots_and_service_accounts():
    cloud, fake = make()
    fake.instance("sg-vm", {"env": "test"}, disks=["sg-boot", "sg-data"], sa=f"sg-used@{PROJ}.iam.gserviceaccount.com", status="TERMINATED")
    fake.disk("sg-data", {"env": "test"}, users=["sg-vm"])
    fake.disk("sg-free", {"env": "test"})
    fake.snapshot("sg-s1", "sg-free")
    fake.snapshot("sg-other-zone", "sg-free", zone="us-central1-a")
    fake.account(f"sg-used@{PROJ}.iam.gserviceaccount.com", "sg:env=test;created-for=svc-a")
    inv = {r.id: r for r in cloud.list_inventory()}
    assert inv["sg-vm"].kind == "instance" and inv["sg-vm"].state == "stopped" and inv["sg-vm"].volume_ids == ["sg-boot", "sg-data"]
    assert inv["sg-vm"].last_activity_at is None
    assert inv["sg-data"].state == "in-use" and inv["sg-data"].attached_to == "sg-vm" and inv["sg-free"].state == "available"
    assert inv["sg-s1"].kind == "snapshot" and inv["sg-s1"].volume_id == "sg-free" and inv["sg-s1"].state == "completed"
    assert "sg-other-zone" not in inv                                      # 다른 영역 디스크의 스냅샷은 이 영역의 백업이 아니다
    role = inv[f"sg-used@{PROJ}.iam.gserviceaccount.com"]
    assert role.kind == "role" and role.tags == {"env": "test", "created-for": "svc-a"}
    assert cloud.list_inventory(["db_instance", "log_group", "function"]) == []


@pytest.mark.parametrize("status,state", [("CREATING", "pending"), ("UPLOADING", "pending"), ("FAILED", "error"), ("DELETING", "error")])
def test_only_ready_snapshots_count_as_completed(status, state):
    cloud, fake = make()
    fake.snapshot("sg-s", "sg-d", status=status)
    assert cloud.list_snapshots("sg-d")[0].state == state


def test_get_refuses_to_guess_when_a_name_exists_in_two_kinds():
    cloud, fake = make()
    fake.instance("sg-x", {"env": "test"})
    fake.disk("sg-x", {"env": "test"})
    with pytest.raises(AmbiguousResource):
        cloud.get("sg-x")
    assert cloud.get("sg-x", "volume").kind == "volume"


@pytest.mark.parametrize("bad", ["", "sg-a/../b", "sg-a?x=1", "sg-a#f"])
def test_ids_that_would_change_the_url_path_are_not_found(bad):
    cloud, fake = make()
    with pytest.raises(NotFound):
        cloud.get(bad)
    assert fake.calls == []


def test_unsupported_parts_say_so():
    cloud, _ = make()
    for call in (lambda: cloud.create(object()), lambda: cloud.lookup_events(NOW), lambda: cloud.create_db_snapshot("x"),
                 lambda: cloud.start_db_restore_check("x"), lambda: cloud.db_restore_check_status("x")):
        with pytest.raises(NotSupported):
            call()
    assert cloud.list_db_snapshots() == []


# ---- 4. 오류 분류 --------------------------------------------------------------------------------------
@pytest.mark.parametrize("status,mutating,exc", [
    (404, False, NotFound), (403, True, AccessDenied), (401, False, AccessDenied),
    (500, True, CloudTimeout), (503, True, CloudTimeout), (429, True, CloudTimeout), (302, True, CloudTimeout),
    (500, False, CloudUnavailable), (429, False, CloudUnavailable), (302, False, CloudUnavailable), (400, True, CloudUnavailable),
])
def test_http_errors_map_to_port_errors_and_unknown_mutations_are_not_counted(status, mutating, exc):
    err = gcp_cloud._classify(status, {"error": {"errors": [{"reason": "x"}], "message": f"projects/{PROJ}/zones/z"}}, mutating)
    assert isinstance(err, exc)
    assert PROJ not in str(err)


def test_in_use_disk_delete_is_resource_in_use_and_already_exists_is_classified():
    assert isinstance(gcp_cloud._classify(400, {"error": {"errors": [{"reason": "resourceInUseByAnotherResource"}]}}, True), ResourceInUse)
    assert isinstance(gcp_cloud._classify_op("RESOURCE_IN_USE_BY_ANOTHER_RESOURCE"), ResourceInUse)
    assert isinstance(gcp_cloud._classify_op("RESOURCE_NOT_FOUND"), NotFound)
    assert isinstance(gcp_cloud._classify_op("PERMISSIONS_ERROR"), AccessDenied)


def test_lost_response_on_a_mutation_is_unknown_not_failure():
    def lost(*a):
        raise gcp_cloud._NetError("timeout")
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=lost, token=lambda: "tok")
    with pytest.raises(CloudTimeout):
        cloud.stop("sg-vm")


def test_operation_that_never_finishes_is_unknown():
    fake = FakeGcp()
    fake.instance("sg-vm", {"env": "test"})
    t = [0.0]
    cloud, _ = make(fake, op_timeout=10, monotonic=lambda: t[0])
    fake.fail[("POST", r"/stop$")] = (200, {"name": "op-9", "status": "RUNNING", "zone": f"zones/{ZONE}"})
    fake.fail[("POST", r"/operations/op-9/wait$")] = (200, {"name": "op-9", "status": "RUNNING"})

    def tick(*a):
        t[0] += 6
        return fake.__class__.__call__(fake, *a)
    cloud._transport = tick
    with pytest.raises(CloudTimeout):
        cloud.stop("sg-vm")


def test_unreadable_operation_is_unknown_not_not_found():
    fake = FakeGcp()
    fake.instance("sg-vm", {"env": "test"})
    cloud, _ = make(fake)
    fake.fail[("POST", r"/stop$")] = (200, {"name": "op-7", "status": "RUNNING", "zone": f"zones/{ZONE}"})
    fake.fail[("POST", r"/operations/op-7/wait$")] = (404, {})
    with pytest.raises(CloudTimeout):
        cloud.stop("sg-vm")


def test_a_truncated_list_is_not_used_as_the_whole_list():
    cloud, fake = make()
    fake.disk("sg-a")
    fake.endless_pages = True
    with pytest.raises(CloudUnavailable):
        cloud.list_inventory(["volume"])


def test_token_is_fetched_once_and_reused():
    n = []
    fake = FakeGcp()
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=fake, token=lambda: n.append(1) or "tok")
    cloud.list_inventory(["volume"]); cloud.list_inventory(["volume"])
    assert n == [1]


# ---- 5. 서비스 계정 사용처 ------------------------------------------------------------------------------
def test_service_account_users_lists_instances_in_any_zone():
    cloud, fake = make()
    used = f"sg-used@{PROJ}.iam.gserviceaccount.com"
    fake.instance("sg-vm", {"env": "test"}, sa=used)
    assert cloud.service_account_users(used) == ["instance:sg-vm"]
    assert cloud.service_account_users(f"sg-free@{PROJ}.iam.gserviceaccount.com") == []


@pytest.mark.parametrize("svc", ["run.googleapis.com", "cloudfunctions.googleapis.com", "container.googleapis.com", "something-new.googleapis.com"])
def test_usage_is_unknown_when_a_service_we_cannot_check_is_enabled(svc):
    cloud, fake = make()
    fake.services.append(svc)
    with pytest.raises(CloudUnavailable):
        cloud.service_account_users(f"sg-free@{PROJ}.iam.gserviceaccount.com")


# ---- 6. 고치지 않은 게이트·실행기가 이 어댑터 위에서 같은 판정 ------------------------------------------------
def _approval(rid, action="delete", issued=NOW - timedelta(minutes=5)):
    return Approval(request_id=f"req-{rid}", resource_id=rid, action=action, approver="owner", issued_at=issued,
                    expires_at=NOW + timedelta(hours=1), policy_version="v03")


def _gate(cloud, verifier, rid, *, max_age=timedelta(hours=24), profile=None, ledger=None, depth=None):
    kw = {} if profile is None else {"profile": profile}
    if depth is not None:
        kw["required_depth"] = depth
    return evaluate_delete(cloud=cloud, verifier=verifier, ledger=ledger or Ledger(), approval=_approval(rid), resource_id=rid,
                           action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}), max_backup_age=max_age, **kw)


def _verified(cloud, fake, rid):
    from server_guard.executor import ensure_snapshot
    snap = ensure_snapshot(cloud, rid, f"req-{rid}")
    fake.snapshots[snap]["creationTimestamp"] = _ts(NOW - timedelta(minutes=10))
    v = BackupVerifier(cloud, lambda: NOW)
    v.request(rid)
    return v, snap


def test_t1_no_backup_is_denied():
    cloud, fake = make()
    fake.disk("sg-t1", {"env": "test"})
    d = _gate(cloud, BackupVerifier(cloud, lambda: NOW), "sg-t1")
    assert (d.verdict, d.code) == (Verdict.DENY, "no_backup")


def test_success_path_snapshot_restore_check_then_delete_keeps_the_snapshot():
    cloud, fake = make()
    fake.disk("sg-ok", {"env": "test"})
    v, snap = _verified(cloud, fake, "sg-ok")
    assert any(n.startswith("sg-restore-") for n in fake.disks)            # 복원 검사용 임시 디스크가 만들어졌다
    kw = dict(cloud=cloud, verifier=v, resource_id="sg-ok", action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}),
              max_backup_age=timedelta(hours=24), profile=GCP)
    held = execute_delete(ledger=Ledger(), intents=IntentLog(), approval=_approval("sg-ok"), **kw)
    assert (held.status, held.decision.code) == ("HELD", "restore_depth_insufficient") and "sg-ok" in fake.disks    # GCP 복원 검사는 얕다(D-067 ②)
    r = execute_delete(ledger=Ledger(), intents=IntentLog(), approval=_approval("sg-ok"), required_depth="shallow", **kw)   # 어댑터의 삭제 동작 확인용
    assert r.status == "EXECUTED" and "sg-ok" not in fake.disks and snap in fake.snapshots
    assert not any(n.startswith("sg-restore-") for n in fake.disks), "복원 검사 결과를 읽은 뒤 임시 디스크를 지운다"
    assert cloud.leftovers == []


def test_snapshot_retry_finds_the_same_snapshot_by_its_exact_request_id():
    from server_guard.executor import ensure_snapshot
    cloud, fake = make()
    fake.disk("sg-ok", {"env": "test"})
    rid = "Req:ABC/1"                                                    # 라벨 글자 제한에 걸리는 값 — 설명에 실은 원래 값으로 찾아야 한다
    first = ensure_snapshot(cloud, "sg-ok", rid)
    assert ensure_snapshot(cloud, "sg-ok", rid) == first and len(fake.snapshots) == 1


def test_t2_stale_backup_is_held():
    cloud, fake = make()
    fake.disk("sg-stale", {"env": "test"})
    v, _ = _verified(cloud, fake, "sg-stale")
    d = _gate(cloud, v, "sg-stale", max_age=timedelta(seconds=1))
    assert (d.verdict, d.code) == (Verdict.HOLD, "backup_stale")


def test_out_of_scope_label_is_denied_and_nothing_is_deleted():
    cloud, fake = make()
    fake.disk("sg-keep", {"env": "keep"})
    d = _gate(cloud, BackupVerifier(cloud, lambda: NOW), "sg-keep")
    assert (d.verdict, d.code) == (Verdict.DENY, "out_of_scope") and "sg-keep" in fake.disks


def test_failed_restore_is_denied():
    cloud, fake = make()
    fake.disk("sg-bad", {"env": "test"})
    from server_guard.executor import ensure_snapshot
    snap = ensure_snapshot(cloud, "sg-bad", "req-sg-bad")
    fake.snapshots[snap]["diskSizeGb"] = "20"                            # 복원 디스크가 원본보다 작다 → 실패
    for d in fake.disks.values():
        d["sizeGb"] = "10"
    fake.op_error[("POST", rf"/zones/{ZONE}/disks$")] = "QUOTA_EXCEEDED"
    v = BackupVerifier(cloud, lambda: NOW)
    v.request("sg-bad")
    d = _gate(cloud, v, "sg-bad")
    assert (d.verdict, d.code) == (Verdict.DENY, "restore_failed")


def test_attached_disk_delete_is_refused_by_the_cloud_and_the_approval_is_not_spent():
    cloud, fake = make()
    fake.instance("sg-vm", {"env": "test"}, disks=["sg-att"])
    fake.disk("sg-att", {"env": "test"}, users=["sg-vm"])
    v, _ = _verified(cloud, fake, "sg-att")
    ledger, intents = Ledger(), IntentLog()
    r = execute_delete(cloud=cloud, ledger=ledger, intents=intents, verifier=v, approval=_approval("sg-att"), resource_id="sg-att",
                       action="delete", now=NOW, policy_version="v03", approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24),
                       required_depth="shallow", profile=GCP)               # 깊이에서 보류되지 않아야 클라우드 거부까지 간다
    assert (r.status, r.decision.code) == ("DENIED", "resource_in_use") and "sg-att" in fake.disks and ledger.spent == set()


def test_service_account_in_use_is_held_and_unused_is_allowed():
    cloud, fake = make()
    used, free = f"sg-used@{PROJ}.iam.gserviceaccount.com", f"sg-free@{PROJ}.iam.gserviceaccount.com"
    fake.account(used, "sg:env=test"); fake.account(free, "sg:env=test")
    fake.instance("sg-vm", {"env": "test"}, sa=used)
    v = BackupVerifier(cloud, lambda: NOW)
    d = _gate(cloud, v, used, profile=GCP)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "role_in_use", ("role_in_use:instance:sg-vm",))
    assert _gate(cloud, v, free, profile=GCP).verdict is Verdict.ALLOW
    fake.services.append("run.googleapis.com")
    assert _gate(cloud, v, free, profile=GCP).code == "role_usage_unknown"


def test_stop_and_start_and_the_stop_precheck_holds_without_activity_signals():
    cloud, fake = make()
    fake.instance("sg-vm", {"env": "test"})
    assert stop_denial(cloud, resource_id="sg-vm", approver="owner", approvers=frozenset({"owner"}), req_resource_id="sg-vm",
                       req_action="stop", issued_at=NOW - timedelta(minutes=5), expires_at=NOW + timedelta(hours=1), now=NOW) == "activity_unknown"
    assert execute_stop(cloud, "sg-vm") == "EXECUTED" and fake.instances["sg-vm"]["status"] == "TERMINATED"
    assert execute_stop(cloud, "sg-vm") == "EXECUTED"                     # 이미 멈춘 서버는 다시 부르지 않는다
    cloud.start("sg-vm")
    assert fake.instances["sg-vm"]["status"] == "RUNNING"


def test_set_tag_keeps_other_labels_and_sanitizes():
    cloud, fake = make()
    fake.disk("sg-d", {"env": "test"})
    cloud.set_tag("sg-d", "Owner Name", "Kim/Min")
    assert fake.disks["sg-d"]["labels"] == {"env": "test", "owner-name": "kim-min"}


# ---- 7. 리디렉션을 따라가지 않는다(진짜 로컬 HTTP 서버) --------------------------------------------------------
def test_http_transport_does_not_follow_redirects_with_the_token():
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            hits.append((self.path, self.headers.get("Authorization")))
            if self.path == "/start":
                self.send_response(302); self.send_header("Location", "/elsewhere"); self.end_headers()
            else:
                self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
        do_GET = do_POST

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
    try:
        status, _ = gcp_cloud.http_transport("POST", f"http://127.0.0.1:{srv.server_port}/start", {"a": 1}, "secret-tok", 5)
    finally:
        srv.shutdown()
    assert status == 302 and [h[0] for h in hits] == ["/start"]


def test_http_transport_turns_connection_failure_into_net_error():
    with pytest.raises(gcp_cloud._NetError):
        gcp_cloud.http_transport("GET", "http://127.0.0.1:9/x", None, "t", 2)


# ---- 8. 만들기 — 서버·디스크만(1단계, 모의 시험만. 실제 GCP 확인 ⬜) ------------------------------------------------
TAGS = {"env": "test", "owner": "Moreumi", "purpose": "시험 배포 A", "expires": "2026-12-12", "created-by": "agent",
        "provision-id": "plan-demo-202612111430"}


def _spec(kind, name="", tags=None, **params):
    return ResourceSpec(kind, name, dict(TAGS if tags is None else tags), params)


def _posted(fake, suffix):
    return [b for m, p, b in fake.bodies if m == "POST" and p.split("?", 1)[0].endswith(suffix)]


def test_server_body_is_closed_no_public_ip_no_cloud_identity_fixed_image():
    cloud, fake = make()
    assert cloud.create(_spec("instance", "sg-web-1", instance_type="e2-micro", public_ip=False)) == "sg-web-1"
    (body,) = _posted(fake, f"/zones/{ZONE}/instances")
    assert body["machineType"] == f"zones/{ZONE}/machineTypes/e2-micro"
    assert all("accessConfigs" not in n for n in body["networkInterfaces"])          # 공인 IP 없음
    assert body["serviceAccounts"] == []                                                 # 서버에 클라우드 자격을 주지 않는다
    assert {"key": "block-project-ssh-keys", "value": "true"} in body["metadata"]["items"]
    (boot,) = [d for d in body["disks"] if d.get("boot")]
    assert boot["autoDelete"] is True and boot["initializeParams"]["sourceImage"] == gcp_cloud.BOOT_IMAGE
    assert body["labels"]["env"] == "test" and body["labels"]["owner"] == "moreumi" and body["labels"]["created-by"] == "agent"


def test_default_machine_type_is_the_smallest_allowed():
    cloud, fake = make()
    cloud.create(_spec("instance", "sg-web-1"))
    (body,) = _posted(fake, f"/zones/{ZONE}/instances")
    assert body["machineType"].endswith("/machineTypes/e2-micro")


def test_tags_read_back_as_written_even_when_labels_had_to_change():
    cloud, _ = make()
    cloud.create(_spec("instance", "sg-web-1"))
    cloud.create(_spec("volume", "sg-data-1", size_gb=12))
    assert cloud.get("sg-web-1", "instance").tags == TAGS
    assert cloud.get("sg-data-1", "volume").tags == TAGS
    assert {r.id: r.tags for r in cloud.list_inventory(["instance"])}["sg-web-1"] == TAGS


def test_a_label_changed_after_creation_wins_over_the_original_value():
    cloud, _ = make()
    cloud.create(_spec("volume", "sg-data-1"))
    cloud.set_tag("sg-data-1", "expires", "2026-12-20")
    cloud.set_tag("sg-data-1", "owner", "jh3779")
    tags = cloud.get("sg-data-1", "volume").tags
    assert tags["expires"] == "2026-12-20" and tags["owner"] == "jh3779" and tags["purpose"] == "시험 배포 A"


def test_disk_size_and_default():
    cloud, fake = make()
    cloud.create(_spec("volume", "sg-data-1", size_gb=20))
    cloud.create(_spec("volume", "sg-data-2"))
    assert [b["sizeGb"] for b in _posted(fake, f"/zones/{ZONE}/disks")] == ["20", str(gcp_cloud.DISK_GB[0])]
    v = cloud.get("sg-data-1", "volume")
    assert v.size_gb == 20 and v.state == "available" and v.az == ZONE


def test_data_disk_is_kept_when_the_server_is_deleted_like_aws():
    cloud, fake = make()
    cloud.create(_spec("instance", "sg-web-1", data_volume_gb=10))
    (body,) = _posted(fake, f"/zones/{ZONE}/instances")
    (data,) = [d for d in body["disks"] if not d.get("boot")]
    assert data["autoDelete"] is False and data["initializeParams"]["diskName"] == "sg-web-1-data"
    assert data["initializeParams"]["diskSizeGb"] == "10" and data["initializeParams"]["labels"]["env"] == "test"
    assert "sg-web-1-data" in cloud.get("sg-web-1", "instance").volume_ids


def test_data_disk_keeps_the_original_tags_even_when_the_server_is_gone():
    # 서버와 함께 만든 데이터 디스크의 태그는 라벨만으로는 `Moreumi`→`moreumi`처럼 바뀌므로(#343 자동 리뷰 지적 1) 디스크 자신의 설명에도 원래 태그를 싣는다
    cloud, fake = make()
    cloud.create(_spec("instance", "sg-web-1", data_volume_gb=10))
    (body,) = _posted(fake, f"/zones/{ZONE}/instances")
    (data,) = [d for d in body["disks"] if not d.get("boot")]
    assert data["initializeParams"]["description"] == body["description"]
    assert cloud.get("sg-web-1-data", "volume").tags == TAGS


def test_boot_disk_also_keeps_the_original_tags():
    # 부트 디스크도 라벨만으로는 `시험 배포 A`→`------a`로 읽힌다(#343 팀원 리뷰). 디스크 자신의 설명에도 원래 태그를 싣는다
    cloud, fake = make()
    cloud.create(_spec("instance", "sg-web-1"))
    (body,) = _posted(fake, f"/zones/{ZONE}/instances")
    (boot,) = [d for d in body["disks"] if d.get("boot")]
    assert boot["initializeParams"]["description"] == body["description"]
    assert cloud.get("sg-web-1", "volume").tags == TAGS


def test_run_labels_go_on_every_server_and_disk_it_creates():
    # 실행 ID 라벨이 빠지면 `teardown`이 이번 실행이 만든 것을 소유 확인할 수 없다(#343 팀원 리뷰)
    fake = FakeGcp()
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=fake, token=lambda: "tok", run_labels={"sg-run": "abcd1234"})
    cloud.create(_spec("instance", "sg-web-1", data_volume_gb=10))
    cloud.create(_spec("volume", "sg-disk-1"))
    (server,) = _posted(fake, f"/zones/{ZONE}/instances")
    (disk,) = _posted(fake, f"/zones/{ZONE}/disks")
    labelled = [server, disk] + [d["initializeParams"] for d in server["disks"]]
    assert len(labelled) == 4 and all(body["labels"]["sg-run"] == "abcd1234" for body in labelled)


def test_a_missing_name_gets_a_prefixed_random_one():
    cloud, _ = make()
    vm, disk = cloud.create(_spec("instance")), cloud.create(_spec("volume"))
    assert re.fullmatch(r"sg-vm-[0-9a-f]{12}", vm) and re.fullmatch(r"sg-disk-[0-9a-f]{12}", disk)
    assert cloud.get(vm, "instance").tags == TAGS


def test_created_names_are_announced_before_the_create_call():
    fake = FakeGcp()
    order = []

    def transport(method, url, body, token, timeout):
        if method == "POST" and (url.endswith("/instances") or url.endswith("/disks")):
            order.append(("call", body["name"]))
        return fake(method, url, body, token, timeout)
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=transport, token=lambda: "tok",
                     before_create=lambda kind, name: order.append(("note", kind, name)))
    cloud.create(_spec("instance", "sg-web-1", data_volume_gb=10))
    cloud.create(_spec("volume", "sg-data-1"))
    assert order == [("note", "instance", "sg-web-1"), ("note", "disk", "sg-web-1-data"), ("call", "sg-web-1"),
                     ("note", "disk", "sg-data-1"), ("call", "sg-data-1")]


@pytest.mark.parametrize("spec", [
    _spec("log_group", "sg-x"), _spec("role", "sg-x"), _spec("db_instance", "sg-x"), _spec("function", "sg-x"),
    _spec("security_group", "sg-x"), _spec("snapshot", "sg-x"),
    _spec("instance", "web-1"), _spec("volume", "SG-1"), _spec("instance", "sg-" + "a" * 61),
    _spec("instance", "sg-" + "a" * 56, data_volume_gb=10),                              # 데이터 디스크 이름(`-data`)이 63자를 넘는다
    _spec("instance", "sg-web@invalid"), _spec("volume", "sg-disk@invalid"),             # `@` 뒤는 이메일용 — 만들 이름 전체가 형식에 맞아야 한다
    _spec("instance", "sg-web-1", instance_type="n2-standard-8"), _spec("instance", "sg-web-1", instance_type="t3.micro"),
    _spec("instance", "sg-web-1", public_ip=True), _spec("instance", "sg-web-1", public_ip="false"),
    _spec("instance", "sg-web-1", image_id="projects/x/global/images/y"), _spec("instance", "sg-web-1", security_group_id="x"),
    _spec("instance", "sg-web-1", instance_profile="x"), _spec("instance", "sg-web-1", app={"kind": "python"}),
    _spec("instance", "sg-web-1", subnet_id="x"), _spec("volume", "sg-d", az=ZONE), _spec("volume", "sg-d", zone="us-central1-a"),
    _spec("volume", "sg-d", size_gb=9), _spec("volume", "sg-d", size_gb=31), _spec("volume", "sg-d", size_gb="20"),
    _spec("volume", "sg-d", size_gb=True), _spec("volume", "sg-d", size_gb=12.0), _spec("instance", "sg-web-1", data_volume_gb=8),
    _spec("volume", "sg-d", tags={"Owner": "a", "owner": "b"}),                          # 라벨 키가 겹친다
    _spec("volume", "sg-d", tags={**TAGS, "purpose": "x" * 3000}),                       # 원래 태그를 설명에 다 싣지 못한다
])
def test_anything_outside_the_allow_list_is_refused_before_any_note_or_call(spec):
    fake = FakeGcp()
    notes = []
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=fake, token=lambda: "tok", before_create=lambda k, n: notes.append(n))
    with pytest.raises((NotSupported, AccessDenied)):
        cloud.create(spec)
    assert fake.calls == [] and notes == []


@pytest.mark.parametrize("arrange,exc", [
    (lambda f: f.disk("sg-data-1"), AlreadyExists),                                       # 이미 있는 이름(409)
    (lambda f: f.op_error.__setitem__(("POST", rf"/zones/{ZONE}/disks$"), "ALREADY_EXISTS"), AlreadyExists),
    (lambda f: f.fail.__setitem__(("POST", rf"/zones/{ZONE}/disks$"), (503, {})), CloudTimeout),   # 반영 여부 모름
    (lambda f: f.op_error.__setitem__(("POST", rf"/zones/{ZONE}/disks$"), "QUOTA_EXCEEDED"), CloudUnavailable),
])
def test_create_failures_are_classified_and_unknown_outcomes_are_not_failures(arrange, exc):
    cloud, fake = make()
    arrange(fake)
    with pytest.raises(exc) as e:
        cloud.create(_spec("volume", "sg-data-1"))
    assert PROJ not in str(e.value)


def test_lost_response_on_create_is_unknown():
    def lost(*a):
        raise gcp_cloud._NetError("timeout")
    cloud = GcpCloud(config_from_env(PROJ, ENV), transport=lost, token=lambda: "tok")
    with pytest.raises(CloudTimeout):
        cloud.create(_spec("instance", "sg-web-1"))
