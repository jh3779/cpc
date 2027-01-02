"""다른 파일에서 가져온 객체와 값을 그 파일에서 이어 찾는지(#417 B-05 작업 6-2)."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from server_guard.api_evidence import CALL, SUSPECTED, ApiCall
from server_guard.api_modules import Project
from server_guard.api_origin import ENV, IMPORT, VALUE
from server_guard.api_scan import scan_api_evidence

AXIOS = 'import axios from "axios"\n'
CLIENT = AXIOS + 'export const api = axios.create({ baseURL: "https://api.shop.com" })\n'


def _calls(root: Path, files: dict[str, str]) -> list[ApiCall]:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return [item.call for item in scan_api_evidence(root).calls if item.path.startswith(("src/use", "use"))]


def _call(root: Path, files: dict[str, str]) -> ApiCall:
    (call,) = _calls(root, files)
    return call


@pytest.mark.parametrize("files", [
    {"api.ts": CLIENT, "use.ts": 'import { api } from "./api"\napi.get("/a")'},
    {"api.ts": CLIENT, "use.ts": 'import { api as http } from "./api"\nhttp.get("/a")'},
    {"api.ts": CLIENT + "export default api", "use.ts": 'import http from "./api"\nhttp.get("/a")'},
    {"api.ts": AXIOS + 'export default axios.create({ baseURL: "https://api.shop.com" })', "use.ts": 'import http from "./api.js"\nhttp("/a")'},
    {"api/client.ts": CLIENT, "api/index.ts": 'export { api } from "./client"', "use.ts": 'import { api } from "./api"\napi.get("/a")'},
    {"api/client.ts": CLIENT, "api/index.ts": 'export * from "./client"\nexport * from "./other"', "api/other.ts": "export const b = 1",
     "use.ts": 'import { api } from "./api"\napi.get("/a")'},
    {"api.js": 'const axios = require("axios")\nconst api = axios.create({ baseURL: "https://api.shop.com" })\nmodule.exports = { api }',
     "use.js": 'const { api } = require("./api")\napi.get("/a")'},
])
def test_a_client_made_in_another_file_becomes_a_real_call(tmp_path, files):
    call = _call(tmp_path, files)
    assert (call.client, call.certainty, call.address.value) == ("axios", CALL, "https://api.shop.com/a")
    assert call.origins[0].kind == IMPORT and call.origins[0].path is None       # 가져온 줄은 이 파일에 있다
    assert {origin.path for origin in call.origins[1:]} <= {"api.ts", "api.js", "api/client.ts"}


def test_a_value_is_followed_through_several_files(tmp_path):
    call = _call(tmp_path, {
        "src/env.ts": 'export const HOST = import.meta.env.VITE_HOST ?? "http://localhost:8000"',
        "src/config.ts": 'import { HOST } from "./env"\n\nexport const BASE = `${HOST}/v1`',
        "src/use.ts": 'import { BASE } from "./config"\nfetch(`${BASE}/a`)'})
    assert call.address.value == "${HOST}/v1/a"
    assert {(origin.name, origin.kind, origin.path, origin.line) for origin in call.origins} == {
        ("BASE", VALUE, "src/config.ts", 3), ("HOST", ENV, "src/env.ts", 1)}


@pytest.mark.parametrize("config", [
    {"tsconfig.json": '{\n  // 설명\n  "compilerOptions": { "paths": { "@/*": ["./src/*"], } }\n}'},
    {"tsconfig.app.json": '{ "compilerOptions": { "baseUrl": "src", "paths": { "@/*": ["*"] } } }'},
    {"vite.config.ts": "export default { resolve: { alias: { '@': path.resolve(__dirname, './src') } } }"},
    {"vite.config.ts": "export default { resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } } }"},
    {"vite.config.ts": "export default defineConfig(() => ({ resolve: { alias: [{ find: '@', replacement: path.resolve(__dirname, 'src') }] } }))"},
    {"tsconfig.json": '{ "compilerOptions": { "paths": { "@/lib/*": ["./src/lib/*"], "@/*": ["./elsewhere/*"] } } }'},      # 더 긴 규칙이 먼저다
])
def test_a_short_path_is_expanded_by_the_written_rule(tmp_path, config):
    call = _call(tmp_path, {**config, "src/lib/api.ts": CLIENT, "src/use.ts": 'import { api } from "@/lib/api"\napi.get("/a")'})
    assert call.address.value == "https://api.shop.com/a"


@pytest.mark.parametrize("files", [
    {"src/lib/api.ts": CLIENT, "src/use.ts": 'import { api } from "@/lib/api"\napi.get("/a")'},      # 규칙이 적혀 있지 않다
    {"tsconfig.json": '{ "compilerOptions": { "paths": { "@/*": ["./src/*"] } } }', "vite.config.ts": "export default { resolve: { alias: { '@': path.resolve(__dirname, 'app') } } }",
     "src/api.ts": CLIENT, "app/api.ts": CLIENT, "src/use.ts": 'import { api } from "@/api"\napi.get("/a")'},      # 두 규칙이 다르다
    {"src/use.ts": 'import { api } from "./missing"\napi.get("/a")'},
    {"src/use.ts": 'import { api } from "some-package"\napi.get("/a")'},
    {"src/use.ts": 'import { api } from "../../../outside"\napi.get("/a")'},
    {"src/api.ts": "export const api = makeApi()", "src/use.ts": 'import { api } from "./api"\napi.get("/a")'},
    {"src/a.ts": 'export { api } from "./b"', "src/b.ts": 'export { api } from "./a"', "src/use.ts": 'import { api } from "./a"\napi.get("/a")'},
    {"src/a.ts": CLIENT, "src/b.ts": CLIENT, "src/i.ts": 'export * from "./a"\nexport * from "./b"', "src/use.ts": 'import { api } from "./i"\napi.get("/a")'},
    {"tests/api.ts": CLIENT, "src/use.ts": 'import { api } from "../tests/api"\napi.get("/a")'},
], ids=["no-rule", "two-rules", "missing", "package", "outside", "unknown-maker", "cycle", "two-places", "test-file"])
def test_what_cannot_be_found_stays_suspected(tmp_path, files):
    call = _call(tmp_path, files)
    assert (call.client, call.certainty, call.reason, call.address.value) == ("unknown", SUSPECTED, "imported_client", "${api.baseURL}/a")


def _other(address: str) -> str:
    return CLIENT.replace("https://api.shop.com", address)


def test_an_alias_vite_does_not_use_is_ignored(tmp_path):
    """쓰지 않는 예시 객체가 `@`를 다른 폴더로 적어도, 내보내는 설정의 것을 따른다."""
    call = _call(tmp_path, {
        "vite.config.ts": "const example = { resolve: { alias: { '@': path.resolve(__dirname, 'example') } } }\n"
                          "export default { resolve: { alias: [{ find: '@', replacement: path.resolve(__dirname, 'src') }] } }",
        "example/api.ts": _other("https://example.com"), "src/api.ts": CLIENT, "src/use.ts": 'import { api } from "@/api"\napi.get("/a")'})
    assert call.address.value == "https://api.shop.com/a"


def test_a_path_with_several_targets_does_not_fall_back_to_a_wider_one(tmp_path):
    call = _call(tmp_path, {"tsconfig.json": '{ "compilerOptions": { "paths": { "@/api": ["./a", "./b"], "@/*": ["./src/*"] } } }',
                            "src/api.ts": CLIENT, "src/use.ts": 'import { api } from "@/api"\napi.get("/a")'})
    assert call.reason == "imported_client"


@pytest.mark.parametrize("alias", ["{ '@': somewhere() }", "{ '@': path.resolve(__dirname, 'src'), ...shared }"])
def test_an_alias_that_cannot_be_read_is_not_guessed(tmp_path, alias):
    call = _call(tmp_path, {"vite.config.ts": f"export default {{ resolve: {{ alias: {alias} }} }}", "src/api.ts": CLIENT,
                            "tsconfig.json": '{ "compilerOptions": { "paths": { "@/*": ["./src/*"] } } }', "src/use.ts": 'import { api } from "@/api"\napi.get("/a")'})
    assert call.reason == "imported_client"


ALIAS = "{ resolve: { alias: { '@': path.resolve(__dirname, 'src') } } }"


@pytest.mark.parametrize("config, found", [
    (f"defineConfig(({{ mode }}) => {{ if (mode === 'test') {{ return {ALIAS} }} return {{}} }})", False),      # 시험 모드에서만 쓴다
    (f"defineConfig(({{ mode }}) => {{ if (mode === 'test') {{ return {ALIAS} }} return {ALIAS.replace('src', 'app')} }})", False),
    (f"defineConfig(({{ mode }}) => {{ if (mode === 'test') {{ return {ALIAS} }} return {ALIAS} }})", False),      # 같아 보여도 정하지 않는다
    (f"defineConfig(({{ mode }}) => {{ return {ALIAS} }})", True),
    (f"mergeConfig({{ plugins: [] }}, {ALIAS})", False),
    ("defineConfig({ ...shared, " + ALIAS[2:] + ")", True),
    ("defineConfig(" + ALIAS[:-2] + ", ...shared })", False),
    ("{ resolve: { alias: { '@/api': path.resolve(__dirname, 'app/api'), '@': path.resolve(__dirname, 'src') } } }", False),      # 두 규칙이 다른 곳을 가리킨다
    (f"mergeConfig(shared(), {ALIAS})", False),
])
def test_an_alias_used_only_in_some_modes_is_not_settled(tmp_path, config, found):
    call = _call(tmp_path, {"vite.config.ts": f"export default {config}", "src/api.ts": CLIENT, "app/api.ts": _other("https://app.com"),
                            "src/use.ts": 'import { api } from "@/api"\napi.get("/a")'})
    assert (call.address.value == "https://api.shop.com/a") is found and (call.reason == "imported_client") is not found


@pytest.mark.parametrize("paths, module, file", [
    ('"@api/*": ["./src/client"]', "@api/orders", "src/client.ts"),           # 대상에 `*`가 없으면 적힌 파일 하나다
    ('"@api": ["./src/client"]', "@api", "src/client.ts"),
    ('"#/*/api": ["./src/*/client"]', "#/shop/api", "src/shop/client.ts"),
])
def test_the_star_is_filled_only_where_it_is_written(tmp_path, paths, module, file):
    wrong = {} if file == "src/client/orders.ts" else {"src/client/orders.ts": _other("https://wrong.com")}
    call = _call(tmp_path, {"tsconfig.json": f'{{ "compilerOptions": {{ "paths": {{ {paths} }} }} }}', **wrong, file: CLIENT,
                            "src/use.ts": f'import {{ api }} from "{module}"\napi.get("/a")'})
    assert call.address.value == "https://api.shop.com/a"


NODE = 'const axios = require("axios")\nconst a = axios.create({ baseURL: "https://a.com" }), b = axios.create({ baseURL: "https://b.com" })\n'


@pytest.mark.parametrize("exported, value", [
    ("exports.api = a", "https://a.com/x"),
    ("exports.api = a; module.exports = { api: b }", "https://b.com/x"),      # 통째로 바꾸면 앞에 담은 것은 쓰이지 않는다
    ("module.exports = { api: a }; exports.api = b", "https://a.com/x"),      # `exports`는 이제 바뀌기 전의 객체다
    ("module.exports = { api: a }; module.exports.api = b", "https://b.com/x"),
    ("module.exports = { api: a, api: b }", "https://b.com/x"),
    ("exports.api = a; module.exports = { other: b }", None),
    ("exports.api = a; if (ok) { exports.api = b }", None),
    ("module.exports = { api: a }; if (ok) { module.exports.api = b }", None),      # 처음 것으로 돌아가지 않는다
    ("module.exports = { api: a }; module.exports.api = a; module.exports.api = b", None),
    ("if (ok) { module.exports = { api: a } }", None),
    ("module.exports = { api: a, ...rest }", None),
    ("module.exports = { api: a }\nif (ok) module.exports.api = b", None),           # 중괄호가 없는 조건
    ("module.exports = { api: a }\nif (ok) {} else module.exports.api = b", None),
    ("module.exports = { api: a }\nok && (module.exports.api = b)", None),
    ("if (ok) module.exports = { api: a }", None),
    ("module.exports = { api: a }\nObject.assign(module.exports, rest)", None),
    ("setup()\nmodule.exports = { api: a }", "https://a.com/x"),
])
def test_commonjs_uses_what_is_exported_at_the_end(tmp_path, exported, value):
    call = _call(tmp_path, {"api.js": NODE + exported, "use.js": 'const { api } = require("./api")\napi.get("/x")'})
    assert call.address.value == (value or "${api.baseURL}/x")


@pytest.mark.parametrize("order", [("./f2", "./real"), ("./real", "./f2")])
def test_a_long_way_does_not_block_a_short_one(tmp_path, order):
    files = {f"f{n}.ts": f'export * from "./f{n + 1}"' for n in range(2, 6)} | {"f6.ts": 'export * from "./real"', "real.ts": 'export const BASE = "/real"'}
    index = "\n".join(f'export * from "{name}"' for name in order)
    assert _call(tmp_path, {**files, "index.ts": index, "use.ts": 'import { BASE } from "./index"\nfetch(BASE)'}).address.value == "/real"


def test_files_that_reexport_each_other_finish_quickly(tmp_path):
    everyone = "\n".join(f'export * from "./m{n}"' for n in range(40))
    started = time.perf_counter()
    call = _call(tmp_path, {**{f"m{n}.ts": everyone for n in range(40)}, "use.ts": 'import { api } from "./m0"\napi.get("/a")'})
    assert call.reason == "imported_client" and time.perf_counter() - started < 5


def test_following_stops_after_five_files(tmp_path):
    files = {f"f{n}.ts": f'export * from "./f{n + 1}"' for n in range(6)} | {"f6.ts": 'export const BASE = "/deep"'}
    far, near = _calls(tmp_path, {**files, "use.ts": 'import { BASE } from "./f1"\nimport { BASE as NEAR } from "./f2"\nfetch(BASE); fetch(NEAR)'})
    assert far.address.value == "${BASE}" and far.origins[0].kind == IMPORT
    assert near.address.value == "/deep"


@pytest.mark.parametrize("made", ["new Map()", "new URLSearchParams(x)", "express()", "express.Router()"])
def test_an_imported_object_that_sends_no_request_is_left_out(tmp_path, made):
    assert _calls(tmp_path, {"box.ts": f"export const box = {made}", "use.ts": 'import { box } from "./box"\nbox.get("/a")'}) == []


def test_calling_an_imported_function_is_not_a_request(tmp_path):
    assert _calls(tmp_path, {"util.ts": "export function show(x) { return x }", "use.ts": 'import { show } from "./util"\nimport { useState } from "react"\nshow("/a"); useState("/b")'}) == []


def test_a_shared_address_set_in_another_file_only_leaves_a_clue(tmp_path):
    """`main.ts`가 요청보다 먼저 실행되는지 알 수 없다. 같은 출처로 간다고도 하지 않고, 정한 자리를 남긴다."""
    call = _call(tmp_path, {"main.ts": AXIOS + 'axios.defaults.baseURL = "https://api.shop.com"', "use.ts": AXIOS + 'axios.get("/a")'})
    assert call.address.value == "${axios.baseURL}/a"
    assert [(origin.path, origin.line, origin.reason) for origin in call.origins] == [("main.ts", 2, "order")]


@pytest.mark.parametrize("use, value, places", [
    ('axios.defaults.baseURL = "/local"\naxios.get("/a")', "/local/a", [(None, 3)]),      # 방금 정했으니 앞서 무엇이었든 이것을 쓴다
    ('axios.defaults.baseURL = "/local"\nsetup()\naxios.get("/a")', "${axios.baseURL}/a", [(None, 3), ("main.ts", 2)]),
    ('axios.defaults.baseURL = "/local"\nexport const load = () => axios.get("/a")', "${axios.baseURL}/a", [(None, 3), ("main.ts", 2)]),
])
def test_both_places_that_set_the_address_are_kept(tmp_path, use, value, places):
    call = _call(tmp_path, {"main.ts": AXIOS + 'axios.defaults.baseURL = "/main"', "use.ts": AXIOS + 'import "./main"\n' + use})
    assert call.address.value == value
    assert [(origin.path, origin.line) for origin in call.origins] == places


def test_a_hook_in_another_file_keeps_the_address_open(tmp_path):
    call = _call(tmp_path, {"main.ts": AXIOS + 'axios.interceptors.request.use((c) => { c.url = "/x"; return c })', "use.ts": AXIOS + 'axios.get("/a")'})
    assert not call.address.complete and [(origin.path, origin.reason) for origin in call.origins] == [("main.ts", "rewritten")]


@pytest.mark.parametrize("main, use", [
    ('axios.defaults.baseURL = "/x"; axios.defaults.baseURL = "/y"', 'axios.get("/a")'),
    ('axios.defaults.baseURL = "/x"', 'const api = axios.create({ timeout: 1 }); api.get("/a")'),       # 만들기 전에 정했는지 모른다
])
def test_an_uncertain_shared_address_from_another_file_is_left_open(tmp_path, main, use):
    call = _call(tmp_path, {"main.ts": AXIOS + main, "use.ts": AXIOS + use})
    assert call.address.kind == "unresolved" and call.address.value.endswith(".baseURL}/a")


def test_secrets_found_in_another_file_never_reach_the_result(tmp_path):
    call = _call(tmp_path, {"api.ts": AXIOS + 'export const api = axios.create({ baseURL: "https://user:hunter2@api.shop.com?k=hunter2" })',
                            "use.ts": 'import { api } from "./api"\napi.get("/a")'})
    assert call.address.value.startswith("https://api.shop.com") and "hunter2" not in repr(call)


def test_only_the_listed_files_are_opened():
    opened = []
    project = Project({"src/a.ts"}, lambda name: opened.append(name))
    assert project.resolve("src/use.ts", "./b") is None and project.resolve("src/use.ts", "../../etc/passwd") is None
    assert project.find("src/use.ts", "./a", "x") is None
    assert set(opened) == {"tsconfig.json", "tsconfig.app.json", "jsconfig.json", "src/a.ts"}
