"""② 구성 설계 — 설계서(DesignProposal)를 검사해 생성 계획(ProvisionPlan)으로 바꾼다 (S0 3절·4절).

- **LLM은 "제안"만 한다.** 설계서는 LLM이 쓴 JSON(딕셔너리)이고, 이 모듈은 **결정적 코드**로 허용 값 안인지 검사한 뒤 계획으로 변환한다.
  허용 값 밖은 **고쳐 쓰거나 버리지 않고 거부**한다(어떤 값이 왜 거부됐는지 사유 코드로 돌려준다).
- 접속용 자원(보안 그룹·역할·인스턴스 프로파일)은 **LLM이 쓸 수 없고**, `access: ssm`이면 코드가 덧붙인다(인바운드 0개, SSM 정책 1개 고정).
- 자원 이름·태그·만료일도 코드가 정한다(설계서의 `reason`은 감사 기록용 문장이며 계획에도 승인 메시지에도 들어가지 않는다).
- 이 모듈은 LLM을 호출하지 않는다(분석 결과와 설계서는 인자로 받는다). 변환이 끝난 계획은 `provision.evaluate_provision`이 **다시 한 번** 검사한다
  (여기서 통과해도 게이트가 최종 판정한다 — 설계서 검사는 빠른 거부와 명확한 사유를 위한 첫 번째 관문이다).
"""
from __future__ import annotations

import copy
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .app_run import validate_app
from .expiry_day import expiry_day
from .model import ResourceSpec
from .tag_keys import responsible_tag_key
from .provision import (DB_CLASSES, tag_specs, DB_PARAMS, DB_ENGINES, DB_STORAGE_GB, DESIGN_TEMPLATE_ID, LOG_PREFIX, MAX_DESIGN_RESOURCES, SSM_POLICY_ARN,
                        ProvisionPlan, profile_get, profile_kind_resolved, slug)
from .provision_plan import DEFAULT_TTL_DAYS, MAX_TTL_DAYS
# 운영 기간의 기본값·상한은 `provision_plan.py` 한 곳에서 정하고 생성 게이트(`ProvisionPolicy.max_ttl_days`)와 같이 쓴다.

MAX_DISK_GB = 30
ACCESS_VALUES = ("none", "ssm")
INSTANCE_TYPES = frozenset({"t3.micro"})

TOP_FIELDS = frozenset({"project", "ttl_days", "access", "resources", "reason"})
RESOURCE_FIELDS = frozenset({"kind", "params"})
PARAM_FIELDS: dict[str, frozenset[str]] = {          # 설계서에서 LLM이 쓸 수 있는 자원 종류와 인자. 접속용 3종은 여기에 없다.
    "instance": frozenset({"instance_type", "data_volume_gb", "public_ip", "imds", "app"}),     # app: 앱 실행(R2) — 형식은 app_run.validate_app
    "volume": frozenset({"size_gb"}),
    "log_group": frozenset({"retention_days"}),
    "role": frozenset(),
    "function": frozenset({"url_auth"}),
    "db_instance": DB_PARAMS,                           # 게이트와 같은 집합을 쓴다(따로 정의하면 어긋날 수 있다)
}
_MAX_DEPTH = 6
_MAX_NODES = 500
_MAX_STR = 2000              # 문자열 하나의 길이 상한(LLM 출력은 신뢰하지 않는다 — 한 필드에 거대한 문자열을 실어 감사 기록·승인 요청을 부풀리지 못하게)


@dataclass(frozen=True)
class DesignResult:
    code: str                                   # "ok" 또는 거부 사유 코드
    plan: ProvisionPlan | None = None
    reasons: tuple[str, ...] = ()
    design: Any = None                          # 검증을 통과한 설계서의 복사본 — `plan_digest(design=...)`·`execute_provision(design=...)`에 그대로 넘긴다

    @property
    def ok(self) -> bool:
        return self.code == "ok" and self.plan is not None


def _reject(code: str, detail: str = "") -> DesignResult:
    return DesignResult(code, None, (f"{code}:{detail}" if detail else code,))


def _jsonish(value: Any, depth: int = 0, budget: list[int] | None = None) -> bool:
    """설계서는 JSON으로 표현되는 값(딕셔너리·목록·문자열·정수·실수·참거짓·None)만 허용한다. 깊이·크기 상한을 둔다(LLM 출력은 신뢰하지 않는다)."""
    budget = [0] if budget is None else budget
    budget[0] += 1
    if depth > _MAX_DEPTH or budget[0] > _MAX_NODES:
        return False
    if isinstance(value, str):
        return len(value) <= _MAX_STR
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, list):
        return all(_jsonish(v, depth + 1, budget) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and len(k) <= _MAX_STR and _jsonish(v, depth + 1, budget) for k, v in value.items())
    return False


