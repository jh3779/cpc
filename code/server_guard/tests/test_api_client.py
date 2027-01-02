"""axios의 공통 주소를 붙이고, 다른 파일에서 가져온 객체의 호출을 의심으로 남기는지(#417 B-05 작업 4)."""
from __future__ import annotations

import time

import pytest

from server_guard.api_address import ABSOLUTE, RELATIVE, UNRESOLVED, Address
from server_guard.api_evidence import CALL, SUSPECTED, ApiCall, find_api_calls
from server_guard.api_origin import ENV, IMPORT

AXIOS = 'import axios from "axios"\n'


def _call(text: str) -> ApiCall:
    (call,) = find_api_calls(text)
    return call


@pytest.mark.parametrize("text, expected", [
    ('const api = axios.create({ baseURL: "https://api.shop.com/v1" })\napi.get("/orders")', Address(ABSOLUTE, "https://api.shop.com/v1/orders", True)),
    ('const api = axios.create({ baseURL: "/api/" }); api.post("orders", body)', Address(RELATIVE, "/api/orders", True)),
    ('const api = axios.create({ timeout: 1, baseURL: "/api" }); api("/a")', Address(RELATIVE, "/api/a", True)),
    ('const api = axios.create({ baseURL: "/api" }); api({ url: "/a" })', Address(RELATIVE, "/api/a", True)),
    ('export const api: AxiosInstance = axios.create({ baseURL: "/api" }); api.get<Order[]>(`/a/${id}`)', Address(RELATIVE, "/api/a/${id}", False)),
    ('const api = axios.create({ baseURL: "/api" }); api.get("")', Address(RELATIVE, "/api", True)),
    ('const a = axios.create({ baseURL: "/api" }); const b = a.create({ timeout: 1 }); b.get("/a")', Address(RELATIVE, "/api/a", True)),
    ('const api = axios.create({ baseURL: "/old" }); api.defaults.baseURL = "/new"; api.get("/a")', Address(RELATIVE, "/new/a", True)),
    ('axios.defaults.baseURL = "/api"\naxios.get("/a")', Address(RELATIVE, "/api/a", True)),
    ('axios.defaults.baseURL = "/api"; const api = axios.create({ timeout: 1 }); api.get("/a")', Address(RELATIVE, "/api/a", True)),
    ('axios.get("/a", { baseURL: "https://b.com" })', Address(ABSOLUTE, "https://b.com/a", True)),
    ('axios({ baseURL: "/api", url: "/a" })', Address(RELATIVE, "/api/a", True)),
    ('const api = axios.create(); api.get("/a")', Address(RELATIVE, "/a", True)),
    ('const api = axios.create({ baseURL: "/old", baseURL: "/new" }); api.get("/a")', Address(RELATIVE, "/new/a", True)),
    ('const api = axios.create({ ...shared, baseURL: "/new" }); api.get("/a")', Address(RELATIVE, "/new/a", True)),
])
def test_the_shared_address_is_put_in_front(text, expected):
    call = _call(AXIOS + text)
    assert (call.client, call.certainty, call.address) == ("axios", CALL, expected)


@pytest.mark.parametrize("text, value", [
    ('axios.post("/orders", { baseURL: "/metadata" })', "/orders"),      # 둘째 값은 보낼 데이터다
    ('axios.put("/orders", { baseURL: "/metadata" }, { timeout: 1 })', "/orders"),
    ('axios.patch("/orders", data, { baseURL: "/v2" })', "/v2/orders"),
    ('axios.post("/orders", { baseURL: "/metadata" }, { baseURL: "/v2" })', "/v2/orders"),
    ('axios.delete("/orders", { baseURL: "/v2" })', "/v2/orders"),
    ('axios("/orders", { baseURL: "/v2" })', "/v2/orders"),
    ('axios.post("/orders", [a<b, c>d], { baseURL: "/v2" })', "/v2/orders"),
    ('const settings = { baseURL: "/v2" }; axios.get("/orders", settings)', "/v2/orders"),
    ('const settings = { timeout: 1 }; axios.get("/orders", settings)', "/orders"),
    ('axios.get("/orders", undefined)', "/orders"),
    ('axios.request({ url: "/orders", baseURL: "/v2", data: { baseURL: "/metadata" } })', "/v2/orders"),
])
def test_only_the_request_settings_change_the_shared_address(text, value):
    assert _call(AXIOS + text).address == Address(RELATIVE, value, True)


