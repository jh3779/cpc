"""정리용 역할 `sg-cleanup-test`의 **신뢰 정책**(누가 이 역할을 맡을 수 있는가)도 v04 합격 조건이다(#201 자동 리뷰).

권한 정책 본문이 같아도 신뢰 정책이 계정 전체(`:root`)·와일드카드를 허용하거나 MFA 조건을 빠뜨리면, 승인하지 않은 주체가 v04 권한(K02의 표시 후 DB 삭제)을
쓸 수 있다. 합격: 문장 하나 · Allow · `sts:AssumeRole`만 · 주체는 같은 계정의 `user/sg-tester` 하나 · `aws:MultiFactorAuthPresent`가 참.
읽지 못하면(권한 없음) 합격이 아니다 — 관리자가 준 `get-role` 결과 파일로 대신할 수 있다."""
from __future__ import annotations

import json
import urllib.parse

import pytest
from botocore.exceptions import ClientError

from server_guard import l2_start_policy_check as m

ACCT = "123456789012"
GOOD = {"Version": "2012-10-17", "Statement": [{"Sid": "OwnerWithMfaOnly", "Effect": "Allow",
        "Principal": {"AWS": f"arn:aws:iam::{ACCT}:user/sg-tester"}, "Action": "sts:AssumeRole",
        "Condition": {"Bool": {"aws:MultiFactorAuthPresent": "true"}, "NumericLessThan": {"aws:MultiFactorAuthAge": "3600"}}}]}


def _with(**change):
    doc = json.loads(json.dumps(GOOD))
    doc["Statement"][0].update(change)
    return doc


def test_the_approved_trust_policy_passes():
    assert m.trust_problems(GOOD, ACCT) == []
    assert m.trust_problems(urllib.parse.quote(json.dumps(GOOD)), ACCT) == []          # get-role이 URL 인코딩 문자열로 줄 때


@pytest.mark.parametrize("doc", [
    _with(Principal={"AWS": f"arn:aws:iam::{ACCT}:root"}),                             # 계정 전체
    _with(Principal={"AWS": "*"}), _with(Principal="*"),
    _with(Principal={"AWS": f"arn:aws:iam::999999999999:user/sg-tester"}),              # 다른 계정
    _with(Principal={"AWS": [f"arn:aws:iam::{ACCT}:user/sg-tester", f"arn:aws:iam::{ACCT}:user/other"]}),
    _with(Principal={"Service": "ec2.amazonaws.com"}),
    _with(Action="sts:*"), _with(Action=["sts:AssumeRole", "sts:TagSession"]),
    _with(Effect="Deny"),
    _with(Condition={}), _with(Condition={"Bool": {"aws:MultiFactorAuthPresent": "false"}}),
    _with(Condition={"BoolIfExists": {"aws:MultiFactorAuthPresent": "true"}}),          # 없으면 통과하는 형태
    {**GOOD, "Statement": GOOD["Statement"] + [{"Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCT}:root"}, "Action": "sts:AssumeRole"}]},
    {**GOOD, "Statement": [{**GOOD["Statement"][0], "NotPrincipal": {"AWS": "x"}}]},
    {"Version": "2012-10-17", "Statement": []},
])
def test_any_widening_of_who_can_assume_the_role_fails(doc):
    assert m.trust_problems(doc, ACCT)


class FakeIam:
    def __init__(self, doc=None, error=None, arn_account=ACCT):
        self.doc, self.error, self.arn_account = doc, error, arn_account

    def get_role(self, RoleName):
        if self.error:
            raise ClientError({"Error": {"Code": self.error}}, "GetRole")
        return {"Role": {"RoleName": RoleName, "Arn": f"arn:aws:iam::{self.arn_account}:role/{RoleName}", "AssumeRolePolicyDocument": self.doc}}


def test_check_trust_reads_the_live_role():
    assert m.check_trust(iam=FakeIam(GOOD), account=ACCT).ok
    bad = m.check_trust(iam=FakeIam(_with(Principal={"AWS": "*"})), account=ACCT)
    assert bad.status == "different"


def test_an_unreadable_trust_policy_is_not_a_pass():
    got = m.check_trust(iam=FakeIam(error="AccessDenied"), account=ACCT)
    assert got.status == "unreadable" and not got.ok