_pget = profile_get                  # 분석 결과 읽기는 게이트와 같은 함수를 쓴다


def _int_param(value: Any, label: str, low: int, high: int, too_big: str) -> DesignResult | None:
    """정확히 int이고 [low, high] 안이면 None. bool·소수·문자열은 `bad_param_type`, 상한 초과는 `too_big` 사유, 하한 미만은 `bad_param_range`."""
    if type(value) is not int:
        return _reject("bad_param_type", label)
    if value > high:
        return _reject(too_big, f"{label}={value}>{high}")
    if value < low:
        return _reject("bad_param_range", label)
    return None


# 실제 배포 모드(aws-start)의 계획 ID 접두어 — 시작용 역할의 신뢰 정책(IAM신뢰정책-시작용-v02)이 세션 태그 `provision-id`를 `plan-start-check-*`로만
# 허용한다. 계획 ID가 곧 그 태그이므로 이 모드의 계획 ID는 `plan-start-check-<프로젝트>-…`여야 역할을 맡을 수 있다(2026-12-04 실제 AWS 첫 시연에서 발견).
# 자원 이름에는 붙이지 않는다(정책 v03의 이름 조건 `sg-*-ssm-role*` 등은 그대로).
START_PLAN_PREFIX = "start-check-"
_PLAN_PREFIXES = ("", START_PLAN_PREFIX)
_RUN_ID = re.compile(r"[a-z0-9]{4,12}")                       # 이름 끝에 붙으므로 짧게(IAM 역할 64자·DB 식별자 63자 제한 안, 소문자만: DB 식별자는 대소문자를 구분하지 않는다)


