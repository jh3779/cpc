"""웹 화면의 **분석·설계서·계획·모의 실행 흐름**(HTTP·HTML 없음) — `webapp.py`에서 분리했다(2026-12-01(화) 구조 감사, 동작 불변).

폴더 검사 → 설계서 제안 → 계획·승인 요청문·게이트 판정 미리보기 → 가짜 AWS(moto)에서 모의 실행. **실제 AWS·LLM을 부르지 않는다.**
이 모듈은 `webapp`·`webapp_render`를 import하지 않는다."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from .audit import AuditLog
from .regions import APPROVED_REGIONS
from .clock import SimClock
from .deployer import Deployment, make_approval, prepare_deployment, run_deployment
from .fake_cloud import FakeCloud
from .gate import Ledger
from .provision import DEFAULT_TTL_DAYS, DESIGN_KINDS, CreateIntentLog, ProvisionPolicy, evaluate_provision, tags_not_read


MAX_PATH = 1024


MOCK_REGION = "ap-northeast-2"
ESTIMATE_REGION = sorted(APPROVED_REGIONS)[0]    # 예상 비용은 승인한 리전(시드니)의 단가로 낸다. MOCK_REGION은 모의 실행용(서울)이라 쓰지 않는다


POLICY_VERSION = "web-preview"


KIND_KO = {"web_app": "웹 앱", "function": "함수", "static_site": "정적 사이트", "unknown": "알 수 없음"}


REJECT_KO = {
    "profile_kind_unresolved": "분석이 프로젝트 종류(웹 앱·함수·정적 사이트)를 알아내지 못해 계획을 만들지 않습니다. 추측하지 않는 것이 규칙입니다.",
    "project_mismatch": "설계서의 프로젝트 이름이 분석 결과와 다릅니다.",
    "db_engine_mismatch": "설계서의 DB 엔진이 분석이 알아낸 엔진과 다릅니다(분석이 모르면 DB를 만들지 않습니다).",
    "db_engine_not_allowed": "허용하지 않는 DB 엔진입니다(postgres·mysql만).",
    "bad_design_shape": "설계서 모양이 올바르지 않습니다(JSON 객체여야 합니다).",
    "unknown_field": "설계서에 허용되지 않은 항목이 있습니다.",
    "bad_app_spec": "앱 실행 정보(공개 GitHub 주소·시작 파일·실행 방식)가 정해진 형식이 아닙니다.",
    "empty_design": "설계서에 자원이 하나도 없습니다.",
    "access_not_supported": "access는 none 또는 ssm만 가능합니다.",
    "ttl_too_long": "사용 기한(ttl_days)이 상한을 넘었습니다.",
    "resource_count_exceeded": "자원 개수가 상한을 넘었습니다.",
    "kind_not_supported": "지원하지 않는 자원 종류입니다.",
    "digest_uncomputable": "내용 지문을 계산할 수 없는 값이 들어 있습니다.",
    "function_requires_role": "함수에는 실행 역할이 필요합니다. 설계서의 함수보다 앞에 {\"kind\": \"role\", \"params\": {}}를 넣어 주세요.",
    "duplicate_resource": "같은 종류의 자원이 둘 이상 들어 있습니다(종류마다 하나만 허용).",
    "bad_param_type": "인자의 값 형식이 올바르지 않습니다(숫자는 따옴표 없는 정수여야 합니다).",
    "bad_param_range": "인자의 값이 허용 범위 밖입니다.",
    "public_exposure": "외부에서 접근할 수 있는 구성입니다. 공인 IP는 접속을 SSM으로만 하고 인바운드가 없을 때만 허용합니다.",
    "access_requires_instance": "access를 ssm으로 하려면 설계서에 서버(instance)가 있어야 합니다. 서버를 넣거나 access를 none으로 바꿔 주세요.",
    "bad_identifier": "계획 식별자(run_id)가 허용된 모양이 아닙니다.",
    "db_class_not_allowed": "허용하지 않는 DB 크기입니다(db.t3.micro만).",
    "db_multi_az": "DB 다중 가용 영역(multi_az)은 허용하지 않습니다. false로 두세요(비용 상한).",
    "db_no_ttl": "DB는 비용이 크므로 사용 기한(ttl_days)을 설계서에 직접 적어야 합니다(기본값 없음).",
    "db_not_encrypted": "DB 저장소 암호화(storage_encrypted)를 끌 수 없습니다. true로 두세요.",
    "db_public": "DB를 외부에 공개(publicly_accessible)할 수 없습니다. false로 두세요.",
    "disk_too_large": "데이터 디스크 크기가 상한(30GB)을 넘었습니다.",
    "db_storage_too_large": "DB 저장 공간이 허용 범위(20~30GB) 밖입니다.",
    "imds_not_required": "서버의 메타데이터 보호(imds)는 required만 허용합니다.",
    "instance_type_not_allowed": "허용하지 않는 서버 유형입니다(t3.micro만).",
}


# ---------- 순수 함수: 폴더 검사 · 설계서 제안 · 거부 사유 ----------
def check_folder(raw: str) -> tuple[Path | None, str]:
    """사용자가 적은 경로가 분석해도 되는 폴더인가. 쓸 수 없으면 (None, 사유)."""
    text = (raw or "").strip()
    if not text or "\x00" in text or len(text) > MAX_PATH:
        return None, "폴더 경로를 입력해 주세요(최대 1024자)."
    path = Path(text).expanduser()
    if not path.is_absolute():
        return None, "절대 경로(예: /Users/이름/projects/my-app) 또는 ~로 시작하는 경로를 입력해 주세요."
    try:
        info = path.lstat()
    except OSError:
        return None, "그 경로를 찾을 수 없습니다."
    if path.is_symlink() or (info.st_mode & 0o170000) == 0o120000:
        return None, "심볼릭 링크 폴더는 받지 않습니다(분석 범위를 벗어날 수 있습니다)."
    if not path.is_dir():
        return None, "폴더가 아닙니다."
    root = path.resolve()
    if len(root.parts) <= 2:
        return None, "너무 상위 폴더입니다. 프로젝트 폴더 하나를 가리켜 주세요."
    return root, ""


def suggest_design(profile: dict[str, Any], ttl_days: int = DEFAULT_TTL_DAYS) -> dict[str, Any] | None:
    """분석 결과로 규칙에 따라 설계서를 제안한다(LLM 아님). 종류를 모르면 제안하지 않는다(None)."""
    kind = profile.get("kind")
    if kind not in ("web_app", "function", "static_site"):
        return None
    resources: list[dict[str, Any]]
    if kind == "function":
        resources = [{"kind": "role", "params": {}}, {"kind": "function", "params": {"url_auth": "AWS_IAM"}}]      # 함수는 실행 역할이 있어야 한다 — 역할을 함수보다 먼저
    else:
        resources = [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True, "imds": "required"}}]
    needs = profile.get("needs") or {}
    if kind == "web_app" and needs.get("db") == "sql" and needs.get("db_engine") in ("postgres", "mysql"):
        resources.append({"kind": "db_instance", "params": {"engine": needs["db_engine"], "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
                                                           "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}})
    resources.append({"kind": "log_group", "params": {"retention_days": 14}})
    design: dict[str, Any] = {"project": profile["project"], "ttl_days": ttl_days, "resources": resources}
    if kind != "function":
        design["access"] = "ssm"                                 # 접속은 SSM만(인바운드 0개)
    return design


def explain_rejection(code: str) -> str:
    return REJECT_KO.get(code, f"거부 사유 코드 `{code}` — S0의 거부 사유 표에서 뜻을 확인합니다.")


# ---------- 화면에 쓰는 결과 묶음 ----------
@dataclass
class Prepared:
    ok: bool
    code: str
    deployment: Deployment | None = None
    gate_verdict: str = ""
    gate_code: str = ""
    gate_reasons: tuple[str, ...] = ()


@dataclass
class MockResult:
    status: str = ""
    created: list[str] = field(default_factory=list)
    deviations: list[str] = field(default_factory=list)
    left_over: list[str] = field(default_factory=list)
    teardown_errors: list[str] = field(default_factory=list)
    detail: str = ""                                   # 생성이 끝까지 가지 못한 사유(예: 어댑터가 아직 지원하지 않는 종류)
    unverified_tags: list[str] = field(default_factory=list)   # 어댑터가 태그를 읽지 않아 재확인하지 못한 종류(만들었어도 '확인 완료'가 아니다)
    error: str = ""


def prepare_preview(profile: dict[str, Any], design_text: str, *, owner: str, purpose: str, now: datetime,
                    plan_prefix: str = "", region: str | None = None, budget: Any = None) -> tuple[Prepared | None, str]:
    """설계서 문장을 검사·변환해 계획·승인 요청문·내용 지문을 만들고, 가짜 환경에서 게이트 판정을 미리 본다. (결과, 입력 오류 문장)."""
    try:
        design = json.loads(design_text)
    except ValueError:
        return None, "설계서가 올바른 JSON이 아닙니다."
    res = prepare_deployment(profile, design, now=now, owner=owner.strip() or "owner", purpose=purpose.strip() or "외부 프로젝트 적용 시험", audit=AuditLog(lambda: now),
                             plan_prefix=plan_prefix, region=region, budget=budget)
    if not res.ok:
        return Prepared(False, res.code), ""
    dep = res.deployment
    approval = make_approval(dep, request_id=f"web-{dep.plan.plan_id}", approver="owner", policy_version=POLICY_VERSION, now=now)
    dec = evaluate_provision(cloud=FakeCloud(SimClock()), ledger=Ledger(), approval=approval, plan=dep.plan, now=now, policy_version=POLICY_VERSION,
                             approvers=frozenset({"owner"}), policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), profile=dep.profile, design=dep.design)
    return Prepared(True, "ok", dep, dec.verdict.value, dec.code, tuple(dec.reasons)), ""


class _MotoIam:
    """moto의 IAM은 AWS 관리형 정책 연결을 받지 못한다 — 연결 호출만 기록하고 나머지는 moto로 보낸다(시험 대역과 같은 방식)."""
    def __init__(self, inner: Any) -> None:
        self._inner, self._attached = inner, {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def attach_role_policy(self, RoleName: str, PolicyArn: str) -> None:
        self._attached.setdefault(RoleName, []).append(PolicyArn)

    def list_attached_role_policies(self, RoleName: str, **_: Any) -> dict[str, Any]:
        return {"AttachedPolicies": [{"PolicyName": a.rsplit("/", 1)[-1], "PolicyArn": a} for a in self._attached.get(RoleName, [])]}

    def detach_role_policy(self, RoleName: str, PolicyArn: str) -> None:
        self._attached[RoleName].remove(PolicyArn)


_DUMMY_ENV = {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": MOCK_REGION,
              "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull}


def run_mock(dep: Deployment, now: datetime) -> MockResult:
    """moto 안에서 승인 → 생성 → 재확인 → 정리까지 해 본다. **실제 AWS 자격·설정은 쓰지 않는다**(가짜 키를 환경 변수에 넣고 끝나면 되돌린다)."""
    try:
        from moto import mock_aws
    except ImportError:
        return MockResult(error="moto가 설치되어 있지 않아 모의 실행을 할 수 없습니다(requirements.txt의 moto[...] 설치).")
    from .boto3_cloud import Boto3Cloud
    from .l2_start_check import sweep_run
    saved = {k: os.environ.get(k) for k in (*_DUMMY_ENV, "AWS_PROFILE")}
    os.environ.pop("AWS_PROFILE", None)
    os.environ.update(_DUMMY_ENV)
    try:
        with mock_aws():
            cloud = Boto3Cloud(MOCK_REGION)
            cloud.iam = _MotoIam(cloud.iam)
            audit = AuditLog(lambda: now)
            approval = make_approval(dep, request_id=f"web-{dep.plan.plan_id}", approver="owner", policy_version=POLICY_VERSION, now=now)
            res = run_deployment(dep, cloud=cloud, ledger=Ledger(), audit=audit, approval=approval, now=now, policy_version=POLICY_VERSION,
                                 approvers=frozenset({"owner"}), policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS), intents=CreateIntentLog())
            for rid in [r for r in res.created if r.startswith("/")]:         # 로그 그룹은 시작 시험의 정리 대상 종류가 아니라 여기서 직접 지운다(만든 ID로)
                try:
                    cloud.delete(rid)
                except Exception:                                              # 못 지우면 아래 남은 자원 확인에 그대로 나타난다
                    pass
            tick = [0.0]

            def monotonic() -> float:
                tick[0] += 1.0
                return tick[0]
            left, errors = sweep_run(cloud, dep.plan.plan_id, sleep=lambda s: None, monotonic=monotonic, poll=1.0, created_ids=list(res.created),
                                     plan_kinds=[s.kind for s in dep.plan.specs])
            made = dep.plan.specs[:len(res.created)]                # 생성은 계획 순서대로 가다 멈추므로, 실제로 만든 것은 앞에서부터 만든 개수만큼이다(만들지 못한 종류는 '태그 미확인'이 아니다)
            unverified = sorted({s.kind for s in made if s.kind in tags_not_read(cloud)})        # 태그를 읽지 않는다는 선언은 종류가 아니라 어댑터의 속성이다(#80)
            return MockResult(res.status, list(res.created), list(res.deviations), list(left), list(errors), res.detail, unverified)
    except Exception as exc:                                    # 화면이 죽지 않게: 어떤 오류든 사유로 보여 준다
        return MockResult(error=f"모의 실행 중 오류: {type(exc).__name__}")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
