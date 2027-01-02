"""주소에 쓴 변수가 같은 파일의 어디서 온 값인지 찾는지(#417 B-05 작업 3)."""
from __future__ import annotations

import time

import pytest

from server_guard.api_address import ABSOLUTE, RELATIVE, UNREAD, UNRESOLVED, Address
from server_guard.api_evidence import ApiCall, find_api_calls
from server_guard.api_origin import ENV, IMPORT, UNKNOWN, VALUE, Origin

SAME_SERVER = Address(RELATIVE, "", True)


def _call(text: str) -> ApiCall:
    (call,) = find_api_calls(text)
    return call


@pytest.mark.parametrize("declared, key, fallback", [
    ('const BASE = import.meta.env.VITE_API_URL', "VITE_API_URL", None),
    ('const BASE = import.meta.env.VITE_API_URL ?? ""', "VITE_API_URL", SAME_SERVER),
    ("const BASE = (import.meta.env?.VITE_API_URL as string | undefined) ?? ''", "VITE_API_URL", SAME_SERVER),
    ('const BASE =\n  import.meta.env.VITE_API_URL ||\n  "/api"', "VITE_API_URL", Address(RELATIVE, "/api", True)),
    ('const BASE = process.env.API_URL || "http://localhost:8000"', "API_URL", Address(ABSOLUTE, "http://localhost:8000", True)),
    ('const BASE = process.env["API_URL"]!', "API_URL", None),
    ('const { VITE_API_URL: BASE = "/api" } = import.meta.env', "VITE_API_URL", Address(RELATIVE, "/api", True)),
    ('const BASE = process.env.A || process.env.B', "A", Address(UNRESOLVED, "${process.env.B}", False)),
    ('const BASE = process.env.A || pick()', "A", UNREAD),
])
def test_a_variable_is_traced_to_its_environment_variable(declared, key, fallback):
    """예비 주소가 있어도 주소의 `${BASE}`는 그대로 둔다. 실제 값은 배포할 때 정해진다."""
    call = _call(declared + "\nfetch(`${BASE}/orders`)")
    assert call.address == Address(UNRESOLVED, "${BASE}/orders", False)
    assert call.origins == (Origin("BASE", ENV, 1, key, fallback=fallback),)


def test_an_environment_variable_used_directly_is_named():
    call = _call("\nfetch(`${import.meta.env.VITE_API_URL}/orders`)")
    assert call.origins == (Origin("import.meta.env.VITE_API_URL", ENV, 2, "VITE_API_URL"),)


@pytest.mark.parametrize("value", [
    '(import.meta.env.VITE_API_URL || "").replace(/\\/$/, "")',
    'import.meta.env.DEV ? "http://localhost:8000" : import.meta.env.VITE_API_URL',
])
def test_a_computed_environment_value_keeps_the_name_but_says_so(value):
    call = _call(f"const BASE = {value}\nfetch(`${{BASE}}/orders`)")
    assert call.origins == (Origin("BASE", ENV, 1, "VITE_API_URL", reason="computed"),)


@pytest.mark.parametrize("text, expected", [
    ('const BASE = "/api"\nfetch(`${BASE}/a`)', Address(RELATIVE, "/api/a", True)),
    ('const BASE: string = "/api"; fetch(BASE + "/a")', Address(RELATIVE, "/api/a", True)),
    ('const A = 1, BASE = "/api"\nfetch(`${BASE}/a`)', Address(RELATIVE, "/api/a", True)),
    ('let BASE = "https://api.shop.com"\nfetch(`${BASE}/a`)', Address(ABSOLUTE, "https://api.shop.com/a", True)),
    ('const BASE = ""\nfetch(`${BASE}/a`)', Address(RELATIVE, "/a", True)),
    ('const HOST = "https://api.shop.com"\nconst BASE = `${HOST}/v1`\nfetch(`${BASE}/a`)', Address(ABSOLUTE, "https://api.shop.com/v1/a", True)),
])
def test_a_value_written_in_the_file_is_put_into_the_address(text, expected):
    call = _call(text)
    assert call.address == expected
    assert {origin.kind for origin in call.origins} == {VALUE}


def test_a_chain_is_followed_to_the_environment_variable():
    call = _call("const HOST = import.meta.env.VITE_HOST\nconst BASE = `${HOST}/v1`\n"
                 "function load(id) {\n  const url = `${BASE}/orders/${id}`\n  return fetch(url)\n}")
    assert call.address == Address(UNRESOLVED, "${HOST}/v1/orders/${id}", False)
    assert {origin.name: (origin.kind, origin.line) for origin in call.origins} == {
        "url": (VALUE, 4), "BASE": (VALUE, 2), "HOST": (ENV, 1), "id": (UNKNOWN, None)}


