"""A2A 시험 입구(`a2a_aws.py`)의 승인·확인·정리 연결 시험 — `a2a-sdk`가 없는 환경에서도 도는 소스 검사.
자동 리뷰(#50): 승인 범위 밖의 A2A 시험이 L2 공통 승인으로 실행되고 정리가 다른 실행의 볼륨까지 지울 수 있었다."""
from __future__ import annotations

import re
from pathlib import Path

SRC = (Path(__file__).resolve().parent.parent / "src" / "server_guard" / "a2a_aws.py").read_text(encoding="utf-8")


def _body(name: str) -> str:
    m = re.search(rf"\n(?:async )?def {name}\(.*?(?=\n(?:async )?def |\nclass |\Z)", SRC, flags=re.S)
    assert m, name
    return m.group(0)


def test_the_session_helper_refuses_without_the_a2a_approval_before_anything_else():
    body = _body("_aws_session")
    assert body.index("require_a2a_approval(") < body.index("session_from_env(")


def test_main_asks_in_this_order_a2a_approval_then_confirmation_then_session_then_policy_check_then_the_run():
    body = _body("main")
    order = ["require_a2a_approval(", "require_change_confirmation(", "session_from_env(", "l2_policy_check", "asyncio.run(main_async"]
    idx = [body.index(x) for x in order]
    assert idx == sorted(idx), dict(zip(order, idx))
    assert "--approve-a2a" in body


def test_the_final_cleanup_only_names_this_runs_volumes():
    calls = [m.group(0) for m in re.finditer(r"\bsweep\(ec2[^\n]*", SRC)]
    assert calls and all("request_ids=" in c for c in calls), calls


def test_every_run_registers_its_request_id_before_it_creates_anything():
    body = _body("run_aws_once")
    assert "OWNED_REQUEST_IDS.add(req_id)" in body
    assert body.index("OWNED_REQUEST_IDS.add(req_id)") < body.index("svc.start()")


def test_a_directly_started_service_is_refused_first_thing_in_serve_main():
    body = _body("serve_main")
    first = [ln for ln in body.splitlines() if ln.strip() and not ln.strip().startswith(("def ", '"""', "#"))][0]
    assert "require_verified_parent(" in first, first                                  # 인자 해석·세션·AWS 호출보다 먼저


def test_the_parent_marks_itself_only_after_the_confirmation_and_the_policy_check():
    body = _body("main")
    order = ["require_change_confirmation(", "l2_policy_check", "mark_verified_parent(", "asyncio.run(main_async"]
    idx = [body.index(x) for x in order]
    assert idx == sorted(idx), dict(zip(order, idx))


def test_the_a2a_aws_run_is_refused_while_the_service_subprocess_cannot_get_a_session_and_before_any_prompt():
    """정경님 리뷰: 하위 서비스 프로세스는 stdin이 없어 MFA 코드를 입력받을 수 없다(세션을 못 만든다). 사용자의 MFA 코드를 헛되이 쓰지 않도록 **어떤 질문보다 먼저** 중단한다."""
    assert re.search(r"\nSUBPROCESS_SESSIONS_SUPPORTED = False\b", SRC)
    body = _body("main")
    assert "SUBPROCESS_SESSIONS_SUPPORTED" in body
    assert body.index("SUBPROCESS_SESSIONS_SUPPORTED") < body.index("require_change_confirmation(") < body.index("session_from_env(")
