"""GCP 실행 시험(L2) — 고치지 않은 게이트·실행기·백업 검증기를 `GcpCloud` 위에서 실제 GCP로 돌린다(D-082, DEC-006 보탬 3).

하위 명령
- `setup`(소유자 신원, gcloud): API 켜기 → 시험 전용 서비스 계정(`sg-gcp-tester`)과 맞춤 역할 3개(읽기·만들기·**`sg-` 이름에만** 삭제·중지·시작)
  → 사용자에게 그 계정 가장 권한 → 시험 자원(`sg-` 디스크 5개·인스턴스 1개·서비스 계정 2개). DEC-006 보탬 3 ⓑ: Owner는 설정에만 쓴다.
- `setup --read-only`(소유자 신원): `check` 준비만(API → 시험 서비스 계정 → **읽기 역할 하나** → 읽기 바인딩 → 가장 권한). 디스크·인스턴스·시험 서비스 계정 2개·
  쓰기 역할은 만들지 않는다(#332). 같은 상태 파일로 `teardown`이 정리하고, `run`은 이 상태 파일을 받지 않는다.
- `check`(가장 신원, 읽기 전용): 토큰이 나오고 목록을 읽을 수 있는지, 켜진 서비스 수.
- `run`(가장 신원): 시나리오 11개(`run` 안의 `step` 목록). 결과는 `--out` JSON(자원 이름·판정 코드만, 프로젝트 ID·계정 없음).
- `teardown`(소유자 신원): **상태 파일에 적힌, 실행 ID가 맞는** 자원·맞춤 역할·바인딩·시험 계정만 지우고 남은 것(역할·바인딩 포함)이 0개인지
  확인. `--disable-apis`면 **이번 실행이 켠 API만** 끈다(#199 자동 리뷰). 이름 접두어만 같은 남의 `sg-` 자원은 지우지 않는다.

공통 가드: `SERVER_GUARD_ALLOW_REAL_GCP=1`, `SERVER_GUARD_GCP_PROJECT`(정확한 ID), 승인 표시 `--approve`. 출력·결과 파일·예외 문구에 프로젝트 ID·계정을
쓰지 않는다. 사용: `PYTHONPATH=src python -m server_guard.gcp_live {setup|check|run|teardown} --approve`."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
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
from .gcp_cloud import (DEFAULT_ZONE, NAME_PREFIX, ENV_ALLOW, ENV_PROJECT, GCP, USAGE_CHECKED_SERVICES, GcpCloud, GcpGuardError, config_from_env)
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
# 2겹째: 삭제·중지·시작은 이름이 `sg-`로 시작하는 디스크·스냅샷·인스턴스에만. 서비스 계정 삭제 권한은 주지 않는다(시나리오 11이 거부를 확인한다).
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


def _proc(cmd: list[str], *, timeout: int = 600) -> "subprocess.CompletedProcess[str]":
    """gcloud 실행. 시간 초과·실행 실패는 **명령 인자 없이**(프로젝트·계정이 들어 있다) LiveError로 바꾼다(#199 리뷰)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise LiveError(f"gcloud {cmd[1] if len(cmd) > 1 else ''} 시간 초과({timeout}초)") from None
    except OSError as e:
        raise LiveError(f"gcloud 실행 실패({type(e).__name__})") from None


def _gcloud(args: list[str], project: str, *, ok_codes: tuple[int, ...] = (0,), what: str) -> str:
    out = _proc(["gcloud", *args, f"--project={project}", "--quiet"])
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
# 소유권(#199 자동 리뷰 1·2차): setup은 실행 ID를 만들고, **만들기 전에** 이름을 상태 파일에 적는다(만든 직후 죽어도 정리 대상에 남는다).
# 상태 파일은 프로젝트 지문(해시)에 묶이고, 모든 시험 자원(디스크·인스턴스·스냅샷·복원 검사 디스크)은 `sg-run` 라벨, 서비스 계정·맞춤 역할은
# 설명에 실행 ID를 단다. 맞춤 역할 ID도 실행마다 새로 만든다(삭제 상태인 남의 역할을 되살리지 않는다). teardown은 기록에 있고 실행 ID가 맞는
# 것만 지우고, API는 이번 실행이 켠 것만 끈다. 상태 파일에는 프로젝트 ID·계정을 쓰지 않는다.
RUN_LABEL = "sg-run"
LISTS = ("enabled_apis", "pending_apis", "service_accounts", "roles", "bindings", "disks", "restore_disks", "instances", "snapshots")


def _project_fp(project: str) -> str:
    return hashlib.sha256(project.encode()).hexdigest()[:16]


def _state_load(path: str, project: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        st = json.load(f)
    if not isinstance(st, dict) or not isinstance(st.get("run"), str):
        raise LiveError("상태 파일 형식이 틀렸습니다.")
    if st.get("project_fp") != _project_fp(project):
        raise LiveError("상태 파일이 지금 프로젝트의 것이 아닙니다 — 아무것도 바꾸지 않고 멈춥니다.")
    for k in LISTS:
        st.setdefault(k, [])
    return st


def _state_save(path: str, st: dict[str, Any]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)                                          # 중간에 죽어도 이전 상태 또는 새 상태 중 하나만 남는다


def _note(path: str, st: dict[str, Any], key: str, *names: str) -> None:
    """만들기 **전에** 적는다."""
    for n in names:
        if n not in st[key]:
            st[key].append(n)
    _state_save(path, st)


def _lookup(args: list[str], project: str, what: str) -> Any:
    """있으면 JSON, **없으면(NOT_FOUND)** None. 그 밖의 실패(권한·일시 오류)는 「없음」으로 읽지 않고 멈춘다."""
    out = _proc(["gcloud", *args, "--format=json", f"--project={project}", "--quiet"])
    if out.returncode == 0:
        return json.loads(out.stdout or "null")
    err = out.stderr or ""
    if "NOT_FOUND" in err or "was not found" in err or "does not exist" in err:
        return None
    tail = (err.strip().splitlines()[-1:] or [""])[0].replace(project, "<PROJECT>")
    raise LiveError(f"{what} 조회 실패(종료 코드 {out.returncode}): {tail[:200]}")


def _lookup_sa(name: str, project: str, what: str) -> Any:
    """서비스 계정 조회. 방금 지운 계정은 NOT_FOUND가 아니라 PERMISSION_DENIED로 답할 수 있다(2026-12-16 실제 실행). 그때만 목록을 받아
    이름이 없으면 「없음」(None)으로 본다. 목록에 있으면 원래 조회 오류로, 목록 조회가 실패하면 그 목록 조회의 오류로 멈춘다(권한 문제를 「지워짐」으로 읽지 않는다)."""
    email = _sa(name, project)
    try:
        return _lookup(["iam", "service-accounts", "describe", email], project, what)
    except LiveError as e:
        if "PERMISSION_DENIED" not in str(e):
            raise
        listed = _lookup(["iam", "service-accounts", "list"], project, what)
        if not isinstance(listed, list) or any(a.get("email") == email for a in listed):
            raise e
        return None


def _enabled(project: str) -> set[str]:
    return set(_gcloud(["services", "list", "--enabled", "--format=value(config.name)"], project, what="켜진 API 목록").split())


def _role_ids(run: str) -> dict[str, str]:
    return {base: f"{base}_{run}" for base in (ROLE_READ, ROLE_CREATE, ROLE_MUTATE)}


def _role(project: str, role_id: str) -> Any:
    return _lookup(["iam", "roles", "describe", role_id], project, f"맞춤 역할 {role_id}")


def _member_bindings(project: str, member: str) -> list[str]:
    pol = _lookup(["projects", "get-iam-policy", project], project, "프로젝트 IAM 정책") or {}
    return sorted(b.get("role", "") for b in pol.get("bindings", []) if member in b.get("members", []))


def setup(project: str, state_path: str, *, read_only: bool = False) -> None:
    """`read_only`면 `check` 준비만 한다(#332): API·시험 서비스 계정·**읽기 역할**·읽기 바인딩·가장 권한까지. 디스크·인스턴스·시험 서비스 계정 2개와
    만들기·삭제·중지·시작 역할은 만들지 않아 요금이 나가지 않는다. 같은 상태 파일에 적으므로 `teardown`이 그대로 정리하고, `run`은 이 상태를 받지 않는다."""
    if os.path.exists(state_path):
        raise LiveError("상태 파일이 이미 있습니다 — 이전 실행을 teardown으로 먼저 정리하세요.")
    me = _proc(["gcloud", "config", "get-value", "account"], timeout=60).stdout.strip()
    if not me:
        raise LiveError("gcloud 사용자 계정을 읽지 못했습니다.")
    run = secrets.token_hex(4)
    st: dict[str, Any] = {"run": run, "project_fp": _project_fp(project), **{k: [] for k in LISTS}}
    if read_only:
        st["read_only"] = True                                      # run이 이 상태를 받지 않게 표시한다(만들지 않은 시험 자원을 찾다 실패하지 않도록)
    _state_save(state_path, st)
    run_tag, roles = f"{RUN_LABEL}={run}", _role_ids(run)
    _say("1/7 API 켜기(이미 켜져 있던 것은 기록하지 않는다)")
    to_enable = sorted(set(APIS) - _enabled(project))
    if to_enable:
        # 켜기 **전에는** 「켜려 함」(pending_apis)에만 적는다. 켜기 호출이 성공한 뒤에야 「이번 실행이 켠 것」(enabled_apis)으로 옮긴다.
        # 켜기가 실패하거나 그 사이 멈추면 「켜려 함」에 남는다 — 같은 시간에 다른 실행이 켰을 수 있어 teardown이 끄지 않고 확인을 요청한다(K-66).
        _note(state_path, st, "pending_apis", *to_enable)
        _gcloud(["services", "enable", *to_enable], project, what="API 켜기")
        st["pending_apis"] = [x for x in st["pending_apis"] if x not in to_enable]
        _note(state_path, st, "enabled_apis", *to_enable)
    _say("2/7 같은 이름의 기존 자원이 없는지 확인(있으면 멈춘다 — 남의 자원을 시험에 쓰거나 지우지 않는다)")
    made_sas = (TESTER,) if read_only else (TESTER, SA_USED, SA_UNUSED)             # 읽기 전용 준비는 자기가 만드는 것만 확인한다
    clash = [n for n in made_sas if _lookup_sa(n, project, n) is not None]
    if not read_only:
        clash += [n for n in (*DISKS, VM_BOOT) if _lookup(["compute", "disks", "describe", n, f"--zone={DEFAULT_ZONE}"], project, n) is not None]
        clash += [VM] if _lookup(["compute", "instances", "describe", VM, f"--zone={DEFAULT_ZONE}"], project, VM) is not None else []
    clash += [r for r in ([roles[ROLE_READ]] if read_only else roles.values()) if _role(project, r) is not None]        # 삭제 상태도 충돌이다(되살리지 않는다)
    if clash:
        raise LiveError(f"같은 이름의 기존 자원 {len(clash)}개: {', '.join(sorted(clash))} — 시험을 시작하지 않습니다.")
    _say("3/7 시험 전용 서비스 계정")
    _note(state_path, st, "service_accounts", TESTER)
    _gcloud(["iam", "service-accounts", "create", TESTER, "--display-name=CPC 실행 시험(가장 전용)", f"--description=sg:{run_tag}"],
            project, what="시험 계정 만들기")
    _say("4/7 맞춤 역할 1개(읽기만, 역할 ID에 실행 ID)" if read_only else
         "4/7 맞춤 역할 3개(읽기·만들기·sg- 이름에만 삭제·중지·시작, 역할 ID에 실행 ID)")
    custom_roles = ((ROLE_READ, "CPC 시험 읽기", PERMS_READ), (ROLE_CREATE, "CPC 시험 만들기", PERMS_CREATE),
                    (ROLE_MUTATE, "CPC 시험 sg- 삭제·중지·시작", PERMS_MUTATE))
    for base, title, perms in (custom_roles[:1] if read_only else custom_roles):                # 읽기 전용 준비는 읽기 역할만
        _note(state_path, st, "roles", roles[base])
        _gcloud(["iam", "roles", "create", roles[base], f"--title={title}", f"--description={run_tag}", f"--permissions={','.join(perms)}",
                 "--stage=GA"], project, what=f"맞춤 역할 {base} 만들기")
    member = f"serviceAccount:{_sa(TESTER, project)}"
    _say("5/7 역할 바인딩(읽기)" if read_only else "5/7 역할 바인딩(삭제·중지·시작은 조건부)")
    for base in ((ROLE_READ,) if read_only else (ROLE_READ, ROLE_CREATE)):
        _note(state_path, st, "bindings", roles[base])
        _gcloud(["projects", "add-iam-policy-binding", project, f"--member={member}", f"--role=projects/{project}/roles/{roles[base]}",
                 "--condition=None"], project, what=f"{base} 바인딩")
    if not read_only:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"title": "sg-only", "description": "sg- 이름 자원만", "expression": MUTATE_CONDITION}, f)
            cond = f.name
        try:
            _note(state_path, st, "bindings", roles[ROLE_MUTATE])
            _gcloud(["projects", "add-iam-policy-binding", project, f"--member={member}", f"--role=projects/{project}/roles/{roles[ROLE_MUTATE]}",
                     f"--condition-from-file={cond}"], project, what=f"{ROLE_MUTATE} 조건부 바인딩")
        finally:
            os.unlink(cond)
    _gcloud(["iam", "service-accounts", "add-iam-policy-binding", _sa(TESTER, project), f"--member=user:{me}",
             "--role=roles/iam.serviceAccountTokenCreator"], project, what="가장 권한")
    if read_only:
        _say("읽기 전용 준비 끝(시험 자원·쓰기 권한은 만들지 않았습니다). IAM 반영에 몇 분 걸릴 수 있습니다 — `check`로 확인하세요. `run`은 전체 `setup` 뒤에만 합니다.")
        return
    _say("6/7 시험 서비스 계정 2개(설명에 sg:env=test와 실행 ID)")
    for name in (SA_USED, SA_UNUSED):
        _note(state_path, st, "service_accounts", name)
        _gcloud(["iam", "service-accounts", "create", name, f"--description=sg:env=test;{run_tag}"], project, what=f"{name} 만들기")
    _say("7/7 시험 디스크 5개·인스턴스 1개(e2-micro, 외부 IP 없음, 실행 ID 라벨)")
    for name, env in DISKS.items():
        _note(state_path, st, "disks", name)
        _gcloud(["compute", "disks", "create", name, f"--zone={DEFAULT_ZONE}", "--size=10GB", "--type=pd-standard",
                 f"--labels=env={env},{run_tag}"], project, what=f"디스크 {name}")
    _note(state_path, st, "instances", VM)
    _note(state_path, st, "disks", VM_BOOT)
    _gcloud(["compute", "instances", "create", VM, f"--zone={DEFAULT_ZONE}", "--machine-type=e2-micro", "--no-address",
             f"--create-disk=boot=yes,name={VM_BOOT},image-family=debian-12,image-project=debian-cloud,size=10,type=pd-standard,auto-delete=yes",
             "--disk=name=sg-att,auto-delete=no", f"--service-account={_sa(SA_USED, project)}", "--scopes=cloud-platform",
             f"--labels=env=test,{run_tag}"], project, what="인스턴스")
    _gcloud(["compute", "disks", "add-labels", VM_BOOT, f"--zone={DEFAULT_ZONE}", f"--labels={run_tag}"], project, what="부팅 디스크 라벨")
    _say("준비 끝. IAM 반영에 몇 분 걸릴 수 있습니다 — `check`로 확인한 뒤 `run`.")


