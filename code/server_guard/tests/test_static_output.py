"""`output_path`: 적힌 폴더는 확정, 도구의 기본 폴더를 짐작한 것은 후보, 모르는 것은 이유와 함께 unknown."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.build_rules import detect_build
from server_guard.static_output import find_static_output


def _find(root: Path, files: dict[str, str], service_path: str = ".") -> dict:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    root = root.resolve()
    return find_static_output(root, detect_build(root)["fields"]["build_command"], service_path)


def _package(build: str = "vite build", **more) -> str:
    return json.dumps({"scripts": {"build": build, **more.pop("scripts", {})}, "devDependencies": {"vite": "^5", **more.pop("packages", {})}, **more}, indent=1)


def _vite(tmp_path: Path, config: str, build: str = "vite build", name: str = "vite.config.js", service_path: str = ".") -> dict:
    return _find(tmp_path, {"package.json": _package(build), name: config}, service_path)["field"]


def _seen(field: dict) -> tuple:
    return field["status"], field["value"] or [option["value"] for option in field["candidates"]], field["reason"]


def _rows(field: dict) -> list[tuple]:
    proofs = [*field["evidence"], *(proof for option in field["candidates"] for proof in option["evidence"])]
    return [(proof["path"], proof["line_start"], proof["type"], proof["key"]) for proof in proofs]


DEFAULT = ("candidate", ["dist"], "default_output_path")


# ---- Vite 설정에 적힌 값 ----

@pytest.mark.parametrize("config", [
    'export default {\n build: { outDir: "out" } }',
    "export default defineConfig({\n build: { minify: true, outDir: './out/', }, // 끝\n});",
    "export default defineConfig(({ mode }) => ({\n build: { 'outDir': 'out' },\n}))",
    "module.exports = {\n build: { outDir: `out` } };",
    "export default { configResolved(a) { return { b: 1 } },\n build: { lib: false, outDir: 'out' } }",
    "export default defineConfig({ plugins: [react({ a: 1 })], server: { proxy: { '/api': 'http://x' } },\n build: { /* outDir: 'old' */ outDir: 'out' } })"])
def test_a_written_folder_is_confirmed(tmp_path, config):
    field = _vite(tmp_path, config)
    assert _seen(field) == ("confirmed", "out", None) and _rows(field) == [("vite.config.js", 2, "build_setting", "build.outDir")]


def test_the_folder_is_counted_from_the_root_that_the_settings_choose(tmp_path):
    field = _vite(tmp_path, "export default {\n root: 'web',\n build: { outDir: '../static' } }")
    assert _seen(field) == ("confirmed", "static", None)
    assert _rows(field) == [("vite.config.js", 3, "build_setting", "build.outDir"), ("vite.config.js", 2, "build_setting", "root")]
    assert _seen(_vite(tmp_path, "export default { root: 'web' }")) == ("candidate", ["web/dist"], "default_output_path")


@pytest.mark.parametrize("config", [
    "export default { build: { outDir: process.env.OUT || 'out' } }",
    "export default { build: { outDir: `out/${name}` } }",
    "export default { build: { outDir } }",
    "export default { build: { outDir: 'out', ...shared } }",
    "export default { build: { outDir: 'out' }, ...shared }",
    "export default { build: prod ? { outDir: 'a' } : { outDir: 'b' } }",
    "export default defineConfig(({ mode }) => { if (mode === 'x') return { build: { outDir: 'a' } }; return {} })",
    "export default mergeConfig(base, { build: { outDir: 'out' } })",
    "export default { build: shared }",
    "export default { build: { outDir: 'out' } || other }",
    "export default { build: { outDir: 'out' + suffix } }",
    "export default mergeConfig(base, { root: 'web' })",
    "export default { root: folder, build: { outDir: 'out' } }",
    "export default { build: { outDir: 'a\\tb' } }"])
def test_a_folder_that_depends_on_something_else_is_unknown(tmp_path, config):
    assert _seen(_vite(tmp_path, config)) == ("unknown", [], "dynamic_value")


def test_a_folder_name_may_have_spaces(tmp_path):
    assert _seen(_vite(tmp_path, "export default { root: 'my web', build: { outDir: 'my folder' } }")) == ("confirmed", "my web/my folder", None)
    assert _seen(_vite(tmp_path, "export default {}", 'vite build --outDir "my folder"')) == ("confirmed", "my folder", None)


# ---- 짐작한 값 ----

@pytest.mark.parametrize("config", [
    "export default { plugins: [react()] }", "export default { build: { sourcemap: true } }", "export default { ...shared }",
    "export default defineConfig(() => { return { plugins: [] } })", "// build: { outDir: 'old' }\nexport default {}", "export default { a: \"outDir: 'x'\" }"])
def test_settings_without_a_folder_leave_the_default_as_a_guess(tmp_path, config):
    field = _vite(tmp_path, config)
    assert _seen(field) == DEFAULT and _rows(field) == [("package.json", 3, "build_command", "scripts.build")]


def test_no_settings_file_leaves_the_default_as_a_guess(tmp_path):
    assert _seen(_find(tmp_path, {"package.json": _package("tsc -b && vite build")})["field"]) == DEFAULT


def test_only_the_first_settings_file_counts(tmp_path):
    files = {"package.json": _package(), "vite.config.ts": "export default { build: { outDir: 'b' } }", "vite.config.js": "export default { build: { outDir: 'a' } }"}
    assert _find(tmp_path, files)["field"]["value"] == "a"


# ---- 명령 ----

@pytest.mark.parametrize("build", ["vite build --outDir out", "vite build --mode prod --outDir=./out --emptyOutDir", "NODE_ENV=production npx vite build --outDir out"])
def test_the_command_wins_over_the_settings(tmp_path, build):
    field = _vite(tmp_path, "export default { build: { outDir: 'other' } }", build)
    assert _seen(field) == ("confirmed", "out", None) and _rows(field) == [("package.json", 3, "build_command", "scripts.build")]


@pytest.mark.parametrize("build", [
    "vite build web", "vite build --config other.js", "vite build --ssr src/server.js", "vite build && vite build --outDir b", "vite build && mv dist ../public",
    "cd web && vite build", "vite build --outDir $OUT", "vite build | tee log", "npm run build:web", "run-p lint vite", "vite"])
def test_a_command_that_is_not_one_plain_build_is_unknown(tmp_path, build):
    assert _seen(_find(tmp_path, {"package.json": _package(build)})["field"]) == ("unknown", [], "dynamic_or_multi_step")


def test_a_later_script_that_moves_the_folder_is_seen(tmp_path):
    assert _find(tmp_path, {"package.json": _package(scripts={"postbuild": "mv dist ../public"})})["field"]["reason"] == "dynamic_or_multi_step"


@pytest.mark.parametrize("build, expected", [
    ("react-scripts build", ("candidate", ["build"], "default_output_path")), ("BUILD_PATH=./site react-scripts build", ("confirmed", "site", None)),
    ("cross-env CI=1 BUILD_PATH='site' react-scripts build", ("confirmed", "site", None))])
def test_create_react_app(tmp_path, build, expected):
    assert _seen(_find(tmp_path, {"package.json": _package(build)})["field"]) == expected


def test_a_build_written_only_in_docker(tmp_path):
    files = {"package.json": json.dumps({"devDependencies": {"vite": "5"}}), "Dockerfile": "FROM node:20\nCOPY . .\nRUN npx vite build --outDir out\n"}
    field = _find(tmp_path, files)["field"]
    assert _seen(field) == ("confirmed", "out", None) and _rows(field) == [("Dockerfile", 3, "build_command", "RUN")]


def test_builds_that_differ_by_how_they_are_called_are_candidates(tmp_path):
    files = {"package.json": _package(scripts={"build:web": "vite build --outDir web"}), "Dockerfile": "FROM node:20\nCOPY . .\nRUN npm run build:web\n"}
    assert _seen(_find(tmp_path, files)["field"]) == ("candidate", ["web", "dist"], "execution_condition_not_selected")


@pytest.mark.parametrize("script, expected", [
    ("vite build --outDir $OUT", ("candidate", ["dist"], "execution_condition_not_selected")), ("tsc", ("candidate", ["dist"], "execution_condition_not_selected"))])
def test_a_build_that_is_not_known_keeps_the_other_a_candidate(tmp_path, script, expected):
    files = {"package.json": _package(scripts={"build:web": script}), "Dockerfile": "FROM node:20\nCOPY . .\nRUN npm run build:web\n"}
    assert _seen(_find(tmp_path, files)["field"]) == expected


def test_an_unknown_build_is_not_hidden_by_one_that_makes_no_pages(tmp_path):
    files = {"package.json": _package("vite build $ARGS", scripts={"build:api": "tsc"}), "Dockerfile": "FROM node:20\nCOPY . .\nRUN npm run build:api\n"}
    assert _seen(_find(tmp_path, files)["field"]) == ("unknown", [], "dynamic_or_multi_step")


def test_a_tool_whose_build_was_not_found_is_not_called_no_static_build(tmp_path):
    files = {"package.json": json.dumps({"devDependencies": {"vite": "5"}}), "Dockerfile": "FROM node:20\nCOPY . .\nRUN ./prepare && npx vite build | tee log\n"}
    assert _seen(_find(tmp_path, files)["field"]) == ("unknown", [], "dynamic_or_multi_step")


@pytest.mark.parametrize("steps", ["RUN ./prepare\nRUN npm run build:web", "RUN npm run build:gone", "RUN npm run build:web -- --outDir /srv/www", "RUN npm run build -- --outDir web",
                                   "RUN npm run build -- --outDir build"])
def test_a_build_that_was_not_settled_leaves_the_folder_a_candidate(tmp_path, steps):
    """Docker가 무엇을 빌드하는지 모르면 `scripts.build`의 폴더를 확정하지 않는다."""
    files = {"package.json": _package("vite build --outDir preview", scripts={"build:web": "vite build --outDir web"}), "Dockerfile": f"FROM node:20\nCOPY . .\n{steps}\n"}
    field = _find(tmp_path, files)["field"]
    assert field["status"] != "confirmed" and field["reason"] in ("execution_condition_not_selected", "dynamic_or_multi_step")


@pytest.mark.parametrize("command", ["npm --cache build run build", "yarn --cache-folder build build"])
def test_a_tool_option_is_not_an_argument_for_the_script(tmp_path, command):
    files = {"package.json": _package("vite build --outDir preview"), "Dockerfile": f"FROM node:20\nCOPY . .\nRUN {command}\n"}
    assert _seen(_find(tmp_path, files)["field"]) == ("confirmed", "preview", None)


@pytest.mark.parametrize("config", [
    "export { default } from './shared.js'", "import shared from './shared.js'\nexport default shared", "export default { ...shared }", "export default mergeConfig(shared, { plugins: [] })"])
def test_a_folder_given_to_the_command_is_not_confirmed_without_the_root(tmp_path, config):
    """설정을 읽지 못하면 `--outDir`의 기준 폴더(`root`)를 모른다."""
    assert _seen(_vite(tmp_path, config, "vite build --outDir out")) == ("candidate", ["out"], "dynamic_value")


# ---- 정적 웹이 아니거나 모르는 도구 ----

@pytest.mark.parametrize("files", [
    {}, {"index.html": ""}, {"package.json": _package("tsc")}, {"package.json": _package("rimraf dist && nest build")},
    {"package.json": _package(), "vite.config.js": "export default { build: { lib: { entry: 'a.js' } } }"},
    {"package.json": _package(), "vite.config.js": "export default { build: { ssr: true, outDir: 'out' } }"}])
def test_a_service_without_a_static_build(tmp_path, files):
    assert _seen(_find(tmp_path, files)["field"]) == ("unknown", [], "no_static_build")


@pytest.mark.parametrize("package", [_package("next build"), _package("astro build"), _package(packages={"@sveltejs/kit": "2"})])
def test_a_tool_that_is_not_supported_is_named_as_such(tmp_path, package):
    assert _seen(_find(tmp_path, {"package.json": package})["field"]) == ("unknown", [], "unsupported_command")


# ---- 저장소 밖과 읽지 못한 파일 ----

@pytest.mark.parametrize("written, service_path, expected", [
    ("../api/static", "web", ("confirmed", "../api/static", None)), ("../../x", "web", ("unknown", [], "outside_root")),
    ("../x", ".", ("unknown", [], "outside_root")), ("/srv/www", "web", ("unknown", [], "outside_root"))])
def test_a_folder_outside_the_repository_is_not_reported(tmp_path, written, service_path, expected):
    assert _seen(_vite(tmp_path, f"export default {{ build: {{ outDir: '{written}' }} }}", service_path=service_path)) == expected


@pytest.mark.parametrize("name", ["package.json", "vite.config.js"])
def test_a_file_that_was_not_read_gives_its_reason(tmp_path, name):
    found = _find(tmp_path, {"package.json": _package(), "vite.config.js": "export default {}", name: "/" * 20_001})
    assert found["field"]["reason"] == "too_large" and found["errors"] == [{"code": "too_large", "path": name}]


@pytest.mark.parametrize("exists", [True, False])
def test_a_linked_settings_file_is_not_opened(tmp_path, exists):
    if exists:
        (tmp_path / "real.js").write_text("export default { build: { outDir: 'out' } }")
    (tmp_path / "vite.config.js").symlink_to(tmp_path / "real.js")
    found = _find(tmp_path, {"package.json": _package()})
    assert found["field"]["status"] == "unknown" and [error["path"] for error in found["errors"]] == ["vite.config.js"]


@pytest.mark.parametrize("config", ["export default {", "export default { build: {", "export default }", "export default { a: 'x }", "{" * 5000, "export default " + "{a:" * 3000])
def test_broken_settings_do_not_raise(tmp_path, config):
    assert _vite(tmp_path, config)["status"] in ("candidate", "unknown")
