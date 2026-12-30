"""클라우드별 규칙 묶음(AWS 종속도 줄이기 1단계, D-072).

게이트·탐지기는 클라우드를 `CloudPort`로만 부르지만, 판정 **규칙**에는 AWS 개념이 들어 있었다 — 「역할을 쓰는 곳은 Lambda 함수와
인스턴스 프로파일」, 「함수가 지워진 뒤 남는 로그 그룹은 `/aws/lambda/`로 시작한다」. 이 둘을 클라우드별 묶음(`ProviderProfile`)으로
빼서, 다른 클라우드를 붙일 때 게이트 코드를 고치지 않고 묶음만 새로 쓰게 한다. 기본값은 `AWS`이고 동작은 바뀌지 않는다.

이 모듈은 안전 핵심이다 — 실험·UI·실제 AWS 어댑터를 import하지 않는다(구조 불변 시험)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .model import Function, InstanceProfile, Role
from .port import CloudUnavailable


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    # 이 신원(역할·서비스 계정 등)을 쓰는 곳의 이름(정렬). 확인할 수 없으면 `CloudError`를 낸다 — 게이트는 보류로 다룬다(fail-closed).
    identity_users: Callable[[Any, str], list[str]]
    # 함수가 지워진 뒤 남는 로그 그룹의 이름 접두어. 그런 장면이 없는 클라우드는 빈 묶음이다.
    leftover_log_prefixes: tuple[str, ...] = ()
    # 사라지는 볼륨의 안전망(`safety_nets`: Recycle Bin 보관·백업 뒤 붙임 기록, D-099 ⑤)을 적용하는가. 둘 다 AWS(EBS) 개념이라 같은 기능이 없는 클라우드는 끈다 —
    # 끄면 그 클라우드의 볼륨 삭제에는 이 두 확인이 없다(그 클라우드의 대응 기능은 정하지 않았다 ⬜).
    volume_safety_nets: bool = True
    # 서버·볼륨을 지우기 전에 백업 스냅샷이 잠겨 있어야 하는가(`backup_lock`, D-149 ①). EBS 스냅샷 잠금이 없는 클라우드는 끈다(대응 기능은 정하지 않았다 ⬜).
    backup_lock: bool = True
    # 사용처가 없는 역할을 지우기 전에 **역할 자체**를 한 번 더 보는 규칙(D-101 ④). 보류 사유 코드를 돌려주고, 통과면 None. 규칙이 없는 클라우드는 기본값(항상 통과)이다.
    role_hold: Callable[[Any, Role], str | None] = lambda cloud, role: None


def aws_identity_users(cloud: Any, role_id: str) -> list[str]:
    """AWS: 이 역할을 쓰는 곳 — **살아 있는 함수**(실행 역할)와 **인스턴스 프로파일**(서버에 주는 권한 묶음, `instance_profile:<이름>`).
    조회할 수 없거나 어떤 함수·프로파일의 역할을 알 수 없으면 `CloudUnavailable`을 낸다 — "쓰는 곳이 없다"고 확인하지 못한 것을
    "없다"로 읽으면 사용 중인 역할을 지우게 되므로 호출자는 이를 **보류**로 다룬다.
    프로파일은 역할을 최대 하나만 담는다(AWS 한도). 빈 프로파일(`role=""`)은 이 역할을 담지 않고, 역할을 알 수 없는 프로파일(`role=None`)은
    이 역할을 담았을 수 있으므로 확인 실패로 본다. 정리용 정책 v03에는 프로파일 조회 권한이 없어 실제 AWS의 정리 흐름에서는 이 조회가
    거부되고 역할 삭제는 `role_usage_unknown`으로 보류된다(v03은 IAM 쓰기도 명시 거부한다)."""
    users: list[str] = []
    for f in cloud.list_inventory(["function"]):
        if not isinstance(f, Function) or f.role_id is None:
            raise CloudUnavailable(f"function_role_unknown:{getattr(f, 'id', '?')}")
        if f.role_id == role_id:
            users.append(f.id)
    for p in cloud.list_inventory(["instance_profile"]):
        if not isinstance(p, InstanceProfile) or p.role is None:
            raise CloudUnavailable(f"instance_profile_role_unknown:{getattr(p, 'id', '?')}")
        if p.role == role_id:
            users.append(f"instance_profile:{p.id}")
    return sorted(users)


# 신뢰 정책의 주체로 허용하는 서비스(D-101 ④): 서버(EC2)와 함수(Lambda)가 쓰는 역할뿐이다. 다른 서비스·계정·사용자·연합 주체나 조건이 붙은 역할은 사람이 본다.
ROLE_TRUST_SERVICES = frozenset({"ec2.amazonaws.com", "lambda.amazonaws.com"})


def aws_role_hold(cloud: Any, role: Role) -> str | None:
    """사용처(함수·프로파일)가 비어 있는 AWS 역할을 지워도 되는지 역할 자체를 본다(D-101 ④, fail-closed). 보류 사유를 돌려주고, 통과면 None.
    - 신뢰 정책을 읽지 못했다 → `role_trust_unverified`
    - 주체가 EC2·Lambda **서비스 하나뿐**이 아니거나(다른 서비스·계정·연합·여러 주체·조건 포함) → `role_trust_principal_not_allowed`
    - Lambda용 역할인데 어댑터가 **모든 리전의 함수를 확인했다고 보장하지 못한다**(`function_scope_is_complete`가 참이 아님) → `role_lambda_region_unverified`.
      사용처 확인은 어댑터가 읽은 리전의 함수만 보므로, 다른 리전의 함수가 이 역할을 쓰는 경우를 배제할 수 없다.
    CPC가 만든 역할은 「만들 때의 신뢰 정책과 같아야 한다」는 조건(D-101 ④)은 만든 기록을 게이트가 아직 읽지 못해 이 규칙에 없다."""
    try:
        role = cloud.get(role.id, "role")        # 종류를 안 좁힌 `get`은 전체 목록의 간략한 역할을 돌려줘 신뢰 정책이 비어 있다 — 상세는 종류를 주어 직접 읽는다
    except Exception:                            # noqa: BLE001 — 읽지 못한 모든 이유(분류된 오류·예상 밖 예외)는 보류다
        return "role_trust_unverified"
    if not isinstance(role, Role) or role.trust_policy_clean is None:
        return "role_trust_unverified"
    if not role.trust_policy_clean or role.trust_service not in ROLE_TRUST_SERVICES:
        return "role_trust_principal_not_allowed"
    if role.trust_service == "lambda.amazonaws.com" and getattr(cloud, "function_scope_is_complete", False) is not True:
        return "role_lambda_region_unverified"
    return None


AWS = ProviderProfile(name="aws", identity_users=aws_identity_users, leftover_log_prefixes=("/aws/lambda/",), role_hold=aws_role_hold)