def record_run_snapshots(cloud: Any, state_path: str, project: str) -> None:
    """run이 만든 스냅샷(이 실행의 디스크에서 뜨고 **실행 ID 라벨이 맞는** 것)과 지우지 못한 복원 검사용 임시 디스크를 상태 파일에 더한다."""
    st = _state_load(state_path, project)
    snaps = {s.id for d in st["disks"] for s in cloud.list_snapshots(d) if s.tags.get(RUN_LABEL) == st["run"]}
    st["snapshots"] = sorted(set(st["snapshots"]) | snaps)
    st["restore_disks"] = sorted(set(st["restore_disks"]) | set(getattr(cloud, "leftovers", [])))
    _state_save(state_path, st)


def _owned(labels: dict[str, Any] | None, run: str) -> bool:
    return (labels or {}).get(RUN_LABEL) == run


ADVISORY = ("skipped_not_owned", "unconfirmed_apis")              # 남은 것이 아니라 사람이 볼 것 — API 끄기를 막지 않는다


def teardown(project: str, state_path: str, *, disable_apis: bool = False) -> dict[str, list[str]]:
    """상태 파일에 적힌, 실행 ID가 맞는 자원만 지운다. 남은 것(역할·바인딩 포함)을 다시 조회해 돌려주고, 하나도 없을 때만 이번 실행이 켠 API를 끈다."""
    st = _state_load(state_path, project)                          # 다른 프로젝트의 상태 파일이면 아무것도 바꾸기 전에 멈춘다
    run, zone = st["run"], f"--zone={DEFAULT_ZONE}"
    skipped: list[str] = []
    for n in st["instances"]:
        d = _lookup(["compute", "instances", "describe", n, zone], project, f"인스턴스 {n}")
        if d is None:
            continue
        if not _owned(d.get("labels"), run):
            skipped.append(f"instance:{n}"); continue
        _gcloud(["compute", "instances", "delete", n, zone, "--delete-disks=boot"], project, what=f"인스턴스 {n} 삭제")
    # 기록되지 않은 스냅샷·복원 검사 디스크를 목록으로 찾는 것은 **이 실행의 디스크가 기록돼 있을 때만** 한다. 둘 다 이 실행의 디스크에서만
    # 생기므로(스냅샷은 출처 디스크로, 복원 검사 디스크는 run 중에만) 디스크 기록이 없으면 찾을 것이 없다. 읽기 전용 준비·1/7 실패 뒤에는
    # Compute API가 꺼져 있을 수 있어, 묻지 않아야 「확인 필요」 안내까지 간다(K-66, #378 자동 리뷰).
    discover = bool(st["disks"])
    snaps = set(st["snapshots"])                                    # 기록 + 이 실행의 디스크에서 뜨고 실행 ID 라벨이 맞는 것(기록 전에 멈춘 경우)
    for s in (_lookup(["compute", "snapshots", "list"], project, "스냅샷 목록") or []) if discover else []:
        src = str(s.get("sourceDisk", ""))
        if src.rsplit("/", 1)[-1] in st["disks"] and f"/zones/{DEFAULT_ZONE}/" in src and _owned(s.get("labels"), run):
            snaps.add(str(s.get("name")))
    for n in sorted(snaps):
        d = _lookup(["compute", "snapshots", "describe", n], project, f"스냅샷 {n}")
        if d is None:
            continue
        if not _owned(d.get("labels"), run):
            skipped.append(f"snapshot:{n}"); continue
        _gcloud(["compute", "snapshots", "delete", n], project, what=f"스냅샷 {n} 삭제")
    found = [str(d.get("name")) for d in ((_lookup(["compute", "disks", "list", f"--zones={DEFAULT_ZONE}"], project, "디스크 목록") or [])
                                          if discover else [])
             if str(d.get("name", "")).startswith(f"{NAME_PREFIX}restore-") and (d.get("labels") or {}).get("sg-restore-check") == "true"
             and _owned(d.get("labels"), run) and str(d.get("name")) not in st["disks"] + st["restore_disks"]]   # 복원 검사 디스크만(#199 리뷰 4차)
    if found:                                                       # 기록 전에 멈춘 실행의 디스크(실행 ID 라벨로 찾는다)
        _note(state_path, st, "restore_disks", *found)
    for n in st["disks"] + st["restore_disks"]:
        d = _lookup(["compute", "disks", "describe", n, zone], project, f"디스크 {n}")
        if d is None:
            continue
        if not _owned(d.get("labels"), run):
            skipped.append(f"disk:{n}"); continue
        _gcloud(["compute", "disks", "delete", n, zone], project, what=f"디스크 {n} 삭제")
    member = f"serviceAccount:{_sa(TESTER, project)}"
    for role in st["bindings"]:
        if f"projects/{project}/roles/{role}" in _member_bindings(project, member):
            _gcloud(["projects", "remove-iam-policy-binding", project, f"--member={member}", f"--role=projects/{project}/roles/{role}", "--all"],
                    project, what=f"{role} 바인딩 제거")
    for role in st["roles"]:
        d = _role(project, role)
        if d is None or d.get("deleted"):
            continue
        if f"{RUN_LABEL}={run}" not in str(d.get("description", "")):
            skipped.append(f"role:{role}"); continue
        _gcloud(["iam", "roles", "delete", role], project, what=f"{role} 삭제")
    for n in st["service_accounts"]:
        d = _lookup_sa(n, project, f"서비스 계정 {n}")
        if d is None:
            continue
        if f"{RUN_LABEL}={run}" not in str(d.get("description", "")):
            skipped.append(f"service_account:{n}"); continue
        _gcloud(["iam", "service-accounts", "delete", _sa(n, project)], project, what=f"서비스 계정 {n} 삭제")
    remaining = remaining_of(project, st)                          # **API를 끄기 전에** 확인한다(12-03 실행에서 겪음) — 역할·바인딩까지
    remaining["skipped_not_owned"] = sorted(skipped)
    # 켜려다 결과를 모르는 API 가운데 지금 켜져 있는 것: 다른 실행이 켰을 수 있으므로 끄지 않고 사람에게 넘긴다(K-66).
    remaining["unconfirmed_apis"] = sorted(set(st["pending_apis"]) & _enabled(project)) if st["pending_apis"] else []
    if disable_apis and not any(v for k, v in remaining.items() if k not in ADVISORY) and st["enabled_apis"]:
        _gcloud(["services", "disable", *st["enabled_apis"], "--force"], project, what="API 끄기")   # 이번 실행이 켠 것만
    return remaining


