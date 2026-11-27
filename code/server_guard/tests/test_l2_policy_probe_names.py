"""정책 검사의 probe 이름이 실행마다 고유한지(정경님 리뷰 #50) — 가짜 세션만 쓴다."""
from __future__ import annotations

from unittest.mock import MagicMock

from server_guard.l2_policy_check import PROBE_USER, build_cases


def _role_probe_name():
    s = MagicMock()
    iam = s.client.return_value                                              # 모든 client가 같은 가짜를 돌려준다
    cases = build_cases(s, "ap-southeast-2", None, {})
    next(c for c in cases if c.name.startswith("IAM 역할 태그")).call()
    return iam.list_role_tags.call_args.kwargs["RoleName"]


def test_the_nonexistent_role_probe_gets_a_unique_name_each_run():
    a, b = _role_probe_name(), _role_probe_name()
    assert a != b and a.startswith("sg-policy-probe-role-") and PROBE_USER not in (a, b)   # 계정에 우연히 같은 이름의 역할이 있어도 "없는 역할" 가정이 깨지지 않는다


def _attach_probe_user_name():
    s = MagicMock()
    iam = s.client.return_value
    cases = build_cases(s, "ap-southeast-2", None, {})
    next(c for c in cases if c.name == "IAM 정책 연결").call()
    return iam.attach_user_policy.call_args.kwargs["UserName"]


def test_the_policy_attach_probe_never_uses_a_fixed_user_name():
    """자동 리뷰(#50 9차): 고정 이름 `sg-policy-probe-nouser`가 계정의 실제 사용자와 겹치면, 정책이 잘못 허용될 때 읽기 전용 정책이 그대로 붙은 채 남는다. 실행마다 고유한 이름을 쓴다."""
    a, b = _attach_probe_user_name(), _attach_probe_user_name()
    assert a != b and a.startswith("sg-policy-probe-nouser-") and "sg-policy-probe-nouser" not in (a, b)


def test_no_iam_write_probe_in_the_policy_check_uses_a_literal_user_or_role_name():
    """정책 검사의 IAM 변경 호출(생성·연결·삭제)은 이름을 리터럴이 아니라 실행별 변수로만 받는다."""
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "src" / "server_guard" / "l2_policy_check.py").read_text(encoding="utf-8")
    for m in re.finditer(r"iam\.(create_user|attach_user_policy|delete_user|put_user_policy|create_role|attach_role_policy)\(([^)]*)\)", src):
        assert not re.search(r'(UserName|RoleName)="', m.group(2)), m.group(0)
