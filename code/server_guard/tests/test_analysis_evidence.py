"""#417 분석 결과의 근거 번호. 모듈마다 따로 계산해도 번호가 같고, 잘못된 근거는 번호를 받지 못한다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard import analysis_evidence
from server_guard.analysis_evidence import EvidenceConflict, evidence_id, merge_evidence, with_id
from server_guard.analysis_result import check_candidates

CANDIDATES = Path(__file__).parent / "data" / "analysis_result" / "candidates_found.json"


def _row(**changes) -> dict:
    return {"source_id": "src-01", "path": "backend/Dockerfile", "line_start": 6, "line_end": 6,
            "type": "run_command", "key": "CMD", **changes}


# 세 사람이 각자 계산해 주고받은 번호다. 하나라도 달라지면 이미 저장한 결과의 참조가 끊긴다.
@pytest.mark.parametrize("expected, row", [
    ("ev-ef3e322df5c5", _row()),
    ("ev-c141ca7f28d0", _row(path="backend/app/main.py", line_start=3, line_end=3, type="server_object", key="app")),
    ("ev-934f68e6b5ca", _row(path="backend/app/db.py", line_start=8, line_end=8, type="connection_code", key="DATABASE_URL")),
    ("ev-94d54e41e5f1", _row(path="backend/requirements.txt", line_start=4, line_end=4, type="dependency", key=None)),
    ("ev-3048d48c1aba", _row(source_id="src-02", path="package-lock.json", line_start=1, line_end=1, type="lock_file", key=None)),
    ("ev-59c7a669ef5d", {"type": "user_answer", "key": "q-01"}),
])
def test_the_number_matches_the_ones_each_module_computed(expected, row):
    assert evidence_id(row) == expected


def test_a_missing_key_and_a_null_key_get_the_same_number():
    row = _row(key=None)
    without = {name: value for name, value in row.items() if name != "key"}
    assert evidence_id(row) == evidence_id(without)


@pytest.mark.parametrize("changes", [
    {"source_id": "src-02"}, {"path": "web/Dockerfile"}, {"line_start": 5}, {"line_end": 7},
    {"type": "install_command"}, {"key": "ENTRYPOINT"}])
def test_every_part_changes_the_number(changes):
    assert evidence_id(_row(**changes)) != evidence_id(_row())


@pytest.mark.parametrize("path", [
    "/srv/app.py", "./app.py", "../app.py", "a/../app.py", "a/./app.py", "a//app.py", "app/", "", ".", "a\\app.py", "C:/app.py", "~app.py", "~/app.py", "1:app.py",
    "a\napp.py", "a\tapp.py", "a\x85app.py", "a\u2028app.py"])
def test_a_path_that_is_not_plainly_relative_to_the_repository_gets_no_number(path):
    """같은 파일을 두 가지로 적으면 번호가 갈라지고, 줄바꿈이 든 이름은 다른 근거와 같은 번호가 될 수 있다."""
    with pytest.raises(ValueError, match="path"):
        evidence_id(_row(path=path))


@pytest.mark.parametrize("path", ["app.py", "a~b.py", "src/~app.py", "ab:c.py", "src/C:app.py", ".github/ci.yml", "한글 이름.py"])
def test_the_result_check_accepts_every_path_that_got_a_number(path):
    """번호를 받은 근거 하나가 최종 결과 검사에서 걸리면 분석 결과 전체가 나오지 않는다."""
    result = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    result["evidence"].append(with_id(_row(path=path)))
    assert check_candidates(result) == []


@pytest.mark.parametrize("changes, name", [
    ({"line_start": 0}, "line_start"), ({"line_start": None}, "line_start"), ({"line_start": "6"}, "line_start"),
    ({"line_start": True, "line_end": True}, "line_start"), ({"line_end": 5}, "line_end"), ({"line_end": None}, "line_end"),
    ({"source_id": None}, "source_id"), ({"source_id": "src\n01"}, "source_id"), ({"path": None}, "path"),
    ({"type": None}, "type"), ({"type": ""}, "type"), ({"type": "Run Command"}, "type"), ({"key": "A\nB"}, "key"), ({"key": ""}, "key"),
    ({"key": 3}, "key")])
def test_an_incomplete_or_ambiguous_row_gets_no_number(changes, name):
    with pytest.raises(ValueError, match=f"^{name}"):   # 오류 문구가 다른 칸 이름도 말하므로 첫 낱말로 가린다
        evidence_id(_row(**changes))


@pytest.mark.parametrize("row", [
    {"type": "user_answer", "key": None}, {"type": "user_answer", "key": "svc-01:needs.db", "path": "app.py"},
    {"type": "user_answer", "key": "svc-01:needs.db", "line_start": 1}])
def test_an_answer_needs_its_question_and_points_to_no_file(row):
    with pytest.raises(ValueError):
        evidence_id(row)


def test_a_column_outside_the_agreed_ones_is_refused_without_repeating_its_content():
    """근거에는 위치와 이름만 담는다. 코드 줄이나 비밀값을 담은 칸이 섞여 들어오지 못하게 한다."""
    with pytest.raises(ValueError) as error:
        evidence_id(_row(value="marker-from-the-code-line"))
    assert "marker-from-the-code-line" not in str(error.value)


def test_with_id_fills_every_column_and_leaves_the_input_alone():
    row = {name: value for name, value in _row().items() if name != "key"}
    before = dict(row)
    assert list(with_id(row)) == ["evidence_id", "source_id", "path", "line_start", "line_end", "type", "key"]
    assert with_id(row)["key"] is None and row == before


def test_user_answer_has_only_its_number_type_and_key():
    """저장소의 자리가 없는 근거다. 빈 칸을 null로 준 것도 같은 모양이 되어 모듈끼리 어긋나지 않는다."""
    short = {"type": "user_answer", "key": "svc-01:needs.db"}
    filled = {"source_id": None, "path": None, "line_start": None, "line_end": None, **short}
    answer = with_id(short)
    assert answer == with_id(filled) and list(answer) == ["evidence_id", "type", "key"]
    assert merge_evidence([answer], [{"evidence_id": answer["evidence_id"], **filled}]) == [answer]


def test_merging_keeps_one_row_per_number_in_the_order_they_came():
    command, server = with_id(_row()), with_id(_row(path="backend/app/main.py", line_start=3, line_end=3, type="server_object", key="app"))
    assert merge_evidence([command], [server, command], []) == [command, server]


def test_merging_stops_when_a_number_does_not_belong_to_its_row():
    with pytest.raises(EvidenceConflict):
        merge_evidence([with_id(_row())], [{**with_id(_row()), "line_start": 5}])
    with pytest.raises(EvidenceConflict):
        merge_evidence([_row()])


def test_merging_stops_when_two_different_rows_share_a_number(monkeypatch):
    monkeypatch.setattr(analysis_evidence, "_digest", lambda text: "0" * 12)
    with pytest.raises(EvidenceConflict):
        merge_evidence([with_id(_row())], [with_id(_row(key="ENTRYPOINT"))])