@pytest.mark.parametrize("text", [
    'axios.post("/orders", make<A, B>(), { baseURL: "/v2" })',                # 형식 목록의 쉼표인지 확실하지 않다
    'axios.post("/orders", make<-1, object>(), { baseURL: "/v2" })',
    'axios.post("/orders", a<b, { baseURL: "/v2", validateStatus: s => s >= 200 })',
    'axios.post("/orders", make<string, undefined, object>(), { baseURL: "/v2" })',
    'axios.get("/orders", settings)',
    'const settings = { baseURL: "/v2" }; Object.assign(settings, { baseURL: "/v3" }); axios.get("/orders", settings)',
    'const settings = { baseURL: "/v2" }; const box = { request: settings }; box.request.baseURL = "/v3"; axios.get("/orders", settings)',
    'const settings = { baseURL: "/v2" }; cache.get("/orders", settings); axios.get("/orders", settings)',
    'const settings = { timeout: 1 }; change(settings); axios.get("/orders", settings)',
    'const settings = { timeout: 1 }; const same = settings; same.baseURL = "/v3"; axios.get("/orders", settings)',
    'axios.get("/orders", { ...settings })',
    'const settings = { baseURL: "/v2" }; settings.baseURL = "/v3"; axios.get("/orders", settings)',
])
def test_settings_that_cannot_be_read_leave_the_address_open(text):
    assert _call(AXIOS + text).address == Address(UNRESOLVED, "${axios.baseURL}/orders", False)


@pytest.mark.parametrize("text, reason", [
    ('axios.get("/a"); axios.defaults.baseURL = "/v2"', "order"),             # 요청이 먼저다
    ('function setup() { axios.defaults.baseURL = "/v2" }\naxios.get("/a")', "order"),
    ('if (ok) axios.defaults.baseURL = "/v2"\naxios.get("/a")', "order"),
    ('ok && (axios.defaults.baseURL = "/v2"); axios.get("/a")', "order"),
    ('if (x) {} else axios.defaults.baseURL = "/v2"\naxios.get("/a")', "order"),
    ('load(); axios.defaults.baseURL = "/v2"; function load() { return axios.get("/a") }', "order"),
    ('axios.defaults.baseURL = "/x"; axios.defaults.baseURL = "/y"; axios.get("/a")', "reassigned"),
    ('axios.defaults.baseURL ||= "/v2"; axios.get("/a")', "order"),
    ('axios.defaults = settings; axios.get("/a")', "order"),
])
def test_a_shared_address_that_may_not_apply_is_left_open(text, reason):
    """어디에서 정했는지는 출처에 남긴다."""
    call = _call(AXIOS + text)
    assert call.address == Address(UNRESOLVED, "${axios.baseURL}/a", False)
    assert [(origin.name, origin.reason) for origin in call.origins] == [("axios.baseURL", reason)] and call.origins[0].line in (2, 3)


@pytest.mark.parametrize("text", [
    'axios.defaults.baseURL = "/v2"\naxios.get("/a")',
    'setup()\naxios.defaults.baseURL = "/v2"\nexport const load = () => axios.get("/a")',
    'axios.defaults.baseURL = "/v2"; axios.defaults.timeout = 1; function load() { return axios.get("/a") }',
    'axios.interceptors.request.use((c) => { c.headers.a = 1; return c }); axios.defaults.baseURL = "/v2"; axios.get("/a")',
])
def test_a_shared_address_set_plainly_before_the_call_is_used(text):
    assert _call(AXIOS + text).address == Address(RELATIVE, "/v2/a", True)


