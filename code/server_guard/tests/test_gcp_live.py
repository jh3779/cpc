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
    assert "sg-ok" not in fake.disks and "sg-att" in fake.disks and "sg-t1" in fake.disks and "sg-keep" in fake.disks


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


class FakeGcloud:
    """gcloud 명령을 메모리 세계로 흉내 낸다(setup·teardown이 쓰는 것만). `fail`에 든 명령 조각이 들어간 호출은 권한 오류로 실패한다."""

    def __init__(self, enabled=("logging.googleapis.com",)):
        self.enabled = set(enabled)
        self.sas: dict[str, str] = {}            # 이메일 → 설명
        self.roles: dict[str, bool] = {}         # 역할 ID → 삭제 상태
        self.bindings: set[tuple[str, str]] = set()
        self.disks: dict[str, dict] = {}         # 이름 → 라벨
        self.instances: dict[str, dict] = {}
        self.snapshots: dict[str, str] = {}      # 이름 → 원본 디스크 URL
        self.fail: set[str] = set()
        self.noop: set[str] = set()              # 성공을 돌려주지만 아무 일도 하지 않는 명령(조용한 실패)
        self.calls: list[str] = []

    def __call__(self, cmd, **kw):
        import subprocess as sp
        a = [c for c in cmd[1:] if not c.startswith("--project=") and c != "--quiet"]
        line = " ".join(a)
        self.calls.append(line)
        ok = lambda out="": sp.CompletedProcess(cmd, 0, out, "")
        nf = sp.CompletedProcess(cmd, 1, "", "ERROR: NOT_FOUND: was not found")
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
        if a[:2] == ["iam", "service-accounts"]:
            verb, target = a[2], a[3]
            email = target if "@" in target else f"{target}@{PROJ}.iam.gserviceaccount.com"
            if verb == "describe":
                return ok(json.dumps({"email": email, "description": self.sas[email]})) if email in self.sas else nf
            if verb == "create":
                self.sas[email] = opt("--description"); return ok()
            if verb == "delete":
                return ok(self.sas.pop(email) and "") if email in self.sas else nf
            return ok()
        if a[:2] == ["iam", "roles"]:
            verb, r = a[2], a[3]
            if verb == "describe":
                return ok(json.dumps({"name": r, "deleted": self.roles[r]})) if r in self.roles else nf
            if verb == "create":
                self.roles[r] = False
            elif verb == "undelete":
                self.roles[r] = False
            elif verb == "delete":
                self.roles[r] = True
            return ok()
        if a[:1] == ["projects"]:
            if a[1] == "get-iam-policy":
                by: dict[str, list[str]] = {}
                for m, r in self.bindings:
                    by.setdefault(r, []).append(m)
                return ok(json.dumps({"bindings": [{"role": r, "members": ms} for r, ms in by.items()]}))
            m, r = opt("--member"), opt("--role")
            (self.bindings.add if a[1] == "add-iam-policy-binding" else self.bindings.discard)((m, r)); return ok()
        if a[:2] == ["compute", "disks"]:
            verb, n = a[2], (a[3] if len(a) > 3 else "")
            if verb == "describe":
                return ok(json.dumps({"name": n, "labels": self.disks[n]})) if n in self.disks else nf
            if verb == "create":
                self.disks[n] = labels(); return ok()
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
                return ok(json.dumps([{"name": k, "sourceDisk": v} for k, v in self.snapshots.items()]))
            n = a[3]
            if verb == "describe":
                return ok(json.dumps({"name": n})) if n in self.snapshots else nf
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


def test_setup_then_teardown_removes_only_this_run_and_turns_off_only_the_apis_it_enabled(world):
    g, state = world
    g.enabled.add("compute.googleapis.com")                           # 원래 켜져 있던 API
    g.disks["sg-other"] = {"env": "test", "sg-run": "someone"}        # 남의 sg- 자원(이름 접두어만 같음)
    g.snapshots["sg-other-snap"] = _src("sg-other")
    gcp_live.setup(PROJ, state)
    st = json.loads(open(state).read())
    assert PROJ not in json.dumps(st) and st["enabled_apis"] == ["iam.googleapis.com", "iamcredentials.googleapis.com"]
    g.snapshots["sg-snap-aaaa"] = _src("sg-ok")                       # run이 만든 스냅샷(기록 전에 멈춘 경우)
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert not any(v for k, v in left.items() if k != "skipped_not_owned"), left
    assert set(g.disks) == {"sg-other"} and set(g.snapshots) == {"sg-other-snap"} and not g.instances and not g.sas
    assert all(g.roles.values()) and not g.bindings
    assert g.enabled == {"logging.googleapis.com", "compute.googleapis.com"}   # 원래 켜져 있던 Compute는 끄지 않는다


def test_setup_refuses_when_a_fixed_name_already_exists_and_touches_nothing_of_it(world):
    g, state = world
    g.disks["sg-t1"] = {"env": "prod"}
    with pytest.raises(gcp_live.LiveError):
        gcp_live.setup(PROJ, state)
    assert not g.sas and not g.roles and g.disks == {"sg-t1": {"env": "prod"}}
    gcp_live.teardown(PROJ, state, disable_apis=True)                 # 켠 API만 되돌리고 남의 디스크는 그대로
    assert g.disks == {"sg-t1": {"env": "prod"}} and "compute.googleapis.com" not in g.enabled


def test_a_resource_in_the_record_but_with_another_run_label_is_not_deleted(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.disks["sg-keep"]["sg-run"] = "other"                            # 기록과 라벨이 어긋나면 지우지 않는다
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert "sg-keep" in g.disks and left["skipped_not_owned"] == ["disk:sg-keep"] and left["disks"] == ["sg-keep"]
    assert "compute.googleapis.com" in g.enabled                       # 남은 것이 있으면 API를 끄지 않는다


@pytest.mark.parametrize("broken", ["remove-iam-policy-binding", "roles delete", "projects get-iam-policy"])
def test_iam_cleanup_failure_is_not_success_and_apis_stay_on(world, broken):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.fail.add(broken)
    with pytest.raises(gcp_live.LiveError):
        gcp_live.teardown(PROJ, state, disable_apis=True)
    assert "iam.googleapis.com" in g.enabled


def test_a_lookup_error_is_not_read_as_absent(world):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.fail.add("disks describe")
    with pytest.raises(gcp_live.LiveError):
        gcp_live.teardown(PROJ, state)
    assert "sg-ok" in g.disks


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


@pytest.mark.parametrize("silent", ["roles delete", "remove-iam-policy-binding", "service-accounts delete", "disks delete"])
def test_a_delete_that_reports_success_but_leaves_the_thing_is_counted_as_remaining(world, silent):
    g, state = world
    gcp_live.setup(PROJ, state)
    g.noop.add(silent)
    left = gcp_live.teardown(PROJ, state, disable_apis=True)
    assert any(v for k, v in left.items() if k != "skipped_not_owned"), left
    assert "iam.googleapis.com" in g.enabled                           # 남은 것이 있으면 API를 끄지 않는다