def design_to_plan(profile: Any, design: Any, *, now: datetime, owner: str, purpose: str, run_id: str | None = None,
                   plan_prefix: str = "") -> DesignResult:
    """설계서를 검사해 계획으로 바꾼다. 거부하면 `DesignResult.code`에 사유가 있고 `plan`은 None이다.

    - `profile`: 분석 결과(`project`, `kind`, `needs.db_engine` 등을 읽는다). **`kind`가 `unknown`·없음이면 `profile_kind_unresolved`로 거부한다**(게이트도 다시 검사)
    - `design`: LLM이 제안한 설계서(JSON 딕셔너리) — 호출자의 원본을 바꾸지 않는다(복사본으로 검사·변환한다)
    - `owner`·`purpose`: 승인 요청에 보이는 책임자·용도(코드 쪽 입력이며 설계서에서 받지 않는다)
    - `run_id`: 배포마다 다른 식별자(영문 소문자·숫자 4~12자). 있으면 계획 ID·`provision-id` 태그 끝에 붙는다 — 같은 프로젝트를 같은 분에 동시에 배포해도 서로의 자원을 구분하려는 것이다
      (응답 유실 복구가 계획 ID 태그로 자원을 찾으므로 계획 ID가 실행마다 유일해야 한다). 없으면 예전 형식(`plan-<프로젝트>-<분>`)이다.
    """
    if not _jsonish(design) or not isinstance(design, dict):
        return _reject("bad_design_shape")
    design = copy.deepcopy(design)                                   # 이후 검사·변환·지문은 이 복사본만 쓴다
    for key in sorted(design):
        if key not in TOP_FIELDS:
            return _reject("unknown_field", key)                     # 예: approved, account, region
    if "reason" in design and not isinstance(design["reason"], str):
        return _reject("bad_design_shape", "reason")                 # LLM의 설명은 문장(문자열)이어야 한다(감사 기록에 그대로 남는다)
    project = _pget(profile, "project")
    if not isinstance(project, str) or not project or design.get("project") != project:
        return _reject("project_mismatch")
    if not profile_kind_resolved(profile):                           # 분석이 종류를 모르면(unknown·없음·허용값 밖) 계획을 만들지 않는다(#59 B-2). static_site는 막지 않는다
        return _reject("profile_kind_unresolved", str(_pget(profile, "kind"))[:40])

    ttl = design.get("ttl_days")
    if "ttl_days" in design:
        bad = _int_param(ttl, "ttl_days", 1, MAX_TTL_DAYS, "ttl_too_long")
        if bad:
            return bad
    access = design.get("access", "none")
    if access not in ACCESS_VALUES:                                  # 목록·딕셔너리 같은 값도 여기서 거부된다(해시 불가 값 때문에 예외가 나지 않게 문자열부터 확인)
        return _reject("access_not_supported")

    resources = design.get("resources")
    if not isinstance(resources, list) or not resources:
        return _reject("empty_design")
    if len(resources) > MAX_DESIGN_RESOURCES:
        return _reject("resource_count_exceeded", f"{len(resources)}>{MAX_DESIGN_RESOURCES}")

    seen: set[str] = set()
    parsed: list[tuple[str, dict[str, Any]]] = []
    for entry in resources:
        if not isinstance(entry, dict):
            return _reject("bad_design_shape", "resource")
        for key in sorted(entry):
            if key not in RESOURCE_FIELDS:
                return _reject("unknown_field", f"resource.{key}")
        kind = entry.get("kind")
        if not isinstance(kind, str) or kind not in PARAM_FIELDS:    # 접속용 security_group·instance_profile은 LLM이 요청할 수 없다
            return _reject("kind_not_supported", str(kind)[:40])
        params = entry.get("params", {})
        if not isinstance(params, dict):
            return _reject("bad_design_shape", f"{kind}.params")
        for key in sorted(params):
            if key not in PARAM_FIELDS[kind]:                        # 예: master_password, security_group_id, iam_policy
                return _reject("unknown_field", f"{kind}.{key}")
        if kind in seen:                                             # 이름을 코드가 정하므로 같은 종류는 하나만(이름 충돌 방지)
            return _reject("duplicate_resource", kind)
        seen.add(kind)
        parsed.append((kind, params))

    if access == "ssm" and "instance" not in seen:
        return _reject("access_requires_instance")
    if "db_instance" in seen and "ttl_days" not in design:
        return _reject("db_no_ttl")                                  # DB는 비용이 크므로 사용 기간을 설계서가 직접 적어야 한다(기본값 없음)

    name = slug(project)
    ttl_days = ttl if "ttl_days" in design else DEFAULT_TTL_DAYS
    if run_id is not None and not (isinstance(run_id, str) and _RUN_ID.fullmatch(run_id)):
        return _reject("bad_identifier", "run_id")
    if plan_prefix not in _PLAN_PREFIXES:                            # 정해 둔 접두어만(임의 문자열로 신뢰 정책의 태그 조건을 맞추지 못하게)
        return _reject("bad_identifier", "plan_prefix")
    # 작업 기록에서 계정 번호로 가려지면 소유권 키와 달라진다. 자원 이름은 그대로 둔다.
    plan_name = name
    if re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", name):
        digest = hashlib.sha256(name.encode()).hexdigest()[:20]
        plan_name = "p-" + digest.translate(str.maketrans("0123456789", "ghijklmnop"))
    plan_id = f"plan-{plan_prefix}{plan_name}-{now:%Y%m%d%H%M}" + (f"-{run_id}" if run_id else "")
    tags = {"env": "test", responsible_tag_key(): owner, "purpose": purpose, "expires": (expiry_day(now) + timedelta(days=ttl_days)).isoformat(),
            "created-by": "agent", "provision-id": plan_id}
    # 접속용 자원 이름은 **서로 달라야 한다**: 어댑터가 자원 ID를 이름으로 쓰면(모의 환경의 로그 그룹·역할·함수처럼) 같은 이름의 역할과 프로파일이 서로를 덮어쓴다. 접두어 `sg-<project>-ssm`은 S0 3절 그대로.
    sfx = f"-{run_id}" if run_id else ""                              # 이름 있는 자원도 배포마다 달라야 한다(같은 프로젝트의 두 배포가 이름 충돌로 실패하거나 서로의 자원을 오인하지 않게)
    # **보안 그룹 이름은 `sg-`로 시작할 수 없다**(AWS가 예약한 접두어 — 실제 AWS에서만 거부되고 moto는 검사하지 않는다, Moreumi 님이 서울 환경에서 겪고 #47에서 지적). 역할·프로파일은 IAM 이름이라 `sg-`가 괜찮다.
    sg_name, role_name, profile_name = f"server-guard-{name}-ssm-sg{sfx}", f"sg-{name}-ssm-role{sfx}", f"sg-{name}-ssm-profile{sfx}"

    specs: list[ResourceSpec] = []
    if access == "ssm":                                              # 접속용 자원은 코드가 덧붙인다(의존 순서: 보안 그룹 → 역할 → 프로파일, 그 다음 서버)
        specs += [ResourceSpec("security_group", sg_name, dict(tags), {"ingress": [], "egress_ports": [443]}),
                  ResourceSpec("role", role_name, dict(tags), {"trust_service": "ec2.amazonaws.com", "managed_policy_arns": [SSM_POLICY_ARN]}),
                  ResourceSpec("instance_profile", profile_name, dict(tags), {"role": role_name})]

    for kind, p in parsed:
        built = _build_spec(kind, p, profile, access, name, tags, sg_name, profile_name, sfx)
        if isinstance(built, DesignResult):
            return built
        specs.append(built)
    if "function" in seen and "role" not in seen:                    # 자원별 검사(공개 노출 등) 뒤에 둬서 더 구체적인 사유가 먼저 나온다
        return _reject("function_requires_role")                     # 함수는 실행 역할이 있어야 한다(고정 템플릿은 항상 role+function+log_group)
    tag_specs(plan_id, specs)                                        # 자원마다 식별 태그 — 응답이 유실돼도 같은 계획의 같은 종류 자원(서버의 데이터 볼륨 등)과 구별한다
    return DesignResult("ok", ProvisionPlan(plan_id, DESIGN_TEMPLATE_ID, name, tags, specs, now), ("ok",), design)


