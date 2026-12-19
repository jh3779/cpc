"""정리용 IAM 정책 v04(`IAM정책-v04.json`) 오프라인 검증 — #58·#60의 RDS 권한 결정(2026-11-28(토) 소유자: v03은 그대로 두고 v04 신설).

확인하는 것: ① v03의 15개 문이 **한 글자도 바뀌지 않고** 앞에 그대로 있고 RDS 문만 더해졌는지(v03 파일 자체의 해시는 `test_start_policy.py`가 지킨다), ② 사례표(`V04_CASES`)와 v03의 기존 기대(`V03_CASES`)가
v04에서도 로컬 판정기로 모두 맞는지, ③ 정책이 코드가 실제로 만드는 이름·태그와 맞는지, ④ 크기 한도, ⑤ 시드니 판으로 리전 코드를 바꿔도 같은지.
한계(정직하게): 로컬 판정기는 AWS 판정이 아니다 — **합격 판정은 소유자 자격의 정책 시뮬레이터(`l2_start_policy_check --set v04`)**이고 아직 돌리지 않았다 ⬜.
만들면서 태그를 줄 때(`Tags`) 별도 `rds:AddTagsToResource` 권한이 필요한지는 실제 AWS에서 확인하지 못했다 ⬜ — 필요하다는 가정으로 같은 조건의 문에 넣어 두었다."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

from server_guard.start_policy_cases import V03_CASES, V03_REGION, V04_CASES, evaluate

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
V03 = json.loads((DIR / "IAM정책-v03.json").read_text(encoding="utf-8"))
V04 = json.loads((DIR / "IAM정책-v04.json").read_text(encoding="utf-8"))
V04_SHA256_PREFIX = None   # v04를 소유자가 적용한 뒤 해시를 고정한다(적용 전에는 문서 개정이 가능하다)


def test_v04_keeps_every_v03_statement_unchanged_and_only_adds_rds_statements():
    n = len(V03["Statement"])
    assert V04["Statement"][:n] == V03["Statement"]
    extra = V04["Statement"][n:]
    assert extra, "RDS 문이 없다"
    for st in extra:
        acts = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        assert all(a.startswith("rds:") or a == "rbin:ListRules" for a in acts), st["Sid"]       # 이번 개정은 RDS와, 시드니 판 v03에 있던 휴지통 읽기 한 문장뿐이다
    assert len({s["Sid"] for s in V04["Statement"]}) == len(V04["Statement"])


@pytest.mark.parametrize("case", V04_CASES, ids=[c.id for c in V04_CASES])
def test_the_local_evaluator_agrees_with_every_rds_expectation(case):
    assert evaluate(V04, case) == case.expect, f"{case.id} {case.action} {case.resource} — {case.note}"


@pytest.mark.parametrize("case", V03_CASES, ids=[c.id for c in V03_CASES])
def test_v04_still_meets_every_v03_expectation_including_no_db_creation(case):
    assert evaluate(V04, case) == case.expect, f"{case.id} {case.action} — {case.note}"      # V19(DB 생성 거부) 포함: v04도 생성은 열지 않는다


def test_the_case_table_has_unique_ids_and_covers_allowed_and_denied():
    assert len({c.id for c in V04_CASES}) == len(V04_CASES)
    assert len([c for c in V04_CASES if c.expect == "allow"]) >= 14 and len([c for c in V04_CASES if c.expect == "deny"]) >= 18


def test_no_rds_allow_statement_grants_a_wildcard_action_or_all_resources_for_writes():
    for st in V04["Statement"][len(V03["Statement"]):]:
        if st["Effect"] != "Allow":
            continue
        acts = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        assert not any(a.endswith(":*") for a in acts), st["Sid"]
        if [a for a in acts if not re.match(r"(rds|rbin):(Describe|List)", a)]:
            assert st["Resource"] != "*", f"쓰기 허용이 모든 자원에 열려 있다: {st['Sid']}"


def test_rds_writes_that_can_create_or_delete_are_limited_to_the_names_and_tags_the_code_uses():
    by_sid = {s["Sid"]: s for s in V04["Statement"]}
    assert by_sid["RestoreCheckTempDb"]["Resource"].endswith(":db:sg-restore-????????")                  # 접두어 + 정확히 8자(어댑터가 만드는 `sg-restore-<hex8>`) — 우연히 겹치는 이름은 열리지 않는다
    assert by_sid["DeleteOnlyRestoreCheckTempDb"]["Resource"].endswith(":db:sg-restore-????????")
    assert by_sid["DbSnapshotNamedSgDbsnap"]["Resource"].endswith(":snapshot:sg-dbsnap-????????")
    for sid in ("TagNewDbSnapshotOnCreate", "TagNewRestoreCheckDbOnCreate"):
        assert by_sid[sid]["Resource"].endswith("????????"), sid
    for sid in ("TagNewDbSnapshotOnCreate", "TagNewRestoreCheckDbOnCreate"):                  # 만들면서 붙이는 태그는 **아직 env 태그가 없는 새 자원에만**(기존 자원의 env 재분류 차단, 자동 리뷰 #76)
        assert by_sid[sid]["Condition"]["Null"] == {"aws:ResourceTag/env": "true"}, sid
        assert "aws:RequestTag/env" in by_sid[sid]["Condition"]["StringEquals"]
    assert "Bool" not in by_sid["TagNewRestoreCheckDbOnCreate"]["Condition"]                   # AddTagsToResource 요청에는 공개 접근 여부 키가 없다 — Bool을 걸면 영영 허용되지 않는다
    assert by_sid["RestoreCheckTempDb"]["Condition"]["Bool"] == {"rds:PubliclyAccessible": "false"}
    assert by_sid["DeleteOnlyRestoreCheckTempDb"]["Condition"]["StringEquals"] == {"aws:ResourceTag/env": "test", "aws:ResourceTag/purpose": "restore-check"}


def test_the_names_and_tags_in_the_policy_match_what_the_adapter_uses():
    """어댑터(#58·#60)가 쓰는 접두어·태그 키와 정책이 어긋나면(한쪽만 바뀌면) 실제 AWS에서만 AccessDenied가 난다 — 문자열을 코드에서 직접 읽어 대조한다."""
    import server_guard.boto3_cloud as m
    # 어댑터는 종류별 믹스인(`boto3_db.py` 등)으로 나뉘었다 — 한 파일만 읽으면 RDS 코드를 못 보고 조용히 건너뛴다(12-03 main 합침에서 발견). 형제 파일 전부를 읽는다.
    src = "\n".join(f.read_text(encoding="utf-8") for f in sorted(Path(m.__file__).parent.glob("boto3_*.py")))
    assert "restore_db_instance_from_db_snapshot" in src, "RDS 어댑터(#58·#60)는 main에 병합돼 있다 — 못 찾으면 대조가 빠진 것이다"
    assert "sg-dbsnap-" in src and "sg-restore-" in src
    for tag in ("env", "purpose", "expires"):
        assert f'"Key": "{tag}"' in src
    assert '"Key": responsible_tag_key()' in src                           # 책임자 표시 태그는 이름 정하는 함수로 붙인다(D-125 2단계) — 값은 아래에서 정책과 대조
    from server_guard.tag_keys import responsible_tag_key
    lists = [st["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"] for st in V04["Statement"]
             if "expires" in st.get("Condition", {}).get("ForAllValues:StringEquals", {}).get("aws:TagKeys", [])]   # 임시 복원 DB에 태그를 다는 문장만
    assert lists and all(responsible_tag_key() in keys for keys in lists)   # 지금 어댑터가 붙이는 키를 현행(적용된) 정책이 허용한다 — 켜기 전에 새 판 적용이 먼저다


def test_weakening_v04_is_caught_by_the_cases():
    weak = copy.deepcopy(V04)
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] not in ("DenyDeleteDbExceptRestoreCheckTemp", "DenyDbDestructiveChanges")]
    weak["Statement"].append({"Sid": "Oops", "Effect": "Allow", "Action": ["rds:DeleteDBInstance", "rds:DeleteDBSnapshot", "rds:ModifyDBInstance"], "Resource": "*"})
    assert {c.id for c in V04_CASES if evaluate(weak, c) != c.expect} >= {"X10", "X12", "X13", "X14"}
    for sid in ("TagNewDbSnapshotOnCreate", "TagNewRestoreCheckDbOnCreate"):
        no_guard = copy.deepcopy(V04)
        for st in no_guard["Statement"]:
            if st["Sid"] == sid:
                del st["Condition"]["Null"]
        assert {c.id for c in V04_CASES if evaluate(no_guard, c) != c.expect} & {"X21", "X22"}, sid          # 재분류 방어를 지우면 사례가 잡는다
    open_restore = copy.deepcopy(V04)
    for s in open_restore["Statement"]:
        if s["Sid"] == "RestoreCheckTempDb":
            del s["Condition"]["Bool"]
    assert {c.id for c in V04_CASES if evaluate(open_restore, c) != c.expect} >= {"X05", "X06"}


