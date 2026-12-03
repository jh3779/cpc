"""A2A 작업 저장소가 작업 ID를 파일 경로로 쓰는 곳의 경로 순회 방어(D-070 보안-4 ④) — `a2a-sdk` 없이 돈다.

`a2a_service.FileTaskStore`는 작업 ID를 `디렉터리 / f"{id}.json"`으로 붙여 읽고 쓰고 지웠다. 클라이언트가 작업 ID를 정할 수 있는 읽기(`get`)에서
`../../x` 같은 ID가 오면 저장 디렉터리 밖의 `.json` 파일을 읽는다. 그래서 ID 규칙과 경로 검사를 SDK 없이 불러지는 `a2a_common.safe_task_file`로 빼고,
저장소가 그 함수를 거치는지는 소스를 AST로 읽어 확인한다(SDK가 없는 환경에서도 이 시험이 도는 이유).

자동 리뷰(#192)가 같은 검사를 거치지 않는 두 곳을 더 짚었다(둘 다 재현됨): ① `save`가 검사한 `<id>.json`의 확장자만 `.tmp`로 바꿔 써서, 미리 만들어 둔
`<id>.tmp` 링크를 따라 밖의 파일을 덮어썼다 ② `list`가 `glob("*.json")`을 검사 없이 읽어 링크된 밖의 JSON을 읽었다. 그래서 쓰기(`write_task_file`)와 목록(당시 `list_task_files`, 지금 `read_task_files`)도
SDK 없는 헬퍼로 빼서 같은 검사를 받게 했다.
그다음 자동 리뷰(#192, 대상 7a4304c)가 ③ 검사한 **경로**만 돌려주고 호출부가 다시 여는 틈(TOCTOU)을 짚었다 — 검사 직후 링크로 바뀌면 밖의 JSON을 읽는다.
그래서 읽기는 내용을 돌려주는 `read_task_file`·`read_task_files`로 바꾸고, 링크를 따르지 않고 열어 fstat으로 같은 파일인지 대조한다(아래 시험들).
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from server_guard.a2a_common import read_task_file, read_task_files, safe_task_file, write_task_file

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
    assert [task_id for task_id, _ in read_task_files(store)] == ["good-1"]


def test_the_listing_of_an_empty_or_missing_directory_is_empty(tmp_path):
    assert read_task_files(tmp_path) == []
    assert read_task_files(tmp_path / "없는-폴더") == []


def test_the_file_store_saves_and_lists_only_through_the_checked_helpers():
    methods = _store_methods()
    assert "write_task_file" in _calls(methods["save"])
    assert "read_task_files" in _calls(methods["list"])
    src = SERVICE.read_text(encoding="utf-8")
    assert 'with_suffix(".tmp")' not in src, "검사하지 않은 임시 이름으로 쓰는 곳이 남아 있다"
    assert 'glob("*.json")' not in src, "목록을 검사 없이 glob으로 읽는 곳이 남아 있다"


# ---- 자동 리뷰 #192(대상 7a4304c) 후속: 검사와 읽기 사이에 링크로 바뀌어도 밖의 내용은 읽히지 않는다(TOCTOU) ----
# 불변 조건: 저장 디렉터리 밖의 내용은 목록(`read_task_files`)·단건(`read_task_file`) 어느 경로로도 읽히지 않는다 —
# 검사(`safe_task_file`·lstat 스냅샷)가 끝난 직후 그 파일이 밖의 JSON을 가리키는 링크로 바뀌어도 마찬가지다.
# 그래서 검사한 경로를 돌려주고 호출부가 다시 여는 대신, 링크를 따르지 않고(`O_NOFOLLOW`, 저장 디렉터리 기준 `dir_fd`) 직접 열어
# 열린 핸들의 fstat이 검사한 일반 파일(st_dev·st_ino)과 같을 때만 내용을 돌려준다. 교체는 검사 함수를 감싸 직후에 일으켜 결정적으로 재현한다.
import os  # noqa: E402

import server_guard.a2a_common as common  # noqa: E402

SECRET = '{"id": "LEAK-outside"}'


def _store_with_one_task(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "foreign.json").write_text(SECRET, encoding="utf-8")
    store = tmp_path / "store"
    store.mkdir()
    write_task_file(store, "t1", '{"id": "t1"}')
    try:
        os.symlink(outside / "foreign.json", tmp_path / "probe")
    except OSError:
        pytest.skip("symlink 생성 불가")
    return store, outside / "foreign.json"


def _swap_to_outside_link_right_after(monkeypatch, name, target):
    """`common.<name>`을 감싸, 원래 검사가 끝난 직후 `t1.json`을 밖을 가리키는 링크로 바꾼다(한 번만)."""
    orig = getattr(common, name)
    done = []

    def hooked(*a, **kw):
        out = orig(*a, **kw)
        if not done:
            p = target.parents[1] / "store" / "t1.json"
            os.unlink(p)
            os.symlink(target, p)
            done.append(1)
        return out

    monkeypatch.setattr(common, name, hooked)
    return done


@pytest.mark.parametrize("hook", ["safe_task_file", "_snapshot"])
def test_a_listed_file_swapped_for_an_outside_link_right_after_the_check_is_not_read(tmp_path, monkeypatch, hook):
    store, target = _store_with_one_task(tmp_path)
    done = _swap_to_outside_link_right_after(monkeypatch, hook, target)
    texts = [text for _, text in read_task_files(store)]
    assert done, "교체가 일어나지 않았다(시험이 틈을 재현하지 못함)"
    assert SECRET not in texts and texts == []


@pytest.mark.parametrize("hook", ["safe_task_file", "_snapshot"])
def test_get_of_a_file_swapped_for_an_outside_link_right_after_the_check_is_not_read(tmp_path, monkeypatch, hook):
    store, target = _store_with_one_task(tmp_path)
    done = _swap_to_outside_link_right_after(monkeypatch, hook, target)
    assert read_task_file(store, "t1") is None
    assert done, "교체가 일어나지 않았다(시험이 틈을 재현하지 못함)"


@pytest.mark.parametrize("reader", ["list", "get"])
def test_without_o_nofollow_the_fstat_comparison_alone_refuses_the_swapped_link(tmp_path, monkeypatch, reader):
    """`O_NOFOLLOW`가 없는 플랫폼: 열기는 링크를 따라가지만, 열린 핸들의 fstat이 lstat 스냅샷과 달라 읽지 않는다."""
    monkeypatch.setattr(common, "_NOFOLLOW", 0)
    store, target = _store_with_one_task(tmp_path)
    done = _swap_to_outside_link_right_after(monkeypatch, "_snapshot", target)
    got = [t for _, t in read_task_files(store)] if reader == "list" else read_task_file(store, "t1")
    assert done and got in ([], None)


@pytest.mark.parametrize("reader", ["list", "get"])
def test_o_nofollow_alone_refuses_the_swapped_link_even_if_the_fstat_comparison_were_skipped(tmp_path, monkeypatch, reader):
    monkeypatch.setattr(common, "_same_file", lambda before, after: True)
    store, target = _store_with_one_task(tmp_path)
    done = _swap_to_outside_link_right_after(monkeypatch, "_snapshot", target)
    got = [t for _, t in read_task_files(store)] if reader == "list" else read_task_file(store, "t1")
    assert done and got in ([], None)


@pytest.mark.parametrize("nofollow", [True, False])
def test_an_untouched_task_is_read_normally_on_both_paths(tmp_path, monkeypatch, nofollow):
    if not nofollow:
        monkeypatch.setattr(common, "_NOFOLLOW", 0)
    store, _ = _store_with_one_task(tmp_path)
    write_task_file(store, "t2", '{"id": "t2"}')
    assert read_task_files(store) == [("t1", '{"id": "t1"}'), ("t2", '{"id": "t2"}')]
    assert read_task_file(store, "t2") == '{"id": "t2"}'
    assert read_task_file(store, "missing") is None


def test_a_snapshot_without_a_usable_inode_number_fails_closed():
    """st_ino를 주지 못하는 파일 시스템에서는 같은 파일임을 보장할 수 없으므로 읽지 않는다."""
    import stat as st
    reg = os.stat_result((st.S_IFREG | 0o600, 0, 1, 1, 0, 0, 2, 0, 0, 0))
    assert common._same_file(reg, reg) is False


def test_a_fifo_or_directory_named_like_a_task_is_skipped_without_even_being_opened(tmp_path, monkeypatch):
    """일반 파일이 아닌 것(FIFO·장치·디렉터리)은 lstat 단계에서 거르고 아예 열지 않는다(열기만으로 멈추거나 부수효과가 날 수 있다)."""
    store = tmp_path / "store"
    store.mkdir()
    write_task_file(store, "ok", "{}")
    (store / "dir.json").mkdir()
    if hasattr(os, "mkfifo"):
        os.mkfifo(store / "pipe.json")
    opened = []
    real_open = os.open

    def spy(path, *a, **kw):
        opened.append(os.fspath(path))
        return real_open(path, *a, **kw)

    monkeypatch.setattr(os, "open", spy)
    assert read_task_files(store) == [("ok", "{}")]
    assert read_task_file(store, "pipe") is None and read_task_file(store, "dir") is None
    assert not [p for p in opened if os.path.basename(p) in ("pipe.json", "dir.json")], opened


def test_the_file_store_reads_only_through_the_no_follow_readers():
    methods = _store_methods()
    assert "read_task_file" in _calls(methods["get"])
    assert "read_task_files" in _calls(methods["list"])
    cls_src = ast.unparse(ast.parse(SERVICE.read_text(encoding="utf-8")))
    store_src = cls_src.split("class FileTaskStore", 1)[1].split("\nclass ", 1)[0]
    for banned in ("read_text", "open(", "list_task_files", ".exists()"):
        assert banned not in store_src, f"저장소가 검사 뒤 경로를 다시 여는 곳이 남아 있다: {banned}"
