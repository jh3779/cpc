"""클라우드별 규칙 묶음(AWS 종속도 줄이기 1단계, D-072).

게이트·탐지기는 클라우드를 `CloudPort`로만 부르지만, 판정 **규칙**에는 AWS 개념이 들어 있었다 — 「역할을 쓰는 곳은 Lambda 함수와
인스턴스 프로파일」, 「함수가 지워진 뒤 남는 로그 그룹은 `/aws/lambda/`로 시작한다」. 이 둘을 클라우드별 묶음(`ProviderProfile`)으로
빼서, 다른 클라우드를 붙일 때 게이트 코드를 고치지 않고 묶음만 새로 쓰게 한다. 기본값은 `AWS`이고 동작은 바뀌지 않는다.

이 모듈은 안전 핵심이다 — 실험·UI·실제 AWS 어댑터를 import하지 않는다(구조 불변 시험)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .model import Function, InstanceProfile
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


AWS = ProviderProfile(name="aws", identity_users=aws_identity_users, leftover_log_prefixes=("/aws/lambda/",))