def test_the_policy_size_needs_the_role_inline_slot_not_a_managed_policy():
    size = len(re.sub(r"\s", "", json.dumps(V04)))
    assert size <= 10240, size                       # 역할 인라인 정책 한도(공백 제외)
    assert size > 6144, size                         # 관리형 정책 한도를 넘으므로 **역할 인라인으로 붙인다**(시드니 판은 문장이 더 있어 더 크다). 줄여서 이 아래로 내려가면 이 시험을 고친다


def test_retargeting_v04_to_sydney_keeps_every_expectation():
    from server_guard.l2_start_policy_check import retarget
    text, cases = retarget((DIR / "IAM정책-v04.json").read_text(encoding="utf-8"), list(V04_CASES), V03_REGION, "ap-southeast-2")
    assert "ap-northeast-2" not in text and all("ap-northeast-2" not in c.resource for c in cases)
    sydney = json.loads(text)
    assert all(evaluate(sydney, c) == c.expect for c in cases)


def test_the_simulator_runner_accepts_the_v04_set(monkeypatch):
    from server_guard.l2_start_policy_check import RealCallNotApproved, main
    monkeypatch.delenv("SERVER_GUARD_ALLOW_START_AWS", raising=False)
    with pytest.raises(RealCallNotApproved):
        main(["--set", "v04"])                       # 승인 없이는 실제 AWS를 부르지 않는다(선택지가 인식돼야 이 예외까지 간다)


