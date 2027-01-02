"""화면 코드에서 `fetch`·`axios` 호출이 있는 줄을 찾는지(#417 B-05 작업 1)."""
from __future__ import annotations

import time

import pytest

from server_guard.api_evidence import CALL, SUSPECTED, find_api_calls


def _lines(text: str, certainty: str) -> list[int]:
    return [call.line for call in find_api_calls(text) if call.certainty == certainty]


@pytest.mark.parametrize("text, client, method", [
    ('fetch("/api/orders")', "fetch", None),
    ('const r = await fetch(`${BASE}/orders/${id}`, { method: "POST" })', "fetch", None),
    ('const load = () => fetch("/a")', "fetch", None),
    ('fetch<Order[]>("/a")', "fetch", None),
    ('window.fetch("/a")', "fetch", None),
    ('const x = ok ? fetch("/a") : other', "fetch", None),
    ('if (await fetch("/a")) {}', "fetch", None),
    ('fetch /* 주석 */ ("/a")', "fetch", None),
    ('axios("/a")', "axios", None),
    ('axios.get("/a")', "axios", "get"),
    ('axios.get<Page<Item<Order>>>("/a")', "axios", "get"),
    ('axios\n  .post("/a", body)', "axios", "post"),
    ('axios.request({ url: "/a" })', "axios", "request"),
])
def test_a_plain_call_is_found(text, client, method):
    assert [(c.client, c.method, c.line, c.certainty, c.reason) for c in find_api_calls(text)] == [(client, method, 1, CALL, None)]


def test_the_line_number_is_the_line_of_the_call():
    text = '// 설명\nimport x from "x"\n\nasync function load() {\n  return fetch("/a")\n}\naxios.get("/b")\n'
    assert _lines(text, CALL) == [5, 7]


def test_calls_inside_a_template_expression_are_code():
    assert _lines('const a = `x ${ok ? `y ${await fetch("/in")}` : ""} z`\nfetch("/after")', CALL) == [1, 2]


def test_a_quote_inside_a_regex_does_not_hide_the_next_call():
    assert _lines("const re = /[\"'`]/; fetch(\"/a\")", CALL) == [1]


@pytest.mark.parametrize("text", [
    '// fetch("/old")',
    '/* fetch("/old") */',
    "const help = \"fetch('/x') 사용법\"",
    'const help = `fetch("/x") 사용법`',
])
def test_a_call_written_in_a_comment_or_string_is_only_suspected(text):
    assert [(call.certainty, call.reason) for call in find_api_calls(text)] == [(SUSPECTED, "hidden_text")]


@pytest.mark.parametrize("text", [
    '<p>Don\'t {load(() => fetch("/a"))}</p>',                   # `'`를 문자열의 시작으로 읽는다
    'const A = () => <p>http://a.b</p>; fetch("/a")',            # `//`를 주석의 시작으로 읽는다
])
def test_a_real_call_the_reader_hides_is_kept_as_suspected(text):
    """판독기가 화면 글에 속아 가린 진짜 호출. 확정하지는 못해도 사라지면 안 된다."""
    assert [(call.certainty, call.reason) for call in find_api_calls(text)] == [(SUSPECTED, "hidden_text")]


@pytest.mark.parametrize("text, reason", [
    ('<p>please call fetch("/x") here</p>', "looks_like_text"),
    ('<p>여기서 fetch("/x")를 부릅니다</p>', "looks_like_text"),
    ('<p>fetch("/x")</p>', "looks_like_text"),
    ("class A { async fetch(request) { return 1 } }", "looks_like_definition"),
    ("export default { async fetch(r: Request): Promise<Response> { return x } }", "looks_like_definition"),
    ("interface A { fetch(url: string): Promise<Response> }", "looks_like_definition"),
    ('fetch("/a"', "unclosed"),
    ('const open = `never closed ${a\nfetch("/a")', "unsure_reading"),
])
def test_an_uncertain_shape_is_suspected_with_its_reason(text, reason):
    assert [(call.certainty, call.reason) for call in find_api_calls(text)] == [(SUSPECTED, reason)]


@pytest.mark.parametrize("text", [
    'export const load = ({ fetch }) => fetch("/a")',
    'import { fetch } from "./fake"\nfetch("/a")',
    'const fetch = make(); fetch("/a")',
])
def test_a_fetch_the_project_made_or_received_is_only_suspected(text):
    assert [(call.certainty, call.reason) for call in find_api_calls(text)] == [(SUSPECTED, "unsure_client")]


@pytest.mark.parametrize("text", ['import fetch from "node-fetch"\nfetch("/a")', 'const load = ({ fetch }) => window.fetch("/a")'])
def test_a_well_known_fetch_stays_a_call(text):
    assert _lines(text, CALL) == [text.count("\n") + 1]


@pytest.mark.parametrize("text", [
    "",
    'client.fetch("/a")',
    'this.fetch("/a")',
    'client\n  .fetch("/a")',
    "function fetch(url) { return url }",
    'prefetch("/a"); fetchUser("/a"); $fetch("/a")',
    "const f = fetch",
    'axios.create({ baseURL: "/a" })',                           # 요청을 보내지 않는다. 작업 4에서 읽는다
    "axios.isAxiosError(error)",
])
def test_what_is_clearly_not_a_request_is_left_out(text):
    assert find_api_calls(text) == []


@pytest.mark.parametrize("text", ["fetch(" * 3_500, "fetch<" * 3_500, 'fetch("/a"); ' * 1_600], ids=["nested", "unclosed_type", "many"])
def test_a_file_full_of_calls_finishes_quickly(text):
    """읽는 파일의 상한(20KB)만큼 채운 글."""
    started = time.perf_counter()
    find_api_calls(text)
    assert time.perf_counter() - started < 5