@pytest.mark.parametrize("declared, used, key, module, reason", [
    ('import { BASE } from "./config"', "BASE", "BASE", "./config", None),
    ('import { API_URL as BASE } from "@/config"', "BASE", "API_URL", "@/config", None),
    ('import BASE from "./config"', "BASE", "default", "./config", None),
    ('import * as config from "./config"', "config.BASE", "BASE", "./config", None),
    ('import { config } from "./config"', "config.url", "config", "./config", "property"),
    ('const { API_URL: BASE } = require("./config")', "BASE", "API_URL", "./config", None),
])
def test_a_value_from_another_file_stops_at_that_file(declared, used, key, module, reason):
    call = _call(f"{declared}\nfetch(`${{{used}}}/a`)")
    assert call.address == Address(UNRESOLVED, f"${{{used}}}/a", False)
    assert call.origins == (Origin(used, IMPORT, 1, key, module, reason=reason),)


@pytest.mark.parametrize("text, reason", [
    ('let base = "/v1"; if (isNew) base = "/v2"; fetch(`${base}/a`)', "reassigned"),
    ('let base = "/v1"; base += "/x"; fetch(`${base}/a`)', "reassigned"),
    ('const base = "/v1"; function load(base) { return fetch(`${base}/a`) }', "parameter"),
    ('function other() { const base = "/v1" }\nfetch(`${base}/a`)', "not_found"),
    ('const base = ok ? "/v1" : "/v2"; fetch(`${base}/a`)', "computed"),
    ("const base = makeBase(); fetch(`${base}/a`)", "computed"),
    ('const base = other, other = base; fetch(`${base}/a`)', "computed"),
    ('const base = "/v1"; function load() { if (ok) { var base = "/v2" } return fetch(`${base}/a`) }', "reassigned"),
    ('this.base = "/v1"; fetch(`${this.base}/a`)', "property"),
])
def test_a_value_that_cannot_be_settled_is_left_unknown(text, reason):
    call = _call(text)
    assert call.address.kind == UNRESOLVED and "/v" not in call.address.value
    assert (call.origins[0].kind, call.origins[0].reason) == (UNKNOWN, reason)


def test_var_is_seen_in_the_whole_function():
    text = 'const url = "/outer"\nfunction load() { var url = "/inner"; if (ok) { return fetch(url) } }\nfetch(url)'
    assert [call.address.value for call in find_api_calls(text)] == ["/inner", "/outer"]


def test_each_function_uses_its_own_variable_of_the_same_name():
    text = ('const url = "/outer"\nfunction a() { const url = "/a"; return fetch(url) }\n'
            'function b() { const url = "/b"; return fetch(url) }\nfetch(url)')
    assert [call.address.value for call in find_api_calls(text)] == ["/a", "/b", "/outer"]


@pytest.mark.parametrize("text", [
    'const BASE = "https://user:hunter2@api.shop.com"\nfetch(`${BASE}/a`)',
    'const LOGIN = "user:hunter2"\nfetch(`https://${LOGIN}@api.shop.com/a`)',
    'const BASE = import.meta.env.VITE_U ?? "https://user:hunter2@api.shop.com?key=hunter2"\nfetch(`${BASE}/a`)',
    'const KEY = "hunter2"\nfetch(`/a?key=${KEY}`)',
])
def test_a_secret_held_in_a_variable_never_reaches_the_result(text):
    assert "hunter2" not in repr(_call(text))


@pytest.mark.parametrize("declared", ['import {{ BASE }} from "./{0}/config"', 'import BASE from "{0}"', 'const {{ BASE }} = require("./{0}")'])
def test_a_token_in_an_import_path_never_reaches_the_result(declared):
    token = "ghp_" + "a" * 36
    call = _call(declared.format(token) + "\nfetch(`${BASE}/a`)")
    assert call.origins[0].kind == IMPORT and call.origins[0].module is None
    assert token not in repr(call)


def test_variables_dropped_with_the_query_are_not_reported():
    assert _call("const KEY = import.meta.env.VITE_KEY\nfetch(`/a?key=${KEY}`)").origins == ()


@pytest.mark.parametrize("text", [
    "".join(f"const a{n} = `${{a{n + 1}}}${{a{n + 1}}}`\n" for n in range(300)) + "fetch(a0)",
    'const u = "/a"; ' + "fetch(u); " * 1_900,
    "function f(u) { " * 900 + "fetch(u)" + "}" * 900,
], ids=["doubling", "many", "deep"])
def test_tracing_stays_quick_on_a_full_size_file(text):
    started = time.perf_counter()
    find_api_calls(text)
    assert time.perf_counter() - started < 5
