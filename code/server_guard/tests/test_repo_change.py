"""저장소 머리 변화 확인(repo_change): 규칙 판정, 저장, 비교 호출(고정 주소), 보수적으로 코드로 세는 경우."""
from __future__ import annotations

import io
import urllib.error
import urllib.request
from email.message import Message

import pytest

from server_guard import repo_change as rc
from server_guard import web_github as wg

OLD, NEW = "ab" * 20, "cd" * 20


class _Res(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeOpener:
    def __init__(self, body: bytes = b"{}", error: urllib.error.HTTPError | None = None):
        self.body, self.error, self.urls = body, error, []

    def open(self, req: urllib.request.Request, timeout=None):
        self.urls.append(req.full_url)
        if self.error:
            raise self.error
        return _Res(self.body)


class FakeSource:
    def __init__(self, head=NEW, files=(), truncated=False, error: wg.RepoError | None = None):
        self.head, self.files, self.truncated, self.error, self.compared = head, list(files), truncated, error, []

    def head_commit(self, full_name, branch, *, token):
        return self.head

    def changed_files(self, full_name, base, head, *, token):
        self.compared.append((base, head))
        if self.error:
            raise self.error
        return list(self.files), self.truncated


def _store(tmp_path, seen: str | None = OLD) -> rc.RepoHeadStore:
    store = rc.RepoHeadStore(tmp_path / "heads.db")
    if seen:
        store.save("jh/shop", "main", seen)
    return store


@pytest.mark.parametrize("path", ["README.md", "docs/design.md", "docs/a/b.rst", "CHANGELOG", "LICENSE", "guide.adoc", "x/NOTICE"])
def test_only_clearly_documentation_paths_count_as_docs(path):
    assert rc.is_doc_path(path)


@pytest.mark.parametrize("path", ["requirements.txt", "src/app.py", "package.json", "Dockerfile", ".github/workflows/ci.md",
                                  ".claude/notes.md", "docs/diagram.png", "docs/run.sh", "../x.md", "", "src/readme.py"])
def test_anything_else_counts_as_code_even_when_it_looks_harmless(path):
    assert not rc.is_doc_path(path)


def test_docs_only_needs_every_changed_file_to_be_documentation_and_at_least_one_file():
    assert rc.classify_paths(["README.md", "docs/a.md"]) == rc.DOCS_ONLY
    assert rc.classify_paths(["README.md", "src/a.py"]) == rc.CODE_CHANGED
    assert rc.classify_paths([]) == rc.CODE_CHANGED


def test_the_first_time_a_repository_is_seen_there_is_nothing_to_compare(tmp_path):
    src = FakeSource()
    result = rc.check_head_change(src, _store(tmp_path, seen=None), "jh/shop", "main", token=None)
    assert (result.kind, result.previous, result.current) == (rc.FIRST_SEEN, None, NEW)
    assert src.compared == []


def test_the_same_head_is_unchanged_without_asking_github_to_compare(tmp_path):
    src = FakeSource(head=OLD)
    assert rc.check_head_change(src, _store(tmp_path), "jh/shop", "main", token=None).kind == rc.UNCHANGED
    assert src.compared == []


def test_a_documentation_only_change_is_reported_as_docs_only(tmp_path):
    src = FakeSource(files=["README.md", "docs/a.md"])
    result = rc.check_head_change(src, _store(tmp_path), "jh/shop", "main", token=None)
    assert (result.kind, result.previous, result.current, result.paths) == (rc.DOCS_ONLY, OLD, NEW, ("README.md", "docs/a.md"))
    assert src.compared == [(OLD, NEW)]


def test_one_code_file_among_documents_makes_it_a_code_change(tmp_path):
    result = rc.check_head_change(FakeSource(files=["README.md", "src/app.py"]), _store(tmp_path), "jh/shop", "main", token=None)
    assert result.kind == rc.CODE_CHANGED


def test_a_truncated_file_list_or_an_empty_one_is_counted_as_code(tmp_path):
    for src in (FakeSource(files=["README.md"], truncated=True), FakeSource(files=[])):
        assert rc.check_head_change(src, _store(tmp_path), "jh/shop", "main", token=None).kind == rc.CODE_CHANGED


@pytest.mark.parametrize("status", [404, 422])
def test_a_base_commit_that_can_no_longer_be_compared_is_counted_as_code(tmp_path, status):
    src = FakeSource(error=wg.RepoError(status, "x"))
    result = rc.check_head_change(src, _store(tmp_path), "jh/shop", "main", token=None)
    assert result.kind == rc.CODE_CHANGED and "비교할 수 없다" in result.reason


def test_other_github_failures_are_not_swallowed(tmp_path):
    with pytest.raises(wg.RepoError):
        rc.check_head_change(FakeSource(error=wg.RepoError(502, "x")), _store(tmp_path), "jh/shop", "main", token=None)


def test_checking_never_saves_and_saving_replaces_the_seen_head(tmp_path):
    store = _store(tmp_path)
    rc.check_head_change(FakeSource(files=["src/a.py"]), store, "jh/shop", "main", token=None)
    assert store.get("jh/shop", "main") == OLD                 # 분석이 실패해도 다음에 변화를 놓치지 않는다
    store.save("jh/shop", "main", NEW)
    assert store.get("jh/shop", "main") == NEW
    assert store.get("jh/shop", "dev") is None and store.get("jh/other", "main") is None


def test_a_bad_repository_name_is_refused_before_any_call(tmp_path):
    src = FakeSource()
    with pytest.raises(wg.RepoError):
        rc.check_head_change(src, _store(tmp_path), "../etc", "main", token=None)
    assert src.compared == []


def test_a_store_that_cannot_open_raises_a_store_error(tmp_path):
    with pytest.raises(rc.RepoHeadStoreError):
        rc.RepoHeadStore(tmp_path / "no-such-dir" / "heads.db")


def test_the_compare_call_goes_only_to_the_fixed_github_address_and_reads_renames():
    body = b'{"files":[{"filename":"docs/b.md","previous_filename":"docs/a.md"},{"filename":"src/x.py"}]}'
    op = FakeOpener(body)
    paths, truncated = wg.UrllibRepoSource(json_opener=op).changed_files("jh/shop", OLD, NEW, token=None)
    assert paths == ["docs/b.md", "docs/a.md", "src/x.py"] and truncated is False
    assert op.urls == [f"https://api.github.com/repos/jh/shop/compare/{OLD}...{NEW}?per_page=100"]


def test_a_full_page_of_files_is_reported_as_possibly_truncated():
    body = ("{\"files\":[" + ",".join('{"filename":"f%d.md"}' % i for i in range(wg.COMPARE_FILES_PER_PAGE)) + "]}").encode()
    assert wg.UrllibRepoSource(json_opener=FakeOpener(body)).changed_files("jh/shop", OLD, NEW, token=None)[1] is True


@pytest.mark.parametrize("args", [("jh/shop", "main", NEW), ("jh/shop", OLD, "main"), ("../x", OLD, NEW), ("jh/shop", OLD, NEW[:-1])])
def test_the_compare_call_refuses_names_and_refs_that_are_not_full_commits(args):
    op = FakeOpener()
    with pytest.raises(wg.RepoError):
        wg.UrllibRepoSource(json_opener=op).changed_files(*args, token=None)
    assert op.urls == []


@pytest.mark.parametrize("body", [b"[]", b'{"files":"x"}', b'{"files":[{"x":1}]}', b"<html>"])
def test_an_unexpected_compare_response_is_a_bad_gateway_error(body):
    with pytest.raises(wg.RepoError) as exc:
        wg.UrllibRepoSource(json_opener=FakeOpener(body)).changed_files("jh/shop", OLD, NEW, token=None)
    assert exc.value.status == 502


def test_a_missing_base_commit_on_github_surfaces_as_a_404_that_the_check_turns_into_code_changed():
    err = urllib.error.HTTPError("https://api.github.com/x", 404, "x", Message(), None)
    with pytest.raises(wg.RepoError) as exc:
        wg.UrllibRepoSource(json_opener=FakeOpener(error=err)).changed_files("jh/shop", OLD, NEW, token=None)
    assert exc.value.status == 404