def test_an_admin_role_file_can_stand_in_but_must_be_the_right_role(tmp_path):
    f = tmp_path / "role.json"
    arn = f"arn:aws:iam::{ACCT}:role/sg-cleanup-test"
    f.write_text(json.dumps({"Role": {"RoleName": "sg-cleanup-test", "Arn": arn, "AssumeRolePolicyDocument": GOOD}}))
    assert m.check_trust(role_file=str(f), account=ACCT).ok
    f.write_text(json.dumps({"Role": {"RoleName": "sg-start-test", "Arn": arn, "AssumeRolePolicyDocument": GOOD}}))
    assert m.check_trust(role_file=str(f), account=ACCT).status == "unreadable"
    f.write_text(json.dumps(GOOD))                                                     # 문서만 있는 파일은 어느 역할 것인지 모른다
    assert m.check_trust(role_file=str(f), account=ACCT).status == "unreadable"


def test_exit_code_fails_when_the_trust_check_did_not_pass():
    same = m.Attachment("same", [], "get_role_policy")
    assert m.exit_code([], same, m.Attachment("same", [], "get_role")) == 0
    assert m.exit_code([], same, m.Attachment("unreadable", ["x"], "get_role")) == 1
    assert m.exit_code([], same, m.Attachment("different", ["x"], "get_role")) == 1


def test_the_report_shows_the_trust_result():
    o = m.Outcome(m.V04_CASES[0], "allowed", True)
    from datetime import datetime, timezone
    text = m.report_markdown([o], started=datetime.now(timezone.utc), attachment=m.Attachment("same", [], "get_role_policy"),
                             trust=m.Attachment("different", ["주체가 계정 전체"], "get_role"))
    assert "신뢰 정책" in text and "합격 아님" in text


def test_the_v04_policy_file_is_pinned_to_the_applied_and_verified_bytes():
    """개인 계정에 적용·검증한 v04(서울 원본, 시드니로 리전만 바꿔 적용)의 바이트를 고정한다 — 바꾸려면 새 버전·재적용·재검증이 필요하다(#201 선택 개선)."""
    import hashlib
    assert hashlib.sha256(m.V04_POLICY.read_bytes()).hexdigest() == m.V04_SHA256


@pytest.mark.parametrize("arn", [
    "arn:aws:iam::999999999999:role/sg-cleanup-test",          # 다른 계정의 같은 이름 역할(그 역할이 승인 계정의 sg-tester를 신뢰해도)
    f"arn:aws:iam::{ACCT}:role/other/sg-cleanup-test",         # 경로가 다른 역할
    None,                                                      # ARN 없는 파일
])
def test_a_role_file_from_another_account_or_without_an_arn_is_not_accepted(tmp_path, arn):
    role = {"RoleName": "sg-cleanup-test", "AssumeRolePolicyDocument": GOOD, **({"Arn": arn} if arn else {})}
    f = tmp_path / "role.json"
    f.write_text(json.dumps({"Role": role}))
    assert m.check_trust(role_file=str(f), account=ACCT).status == "unreadable"


def test_a_live_role_from_another_account_is_not_a_pass():
    assert not m.check_trust(iam=FakeIam(GOOD, arn_account="999999999999"), account=ACCT).ok


@pytest.mark.parametrize("how", ["altered", "copy"])
def test_v04_runs_only_on_the_pinned_policy_bytes(tmp_path, monkeypatch, how):
    """`--set v04`의 정식 합격 기록은 고정한 v04 바이트로만 만든다 — 다른 파일이면 AWS를 부르기 전에 멈춘다(#201 자동 리뷰 3차)."""
    src = m.V04_POLICY.read_bytes()
    f = tmp_path / "v04.json"
    f.write_bytes(src.replace(b'"Version"', b'"Version" ', 1) if how == "altered" else src)
    monkeypatch.setenv("SERVER_GUARD_ALLOW_START_AWS", "1")
    monkeypatch.setenv("SERVER_GUARD_ACCOUNT_ID", ACCT)
    monkeypatch.setenv("SERVER_GUARD_AWS_PROFILE", "sg-tester")
    called = []
    monkeypatch.setattr(m.boto3, "Session", lambda *a, **k: called.append(1) or (_ for _ in ()).throw(RuntimeError("세션까지 왔다")))
    if how == "altered":
        with pytest.raises(m.SessionConfigError):
            m.main(["--set", "v04", "--policy", str(f)])
        assert called == []
    else:
        with pytest.raises(RuntimeError):                                  # 같은 바이트면 해시 검사를 지나 세션 단계까지 간다
            m.main(["--set", "v04", "--policy", str(f)])
