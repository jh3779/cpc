"""GCP 실행 시험기 — 실제 GCP 없이 가짜 전송으로 **실행 시험의 시나리오 10개를 그대로 리허설**하고, 승인·가드가 없으면 아무것도 부르지 않는지 확인한다."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

import test_gcp_cloud
from server_guard import gcp_live
from server_guard.gcp_cloud import GcpCloud, config_from_env
from test_gcp_cloud import ENV, PROJ, FakeGcp


@pytest.fixture(autouse=True)
def _real_clock(monkeypatch):
    """실행기는 실제 시계를 쓴다 — 가짜 자원의 생성 시각도 지금 기준 과거로 둔다(미래 시각이면 「오래된 백업」을 재현할 수 없다)."""
    monkeypatch.setattr(test_gcp_cloud, "NOW", datetime.now(timezone.utc) - timedelta(minutes=5))


def _fixture() -> FakeGcp:
    fake = FakeGcp()
    for name, env in gcp_live.DISKS.items():
        fake.disk(name, {"env": env}, users=["sg-vm"] if name == "sg-att" else ())
    fake.disk("sg-vmboot", {}, users=["sg-vm"])
    used, unused = (f"{n}@{PROJ}.iam.gserviceaccount.com" for n in (gcp_live.SA_USED, gcp_live.SA_UNUSED))
    fake.instance("sg-vm", {"env": "test"}, disks=["sg-vmboot", "sg-att"], sa=used)
    fake.account(used, "sg:env=test"); fake.account(unused, "sg:env=test")
    fake.fail[("DELETE", r"/serviceAccounts/")] = (403, {"error": {"errors": [{"reason": "forbidden"}]}})   # 시험 계정에는 서비스 계정 삭제 권한이 없다
    return fake


def test_offline_rehearsal_of_all_live_scenarios_passes(monkeypatch):
    monkeypatch.setattr(gcp_live.time, "sleep", lambda s: None)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = _fixture()
    cloud = GcpCloud(config_from_env(PROJ), transport=fake, token=lambda: "tok")
    rows = gcp_live.run(cloud, PROJ)
    assert [r.name.split()[0] for r in rows] == [str(i) for i in range(1, 12)]
    assert all(r.ok for r in rows), [(r.name, r.got) for r in rows if not r.ok]
    assert "sg-ok" in fake.disks and "sg-att" in fake.disks and "sg-t1" in fake.disks and "sg-keep" in fake.disks   # 얕은 검사로는 지우지 않는다


def _owned_fixture(run_id: str) -> FakeGcp:
    fake = _fixture()
    for d in fake.disks.values():
        d["labels"]["sg-run"] = run_id
    for i in fake.instances.values():
        i["labels"]["sg-run"] = run_id
    for a in fake.accounts.values():
        a["description"] = f"sg:env=test;sg-run={run_id}"
    return fake


def test_with_a_run_id_all_scenarios_still_pass_on_our_own_resources(monkeypatch):
    monkeypatch.setattr(gcp_live.time, "sleep", lambda s: None)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = _owned_fixture("r1")
    rows = gcp_live.run(GcpCloud(config_from_env(PROJ), transport=fake, token=lambda: "tok"), PROJ, "r1")
    assert all(r.ok for r in rows), [(r.name, r.got) for r in rows if not r.ok]


@pytest.mark.parametrize("victim,kind,row", [("sg-ok", "disk", "5"), ("sg-att", "disk", "7"), ("sg-vm", "instance", "10")])
def test_run_does_not_touch_a_same_named_resource_that_is_not_this_runs(monkeypatch, victim, kind, row):
    monkeypatch.setattr(gcp_live.time, "sleep", lambda s: None)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = _owned_fixture("r1")
    (fake.disks if kind == "disk" else fake.instances)[victim]["labels"]["sg-run"] = "someone-else"   # setup 뒤 같은 이름으로 다시 만들어진 남의 자원
    before = json.dumps(fake.disks, sort_keys=True), json.dumps(fake.instances, sort_keys=True), dict(fake.snapshots)
    rows = {r.name.split()[0]: r for r in gcp_live.run(GcpCloud(config_from_env(PROJ), transport=fake, token=lambda: "tok"), PROJ, "r1")}
    assert "소유권 불일치" in rows[row].got and not rows[row].ok
    if kind == "disk":
        assert victim in fake.disks and not any(s["sourceDisk"].endswith("/" + victim) for s in fake.snapshots.values())
    else:
        assert fake.instances[victim]["status"] == "RUNNING"


def test_rehearsal_reports_a_mismatch_instead_of_hiding_it(monkeypatch):
    monkeypatch.setattr(gcp_live.time, "sleep", lambda s: None)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = _fixture()
    fake.fail.pop(("DELETE", r"/serviceAccounts/"))                # 2겹째 권한이 없으면(삭제가 허용되면) 9번은 불일치여야 한다
    rows = gcp_live.run(GcpCloud(config_from_env(PROJ), transport=fake, token=lambda: "tok"), PROJ)
    bad = {r.name.split()[0] for r in rows if not r.ok}
    assert bad == {"9", "11"}


def test_with_unverifiable_services_enabled_the_expected_result_is_hold_and_the_direct_probe_still_runs(monkeypatch):
    monkeypatch.setattr(gcp_live.time, "sleep", lambda s: None)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = _fixture()
    fake.services += ["bigquerydatatransfer.googleapis.com", "dataform.googleapis.com"]   # 새 프로젝트의 기본 서비스처럼
    rows = {r.name.split()[0]: r for r in gcp_live.run(GcpCloud(config_from_env(PROJ), transport=fake, token=lambda: "tok"), PROJ)}
    assert all(r.ok for r in rows.values()), [(n, r.got) for n, r in rows.items() if not r.ok]
    assert rows["8"].got == "HOLD:role_usage_unknown" and rows["9"].got == "HELD:role_usage_unknown" and rows["11"].got == "거부(IAM)"


def test_nothing_runs_without_approve(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))
    assert gcp_live.main(["setup"]) == 2 and gcp_live.main(["run"]) == 2 and called == []


@pytest.mark.parametrize("cmd", ["setup", "check", "run", "teardown"])
def test_nothing_runs_without_the_allow_flag(monkeypatch, cmd):
    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))
    monkeypatch.delenv("SERVER_GUARD_ALLOW_REAL_GCP", raising=False)
    monkeypatch.setenv("SERVER_GUARD_GCP_PROJECT", PROJ)
    assert gcp_live.main([cmd, "--approve"]) == 3 and called == []


def test_gcloud_errors_do_not_leak_the_project_id(monkeypatch):
    class R:
        returncode, stdout, stderr = 1, "", f"ERROR: (gcloud) projects/{PROJ} denied"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    with pytest.raises(gcp_live.LiveError) as e:
        gcp_live._gcloud(["compute", "disks", "list"], PROJ, what="목록")
    assert PROJ not in str(e.value) and "<PROJECT>" in str(e.value)


def test_mutate_condition_only_opens_sg_names():
    assert gcp_live.MUTATE_CONDITION.count('startsWith("sg-")') == 3
    assert not set(gcp_live.PERMS_MUTATE) & set(gcp_live.PERMS_READ + gcp_live.PERMS_CREATE)
    assert not any(p.startswith("iam.serviceAccounts.delete") or ".delete" in p for p in gcp_live.PERMS_READ + gcp_live.PERMS_CREATE)
    assert not any("setIamPolicy" in p for p in gcp_live.PERMS_READ + gcp_live.PERMS_CREATE + gcp_live.PERMS_MUTATE)


SA_DENIED = ("ERROR: (gcloud.iam.service-accounts.describe) PERMISSION_DENIED: Permission 'iam.serviceAccounts.get' denied on resource "
             "(or it may not exist).\n  reason: IAM_PERMISSION_DENIED")


class FakeGcloud:
    """gcloud 명령을 메모리 세계로 흉내 낸다(setup·teardown이 쓰는 것만). `fail`에 든 명령 조각이 들어간 호출은 권한 오류로, `noop`은
    성공을 돌려주지만 아무것도 하지 않는다(조용한 실패). `die_after`는 그 조각의 호출이 **실행된 뒤** 프로세스가 죽은 것처럼 예외를 낸다."""

    def __init__(self, enabled=("logging.googleapis.com",)):
        self.enabled = set(enabled)
        self.sas: dict[str, str] = {}            # 이메일 → 설명
        self.roles: dict[str, dict] = {}         # 역할 ID → {deleted, description}
        self.bindings: set[tuple[str, str]] = set()
        self.disks: dict[str, dict] = {}         # 이름 → 라벨
        self.instances: dict[str, dict] = {}
        self.snapshots: dict[str, dict] = {}     # 이름 → {sourceDisk, labels}
        self.fail: set[str] = set()
        self.noop: set[str] = set()
        self.die_after: str | None = None
        self.timeout_on: str | None = None
        self.calls: list[str] = []
        self.gone: set[str] = set()              # 지운 서비스 계정 이메일

    def __call__(self, cmd, **kw):
        import subprocess as sp
        a = [c for c in cmd[1:] if not c.startswith("--project=") and c != "--quiet" and c != "--format=json"]
        line = " ".join(a)
        self.calls.append(line)
        if self.timeout_on and self.timeout_on in line:
            raise sp.TimeoutExpired(cmd, kw.get("timeout", 600))
        out = self._do(a, line, sp, cmd)
        if self.die_after and self.die_after in line:
            raise KeyboardInterrupt("프로세스가 여기서 죽었다")
        return out

    def _do(self, a, line, sp, cmd):
        ok = lambda out="": sp.CompletedProcess(cmd, 0, out, "")
        nf = sp.CompletedProcess(cmd, 1, "", "ERROR: NOT_FOUND: was not found")
        api = {"compute": "compute.googleapis.com", "iam": "iam.googleapis.com"}.get(a[0])
        if api and api not in self.enabled:                       # 실제 GCP처럼: 꺼진 API의 명령은 실패한다
            return sp.CompletedProcess(cmd, 1, "", f"ERROR: PERMISSION_DENIED: {api} has not been used in project {PROJ} before or it is "
                                                   "disabled.\n  reason: SERVICE_DISABLED")
        if any(f in line for f in self.fail):
            return sp.CompletedProcess(cmd, 1, "", f"ERROR: PERMISSION_DENIED projects/{PROJ}")
        if any(f in line for f in self.noop):
            return ok()
        opt = lambda k: next((c.split("=", 1)[1] for c in a if c.startswith(k + "=")), "")
        labels = lambda: dict(p.split("=", 1) for p in opt("--labels").split(",") if p)
        if a[:2] == ["config", "get-value"]:
            return ok("me@example.com\n")
        if a[:3] == ["services", "list", "--enabled"]:
            return ok("\n".join(sorted(self.enabled)))
        if a[:2] == ["services", "enable"]:
            self.enabled |= {c for c in a[2:] if not c.startswith("--")}; return ok()
        if a[:2] == ["services", "disable"]:
            self.enabled -= {c for c in a[2:] if not c.startswith("--")}; return ok()
        if a[:3] == ["iam", "service-accounts", "list"]:
            return ok(json.dumps([{"email": e, "description": d} for e, d in self.sas.items()]))
        if a[:2] == ["iam", "service-accounts"]:
            verb, target = a[2], a[3]
            email = target if "@" in target else f"{target}@{PROJ}.iam.gserviceaccount.com"
            if verb == "describe":
                if email in self.gone:                       # 2026-12-16 실제 GCP: 지운 계정은 NOT_FOUND가 아니라 권한 거부로 답했다
                    return sp.CompletedProcess(cmd, 1, "", SA_DENIED)
                return ok(json.dumps({"email": email, "description": self.sas[email]})) if email in self.sas else nf
            if verb == "create":
                self.sas[email] = opt("--description"); self.gone.discard(email); return ok()
            if verb == "delete":
                if email not in self.sas:
                    return nf
                del self.sas[email]; self.gone.add(email); return ok()
            return ok()
        if a[:2] == ["iam", "roles"]:
            verb, r = a[2], a[3]
            if verb == "describe":
                return ok(json.dumps({"name": r, **self.roles[r]})) if r in self.roles else nf
            if verb == "create":
                if r in self.roles:
                    return sp.CompletedProcess(cmd, 1, "", "ERROR: ALREADY_EXISTS")
                self.roles[r] = {"deleted": False, "description": opt("--description")}
            elif verb == "delete":
                self.roles[r]["deleted"] = True
            else:
                raise AssertionError(f"역할 {verb}는 쓰지 않는다")
            return ok()
        if a[:1] == ["projects"]:
            if a[1] == "get-iam-policy":
                by: dict[str, list[str]] = {}
                for m, r in self.bindings:
                    by.setdefault(r, []).append(m)
                return ok(json.dumps({"bindings": [{"role": r, "members": ms} for r, ms in by.items()]}))
            m, r = opt("--member"), opt("--role")
            (self.bindings.add if a[1] == "add-iam-policy-binding" else self.bindings.discard)((m, r)); return ok()
        if a[:3] == ["compute", "disks", "list"]:
            return ok(json.dumps([{"name": k, "labels": v} for k, v in self.disks.items()]))
        if a[:2] == ["compute", "disks"]:
            verb, n = a[2], (a[3] if len(a) > 3 else "")
            if verb == "describe":
                return ok(json.dumps({"name": n, "labels": self.disks[n]})) if n in self.disks else nf
            if verb == "create":
                self.disks[n] = labels(); return ok()
            if verb == "add-labels":
                self.disks[n].update(labels()); return ok()
            if verb == "delete":
                return ok(self.disks.pop(n) and "") if n in self.disks else nf
        if a[:2] == ["compute", "instances"]:
            verb, n = a[2], a[3]
            if verb == "describe":
                return ok(json.dumps({"name": n, "labels": self.instances[n]})) if n in self.instances else nf
            if verb == "create":
                self.instances[n] = labels(); self.disks[gcp_live.VM_BOOT] = {}; return ok()
            if verb == "delete":
                self.instances.pop(n); self.disks.pop(gcp_live.VM_BOOT, None); return ok()
        if a[:2] == ["compute", "snapshots"]:
            verb = a[2]
            if verb == "list":
                return ok(json.dumps([{"name": k, **v} for k, v in self.snapshots.items()]))
            n = a[3]
            if verb == "describe":
                return ok(json.dumps({"name": n, **self.snapshots[n]})) if n in self.snapshots else nf
            if verb == "delete":
                self.snapshots.pop(n, None); return ok()
        raise AssertionError(f"흉내 내지 않은 명령: {line}")


@pytest.fixture
def world(monkeypatch, tmp_path):
    g = FakeGcloud()
    monkeypatch.setattr(gcp_live.subprocess, "run", g)
    return g, str(tmp_path / "state.json")


def _src(disk, zone="asia-northeast3-a"):
    return f"https://x/projects/{PROJ}/zones/{zone}/disks/{disk}"


def _run_id(state):
    return json.loads(open(state).read())["run"]


def _left(left):
    return {k: v for k, v in left.items() if k != "skipped_not_owned" and v}


def test_setup_then_teardown_removes_only_this_run_and_turns_off_only_the_apis_it_enabled(world):
    g, state = world
    g.enabled.add("compute.googleapis.com")                           # 원래 켜져 있던 API
    g.disks["sg-other"] = {"env": "test", "sg-run": "someone"}        # 남의 sg- 자원(이름 접두어만 같음)
    g.snapshots["sg-other-snap"] = {"sourceDisk": _src("sg-other"), "labels": {"sg-run": "someone"}}
    gcp_live.setup(PROJ, state)
    st = json.loads(open(state).read())
    assert PROJ not in json.dumps(st) and st["enabled_apis"] == ["iam.googleapis.com", "iamcredentials.googleapis.com"]
    assert all(r.endswith("_" + st["run"]) for r in st["roles"])      # 역할 ID에 실행 ID
    g.snapshots["sg-snap-aaaa"] = {"sourceDisk": _src("sg-ok"), "labels": {"sg-run": st["run"]}}   # run이 만든 스냅샷(기록 전에 멈춘 경우)
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not _left(left), left
    assert set(g.disks) == {"sg-other"} and set(g.snapshots) == {"sg-other-snap"} and not g.instances and not g.sas
    assert all(r["deleted"] for r in g.roles.values()) and not g.bindings
    assert g.enabled == {"logging.googleapis.com", "compute.googleapis.com"}   # 원래 켜져 있던 Compute는 끄지 않는다


def test_a_snapshot_someone_else_took_from_our_test_disk_is_not_deleted(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.snapshots["backup-of-sg-ok"] = {"sourceDisk": _src("sg-ok"), "labels": {}}           # 우리 디스크에서 남이 뜬 스냅샷
    g.snapshots["sg-snap-other"] = {"sourceDisk": _src("sg-ok"), "labels": {"sg-run": "zzz"}}
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert set(g.snapshots) == {"backup-of-sg-ok", "sg-snap-other"}
    assert left["skipped_not_owned"] == []                            # 발견 단계에서부터 남의 것은 후보로 삼지 않는다


def test_a_recorded_snapshot_whose_run_label_does_not_match_is_not_deleted(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.snapshots["sg-snap-y"] = {"sourceDisk": _src("sg-other-disk"), "labels": {"sg-run": "zzz"}}
    st = json.loads(open(state).read()); st["snapshots"].append("sg-snap-y"); open(state, "w").write(json.dumps(st))
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert "sg-snap-y" in g.snapshots and "snapshot:sg-snap-y" in left["skipped_not_owned"]


def test_a_recorded_role_whose_description_is_not_this_run_is_not_deleted(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    rid = json.loads(open(state).read())["roles"][0]
    g.roles[rid]["description"] = "다른 사람이 고친 설명"
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert g.roles[rid]["deleted"] is False and f"role:{rid}" in left["skipped_not_owned"]


def test_a_state_file_from_another_project_changes_nothing(world, monkeypatch):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.roles["other-proj-role"] = {"deleted": False, "description": ""}
    before = list(g.calls)
    with pytest.raises(gcp_live.LiveError):
        gcp_live.teardown("other-project-1", state, disable_apis=True)
    assert g.calls == before                                          # 상태 파일을 읽고 곧바로 멈춘다(호출 0)


def test_a_deleted_role_with_the_same_id_is_a_clash_not_something_to_revive(world, monkeypatch):
    g, state = world
    monkeypatch.setattr(gcp_live.secrets, "token_hex", lambda n: "abcd1234")
    g.roles["sgGcpRead_abcd1234"] = {"deleted": True, "description": "누군가의 역할"}
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state)
    assert g.roles["sgGcpRead_abcd1234"] == {"deleted": True, "description": "누군가의 역할"}
    assert not any("create" in c and not c.startswith("services") for c in g.calls)   # 충돌 확인에서 멈춘다(무엇도 만들기 전)
    assert not any("undelete" in c or "roles update" in c for c in g.calls)


def test_setup_refuses_when_a_fixed_name_already_exists_and_touches_nothing_of_it(world):
    g, state = world
    g.disks["sg-t1"] = {"env": "prod"}
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state)
    assert not g.sas and not g.roles and g.disks == {"sg-t1": {"env": "prod"}}
    gcp_live.teardown(PROJ, state, disable_apis=True)                 # 켠 API만 되돌리고 남의 디스크는 그대로
    assert g.disks == {"sg-t1": {"env": "prod"}} and "compute.googleapis.com" not in g.enabled


@pytest.mark.parametrize("step", ["disks create sg-ok", "instances create", "service-accounts create sg-role-used",
                                  "roles create sgGcpMutate"])
def test_a_crash_right_after_a_create_still_leaves_it_in_the_record(world, step):
    g, state = world
    g.die_after = step
    with pytest.raises(KeyboardInterrupt):
        gcp_live.setup(PROJ, state)
    g.die_after = None
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not _left(left), left
    assert not g.sas and not g.instances and all(r["deleted"] for r in g.roles.values())
    assert not [d for d, lb in g.disks.items() if lb.get("sg-run")] and "compute.googleapis.com" not in g.enabled


def test_apis_are_recorded_as_ours_only_after_the_enable_call_succeeds(world):
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    st = json.loads(open(state).read())
    assert st["enabled_apis"] == list(gcp_live.APIS) and st["pending_apis"] == []
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not _left(left) and left["unconfirmed_apis"] == [] and not set(gcp_live.APIS) & g.enabled


def test_a_failed_enable_is_not_recorded_as_ours_and_teardown_does_not_turn_it_off(world):
    """K-66: 1/7이 실패한 사이 다른 실행이 같은 API를 켰다. 이 상태 파일로 정리해도 그 API를 끄지 않고, 확인할 이름으로 돌려준다."""
    g, state = world
    g.fail.add("services enable")
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state, read_only=True)
    st = json.loads(open(state).read())
    assert st["enabled_apis"] == [] and st["pending_apis"] == list(gcp_live.APIS)
    g.fail.clear()
    g.enabled |= {"compute.googleapis.com", "iam.googleapis.com"}               # 다른 실행이 켰다
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert left["unconfirmed_apis"] == ["compute.googleapis.com", "iam.googleapis.com"]
    assert not _left({k: v for k, v in left.items() if k != "unconfirmed_apis"})
    assert {"compute.googleapis.com", "iam.googleapis.com"} <= g.enabled
    assert not any(c.startswith("services disable") for c in g.calls)


def test_a_crash_right_after_enable_leaves_the_apis_for_a_person_to_check(world):
    """켜기 직후 멈추면 켜졌는지·누가 켰는지 모르는 상태다. 끄지 않고(남의 것일 수 있다) 이름을 돌려준다 — 켜 둔 API만으로는 요금이 나가지 않는다."""
    g, state = world
    g.die_after = "services enable"
    with pytest.raises(KeyboardInterrupt):
        gcp_live.setup(PROJ, state)
    g.die_after = None
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert left["unconfirmed_apis"] == sorted(gcp_live.APIS) and set(gcp_live.APIS) <= g.enabled


def test_a_failed_enable_with_compute_still_off_reaches_the_check_request(world):
    """K-66 실제 경로: 1/7이 실패해 Compute API가 꺼진 채다. 정리는 Compute 목록을 묻다 멈추지 않고 「확인 필요」까지 가야 한다."""
    g, state = world
    g.enabled.add("iam.googleapis.com")                                        # 하나만 다른 실행이 켰다
    g.fail.add("services enable")
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state, read_only=True)
    g.fail.clear()
    assert "compute.googleapis.com" not in g.enabled
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert left["unconfirmed_apis"] == [] and not _left({k: v for k, v in left.items() if k != "unconfirmed_apis"})
    assert not any(c.startswith("compute ") for c in g.calls)                   # 기록된 디스크가 없으면 Compute를 묻지 않는다


def test_a_read_only_teardown_does_not_need_compute_at_all(world):
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    g.enabled.discard("compute.googleapis.com")                                # 누가 먼저 껐다
    before = len(g.calls)
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not _left(left) and not g.sas
    assert not any(c.startswith("compute ") for c in g.calls[before:])


def test_teardown_still_turns_off_the_confirmed_apis_when_others_are_unconfirmed(world):
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    st = json.loads(open(state).read())
    st["enabled_apis"], st["pending_apis"] = ["iamcredentials.googleapis.com"], ["compute.googleapis.com"]
    open(state, "w").write(json.dumps(st))
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert left["unconfirmed_apis"] == ["compute.googleapis.com"]
    assert "iamcredentials.googleapis.com" not in g.enabled and "compute.googleapis.com" in g.enabled


def test_an_old_state_file_without_pending_apis_still_tears_down(world):
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    st = json.loads(open(state).read()); del st["pending_apis"]
    open(state, "w").write(json.dumps(st))
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not _left(left) and not set(gcp_live.APIS) & g.enabled


def test_main_names_unconfirmed_apis_and_exits_non_zero(world, monkeypatch, capsys):
    g, state = world
    g.fail.add("services enable")
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state, read_only=True)
    g.fail.clear(); g.enabled.add("compute.googleapis.com")
    monkeypatch.setenv(gcp_live.ENV_ALLOW, "1"); monkeypatch.setenv(gcp_live.ENV_PROJECT, PROJ)
    rc = gcp_live.main(["teardown", "--approve", "--state", state, "--disable-apis"])
    out = capsys.readouterr().out
    assert rc == 1 and "확인 필요(끄지 않음): compute.googleapis.com" in out and PROJ not in out


def test_a_resource_in_the_record_but_with_another_run_label_is_not_deleted(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.disks["sg-keep"]["sg-run"] = "other"
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert "sg-keep" in g.disks and left["skipped_not_owned"] == ["disk:sg-keep"] and left["disks"] == ["sg-keep"]
    assert "compute.googleapis.com" in g.enabled


@pytest.mark.parametrize("broken", ["remove-iam-policy-binding", "roles delete", "projects get-iam-policy"])
def test_iam_cleanup_failure_is_not_success_and_apis_stay_on(world, broken):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.fail.add(broken)
    with pytest.raises(gcp_live.LiveError):
        gcp_live.teardown(PROJ, state, disable_apis=True)
    assert "iam.googleapis.com" in g.enabled


@pytest.mark.parametrize("silent", ["roles delete", "remove-iam-policy-binding", "service-accounts delete", "disks delete", "snapshots delete"])
def test_a_delete_that_reports_success_but_leaves_the_thing_is_counted_as_remaining(world, silent):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.snapshots["sg-snap-x"] = {"sourceDisk": _src("sg-ok"), "labels": {"sg-run": _run_id(state)}}
    st = json.loads(open(state).read()); st["snapshots"].append("sg-snap-x"); open(state, "w").write(json.dumps(st))
    g.noop.add(silent)
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert _left(left), left
    assert "iam.googleapis.com" in g.enabled


def test_a_lookup_error_is_not_read_as_absent(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.fail.add("disks describe")
    with pytest.raises(gcp_live.LiveError):
        gcp_live.teardown(PROJ, state)
    assert "sg-ok" in g.disks


def test_a_gcloud_timeout_does_not_print_the_project_or_account(world, capsys, monkeypatch):
    g, state = world
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    g.timeout_on = "services list"
    assert gcp_live.main(["setup", "--approve", "--state", state]) == 3
    out = capsys.readouterr()
    assert PROJ not in out.out + out.err and "me@example.com" not in out.out + out.err and "시간 초과" in out.out


def test_setup_refuses_to_overwrite_an_unfinished_state(world):
    g, state = world
    open(state, "w").write("{}")
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state)
    assert g.calls == []


@pytest.mark.parametrize("cmd", ["setup", "run", "teardown"])
def test_state_file_is_required(monkeypatch, cmd):
    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    assert gcp_live.main([cmd, "--approve"]) == 3 and called == []


def test_teardown_finds_an_unrecorded_disk_of_this_run_by_its_label(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    run = _run_id(state)
    g.disks["sg-restore-zz"] = {"env": "test", "sg-restore-check": "true", "sg-run": run}   # 기록 전에 죽은 복원 검사 디스크
    g.disks["sg-restore-other"] = {"env": "test", "sg-restore-check": "true", "sg-run": "other"}
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert "sg-restore-zz" not in g.disks and "sg-restore-other" in g.disks and not _left(left)


def test_dynamic_discovery_takes_only_restore_check_disks_of_this_run(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    run = _run_id(state)
    g.disks["sg-someone-data"] = {"env": "test", "sg-run": run}                            # 실행 라벨만 같은 다른 디스크
    g.disks["sg-restore-nomark"] = {"env": "test", "sg-run": run}                          # 복원 표시 없음
    g.disks["data-disk"] = {"sg-restore-check": "true", "sg-run": run}                     # 이름이 복원 검사 형식이 아님
    gcp_live.teardown(PROJ, state, disable_apis=True)
    assert {"sg-someone-data", "sg-restore-nomark", "data-disk"} <= set(g.disks)


@pytest.mark.parametrize("swap_after", ["stop", "first_get"])
def test_the_vm_is_rechecked_right_before_stop_and_before_start(monkeypatch, swap_after):
    monkeypatch.setattr(gcp_live.time, "sleep", lambda s: None)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    fake = _owned_fixture("r1")
    seen = {"gets": 0}

    def transport(method, url, body, token, timeout):
        import copy
        status, data = fake(method, url, body, token, timeout)
        res = (status, copy.deepcopy(data))                   # 응답은 그 순간의 사본이다(가짜가 같은 dict를 돌려주면 「확인 뒤 교체」를 재현하지 못한다)
        if method == "GET" and url.endswith("/instances/sg-vm"):
            seen["gets"] += 1
            if swap_after == "first_get" and seen["gets"] == 1:
                fake.instances["sg-vm"]["labels"]["sg-run"] = "someone-else"         # 첫 확인 뒤 교체됨
        if method == "POST" and url.endswith("/instances/sg-vm/stop") and swap_after == "stop":
            fake.instances["sg-vm"]["labels"]["sg-run"] = "someone-else"             # 중지 뒤 교체됨
        return res
    cloud = GcpCloud(config_from_env(PROJ), transport=transport, token=lambda: "tok")
    rows = {r.name.split()[0]: r for r in gcp_live.run(cloud, PROJ, "r1")}
    assert "소유권 불일치" in rows["10"].got
    if swap_after == "first_get":
        assert fake.instances["sg-vm"]["status"] == "RUNNING"                            # 교체된 VM은 멈추지 않는다
    else:
        assert fake.instances["sg-vm"]["status"] == "TERMINATED"                         # 교체된 VM은 시작하지 않는다


# ---- 읽기 전용 준비(`setup --read-only`, #332): `check` 준비만 하고 요금이 나가는 자원·쓰기 권한은 만들지 않는다 ------------------------
def _calls_with(g, *parts):
    return [c for c in g.calls if all(p in c for p in parts)]


def test_read_only_setup_makes_only_the_tester_the_read_role_its_binding_and_the_impersonation_grant(world):
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    st = json.loads(open(state).read())
    tester, read_role = gcp_live._sa(gcp_live.TESTER, PROJ), f"{gcp_live.ROLE_READ}_{st['run']}"
    assert set(g.sas) == {tester}                                              # 시험 서비스 계정 2개는 만들지 않는다
    assert set(g.roles) == {read_role}                                         # 만들기·삭제·중지·시작 역할은 만들지 않는다
    assert g.bindings == {(f"serviceAccount:{tester}", f"projects/{PROJ}/roles/{read_role}")}
    assert not g.disks and not g.instances and not g.snapshots                  # 요금이 나가는 자원 0개
    assert {"compute.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com"} <= g.enabled
    assert _calls_with(g, "serviceAccountTokenCreator")                         # 가장 권한은 준다
    assert not _calls_with(g, "compute disks create") and not _calls_with(g, "compute instances create")
    assert st["read_only"] is True and PROJ not in json.dumps(st)              # 상태 파일에 읽기 전용 표시, 프로젝트 ID는 없음


def test_read_only_setup_then_teardown_leaves_nothing_and_turns_off_only_the_apis_it_enabled(world):
    g, state = world
    g.enabled.add("compute.googleapis.com")                                    # 원래 켜져 있던 API
    gcp_live.setup(PROJ, state, read_only=True)
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not _left(left), left
    assert not g.sas and not g.bindings and all(r["deleted"] for r in g.roles.values())
    assert g.enabled == {"logging.googleapis.com", "compute.googleapis.com"}


@pytest.mark.parametrize("broken", ["still_listed", "list_fails"])
def test_a_denied_service_account_is_not_read_as_deleted_unless_the_list_says_so(world, monkeypatch, broken):
    """PERMISSION_DENIED만으로는 「지워짐」이 아니다: 목록에 남아 있거나 목록을 못 읽으면 멈추고 API도 끄지 않는다."""
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    real = g._do

    def denied(a, line, sp, cmd):
        if line.startswith("iam service-accounts describe"):
            return sp.CompletedProcess(cmd, 1, "", SA_DENIED)
        if broken == "list_fails" and line == "iam service-accounts list":
            return sp.CompletedProcess(cmd, 1, "", SA_DENIED)
        return real(a, line, sp, cmd)

    monkeypatch.setattr(g, "_do", denied)
    with pytest.raises(gcp_live.LiveError):
        gcp_live.teardown(PROJ, state, disable_apis=True)
    assert g.sas and not any(c.startswith(("services disable", "iam service-accounts delete")) for c in g.calls)


def test_teardown_can_be_run_again_with_disable_apis_after_the_account_is_gone(world):
    """실제 절차(3절 ④ 확인 뒤 `--disable-apis`로 다시 실행)와 같은 순서."""
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    assert not _left(gcp_live.teardown(PROJ, state))
    assert "iam.googleapis.com" in g.enabled
    assert not _left(gcp_live.teardown(PROJ, state, disable_apis=True))
    assert g.enabled == {"logging.googleapis.com"}


def test_setup_can_start_again_in_a_project_where_the_tester_account_was_deleted(world):
    """지운 적 있는 이름은 조회가 NOT_FOUND가 아니라 권한 거부로 온다 — 충돌 확인(2/7)에서 멈추면 안 된다(#332 소유자 재현)."""
    g, state = world
    g.gone.add(f"{gcp_live.TESTER}@{PROJ}.iam.gserviceaccount.com")
    gcp_live.setup(PROJ, state, read_only=True)
    assert len(g.sas) == 1 and g.bindings


def test_read_only_setup_does_not_stop_for_or_touch_full_setup_names_it_does_not_make(world):
    g, state = world
    g.disks["sg-t1"] = {"env": "test"}                                         # 전체 setup의 고정 이름 — 읽기 전용 준비는 디스크를 건드리지 않는다
    gcp_live.setup(PROJ, state, read_only=True)
    gcp_live.teardown(PROJ, state, disable_apis=True)
    assert g.disks == {"sg-t1": {"env": "test"}}


def test_read_only_setup_refuses_when_the_tester_account_already_exists_and_makes_no_role_or_binding(world):
    g, state = world
    tester = gcp_live._sa(gcp_live.TESTER, PROJ)
    g.sas[tester] = "someone-elses"
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state, read_only=True)
    assert g.sas == {tester: "someone-elses"} and not g.roles and not g.bindings


