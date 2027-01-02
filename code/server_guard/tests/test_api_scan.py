"""폴더 전체를 돌며 호출과 중계를 모으고, 보지 못한 것을 숨기지 않는지(#417 B-05 작업 6-1)."""
from __future__ import annotations

from pathlib import Path

import pytest

from server_guard import api_scan
from server_guard.api_scan import ApiScan, scan_api_evidence


def _project(root: Path, **files: str) -> Path:
    for name, text in files.items():
        _write(root, name, text)
    return root


def _write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _paths(found: ApiScan) -> list[str]:
    return [item.path for item in found.calls]


def test_calls_and_proxies_are_collected_with_their_files(tmp_path):
    _project(tmp_path, **{
        "src/b.ts": '\nfetch("/b")', "src/api/a.tsx": 'fetch("/a")', "main.js": 'axios.get("/main")',
        "vite.config.ts": "export default { server: { proxy: { '/api': 'http://localhost:8000' } } }"})
    found = scan_api_evidence(tmp_path)
    assert [(item.path, item.call.line, item.call.address.value) for item in found.calls] == [
        ("main.js", 1, "/main"), ("src/b.ts", 2, "/b"), ("src/api/a.tsx", 1, "/a")]
    assert [(item.path, item.rule.match) for item in found.proxies] == [("vite.config.ts", "/api")]
    assert (found.run_status, found.complete, found.files_read, found.tests_skipped) == ("success", True, 4, 0)


@pytest.mark.parametrize("name", ["src/a.test.ts", "src/a.spec.tsx", "src/a.cy.js", "tests/a.ts", "src/__tests__/deep/a.ts", "__mocks__/a.js", "e2e/a.ts"])
def test_a_test_file_is_counted_but_not_read(tmp_path, name):
    _project(tmp_path, **{name: 'fetch("/fake")', "src/real.ts": 'fetch("/real")'})
    found = scan_api_evidence(tmp_path)
    assert _paths(found) == ["src/real.ts"] and found.tests_skipped == 1 and found.complete


@pytest.mark.parametrize("name", ["src/mocks/a.ts", "src/latest.ts", "src/contest/a.ts", "src/testing.ts"])
def test_a_name_that_only_resembles_a_test_is_read(tmp_path, name):
    _project(tmp_path, **{name: 'fetch("/a")'})
    assert _paths(scan_api_evidence(tmp_path)) == [name]


def test_one_unreadable_file_does_not_stop_the_rest(tmp_path):
    _project(tmp_path, **{"a.ts": 'fetch("/a")', "big.ts": 'fetch("/big")\n' + "//" + "x" * 20_000, "binary.js": "\0(", "z.ts": 'fetch("/z")'})
    found = scan_api_evidence(tmp_path)
    assert _paths(found) == ["a.ts", "z.ts"]
    assert found.errors == ({"code": "too_large", "path": "big.ts"}, {"code": "unreadable", "path": "binary.js"})
    assert found.run_status == "partial_failure" and not found.complete


def test_a_file_that_breaks_the_reader_does_not_stop_the_rest(tmp_path, monkeypatch):
    def broken(text: str, *place) -> list:
        if "broken" in text:
            raise RecursionError
        return real(text, *place)

    real = api_scan.find_api_calls
    monkeypatch.setattr(api_scan, "find_api_calls", broken)
    _project(tmp_path, **{"a.ts": "broken", "b.ts": 'fetch("/b")'})
    found = scan_api_evidence(tmp_path)
    assert _paths(found) == ["b.ts"] and found.errors == ({"code": "parse_error", "path": "a.ts"},)


