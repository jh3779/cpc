"""시작용 IAM 정책 검증(S0 B7) — **실제 AWS의 정책 시뮬레이터**로 사례표(`start_policy_cases.CASES`)를 대조한다. 합격 판정은 이쪽이다(로컬 판정기는 사전 점검).

- 읽기 전용이다: `iam:SimulateCustomPolicy`는 정책 JSON을 계산만 하고 **자원을 만들거나 바꾸지 않는다**. 그래도 실제 AWS 호출이므로 소유자 승인 표시가 필요하다
  (`SERVER_GUARD_ALLOW_START_AWS=1` 또는 `--approve`).
- **소유자 자격으로 실행한다**: 시작용 역할·정리용 역할은 `iam:Simulate*`가 거부돼 있다(정리용 v03 `DenyIamWrites`, 시작용 `DenyIdentityEscalation`). 소유자의 IAM 사용자 프로파일
  (`SERVER_GUARD_AWS_PROFILE`)에 `iam:SimulateCustomPolicy` 권한이 있어야 한다. 역할 맡기·MFA를 쓰지 않는다.
- 승인한 시험 계정(`SERVER_GUARD_ACCOUNT_ID`)과 호출자 계정이 같을 때만 실행한다(번호는 출력하지 않는다).
- 기대와 어긋난 사례가 하나라도 있으면 합격이 아니다 — 정책을 고치고 다시 돌린다(기준을 낮추지 않는다).

- **적용된 정책과의 동일성(자동 리뷰 #64)**: 시뮬레이터는 저장소 JSON을 계산하므로, 역할 `sg-start-test`에 **실제로 붙은 정책이 이 JSON과 같은지**를 따로 확인해야 B7이 의미가 있다.
  `--set start`는 소유자 자격으로 `iam:GetRolePolicy`(`sg-start-test`/`sg-start-v03`)를 읽어 정규화해 비교한다. 이 권한이 없거나 읽지 못하면 **합격이 아니다**(미확인) —
  계정 관리자가 `aws iam get-role-policy --role-name sg-start-test --policy-name sg-start-v03`로 받은 **결과 전체**(RoleName·PolicyName·PolicyDocument)를 파일로 주면 `--attached-policy-file`로 같은 비교를 한다.
  파일은 역할·정책 이름이 맞는 CLI 결과만 받고(정책 문서만 있는 파일·저장소 정책 파일 자체는 거부), 결과에 "관리자 제공 스냅샷 기준"이라고 표시한다(받은 시점 이후의 변경은 모른다 ⬜).
  비교하지 않고 합격으로 넘어가는 방법은 없다.

실행: PYTHONPATH=src python -m server_guard.l2_start_policy_check [--approve] [--set start|v03] [--policy 경로] [--attached-policy-file 경로]
- `--set v03`(S0 B3-a): 정리용 v03(기본 자격)으로 시작이 만드는 자원(서버·보안 그룹·역할·프로파일·함수·DB 등)을 **직접 만들 수 없는지** 대조한다. 예외는 복원 검사 임시 볼륨뿐(문서의 알려진 한계)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import (APPROVED_ROLE_NAME, APPROVED_START_ROLE_NAME, ENV_ACCOUNT, ENV_ALLOW_START, ENV_PROFILE, RealCallNotApproved,
                          SessionConfigError, require_profile, resolve_region, verify_tester_identity)
from .l2_demo import mask
from dataclasses import replace

from .start_policy_cases import CASES, REGION, START_V03_CASES, V03_CASES, V03_REGION, V04_CASES, Case

REPO_ROOT = Path(__file__).resolve().parents[4]                     # code/server_guard/src/server_guard/이 파일 → 저장소 루트(실행 위치와 무관하게 정책 파일을 찾는다, 12-03 개인 계정 v04 검사)
DEFAULT_POLICY = REPO_ROOT / "docs/02_technical-design/policies/IAM정책-시작용-v03.json"      # v02는 그대로 두고(해시·시험), 실행별 세션 태그 범위 제한이 더해진 v03
V03_POLICY = REPO_ROOT / "docs/02_technical-design/policies/IAM정책-v03.json"
V04_POLICY = REPO_ROOT / "docs/02_technical-design/policies/IAM정책-v04.json"
V04_SHA256 = "00efcb1fdcf61dc766e76686606d9f7fa82a7cf34d4121353dc8dbf181c117a9"   # 개인 계정에 적용·검증한 v04(서울 원본) 바이트(D-084) — 바꾸려면 새 버전·재적용·재검증
LIST_KEYS = frozenset({"aws:TagKeys"})            # 목록 형식으로 넘기는 문맥 키
BOOL_KEYS = frozenset({"rds:PubliclyAccessible"})  # 불리언 형식으로 넘기는 문맥 키 — 정책의 `Bool` 조건과 자료형이 맞아야 시뮬레이터가 정확히 판정한다(자동 리뷰 #76)
CLEANUP_POLICY_NAME = "sg-cleanup-v04"            # 정리용 역할 `sg-cleanup-test`에 붙이는 인라인 정책 이름(v04, docs/02_technical-design/정리용-정책-v04-RDS-20261129.md)
START_POLICY_NAME = "sg-start-v03"                # 역할 `sg-start-test`에 붙이는 인라인 정책 이름(가이드 2절)


@dataclass(frozen=True)
class Attachment:
    """역할에 실제로 붙은 정책과 저장소 정책의 비교 결과. `status`: same(같다) · different(다르다) · unreadable(읽지 못했다 — 미확인)."""
    status: str
    detail: list[str]
    source: str                                   # "get_role_policy" | "file"

    @property
    def ok(self) -> bool:
        return self.status == "same"


def _as_policy(doc: Any) -> dict[str, Any]:
    """`get-role-policy`의 응답(딕셔너리 또는 URL 인코딩된 문자열)·CLI 출력 전체(`PolicyDocument` 키)·정책 문서 자체를 모두 받아 정책 딕셔너리로 만든다."""
    if isinstance(doc, str):
        text = doc.strip()
        doc = json.loads(text if text.startswith("{") else urllib.parse.unquote(text))
    if isinstance(doc, dict) and "PolicyDocument" in doc and "Statement" not in doc:
        return _as_policy(doc["PolicyDocument"])
    if not isinstance(doc, dict) or "Statement" not in doc:
        raise ValueError("정책 문서 모양이 아니다")
    return doc


def _canon(value: Any) -> str:
    """키 순서·공백에 상관없이 같은지 보려고 정규화한다. 단일 값과 한 칸짜리 목록(`"a"` vs `["a"]`)은 AWS가 같은 뜻으로 읽으므로 같게 본다."""
    def norm(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: norm(x) for k, x in sorted(v.items())}
        if isinstance(v, list):
            return sorted((norm(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        return v

    def unwrap(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: unwrap(x) for k, x in v.items()}
        if isinstance(v, list):
            items = [unwrap(x) for x in v]
            return items[0] if len(items) == 1 and not isinstance(items[0], (dict, list)) else items
        return v
    return json.dumps(norm(unwrap(value)), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compare_policies(local: dict[str, Any], attached: dict[str, Any], source: str) -> Attachment:
    """저장소 정책(`local`)과 역할에 붙은 정책(`attached`)이 같은지 본다. 다르면 어느 문(`Sid`)이 다른지만 적는다(내용은 적지 않는다)."""
    def by_sid(p: dict[str, Any]) -> dict[str, Any]:
        st = p.get("Statement")
        st = st if isinstance(st, list) else [st]
        return {x.get("Sid", f"(Sid 없음 #{i})"): x for i, x in enumerate(st)}
    a, b = by_sid(local), by_sid(attached)
    detail = [f"저장소에만 있는 문: {sid}" for sid in a if sid not in b] + [f"역할에만 있는 문: {sid}" for sid in b if sid not in a]
    detail += [f"내용이 다른 문: {sid}" for sid in a if sid in b and _canon(a[sid]) != _canon(b[sid])]
    if local.get("Version") != attached.get("Version"):
        detail.append("Version이 다르다")
    return Attachment("same" if not detail else "different", detail, source)


def fetch_attached_policy(iam: Any, role: str, name: str) -> Attachment | dict[str, Any]:
    """소유자 자격으로 역할의 인라인 정책을 읽는다. 읽지 못하면(권한 없음·역할/정책 없음·연결 오류) `Attachment(unreadable)`을 돌려준다 — 합격으로 넘기지 않는다."""
    try:
        return _as_policy(iam.get_role_policy(RoleName=role, PolicyName=name)["PolicyDocument"])
    except (ClientError, BotoCoreError, ValueError, KeyError) as exc:
        code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
        return Attachment("unreadable", [f"적용된 정책을 읽지 못했다({code}) — iam:GetRolePolicy 권한을 받거나 계정 관리자의 get-role-policy 결과 파일(--attached-policy-file)로 비교한다"], "get_role_policy")


def _inline_policy_names(iam: Any, role: str, name: str) -> list[str] | Attachment:
    """역할에 붙은 인라인 정책 이름 전부(모든 페이지). 읽지 못하면 `Attachment(unreadable)` — 있는지 없는지 모르는 채로 통과시키지 않는다."""
    names: list[str] = []
    marker: str | None = None
    try:
        for _ in range(50):
            resp = iam.list_role_policies(RoleName=role, **({"Marker": marker} if marker else {}))
            names += list(resp.get("PolicyNames", []))
            if not resp.get("IsTruncated"):
                return names
            marker = resp.get("Marker")
            if not marker:
                break
    except (ClientError, BotoCoreError) as exc:
        code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
        return Attachment("unreadable", [f"역할에 다른 인라인 정책이 있는지 읽지 못했다({code}) — iam:ListRolePolicies 권한을 받거나, 계정 관리자가 list-role-policies 결과가 정책 하나({name})뿐임을 확인한다"], "get_role_policy")
    return Attachment("unreadable", ["인라인 정책 목록을 끝까지 읽지 못했다(다음 쪽 표시 없음)"], "get_role_policy")


def _inline_problems(names: list[str], name: str) -> list[str]:
    """인라인 정책 이름 목록이 **승인한 정책 하나뿐**인지 본다(직접 조회와 관리자 제공 목록이 같은 판정을 쓴다, 자동 리뷰 #64 6차).
    승인한 정책이 없거나(비었거나 다른 이름뿐) 둘 이상이거나 다른 정책이 함께 있으면 문제다."""
    out: list[str] = []
    if name not in names:
        out.append(f"승인한 정책 {name}이 역할의 인라인 정책 목록에 없다(목록: {sorted(names)})")
    elif names.count(name) > 1:
        out.append(f"승인한 정책 {name}이 목록에 {names.count(name)}번 나온다 — 정책 하나뿐이어야 한다")
    extra = sorted(n for n in names if n != name)
    if extra:
        out.append(f"다른 인라인 정책이 함께 연결되어 있다: {extra}")
    return out


def _attached_managed_policies(iam: Any, role: str) -> list[str] | Attachment:
    """역할에 붙은 관리형 정책 이름(모든 페이지). 있으면 허용이 합쳐지므로 시작용 역할에는 없어야 한다. 읽지 못하면 `Attachment(unreadable)` — 모른 채로 통과시키지 않는다."""
    names: list[str] = []
    marker: str | None = None
    try:
        for _ in range(50):
            resp = iam.list_attached_role_policies(RoleName=role, **({"Marker": marker} if marker else {}))
            names += [p.get("PolicyName") or p.get("PolicyArn", "?") for p in resp.get("AttachedPolicies", [])]
            if not resp.get("IsTruncated"):
                return sorted(names)
            marker = resp.get("Marker")
            if not marker:
                break
    except (ClientError, BotoCoreError) as exc:
        code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
        return Attachment("unreadable", [f"역할에 관리형 정책이 붙어 있는지 읽지 못했다({code}) — iam:ListAttachedRolePolicies 권한을 받거나, 계정 관리자가 list-attached-role-policies 결과가 비어 있음을 확인한다"], "get_role_policy")
    return Attachment("unreadable", ["관리형 정책 목록을 끝까지 읽지 못했다(다음 쪽 표시 없음)"], "get_role_policy")


def _read_admin_list(path: str, key: str) -> list[Any]:
    """관리자가 받은 `list-role-policies`·`list-attached-role-policies` 결과 파일에서 `key`의 목록을 읽는다. 모양이 다르거나 잘린 결과면 ValueError."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise ValueError(f"{Path(path).name}: `{key}` 목록이 있는 CLI 결과 전체가 아니다")
    if data.get("IsTruncated"):
        raise ValueError(f"{Path(path).name}: 결과가 잘렸다(IsTruncated) — 전체를 받아 다시 준다")
    return data[key]


def _from_admin_file(text: str, role: str, name: str) -> dict[str, Any]:
    """관리자가 준 `get-role-policy` 결과 파일. 정책 문서만 있는 파일은 어느 역할·정책의 것인지 알 수 없어 받지 않는다."""
    data = json.loads(text)
    if not (isinstance(data, dict) and "PolicyDocument" in data):
        raise ValueError("get-role-policy 결과 전체(RoleName·PolicyName·PolicyDocument)가 아니다 — 정책 문서만 있는 파일은 받지 않는다")
    if data.get("RoleName") != role or data.get("PolicyName") != name:
        raise ValueError(f"역할·정책 이름이 {role}/{name}이 아니다")
    return _as_policy(data["PolicyDocument"])


def check_attachment(local: dict[str, Any], *, iam: Any | None = None, file: str | None = None, inline_file: str | None = None, managed_file: str | None = None,
                     role: str = APPROVED_START_ROLE_NAME, name: str = START_POLICY_NAME, local_path: str | Path | None = None) -> Attachment:
    if file:
        try:
            if local_path is not None and Path(file).resolve() == Path(local_path).resolve():
                raise ValueError("비교할 파일이 저장소 정책 파일 자체다 — 자기 자신과 비교하면 아무것도 확인되지 않는다")
            body = compare_policies(local, _from_admin_file(Path(file).read_text(encoding="utf-8"), role, name), "file")
            if not body.ok:
                return body
            if not (inline_file and managed_file):                  # 본문만으로는 다른 정책이 함께 붙어 있는지 모른다 — 세 결과가 모두 있어야 성공한다(자동 리뷰 #64 5차)
                miss = [n for n, f in (("list-role-policies", inline_file), ("list-attached-role-policies", managed_file)) if not f]
                return Attachment("unreadable", [f"관리자 제공 방식은 get-role-policy 결과 외에 {', '.join(miss)} 결과 파일도 필요하다(--inline-policies-file·--managed-policies-file) — 다른 인라인·관리형 정책이 함께 붙어 있으면 허용이 합쳐진다"], "file")
            managed = [p.get("PolicyName") or p.get("PolicyArn", "?") for p in _read_admin_list(managed_file, "AttachedPolicies")]
            problems = _inline_problems(_read_admin_list(inline_file, "PolicyNames"), name) + ([f"관리형 정책이 연결되어 있다: {sorted(managed)}"] if managed else [])
            return Attachment("different", problems, "file") if problems else body
        except ValueError as exc:                                     # 우리가 만든 사유 문장(비밀값 없음) 또는 JSON 오류
            return Attachment("unreadable", [f"파일을 쓸 수 없다: {exc}"], "file")
        except OSError as exc:
            return Attachment("unreadable", [f"파일을 읽지 못했다({type(exc).__name__})"], "file")
    got = fetch_attached_policy(iam, role, name)
    if isinstance(got, Attachment):
        return got
    result = compare_policies(local, got, "get_role_policy")
    names = _inline_policy_names(iam, role, name)
    if isinstance(names, Attachment):                             # 목록을 읽지 못했다 — 다른 정책이 있는지 모르니 합격으로 넘기지 않는다
        return names
    managed = _attached_managed_policies(iam, role)
    if isinstance(managed, Attachment):                           # 관리형 정책 목록도 마찬가지다(자동 리뷰 #64 5차)
        return managed
    problems = _inline_problems(names, name) + ([f"관리형 정책이 연결되어 있다: {managed}"] if managed else [])
    if problems:                                                  # 본문이 같아도 인라인·관리형 정책이 더 붙어 있거나 승인 정책이 없으면 합격이 아니다
        return Attachment("different", [*result.detail, *problems], "get_role_policy")
    return result


@dataclass(frozen=True)
class Outcome:
    case: Case
    decision: str                                # AWS가 돌려준 값(allowed·explicitDeny·implicitDeny) 또는 오류 설명
    ok: bool


def to_context_entries(context: dict[str, list[str]]) -> list[dict[str, Any]]:
    ctx = {"aws:RequestedRegion": [REGION], **context}
    return [{"ContextKeyName": k, "ContextKeyValues": list(v), "ContextKeyType": "stringList" if k in LIST_KEYS else "boolean" if k in BOOL_KEYS else "string"} for k, v in ctx.items()]


def run_cases(simulate: Callable[[Case], str], cases: list[Case] = CASES) -> list[Outcome]:
    """`simulate(case)`는 `allowed | explicitDeny | implicitDeny` 중 하나를 돌려준다. 허용은 `allow`, 나머지는 `deny`로 보고 기대와 비교한다."""
    out: list[Outcome] = []
    for c in cases:
        try:
            dec = simulate(c)
        except (ClientError, BotoCoreError) as exc:
            code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
            out.append(Outcome(c, f"error:{code}", False))
            continue
        got = "allow" if dec == "allowed" else "deny"
        out.append(Outcome(c, dec, got == c.expect))
    return out


def retarget(policy_text: str, cases: list[Case], old: str, new: str) -> tuple[str, list[Case]]:
    """정책 문서와 사례의 리전 코드를 바꾼다(저장소의 정리용 v03은 서울 판 — 시드니 판은 리전 코드만 다르다, #47). `old == new`면 그대로."""
    if old == new:
        return policy_text, cases
    fix = lambda v: v.replace(old, new)
    return fix(policy_text), [replace(c, resource=fix(c.resource), context={k: [fix(x) for x in vs] for k, vs in c.context.items()}) for c in cases]


def make_simulator(iam: Any, policy: dict[str, Any]) -> Callable[[Case], str]:
    doc = json.dumps(policy)

    def simulate(case: Case) -> str:
        resp = iam.simulate_custom_policy(PolicyInputList=[doc], ActionNames=[case.action], ResourceArns=[case.resource],
                                          ContextEntries=to_context_entries(case.context))
        return resp["EvaluationResults"][0]["EvalDecision"]

    return simulate


def report_markdown(outcomes: list[Outcome], *, started: datetime, title: str | None = None, attachment: Attachment | None = None,
                    label: tuple[str, str] | None = None, trust: Attachment | None = None) -> str:
    bad = [o for o in outcomes if not o.ok]
    passed = not bad and (attachment is None or attachment.ok) and (trust is None or trust.ok)
    att_lines: list[str] = []
    if attachment is not None:
        status_label = {"same": "일치 ✅", "different": "다름 ❌", "unreadable": "확인하지 못함 ⬜(합격 아님)"}[attachment.status]
        snap = ["- 출처는 **관리자가 제공한 `get-role-policy` 결과(스냅샷)** 이다 — 받은 시점 이후에 정책이 바뀌었는지는 확인하지 못했다 ⬜ — 다른 인라인·관리형 정책이 함께 붙어 있는지도 관리자가 준 `list-role-policies`·`list-attached-role-policies` 결과 파일(그 시점의 스냅샷)로만 확인했다"] if attachment.source == "file" else []
        att_lines = ["", f"**적용된 정책과의 동일성(`{(label or (START_POLICY_NAME, APPROVED_START_ROLE_NAME))[0]}` @ `{(label or (START_POLICY_NAME, APPROVED_START_ROLE_NAME))[1]}`, 출처 {attachment.source}): {status_label}**", *snap, *[f"- {d}" for d in attachment.detail], ""]
    if trust is not None:
        t_label = {"same": "합격 ✅(같은 계정의 `user/sg-tester` 하나 · `sts:AssumeRole`만 · MFA 필수)", "different": "합격 아님 ❌", "unreadable": "확인하지 못함 ⬜(합격 아님)"}[trust.status]
        att_lines += [f"**역할 신뢰 정책(출처 {trust.source}): {t_label}**", *[f"- {d}" for d in trust.detail], ""]
    rows = [f"| {o.case.id} | `{o.case.action}` | {o.case.expect} | {o.decision} | {'✅' if o.ok else '❌'} | {o.case.note} |" for o in outcomes]
    return "\n".join([
        f"# {title or '시작용 IAM 정책 검증 — 정책 시뮬레이터 (S0 B7)'}", "",
        f"실행 {started:%Y-%m-%d %H:%M}(UTC). 읽기 전용 계산이고 자원을 만들거나 바꾸지 않았다. 계정 번호는 기록하지 않았다.", "",
        f"**결과: {len(outcomes) - len(bad)}/{len(outcomes)} 일치 — {'합격 ✅' if passed else '합격 아님 ❌'}**", *att_lines, "",
        "| 번호 | 동작 | 기대 | AWS 판정 | 일치 | 설명 |", "|---|---|---|---|---|---|", *rows, "",
        "한계: 보안 그룹 아웃바운드 포트(443)와 역할 신뢰 정책의 주체는 IAM 조건 키가 없어 이 표가 다루지 않는다(게이트·생성 뒤 재확인의 몫).", ""])


def exit_code(bad: list[Any], attachment: Attachment | None, trust: Attachment | None = None) -> int:
    """사례가 하나라도 어긋나거나, 적용된 정책 동일성·신뢰 정책 검사가 합격이 아니면(다름·확인 불가) 실패 종료 코드다."""
    return 0 if not bad and (attachment is None or attachment.ok) and (trust is None or trust.ok) else 1


def _one(v: Any) -> Any:
    return v[0] if isinstance(v, list) and len(v) == 1 else v


def trust_problems(doc: Any, account: str, user: str = "sg-tester") -> list[str]:
    """정리용 역할의 신뢰 정책이 **같은 계정의 `user/sg-tester` 하나가 MFA로만** `sts:AssumeRole`할 수 있게 하는지(#201 자동 리뷰). 문제 문장 목록(빈 목록 = 합격)."""
    try:
        pol = _as_policy(doc)
    except (ValueError, TypeError):
        return ["신뢰 정책을 해석하지 못했다"]
    sts = pol.get("Statement")
    sts = [sts] if isinstance(sts, dict) else sts
    if not isinstance(sts, list) or len(sts) != 1:
        return [f"문장이 정확히 1개가 아니다({len(sts) if isinstance(sts, list) else '?'}개) — 다른 문장이 다른 주체를 허용할 수 있다"]
    st = sts[0]
    out: list[str] = []
    if st.get("Effect") != "Allow":
        out.append("Effect가 Allow가 아니다")
    if any(k in st for k in ("NotPrincipal", "NotAction")):
        out.append("NotPrincipal·NotAction을 쓰면 허용 범위를 확정할 수 없다")
    if _one(st.get("Action")) != "sts:AssumeRole":
        out.append(f"동작이 `sts:AssumeRole` 하나가 아니다({st.get('Action')!r})")
    principal = st.get("Principal")
    want = f"arn:aws:iam::{account}:user/{user}"
    if not (isinstance(principal, dict) and set(principal) == {"AWS"} and _one(principal["AWS"]) == want):
        out.append("주체가 같은 계정의 `user/sg-tester` 하나가 아니다(계정 전체·와일드카드·다른 계정·여러 주체·서비스 주체 금지)")
    mfa = ((st.get("Condition") or {}).get("Bool") or {}).get("aws:MultiFactorAuthPresent")
    if str(_one(mfa)).lower() != "true":
        out.append("`Bool aws:MultiFactorAuthPresent = true` 조건이 없다(BoolIfExists는 키가 없을 때 통과하므로 인정하지 않는다)")
    return out


def check_trust(*, iam: Any | None = None, role_file: str | None = None, account: str, role: str = APPROVED_ROLE_NAME) -> Attachment:
    """실제 역할의 신뢰 정책을 읽어(`iam:GetRole`, 또는 관리자가 준 `aws iam get-role` 결과 파일) `trust_problems`로 판정한다. 읽지 못하면 합격이 아니다."""
    if role_file:
        try:
            data = json.loads(Path(role_file).read_text(encoding="utf-8"))
            r = data.get("Role") if isinstance(data, dict) else None
            if not isinstance(r, dict) or "AssumeRolePolicyDocument" not in r:
                raise ValueError("`aws iam get-role` 결과 전체(Role·AssumeRolePolicyDocument)가 아니다 — 문서만 있는 파일은 어느 역할 것인지 모른다")
            if r.get("RoleName") != role:
                raise ValueError(f"역할 이름이 {role}이 아니다")
            if r.get("Arn") != f"arn:aws:iam::{account}:role/{role}":
                raise ValueError("역할 ARN이 승인한 계정의 역할과 다르다(다른 계정·다른 경로의 같은 이름 역할이거나 ARN이 없다)")   # #201 자동 리뷰 2차
            doc, source = r["AssumeRolePolicyDocument"], "file"
        except (ValueError, OSError) as exc:
            return Attachment("unreadable", [f"역할 파일을 쓸 수 없다: {exc if isinstance(exc, ValueError) else type(exc).__name__}"], "file")
    else:
        try:
            got = iam.get_role(RoleName=role)["Role"]
            if got.get("Arn") != f"arn:aws:iam::{account}:role/{role}":
                return Attachment("different", ["읽은 역할의 ARN이 승인한 계정의 역할과 다르다"], "get_role")
            doc, source = got["AssumeRolePolicyDocument"], "get_role"
        except (ClientError, BotoCoreError, KeyError, TypeError) as exc:
            code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
            return Attachment("unreadable", [f"신뢰 정책을 읽지 못했다({code}) — iam:GetRole 권한을 받거나, 관리자가 `aws iam get-role --role-name {role}` 결과를 --role-file로 준다"], "get_role")
    problems = trust_problems(doc, account)
    return Attachment("different" if problems else "same", problems, source)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="시작용 IAM 정책을 정책 시뮬레이터로 검증(읽기 전용, 소유자 승인 뒤에만)")
    ap.add_argument("--approve", action="store_true", help=f"{ENV_ALLOW_START}=1과 같은 승인 표시")
    ap.add_argument("--set", choices=("start", "v03", "v04"), default="start",
                    help="start: 시작용 정책(B7, 기본) / v03: 정리용 v03이 시작 자원을 직접 못 만드는지(B3-a, 저장소 v03은 서울 판이라 리전 코드를 바꿔 대조) / v04: 정리용 v04의 RDS 허용·거부 사례(서울 판 리전 코드를 바꿔 대조)")
    ap.add_argument("--policy", default=None, help="정책 파일(기본: --set에 맞는 파일)")
    ap.add_argument("--attached-policy-file", default=None,
                    help="계정 관리자가 `aws iam get-role-policy`로 받은 결과 전체(RoleName·PolicyName·PolicyDocument) 파일 — iam:GetRolePolicy 권한이 없을 때 쓴다(--set start). 스냅샷 기준으로 표시된다")
    ap.add_argument("--inline-policies-file", default=None, help="관리자가 `aws iam list-role-policies --role-name sg-start-test`로 받은 결과 파일(--attached-policy-file과 함께 필요)")
    ap.add_argument("--role-file", default=None, help="(--set v04) 관리자가 `aws iam get-role --role-name sg-cleanup-test`로 받은 결과 전체 — 테스터에게 iam:GetRole이 없을 때 신뢰 정책 검사에 쓴다")
    ap.add_argument("--managed-policies-file", default=None, help="관리자가 `aws iam list-attached-role-policies --role-name sg-start-test`로 받은 결과 파일(--attached-policy-file과 함께 필요)")
    args = ap.parse_args(argv)
    if not (args.approve or os.environ.get(ENV_ALLOW_START) == "1"):
        raise RealCallNotApproved(f"실제 AWS(읽기 전용 정책 계산) 호출이다 — 소유자의 명시 승인 뒤 {ENV_ALLOW_START}=1(또는 --approve)로 실행한다")
    account = os.environ.get(ENV_ACCOUNT)
    if not account or not account.isdigit() or len(account) != 12:
        raise SessionConfigError(f"{ENV_ACCOUNT}(승인한 시험 계정 번호 12자리)가 필요하다")
    region = resolve_region()
    cases = list(V04_CASES if args.set == "v04" else V03_CASES if args.set == "v03" else START_V03_CASES)
    policy_path = Path(args.policy or (V04_POLICY if args.set == "v04" else V03_POLICY if args.set == "v03" else DEFAULT_POLICY))
    if args.set == "v04" and hashlib.sha256(policy_path.read_bytes()).hexdigest() != V04_SHA256:   # 정식 합격 기록은 고정한 v04로만(#201 자동 리뷰 3차)
        raise SessionConfigError("v04 정책 파일이 적용·검증한 고정본(V04_SHA256)과 다르다 — 정책을 바꾸려면 새 버전·재적용·재검증이 먼저다")
    policy_text = policy_path.read_text(encoding="utf-8")
    if args.set in ("v03", "v04"):
        policy_text, cases = retarget(policy_text, cases, V03_REGION, region)
    policy = json.loads(policy_text)
    profile = require_profile(os.environ.get(ENV_PROFILE))                 # AWS를 부르기 전에: 프로파일 없이 기본 자격으로 돌면 관리자 자격으로 시뮬레이터가 성공할 수 있다
    session = boto3.Session(profile_name=profile, region_name=region)
    identity = session.client("sts").get_caller_identity()
    if identity["Account"] != account:
        raise SessionConfigError("호출자 계정이 승인한 시험 계정과 다르다 — 프로파일 설정을 확인한다")
    verify_tester_identity(identity.get("Arn", ""), account)             # 계정이 같아도 `user/sg-tester`가 아니면 중단한다
    started = datetime.now(timezone.utc)
    outcomes = run_cases(make_simulator(session.client("iam"), policy), cases)
    trust: Attachment | None = None                                  # v04만 신뢰 정책까지 본다
    if args.set == "v03":
        attachment = None                                              # 옛 v03은 관리형 정책이라 이번 범위 밖(⬜)
    elif args.set == "v04":                                            # 정리용 역할에 **승인한 v04 하나만**(다른 인라인·관리형 정책 없이) 붙었는지 — 시뮬레이터 합격만으로는 실제 역할의 권한을 모른다(자동 리뷰 #76)
        attachment = check_attachment(policy, iam=session.client("iam"), file=args.attached_policy_file, inline_file=args.inline_policies_file, managed_file=args.managed_policies_file,
                                      role=APPROVED_ROLE_NAME, name=CLEANUP_POLICY_NAME, local_path=args.policy or V04_POLICY)
        trust = check_trust(iam=session.client("iam"), role_file=args.role_file, account=account)   # 누가 이 역할을 맡을 수 있는가도 합격 조건(#201 자동 리뷰)
    else:
        attachment = check_attachment(policy, iam=session.client("iam"), file=args.attached_policy_file, inline_file=args.inline_policies_file, managed_file=args.managed_policies_file,
                                      local_path=args.policy or DEFAULT_POLICY)
    out = Path("results")
    out.mkdir(exist_ok=True)
    name = {"v03": "l2_start_policy_v03.md", "v04": "l2_cleanup_policy_v04.md"}.get(args.set, "l2_start_policy.md")
    title = {"v03": "정리용 v03의 직접 생성 차단 — 정책 시뮬레이터 (S0 B3-a)", "v04": "정리용 v04의 RDS 허용·거부 — 정책 시뮬레이터"}.get(args.set)
    label = (CLEANUP_POLICY_NAME, APPROVED_ROLE_NAME) if args.set == "v04" else (START_POLICY_NAME, APPROVED_START_ROLE_NAME)
    (out / name).write_text(report_markdown(outcomes, started=started, title=title, attachment=attachment, label=label, trust=trust), encoding="utf-8")
    bad = [o for o in outcomes if not o.ok]
    print(mask(f"{len(outcomes) - len(bad)}/{len(outcomes)} 일치 → results/{name}"))
    for o in bad:
        print(mask(f"  어긋남 {o.case.id} {o.case.action}: 기대 {o.case.expect}, AWS {o.decision} — {o.case.note}"))
    if attachment is not None:
        print(mask(f"적용된 정책과의 동일성: {attachment.status} (출처 {attachment.source})"))
        for d in attachment.detail:
            print(mask(f"  {d}"))
    if trust is not None:
        print(mask(f"역할 신뢰 정책: {trust.status} (출처 {trust.source})"))
        for d in trust.detail:
            print(mask(f"  {d}"))
    return exit_code(bad, attachment, trust)


if __name__ == "__main__":
    raise SystemExit(main())