HOOK = 'NAME.interceptors.request.use((c) => { c.baseURL = "/hook"; return c })\n'


@pytest.mark.parametrize("text, value", [
    (HOOK.replace("NAME", "axios") + 'axios.get("/a")', "/a"),
    (HOOK.replace("NAME", "axios") + 'axios.get("/a", { baseURL: "/request" })', "/request/a"),
    (HOOK.replace("NAME", "axios") + 'axios.get("https://pay.com/a")', "https://pay.com/a"),
    ('const api = axios.create({ baseURL: "/v1" })\n' + HOOK.replace("NAME", "api") + 'api.get("/a")', "/v1/a"),
    ('axios.interceptors.request.use(rewrite)\naxios.get("/a")', "/a"),      # 무엇을 하는 함수인지 모른다
])
def test_an_address_rewritten_before_sending_is_never_settled(text, value):
    """적힌 주소와 바꾸는 줄은 단서로 남는다."""
    call = _call(AXIOS + text)
    assert call.address == Address(UNRESOLVED, value, False)
    assert [origin.reason for origin in call.origins if origin.name.endswith(".interceptors")] == ["rewritten"]


def test_a_hook_on_axios_does_not_reach_a_client_made_from_it():
    call = _call(AXIOS + HOOK.replace("NAME", "axios") + 'const api = axios.create({ baseURL: "/v1" }); api.get("/a")')
    assert call.address == Address(RELATIVE, "/v1/a", True)


def test_settings_shared_by_several_calls_are_still_read():
    text = (AXIOS + 'const settings = { baseURL: "/v2" }\nconst api = axios.create({ baseURL: "/v1" })\n'
            'axios.get("/orders", settings); axios.post("/items", data, settings); api.get<Item>("/more", settings)')
    assert [call.address.value for call in find_api_calls(text)] == ["/v2/orders", "/v2/items", "/v2/more"]


def test_each_call_looks_at_what_came_before_it():
    text = AXIOS + 'axios.get("/a"); axios.defaults.baseURL = "/v2"; axios.get("/b")'
    assert [call.address.value for call in find_api_calls(text)] == ["${axios.baseURL}/a", "/v2/b"]


def test_a_full_address_does_not_get_the_shared_one():
    call = _call(AXIOS + 'const api = axios.create({ baseURL: "/api" }); api.get("https://pay.com/a")')
    assert call.address == Address(ABSOLUTE, "https://pay.com/a", True)


@pytest.mark.parametrize("text, value", [
    ("const api = axios.create(config); api.get('/a')", "${api.baseURL}/a"),
    ("const api = axios.create({ ...shared }); api.get('/a')", "${api.baseURL}/a"),
    ("const api = axios.create({ baseURL: pick() }); api.get('/a')", "${api.baseURL}/a"),
    ("const api = axios.create({ baseURL: '/old', ...shared }); api.get('/a')", "${api.baseURL}/a"),
    ("axios.defaults.baseURL = '/x'; axios.defaults.baseURL = '/y'; axios.get('/a')", "${axios.baseURL}/a"),
    ("const api = axios.create({ baseURL: '/api' }); api.get(url)", "${url}"),      # `url`이 `https://…`이면 공통 주소가 붙지 않는다
])
def test_an_address_is_not_completed_when_either_side_is_unknown(text, value):
    assert _call(AXIOS + text).address == Address(UNRESOLVED, value, False)


def test_a_shared_address_from_the_environment_keeps_its_origin():
    call = _call(AXIOS + 'const api = axios.create({ baseURL: import.meta.env.VITE_API_URL ?? "/api" })\napi.get("/a")')
    assert call.address == Address(UNRESOLVED, "${api.baseURL}/a", False)
    (base,) = [origin for origin in call.origins if origin.name == "api.baseURL"]
    assert (base.kind, base.line, base.key, base.fallback) == (ENV, 2, "VITE_API_URL", Address(RELATIVE, "/api", True))


