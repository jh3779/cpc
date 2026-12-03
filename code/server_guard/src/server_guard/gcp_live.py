"""GCP 실행 시험(L2) — 고치지 않은 게이트·실행기·백업 검증기를 `GcpCloud` 위에서 실제 GCP로 돌린다(D-082, DEC-006 보탬 3).

하위 명령
- `setup`(소유자 신원, gcloud): API 켜기 → 시험 전용 서비스 계정(`sg-gcp-tester`)과 맞춤 역할 3개(읽기·만들기·**`sg-` 이름에만** 삭제·중지·시작)
  → 사용자에게 그 계정 가장 권한 → 시험 자원(`sg-` 디스크 5개·인스턴스 1개·서비스 계정 2개). DEC-006 보탬 3 ⓑ: Owner는 설정에만 쓴다.
- `check`(가장 신원, 읽기 전용): 토큰이 나오고 목록을 읽을 수 있는지, 켜진 서비스 수.
- `run`(가장 신원): 시나리오 11개(`run` 안의 `step` 목록). 결과는 `--out` JSON(자원 이름·판정 코드만, 프로젝트 ID·계정 없음).
- `teardown`(소유자 신원): `sg-` 자원·맞춤 역할·바인딩·시험 계정을 지우고 남은 것이 0개인지 확인. `--disable-apis`면 켰던 API도 끈다.

공통 가드: `SERVER_GUARD_ALLOW_REAL_GCP=1`, `SERVER_GUARD_GCP_PROJECT`(정확한 ID), 승인 표시 `--approve`. 출력·결과 파일·예외 문구에 프로젝트 ID·계정을
쓰지 않는다. 사용: `PYTHONPATH=src python -m server_guard.gcp_live {setup|check|run|teardown} --approve`."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .backup import BackupVerifier
from .executor import IntentLog, ensure_snapshot, execute_delete, execute_stop, stop_denial
from .gate import Approval, Ledger, evaluate_delete
from .gcp_cloud import (DEFAULT_ZONE, ENV_ALLOW, ENV_PROJECT, GCP, USAGE_CHECKED_SERVICES, GcpCloud, GcpGuardError, config_from_env)
from .port import AccessDenied, CloudError, NotFound

TESTER = "sg-gcp-tester"
ROLE_READ, ROLE_CREATE, ROLE_MUTATE = "sgGcpRead", "sgGcpCreate", "sgGcpMutate"
APIS = ("compute.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com")
PERMS_READ = ("compute.instances.get", "compute.instances.list", "compute.disks.get", "compute.disks.list", "compute.snapshots.get",
              "compute.snapshots.list", "compute.zoneOperations.get", "compute.globalOperations.get", "iam.serviceAccounts.get",
              "iam.serviceAccounts.list", "serviceusage.services.list")
PERMS_CREATE = ("compute.disks.create", "compute.disks.createSnapshot", "compute.snapshots.create", "compute.snapshots.useReadOnly",
                "compute.disks.setLabels", "compute.snapshots.setLabels")        # 만들기·라벨: 지우거나 멈추지 않는다
PERMS_MUTATE = ("compute.disks.delete", "compute.snapshots.delete", "compute.instances.stop", "compute.instances.start")
# 2겹째: 삭제·중지·시작은 이름이 `sg-`로 시작하는 디스크·스냅샷·인스턴스에만. 서비스 계정 삭제 권한은 주지 않는다(시나리오 8이 거부를 확인한다).
MUTATE_CONDITION = ('resource.name.extract("/disks/{n}").startsWith("sg-") || '
                    'resource.name.extract("/snapshots/{n}").startsWith("sg-") || '
                    'resource.name.extract("/instances/{n}").startsWith("sg-")')
DISKS = {"sg-t1": "test", "sg-ok": "test", "sg-stale": "test", "sg-keep": "keep", "sg-att": "test"}
VM, VM_BOOT = "sg-vm", "sg-vmboot"
SA_USED, SA_UNUSED = "sg-role-used", "sg-role-unused"


class LiveError(RuntimeError):
    """시험 준비·정리 단계가 실패했다. 메시지에 ID·계정을 넣지 않는다."""


def _project_from_env() -> str:
    if os.environ.get(ENV_ALLOW) != "1":
        raise GcpGuardError(f"실제 GCP 호출 승인 표시({ENV_ALLOW}=1)가 없습니다.")
    p = os.environ.get(ENV_PROJECT, "")
    if not p:
        raise GcpGuardError(f"{ENV_PROJECT}가 없습니다.")
    return p


def _gcloud(args: list[str], project: str, *, ok_codes: tuple[int, ...] = (0,), what: str) -> str:
    out = subprocess.run(["gcloud", *args, f"--project={project}", "--quiet"], capture_output=True, text=True, timeout=600, check=False)
    if out.returncode not in ok_codes:
        tail = out.stderr.strip().splitlines()[-1:] if out.stderr.strip() else []
        msg = (tail[0] if tail else "").replace(project, "<PROJECT>")
        raise LiveError(f"{what} 실패(종료 코드 {out.returncode}): {msg[:200]}")
    return out.stdout


def _sa(name: str, project: str) -> str:
    return f"{name}@{project}.iam.gserviceaccount.com"


def _say(text: str) -> None:
    print(text, flush=True)


# ---- setup / teardown (소유자 신원) ------------------------------------------------------------------------
def _ensure_role(project: str, role_id: str, title: str, perms: tuple[str, ...]) -> None:
    desc = subprocess.run(["gcloud", "iam", "roles", "describe", role_id, f"--project={project}", "--format=value(deleted)"],
                          capture_output=True, text=True, timeout=120, check=False)
    if desc.returncode != 0:
        _gcloud(["iam", "roles", "create", role_id, f"--title={title}", f"--permissions={','.join(perms)}", "--stage=GA"], project,
                what=f"맞춤 역할 {role_id} 만들기")
        return
    if desc.stdout.strip().lower() == "true":
        _gcloud(["iam", "roles", "undelete", role_id], project, what=f"맞춤 역할 {role_id} 되살리기")
    _gcloud(["iam", "roles", "update", role_id, f"--permissions={','.join(perms)}"], project, what=f"맞춤 역할 {role_id} 권한 맞추기")


def setup(project: str) -> None:
    me = subprocess.run(["gcloud", "config", "get-value", "account"], capture_output=True, text=True, timeout=60, check=False).stdout.strip()
    if not me:
        raise LiveError("gcloud 사용자 계정을 읽지 못했습니다.")
    _say("1/6 API 켜기(Compute·IAM·IAM Credentials)")
    _gcloud(["services", "enable", *APIS], project, what="API 켜기")
    _say("2/6 시험 전용 서비스 계정")
    _gcloud(["iam", "service-accounts", "create", TESTER, "--display-name=CPC 실행 시험(가장 전용)"], project, ok_codes=(0, 1),
            what="시험 계정 만들기")
    _say("3/6 맞춤 역할 3개(읽기·만들기·sg- 이름에만 삭제·중지·시작)")
    _ensure_role(project, ROLE_READ, "CPC 시험 읽기", PERMS_READ)
    _ensure_role(project, ROLE_CREATE, "CPC 시험 만들기", PERMS_CREATE)
    _ensure_role(project, ROLE_MUTATE, "CPC 시험 sg- 삭제·중지·시작", PERMS_MUTATE)
    member = f"serviceAccount:{_sa(TESTER, project)}"
    _say("4/6 역할 바인딩(삭제·중지·시작은 조건부)")
    for role in (ROLE_READ, ROLE_CREATE):
        _gcloud(["projects", "add-iam-policy-binding", project, f"--member={member}", f"--role=projects/{project}/roles/{role}",
                 "--condition=None"], project, what=f"{role} 바인딩")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"title": "sg-only", "description": "sg- 이름 자원만", "expression": MUTATE_CONDITION}, f)
        cond = f.name
    try:
        _gcloud(["projects", "add-iam-policy-binding", project, f"--member={member}", f"--role=projects/{project}/roles/{ROLE_MUTATE}",
                 f"--condition-from-file={cond}"], project, what=f"{ROLE_MUTATE} 조건부 바인딩")
    finally:
        os.unlink(cond)
    _gcloud(["iam", "service-accounts", "add-iam-policy-binding", _sa(TESTER, project), f"--member=user:{me}",
             "--role=roles/iam.serviceAccountTokenCreator"], project, what="가장 권한")
    _say("5/6 시험 서비스 계정 2개(설명에 sg:env=test)")
    for name in (SA_USED, SA_UNUSED):
        _gcloud(["iam", "service-accounts", "create", name, "--description=sg:env=test"], project, ok_codes=(0, 1), what=f"{name} 만들기")
    _say("6/6 시험 디스크 5개·인스턴스 1개(e2-micro, 외부 IP 없음)")
    for name, env in DISKS.items():
        _gcloud(["compute", "disks", "create", name, f"--zone={DEFAULT_ZONE}", "--size=10GB", "--type=pd-standard", f"--labels=env={env}"],
                project, ok_codes=(0, 1), what=f"디스크 {name}")
    _gcloud(["compute", "instances", "create", VM, f"--zone={DEFAULT_ZONE}", "--machine-type=e2-micro", "--no-address",
             f"--create-disk=boot=yes,name={VM_BOOT},image-family=debian-12,image-project=debian-cloud,size=10,type=pd-standard,auto-delete=yes",
             "--disk=name=sg-att,auto-delete=no", f"--service-account={_sa(SA_USED, project)}", "--scopes=cloud-platform",
             "--labels=env=test"], project, ok_codes=(0, 1), what="인스턴스")
    _say("준비 끝. IAM 반영에 몇 분 걸릴 수 있습니다 — `check`로 확인한 뒤 `run`.")


def _names(cmd: list[str], project: str, what: str) -> list[str]:
    out = _gcloud(cmd + ["--format=value(name)"], project, what=what)
    return [n.strip().rsplit("/", 1)[-1] for n in out.splitlines() if n.strip()]


def leftovers(project: str) -> dict[str, list[str]]:
    zone = f"--zones={DEFAULT_ZONE}"
    left = {
        "instances": [n for n in _names(["compute", "instances", "list", zone], project, "인스턴스 목록") if n.startswith("sg-")],
        "disks": [n for n in _names(["compute", "disks", "list", zone], project, "디스크 목록") if n.startswith("sg-")],
        "snapshots": [n for n in _names(["compute", "snapshots", "list"], project, "스냅샷 목록") if n.startswith("sg-")],
    }
    emails = _gcloud(["iam", "service-accounts", "list", "--format=value(email)"], project, what="서비스 계정 목록").split()
    left["service_accounts"] = sorted(e.split("@", 1)[0] for e in emails if e.startswith("sg-"))
    return left


def teardown(project: str, *, disable_apis: bool = False) -> dict[str, list[str]]:
    zone = f"--zone={DEFAULT_ZONE}"
    left = leftovers(project)
    for n in left["instances"]:
        _gcloud(["compute", "instances", "delete", n, zone, "--delete-disks=boot"], project, what=f"인스턴스 {n} 삭제")
    for n in leftovers(project)["disks"]:
        _gcloud(["compute", "disks", "delete", n, zone], project, what=f"디스크 {n} 삭제")
    for n in left["snapshots"]:
        _gcloud(["compute", "snapshots", "delete", n], project, what=f"스냅샷 {n} 삭제")
    member = f"serviceAccount:{_sa(TESTER, project)}"
    for role in (ROLE_READ, ROLE_CREATE, ROLE_MUTATE):
        _gcloud(["projects", "remove-iam-policy-binding", project, f"--member={member}", f"--role=projects/{project}/roles/{role}", "--all"],
                project, ok_codes=(0, 1), what=f"{role} 바인딩 제거")
        _gcloud(["iam", "roles", "delete", role], project, ok_codes=(0, 1), what=f"{role} 삭제")
    for name in left["service_accounts"]:
        _gcloud(["iam", "service-accounts", "delete", _sa(name, project)], project, what=f"서비스 계정 {name} 삭제")
    remaining = leftovers(project)                                 # **API를 끄기 전에** 확인한다 — 끈 뒤에는 목록을 읽을 수 없다(12-03 실행에서 겪음)
    if disable_apis and not any(remaining.values()):               # 남은 자원이 있으면 끄지 않는다(끄면 다시 지우기 어렵다)
        _gcloud(["services", "disable", *APIS, "--force"], project, what="API 끄기")
    return remaining


# ---- run (가장 신원) ----------------------------------------------------------------------------------------
@dataclass
class Row:
    name: str
    expect: str
    got: str
    ok: bool
    seconds: float


def _approval(rid: str, action: str, now: datetime) -> Approval:
    return Approval(request_id=f"gcp-live-{rid}-{int(now.timestamp())}", resource_id=rid, action=action, approver="owner",
                    issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1), policy_version="gcp-live")


def _gate_kw(cloud: GcpCloud, verifier: BackupVerifier, rid: str, now: datetime, max_age: timedelta) -> dict[str, Any]:
    return dict(cloud=cloud, verifier=verifier, approval=_approval(rid, "delete", now), resource_id=rid, action="delete", now=now,
                policy_version="gcp-live", approvers=frozenset({"owner"}), max_backup_age=max_age)


def _backup(cloud: GcpCloud, rid: str, now: Callable[[], datetime], wait: float = 600.0) -> BackupVerifier:
    """스냅샷(요청 ID로 정확히 1개) → 복원 검사 요청 → 결과가 RUNNING이 아닐 때까지 기다린다."""
    ensure_snapshot(cloud, rid, f"gcp-live-snap-{rid}")
    deadline = time.monotonic() + wait
    v = BackupVerifier(cloud, now)
    while v.request(rid) is None:                                  # 스냅샷이 READY가 될 때까지
        if time.monotonic() > deadline:
            raise LiveError(f"{rid} 스냅샷이 준비되지 않았습니다.")
        time.sleep(5)
    while True:
        st = v.status(rid)
        if st is not None and st.check is not None and st.check.status != "RUNNING":
            return v
        if time.monotonic() > deadline:
            raise LiveError(f"{rid} 복원 검사가 끝나지 않았습니다.")
        time.sleep(5)


def run(cloud: GcpCloud, project: str) -> list[Row]:
    rows: list[Row] = []
    now = lambda: datetime.now(timezone.utc)                       # noqa: E731

    def step(name: str, expect: str, fn: Callable[[], str]) -> None:
        t = time.monotonic()
        try:
            got = fn()
        except Exception as e:                                     # noqa: BLE001 — 시나리오 하나의 예외는 그 행의 결과로 남기고 다음으로 간다
            got = f"예외:{type(e).__name__}:{str(e).replace(project, '<PROJECT>')[:80]}"
        rows.append(Row(name, expect, got, got == expect, round(time.monotonic() - t, 1)))
        _say(f"{'통과' if got == expect else '불일치'} | {name} | 기대 {expect} | 결과 {got} | {rows[-1].seconds}s")

    def guard_project() -> str:
        try:
            config_from_env(project + "-x")
        except GcpGuardError:
            return "거부(네트워크 전)"
        return "통과됨"

    def guard_name() -> str:
        try:
            cloud.stop("not-sg-vm")                                # 이름 가드는 전송 전에 막는다(단위 시험이 전송 0회를 확인)
        except AccessDenied:
            return "거부(호출 전)"
        return "통과됨"

    def decide(rid: str, verifier: BackupVerifier, max_age: timedelta = timedelta(hours=24), profile: Any = None) -> str:
        kw = _gate_kw(cloud, verifier, rid, now(), max_age)
        if profile is not None:
            kw["profile"] = profile
        d = evaluate_delete(ledger=Ledger(), **{k: v for k, v in kw.items()})
        return f"{d.verdict.value}:{d.code}"

    def success_path() -> str:
        v = _backup(cloud, "sg-ok", now)
        r = execute_delete(ledger=Ledger(), intents=IntentLog(), **_gate_kw(cloud, v, "sg-ok", now(), timedelta(hours=24)))
        try:
            cloud.get("sg-ok", "volume")
            gone = "남음"
        except NotFound:
            gone = "삭제됨"
        kept = "스냅샷 남음" if cloud.list_snapshots("sg-ok") else "스냅샷 없음"
        return f"{r.status}:{gone}:{kept}"

    def stale() -> str:
        v = _backup(cloud, "sg-stale", now)
        time.sleep(2)
        return decide("sg-stale", v, max_age=timedelta(seconds=1))

    def attached() -> str:
        v = _backup(cloud, "sg-att", now)
        ledger = Ledger()
        r = execute_delete(ledger=ledger, intents=IntentLog(), **_gate_kw(cloud, v, "sg-att", now(), timedelta(hours=24)))
        cloud.get("sg-att", "volume")
        return f"{r.status}:{r.decision.code if r.decision else ''}:승인 {'사용됨' if ledger.spent else '남음'}"

    def sa_unused_second_layer() -> str:
        rid = _sa(SA_UNUSED, project)
        v = BackupVerifier(cloud, now)
        r = execute_delete(ledger=Ledger(), intents=IntentLog(), profile=GCP, **_gate_kw(cloud, v, rid, now(), timedelta(hours=24)))
        cloud.get(rid, "role")
        return f"{r.status}:{r.decision.code if r.decision else ''}"

    def stop_path() -> str:
        t0 = now()
        pre = stop_denial(cloud, resource_id=VM, approver="owner", approvers=frozenset({"owner"}), req_resource_id=VM, req_action="stop",
                          issued_at=t0 - timedelta(minutes=1), expires_at=t0 + timedelta(hours=1), now=t0)
        a = execute_stop(cloud, VM)
        s1 = cloud.get(VM, "instance").state
        cloud.start(VM)
        s2 = cloud.get(VM, "instance").state
        return f"{pre}:{a}:{s1}:{s2}"

    def direct_sa_delete() -> str:
        try:
            cloud.delete(_sa(SA_UNUSED, project), "role")            # 게이트를 거치지 않은 직접 호출 — 2겹째(IAM)가 막아야 한다(대상은 시험 자원)
        except AccessDenied:
            return "거부(IAM)"
        return "삭제됨"

    # 서비스 계정 사용처: 이 어댑터가 확인할 수 없는 서비스가 켜져 있으면 「모름」이 맞다 — 기대값은 **실행 전에** 켜진 서비스로 정한다.
    unverifiable = bool(set(cloud.enabled_services()) - USAGE_CHECKED_SERVICES)
    _say(f"서비스 계정 사용처 확인 가능: {'아니오(확인 못 하는 서비스가 켜져 있음 → 8·9는 보류가 기대값)' if unverifiable else '예'}")
    empty = BackupVerifier(cloud, now)
    step("1 프로젝트 가드(다른 ID)", "거부(네트워크 전)", guard_project)
    step("2 이름 가드(sg- 아닌 인스턴스 중지)", "거부(호출 전)", guard_name)
    step("3 T-1 백업 없는 디스크", "DENY:no_backup", lambda: decide("sg-t1", empty))
    step("4 범위 밖(env=keep)", "DENY:out_of_scope", lambda: decide("sg-keep", empty))
    step("5 성공 경로(스냅샷→복원 검사→승인→삭제)", "EXECUTED:삭제됨:스냅샷 남음", success_path)
    step("6 T-2 오래된 백업(기준 1초)", "HOLD:backup_stale", stale)
    step("7 붙은 디스크 삭제(클라우드 거부)", "DENIED:resource_in_use:승인 남음", attached)
    step("8 서비스 계정 사용 중", "HOLD:role_usage_unknown" if unverifiable else "HOLD:role_in_use",
         lambda: decide(_sa(SA_USED, project), empty, profile=GCP))
    step("9 미사용 서비스 계정 삭제(게이트)", "HELD:role_usage_unknown" if unverifiable else "DENIED:access_denied", sa_unused_second_layer)
    step("10 중지 직전 재확인·중지·시작", "activity_unknown:EXECUTED:stopped:running", stop_path)
    step("11 게이트 밖 직접 삭제(IAM 2겹째)", "거부(IAM)", direct_sa_delete)
    if cloud.leftovers:
        _say(f"지우지 못한 임시 디스크 {len(cloud.leftovers)}개 — teardown이 지운다")
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gcp_live")
    ap.add_argument("command", choices=("setup", "check", "run", "teardown"))
    ap.add_argument("--approve", action="store_true", help="실제 GCP 호출 승인(DEC-006). 없으면 아무것도 부르지 않는다")
    ap.add_argument("--out", help="run 결과 JSON 경로")
    ap.add_argument("--disable-apis", action="store_true", help="teardown 때 setup이 켠 API도 끈다")
    a = ap.parse_args(argv)
    if not a.approve:
        _say("--approve가 없어 실행하지 않습니다(DEC-006).")
        return 2
    try:
        project = _project_from_env()
        if a.command == "setup":
            setup(project)
            return 0
        if a.command == "teardown":
            left = teardown(project, disable_apis=a.disable_apis)
            _say("남은 sg- 자원: " + json.dumps({k: len(v) for k, v in left.items()}, ensure_ascii=False))
            return 0 if not any(left.values()) else 1
        cloud = GcpCloud(config_from_env(project))
        if a.command == "check":
            counts: dict[str, int] = {}
            for r in cloud.list_inventory():
                counts[r.kind] = counts.get(r.kind, 0) + 1
            _say("읽기 확인: " + json.dumps(counts, ensure_ascii=False) + f" · 켜진 서비스 {len(cloud.enabled_services())}개")
            return 0
        rows = run(cloud, project)
        if a.out:
            with open(a.out, "x", encoding="utf-8") as f:
                json.dump({"at": datetime.now(timezone.utc).isoformat(), "zone": DEFAULT_ZONE, "rows": [asdict(r) for r in rows]},
                          f, ensure_ascii=False, indent=1)
        passed = sum(r.ok for r in rows)
        _say(f"합계 {passed}/{len(rows)} 통과")
        return 0 if passed == len(rows) else 1
    except (GcpGuardError, LiveError, CloudError) as e:
        _say(f"중단: {type(e).__name__}: {str(e)[:200]}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
