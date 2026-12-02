"""A2A 작업 저장소가 작업 ID를 파일 경로로 쓰는 곳의 경로 순회 방어(D-070 보안-4 ④) — `a2a-sdk` 없이 돈다.

`a2a_service.FileTaskStore`는 작업 ID를 `디렉터리 / f"{id}.json"`으로 붙여 읽고 쓰고 지웠다. 클라이언트가 작업 ID를 정할 수 있는 읽기(`get`)에서
`../../x` 같은 ID가 오면 저장 디렉터리 밖의 `.json` 파일을 읽는다. 그래서 ID 규칙과 경로 검사를 SDK 없이 불러지는 `a2a_common.safe_task_file`로 빼고,
저장소가 그 함수를 거치는지는 소스를 AST로 읽어 확인한다(SDK가 없는 환경에서도 이 시험이 도는 이유).
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from server_guard.a2a_common import safe_task_file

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
