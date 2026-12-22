"""시작 단계 템플릿의 계획·결과 데이터 클래스와 자원 식별 태그. `provision.py`에서 나뉘었다(동작 불변).
이 모듈은 `provision`을 import하지 않는다(순환 방지). `build_plan`·게이트(`evaluate_provision`)·실행(`execute_provision`) 등은 `provision.py`에 남아 있다.
`server_guard.provision`이 이 모듈의 이름을 다시 내보낸다."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .gate import Decision
from .model import ResourceSpec

# 운영 기간(ttl_days): 만료일 = 생성일 + 운영 기간. 사용자가 적지 않으면 기본값, 처음 입력의 시스템 상한은 MAX.
# 30일·180일은 팀이 정한 값이다(외부 출처 없음). 연장은 상한 없이 사용자가 적은 날 수만큼 더한다(연장은 아직 미구현).
DEFAULT_TTL_DAYS = 30
MAX_TTL_DAYS = 180


@dataclass
class ProvisionRequest:
    template_id: str
    project: str
    owner: str
    purpose: str
    ttl_days: int = DEFAULT_TTL_DAYS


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
class ResumeResult:
    status: str                                                            # CREATED | PARTIAL | NOT_CREATED | DEVIATION | UNKNOWN | NO_RECORD
    created: list[str] = field(default_factory=list)                       # 클라우드에 있는 것으로 확인된 자원 ID(계획 순서) — 이탈·확인 불가인 것도 포함(있다는 사실과 정상이라는 판정은 다르다)
    missing: list[int] = field(default_factory=list)                       # 만들어지지 않은 것으로 **확인된** 자원의 계획 인덱스(시도하지 않았거나 요청이 반영되지 않음)
    unknown: list[int] = field(default_factory=list)                       # 반영 여부 또는 재확인 결과를 알 수 없는 자원 — 만들어지지 않았다고도, 정상이라고도 추정하지 않는다
    deviations: list[str] = field(default_factory=list)                    # 생성 뒤 재확인에서 계획과 다르다고 나온 항목
