"""B-05의 결과가 팀의 형식에 맞고, 주소와 근거가 서로 이어지는지(#417 B-05 작업 7)."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from server_guard.analysis_evidence import merge_evidence
from server_guard.analysis_result import check_analysis
from server_guard.api_result import to_result
from server_guard.api_scan import scan_api_evidence

DATA = Path(__file__).parent / "data"


def _result(root: Path, service_path: str = "frontend") -> dict:
    result = to_result(scan_api_evidence(root / service_path), analysis_id="analysis-01", source_id="src-01", service_id="svc-02", service_path=service_path)
    assert _fits(result) == []
    return result


def _fits(result: dict) -> list[str]:
    """팀의 검사를 그대로 쓴다: 예시 결과에 이 모듈의 근거와 오류를 넣어 본다."""
    whole = json.loads((DATA / "analysis_result" / "analysis.json").read_text(encoding="utf-8"))
    known = {row["evidence_id"] for row in whole["evidence"]}
    whole["evidence"] += [row for row in result["evidence"] if row["evidence_id"] not in known]
    whole["services"][1]["errors"] += result["errors"]
    whole["relations"] = [{"evidence_refs": refs} for refs in _refs(result)]
    return check_analysis(whole)


def _refs(result: dict) -> list[list[str]]:
    items = [*result["calls"], *result["dev_proxies"]]
    return [item["evidence_refs"] for item in [*items, *(origin for item in items for origin in item["origins"])]]


def _rows(result: dict, refs: list[str]) -> list[tuple]:
    known = {row["evidence_id"]: row for row in result["evidence"]}
    return [(known[ref]["path"], known[ref]["line_start"], known[ref]["line_end"], known[ref]["type"], known[ref]["key"]) for ref in refs]


def test_a_proxied_project_keeps_the_call_and_the_development_rule_apart():
    result = _result(DATA / "api_evidence" / "proxied")
    (call,), (proxy,) = result["calls"], result["dev_proxies"]
    assert call["address"] == {"kind": "relative", "value": "/api/users/${userId}/orders", "complete": False, "local": False}
    assert _rows(result, call["evidence_refs"]) == [("frontend/src/orders.ts", 2, 4, "api_call", "fetch")]
    assert (proxy["match"], proxy["target"]["value"], proxy["target"]["local"], proxy["used_in"], proxy["rewrite"]) == (
        "/api", "http://localhost:8000", True, "dev", ["^/api", ""])
    assert _rows(result, proxy["evidence_refs"]) == [("frontend/vite.config.ts", 5, 5, "dev_proxy", "/api")]
    assert (result["run_status"], result["coverage"]["complete"]) == ("success", True)


def test_a_shared_client_points_to_every_file_it_came_from():
    result = _result(DATA / "api_evidence" / "shared-client")
    (call,) = result["calls"]
    assert (call["client"], call["method"], call["certainty"], call["address"]["value"]) == ("axios", "get", "call", "${API_URL}/items")
    origins = {origin["name"]: origin for origin in call["origins"]}
    env = origins["API_URL"]
    assert (env["kind"], env["key"], env["fallback"]["value"], env["fallback"]["local"]) == ("env", "VITE_API_URL", "http://localhost:8000", True)
    assert _rows(result, env["evidence_refs"]) == [("frontend/src/config.ts", 1, 1, "environment_reference", "VITE_API_URL")]
    assert _rows(result, origins["api.baseURL"]["evidence_refs"]) == [("frontend/src/client.ts", 4, 4, "api_address", "api.baseURL")]


def test_an_external_call_and_a_call_in_a_comment_are_told_apart():
    result = _result(DATA / "api_evidence" / "external-only")
    assert [(call["certainty"], call["reason"], call["address"]["kind"], call["address"]["value"]) for call in result["calls"]] == [
        ("suspected", "hidden_text", "relative", "/api/old"), ("call", None, "absolute", "https://api.weather.example/v1/now")]


def test_evidence_holds_no_address_and_its_number_follows_the_content():
    result = _result(DATA / "api_evidence" / "external-only")
    assert merge_evidence(result["evidence"], result["evidence"]) == result["evidence"]      # 번호와 내용이 어긋나면 멈춘다
    assert "weather" not in json.dumps([{**row, "path": ""} for row in result["evidence"]])


def test_the_same_line_is_written_once(tmp_path):
    (tmp_path / "a.ts").write_text('const B = import.meta.env.VITE_U\nfetch(`${B}/a`); fetch(`${B}/b`)\n')
    result = _result(tmp_path, ".")
    assert [(row["path"], row["line_start"], row["type"]) for row in result["evidence"]] == [
        ("a.ts", 1, "environment_reference"), ("a.ts", 2, "api_call")]
    assert len(result["calls"]) == 2


def test_files_that_were_not_read_become_errors_of_the_service(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "big.ts").write_text("//" + "x" * 20_001)
    (tmp_path / "web" / "App.vue").write_text("")
    result = _result(tmp_path, "web")
    assert result["errors"] == [{"code": "too_large", "target_type": "service", "target_id": "svc-02", "module": "api_evidence", "path": "web/big.ts", "retryable": False}]
    assert result["run_status"] == "partial_failure" and not result["coverage"]["complete"]
    assert result["coverage"]["gaps"] == [{"code": "unsupported_file", "path": "web/App.vue"}]


def test_a_missing_folder_is_a_failure(tmp_path):
    result = to_result(scan_api_evidence(tmp_path / "missing"), analysis_id="a", source_id="src-01", service_id="svc-02", service_path="missing")
    assert (result["run_status"], result["calls"], result["coverage"]["complete"]) == ("failure", [], False)
    assert _fits(result) == []


def test_a_path_the_team_format_refuses_is_reported_instead_of_written(tmp_path):
    (tmp_path / "~a.ts").write_text('fetch("/a")')
    result = _result(tmp_path, ".")
    assert result["evidence"] == [] and result["errors"][0]["code"] == "unreadable" and not result["coverage"]["complete"]


def test_one_name_the_format_refuses_does_not_lose_the_rest():
    scan = scan_api_evidence(DATA / "api_evidence" / "proxied" / "frontend")
    (proxy,) = scan.proxies
    result = to_result(replace(scan, proxies=(replace(proxy, rule=replace(proxy.rule, match="/a\tb")),)), analysis_id="a", source_id="src-01", service_id="svc-02")
    assert len(result["calls"]) == 1 and result["run_status"] == "partial_failure" and not result["coverage"]["complete"]


@pytest.mark.parametrize("name", ["proxied", "shared-client", "external-only"])
def test_the_result_can_be_written_as_json(name):
    result = _result(DATA / "api_evidence" / name)
    assert json.loads(json.dumps(result)) == result
