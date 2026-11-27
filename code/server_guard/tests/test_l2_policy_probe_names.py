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