def _build_spec(kind: str, p: dict[str, Any], profile: Any, access: str, name: str, tags: dict[str, str],
                sg_name: str, profile_name: str, sfx: str = "") -> ResourceSpec | DesignResult:
    t = dict(tags)
    if kind == "instance":
        itype = p.get("instance_type", "t3.micro")
        if not isinstance(itype, str) or itype not in INSTANCE_TYPES:
            return _reject("instance_type_not_allowed", str(itype)[:40])
        disk = p.get("data_volume_gb", 8)
        bad = _int_param(disk, "instance.data_volume_gb", 1, MAX_DISK_GB, "disk_too_large")
        if bad:
            return bad
        public_ip = p.get("public_ip", access == "ssm")             # SSM이면 아웃바운드 연결용 공인 IP가 기본(결정 8), 아니면 없음
        if type(public_ip) is not bool:
            return _reject("bad_param_type", "instance.public_ip")
        if public_ip and access != "ssm":                           # 공인 IP는 "SSM 접속 + 인바운드 0개"일 때만
            return _reject("public_exposure", "public_ip")
        imds = p.get("imds", "required")
        if imds != "required":
            return _reject("imds_not_required")
        app = p.get("app")
        if app is not None:                                         # 앱 실행(R2): 정해진 틀의 값만, 확인은 SSM으로 하므로 SSM 접속일 때만
            bad_app = validate_app(app) or (None if access == "ssm" else "app_requires_ssm")
            if bad_app:
                return _reject("bad_app_spec", bad_app)
        params: dict[str, Any] = {"instance_type": itype, "data_volume_gb": disk, "public_ip": public_ip, "imds": "required"}
        if access == "ssm":
            params["security_group"], params["instance_profile"] = sg_name, profile_name
        if app is not None:
            params["app"] = copy.deepcopy(app)
        return ResourceSpec("instance", "", t, params)
    if kind == "volume":
        size = p.get("size_gb", 8)
        bad = _int_param(size, "volume.size_gb", 1, MAX_DISK_GB, "disk_too_large")
        return bad or ResourceSpec("volume", "", t, {"size_gb": size})
    if kind == "log_group":
        days = p.get("retention_days", 14)
        bad = _int_param(days, "log_group.retention_days", 1, 14, "bad_param_range")
        return bad or ResourceSpec("log_group", f"{LOG_PREFIX}{name}{sfx}/app", t, {"retention_days": days})
    if kind == "role":
        return ResourceSpec("role", f"sg-{name}-fn-role{sfx}", t)
    if kind == "function":
        if p.get("url_auth", "AWS_IAM") != "AWS_IAM":
            return _reject("public_exposure", "function_url_auth")
        return ResourceSpec("function", f"sg-{name}-fn{sfx}", t, {"url_auth": "AWS_IAM", "reserved_concurrency": 5, "role": f"sg-{name}-fn-role{sfx}"})      # 함수가 실제로 쓰는 실행 역할(같은 계획의 role 자원 이름)
    # db_instance
    engine = p.get("engine")
    if not isinstance(engine, str) or engine not in DB_ENGINES:
        return _reject("db_engine_not_allowed", str(engine)[:40])
    if engine != _pget(profile, "needs", "db_engine"):               # 분석 결과의 엔진과 같아야 한다(분석이 모르면 DB를 만들지 않는다)
        return _reject("db_engine_mismatch")
    klass = p.get("instance_class", "db.t3.micro")
    if not isinstance(klass, str) or klass not in DB_CLASSES:
        return _reject("db_class_not_allowed", str(klass)[:40])
    storage = p.get("allocated_storage_gb", DB_STORAGE_GB[0])
    bad = _int_param(storage, "db_instance.allocated_storage_gb", DB_STORAGE_GB[0], DB_STORAGE_GB[1], "db_storage_too_large")
    if bad:
        return bad
    if p.get("publicly_accessible", False) is not False:
        return _reject("db_public")
    if p.get("storage_encrypted", True) is not True:
        return _reject("db_not_encrypted")
    if p.get("multi_az", False) is not False:
        return _reject("db_multi_az")
    return ResourceSpec("db_instance", f"sg-{name}-db{sfx}", t, {"engine": engine, "instance_class": klass, "allocated_storage_gb": storage,
                                                           "publicly_accessible": False, "storage_encrypted": True, "multi_az": False})