# ---- 자동 리뷰 #76 ----
def test_the_known_residual_risk_is_visible_in_the_case_table_not_hidden():
    k = [c for c in V04_CASES if c.id.startswith("K")]
    assert {c.id for c in k} == {"K01", "K02a", "K02b"} and all(c.expect == "allow" and "알려진 잔여 위험" in c.note for c in k)   # 허용으로 남는 틈을 사례로 드러낸다(숨기지 않는다)


def test_the_tag_then_delete_path_on_an_untagged_legacy_db_is_recorded_as_two_allowed_requests():
    """자동 리뷰 #76 2차: 태그 없는 기존 sg-restore-???????? DB에 표시를 붙인 뒤 지우는 경로. IAM만으로는 막지 못하므로(만들면서 주는 태그와 같은 동작) 사례로 남기고 운영 전제로 막는다."""
    a = next(c for c in V04_CASES if c.id == "K02a")
    b = next(c for c in V04_CASES if c.id == "K02b")
    assert a.resource == b.resource and evaluate(V04, a) == "allow" and evaluate(V04, b) == "allow"


def test_names_that_only_look_alike_are_not_opened_by_the_narrowed_patterns():
    """프로젝트 DB 이름(`sg-{프로젝트}-db-…`)이 `sg-restore-`로 시작해도(프로젝트명이 restore…) 삭제·표시 붙이기 허용문에 걸리지 않는다(#58 의견의 이름 겹침)."""
    assert {c.id: evaluate(V04, c) for c in V04_CASES if c.id in ("X25", "X26", "X27")} == {"X25": "deny", "X26": "deny", "X27": "deny"}


