"""API 호출의 주소를 아는 만큼만 읽는지(#417 B-05 작업 2)."""
from __future__ import annotations

import time

import pytest

from server_guard.api_address import ABSOLUTE, RELATIVE, UNREAD, UNRESOLVED, Address
from server_guard.api_evidence import SUSPECTED, find_api_calls


def _address(text: str) -> Address:
    (call,) = find_api_calls(text)
    return call.address


@pytest.mark.parametrize("text, kind, value", [
    ('fetch("/api/orders")', RELATIVE, "/api/orders"),
    ("fetch('/api/orders', { method: 'POST' })", RELATIVE, "/api/orders"),
    ("fetch(`/api/orders`)", RELATIVE, "/api/orders"),
    ('fetch("orders")', RELATIVE, "orders"),
    ('fetch("/a" + "/b")', RELATIVE, "/a/b"),
    ('fetch(/* 주석, */ "/a")', RELATIVE, "/a"),
    ('fetch("https://api.shop.com/orders")', ABSOLUTE, "https://api.shop.com/orders"),
    ('fetch("http://localhost:8000/x")', ABSOLUTE, "http://localhost:8000/x"),
    ('fetch("//cdn.shop.com/a")', ABSOLUTE, "//cdn.shop.com/a"),
    ('axios.get("/a", { params })', RELATIVE, "/a"),
    ('axios("/a")', RELATIVE, "/a"),
    ('axios({ method: "post", url: "/a/b" })', RELATIVE, "/a/b"),
    ('axios.request({ "url": "/a", data: { url: "/not-this" } })', RELATIVE, "/a"),
])
def test_an_address_written_in_the_code_is_read_whole(text, kind, value):
    assert _address(text) == Address(kind, value, True)


@pytest.mark.parametrize("text, kind, value", [
    ("fetch(`/api/orders/${id}`)", RELATIVE, "/api/orders/${id}"),
    ("fetch(`/api/users/${userId}/orders?token=${token}`)", RELATIVE, "/api/users/${userId}/orders"),
    ("fetch(`/a/${user.id}/${f(x)}`)", RELATIVE, "/a/${user.id}/${…}"),
    ('fetch("/a/" + encodeURIComponent(id) + "/b")', RELATIVE, "/a/${…}/b"),
    ("fetch(`https://${host}/a`)", ABSOLUTE, "https://${host}/a"),
    ("fetch(`${API_BASE_URL}/api/analyze`)", UNRESOLVED, "${API_BASE_URL}/api/analyze"),
    ('fetch(import.meta.env?.VITE_API_URL + "/a")', UNRESOLVED, "${import.meta.env.VITE_API_URL}/a"),
    ("fetch(url)", UNRESOLVED, "${url}"),
    ("axios({ url, method })", UNRESOLVED, "${url}"),
])
def test_only_the_unknown_part_is_left_open(text, kind, value):
    assert _address(text) == Address(kind, value, False)


@pytest.mark.parametrize("text", [
    "fetch()",
    'fetch(ok ? "/a" : "/b")',                                   # 하나만 골라 적으면 틀릴 수 있다
    'fetch(custom || "/a")',
    'fetch(ok ? "/a" : base + "/b")',                            # `/b`만 적으면 `/a`로도 간다는 것이 사라진다
    "fetch(makeUrl())",
    "fetch(new URL('/a', base))",
    "axios(config)",                                             # 주소가 아니라 설정 객체다
    "axios.request(config)",
    "axios({ ...config })",
    'fetch("data:text/plain;base64,AAAA")',
    'fetch("/a"',
])
def test_an_address_that_cannot_be_read_is_not_guessed(text):
    assert _address(text) == UNREAD


@pytest.mark.parametrize("text, value", [
    ('fetch("https://user:hunter2@api.shop.com/a?token=abc123#frag")', "https://api.shop.com/a"),
    ("fetch(`https://${user}:hunter2@api.shop.com/a`)", "https://api.shop.com/a"),
    ("fetch(`${scheme}://user:hunter2@api.shop.com/a`)", "${scheme}://api.shop.com/a"),
    ('fetch("/a?next=https://user:hunter2@b.com")', "/a"),
    ('fetch("/hook/ghp_' + "a" * 36 + '")', "/hook/<redacted>"),
    ('fetch("https://user:hunt?er2@api.shop.com/a")', None),      # 어디까지가 비밀번호인지 확실하지 않다
    ('fetch("https://user:hunt/er2@api.shop.com/a")', None),
    ('fetch(scheme + "user:hunter2@api.shop.com/a")', None),
    ('// fetch("https://user:hunter2@api.shop.com/a?token=abc123")', "https://api.shop.com/a"),
])
def test_secrets_in_an_address_never_reach_the_result(text, value):
    (call,) = find_api_calls(text)
    assert call.address.value == value
    assert not any(secret in repr(call) for secret in ("hunt", "er2", "abc123", "ghp_", "user:"))


def test_a_hidden_call_keeps_its_address_for_the_next_step():
    """`Don't`의 `'`에 가려진 진짜 호출도 주소까지 넘겨야 뒤에서 판단할 수 있다."""
    (call,) = find_api_calls('<p>Don\'t {load(() => fetch("/api/orders"))}</p>')
    assert call.certainty == SUSPECTED and call.address == Address(RELATIVE, "/api/orders", True)


@pytest.mark.parametrize("text", [
    "fetch(" * 2_800 + ")" * 2_800,
    '// fetch("/a")\n' * 1_300,
    "fetch(" + "a+" * 9_000 + "a)",
], ids=["nested", "hidden", "long"])
def test_reading_addresses_stays_quick_on_a_full_size_file(text):
    started = time.perf_counter()
    find_api_calls(text)
    assert time.perf_counter() - started < 5
