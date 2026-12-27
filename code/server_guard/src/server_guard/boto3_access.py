"""boto3 어댑터 — 접속용 자원 확장(보안 그룹·IAM 역할·인스턴스 프로파일)의 읽기·삭제와 보조 조회.
`Boto3Cloud`의 믹스인이다. `boto3_cloud`를 가져오지 않는다."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Callable

from botocore.exceptions import BotoCoreError, ClientError

from .boto3_common import _DENIED, _services, _statements
from .model import InstanceProfile, Role, SecurityGroup
from .port import AccessDenied, CloudUnavailable, NotFound, NotSupported, ResourceInUse


class _AccessMixin:
    def _roles(self) -> list[Role]:
        out: list[Role] = []
        for page in self.iam.get_paginator("list_roles").paginate():
            for r in page["Roles"]:
                tags = self._tags(self.iam.list_role_tags(RoleName=r["RoleName"]).get("Tags"))
                out.append(Role(id=r["RoleName"], tags=tags, created_at=r["CreateDate"]))
        return out

    # ---- 접속용 자원(보안 그룹·인스턴스 프로파일·역할 상세): 생성 뒤 재확인이 S0 9절 속성 이름으로 읽는다 ----
    _SG_ID = re.compile(r"sg-[0-9a-f]{8}(?:[0-9a-f]{9})?")      # 실제 보안 그룹 ID(우리 자원 이름은 `sg-<프로젝트>-…`라 이 모양이 아니다)

    def _sg_from(self, g: dict[str, Any]) -> SecurityGroup:
        tags = self._tags(g.get("Tags"))
        ports: set[int] = set()
        for perm in g.get("IpPermissionsEgress", []):
            if perm.get("IpProtocol") == "-1":
                ports.add(-1)                                    # 전체 허용
            elif perm.get("IpProtocol") == "tcp" and perm.get("FromPort") == perm.get("ToPort"):
                ports.add(int(perm["FromPort"]))
            else:
                ports.add(-2)                                    # 포트 범위·다른 프로토콜 — 계획의 `[443]`과 다르게 보이도록 표시
        ingress = [{"protocol": x.get("IpProtocol"), "from": x.get("FromPort"), "to": x.get("ToPort")} for x in g.get("IpPermissions", [])]
        return SecurityGroup(id=g["GroupId"], tags=tags, created_at=datetime.now(timezone.utc), created_by=tags.get("created-by", "human"),
                             ingress=ingress, egress_ports=sorted(ports), vpc_id=g.get("VpcId", ""))

    def _security_groups(self, ids: list[str] | None = None) -> list[SecurityGroup]:
        kw: dict[str, Any] = {"GroupIds": ids} if ids else {}
        out: list[SecurityGroup] = []
        for page in self.ec2.get_paginator("describe_security_groups").paginate(**kw):
            out.extend(self._sg_from(g) for g in page["SecurityGroups"] if g.get("GroupName") != "default")
        return out

    def security_group_users(self, group_id: str) -> list[str]:
        """이 보안 그룹을 아직 쓰는 곳 — 이 그룹을 붙인 네트워크 인터페이스(`eni:<ID>`, 서버·함수·로드 밸런서 등이 모두 인터페이스로 보인다)와
        이 그룹을 규칙(인바운드·아웃바운드)의 원본으로 가리키는 **다른** 그룹(`rule:<ID>`). 정렬. 어느 조회든 실패하면 일부만 돌려주지 않고 예외를 낸다.
        필요한 읽기 권한 `ec2:DescribeNetworkInterfaces`는 정리용 정책 v03·v04·v05에 아직 없다(기관 설정 템플릿은 v05부터 있다) — 없으면 `AccessDenied`가 되어 게이트가 보류한다(소유자 ⬜)."""
        out: list[str] = []
        try:
            for page in self.ec2.get_paginator("describe_network_interfaces").paginate(Filters=[{"Name": "group-id", "Values": [group_id]}]):
                out.extend(f"eni:{n['NetworkInterfaceId']}" for n in page["NetworkInterfaces"])
            for key in ("ip-permission.group-id", "egress.ip-permission.group-id"):
                for page in self.ec2.get_paginator("describe_security_groups").paginate(Filters=[{"Name": key, "Values": [group_id]}]):
                    out.extend(f"rule:{g['GroupId']}" for g in page["SecurityGroups"] if g["GroupId"] != group_id)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            raise (AccessDenied(code) if code in _DENIED else CloudUnavailable(code)) from e
        except BotoCoreError as e:                                # 연결·시간 초과 — 「쓰는 곳 없음」이 아니라 「모름」
            raise CloudUnavailable(type(e).__name__) from e
        except (KeyError, TypeError, AttributeError) as e:        # 응답 형식이 예상과 다르다 — 읽은 척하지 않는다
            raise CloudUnavailable(f"usage_unparseable:{type(e).__name__}") from e
        return sorted(set(out))

    def _paged(self, call: Callable[..., dict[str, Any]], items_key: str, name_key: str, **kw: Any) -> list[str] | None:
        """IAM 목록을 **모든 페이지** 읽어 이름(또는 ARN) 목록을 돌려준다. 목록이 잘렸는데(`IsTruncated`) 다음 쪽 표시(`Marker`)가 없거나 쪽이 너무 많으면 None(알 수 없음) —
        일부만 읽고 '정상'으로 보지 않는다."""
        out: list[str] = []
        marker: str | None = None
        for _ in range(50):
            resp = call(**kw, **({"Marker": marker} if marker else {}))
            out.extend(x[name_key] for x in resp.get(items_key, []))
            if not resp.get("IsTruncated"):
                return sorted(out)
            marker = resp.get("Marker")
            if not marker:
                return None
        return None

    @staticmethod
    def _trust_is_clean(doc: Any, service: str | None) -> bool | None:
        """신뢰 정책이 `Allow` + `sts:AssumeRole` + 단일 `Service` 주체 하나(= `service`)뿐인가. 조건·다른 주체(AWS·Federated)·다른 동작·여러 문장이 있으면 False. 읽지 못하면 None."""
        sts = _statements(doc)
        if not sts:
            return None
        if len(sts) != 1 or service is None:
            return False
        st = sts[0]
        acts = st.get("Action")
        acts = [acts] if isinstance(acts, str) else acts
        pr = st.get("Principal")
        return (st.get("Effect") == "Allow" and acts == ["sts:AssumeRole"] and "Condition" not in st and "NotPrincipal" not in st
                and isinstance(pr, dict) and set(pr) == {"Service"} and _services(st) == [service])

    def _role_detail(self, name: str) -> Role:
        r = self.iam.get_role(RoleName=name)["Role"]
        tags = self._tags(self.iam.list_role_tags(RoleName=name).get("Tags"))
        arns = self._paged(self.iam.list_attached_role_policies, "AttachedPolicies", "PolicyArn", RoleName=name)
        inline = self._inline_policies(name)
        services = {pr for st in _statements(r.get("AssumeRolePolicyDocument")) for pr in _services(st)}
        trust = next(iter(services)) if len(services) == 1 else None
        boundary = (r.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn")
        return Role(id=name, tags=tags, created_at=r["CreateDate"], created_by=tags.get("created-by", "human"),
                    attached_policies=list(arns or []), trust_service=trust, managed_policy_arns=arns, inline_policies=inline,
                    permissions_boundary=boundary, trust_policy_clean=self._trust_is_clean(r.get("AssumeRolePolicyDocument"), trust))

    def _inline_policies(self, name: str) -> list[str] | None:
        """인라인 정책 이름(모든 페이지). `ListRolePolicies`는 이름 문자열 목록을 돌려준다.
        **이 권한이 없으면(정리용 v03 자격이 그렇다) 예외를 내지 않고 None(알 수 없음)을 돌려준다** — 시작 기능이 추가한 이 조회가 기존 정리 기능(`get`·게이트·근거 재검증)을 깨면 안 된다
        (리뷰 #64 재검토 2-1). 값을 쓰는 쪽(시작용 생성 뒤 재확인)은 None을 정상으로 보지 않고 확인 불가로 처리한다. 다른 오류는 그대로 올린다."""
        out: list[str] = []
        marker: str | None = None
        for _ in range(50):
            try:
                resp = self.iam.list_role_policies(RoleName=name, **({"Marker": marker} if marker else {}))
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in _DENIED:
                    return None
                raise
            out.extend(resp.get("PolicyNames", []))
            if not resp.get("IsTruncated"):
                return sorted(out)
            marker = resp.get("Marker")
            if not marker:
                return None
        return None

    def _profile_detail(self, name: str) -> InstanceProfile:
        p = self.iam.get_instance_profile(InstanceProfileName=name)["InstanceProfile"]
        tags = self._tags(p.get("Tags"))                          # `GetInstanceProfile` 응답에 태그가 들어 있다(별도 `ListInstanceProfileTags` 권한·호출이 필요 없다)
        roles = [x["RoleName"] for x in p.get("Roles", [])]
        return InstanceProfile(id=name, tags=tags, created_at=p["CreateDate"], created_by=tags.get("created-by", "human"),
                               role=roles[0] if len(roles) == 1 else ("" if not roles else None))   # 빈 프로파일과 알 수 없음을 구분한다

    def _instance_profiles(self) -> list[InstanceProfile]:
        return [self._profile_detail(p["InstanceProfileName"])
                for page in self.iam.get_paginator("list_instance_profiles").paginate() for p in page["InstanceProfiles"]]

    def _delete_instance_profile(self, resource_id: str) -> None:
        for x in self.iam.get_instance_profile(InstanceProfileName=resource_id)["InstanceProfile"].get("Roles", []):
            self.iam.remove_role_from_instance_profile(InstanceProfileName=resource_id, RoleName=x["RoleName"])
        self.iam.delete_instance_profile(InstanceProfileName=resource_id)

    def _delete_role(self, resource_id: str) -> None:
        # 프로파일이 아직 이 역할을 담고 있으면 **정책을 떼기 전에** 거부한다 — 먼저 떼고 `DeleteConflict`가 나면 역할이 SSM 정책 없이 남는다(자동 리뷰 #125).
        # `iam:ListInstanceProfilesForRole`은 시작용 정책 v03이 이미 허용한다(`ReadInventoryAndRecheck`). **읽을 권한이 없으면 확인하지 못하므로 정책을 떼지 않고 그대로 실패한다**(AccessDenied) — 모른 채 진행하면 삭제가 `DeleteConflict`로 거부돼도 역할은 정책을 잃은 채 남는다(자동 리뷰 #125 3차).
        held = self.iam.list_instance_profiles_for_role(RoleName=resource_id).get("InstanceProfiles", [])
        if held:
            raise ResourceInUse(resource_id)
        for p in self.iam.list_attached_role_policies(RoleName=resource_id)["AttachedPolicies"]:
            self.iam.detach_role_policy(RoleName=resource_id, PolicyArn=p["PolicyArn"])
        self.iam.delete_role(RoleName=resource_id)

    def _default_vpc(self) -> str:
        vpcs = self.ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}])["Vpcs"]
        if not vpcs:
            raise NotSupported("기본 VPC가 없다. 보안 그룹을 만들 VPC를 알 수 없다")
        return vpcs[0]["VpcId"]

    def _sg_id_by_name(self, name: str) -> str:
        found = self.ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": [name]}])["SecurityGroups"]
        if len(found) != 1:
            raise NotFound(f"security_group:{name}")                  # 같은 이름이 둘이거나 없으면 어느 것인지 알 수 없다 — 추측해서 붙이지 않는다
        return found[0]["GroupId"]