def test_a_shared_address_held_in_a_variable_is_followed():
    call = _call(AXIOS + "const BASE = import.meta.env.VITE_API_URL\nconst api = axios.create({ baseURL: BASE })\napi.get('/a')")
    assert call.address.value == "${BASE}/a"
    assert ("BASE", ENV, 2) in [(origin.name, origin.kind, origin.line) for origin in call.origins]


@pytest.mark.parametrize("text", ['import http from "axios"\nhttp.get("/a")', 'import http from "axios"\nhttp("/a")',
                                  'const http = require("axios").default\nhttp.get("/a")'])
def test_axios_under_another_name_is_still_axios(text):
    call = _call(text)
    assert (call.client, call.certainty, call.address.value) == ("axios", CALL, "/a")


@pytest.mark.parametrize("declared", ['import api from "./api"', 'import { api } from "./api"', 'const { api } = require("./api")'])
def test_a_call_on_an_imported_object_is_suspected_with_its_file(declared):
    """axios인지도, 공통 주소도 모른다. `/orders`만 적으면 같은 출처로 가는 것처럼 보인다."""
    call = _call(f'{declared}\napi.get("/orders")')
    assert (call.client, call.certainty, call.reason) == ("unknown", SUSPECTED, "imported_client")
    assert call.address == Address(UNRESOLVED, "${api.baseURL}/orders", False)
    assert [(origin.name, origin.kind, origin.module) for origin in call.origins] == [("api", IMPORT, "./api")]


def test_an_axios_from_the_projects_own_file_does_not_look_like_the_same_server():
    assert _call('import axios from "@/lib/axios"\naxios.get("/a")').address == Address(UNRESOLVED, "${axios.baseURL}/a", False)


def test_a_parameter_named_axios_is_only_suspected():
    call = _call(AXIOS + 'function look(axios) { return axios.get("/cache-key") }')
    assert (call.certainty, call.reason, call.address.value) == (SUSPECTED, "unsure_client", "${axios.baseURL}/cache-key")


def test_a_client_that_may_change_is_suspected():
    call = _call(AXIOS + 'let api; api = axios.create({ baseURL: "/api" }); api.get("/a")')
    assert (call.certainty, call.reason, call.address.value) == (SUSPECTED, "unsure_client", "${api.baseURL}/a")


@pytest.mark.parametrize("text", [
    'import { cache } from "./cache"\ncache.get(key); cache.get("user")',      # 주소처럼 생기지 않았다
    'const cache = new Map(); cache.get("/a")',
    'const app = express(); app.get("/a", handler)',
    'new URLSearchParams(x).get("/a")',
    'import { get } from "axios"\nget.post("/a")',
])
def test_what_is_known_not_to_be_a_client_is_left_out(text):
    assert find_api_calls(text) == []


def test_a_secret_in_the_shared_address_never_reaches_the_result():
    call = _call(AXIOS + 'const api = axios.create({ baseURL: "https://user:hunter2@api.shop.com", headers: { key: "hunter2" } }); api.get("/a")')
    assert call.address.value == "https://api.shop.com/a" and "hunter2" not in repr(call)


@pytest.mark.parametrize("text", [
    AXIOS + 'const api = axios.create({ baseURL: "/api" })\n' + 'api.get("/a");' * 1_350,
    'import api from "./api"\n' + 'api.get("/a");' * 1_400,
    AXIOS + 'axios.defaults.baseURL = "/api"\n' + 'axios.get("/a");' * 1_200,
    AXIOS + "const s = { timeout: 1 };" + 'axios.get("/a", s);' * 1_000,
    "".join(f"const a{n} = a{n + 1}.create();" for n in range(700)) + 'a0.get("/a")',
], ids=["instance", "imported", "defaults", "settings", "chain"])
def test_reading_clients_stays_quick_on_a_full_size_file(text):
    started = time.perf_counter()
    find_api_calls(text)
    assert time.perf_counter() - started < 5
