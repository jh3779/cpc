"""주소가 여럿 중 하나일 때 하나로 정하지도, 버리지도 않는지(#417 B-05 복수 후보 보존)."""
from __future__ import annotations

import time

import pytest

from server_guard.api_address import UNREAD, UNRESOLVED
from server_guard.api_evidence import ApiCall, find_api_calls
from server_guard.api_result import to_result
from server_guard.api_scan import scan_api_evidence


def _call(text: str) -> ApiCall:
    (call,) = find_api_calls(text)
    return call


def _values(call: ApiCall) -> list[str | None]:
    return [address.value for address in call.candidates]


@pytest.mark.parametrize("text, values", [
    ('fetch(isAdmin ? "/api/admin" : "/api/user")', ["/api/admin", "/api/user"]),
    ('fetch(a ? "/1" : b ? "/2" : `/3/${id}`)', ["/1", "/2", "/3/${id}"]),
    ('fetch(custom || "/a")', ["${custom}", "/a"]),
    ('fetch(custom ?? "/a")', ["${custom}", "/a"]),
    ('axios({ url: ok ? "/a" : "/b" })', ["/a", "/b"]),
    ('fetch(ok ? "/a" : make())', ["/a", None]),                 # 읽지 못하는 것이 하나 더 있다는 것도 남긴다
    ('const url = ok ? "/a" : "/b"\nfetch(url)', ["/a", "/b"]),
    ('const BASE = ok ? "/v1" : "/v2"\nfetch(`${BASE}/a`)', ["/v1/a", "/v2/a"]),
    ('const a = x ? "/1" : "/2", b = y ? "/3" : "/4"\nfetch(a + b)', ["/1/3", "/1/4", "/2/3", "/2/4"]),
])
def test_every_possible_address_is_kept(text, values):
    call = _call(text)
    assert _values(call) == values
    assert call.address.kind == UNRESOLVED and not call.address.complete      # 하나로 정하지 않는다


def test_a_development_address_stays_next_to_the_real_one():
    call = _call('const BASE = import.meta.env.DEV ? "http://localhost:8000" : import.meta.env.VITE_API_URL\nfetch(`${BASE}/a`)')
    assert _values(call) == ["http://localhost:8000/a", "${BASE}/a"]
    assert [address.local for address in call.candidates] == [True, False]
    assert ("BASE", "env", "VITE_API_URL") in [(origin.name, origin.kind, origin.key) for origin in call.origins]


def test_the_shared_address_is_put_in_front_of_each_one():
    call = _call('import axios from "axios"\nconst api = axios.create({ baseURL: "/v" })\napi.get(ok ? "/a" : "https://pay.com/b")')
    assert _values(call) == ["/v/a", "https://pay.com/b"]


@pytest.mark.parametrize("text", [
    'fetch("/a")', "fetch(url)", "fetch(config?.url)", 'const BASE = import.meta.env.VITE_U ?? "/d"\nfetch(`${BASE}/a`)',
    'const pick = () => ok ? "/a" : "/b"\nfetch(pick)', 'fetch("/a?next=" + (ok ? "/x" : "/y"))',
])
def test_a_single_address_has_no_candidates(text):
    assert _call(text).candidates == ()


@pytest.mark.parametrize("text", ["fetch({0})", "const url = {0}\nfetch(url)"])
def test_more_than_eight_are_cut_and_marked(text):
    call = _call(text.replace("{0}", " || ".join(f'"/{number}"' for number in range(12))))
    assert _values(call) == [f"/{number}" for number in range(8)] + [None] and call.candidates[-1] == UNREAD


@pytest.mark.parametrize("text", ["fetch({0})", "const url = {0}\nfetch(url)"])
def test_repeated_addresses_do_not_hide_that_some_were_not_seen(text):
    call = _call(text.replace("{0}", 'ok ? "/a" : ' * 9 + '"/last"'))
    assert _values(call) == ["/a", None]


def test_an_imported_object_with_two_addresses_is_still_suspected():
    call = _call('import api from "./api"\napi.get(ok ? "/a" : "/b")')
    assert call.reason == "imported_client" and _values(call) == ["${api.baseURL}/a", "${api.baseURL}/b"]


def test_secrets_are_removed_from_every_candidate():
    call = _call('const url = ok ? "https://user:hunter2@api.shop.com/a" : "/b?key=hunter2"\nfetch(url)')
    assert _values(call) == ["https://api.shop.com/a", "/b"] and "hunter2" not in repr(call)


def test_candidates_reach_the_result_and_follow_other_files(tmp_path):
    (tmp_path / "config.ts").write_text('export const BASE = ok ? "/v1" : "/v2"')
    (tmp_path / "use.ts").write_text('import { BASE } from "./config"\nfetch(`${BASE}/a`)')
    result = to_result(scan_api_evidence(tmp_path), analysis_id="a", source_id="src-01", service_id="svc-01")
    assert [one["value"] for one in result["calls"][0]["candidates"]] == ["/v1/a", "/v2/a"]


@pytest.mark.parametrize("text", [
    "".join(f'const a{n} = x ? a{n + 1} + "/1" : a{n + 1} + "/2"\n' for n in range(300)) + "fetch(a0)",
    'const u = x ? "/1" : "/2"; ' + "fetch(u); " * 1_900,
    "fetch(" + "a||" * 300 + '"/a")',
], ids=["doubling", "many", "long"])
def test_trying_every_choice_stays_quick(text):
    started = time.perf_counter()
    find_api_calls(text)
    assert time.perf_counter() - started < 5