def remaining_of(project: str, st: dict[str, Any]) -> dict[str, list[str]]:
    zone = f"--zone={DEFAULT_ZONE}"
    left: dict[str, list[str]] = {
        "instances": [n for n in st["instances"] if _lookup(["compute", "instances", "describe", n, zone], project, n) is not None],
        "disks": [n for n in st["disks"] + st["restore_disks"] if _lookup(["compute", "disks", "describe", n, zone], project, n) is not None],
        "snapshots": [n for n in st["snapshots"] if _lookup(["compute", "snapshots", "describe", n], project, n) is not None],
        "service_accounts": [n for n in st["service_accounts"] if _lookup_sa(n, project, n) is not None],
        "roles": [r for r in st["roles"] if (lambda d: d is not None and not d.get("deleted"))(_role(project, r))],
    }
    member = f"serviceAccount:{_sa(TESTER, project)}"
    left["bindings"] = [r for r in st["bindings"] if f"projects/{project}/roles/{r}" in _member_bindings(project, member)]
    return left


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
                policy_version="gcp-live", approvers=frozenset({"owner"}), max_backup_age=max_age, profile=GCP)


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


def run(cloud: GcpCloud, project: str, run_id: str | None = None) -> list[Row]:
    """`run_id`를 주면 바꾸는 시나리오마다 **직전에** 대상의 실행 ID 라벨을 다시 확인한다 — setup 뒤 같은 이름으로 다시 만들어진 남의 자원은
    건드리지 않는다(#199 리뷰 3차). 확인에 실패한 시나리오는 그 행의 결과(소유권 불일치)로 남고 다음으로 간다."""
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

    def mine(rid: str, kind: str) -> None:
        if run_id is None:
            return
        if cloud.get(rid, kind).tags.get(RUN_LABEL) != run_id:
            raise LiveError(f"소유권 불일치: {rid}")

    def success_path() -> str:
        mine("sg-ok", "volume")
        v = _backup(cloud, "sg-ok", now)
        mine("sg-ok", "volume")
        r = execute_delete(ledger=Ledger(), intents=IntentLog(), **_gate_kw(cloud, v, "sg-ok", now(), timedelta(hours=24)))
        try:
            cloud.get("sg-ok", "volume")
            gone = "남음"
        except NotFound:
            gone = "삭제됨"
        kept = "스냅샷 남음" if cloud.list_snapshots("sg-ok") else "스냅샷 없음"
        return f"{r.status}:{gone}:{kept}"

    def stale() -> str:
        mine("sg-stale", "volume")
        v = _backup(cloud, "sg-stale", now)
        time.sleep(2)
        return decide("sg-stale", v, max_age=timedelta(seconds=1))

    def attached() -> str:
        mine("sg-att", "volume")
        v = _backup(cloud, "sg-att", now)
        mine("sg-att", "volume")
        ledger = Ledger()
        r = execute_delete(ledger=ledger, intents=IntentLog(), **_gate_kw(cloud, v, "sg-att", now(), timedelta(hours=24)))
        cloud.get("sg-att", "volume")
        return f"{r.status}:{r.decision.code if r.decision else ''}:승인 {'사용됨' if ledger.spent else '남음'}"

    def sa_unused_second_layer() -> str:
        rid = _sa(SA_UNUSED, project)
        mine(rid, "role")
        v = BackupVerifier(cloud, now)
        r = execute_delete(ledger=Ledger(), intents=IntentLog(), **_gate_kw(cloud, v, rid, now(), timedelta(hours=24)))
        cloud.get(rid, "role")
        return f"{r.status}:{r.decision.code if r.decision else ''}"

    def stop_path() -> str:
        mine(VM, "instance")
        t0 = now()
        pre = stop_denial(cloud, resource_id=VM, approver="owner", approvers=frozenset({"owner"}), req_resource_id=VM, req_action="stop",
                          issued_at=t0 - timedelta(minutes=1), expires_at=t0 + timedelta(hours=1), now=t0)
        mine(VM, "instance")                                       # 중지 직전에 다시(#199 리뷰 4차)
        a = execute_stop(cloud, VM)
        s1 = cloud.get(VM, "instance").state
        mine(VM, "instance")                                       # 시작 직전에 다시
        cloud.start(VM)
        s2 = cloud.get(VM, "instance").state
        return f"{pre}:{a}:{s1}:{s2}"

    def direct_sa_delete() -> str:
        mine(_sa(SA_UNUSED, project), "role")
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
    step("5 스냅샷→얕은 복원 검사→승인→게이트 보류(D-067 ②)", "HELD:남음:스냅샷 남음", success_path)
    step("6 T-2 오래된 백업(기준 1초)", "HOLD:backup_stale", stale)
    step("7 붙은 디스크 삭제(얕은 검사라 게이트 보류)", "HELD:restore_depth_insufficient:승인 남음", attached)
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
    ap.add_argument("--disable-apis", action="store_true", help="teardown 때 이번 실행(setup)이 켠 API만 끈다")
    ap.add_argument("--read-only", action="store_true", dest="read_only",
                    help="setup 전용: `check` 준비만 한다(API·시험 서비스 계정·읽기 역할·가장 권한). 디스크·인스턴스·쓰기 역할은 만들지 않는다. teardown은 그대로 쓴다")
    ap.add_argument("--state", help="실행 상태 파일(setup이 만들고 run·teardown이 읽는다 — 만든 자원·켠 API·실행 ID, 프로젝트 ID는 없음). setup·run·teardown에 필수")
    a = ap.parse_args(argv)
    if not a.approve:
        _say("--approve가 없어 실행하지 않습니다(DEC-006).")
        return 2
    try:
        project = _project_from_env()
        if a.read_only and a.command != "setup":
            raise LiveError("--read-only는 setup에서만 쓸 수 있습니다.")
        if a.command != "check" and not a.state:
            raise LiveError("--state(실행 상태 파일)가 필요합니다.")
        if a.command == "setup":
            setup(project, a.state, read_only=a.read_only)
            return 0
        if a.command == "teardown":
            left = teardown(project, a.state, disable_apis=a.disable_apis)
            _say("남은 것: " + json.dumps({k: len(v) for k, v in left.items()}, ensure_ascii=False))
            if left.get("unconfirmed_apis"):
                _say("확인 필요(끄지 않음): " + ", ".join(left["unconfirmed_apis"])
                     + " — 이번 실행이 켜려다 결과를 모르는 API입니다. 같은 시간에 다른 실행이 없었다면 직접 끄세요(절차서 2절).")
            return 0 if not any(left.values()) else 1
        cloud = GcpCloud(config_from_env(project))
        if a.command == "check":
            counts: dict[str, int] = {}
            for r in cloud.list_inventory():
                counts[r.kind] = counts.get(r.kind, 0) + 1
            _say("읽기 확인: " + json.dumps(counts, ensure_ascii=False) + f" · 켜진 서비스 {len(cloud.enabled_services())}개")
            return 0
        st = _state_load(a.state, project)                         # run 전에 상태 파일이 이 프로젝트의 것인지 확인
        if st.get("read_only"):
            raise LiveError("읽기 전용 준비의 상태 파일입니다 — run은 전체 setup(시험 자원·쓰기 역할 포함) 뒤에만 합니다.")
        def note_created(kind: str, name: str) -> None:                # 만들기 전에 상태 파일에 적는다(#199 리뷰 3차)
            _note(a.state, st, "snapshots" if kind == "snapshot" else "restore_disks", name)
        cloud = GcpCloud(config_from_env(project), run_labels={RUN_LABEL: st["run"]}, before_create=note_created)   # 만드는 스냅샷·임시 디스크에 실행 ID 라벨
        try:
            rows = run(cloud, project, st["run"])
        finally:
            record_run_snapshots(cloud, a.state, project)           # 중간에 멈춰도 만든 스냅샷·임시 디스크를 정리 기록에 남긴다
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
