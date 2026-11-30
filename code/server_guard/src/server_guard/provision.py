"""시작 단계 템플릿 — "정리할 수 있는 형태로 시작한다".

프로젝트 파일 목록에서 템플릿을 규칙으로 고르고(recognize), 소유자·용도·만료 태그가 붙은 생성 계획을 만들고(build_plan),
삭제 게이트와 같은 Verdict·Approval·Ledger로 판정한 뒤(evaluate_provision) 승인된 계획만 만든다(execute_provision).
만료일이 지나면 기존 정리 흐름(pipeline.Pipeline)이 이어받는다(find_expired, ExpiryProposer).
LLM은 이 경로에 없다. 인식·계획·판정은 모두 결정적 코드이고 승인은 사람이 한다.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import hmac
import json
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Iterator

try:
    import fcntl                                  # 파일 잠금(POSIX). 없으면 FileIntentLog를 쓰지 않는다
except ImportError:                             # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from .audit import AuditLog
from .detectors import Finding
from .gate import Approval, Decision, Ledger, Verdict
from .model import ResourceSpec
from .pipeline import Item
from .port import DB_KINDS as _DB_KINDS
from .port import AccessDenied, AlreadyExists, CloudTimeout, CloudUnavailable, NotSupported, PartiallyCreated

LOG_PREFIX = "/sg/"                     # 템플릿이 만드는 로그 그룹 이름 접두어(태그를 못 읽는 환경에서도 범위를 정한다)
SUPPORTED_KINDS = ("instance", "volume", "log_group", "role", "function")
# 설계서(S0 3절)가 쓰는 새 자원 종류. 모의·실제 환경 어댑터가 이 종류를 만들 수 있게 되기 전에는 기본 정책이 받지 않는다(`kind_not_supported`).
# 검사 규칙은 미리 갖춰 두고, 어댑터가 준비되면 `ProvisionPolicy(supported_kinds=DESIGN_KINDS)`로 연다.
DESIGN_KINDS = SUPPORTED_KINDS + ("db_instance", "security_group", "instance_profile")
DESIGN_TEMPLATE_ID = "designed_config"          # 설계서에서 만든 계획의 템플릿 ID(고정 템플릿 2개와 구분)
# DB 종류(`port.DB_KINDS`)는 어댑터 기본 전체 조회에서 빠져 있다(`boto3_cloud._ON_REQUEST_ONLY`, #114) — DB가 필요한 호출부(생성 상한·생성 직전 ID 집합·만료 탐지)가 이 종류를 명시해서 읽는다.
SSM_POLICY_ARN = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"   # 접속용 역할에 붙일 수 있는 유일한 정책(S0 3절)
SETTLE_WINDOW = timedelta(minutes=10)          # 생성 직후 목록 조회에 새 자원이 안 보일 수 있는 시간(결과 일관성)에 대한 **보수적 가정** ⬜ — 근거 문서 미확인. 의도 기록 뒤 이 시간 안에는 "없음"으로 확정하지 않는다
RESUME_POLLS = 3                                  # 창 안에서 목록을 다시 읽는 횟수
RESUME_POLL_SECONDS = 2.0
DB_ENGINES = frozenset({"postgres", "mysql"})
DB_CLASSES = frozenset({"db.t3.micro"})
DB_STORAGE_GB = (20, 30)                         # RDS 최소 20 가정 ⬜(S0 3절)
INSTANCE_ALWAYS_FORBIDDEN = frozenset({"security_group_id"})          # 어느 계획에서도 서버에 직접 둘 수 없는 키(설계 계획의 접속은 코드가 만든 보안 그룹만)
INSTANCE_FORBIDDEN_PARAMS = frozenset({"security_group_id", "image_id", "subnet_id"})   # 어댑터가 읽어 서버의 네트워크·이미지를 바꾸는 키 — 설계서가 금지한 필드라 계획에도 둘 수 없다(비용 추정치 같은 무해한 메타데이터는 허용)
PLAN_PARAM_FIELDS: dict[str, frozenset[str]] = {      # 설계서가 만들 수 있는 나머지 종류의 계획 필드 허용 목록(변환기의 `PARAM_FIELDS` + 코드가 더하는 값). 이 밖의 키는 게이트가 거부한다
    "volume": frozenset({"size_gb"}),
    "log_group": frozenset({"retention_days"}),
    "function": frozenset({"url_auth", "reserved_concurrency", "role"}),
}
DB_PARAMS = frozenset({"engine", "instance_class", "allocated_storage_gb", "publicly_accessible", "storage_encrypted", "multi_az"})
ROLE_TRUST_SERVICES = frozenset({"lambda.amazonaws.com", "ec2.amazonaws.com"})
MAX_DESIGN_RESOURCES = 5            # 설계서의 자원 수 상한(코드가 덧붙이는 접속용 자원은 따로 계산) 🟡 — 변환기와 게이트가 같은 값을 쓴다


# 분석이 종류를 **알아낸** 경우만 계획을 만든다(#59 B-2). `unknown`·없음·허용값 밖은 확인할 수 없으므로 허용하지 않는다. `static_site`는 막지 않는다(S0 A2).
PROFILE_KINDS_RESOLVED = frozenset({"web_app", "function", "static_site"})


def profile_kind_resolved(profile: Any) -> bool:
    """분석 결과의 `kind`가 알려진 종류인가. 설계 변환기와 게이트가 **같은 함수**를 쓴다(한쪽만 고쳐 어긋나지 않게)."""
    kind = profile_get(profile, "kind")
    return isinstance(kind, str) and kind in PROFILE_KINDS_RESOLVED


def profile_get(obj: Any, *path: str) -> Any:
    """분석 결과(ProjectProfile 또는 같은 모양의 딕셔너리)에서 값을 읽는다. 없으면 None. 분석기 구현에 묶이지 않도록 속성·키를 모두 받는다."""
    for key in path:
        if obj is None:
            return None
        obj = obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)
    return obj


def _is_access_spec(s: ResourceSpec) -> bool:
    """코드가 `access: ssm`일 때 덧붙이는 접속용 자원(보안 그룹·인스턴스 프로파일·EC2 신뢰 역할). 설계서의 자원 수·종류 중복 계산에서 뺀다."""
    return s.kind in ("security_group", "instance_profile") or (s.kind == "role" and s.params.get("trust_service") == "ec2.amazonaws.com")


def _check_designed_plan(plan: "ProvisionPlan") -> Decision | None:
    """계획의 구조 규칙을 **게이트가 다시** 검사한다(변환기를 거치지 않은 계획·새 지문으로 승인된 계획도 같은 규칙):
    접속용 자원을 뺀 자원이 `MAX_DESIGN_RESOURCES`개 이하이고, 같은 종류가 둘 이상 없어야 한다(이름을 코드가 정하므로 같은 종류는 하나뿐).
    **계획의 `template_id`를 보지 않는다** — 이름만 바꿔 검사를 피하지 못하게 모든 계획에 적용한다(고정 템플릿 2개도 이 규칙 안에 있다)."""
    design_specs = [s for s in plan.specs if not _is_access_spec(s)]
    if len(design_specs) > MAX_DESIGN_RESOURCES:
        return _deny("resource_count_exceeded", f"resource_count_exceeded:{len(design_specs)}>{MAX_DESIGN_RESOURCES}")
    kinds = [s.kind for s in design_specs]
    access_kinds = [s.kind for s in plan.specs if _is_access_spec(s)]          # 접속용 자원도 종류마다 하나뿐(개수 상한을 피해 여러 개 덧붙이는 것을 막는다)
    dup = next((k for k in kinds if kinds.count(k) > 1), None) or next((k for k in access_kinds if access_kinds.count(k) > 1), None)
    if dup is not None:
        return _deny("duplicate_resource", f"duplicate_resource:{dup}")
    if access_kinds and not any(s.kind == "instance" for s in plan.specs):      # 접속용 자원(보안 그룹·EC2 신뢰 역할·프로파일)은 붙일 서버가 있어야 한다(변환기의 `access_requires_instance`와 같은 규칙)
        return _deny("access_requires_instance", "access_requires_instance")
    return None


# ---------- 1. 인식(규칙) ----------
@dataclass(frozen=True)
class Recognition:
    template_id: str | None        # None이면 고르지 않았다(추측해서 만들지 않음)
    reason: str
    matched: tuple[str, ...] = ()


_DEP_FILES = {"requirements.txt", "package.json", "pyproject.toml", "pom.xml", "go.mod", "gemfile"}
_ENTRY_FILES = {"app.py", "main.py", "manage.py", "wsgi.py", "server.js", "index.js", "app.js"}
_FUNCTION_FILES = {"lambda_function.py", "handler.py", "serverless.yml", "serverless.yaml"}
_STATIC_EXT = (".html", ".css")


def recognize(files: Iterable[str]) -> Recognition:
    """파일 이름만 본다(내용은 읽지 않는다). 웹앱 신호와 함수 신호가 함께 있거나 어느 쪽도 아니면 고르지 않는다."""
    names = {f.replace("\\", "/").rsplit("/", 1)[-1].lower() for f in files if f}
    if not names:
        return Recognition(None, "no_files")
    fn_hit = tuple(sorted(names & _FUNCTION_FILES))
    web_deps, web_entry = tuple(sorted(names & _DEP_FILES)), tuple(sorted(names & _ENTRY_FILES))
    web = bool(web_deps and web_entry)
    if fn_hit and web:
        return Recognition(None, "ambiguous_both_signals", fn_hit + web_deps + web_entry)
    if fn_hit:
        return Recognition("serverless_function", "function_signal", fn_hit)
    if web:
        return Recognition("web_app_server", "web_app_signal", web_deps + web_entry)
    if all(n.endswith(_STATIC_EXT) or n in ("favicon.ico",) for n in names):
        return Recognition(None, "static_site_unsupported")
    return Recognition(None, "unrecognized")


# ---------- 2. 계획 ----------
@dataclass
class ProvisionRequest:
    template_id: str
    project: str
    owner: str
    purpose: str
    ttl_days: int = 7


@dataclass
class ProvisionPlan:
    plan_id: str
    template_id: str
    project: str
    tags: dict[str, str]
    specs: list[ResourceSpec]
    created_at: datetime = field(default_factory=lambda: datetime.min)


def slug(text: str, limit: int = 24) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s or "project")[:limit].strip("-") or "project"


TEMPLATE_TITLES = {"web_app_server": "단일 서버 웹앱", "serverless_function": "서버리스 함수"}
_REQUEST_TITLES = {**TEMPLATE_TITLES, "designed_config": "설계서 기반 구성"}      # 승인 요청문의 템플릿 이름(DESIGN_TEMPLATE_ID와 같은 값). f-string 안에서 따옴표를 겹쳐 쓰지 않도록 밖에 둔다(Python 3.11에서도 읽힘)


def build_plan(req: ProvisionRequest, now: datetime) -> ProvisionPlan:
    """태그를 자동으로 붙인 생성 계획을 만든다. 값 검증은 게이트가 한다(여기서는 조립만)."""
    if req.template_id not in TEMPLATE_TITLES:
        raise NotSupported(req.template_id)
    name = slug(req.project)
    plan_id = f"plan-{name}-{now:%Y%m%d%H%M}"
    tags = {"env": "test", "owner": req.owner, "purpose": req.purpose,
            "expires": (now.date() + timedelta(days=req.ttl_days)).isoformat(),
            "created-by": "agent", "provision-id": plan_id}
    if req.template_id == "web_app_server":
        specs = [ResourceSpec("instance", tags=dict(tags), params={"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False}),
                 ResourceSpec("log_group", f"{LOG_PREFIX}{name}/app", dict(tags), {"retention_days": 14})]
    else:
        specs = [ResourceSpec("role", f"sg-{name}-fn-role", dict(tags)),
                 ResourceSpec("function", f"sg-{name}-fn", dict(tags), {"url_auth": "AWS_IAM", "reserved_concurrency": 5, "role": f"sg-{name}-fn-role"}),
                 ResourceSpec("log_group", f"{LOG_PREFIX}{name}/fn", dict(tags), {"retention_days": 14})]
    tag_specs(plan_id, specs)                                           # 자원마다 식별 태그(응답이 유실됐을 때 같은 계획의 같은 종류 자원과 구별)
    return ProvisionPlan(plan_id, req.template_id, name, tags, specs, now)


# ---------- 2-1. 승인 내용 지문 (S0 3절) ----------
DIGEST_CODE_LEN = 8        # 승인 메시지에 보이는 확인 코드 길이(지문 앞 8자리)
_DIGEST_FORMAT = re.compile(r"[0-9a-f]{64}")      # 정상 지문 = 소문자 16진수 64자리(SHA-256). 이 형식이 아니면 비교·기록 전에 거부한다


def _jsonable(obj: Any, *, drop_reason: bool = False) -> Any:
    """지문 계산용으로 값을 JSON 가능한 형태로 바꾼다. 모르는 형은 **조용히 문자열로 바꾸지 않고 거부**한다(내용이 지문에서 빠지는 것을 막음).
    drop_reason=True면 모든 깊이의 `reason` 키를 뺀다(LLM 서술은 감사 기록용 값이지 실행 내용이 아님)."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _jsonable(getattr(obj, f.name), drop_reason=drop_reason) for f in fields(obj)
                if not (drop_reason and f.name == "reason")}
    if isinstance(obj, SimpleNamespace):                                # 속성 객체(분석 결과를 속성으로 받는 경우)도 딕셔너리처럼 정규화한다 — 변환기가 받는 형식은 지문도 계산할 수 있어야 한다
        return _jsonable(vars(obj), drop_reason=drop_reason)
    if isinstance(obj, dict):
        if any(type(k) is not str for k in obj):                        # `1`과 `"1"`처럼 문자열로 바꾸면 서로 다른 키가 하나로 합쳐져 값이 지문에서 사라진다 → 정확한 문자열 키만 받는다
            raise TypeError("plan_digest: 딕셔너리 키는 문자열이어야 한다")
        return {k: _jsonable(v, drop_reason=drop_reason) for k, v in obj.items() if not (drop_reason and k == "reason")}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v, drop_reason=drop_reason) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted((_jsonable(v, drop_reason=drop_reason) for v in obj), key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        if math.isfinite(obj):                                          # 유한한 실수는 JSON 표기(repr)가 정해져 있어 지문에 넣을 수 있다. NaN·무한대는 표준 JSON이 아니고 NaN은 자기 자신과 다르다 → 거부
            return obj
        raise TypeError("plan_digest: 유한하지 않은 실수(NaN·무한대)")
    raise TypeError(f"plan_digest: 정규화할 수 없는 값 {type(obj).__name__}")


def plan_digest(plan: ProvisionPlan, *, profile: Any = None, design: Any = None) -> str:
    """승인에 묶는 내용 지문: SHA-256(정규화한 {프로젝트 특성, 설계서, 최종 계획}). 정규화는 키 정렬·공백 없는 JSON이다.
    계획(plan)은 자원 목록·태그·인자를 전부 포함하고(실행되는 내용이므로 어느 것도 빼지 않는다), 설계서(design)에서만 `reason`을 뺀다.
    profile·design은 아직 없는 단계에서는 None이며, 한 번 넣어 승인했다면 실행 직전에도 같은 값을 넣어야 같은 지문이 나온다."""
    body = {"profile": _jsonable(profile), "design": _jsonable(design, drop_reason=True), "plan": _jsonable(plan)}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    try:
        data = canonical.encode("utf-8")
    except UnicodeEncodeError as e:                                     # 짝 없는 서로게이트 등 UTF-8로 쓸 수 없는 문자열 → 정규화할 수 없는 값으로 취급
        raise TypeError("plan_digest: UTF-8로 인코딩할 수 없는 문자열") from e
    return hashlib.sha256(data).hexdigest()


def _snapshot(value: Any) -> Any:
    """검사와 실행이 **같은 내용**을 쓰도록 독립된 복사본을 만든다(TOCTOU 방지). 계획·설계서는 가변이라, 지문 검사 뒤 외부 조회(list_inventory 등)
    동안 호출자가 바꾸면 승인하지 않은 자원이 생성될 수 있다. 판정과 생성은 이 복사본만 쓴다."""
    return copy.deepcopy(value)


def _audit_digest(approval: Approval | None) -> str | None:
    """감사 기록에는 형식 검사를 통과한 지문만 남긴다(깨진 값이 기록·직렬화를 망가뜨리지 않게)."""
    d = approval.plan_digest if approval else None
    return d if isinstance(d, str) and _DIGEST_FORMAT.fullmatch(d) else None


_ID_FORMAT = re.compile(r"[A-Za-z0-9._:\-]{1,128}")   # 계획 ID·요청 ID 형식: ASCII 문자·숫자와 . _ : - 만, 128자 이하(경계에서 한 번 검증, 이스케이프에 의존하지 않는다)


def _audit_request_id(approval: Approval | None) -> str:
    """감사 기록용 요청 ID. **승인이 없으면 빈 문자열**(형식 검사·해시를 거치지 않는다 — 안 그러면 승인 없음이 늘 같은 가짜 ID `invalid-id:…`로 남는다)."""
    return "" if approval is None else _audit_text(approval.request_id)


def _audit_gate_decision(audit: AuditLog, d: Decision, approval: Approval | None, plan_id: Any) -> tuple[str, str]:
    """생성 판정 감사 기록 한 건을 남긴다(모든 거부·허용 경로가 같은 필드를 쓰도록 한 곳에 둔다). 반환: (감사용 요청 ID, 감사용 계획 ID)."""
    rid, pid = _audit_request_id(approval), _audit_text(plan_id)
    audit.append("gate_decision", request_id=rid, resource_id=pid, code=d.code,
                 details={"verdict": d.verdict.value, "reasons": list(d.reasons), "action": "provision",
                          "plan_digest": _audit_digest(approval), "approval_resource_id": _audit_approval_target(approval)})
    return rid, pid


def _audit_approval_target(approval: Approval | None) -> str | None:
    """감사 기록용 승인 대상 ID(비정상 값은 해시로). 승인이 없으면 None."""
    return None if approval is None else _audit_text(getattr(approval, "resource_id", ""))


def _audit_text(value: Any) -> str:
    """감사 기록에 싣는 식별자. 형식이 맞으면 그대로(조회가 원래 ID로 된다), 맞지 않으면(비정상 유니코드·백슬래시·길이 초과 등) 원문 대신
    `invalid-id:<원문의 SHA-256 앞 16자리>`를 남긴다 — 변조된 값이 감사 직렬화를 깨거나 다른 ID와 합쳐지는 것을 막고, 같은 원문은 같은 값으로 남아 대조할 수 있다."""
    s = value if isinstance(value, str) else str(value)
    if _ID_FORMAT.fullmatch(s):
        return s
    return "invalid-id:" + hashlib.sha256(s.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _safe_snapshot(plan: Any, profile: Any, design: Any) -> tuple[Any, Any, Any] | None:
    """복사본을 만든다. 복사할 수 없는 값(잠금·열린 핸들 등)이 끼어 있으면 None — 예외로 새지 않고 호출자가 `digest_uncomputable`로 거부한다."""
    try:
        return _snapshot(plan), _snapshot(profile), _snapshot(design)
    except Exception:
        return None


def digest_code(digest: str) -> str:
    """승인 메시지에 보여 주는 짧은 확인 코드(지문 앞 8자리). 사람이 같은 계획인지 알아보는 용도이며 검증에는 전체 지문을 쓴다."""
    return digest[:DIGEST_CODE_LEN]


def format_provision_request(plan: ProvisionPlan, issued_at: datetime, expires_at: datetime, digest: str | None = None) -> str:
    """승인 요청 메시지: 무엇을 만들고 언제까지 쓰고 누가 책임지는가. 비용 금액은 단가를 확인하지 못해 싣지 않는다(⬜).
    digest를 주면 확인 코드(앞 8자리)를 함께 보여 준다."""
    lines = []
    for s in plan.specs:
        extra = ", ".join(f"{k}={v}" for k, v in s.params.items())
        lines.append(f"  - {s.kind} {s.name or ''}({extra})".replace("()", ""))
    t = plan.tags
    conf = []
    for sp in plan.specs:
        if sp.kind == "instance":
            conf.append(f"인스턴스 {sp.params.get('instance_type', 't3.micro')}")
            if sp.params.get("data_volume_gb"):
                conf.append(f"데이터 볼륨 {sp.params['data_volume_gb']}GB")
            conf.append("공인 IP " + ("있음" if sp.params.get("public_ip") else "없음"))
        elif sp.kind == "function":
            conf.append("함수 URL " + ("공개" if sp.params.get("url_auth") == "NONE" else "인증 필요"))
        elif sp.kind == "log_group" and sp.params.get("retention_days"):
            conf.append(f"로그 보존 {sp.params['retention_days']}일")
        elif sp.kind == "db_instance":
            conf.append(f"DB 1개({sp.params.get('engine')}, 외부 공개 " + ("있음" if sp.params.get("publicly_accessible") else "아님")
                        + ", 암호화 " + ("켜짐" if sp.params.get("storage_encrypted") else "꺼짐") + f", {sp.params.get('allocated_storage_gb')}GB)")
        elif sp.kind == "security_group":
            conf.append("외부에서 들어오는 연결 " + ("없음" if sp.params.get("ingress") == [] else "있음"))
        elif sp.kind == "instance_profile":
            conf.append("접속은 SSM(Session Manager)만")
    code_line = f"확인 코드: {digest_code(digest)} (같은 계획인지 알아보는 코드, 계획이 바뀌면 달라집니다)\n" if digest else ""
    return (f"[생성 확인 요청 {plan.plan_id}] 템플릿: {_REQUEST_TITLES.get(plan.template_id, plan.template_id)}\n"
            f"구성: {' · '.join(conf)}\n"
            f"{code_line}"
            f"만들 것:\n" + "\n".join(lines) + "\n"
            f"책임: owner={t.get('owner')} · 용도: {t.get('purpose')} · 사용 기한: {t.get('expires')}\n"
            f"조치: 생성(기한이 지나면 정리 흐름이 삭제 승인을 다시 묻습니다) · 예상 비용: 확인 전(⬜) — 켜 두는 동안 비용이 발생할 수 있습니다\n"
            f"응답: 승인 / 보류 / 거부  · 만료 {expires_at:%m-%d %H:%M}  · 응답이 없으면 아무것도 만들지 않습니다")


# ---------- 3. 생성 게이트 ----------
@dataclass(frozen=True)
class ProvisionPolicy:
    required_tags: tuple[str, ...] = ("env", "owner", "purpose", "expires", "created-by")
    scope: tuple[str, str] = ("env", "test")
    max_ttl_days: int = 14
    instance_types: frozenset[str] = frozenset({"t3.micro"})
    max_in_scope: int = 20          # 허용 범위 안에 이미 있는 자원 + 이번에 만들 자원의 상한
    log_prefix: str = LOG_PREFIX
    supported_kinds: tuple[str, ...] = SUPPORTED_KINDS
    allow_explicit_image_subnet: bool = False     # 기본 서브넷이 없는 계정용: 계획의 `image_id`·`subnet_id`를 허용(운영자가 정책으로만 연다 — 계획 작성자가 바꿀 수 없다). 설계서와 함께 온 계획에는 열어도 금지


# 백엔드가 정수로 바꿔 쓰는 실행 인자(자원 종류 → {인자: (최솟값, 최댓값)}). 어댑터는 `int(값)`으로 자르고 0은 "없음"으로 읽으므로
# 8.9는 8GB가 되고 0은 볼륨이 생략된다 — 승인한 값과 만든 값이 달라지지 않게, 이 인자는 **정확히 int이고 허용 범위 안**일 때만 통과시킨다.
# 범위는 S0 3절의 설계서 허용 값(데이터 볼륨 1~30GB, 로그 보존 1~14일)이다. 값이 필요 없으면 인자를 **생략**한다(None도 생략으로 본다, 0은 쓰지 않는다).
INTEGER_PARAMS: dict[str, dict[str, tuple[int, int | None]]] = {
    "instance": {"data_volume_gb": (1, 30)}, "volume": {"size_gb": (1, 30)},
    "log_group": {"retention_days": (1, 14)}, "function": {"reserved_concurrency": (0, None)},
}


def _bad_integer_param(spec: ResourceSpec) -> tuple[str, str] | None:
    """정수여야 하는 실행 인자가 어긋나면 (거부 사유, `종류.인자`)를 돌려준다. 정확한 int가 아니면 `bad_param_type`, 범위 밖이면 `bad_param_range`."""
    for key, (low, high) in INTEGER_PARAMS.get(spec.kind, {}).items():
        value = spec.params.get(key)
        if value is None:
            continue
        if type(value) is not int:
            return "bad_param_type", f"{spec.kind}.{key}"
        if value < low or (high is not None and value > high):
            return "bad_param_range", f"{spec.kind}.{key}"
    return None


def _deny(code: str, *reasons: str) -> Decision:
    return Decision(Verdict.DENY, code, tuple(reasons) or (code,))


def _find_spec(plan: ProvisionPlan, kind: str, name: Any) -> ResourceSpec | None:
    if not isinstance(name, str) or not name:
        return None
    return next((x for x in plan.specs if x.kind == kind and x.name == name), None)


def _ssm_only_access(instance: ResourceSpec, plan: ProvisionPlan) -> bool:
    """공인 IP를 허용하는 유일한 경우: 같은 계획 안에 **인바운드 규칙이 정확히 0개인 보안 그룹**과 **EC2 역할(SSM 정책 고정)에 연결된 인스턴스 프로파일**이 있고
    인스턴스가 둘을 이름으로 가리킬 때. 가리키는 대상이 계획에 없거나 인바운드가 비어 있다고 확인되지 않으면 허용하지 않는다."""
    sg = _find_spec(plan, "security_group", instance.params.get("security_group"))
    prof = _find_spec(plan, "instance_profile", instance.params.get("instance_profile"))
    if sg is None or prof is None:
        return False
    ingress = sg.params.get("ingress")
    if not isinstance(ingress, list) or ingress or sg.params.get("egress_ports") != [443]:      # 인바운드 0개 + 아웃바운드 443(SSM 에이전트가 AWS에 닿는 경로)
        return False
    role = _find_spec(plan, "role", prof.params.get("role"))
    return (role is not None and role.params.get("trust_service") == "ec2.amazonaws.com"
            and role.params.get("managed_policy_arns") == [SSM_POLICY_ARN])        # 접속 정책이 정확히 1개(없거나 다르면 "SSM으로만 접속"이 성립하지 않는다)


def _check_design_kind(s: ResourceSpec, plan: ProvisionPlan, profile: Any = None) -> Decision | None:
    """설계서의 새 자원 종류(DB·보안 그룹·접속용 역할·인스턴스 프로파일) 검사. 해당 없는 종류·값이 없는 기존 계획은 그대로 통과시킨다."""
    p = s.params
    allowed = PLAN_PARAM_FIELDS.get(s.kind)
    if allowed is not None:                                                  # volume·log_group·function도 허용 목록 밖의 키는 거부(새 종류만 검사하던 불균일)
        for key in sorted(p):
            if key not in allowed:
                return _deny("unknown_field", f"unknown_field:{s.kind}.{key}")
    if s.kind == "db_instance":
        for key in sorted(p):
            if key not in DB_PARAMS:                                         # 예: master_password — 비밀번호는 계획 어디에도 있을 수 없다(관리형 비밀 사용)
                return _deny("unknown_field", f"unknown_field:db_instance.{key}")
        if p.get("engine") not in DB_ENGINES:
            return _deny("db_engine_not_allowed", f"db_engine_not_allowed:{p.get('engine')}")
        if p.get("engine") != profile_get(profile, "needs", "db_engine"):                # 분석 결과와 다른 엔진·분석이 모르는 엔진은 만들지 않는다(DB는 설계서 경로에만 있으므로 모든 계획에 적용)
            return _deny("db_engine_mismatch", "db_engine_mismatch")
        if p.get("instance_class") not in DB_CLASSES:
            return _deny("db_class_not_allowed", f"db_class_not_allowed:{p.get('instance_class')}")
        size = p.get("allocated_storage_gb")
        if type(size) is not int:
            return _deny("bad_param_type", "bad_param_type:db_instance.allocated_storage_gb")
        if size > DB_STORAGE_GB[1]:
            return _deny("db_storage_too_large", f"db_storage_too_large:{size}>{DB_STORAGE_GB[1]}")
        if size < DB_STORAGE_GB[0]:
            return _deny("bad_param_range", "bad_param_range:db_instance.allocated_storage_gb")
        if p.get("publicly_accessible") is not False:                        # 명시적으로 False일 때만(값이 없어도 거부)
            return _deny("db_public", "db_public")
        if p.get("storage_encrypted") is not True:
            return _deny("db_not_encrypted", "db_not_encrypted")
        if p.get("multi_az") is not False:
            return _deny("db_multi_az", "db_multi_az")
    elif s.kind == "security_group":
        for key in sorted(p):
            if key not in ("ingress", "egress_ports"):
                return _deny("unknown_field", f"unknown_field:security_group.{key}")
        if p.get("ingress") != []:                                           # 인바운드는 정확히 0개(값이 없거나 목록이 아니어도 거부)
            return _deny("sg_ingress_not_allowed", "sg_ingress_not_allowed")
        if p.get("egress_ports") != [443]:                                   # 값이 없어도 거부(아웃바운드 443이 빠지면 SSM 접속 경로가 성립하지 않는다)
            return _deny("sg_egress_not_allowed", "sg_egress_not_allowed")
    elif s.kind == "role" and p:
        for key in sorted(p):
            if key not in ("trust_service", "managed_policy_arns"):
                return _deny("iam_policy_not_allowed", f"iam_policy_not_allowed:{key}")
        if "trust_service" in p and p["trust_service"] not in ROLE_TRUST_SERVICES:
            return _deny("iam_policy_not_allowed", "iam_policy_not_allowed:trust_service")
        arns = p.get("managed_policy_arns", [])
        if not isinstance(arns, list) or any(a != SSM_POLICY_ARN for a in arns):
            return _deny("iam_policy_not_allowed", "iam_policy_not_allowed:managed_policy_arns")
        if p.get("trust_service") == "ec2.amazonaws.com" and arns != [SSM_POLICY_ARN]:     # 접속용 역할은 SSM 정책 **정확히 1개**(목록을 지워도 통과하던 빈틈)
            return _deny("iam_policy_not_allowed", "iam_policy_not_allowed:ssm_policy_required")
    elif s.kind == "instance_profile":
        for key in sorted(p):
            if key != "role":
                return _deny("unknown_field", f"unknown_field:instance_profile.{key}")
        if _find_spec(plan, "role", p.get("role")) is None:
            return _deny("profile_role_mismatch", "profile_role_mismatch")
    return None


def _check_digest(approval: Approval, plan: ProvisionPlan, profile: Any, design: Any) -> Decision | None:
    """생성 승인의 내용 지문 검사(S0 3절). 통과하면 None, 아니면 거부 판정을 돌려준다.
    - 지문이 없거나(None) 문자열이 아니거나 비어 있으면 `approval_digest_missing` — **지문이 있을 때만 비교하는 조건부 검사는 금지**(plan_id만 맞춘 승인으로 바뀐 계획이 실행되는 경로)
    - 실행 직전에 다시 계산한 값과 다르면 `design_not_in_plan`(자원 추가·값 변경·태그 변경·다른 설계서 모두)"""
    saved = approval.plan_digest
    if not isinstance(saved, str) or not saved.strip():
        return _deny("approval_digest_missing", "approval_digest_missing")
    if not _DIGEST_FORMAT.fullmatch(saved):                            # 형식이 틀린 값(비정상 유니코드 포함)은 인코딩·비교에 닿기 전에 구조화된 거부
        return _deny("design_not_in_plan", "design_not_in_plan")
    try:
        fresh = plan_digest(plan, profile=profile, design=design)
    except (TypeError, ValueError):                                     # 정규화할 수 없는 값이 끼면 계산할 수 없다 → 실행하지 않는다
        return _deny("digest_uncomputable", "digest_uncomputable")
    if not hmac.compare_digest(saved.encode("utf-8"), fresh.encode("utf-8")):
        return _deny("design_not_in_plan", "design_not_in_plan")
    return None


def evaluate_provision(
    *, cloud: Any, ledger: Ledger, approval: Approval | None, plan: ProvisionPlan, now: datetime,
    policy_version: str, approvers: frozenset[str], policy: ProvisionPolicy = ProvisionPolicy(),
    profile: Any = None, design: Any = None,
) -> Decision:
    if approval is None:                                               # 승인이 없다는 것이 가장 근본적인 이유다 — 복사 가능 여부보다 먼저 가린다
        return _deny("no_approval")
    snap = _safe_snapshot(plan, profile, design)                       # 판정 도중 원본이 바뀌어도 이 복사본으로만 판정한다
    if snap is None:
        return _deny("digest_uncomputable", "digest_uncomputable")
    plan, profile, design = snap
    return _evaluate_on_snapshot(cloud=cloud, ledger=ledger, approval=approval, plan=plan, now=now, policy_version=policy_version,
                                 approvers=approvers, policy=policy, profile=profile, design=design)


def _evaluate_on_snapshot(
    *, cloud: Any, ledger: Ledger, approval: Approval | None, plan: ProvisionPlan, now: datetime,
    policy_version: str, approvers: frozenset[str], policy: ProvisionPolicy, profile: Any, design: Any,
) -> Decision:
    """호출자가 **이미 복사본으로 고정한** plan·profile·design만 받는다(다시 복사하지 않는다). 직접 부르지 말고 `evaluate_provision`·`execute_provision`을 쓴다."""
    # 승인 자체의 유효성(삭제 게이트와 같은 순서). 승인 대상 ID는 계획 ID이고 action은 provision이다.
    if approval is None:
        return _deny("no_approval")
    if not all(isinstance(v, str) and _ID_FORMAT.fullmatch(v) for v in (approval.request_id, approval.resource_id, plan.plan_id)):
        return _deny("bad_identifier", "bad_identifier")                   # 요청 ID·승인 대상 ID·계획 ID는 정해진 형식만(경계 검증)
    if approval.request_id in ledger.spent:
        return _deny("approval_reused")
    if approval.approver not in approvers:
        return _deny("unauthorized_approver")
    if approval.resource_id != plan.plan_id:
        return _deny("resource_mismatch")
    if approval.action != "provision":
        return _deny("action_mismatch")
    if approval.policy_version != policy_version:
        return _deny("policy_version_changed")
    if now >= approval.expires_at:
        return _deny("approval_expired")
    if plan.template_id == DESIGN_TEMPLATE_ID and (design is None or profile is None):
        return _deny("design_required", "design_required")                # 설계서에서 만든 계획은 설계서·분석 결과와 함께 승인·실행해야 한다(지문이 둘을 포함한다)
    if plan.template_id == DESIGN_TEMPLATE_ID:                             # 계획·설계서·분석 결과가 **같은 프로젝트**여야 한다(변환기의 `project_mismatch`를 게이트도 다시 검사 — 변조된 계획이 다른 프로젝트의 분석 결과로 새 지문을 받아 승인되던 빈틈)
        pname = profile_get(profile, "project")
        if not isinstance(pname, str) or not pname or profile_get(design, "project") != pname or plan.project != slug(pname):
            return _deny("project_mismatch", "project_mismatch")
        if not profile_kind_resolved(profile):                         # 분석이 종류를 모르면(unknown·없음) 계획을 만들지 않는다 — 변환기의 `profile_kind_unresolved`를 게이트도 다시 검사(변환을 거치지 않고 직접 넘겨도 막힌다)
            return _deny("profile_kind_unresolved", "profile_kind_unresolved")
    digest_denial = _check_digest(approval, plan, profile, design)     # 승인은 계획 ID **와** 내용 지문에 묶인다(둘 다 맞아야 함)
    if digest_denial is not None:
        return digest_denial

    # 계획 내용(코드가 판정한다. LLM도 계획 작성자도 이 판정을 바꿀 수 없다)
    if not plan.specs:
        return _deny("empty_plan")
    designed = _check_designed_plan(plan)                              # 설계서에서 만든 계획의 구조(자원 수·종류 중복)
    if designed is not None:
        return designed
    if plan.template_id != DESIGN_TEMPLATE_ID:                          # 설계 계획이 아니라면 **알려진 고정 템플릿**이어야 하고, 고정 템플릿은 새 종류(DB·접속용 자원)를 만들 수 없다 —
        if plan.template_id not in TEMPLATE_TITLES:                     # 설계 계획의 템플릿 이름만 바꿔 설계서 필수 검사를 피하지 못하게 한다(자동 리뷰 #52 4차)
            return _deny("template_not_allowed", f"template_not_allowed:{str(plan.template_id)[:40]}")
        for s in plan.specs:
            if s.kind == "db_instance" or _is_access_spec(s):
                return _deny("template_kind_mismatch", f"template_kind_mismatch:{s.kind}")
    today = now.date()
    for s in plan.specs:
        if s.kind not in policy.supported_kinds:
            return _deny("kind_not_supported", f"kind_not_supported:{s.kind}")
        for key in policy.required_tags:
            if not str(s.tags.get(key, "")).strip():
                return _deny("missing_tag", f"missing_tag:{key}")
        if s.tags.get(policy.scope[0]) != policy.scope[1]:
            return _deny("out_of_scope")
        try:
            expires = date.fromisoformat(s.tags["expires"])
        except ValueError:
            return _deny("bad_expiry")
        if expires < today:
            return _deny("expiry_in_past")
        if (expires - today).days > policy.max_ttl_days:
            return _deny("ttl_too_long", f"ttl_too_long:{(expires - today).days}d>{policy.max_ttl_days}d")
        bad_param = _bad_integer_param(s)
        if bad_param:
            return _deny(bad_param[0], f"{bad_param[0]}:{bad_param[1]}")
        if s.kind == "instance":
            forbidden = INSTANCE_FORBIDDEN_PARAMS if (design is not None or not policy.allow_explicit_image_subnet) else INSTANCE_ALWAYS_FORBIDDEN     # 보안 그룹 ID는 **어느 계획에서도**, 이미지·서브넷도 **기본에서 모든 계획에** 금지 —
            for key in sorted(forbidden & set(s.params)):                                           # 템플릿 이름·설계서 유무와 무관하다(자동 리뷰 5차). 기본 서브넷이 없는 계정은 운영자가 정책으로만 열 수 있고(승인 요청문에 값이 보인다), 설계서와 함께 온 계획에는 열어도 금지.
                return _deny("unknown_field", f"unknown_field:instance.{key}")                        # 설계 계획은 설계서 없이는 `design_required`로, 이름을 바꾸면 `template_kind_mismatch`·`template_not_allowed`로 거부된다
            itype = s.params.get("instance_type", "t3.micro")
            if itype not in policy.instance_types:
                return _deny("instance_type_not_allowed", f"instance_type_not_allowed:{itype}")
            ssm_ok = _ssm_only_access(s, plan)
            if s.params.get("public_ip") and not ssm_ok:                        # 공인 IP는 "SSM 접속 + 인바운드 0개"일 때만(S0 결정 8)
                return _deny("public_exposure", "public_exposure:public_ip")
            if (s.params.get("security_group") or s.params.get("instance_profile")) and not ssm_ok:      # 접속용 자원을 가리키면 공인 IP 여부와 무관하게 연결 전체(보안 그룹·역할 신뢰·정책·프로파일)가 맞아야 한다
                return _deny("ssm_access_invalid", "ssm_access_invalid")
            if "imds" in s.params and s.params["imds"] != "required":          # IMDSv2 강제(값을 적었다면 required여야 한다)
                return _deny("imds_not_required", "imds_not_required")
        if s.kind == "function" and s.params.get("url_auth") == "NONE":
            return _deny("public_exposure", "public_exposure:function_url_auth_none")
        if s.kind == "log_group" and not s.name.startswith(policy.log_prefix):
            return _deny("log_group_name_not_allowed", f"log_group_name_not_allowed:{s.name}")
        if s.kind in ("log_group", "role", "function", "db_instance", "security_group", "instance_profile") and not s.name:
            return _deny("name_required", f"name_required:{s.kind}")
        design_denial = _check_design_kind(s, plan, profile)
        if design_denial is not None:
            return design_denial

    if any(_is_access_spec(sp) for sp in plan.specs) and not any(sp.kind == "instance" and _ssm_only_access(sp, plan) for sp in plan.specs):
        return _deny("ssm_access_invalid", "ssm_access_invalid")                # 접속용 자원(보안 그룹·EC2 역할·프로파일)은 서버가 **실제로 써야** 한다 — 서버에서 참조를 지워도 승인되던 빈틈
    fn_roles = {sp.name for sp in plan.specs if sp.kind == "role" and not _is_access_spec(sp)}
    if any(sp.kind == "function" and not (isinstance(sp.params.get("role"), str) and sp.params["role"] in fn_roles) for sp in plan.specs):
        return _deny("function_requires_role", "function_requires_role")        # 함수는 **같은 계획의 실행 역할을 가리켜야** 한다(역할 자원이 있다는 것만으로는 부족 — 함수가 그 역할을 쓰지 않으면 역할 없는 함수가 만들어진다). 자원별 검사 뒤에 둬서 더 구체적인 사유가 먼저 나온다

    for i, sp in enumerate(plan.specs):                                          # 자원마다 식별 태그가 **있고, 이 계획의 자기 순번과 같아야** 한다 — 응답이 유실됐을 때 복구가 같은 계획의 다른 자원(서버의 데이터 볼륨 등)을
        if sp.tags.get(SPEC_TAG) != f"{plan.plan_id}/{i}":                       # 이번 요청의 결과로 오인하지 않게 하는 근거다(누락·중복·순번 불일치를 새 지문으로 승인받는 빈틈, 자동 리뷰 #52 14차). 자원별 검사 뒤에 둬서 더 구체적인 사유가 먼저 나온다
            return _deny("spec_tag_invalid", f"spec_tag_invalid:{i}")

    return _quota_decision(cloud, plan, policy) or Decision(Verdict.ALLOW, "ok", ("ok",))


def _quota_decision(cloud: Any, plan: ProvisionPlan, policy: ProvisionPolicy) -> Decision | None:
    """개수 상한 검사(현재 목록 조회가 실패하면 모른다 → 보류). 통과하면 None. **게이트 때와 시작 등록(`claim`) 뒤에 두 번** 부른다 — 게이트 때의 목록은 낡을 수 있다(다른 배포가 그 사이에 끝나면
    그 자원이 빠진 채 통과한다, 동시 시작 시험의 간헐 실패로 드러남).

    DB(`_DB_KINDS`)는 어댑터 기본 전체 조회에 없다(#114) — **따로 읽어** 센다. DB를 못 읽으면: 이번 계획이 DB를 쓰면 상한을 확인할 수 없으므로 보류(fail-closed),
    DB를 안 쓰면 DB 개수를 세지 못한 채 계속한다(RDS 읽기 권한이 없는 자격에서도 DB 없는 계획이 막히지 않게 — #58 리뷰 R01 잔여, jh3779 제안). 어댑터가 DB를
    기본 조회에도 돌려주면(FakeCloud) 같은 자원을 두 번 세지 않도록 **(종류, ID)**로 합친다 — IAM 역할 이름과 RDS 식별자처럼 종류가 다르면 ID가 같을 수 있어(L1 계약 시험),
    ID만으로 합치면 서로 다른 자원을 하나로 세어 상한을 넘긴다(자동 리뷰 #124)."""
    def in_scope(r: Any) -> bool:
        return r.tags.get(policy.scope[0]) == policy.scope[1]
    try:
        existing = {(r.kind, r.id): r for r in cloud.list_inventory() if in_scope(r)}
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        return Decision(Verdict.HOLD, "collection_failed", ("collection_failed",))
    try:
        existing.update({(r.kind, r.id): r for r in cloud.list_inventory(list(_DB_KINDS)) if in_scope(r)})
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        if any(s.kind == "db_instance" for s in plan.specs):
            return Decision(Verdict.HOLD, "collection_failed", ("collection_failed",))
    if len(existing) + len(plan.specs) > policy.max_in_scope:
        return _deny("quota_exceeded", f"quota_exceeded:{len(existing)}+{len(plan.specs)}>{policy.max_in_scope}")
    return None


# ---------- 4. 실행 ----------
@dataclass
class ProvisionResult:
    status: str                    # CREATED | DEVIATION | DENIED | HELD | FAILED | UNKNOWN
    decision: Decision | None = None
    created: list[str] = field(default_factory=list)
    detail: str = ""
    deviations: list[str] = field(default_factory=list)   # 만든 뒤 확인했더니 계획과 다른 점(자원은 태그·만료가 있어 정리 흐름이 잡는다)


SPEC_TAG = "provision-spec"                                             # 계획 안에서 **자원마다 다른** 식별 태그(`<계획 ID>/<순번>`) — 같은 계획·같은 종류의 자원(서버의 데이터 볼륨과 별도 볼륨 등)을 구별한다


def tag_specs(plan_id: str, specs: list[ResourceSpec]) -> None:
    """계획의 자원마다 식별 태그를 붙인다(승인 지문이 태그까지 덮으므로 승인 뒤에 바꿀 수 없다)."""
    for i, s in enumerate(specs):
        s.tags[SPEC_TAG] = f"{plan_id}/{i}"


@dataclass
class CreateIntentLog:
    """생성 호출 **전에** 의도를 먼저 적는다(프로세스가 죽은 뒤 확정하기 위한 기록, S0 C2). 정리 쪽 `executor.IntentLog`와 같은 방식 — 영속화는 `FileIntentLog`가 한다.
    자원마다 단계: `intent`(호출 전) → `created`(클라우드에 반영된 것을 확인, **아직 재확인 전**) → `verified`(생성 뒤 재확인 통과) 또는 `deviated`(재확인에서 계획과 다름).
    확실히 만들어지지 않았으면 `failed`. **재확인을 통과하기 전에는 완료로 적지 않는다** — 재시작 뒤 `created` 자원은 저장해 둔 사양으로 다시 검사한다."""
    entries: list[dict[str, Any]] = field(default_factory=list)
    claim_guard: Callable[[], str | None] | None = field(default=None, compare=False, repr=False)      # `claim`이 시작 등록 직전에 부르는 추가 검사: 막아야 하면 보류 코드, 아니면 None

    def begin(self, plan_id: str, total: int) -> None:
        self.entries.append({"plan_id": plan_id, "index": -1, "kind": "plan", "name": "", "phase": "begin", "total": total, "resource_id": ""})

    def record(self, plan_id: str, index: int, spec: ResourceSpec, at: datetime | None = None) -> None:
        self.entries.append({"plan_id": plan_id, "index": index, "kind": spec.kind, "name": spec.name, "params": copy.deepcopy(spec.params),
                             "phase": "intent", "resource_id": "", "at": at.isoformat() if at is not None else "",
                             "spec_tag": spec.tags.get(SPEC_TAG)})       # `at`: 호출 직전 시각(재시작 뒤 조회 지연과 구분하는 데 쓴다)

    def _entry(self, plan_id: str, index: int) -> dict[str, Any] | None:
        return next((e for e in reversed(self.entries) if e["plan_id"] == plan_id and e["index"] == index), None)

    def _set(self, plan_id: str, index: int, phase: str, **extra: Any) -> None:
        e = self._entry(plan_id, index)
        if e is not None:
            e["phase"] = phase
            e.update(extra)

    def created(self, plan_id: str, index: int, resource_id: str) -> None:
        self._set(plan_id, index, "created", resource_id=resource_id)

    def verified(self, plan_id: str, index: int) -> None:
        self._set(plan_id, index, "verified")

    def deviated(self, plan_id: str, index: int, deviations: list[str]) -> None:
        self._set(plan_id, index, "deviated", deviations=list(deviations))

    def failed(self, plan_id: str, index: int) -> None:
        self._set(plan_id, index, "failed")

    def confirm_pending_failed(self, plan_id: str, confirmed_by: str, confirmed_at: str) -> list[int]:
        """**사람이** 콘솔에서 확인한 뒤, 지금 **여전히 `intent`**(호출만 적고 반영을 모름)인 자원을 "만들어지지 않았다"로 확정한다(누가·언제를 기록에 남긴다). 확정한 자원 인덱스를 돌려준다.
        **판단과 전이를 한 번에 한다**(`FileIntentLog`는 이 전체를 하나의 배타 잠금 안에서): 그 사이 복구가 `created`로 바꾼 자원은 `intent`가 아니므로 건드리지 않는다.
        남은 것이 없을 때만(`intent`·`created`가 하나도 없을 때) 배포를 끝낸 것으로 적는다."""
        done: list[int] = []
        for index in sorted({e["index"] for e in self.entries if e["plan_id"] == plan_id and e["index"] >= 0}):
            e = self._entry(plan_id, index)
            if e is not None and e["phase"] == "intent":
                self._set(plan_id, index, "failed", confirmed_by=confirmed_by, confirmed_at=confirmed_at)
                done.append(index)
        if any(e["plan_id"] == plan_id for e in self.entries) and not any(e["plan_id"] == plan_id and e["phase"] in ("intent", "created") for e in self.entries):
            self._set(plan_id, -1, "finished")                                  # (`self.has`·`self.finish`는 파일 기록에서 다시 읽거나 따로 저장해 이 변경을 덮으므로 쓰지 않는다)
        return done

    def finish(self, plan_id: str) -> None:
        """배포가 **확정됐다**(모든 자원이 확인·판정됐거나 확실히 만들어지지 않았다). 이 전까지 시작한 배포는 "진행 중"이라 새 배포를 막는다."""
        self._set(plan_id, -1, "finished")

    def release(self, plan_id: str) -> bool:
        """시작 등록(`begin`)만 있고 **자원 의도를 하나도 적지 않은** 계획의 등록을 **취소**한다(아무것도 만들지 않았다 → 같은 계획·같은 승인으로 다시 시도할 수 있다). 자원 기록이 하나라도 있으면
        취소하지 않고 False를 돌려준다(생성이 시작됐을 수 있다). 상한 재검사가 일시적 조회 실패(`HOLD`)나 상한 초과(`DENY`)로 멈출 때 쓴다 — `finish`는 계획을 '이미 시작함'으로 남겨 재시도를 막는다."""
        mine = [e for e in self.entries if e["plan_id"] == plan_id]
        if not mine or any(e["index"] != -1 or e["phase"] != "begin" for e in mine):
            return False
        self.entries[:] = [e for e in self.entries if e["plan_id"] != plan_id]
        return True

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """이 안에서는 **다른 실행이 이 기록을 바꾸지 못한다**(복구가 클라우드를 읽고 결과를 적는 동안 사람의 미생성 확정·새 배포 시작이 끼어들지 못하게). 메모리 기록은 하나의 실행만 쓰므로 아무 일도 하지 않는다."""
        yield

    def has(self, plan_id: str) -> bool:
        """이 계획의 기록이 있는가(시작했다면 같은 계획·같은 승인으로 다시 실행하지 않는다)."""
        return any(e["plan_id"] == plan_id for e in self.entries)

    def claim(self, plan_id: str, total: int) -> str | None:
        """**검사와 시작 등록을 한 번에** 한다: 이미 시작한 계획이면 `already_started`, 확정하지 못한 다른 배포가 있으면 `unresolved_deployment`를 돌려주고(등록하지 않음),
        아니면 시작을 등록(`begin`)하고 None을 돌려준다. `FileIntentLog`는 이 전체를 하나의 배타 잠금 안에서 해 두 실행이 동시에 들어와도 하나만 통과한다."""
        if self.has(plan_id):
            return "already_started"
        if self.unresolved(exclude=plan_id):
            return "unresolved_deployment"
        if self.claim_guard is not None:                                        # 호출자가 정한 추가 검사(예: 감사 기록의 끝나지 않은 복구·확정) — `FileIntentLog`에서는 **이 잠금 안에서** 최신 상태로 본다
            blocked = self.claim_guard()
            if blocked is not None:
                return blocked
        self.begin(plan_id, total)
        return None

    def unresolved(self, exclude: str | None = None) -> list[str]:
        """**끝나지 않았거나 확정하지 못한** 배포의 계획 ID(기록 순서, 중복 없음) — 시작만 하고 끝나지 않았거나(`begin`, 실행 중이거나 죽음), 호출만 적고 반영을 모르거나(`intent`), 반영은 알지만 재확인 전(`created`)이다.
        이것이 있으면 새 배포를 시작하지 않는다(서로 다른 계획이 동시에 개수 상한을 함께 넘지 않게)."""
        out: list[str] = []
        for e in self.entries:
            if e["phase"] in ("begin", "intent", "created") and e["plan_id"] != exclude and e["plan_id"] not in out:      # `begin`: 시작은 했지만 아직 끝나지 않은(첫 의도 기록 전 포함) 배포
                out.append(e["plan_id"])
        return out

    def to_list(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self.entries]

    @classmethod
    def from_list(cls, data: list[dict[str, Any]]) -> "CreateIntentLog":
        return cls([copy.deepcopy(e) for e in data])


class IntentLogCorrupt(ValueError):
    """의도 기록 파일을 읽을 수 없다. 무시하고 새로 시작하면 중복 생성을 막을 근거가 사라지므로 **멈춘다**(사람이 확인한다)."""


class FileIntentLog(CreateIntentLog):
    """`CreateIntentLog`를 파일에 **바꿀 때마다** 저장한다(의도는 클라우드 호출 전에 디스크에 있다). 임시 파일에 쓰고 `fsync` 뒤 `os.replace`로 바꿔 쓰다 죽어도 반쯤 쓰인 파일이 남지 않는다.
    **여러 프로세스가 같은 파일을 써도 서로의 기록을 지우지 않는다**: 바꿀 때마다 파일 잠금(`<경로>.lock`, `flock`) 안에서 **최신 내용을 다시 읽고 → 바꾸고 → 저장**하며, 읽을 때도 최신 내용을 본다.
    한 객체는 한 스레드에서만 쓴다(스레드마다 따로 연다). 저장하지 못하면(`OSError`) 예외가 그대로 나가 클라우드를 부르기 전에 멈춘다. 읽을 수 없으면 `IntentLogCorrupt`."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        super().__init__()
        if fcntl is None:
            raise RuntimeError("파일 잠금(fcntl)을 지원하지 않는 환경에서는 FileIntentLog를 쓸 수 없다")
        self.path = Path(path)
        self._lock_path = Path(str(path) + ".lock")
        self._held = False
        self._refresh()

    @contextlib.contextmanager
    def _locked(self, exclusive: bool) -> Iterator[None]:
        if self._held:                                                          # 이미 잠금 안(바꾸는 동안 내부 조회)
            yield
            return
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            self._held = True
            try:
                yield
            finally:
                self._held = False
        finally:
            os.close(fd)                                                        # 닫으면 잠금이 풀린다

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """파일 잠금을 **끝까지 쥔다**: 안에서 하는 읽기·바꾸기는 모두 이 잠금 안에서 일어나고(재진입), 다른 프로세스의 확정·시작 등록·복구는 이 블록이 끝날 때까지 기다린다.
        복구가 클라우드를 읽고 `created`를 적기 전에 사람의 미생성 확정이 끼어들어 계획이 `finished`가 되고 새 배포가 시작되는 틈을 없앤다(자동 리뷰 #53 12차)."""
        with self._locked(True):
            self._load()
            yield

    def _load(self) -> None:
        if not self.path.exists():
            self.entries = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, list) or not all(isinstance(e, dict) and {"plan_id", "index", "phase"} <= set(e) for e in data):
                raise ValueError("목록이 아니거나 항목 모양이 다르다")
        except (OSError, ValueError) as exc:
            raise IntentLogCorrupt(f"의도 기록을 읽을 수 없다: {self.path}") from exc
        self.entries = data

    def _refresh(self) -> None:
        with self._locked(False):
            self._load()

    def _write(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.entries, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _mutating(self, fn: Any, *args: Any) -> None:
        with self._locked(True):
            self._load()                                                        # 다른 프로세스가 쓴 최신 내용 위에서 바꾼다
            fn(*args)
            self._write()

    # 읽기: 항상 최신 파일 내용을 본다
    def _entry(self, plan_id: str, index: int) -> dict[str, Any] | None:
        if not self._held:
            self._refresh()
        return super()._entry(plan_id, index)

    def has(self, plan_id: str) -> bool:
        self._refresh()
        return super().has(plan_id)

    def unresolved(self, exclude: str | None = None) -> list[str]:
        self._refresh()
        return super().unresolved(exclude)

    def to_list(self) -> list[dict[str, Any]]:
        self._refresh()
        return super().to_list()

    # 쓰기: 잠금 안에서 읽고-바꾸고-저장
    def claim(self, plan_id: str, total: int) -> str | None:
        with self._locked(True):                                                # 최신 기록 읽기 → 시작·미확정 검사 → 시작 저장을 **하나의 배타 잠금**으로(다른 실행이 사이에 끼어들 수 없다)
            self._load()
            return super().claim(plan_id, total)

    def begin(self, plan_id: str, total: int) -> None:
        self._mutating(super().begin, plan_id, total)

    def record(self, plan_id: str, index: int, spec: ResourceSpec, at: datetime | None = None) -> None:
        self._mutating(super().record, plan_id, index, spec, at)

    def created(self, plan_id: str, index: int, resource_id: str) -> None:
        self._mutating(super().created, plan_id, index, resource_id)

    def verified(self, plan_id: str, index: int) -> None:
        self._mutating(super().verified, plan_id, index)

    def deviated(self, plan_id: str, index: int, deviations: list[str]) -> None:
        self._mutating(super().deviated, plan_id, index, deviations)

    def failed(self, plan_id: str, index: int) -> None:
        self._mutating(super().failed, plan_id, index)

    def finish(self, plan_id: str) -> None:
        self._mutating(super().finish, plan_id)

    def release(self, plan_id: str) -> bool:
        with self._locked(True):
            self._load()
            changed = super().release(plan_id)
            if changed:
                self._write()
            return changed

    def confirm_pending_failed(self, plan_id: str, confirmed_by: str, confirmed_at: str) -> list[int]:
        with self._locked(True):                                                # 최신 기록 읽기 → 지금도 `intent`인 것만 확정 → 계획 종료 판단 → 저장을 **하나의 배타 잠금**으로
            self._load()
            before = copy.deepcopy(self.entries)
            done = super().confirm_pending_failed(plan_id, confirmed_by, confirmed_at)
            if self.entries != before:
                self._write()
            return done


@dataclass
class ResumeResult:
    status: str                                                            # CREATED | PARTIAL | NOT_CREATED | DEVIATION | UNKNOWN | NO_RECORD
    created: list[str] = field(default_factory=list)                       # 클라우드에 있는 것으로 확인된 자원 ID(계획 순서) — 이탈·확인 불가인 것도 포함(있다는 사실과 정상이라는 판정은 다르다)
    missing: list[int] = field(default_factory=list)                       # 만들어지지 않은 것으로 **확인된** 자원의 계획 인덱스(시도하지 않았거나 요청이 반영되지 않음)
    unknown: list[int] = field(default_factory=list)                       # 반영 여부 또는 재확인 결과를 알 수 없는 자원 — 만들어지지 않았다고도, 정상이라고도 추정하지 않는다
    deviations: list[str] = field(default_factory=list)                    # 생성 뒤 재확인에서 계획과 다르다고 나온 항목


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


RESUME_STARTED = "resume:started"
CONFIRM_REQUESTED = "confirm_not_created:requested"
_AUDIT_PAIRS = ((RESUME_STARTED, "resume:"), (CONFIRM_REQUESTED, "confirm_not_created"))     # (쓰기 전 기록 코드, 끝 기록 코드의 접두어)


def audit_incomplete_detail(audit: AuditLog) -> dict[str, dict[str, int]]:
    """쓰기 전 기록(`resume:started`·`confirm_not_created:requested`)은 있는데 **끝 기록이 없는** 계획 ID와, 그 계획에서 **끝나지 않은 시작 기록의 종류별 개수** — 상태를 바꾼 뒤(또는 바꾸는 중)
    감사 기록 단계에서 죽은 것이다. 사람의 확인(`--acknowledge-audit-gap`)이 종류마다 알맞은 끝 기록을 남기려면 종류와 개수를 알아야 한다(자동 리뷰 #77 2차)."""
    pending: dict[tuple[str, str], int] = {}
    for e in audit.entries:
        if e["event"] != "resumed":
            continue
        for start, done_prefix in _AUDIT_PAIRS:
            key = (start, e["resource_id"])
            if e["code"] == start:
                pending[key] = pending.get(key, 0) + 1
            elif e["code"].startswith(done_prefix) and e["code"] != start and pending.get(key, 0) > 0 and (start != CONFIRM_REQUESTED or e["code"] == "confirm_not_created"):
                pending[key] -= 1
    out: dict[str, dict[str, int]] = {}
    for (start, rid), n in sorted(pending.items()):
        if n > 0:
            out.setdefault(rid, {})[start] = n
    return out


def audit_incomplete(audit: AuditLog) -> list[str]:
    """쓰기 전 기록(`resume:started`·`confirm_not_created:requested`)은 있는데 **끝 기록이 없는** 계획 ID — 상태를 바꾼 뒤(또는 바꾸는 중) 감사 기록 단계에서 죽은 것이다.
    시작할 때 부르면 "누가·언제 확정했는지 체인에 없는" 확정을 찾아 사람이 다시 확인할 수 있다. **이전 실행의 불일치를 보려면 `audit.FileAuditLog`(append마다 디스크에 저장)를 쓴다** — 메모리 `AuditLog`는 프로세스가 죽으면 시작 기록도 사라져 이 함수가 아무것도 찾지 못한다(자동 리뷰 #53 15차)."""
    return sorted(audit_incomplete_detail(audit))


def resume_provision(*, cloud: Any, plan_id: str, intents: CreateIntentLog, audit: AuditLog, now: datetime | None = None, settle: timedelta = SETTLE_WINDOW,
                     polls: int = RESUME_POLLS, poll_seconds: float = RESUME_POLL_SECONDS, sleep: Callable[[float], None] = time.sleep) -> ResumeResult:
    """복구(`_resume_provision`)를 **기록의 배타 잠금 안에서** 한다 — 클라우드를 읽는 동안과 결과를 적을 때까지 사람의 `confirm_not_created`·새 배포의 `claim`이 기다린다(조회와 기록 사이의 틈 없음).
    잠금을 쥔 채 클라우드를 읽으므로 조회가 오래 걸리면 다른 실행도 그만큼 기다린다(어댑터의 조회 시간 제한이 상한이다).
    **감사 기록은 쓰기 전 기록(write-ahead)이다**(정경님 리뷰 #53, 자동 리뷰 14차): 상태를 바꾸기 **전에** `resumed`/`resume:started`를 남기고, 끝난 뒤 `resumed`/`resume:<상태>`(자원 ID·계획 인덱스 목록 포함)를 남긴다.
    시작 기록이 실패하면 아무것도 바꾸지 않고 예외가 나가며, 상태를 바꾼 뒤 죽으면 **시작만 있고 끝이 없는 불일치**가 체인에 남아 `audit_incomplete`로 찾을 수 있다(조용히 사라지지 않는다)."""
    audit.append("resumed", resource_id=plan_id, code=RESUME_STARTED, details={})
    with intents.exclusive():
        res = _resume_provision(cloud=cloud, plan_id=plan_id, intents=intents, now=now, settle=settle, polls=polls, poll_seconds=poll_seconds, sleep=sleep)
    audit.append("resumed", resource_id=plan_id, code=f"resume:{res.status}",
                 details={"created": list(res.created), "missing": list(res.missing), "unknown": list(res.unknown), "deviations": list(res.deviations)})
    return res


def _resume_provision(*, cloud: Any, plan_id: str, intents: CreateIntentLog, now: datetime | None, settle: timedelta,
                      polls: int, poll_seconds: float, sleep: Callable[[float], None]) -> ResumeResult:
    """프로세스가 중간에 죽은 뒤 **확정만** 한다: 의도만 남은 자원은 클라우드를 읽어 **이 배포의 계획 ID 태그**가 붙은 자원이 있는지 보고, 있으면(또는 `created`로 남아 있으면) **저장해 둔 사양으로
    생성 뒤 재확인을 다시 한다** — 재확인을 통과해야 `verified`로 적는다(이탈은 `DEVIATION`, 읽지 못하면 `UNKNOWN`). 새로 만들지 않는다.
    남은(만들어지지 않은) 자원은 이 함수가 만들지 않는다 — 이미 쓰인 승인으로 같은 계획을 다시 만들면 만들어진 자원이 중복되므로, 필요하면 새 배포·새 승인으로 한다.
    **목록 조회는 늦게 반영될 수 있다**(자동 리뷰): 의도를 적은 지 `settle`(기본 10분) 안이면 목록을 `polls`번까지 다시 읽는다(창은 **재조회 횟수만** 정한다 — 근거 없는 가정이라 판정에 쓰지 않는다).
    그래도 안 보이면 **시간이 얼마나 지났든 "없음"으로 확정하지 않고 `UNKNOWN`**으로 둔다(실패로 확정하면 나중에 보이는 처음 자원과 새 배포의 자원이 두 벌이 된다). 미생성 확정은 **사람이
    콘솔에서 확인한 뒤 `confirm_not_created`**로만 한다. 모든 자원이 확정되면 배포를 끝낸 것으로 적는다(`finish`)."""
    now = _aware(now if now is not None else datetime.now(timezone.utc))
    head = intents._entry(plan_id, -1)
    if head is None:
        return ResumeResult("NO_RECORD")
    created: list[str] = []
    missing: list[int] = []
    unknown: list[int] = []
    deviations: list[str] = []
    for i in range(int(head["total"])):
        e = intents._entry(plan_id, i)
        if e is None or e["phase"] == "failed":                             # 시도하지 않았거나 확실히 만들어지지 않았다
            missing.append(i)
            continue
        if e["phase"] == "intent":                                          # 호출만 적고 반영을 모른다 → 읽어서 확인
            at = datetime.fromisoformat(e["at"]) if e.get("at") else None
            young = at is None or (now - _aware(at)) < settle                  # 시각을 모르면 창 안으로 본다(단정하지 않는다)
            mine = None
            listed = tagless = False
            for attempt in range(polls if young else 1):
                if attempt:
                    sleep(poll_seconds)
                try:
                    found = [r for r in cloud.list_inventory([e["kind"]]) if r.id not in created]
                except (CloudTimeout, CloudUnavailable):
                    continue
                listed = True
                own = [r for r in found if r.tags.get("provision-id") == plan_id and (e.get("spec_tag") is None or r.tags.get(SPEC_TAG) == e["spec_tag"])]
                mine = own[0] if len(own) == 1 else None                    # 식별 태그(`provision-spec`)가 같은 후보가 **정확히 하나**일 때만 이번 요청의 결과로 인정한다(서버의 데이터 볼륨을 별도 볼륨으로 오인하지 않게, 후보가 여럿이면 모름)
                tagless = bool(e["name"]) and any(r.id == e["name"] and "provision-id" not in r.tags for r in found)
                if mine is not None or tagless:
                    break
            if mine is not None:
                intents.created(plan_id, i, mine.id)
                e = intents._entry(plan_id, i) or e
            else:
                unknown.append(i)                                           # 안 보인다 ≠ 만들어지지 않았다(목록은 늦거나 누락될 수 있고, 일관성 창 10분은 근거 없는 가정이다) — 시간이 얼마나 지났든 빈 목록만으로 `failed`로 확정하지 않는다.
                continue                                                    # 사람이 콘솔에서 확인한 뒤 `confirm_not_created`로 확정할 때까지 새 배포를 막는다(자동 리뷰 #53 10차)
        rid = e["resource_id"]
        if e["phase"] == "created":                                         # 반영은 알지만 재확인 전(죽은 뒤) → 저장해 둔 사양으로 다시 확인한다
            if "params" not in e:
                created.append(rid)
                unknown.append(i)
                continue
            found_dev = _post_check(cloud, ResourceSpec(e["kind"], e["name"], {}, copy.deepcopy(e["params"])), rid)
            if not found_dev:
                intents.verified(plan_id, i)
            elif any(d.startswith("post_check_unavailable") for d in found_dev):
                created.append(rid)
                unknown.append(i)
                continue
            else:
                intents.deviated(plan_id, i, found_dev)
                created.append(rid)
                deviations.extend(found_dev)
                continue
        created.append(rid)
        if e["phase"] == "deviated":
            deviations.extend(e.get("deviations", []))
    status = "UNKNOWN" if unknown else "DEVIATION" if deviations else "CREATED" if not missing else "NOT_CREATED" if not created else "PARTIAL"
    if not unknown:
        intents.finish(plan_id)                                             # 모든 자원이 확정됐다 → 진행 중이 아니다(새 배포를 막지 않는다)
    return ResumeResult(status, created, missing, unknown, deviations)


def confirm_not_created(intents: CreateIntentLog, *, plan_id: str, confirmed_by: str, audit: AuditLog, at: datetime | None = None) -> list[int]:
    """**사람이 클라우드 콘솔에서 확인한 뒤** 의도만 남은 자원(`intent`)이 만들어지지 않았다고 확정한다(누가·언제를 기록에 남김). 돌려주는 값은 확정한 자원 인덱스.
    - `confirmed_by`가 비면 `ValueError`(아무것도 바꾸지 않는다). 이름 없는 확정은 허용하지 않는다.
    - **이미 만들어진 것을 아는(`created`) 자원은 건드리지 않는다** — 그 자원은 재확인(`resume_provision`)으로만 확정한다. 남은 것이 없을 때만 배포를 끝낸 것으로 적는다.
    - 확정한 뒤에 그 자원이 목록에 나타나도 다시 보지 않는다 — 확인은 사람의 책임이다(그래서 콘솔 확인 뒤에만 호출한다).
    - **누가·언제 확정했는지를 `audit`(해시 체인)에 쓰기 전 기록으로 남긴다**(`actor` = 확인한 사람): 상태를 바꾸기 **전에** `confirm_not_created:requested`를, 바꾼 뒤 `confirm_not_created`(확정한 인덱스)를 남긴다.
      요청 기록이 실패하면 아무것도 바꾸지 않고 예외가 나가며, 바꾼 뒤 죽으면 요청만 있고 완료가 없는 불일치가 체인에 남아 `audit_incomplete`로 찾을 수 있다 — 평문 기록 파일만으로는 사후 검증이 안 된다(정경님 리뷰 #53)."""
    if not isinstance(confirmed_by, str) or not confirmed_by.strip():
        raise ValueError("미생성 확정에는 확인한 사람의 이름이 필요하다")
    stamp = (at if at is not None else datetime.now(timezone.utc)).isoformat()
    audit.append("resumed", resource_id=plan_id, actor=confirmed_by.strip(), code=CONFIRM_REQUESTED, details={"confirmed_at": stamp})   # **바꾸기 전에** 먼저 남긴다 — 이 기록이 실패하면 상태는 그대로다
    done = intents.confirm_pending_failed(plan_id, confirmed_by.strip(), stamp)        # 목록을 읽는 일과 바꾸는 일을 나누지 않는다(그 사이 복구가 `created`로 바꾼 자원을 덮지 않게)
    audit.append("resumed", resource_id=plan_id, actor=confirmed_by.strip(), code="confirm_not_created",
                 details={"confirmed_indexes": list(done), "confirmed_at": stamp})                         # 확정한 사람·시각·인덱스(아무것도 바뀌지 않았어도 사람이 확정을 시도했다는 사실은 남긴다)
    return done


def _ids_before_create(cloud: Any, plan: ProvisionPlan) -> set[str] | None:
    """생성 직전의 자원 ID 집합. 모르면 None(복구가 아무것도 인정하지 않고 UNKNOWN). DB(`_DB_KINDS`)는 기본 조회에 없으므로(#114) **이번 계획이 DB를 만들 때만**
    따로 읽는다 — 이전 배포의 DB를 이번 요청의 결과로 오인하지 않게. DB를 쓰지 않는 계획은 RDS 읽기 권한이 없어도 영향이 없다."""
    try:
        ids = {r.id for r in cloud.list_inventory()}
    except (CloudTimeout, CloudUnavailable):
        return None
    if any(s.kind == "db_instance" for s in plan.specs):
        try:
            ids |= {r.id for r in cloud.list_inventory(["db_instance"])}
        except (CloudTimeout, CloudUnavailable, AccessDenied):
            return None                                                       # DB 계획인데 DB를 못 읽으면 '모름' — 복구가 DB를 찾지 않는다
    return ids


def _find_created(cloud: Any, plan: ProvisionPlan, spec: ResourceSpec, known: list[str], before: set[str] | None) -> str | None:
    """응답이 유실됐을 때 반영 여부를 다시 조회한다(같은 계획 ID 태그 또는 이름으로 찾는다).
    **이번 실행이 만들기 전에 이미 있던 자원은 인정하지 않는다**(`before` = 생성 직전의 자원 ID 집합): 계획 ID는 프로젝트 이름과 분 단위 시각이라 같은 분에 다시 배포하면 이전 배포의
    자원이 같은 계획 ID를 가진다 — 그것을 이번 요청의 결과로 오인하면 만들어지지 않은 자원을 `CREATED`로 보고한다. `before`를 알 수 없으면(None) 구분할 수 없으므로 찾지 않는다.
    **후보가 정확히 하나일 때만** 이번 요청의 결과로 인정한다 — 자원에 식별 태그(`provision-spec`)가 있으면 그것까지 같아야 하고(서버의 데이터 볼륨은 서버의 태그를 달고 있어 별도 볼륨과 구별된다),
    식별 태그가 없는 계획(손으로 쓴 계획)에서 같은 종류의 후보가 둘 이상이면 어느 것이 이번 요청의 결과인지 알 수 없으므로 `None`(모름 → `UNKNOWN`)이다."""
    if before is None:
        return None
    spec_tag = spec.tags.get(SPEC_TAG)
    found: list[str] = []
    try:
        for r in cloud.list_inventory([spec.kind]):
            if r.id in known or r.id in before:
                continue
            owner_tag = r.tags.get("provision-id")
            if owner_tag is not None:                                   # 태그를 읽을 수 있으면 **계획 ID가 같을 때만** 이번 배포의 것이다(이름이 같아도 다른 배포의 자원은 인정하지 않는다)
                if owner_tag == plan.plan_id and (spec_tag is None or r.tags.get(SPEC_TAG) == spec_tag):
                    found.append(r.id)
                continue
            if spec.name and r.id == spec.name:                         # 태그를 못 읽는 환경에서만 이름으로 찾는다
                found.append(r.id)
    except (CloudTimeout, CloudUnavailable):
        return None
    return found[0] if len(found) == 1 else None


# 생성 뒤 값 재확인에서 새 자원 종류가 **갖춰야 하는 속성**(어댑터가 만든 자원 객체의 속성 이름 = 계획 인자 이름).
# 어댑터(DB·보안 그룹·접속용 역할·프로파일)는 아래 속성을 읽을 수 있게 만들어야 한다 — 읽을 수 없으면 `post_check_unavailable`로 기록(확인하지 못한 것을 정상으로 보지 않는다).
def _expected_attrs(spec: ResourceSpec) -> dict[str, Any]:
    p = spec.params
    if spec.kind == "security_group":
        return {"ingress": [], "egress_ports": [443]}                                   # 아웃바운드 443만(SSM 접속 경로)이 실제로 적용됐는지도 읽는다
    if spec.kind == "db_instance":
        return {"engine": p.get("engine"), "instance_class": p.get("instance_class"), "publicly_accessible": False,
                "storage_encrypted": True, "multi_az": False}
    if spec.kind == "role":
        want = {k: p[k] for k in ("trust_service", "managed_policy_arns") if k in p}      # 고정 템플릿의 함수용 역할은 인자가 없어 확인할 속성도 없다
        if "trust_service" in p:                                                           # 접속용 역할: 신뢰 정책 전체가 정확히 하나(Allow·AssumeRole·단일 Service)이고 인라인 정책이 없어야 한다(리뷰 #64 3-3)
            want["trust_policy_clean"] = True
            want["inline_policies"] = []
        return want
    if spec.kind == "instance_profile":
        return {"role": p.get("role")}
    if spec.kind == "function":
        return {"role_id": p["role"]} if "role" in p else {}              # 함수가 **실제로 쓰는 실행 역할**(속성 이름은 자원 모델의 `role_id`, 계획 인자는 `role`) — 역할 없는 함수·다른 역할의 함수를 이탈로 잡는다
    return {}


_NONE_IS_UNKNOWN = frozenset({"inline_policies", "trust_policy_clean"})


def tags_not_read(cloud: Any) -> frozenset[str]:
    """이 어댑터가 **태그를 읽지 않는** 종류(`tags={}`로 돌려준다). 어댑터가 `TAGS_NOT_READ`로 직접 선언한다 — 읽지 않는다는 것은 종류가 아니라 **어댑터의 속성**이라, 종류 이름만으로 모든 어댑터의 검사를 끄면
    태그를 읽는 어댑터(가짜 클라우드 등)에서도 태그 누락을 놓친다(자동 리뷰 #71). 선언이 없으면 모든 종류의 태그를 읽는다고 본다(검사를 켠다). 선언된 종류의 태그는 재확인하지 못한다 ⬜"""
    return frozenset(getattr(cloud, "TAGS_NOT_READ", frozenset()))


_sleep: Callable[[float], None] = time.sleep       # 시험이 바꿔 끼운다(기다리는 시간을 실제로 쓰지 않게)
_monotonic: Callable[[], float] = time.monotonic   # 경과 시간 측정(시험이 가짜 시계로 바꿔 끼운다)
_IP_WAIT_TRIES = 12                                  # 공인 IP를 기다리는 최대 횟수(5초 × 12)
_IP_WAIT_POLL = 5.0
_IP_WAIT_TOTAL = 60.0                                # **실제 경과 시간**의 상한 — 조회(`cloud.get`) 시간도 포함한다(#133 리뷰). 횟수만 세면 느린 조회가 겹칠 때 정리 시작이 늦어진다


def _await_public_ip(cloud: Any, spec: ResourceSpec, new_id: str, res: Any) -> tuple[Any, bool]:
    """공인 IP를 요청한 서버가 아직 `pending`이면 `running`이 될 때까지 짧게 기다리며 다시 읽는다 — AWS는 `pending` 동안 공인 IP를 아직 안 보여 주는 경우가 있다.
    2026-11-30 22:20 KST 실제 AWS 첫 C4 실행에서 만든 지 0.3초 뒤에 읽어 `public_ip_missing`으로 보류됐다(모의 환경은 즉시 보여 줘서 못 잡았다).
    **기다리는 것은 상태가 `pending`일 때뿐**이다 — `running`인데 IP가 없으면 기다리지 않고 바로 이탈이다. 끝내 안 보이면(약 60초) 마지막으로 읽은 값을 그대로 돌려줘 이탈로 남는다.
    **다시 읽다가 오류가 나면**(요청 제한·연결 실패 등, #133 자동 리뷰) 직전 값은 낡았으므로 이탈로 판정하지 않고 남은 횟수 안에서 다시 시도한다.
    돌려주는 값 = (마지막으로 읽은 자원, **최신 상태를 읽었는가**). 끝내 최신 상태를 읽지 못했으면 False — 호출하는 쪽이 「IP 누락」이 아니라 「읽지 못함」으로 기록한다.
    **상한은 횟수와 실제 경과 시간(`_IP_WAIT_TOTAL`) 둘 다다: 60초가 지난 뒤에는 새 대기도 새 조회도 시작하지 않고, 대기는 남은 시간을 넘지 않는다.**
    **이미 시작한 조회 한 번은 어댑터의 클라이언트 설정(연결·읽기 제한)을 따르므로 그 호출이 상한을 넘길 수 있다 ⬜** — 계약은 「새 재시도를 60초 뒤에 시작하지 않는다」이지 「호출이 60초 안에 반환된다」가 아니다."""
    if spec.kind != "instance" or not spec.params.get("public_ip"):
        return res, True
    fresh = True                                                           # 지금 `res`가 마지막 읽기의 결과인가(다시 읽다 실패했으면 False — 낡은 값)
    deadline = _monotonic() + _IP_WAIT_TOTAL
    for _ in range(_IP_WAIT_TRIES):
        if fresh and (getattr(res, "public_ip", None) is not False or getattr(res, "state", None) != "pending"):
            return res, True
        remaining = deadline - _monotonic()
        if remaining <= 0:                                                 # 시간이 다 됐다 — 새 대기·조회를 시작하지 않는다
            break
        _sleep(min(_IP_WAIT_POLL, remaining))                              # 남은 시간보다 오래 기다리지 않는다
        if _monotonic() >= deadline:                                       # 대기로 시간이 다 찼다 — 새 조회는 시작하지 않는다(#133 4차 리뷰)
            break
        try:
            res = cloud.get(new_id, kind=spec.kind)
            fresh = True
        except Exception:
            fresh = False
    return res, fresh


def _post_check(cloud: Any, spec: ResourceSpec, new_id: str) -> list[str]:
    """만든 뒤 실제 값을 다시 읽어 계획과 비교한다(어댑터가 설정을 빠뜨려도 잡힌다). 읽지 못하면 확인 불가로 적는다.
    비교 대상: 종류별 속성(위 `_expected_attrs`), **계획의 필수 태그 전부**(없거나 다르면 이탈 — 태그가 빠지면 정리 흐름이 자원을 못 찾는다), 역할의 **실제 권한 경계**(어댑터에 승인된 경계가 설정돼 있으면 같아야 한다)."""
    expected = _expected_attrs(spec)
    try:
        res = cloud.get(new_id, kind=spec.kind)                       # 이미 아는 종류를 힌트로 넘겨, 무관한 종류(예: DB)까지 조회해 깨지지 않게 한다(#58 리뷰 R01)
    except Exception:
        return [f"post_check_unavailable:{new_id}"]
    res, ip_fresh = _await_public_ip(cloud, spec, new_id, res)
    out: list[str] = []
    for attr, want in expected.items():                                  # 새 종류: 속성이 없거나 값이 다르면 이탈(없는 속성을 정상으로 보지 않는다)
        if not hasattr(res, attr) or (attr in _NONE_IS_UNKNOWN and getattr(res, attr) is None):          # 값이 None인 것이 '읽지 못함'을 뜻하는 속성은 확인 불가로 본다(다른 속성의 None은 값 불일치)
            out.append(f"post_check_unavailable:{spec.kind}.{attr}:{new_id}")
        elif getattr(res, attr) != want:
            out.append(f"{attr}_mismatch:{new_id}")
    got_tags = getattr(res, "tags", None)
    if spec.kind in tags_not_read(cloud):
        pass                                                          # 이 어댑터가 읽지 않는다고 선언한 종류만: 읽지 않은 값을 '없음'으로 보지 않는다(재확인 대상에서 뺀다)
    elif isinstance(got_tags, dict):
        for k, v in spec.tags.items():
            if k not in got_tags:
                out.append(f"tag_missing:{k}:{new_id}")
            elif got_tags[k] != v:
                out.append(f"tag_mismatch:{k}:{new_id}")
    else:
        out.append(f"post_check_unavailable:{spec.kind}.tags:{new_id}")
    if spec.kind == "role":
        approved = getattr(cloud, "role_permissions_boundary", None)
        if approved:                                                      # 어댑터가 권한 경계를 요구하도록 설정돼 있으면, 실제로 그 경계가 붙어 있어야 한다
            if not hasattr(res, "permissions_boundary"):
                out.append(f"post_check_unavailable:role.permissions_boundary:{new_id}")
            elif getattr(res, "permissions_boundary") != approved:
                out.append(f"permissions_boundary_mismatch:{new_id}")
    if spec.kind != "instance":
        return out
    ip = getattr(res, "public_ip", None)
    if ip is None or not ip_fresh:
        out.append(f"post_check_unavailable:instance.public_ip:{new_id}")             # 공인 IP 여부를 읽지 못했다(또는 최신 상태를 끝내 못 읽었다) — 정상으로도, 「IP 누락」으로도 보지 않는다
    elif ip is True and not spec.params.get("public_ip"):
        out.append(f"public_ip_on:{new_id}")
    elif ip is False and spec.params.get("public_ip"):
        out.append(f"public_ip_missing:{new_id}")                                      # 계획이 요청한 공인 IP가 실제로 붙지 않았다
    want_type = spec.params.get("instance_type", "t3.micro")
    cur_type = getattr(res, "instance_type", None)
    if not cur_type:
        out.append(f"post_check_unavailable:instance.instance_type:{new_id}")        # 실제 유형을 읽지 못했다 — 빈 값을 정상으로 보지 않는다
    elif cur_type != want_type:
        out.append(f"instance_type_mismatch:{new_id}")
    if spec.params.get("imds") == "required":                                          # IMDSv2 강제를 재확인한다 — 값을 읽지 못하면(None·속성 없음) 정상으로 보지 않는다
        current = getattr(res, "imds", None)
        if current is None:
            out.append(f"post_check_unavailable:instance.imds:{new_id}")
        elif current != "required":
            out.append(f"imds_not_required:{new_id}")
    want_profile = spec.params.get("instance_profile")                                 # 접속용 프로파일·보안 그룹이 **실제로 붙었는지**(계획의 이름과 같은지) 재확인한다 — 이름만 계획에 있고 서버에 안 붙은 채 통과하지 않게
    if want_profile is not None and getattr(res, "instance_profile", None) != want_profile:
        out.append(f"instance_profile_mismatch:{new_id}")
    want_sg = spec.params.get("security_group")
    if want_sg is not None:
        names = getattr(res, "security_group_names", None)
        if names is None:
            out.append(f"post_check_unavailable:instance.security_group_names:{new_id}")
        elif list(names) != [want_sg]:
            out.append(f"security_group_mismatch:{new_id}")
    return out


def execute_provision(
    *, cloud: Any, ledger: Ledger, audit: AuditLog, approval: Approval | None, plan: ProvisionPlan, now: datetime,
    policy_version: str, approvers: frozenset[str], policy: ProvisionPolicy = ProvisionPolicy(),
    profile: Any = None, design: Any = None, intents: CreateIntentLog | None = None, clock: Callable[[], datetime] | None = None,
) -> ProvisionResult:
    """생성은 항상 이 함수의 게이트 뒤에서만 일어난다. 승인은 한 번만 쓰인다. 실행 직전에 내용 지문을 다시 계산해 승인과 맞춘다.
    입구에서 계획·프로필·설계서를 **복사본으로 고정**하고, 지문 검사·정책 검사·개수 계산·실제 생성 모두 그 복사본만 쓴다(검사한 것과 만든 것이 같아야 한다).
    `clock`(기본: 실제 현재 시각)은 **자원마다 호출 직전의 시각**을 의도 기록에 적는 데 쓴다 — 게이트 시각 하나를 모든 자원에 적으면 오래 걸리는 배포의 뒤쪽 자원이 생성 직후에도 오래된 요청으로 보인다.
    `intents`를 주면 생성 호출 **전에** 의도를 먼저 적는다 — 프로세스가 죽은 뒤 `resume_provision`이 기록과 클라우드를 대조해 확정한다(S0 C2)."""
    if approval is None:                                                # 승인이 없다는 것이 가장 근본적인 이유 — 복사 가능 여부보다 먼저 거부한다(복사도 하지 않는다)
        d = _deny("no_approval")
        _audit_gate_decision(audit, d, approval, getattr(plan, "plan_id", ""))
        return ProvisionResult("DENIED", d)
    snap = _safe_snapshot(plan, profile, design)                        # 복사는 여기서 **한 번만** 한다(아래 판정과 생성이 모두 이 복사본을 쓴다)
    if snap is None:                                                    # 복사할 수 없는 값 → 예외로 중단하지 않고 거부 + 감사 기록
        d = _deny("digest_uncomputable", "digest_uncomputable")
        _audit_gate_decision(audit, d, approval, getattr(plan, "plan_id", ""))
        return ProvisionResult("DENIED", d)
    plan, profile, design = snap
    d = _evaluate_on_snapshot(cloud=cloud, ledger=ledger, approval=approval, plan=plan, now=now, policy_version=policy_version,
                              approvers=approvers, policy=policy, profile=profile, design=design)
    rid, pid = _audit_gate_decision(audit, d, approval, plan.plan_id)           # 감사 기록용 ID(원본 approval.request_id는 장부에 그대로 쓴다)
    if d.verdict is not Verdict.ALLOW:
        return ProvisionResult("DENIED" if d.verdict is Verdict.DENY else "HELD", d)
    assert approval is not None
    if intents is not None:                                                     # 게이트가 허용한 뒤 **첫 생성 호출 전에** 검사·시작 등록을 한 번에(승인은 아직 쓰지 않는다 — 보류되면 같은 승인으로 다시 시도)
        held = intents.claim(plan.plan_id, len(plan.specs))
        if held is not None:
            audit.append("held", request_id=rid, resource_id=pid, code=held, details={"unresolved": intents.unresolved(exclude=plan.plan_id)})
            return ProvisionResult("HELD", d, [], held)
        recheck = _quota_decision(cloud, plan, policy)                          # 시작 등록으로 "끝나지 않은 다른 배포"가 없음이 확정된 지금 상한을 다시 본다(게이트 때의 목록은 그 사이 끝난 배포의 자원을 몰랐을 수 있다)
        if recheck is not None:
            intents.release(plan.plan_id)                                       # 아무것도 만들지 않았다 → 방금 한 시작 등록을 **취소**한다(다른 배포를 막지 않고, 승인도 쓰지 않았으니 같은 계획·승인으로 다시 시도할 수 있다 — 자동 리뷰 #85)
            _audit_gate_decision(audit, recheck, approval, plan.plan_id)
            return ProvisionResult("DENIED" if recheck.verdict is Verdict.DENY else "HELD", recheck)
    ledger.spent.add(approval.request_id)
    before: set[str] | None = _ids_before_create(cloud, plan)                 # 생성 직전의 자원 ID 집합(응답 유실 복구가 이전 자원을 이번 결과로 오인하지 않게)
    created: list[str] = []
    deviations: list[str] = []
    for index, spec in enumerate(plan.specs):
        if intents is not None:
            intents.record(plan.plan_id, index, spec, clock() if clock is not None else datetime.now(timezone.utc))                          # 호출 **전에** 적는다(호출 직후 죽어도 무엇을 만들려 했는지·재확인할 사양이 남는다)
        try:
            new_id = cloud.create(spec)
        except CloudTimeout:                                # 반영됐는지 모른다 → 다시 조회해 확인
            new_id = _find_created(cloud, plan, spec, created, before)
            if new_id is None:
                audit.append("unknown", request_id=rid, resource_id=pid, code="create_unknown")
                return ProvisionResult("UNKNOWN", d, created, spec.kind)
        except PartiallyCreated as exc:                     # 첫 생성은 됐는데 뒤 설정·되돌리기가 모두 실패 — '만들어지지 않았다'가 아니다. 만든 ID를 잃지 않고 복구가 필요한 상태로 남긴다(리뷰 #64 3-4)
            partial = f"partial_create:{spec.kind}:{exc.cause}"
            if intents is not None:
                intents.created(plan.plan_id, index, exc.resource_id)
                intents.deviated(plan.plan_id, index, [partial])
                intents.finish(plan.plan_id)                                # 자원은 태그(provision-id)로 정리 흐름이 잡는다 — 확정된 상태(이탈)로 적는다
            created.append(exc.resource_id)
            audit.append("held", request_id=rid, resource_id=exc.resource_id, code="create_partial",
                         details={"kind": spec.kind, "cause": exc.cause, "created": list(created), "needs_recovery": True})
            return ProvisionResult("DEVIATION", d, created, partial, [partial])
        except AccessDenied:
            if intents is not None:
                intents.failed(plan.plan_id, index)
                intents.finish(plan.plan_id)                                # 확실히 만들어지지 않았다 → 이 배포는 끝났다
            audit.append("denied", request_id=rid, resource_id=pid, code="create_denied",
                         details={"kind": spec.kind})
            return ProvisionResult("DENIED", d, created, "create_denied")
        except (CloudUnavailable, AlreadyExists, NotSupported) as exc:
            code = type(exc).__name__
            if intents is not None and not isinstance(exc, CloudUnavailable):      # 사용 불가는 반영 여부가 모호하다(의도만 남겨 확정 때 읽는다 — 끝내지 않는다). 나머지는 확실히 만들어지지 않았다
                intents.failed(plan.plan_id, index)
                intents.finish(plan.plan_id)
            audit.append("held", request_id=rid, resource_id=pid, code=f"create_failed:{code}",
                         details={"kind": spec.kind, "created_so_far": list(created)})
            return ProvisionResult("FAILED", d, created, code)
        if intents is not None:
            intents.created(plan.plan_id, index, new_id)                    # 반영 확인(**아직 재확인 전** — 완료로 적지 않는다)
        created.append(new_id)
        audit.append("provisioned", request_id=rid, resource_id=new_id, code=spec.kind,
                     details={"plan_id": pid, "expires": spec.tags.get("expires")})
        found = _post_check(cloud, spec, new_id)
        if intents is not None:                                    # 재확인 **결과**를 적는다: 통과해야 verified, 아니면 deviated
            (intents.deviated(plan.plan_id, index, found) if found else intents.verified(plan.plan_id, index))
        deviations.extend(found)
        if found:                                                  # 계획과 다르게 만들어졌다 — 다음 자원(예: 그 보안 그룹을 쓸 서버)을 만들지 않고 멈춘다. 만든 것은 태그·만료일로 정리 흐름이 잡는다
            skipped = [s.kind for s in plan.specs[len(created):]]
            break
    else:
        skipped = []
    if deviations:
        audit.append("held", request_id=rid, resource_id=pid, code="post_check_failed",
                     details={"deviations": list(deviations), "created": list(created), "not_created": skipped})
        if intents is not None:
            intents.finish(plan.plan_id)
        return ProvisionResult("DEVIATION", d, created, ",".join(deviations), list(deviations))
    if intents is not None:
        intents.finish(plan.plan_id)                                        # 모든 자원이 재확인까지 끝났다 → 진행 중이 아니다
    return ProvisionResult("CREATED", d, created)


# ---------- 5. 만료 탐지와 정리 흐름 연결 ----------
def find_expired(cloud: Any, now: datetime, scope: tuple[str, str] = ("env", "test"), *, unchecked: list[str] | None = None) -> list[Finding]:
    """사용 기한(expires 태그, 그날까지 포함)이 지난 자원. keep=true·태그가 읽히지 않는 환경의 자원은 대상이 아니다.
    DB(`_DB_KINDS`)는 어댑터 기본 전체 조회에 없어(#114) 따로 읽는다. **DB를 못 읽으면 조용히 빼지 않는다**: `unchecked`를 넘기면 못 읽은 종류를 거기에 담고 DB 아닌
    만료는 그대로 돌려주며(RDS 읽기 권한이 없는 자격에서도 다른 만료를 찾는다), 넘기지 않으면 예외를 그대로 올린다."""
    out: list[Finding] = []
    resources = {(r.kind, r.id): r for r in cloud.list_inventory()}                 # (종류, ID)로 합친다 — 종류가 다르면 ID가 같을 수 있다(자동 리뷰 #124)
    try:
        resources.update({(r.kind, r.id): r for r in cloud.list_inventory(list(_DB_KINDS))})
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        if unchecked is None:
            raise
        unchecked.extend(_DB_KINDS)
    for r in resources.values():
        raw = r.tags.get("expires")
        if not raw or r.tags.get(scope[0]) != scope[1] or r.tags.get("keep") == "true":
            continue
        try:
            if date.fromisoformat(raw) < now.date():
                out.append(Finding(r.id, r.kind, "expired", (("tags.expires", raw),)))
        except ValueError:
            continue
    return out


_RANK = {"instance": 0, "volume": 1, "log_group": 2, "role": 3, "function": 4}


class ExpiryProposer:
    """만료된 자원을 정리 후보로 올리는 제안자(규칙). 삭제는 기존 파이프라인의 복원 시험→승인→게이트 재검사를 그대로 거친다.
    함수는 삭제 게이트가 아직 다루지 않으므로(kind_not_supported) 삭제를 제안하지 않고 소유자에게 묻는다."""

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        out: list[Item] = []
        unchecked: list[str] = []
        for f in sorted(find_expired(cloud, now, unchecked=unchecked), key=lambda f: (_RANK.get(f.kind, 9), f.resource_id)):
            if f.kind == "function":
                out.append(Item(f.resource_id, f.kind, "ask_owner", "none", "expired_function_manual", f.evidence))
            else:
                out.append(Item(f.resource_id, f.kind, "cleanup", "delete", "expired", f.evidence))
        if unchecked:                                  # DB를 못 읽었다 — 조용히 빼지 않고 알림 항목으로 남긴다(자원을 건드리지 않는다, `warn`은 알리기만 한다)
            out.append(Item("rds-unchecked", "db_instance", "warn", "none", "expired_db_unchecked", (("unchecked_kinds", ",".join(unchecked)),)))
        return out
