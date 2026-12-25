"""JUnit 보고서에서 SDK 경로의 필수 시험이 실제로 성공했는지 확인한다."""
import sys
from xml.etree import ElementTree

REQUIRED = {
    ("test_a2a_approval_wiring", "test_the_parent_marks_itself_only_after_the_confirmation_and_the_policy_check"),
    ("test_a2a_real", "test_separated_roundtrip_allows_only_after_real_completion"),
    ("test_mcp_stdio", "test_agent_server_over_stdio_has_no_approval_tools_and_denies_unapproved_delete"),
    ("test_mcp_langgraph", "test_mcp_gate_rejects_mismatched_expired_reused_and_stop_approval_for_delete"),
    ("test_mcp_langgraph", "test_mcp_injection_on_an_idle_instance_still_only_yields_a_human_gated_stop"),
    ("test_mcp_langgraph", "test_graph_resumes_after_simulated_process_restart_at_every_interrupt_position"),
}


def missing(root):
    passed = set()
    failed = set()
    for case in root.iter("testcase"):
        key = (case.get("classname", "").split(".")[-1], case.get("name"))
        if any(child.tag in {"skipped", "failure", "error"} for child in case):
            failed.add(key)
        else:
            passed.add(key)
    return REQUIRED - (passed - failed)


if __name__ == "__main__":
    absent = missing(ElementTree.parse(sys.argv[1]))
    if absent:
        sys.exit("필수 시험 미통과 " + ", ".join(".".join(k) for k in sorted(absent)))
    print(f"필수 SDK 시험 {len(REQUIRED)}건 통과")
