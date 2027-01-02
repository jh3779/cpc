"""다른 파일에서 가져온 객체와 값을 그 파일에서 이어 찾는지(#417 B-05 작업 6-2)."""
from __future__ import annotations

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


def test_a_shared_address_set_in_another_file_is_used(tmp_path):
    call = _call(tmp_path, {"main.ts": AXIOS + 'axios.defaults.baseURL = "https://api.shop.com"', "use.ts": AXIOS + 'axios.get("/a")'})
    assert call.address.value == "https://api.shop.com/a" and call.origins[0].path == "main.ts"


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
