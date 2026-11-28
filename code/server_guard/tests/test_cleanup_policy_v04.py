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

DIR = Path(__file__).resolve().parents[3] / "docs" / "design" / "policies"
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
        assert all(a.startswith("rds:") for a in acts), st["Sid"]                       # 이번 개정은 RDS만 건드린다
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
        if [a for a in acts if not re.match(r"rds:(Describe|List)", a)]:
            assert st["Resource"] != "*", f"쓰기 허용이 모든 자원에 열려 있다: {st['Sid']}"


def test_rds_writes_that_can_create_or_delete_are_limited_to_the_names_and_tags_the_code_uses():
    by_sid = {s["Sid"]: s for s in V04["Statement"]}
    assert by_sid["RestoreCheckTempDb"]["Resource"].endswith(":db:sg-restore-*")
    assert by_sid["DeleteOnlyRestoreCheckTempDb"]["Resource"].endswith(":db:sg-restore-*")
    assert by_sid["DbSnapshotWithEnvTestTag"]["Resource"].endswith(":snapshot:sg-dbsnap-*")
    assert by_sid["RestoreCheckTempDb"]["Condition"]["Bool"] == {"rds:PubliclyAccessible": "false"}
    assert by_sid["DeleteOnlyRestoreCheckTempDb"]["Condition"]["StringEquals"] == {"aws:ResourceTag/env": "test", "aws:ResourceTag/purpose": "restore-check"}


def test_the_names_and_tags_in_the_policy_match_what_the_adapter_uses():
    """어댑터(#58·#60)가 쓰는 접두어·태그 키와 정책이 어긋나면(한쪽만 바뀌면) 실제 AWS에서만 AccessDenied가 난다 — 문자열을 코드에서 직접 읽어 대조한다."""
    import server_guard.boto3_cloud as m
    src = Path(m.__file__).read_text(encoding="utf-8")
    if "restore_db_instance_from_db_snapshot" not in src:
        pytest.skip("RDS 어댑터(#58·#60)가 아직 병합되지 않았다 — 병합 뒤 이 대조가 켜진다")
    assert "sg-dbsnap-" in src and "sg-restore-" in src
    for tag in ("env", "purpose", "owner", "expires"):
        assert f'"Key": "{tag}"' in src


def test_weakening_v04_is_caught_by_the_cases():
    weak = copy.deepcopy(V04)
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] not in ("DenyDeleteDbExceptRestoreCheckTemp", "DenyDbDestructiveChanges")]
    weak["Statement"].append({"Sid": "Oops", "Effect": "Allow", "Action": ["rds:DeleteDBInstance", "rds:DeleteDBSnapshot", "rds:ModifyDBInstance"], "Resource": "*"})
    assert {c.id for c in V04_CASES if evaluate(weak, c) != c.expect} >= {"X10", "X12", "X13", "X14"}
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
