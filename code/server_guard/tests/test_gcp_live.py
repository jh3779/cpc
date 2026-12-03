"""GCP 실행 시험기 — 실제 GCP 없이 가짜 전송으로 **실행 시험의 시나리오 10개를 그대로 리허설**하고, 승인·가드가 없으면 아무것도 부르지 않는지 확인한다."""
from __future__ import annotations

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


def _fake_gcloud(monkeypatch, left_after: dict):
    seen: list[str] = []

    def fake(args, project, *, ok_codes=(0,), what):
        seen.append(" ".join(args[:3]))
        if args[:2] == ["services", "disable"] and any(state["disabled"] for state in [STATE]):
            raise AssertionError
        if args[:2] == ["services", "disable"]:
            STATE["disabled"] = True
        if args[-1:] and "list" in args and STATE["disabled"]:
            raise gcp_live.LiveError("SERVICE_DISABLED")
        return ""
    STATE = {"disabled": False}
    monkeypatch.setattr(gcp_live, "_gcloud", fake)
    calls = {"n": 0}

    def fake_left(project):
        calls["n"] += 1
        if STATE["disabled"]:
            raise gcp_live.LiveError("SERVICE_DISABLED")
        return {"instances": [], "disks": [], "snapshots": [], "service_accounts": []} if calls["n"] > 1 else left_after
    monkeypatch.setattr(gcp_live, "leftovers", fake_left)
    return seen, STATE


def test_teardown_verifies_before_disabling_apis(monkeypatch):
    seen, state = _fake_gcloud(monkeypatch, {"instances": ["sg-vm"], "disks": [], "snapshots": [], "service_accounts": ["sg-gcp-tester"]})
    left = gcp_live.teardown(PROJ, disable_apis=True)
    assert not any(left.values()) and state["disabled"] and seen[-1].startswith("services disable")


def test_teardown_keeps_apis_on_when_something_is_left(monkeypatch):
    seen, state = _fake_gcloud(monkeypatch, {"instances": [], "disks": [], "snapshots": [], "service_accounts": []})
    monkeypatch.setattr(gcp_live, "leftovers", lambda project: {"instances": [], "disks": ["sg-stuck"], "snapshots": [], "service_accounts": []})
    left = gcp_live.teardown(PROJ, disable_apis=True)
    assert left["disks"] == ["sg-stuck"] and not state["disabled"]
