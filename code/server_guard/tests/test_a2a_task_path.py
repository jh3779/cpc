"""A2A 작업 저장소가 작업 ID를 파일 경로로 쓰는 곳의 경로 순회 방어(D-070 보안-4 ④) — `a2a-sdk` 없이 돈다.

`a2a_service.FileTaskStore`는 작업 ID를 `디렉터리 / f"{id}.json"`으로 붙여 읽고 쓰고 지웠다. 클라이언트가 작업 ID를 정할 수 있는 읽기(`get`)에서
`../../x` 같은 ID가 오면 저장 디렉터리 밖의 `.json` 파일을 읽는다. 그래서 ID 규칙과 경로 검사를 SDK 없이 불러지는 `a2a_common.safe_task_file`로 빼고,
저장소가 그 함수를 거치는지는 소스를 AST로 읽어 확인한다(SDK가 없는 환경에서도 이 시험이 도는 이유).

자동 리뷰(#192)가 같은 검사를 거치지 않는 두 곳을 더 짚었다(둘 다 재현됨): ① `save`가 검사한 `<id>.json`의 확장자만 `.tmp`로 바꿔 써서, 미리 만들어 둔
`<id>.tmp` 링크를 따라 밖의 파일을 덮어썼다 ② `list`가 `glob("*.json")`을 검사 없이 읽어 링크된 밖의 JSON을 읽었다. 그래서 쓰기(`write_task_file`)와 목록(`list_task_files`)도
SDK 없는 헬퍼로 빼서 같은 검사를 받게 했다.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from server_guard.a2a_common import list_task_files, safe_task_file, write_task_file

SERVICE = Path(__file__).resolve().parents[1] / "src" / "server_guard" / "a2a_service.py"

GOOD = [
    "restore-snap-0123abcd4567ef89",                    # task_id_for(snapshot_id)가 만드는 모양
    "3f2b8c1e-9d4a-4c1b-8f7e-0a1b2c3d4e5f",             # UUID
    "t1",
    "a.b_c-d",
]
BAD = [
    "", ".", "..", "../x", "a/../b", "..//x", "a/b", "/etc/passwd", "..\\x", "a\\b", "a/", "x\0y",
    ".hidden", "a..b", "x" * 129, "a b", "a\nb", "한글", "C:evil",
]


@pytest.mark.parametrize("task_id", GOOD)
def test_a_normal_task_id_maps_to_one_json_file_directly_inside_the_store(tmp_path, task_id):
    p = safe_task_file(tmp_path, task_id)
    assert p.parent == tmp_path.resolve() and p.name == f"{task_id}.json"


@pytest.mark.parametrize("task_id", BAD)
def test_an_id_that_could_leave_the_store_or_hide_a_file_is_refused(tmp_path, task_id):
    with pytest.raises(ValueError):
        safe_task_file(tmp_path, task_id)


def test_a_symlink_that_points_outside_the_store_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text("{}", encoding="utf-8")
    store = tmp_path / "store"
    store.mkdir()
    try:
        (store / "evil.json").symlink_to(outside / "secret.json")
    except OSError:                                              # 심볼릭 링크를 못 만드는 환경(권한 없는 Windows 등)
        pytest.skip("symlink 생성 불가")
    with pytest.raises(ValueError):
        safe_task_file(store, "evil")


def test_a_missing_file_is_still_a_valid_path_so_new_tasks_can_be_saved(tmp_path):
    assert not safe_task_file(tmp_path, "brand-new").exists()


def _store_methods():
    tree = ast.parse(SERVICE.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FileTaskStore")
    return {f.name: f for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _calls(node: ast.AST) -> set[str]:
    return {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}


def test_the_file_store_builds_every_path_through_the_checked_helper():
    methods = _store_methods()
    assert "safe_task_file" in _calls(methods["_path"])
    src = SERVICE.read_text(encoding="utf-8")
    assert 'f"{task_id}.json"' not in src, "작업 ID를 검사 없이 경로에 붙이는 곳이 남아 있다"


@pytest.mark.parametrize("name", ["get", "delete"])
def test_an_invalid_id_on_read_or_delete_is_treated_as_not_found_not_as_a_crash(name):
    handlers = [h for n in ast.walk(_store_methods()[name]) if isinstance(n, ast.ExceptHandler) for h in [n]]
    assert any(isinstance(h.type, ast.Name) and h.type.id == "ValueError" for h in handlers), name


# ---- 자동 리뷰 #192 후속: 임시 파일 쓰기와 목록 조회도 같은 검사를 받는다 ----
def test_writing_a_task_creates_the_json_file_and_leaves_no_temporary_file(tmp_path):
    path = write_task_file(tmp_path, "restore-snap-1", '{"id": "restore-snap-1"}')
    assert path == tmp_path.resolve() / "restore-snap-1.json"
    assert path.read_text(encoding="utf-8") == '{"id": "restore-snap-1"}'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["restore-snap-1.json"]


def test_writing_again_replaces_the_content_atomically(tmp_path):
    write_task_file(tmp_path, "t1", "old")
    write_task_file(tmp_path, "t1", "new")
    assert (tmp_path / "t1.json").read_text(encoding="utf-8") == "new"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["t1.json"]


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".hidden"])
def test_writing_refuses_an_invalid_id_and_creates_nothing(tmp_path, bad):
    with pytest.raises(ValueError):
        write_task_file(tmp_path, bad, "x")
    assert list(tmp_path.iterdir()) == []


def test_a_pre_made_tmp_link_cannot_make_a_save_overwrite_a_file_outside_the_store(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("ORIGINAL", encoding="utf-8")
    store = tmp_path / "store"
    store.mkdir()
    try:                                                          # 옛 코드가 쓰던 임시 이름들을 미리 링크로 만들어 둔다
        for name in ("restore-snap-1.tmp", "restore-snap-1.json.tmp", ".tmp", "restore-snap-1.part"):
            (store / name).symlink_to(victim)
    except OSError:
        pytest.skip("symlink 생성 불가")
    write_task_file(store, "restore-snap-1", "NEW")
    assert victim.read_text(encoding="utf-8") == "ORIGINAL"
    assert (store / "restore-snap-1.json").read_text(encoding="utf-8") == "NEW"


def test_the_listing_skips_links_that_point_outside_and_names_outside_the_id_rule(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "foreign.json").write_text('{"id": "leak"}', encoding="utf-8")
    store = tmp_path / "store"
    store.mkdir()
    write_task_file(store, "good-1", "{}")
    (store / ".hidden.json").write_text("{}", encoding="utf-8")        # ID 규칙 밖의 이름
    (store / "a b.json").write_text("{}", encoding="utf-8")
    try:
        (store / "foreign.json").symlink_to(outside / "foreign.json")
    except OSError:
        pytest.skip("symlink 생성 불가")
    assert [p.name for p in list_task_files(store)] == ["good-1.json"]


def test_the_listing_of_an_empty_or_missing_directory_is_empty(tmp_path):
    assert list_task_files(tmp_path) == []
    assert list_task_files(tmp_path / "없는-폴더") == []


def test_the_file_store_saves_and_lists_only_through_the_checked_helpers():
    methods = _store_methods()
    assert "write_task_file" in _calls(methods["save"])
    assert "list_task_files" in _calls(methods["list"])
    src = SERVICE.read_text(encoding="utf-8")
    assert 'with_suffix(".tmp")' not in src, "검사하지 않은 임시 이름으로 쓰는 곳이 남아 있다"
    assert 'glob("*.json")' not in src, "목록을 검사 없이 glob으로 읽는 곳이 남아 있다"