def test_the_simulator_gets_boolean_context_for_boolean_condition_keys():
    from server_guard.l2_start_policy_check import to_context_entries
    entries = {e["ContextKeyName"]: e for e in to_context_entries({"rds:PubliclyAccessible": ["false"], "aws:TagKeys": ["env"], "aws:RequestTag/env": ["test"]})}
    assert entries["rds:PubliclyAccessible"]["ContextKeyType"] == "boolean" and entries["rds:PubliclyAccessible"]["ContextKeyValues"] == ["false"]
    assert entries["aws:TagKeys"]["ContextKeyType"] == "stringList" and entries["aws:RequestTag/env"]["ContextKeyType"] == "string"


class _Iam:
    def __init__(self, inline, managed=(), doc=None):
        self.inline, self.managed, self.doc, self.calls = list(inline), list(managed), doc, []

    def list_role_policies(self, RoleName, Marker=None):
        self.calls.append(("list_role_policies", RoleName))
        return {"PolicyNames": self.inline, "IsTruncated": False}

    def list_attached_role_policies(self, RoleName, Marker=None):
        return {"AttachedPolicies": [{"PolicyName": n, "PolicyArn": f"arn:aws:iam::aws:policy/{n}"} for n in self.managed], "IsTruncated": False}

    def get_role_policy(self, RoleName, PolicyName):
        self.calls.append(("get_role_policy", RoleName, PolicyName))
        return {"RoleName": RoleName, "PolicyName": PolicyName, "PolicyDocument": self.doc}


def _check(iam):
    from server_guard.aws_session import APPROVED_ROLE_NAME
    from server_guard.l2_start_policy_check import CLEANUP_POLICY_NAME, check_attachment
    return check_attachment(V04, iam=iam, role=APPROVED_ROLE_NAME, name=CLEANUP_POLICY_NAME)


def test_the_v04_check_requires_exactly_the_approved_policy_on_the_cleanup_role():
    from server_guard.l2_start_policy_check import CLEANUP_POLICY_NAME
    ok = _check(_Iam([CLEANUP_POLICY_NAME], doc=copy.deepcopy(V04)))
    assert ok.ok and ok.status == "same"
    iam = _Iam([CLEANUP_POLICY_NAME], doc=copy.deepcopy(V04))
    _check(iam)
    assert ("get_role_policy", "sg-cleanup-test", CLEANUP_POLICY_NAME) in iam.calls                  # 시작용이 아니라 정리용 역할의 v04를 읽는다


@pytest.mark.parametrize("inline,managed", [(["sg-cleanup-v04", "server-guard-iam-policy-v03"], []),     # 옛 v03이 함께 붙어 있다
                                            (["server-guard-iam-policy-v03"], []),                       # v04가 없고 v03뿐이다
                                            (["sg-cleanup-v04"], ["ReadOnlyAccess"]),                    # 관리형 정책이 함께 붙어 있다
                                            ([], [])])                                                   # 아무것도 없다
def test_the_v04_check_fails_when_another_policy_is_attached_or_v04_is_missing(inline, managed):
    r = _check(_Iam(inline, managed, doc=copy.deepcopy(V04)))
    assert not r.ok, (inline, managed, r.status, r.detail)


def test_the_v04_check_fails_when_the_applied_body_differs():
    weak = copy.deepcopy(V04)
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] != "DenyDeleteDbExceptRestoreCheckTemp"]
    r = _check(_Iam(["sg-cleanup-v04"], doc=weak))
    assert not r.ok and any("DenyDeleteDbExceptRestoreCheckTemp" in d for d in r.detail)