def test_secret_and_generated_files_are_never_opened(tmp_path, monkeypatch):
    _project(tmp_path, **{name: 'fetch("/secret")' for name in (
        ".env.local.js", "node_modules/x/a.js", "dist/a.js", ".next/a.js", ".git/a.js")}, **{".env": "VITE_API_URL=https://hunter2", "a.ts": 'fetch("/a")'})
    opened, real = [], api_scan.read_service_text
    monkeypatch.setattr(api_scan, "read_service_text", lambda root, name: opened.append(name) or real(root, name))
    found = scan_api_evidence(tmp_path)
    settings = {"tsconfig.json", "tsconfig.app.json", "jsconfig.json"}      # 줄임 주소의 규칙이 적힌 파일
    assert set(opened) == {"a.ts", *settings} and found.complete and "hunter2" not in repr(found)


def test_links_are_not_followed(tmp_path):
    outside = _write(tmp_path / "outside", "a.ts", 'fetch("/outside")')
    root = _project(tmp_path / "root", **{"b.ts": 'fetch("/b")'})
    (root / "linked.ts").symlink_to(outside)
    (root / "folder").symlink_to(outside.parent, target_is_directory=True)
    found = scan_api_evidence(root)
    assert _paths(found) == ["b.ts"] and {"code": "unsafe_file", "path": "linked.ts"} in found.errors


def test_a_linked_or_missing_root_is_refused(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    for root in (tmp_path / "link", tmp_path / "missing", _write(tmp_path, "file.ts", "")):
        found = scan_api_evidence(root)
        assert found.run_status == "failure" and found.errors == ({"code": "invalid_root", "path": None},)


@pytest.mark.parametrize("limit", ["MAX_READ_FILES", "MAX_DIRS"])
def test_reaching_a_limit_is_reported(tmp_path, monkeypatch, limit):
    _project(tmp_path, **{f"d{n}/a.ts": 'fetch("/a")' for n in range(4)})
    monkeypatch.setattr(api_scan, limit, 3)
    found = scan_api_evidence(tmp_path)
    assert 0 < len(found.calls) < 4 and found.errors == ({"code": "explore_limit", "path": None},) and not found.complete


@pytest.mark.parametrize("files, gap", [
    ({"vite.config.ts": "export default { server: { proxy: rules } }"}, {"code": "proxy_unread", "path": "vite.config.ts"}),
    ({"src/App.vue": "<script>fetch('/a')</script>", "src/B.vue": ""}, {"code": "unsupported_file", "path": "src/App.vue"}),
])
def test_what_was_seen_but_not_understood_is_a_gap(tmp_path, files, gap):
    found = scan_api_evidence(_project(tmp_path, **files))
    assert found.run_status == "success" and found.gaps == (gap,) and not found.complete


@pytest.mark.parametrize("text, code", [(" " * 20_001, "too_large"), ('{ "compilerOptions": { "paths": ', "parse_error")])
def test_an_unreadable_short_path_rule_is_reported(tmp_path, text, code):
    found = scan_api_evidence(_project(tmp_path, **{"tsconfig.json": text, "a.ts": 'fetch("/a")'}))
    assert _paths(found) == ["a.ts"] and found.errors == ({"code": code, "path": "tsconfig.json"},) and not found.complete


def test_a_backslash_in_a_name_is_not_taken_for_a_folder(tmp_path):
    _project(tmp_path, **{"src/api.ts": 'fetch("/inside")', "src\\api.ts": 'fetch("/root")'})
    found = scan_api_evidence(tmp_path)
    assert _paths(found) == ["src/api.ts"] and found.errors == ({"code": "unreadable", "path": None},)


def test_a_project_without_calls_is_read_to_the_end(tmp_path):
    found = scan_api_evidence(_project(tmp_path, **{"a.ts": "export const a = 1"}))
    assert (found.calls, found.proxies, found.complete, found.files_read) == ((), (), True, 1)


def test_a_file_name_holding_a_secret_is_not_shown(tmp_path):
    _project(tmp_path, **{"ghp_" + "a" * 36 + ".ts": 'fetch("/a")'})
    found = scan_api_evidence(tmp_path)
    assert found.errors == ({"code": "unreadable", "path": None},) and "ghp_" not in repr(found)
