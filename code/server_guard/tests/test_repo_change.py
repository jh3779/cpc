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
    def __init__(self, head=NEW, files=(), truncated=False, error: wg.RepoError | None = None, status="ahead"):
        self.head, self.files, self.truncated, self.error, self.status, self.compared = head, list(files), truncated, error, status, []

    def head_commit(self, full_name, branch, *, token):
        return self.head

    def changed_files(self, full_name, base, head, *, token):
        self.compared.append((base, head))
        if self.error:
            raise self.error
        return wg.Comparison(list(self.files), self.truncated, self.status)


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
    body = b'{"status":"ahead","files":[{"filename":"docs/b.md","previous_filename":"docs/a.md"},{"filename":"src/x.py"}]}'
    op = FakeOpener(body)
    result = wg.UrllibRepoSource(json_opener=op).changed_files("jh/shop", OLD, NEW, token=None)
    assert result.paths == ["docs/b.md", "docs/a.md", "src/x.py"] and result.truncated is False and result.status == "ahead"
    assert op.urls == [f"https://api.github.com/repos/jh/shop/compare/{OLD}...{NEW}?per_page=100"]


def test_a_full_page_of_files_is_reported_as_possibly_truncated():
    body = ("{\"status\":\"ahead\",\"files\":[" + ",".join('{"filename":"f%d.md"}' % i for i in range(wg.COMPARE_FILES_SAFE_LIMIT)) + "]}").encode()
    assert wg.UrllibRepoSource(json_opener=FakeOpener(body)).changed_files("jh/shop", OLD, NEW, token=None).truncated is True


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


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.github.com/x", code, "x", Message(), None)


def test_a_real_http_422_keeps_its_status_through_the_compare_call():
    with pytest.raises(wg.RepoError) as exc:
        wg.UrllibRepoSource(json_opener=FakeOpener(error=_http_error(422))).changed_files("jh/shop", OLD, NEW, token=None)
    assert exc.value.status == 422


def test_oversized_compare_body_has_a_distinct_status_but_other_json_stays_502():
    body = b"x" * (wg.MAX_JSON_BYTES + 1)
    source = wg.UrllibRepoSource(json_opener=FakeOpener(body))
    with pytest.raises(wg.RepoError) as compare_error:
        source.changed_files("jh/shop", OLD, NEW, token=None)
    assert compare_error.value.status == 413
    with pytest.raises(wg.RepoError) as regular_error:
        source.head_commit("jh/shop", "main", token=None)
    assert regular_error.value.status == 502


def test_an_oversized_compare_response_through_the_real_source_counts_as_code_changed(tmp_path):
    """Oversized compare responses traverse the real source and conservatively count as code changes."""
    class Real(wg.UrllibRepoSource):
        def head_commit(self, full_name, branch, *, token):
            return NEW

    source = Real(json_opener=FakeOpener(b"x" * (wg.MAX_JSON_BYTES + 1)))
    result = rc.check_head_change(source, _store(tmp_path), "jh/shop", "main", token=None)
    assert result.kind == rc.CODE_CHANGED
    assert "응답이 크기 상한" in result.reason


def test_other_http_failures_still_become_a_bad_gateway_error_in_the_compare_call():
    with pytest.raises(wg.RepoError) as exc:
        wg.UrllibRepoSource(json_opener=FakeOpener(error=_http_error(500))).changed_files("jh/shop", OLD, NEW, token=None)
    assert exc.value.status == 502


@pytest.mark.parametrize("code", [404, 422])
def test_an_http_error_from_github_ends_as_code_changed_through_the_real_source(tmp_path, code):
    """가짜가 이미 바뀐 오류를 던지는 것이 아니라, 실제 소스의 HTTP 오류 변환을 지나 `code_changed`로 끝난다(#431 자동 리뷰 지적 1)."""
    class Real(wg.UrllibRepoSource):
        def head_commit(self, full_name, branch, *, token):
            return NEW

    src = Real(json_opener=FakeOpener(error=_http_error(code)))
    result = rc.check_head_change(src, _store(tmp_path), "jh/shop", "main", token=None)
    assert result.kind == rc.CODE_CHANGED and "비교할 수 없다" in result.reason


@pytest.mark.parametrize("status", ["diverged", "behind", "identical", ""])
def test_only_an_ahead_comparison_is_judged_by_paths_and_anything_else_counts_as_code(tmp_path, status):
    """이전 갈래에 코드 변경이 있었는데 새 갈래는 문서만 바꾼 경우(강제 푸시)를 `docs_only`로 보지 않는다(#431 자동 리뷰 지적 2)."""
    src = FakeSource(files=["README.md"], status=status)
    result = rc.check_head_change(src, _store(tmp_path), "jh/shop", "main", token=None)
    assert result.kind == rc.CODE_CHANGED and "조상" in result.reason


def test_the_compare_status_is_read_from_the_response_and_a_missing_one_is_unknown():
    body = b'{"status":"diverged","files":[{"filename":"README.md"}]}'
    assert wg.UrllibRepoSource(json_opener=FakeOpener(body)).changed_files("jh/shop", OLD, NEW, token=None).status == "diverged"
    body = b'{"files":[{"filename":"README.md"}]}'
    assert wg.UrllibRepoSource(json_opener=FakeOpener(body)).changed_files("jh/shop", OLD, NEW, token=None).status == ""


def test_a_diverged_history_through_the_real_source_is_not_docs_only(tmp_path):
    class Real(wg.UrllibRepoSource):
        def head_commit(self, full_name, branch, *, token):
            return NEW

    body = b'{"status":"diverged","files":[{"filename":"README.md"}]}'
    result = rc.check_head_change(Real(json_opener=FakeOpener(body)), _store(tmp_path), "jh/shop", "main", token=None)
    assert result.kind == rc.CODE_CHANGED
