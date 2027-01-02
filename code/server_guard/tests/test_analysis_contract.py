"""#417 분석 결과 형식의 예시. 예시가 정한 모양을 지키고, 이미 만든 칸은 지금 분석기의 결과와 같은지 본다."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from server_guard.analysis_evidence import merge_evidence
from server_guard.build_rules import detect_build
from server_guard.entry_port import analyze_entry_port
from server_guard.start_command import analyze_start_command

DATA = Path(__file__).parent / "data" / "analysis_contract"
DOC = Path(__file__).parents[3] / "docs" / "02_technical-design" / "분석-결과-입출력-형식-20270101.md"
RESULTS = ("execution_result", "partial_failure")
HEAD = ["schema_version", "analysis_id", "revision"]
FIELDS = {"entry", "port", "start_command", "start_script", "build_tool", "build_command", "output_path"}
COMMON_FILES = {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "package.json", "package-lock.json",
                "pnpm-lock.yaml", "yarn.lock", "pnpm-workspace.yaml", "settings.gradle", "settings.gradle.kts", "pom.xml"}
ANSWERS = {"role": {"web_app", "static_site", "function", "app", "unknown"}, "app_server": {"subfolder", "elsewhere", "none", "unknown"},
           "needs.db": {"none", "postgres", "mysql", "unknown"}}


def _load(name: str) -> dict:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def _table(heading: str) -> set[str]:
    """형식 문서의 한 절에서 표 첫 칸에 적은 이름."""
    section = DOC.read_text(encoding="utf-8").split(f"\n### {heading}", 1)[1].split("\n#", 1)[0]
    return set(re.findall(r"^\| `([a-z_]+)` \|", section, re.M))


def _refs(field: dict) -> list[str]:
    return field["evidence_refs"] + [ref for candidate in field["candidates"] for ref in candidate["evidence_refs"]]


@pytest.mark.parametrize("name", RESULTS)
def test_every_evidence_row_has_its_own_number_and_points_to_a_real_line(name):
    result = _load(name)
    assert merge_evidence(result["evidence"]) == result["evidence"]
    for row in result["evidence"]:
        lines = (DATA / "sources" / row["source_id"] / row["path"]).read_text(encoding="utf-8").splitlines()
        assert row["line_end"] <= len(lines), row
        assert row["type"] in _table("2-2."), row
    used = {ref for service in result["services"] for field in service["fields"].values() for ref in _refs(field)}
    assert used == {row["evidence_id"] for row in result["evidence"]}


def test_the_line_that_creates_a_server_stays_one_row_when_two_modules_cite_it():
    """종류나 자리 이름이 모듈마다 다르면 같은 선언이 결과에 두 번 남는다."""
    candidates = json.loads((DATA.parent / "analysis_result" / "candidates_found.json").read_text(encoding="utf-8"))
    rows = [[row for row in result["evidence"] if (row["source_id"], row["path"], row["line_start"]) == ("src-01", "backend/app/main.py", 3)]
            for result in (_load("execution_result"), candidates)]
    assert [len(found) for found in rows] == [1, 1]
    merged = merge_evidence(*rows)
    assert [(row["type"], row["key"]) for row in merged] == [("server_object", "app")]


@pytest.mark.parametrize("name", RESULTS)
def test_every_field_follows_the_status_rules(name):
    result = _load(name)
    assert list(result)[:3] == HEAD and result["revision"] == 1
    for service in result["services"]:
        fields = service["fields"]
        assert set(fields) == FIELDS
        for field in fields.values():
            assert list(field) == ["status", "value", "candidates", "evidence_refs", "reason"]
            assert (field["status"] == "confirmed") == (field["value"] is not None) == (field["reason"] is None)
            assert (field["status"] in ("candidate", "conflict")) == bool(field["candidates"])
        # 「스크립트가 아니다」는 시작 명령을 확정했을 때만 말할 수 있고, 명령을 찾았는데 풀지 못한 것은 「없다」가 아니다.
        assert fields["start_script"]["status"] != "not_applicable" or fields["start_command"]["status"] == "confirmed"
        for name_ in ("entry", "port"):
            assert fields[name_]["reason"] != "no_start_command" or fields["start_command"]["reason"] == "no_run_command"


@pytest.mark.parametrize("service", _load("execution_result")["services"], ids=lambda service: service["service_id"])
def test_the_built_fields_match_what_the_analyzers_return_now(service):
    """start_script와 output_path는 아직 구현 전이라 비교하지 않는다."""
    root = DATA / "sources" / service["source_id"] / service["service_path"]
    start = analyze_start_command(root)["field"]
    found = {"start_command": start, **analyze_entry_port(root, start)["fields"], **detect_build(root)["fields"]}
    for name, field in found.items():
        written = service["fields"][name]
        value, candidates = written["value"], [candidate["value"] for candidate in written["candidates"]]
        if name == "port":
            value, candidates = value and value["effective"], [candidate["default"] for candidate in candidates]
        # 시작 명령을 찾았지만 풀지 못한 경우를 지금 코드는 「없다」로 적는다. 새 형식은 둘을 나눈다.
        reason = "no_start_command" if written["reason"] == "start_command_unresolved" else written["reason"]
        assert (written["status"], value, candidates, reason) == (
            field["status"], field["value"], [candidate["value"] for candidate in field["candidates"]], field["reason"]), name


def test_a_partial_failure_keeps_what_was_found_and_says_what_failed():
    result = _load("partial_failure")
    assert result["run_status"] == "partial_failure"
    assert {source["source_id"]: source["run_status"] for source in result["sources"]} == {"src-01": "success", "src-02": "failure"}
    targets = {source["source_id"] for source in result["sources"]} | {service["service_id"] for service in result["services"]}
    for error in result["errors"]:
        assert list(error) == ["module", "target_type", "target_id", "path", "code", "retryable"]
        assert error["target_id"] in targets and error["code"] in _table("5-2.")
    service = next(service for service in result["services"] if service["service_id"] == "svc-02")
    assert service["run_status"] == "partial_failure" and service["fields"]["start_command"]["status"] == "confirmed"
    assert {service["fields"][name]["reason"] for name in ("entry", "port")} == {"too_large"}


def test_the_file_list_says_which_files_may_be_read():
    snapshot = _load("source_snapshot")
    assert list(snapshot)[:3] == HEAD
    seen = set()
    for source in snapshot["sources"]:
        files, root = source["files"], source["root_path"]
        assert source["file_count"] == len(files) and [file["path"] for file in files] == sorted(file["path"] for file in files)
        for file in files:
            seen.add(file["access"])
            outside = root != "." and not file["path"].startswith(root + "/")
            # 공통 파일의 예외는 폴더 범위에만 해당한다. 크기, 링크, 비밀 파일 제한은 그대로다.
            assert (file["access"] == "outside_root") == (outside and file["path"] not in COMMON_FILES), file
            assert (file["size_bytes"] is None) == (file["access"] in ("blocked_secret", "link")), file
            assert file["size_bytes"] is None or (file["size_bytes"] > 200_000) == (file["access"] == "too_large"), file
    common = {file["access"] for source in snapshot["sources"] if source["root_path"] != "." for file in source["files"] if file["path"] in COMMON_FILES}
    assert common == {"readable", "too_large", "link"}
    assert seen <= _table("3-1.") and seen >= {"readable", "blocked_secret", "too_large", "link", "outside_root"}


def test_the_result_reads_only_files_the_list_allows():
    readable = {(source["source_id"], file["path"]) for source in _load("source_snapshot")["sources"]
                for file in source["files"] if file["access"] == "readable"}
    assert {(row["source_id"], row["path"]) for row in _load("execution_result")["evidence"]} <= readable


def test_answers_name_their_question_and_keep_the_revision_they_came_in():
    exchange = _load("answer_exchange")
    request, stored = exchange["request"], exchange["stored"]
    assert request["analysis_id"] == exchange["analysis_id"] and stored["revision"] == request["base_revision"] + 1
    assert [{name: answer[name] for name in ("question_id", "value")} for answer in stored["answers"]] == request["answers"]
    for answer in stored["answers"]:
        target, field = answer["question_id"].split(":")
        assert re.fullmatch(r"svc-\d{2,}", target) and answer["value"] in ANSWERS[field]
        assert answer["source"] == "user" and 2 <= answer["revision"] <= stored["revision"]
    assert stored["answers"][-1]["revision"] == stored["revision"]