def test_run_refuses_a_state_from_a_read_only_setup_without_calling_anything_more(world, monkeypatch):
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    before = len(g.calls)
    assert gcp_live.main(["run", "--approve", "--state", state]) == 3
    assert len(g.calls) == before


@pytest.mark.parametrize("cmd", ["check", "run", "teardown"])
def test_the_read_only_flag_is_only_for_setup(monkeypatch, cmd):
    called = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: called.append(a))
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    assert gcp_live.main([cmd, "--approve", "--read-only", "--state", "x.json"]) == 3 and called == []


def test_main_passes_the_read_only_flag_to_setup_and_defaults_to_the_full_setup(monkeypatch, tmp_path):
    got = []
    monkeypatch.setattr(gcp_live, "setup", lambda project, state, **kw: got.append(kw))
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    state = str(tmp_path / "s.json")
    assert gcp_live.main(["setup", "--approve", "--read-only", "--state", state]) == 0
    assert gcp_live.main(["setup", "--approve", "--state", state]) == 0
    assert got == [{"read_only": True}, {"read_only": False}]


def test_read_only_setup_progress_lines_describe_only_what_it_really_makes(world, capsys):
    # 소유자 승인이 `check` 준비까지라, 진행 로그가 쓰기 권한을 만드는 것처럼 보이면 실행자가 오해한다(#349 리뷰)
    g, state = world
    gcp_live.setup(PROJ, state, read_only=True)
    out = capsys.readouterr().out
    step4 = next(line for line in out.splitlines() if line.startswith("4/7"))
    step5 = next(line for line in out.splitlines() if line.startswith("5/7"))
    assert "1개" in step4 and "3개" not in step4 and "삭제" not in step4
    assert "삭제" not in step5 and "조건부" not in step5


def test_full_setup_progress_lines_still_describe_all_three_roles_and_the_conditional_binding(world, capsys):
    g, state = world
    gcp_live.setup(PROJ, state)
    out = capsys.readouterr().out
    assert any(line.startswith("4/7") and "3개" in line for line in out.splitlines())
    assert any(line.startswith("5/7") and "조건부" in line for line in out.splitlines())
