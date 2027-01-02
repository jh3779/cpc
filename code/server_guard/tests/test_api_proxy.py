"""Vite의 개발용 중계 설정을 읽는지, 읽지 못한 것을 숨기지 않는지(#417 B-05 작업 5)."""
from __future__ import annotations

import time

import pytest

from server_guard.api_address import ABSOLUTE, UNRESOLVED, Address
from server_guard.api_evidence import find_api_calls
from server_guard.api_origin import ENV
from server_guard.api_proxy import DEV, PREVIEW, ProxyRule, find_proxies


def _config(proxy: str) -> str:
    return f"export default defineConfig({{\n  server: {{ port: 5173, proxy: {proxy} }},\n}})\n"


def _rule(proxy: str) -> ProxyRule:
    found = find_proxies(_config(proxy))
    assert found.complete
    (rule,) = found.rules
    return rule


@pytest.mark.parametrize("proxy", [
    "{ '/api': 'http://127.0.0.1:8000' }",
    "{ '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } }",
    "{ /* 설명: '/old' */ \"/api\": { ws: true, target: `http://127.0.0.1:8000` } }",
])
def test_a_rule_is_read_as_a_development_setting(proxy):
    rule = _rule(proxy)
    assert (rule.match, rule.pattern, rule.used_in, rule.line) == ("/api", False, DEV, 2)
    assert rule.target == Address(ABSOLUTE, "http://127.0.0.1:8000", True) and rule.target.local
    assert (rule.rewrite, rule.notes) == (None, ())


@pytest.mark.parametrize("rewrite", [
    "rewrite: (path) => path.replace(/^\\/api/, '')",
    "rewrite: path => path.replace(/^\\/api/, \"\")",
    "rewrite: (path: string) => path.replace(/^\\/api/, '')",
])
def test_a_rewrite_rule_is_kept(rewrite):
    assert _rule(f"{{ '/api': {{ target: 'http://localhost:1', {rewrite} }} }}").rewrite == ("^/api", "")


@pytest.mark.parametrize("option, note", [
    ("rewrite: (path) => fix(path)", "rewrite_unread"),
    ("rewrite(path) { return path }", "rewrite_unread"),
    ("bypass: (req) => req.url", "bypass"),
    ("bypass(req) { return req.url }", "bypass"),
    ("...shared", "options_unread"),
])
def test_an_option_that_changes_the_route_is_noted(option, note):
    rule = _rule(f"{{ '/api': {{ target: 'http://localhost:1', {option} }} }}")
    assert rule.notes == (note,) and rule.rewrite is None


def test_a_key_starting_with_a_caret_is_a_pattern():
    rule = _rule("{ '^/v\\\\d+/.*': 'http://localhost:1' }")
    assert (rule.match, rule.pattern) == ("^/v\\d+/.*", True)


@pytest.mark.parametrize("value, fallback", [
    ("env.VITE_API_URL", None),
    ("{ target: env.VITE_API_URL || 'http://localhost:8000' }", Address(ABSOLUTE, "http://localhost:8000", True)),
    ("{ target: process.env.VITE_API_URL ?? 'http://localhost:8000' }", Address(ABSOLUTE, "http://localhost:8000", True)),
])
def test_a_target_from_the_environment_is_not_settled(value, fallback):
    text = ("export default defineConfig(({ mode }) => {\n  const env = loadEnv(mode, process.cwd(), '')\n"
            f"  return {{ server: {{ proxy: {{ '/api': {value} }} }} }}\n}})")
    (rule,) = find_proxies(text).rules
    assert rule.target == Address(UNRESOLVED, "${target}", False) and not rule.target.local
    assert [(origin.kind, origin.key, origin.fallback) for origin in rule.origins] == [(ENV, "VITE_API_URL", fallback)]


def test_rules_kept_in_a_variable_are_used_where_they_are_named():
    found = find_proxies("const rules = { '/api': 'http://localhost:1' }\nexport default { server: { proxy: rules }, preview: { proxy: rules } }")
    assert found.complete and [(rule.match, rule.used_in) for rule in found.rules] == [("/api", DEV), ("/api", PREVIEW)]


@pytest.mark.parametrize("text, known", [
    (_config("isDev ? { '/a': 'http://localhost:1' } : undefined"), []),
    (_config("{ ...shared, '/a': 'http://localhost:1' }"), ["/a"]),
    (_config("{ [PREFIX]: 'http://localhost:1' }"), []),
    (_config("rules"), []),
    ("import { rules } from './rules'\nexport default { server: { proxy: rules } }", []),
    ("export default { server: { ...common } }", []),
    ("export default ({ command }) => { if (command === 'serve') { return { server: { proxy: { '/a': 'http://localhost:1' } } } } return {} }", ["/a"]),
    ("export default makeConfig()", []),
    (_config("{ '/a': 'http://localhost:1', '/b\tc': 'http://localhost:2' }"), ["/a"]),       # 결과에 적을 수 없는 이름
    ("export default { server: { 'proxy': isDev && {} } }", []),
])
def test_a_setting_that_cannot_be_read_is_not_hidden(text, known):
    found = find_proxies(text)
    assert not found.complete and [rule.match for rule in found.rules] == known


@pytest.mark.parametrize("text", [
    "export default { 'server': { 'proxy': RULES } }",
    "const config = { server: { proxy: RULES } }\nexport default config",
    "const config = defineConfig({ server: { proxy: RULES } })\nexport default config",
    "export default defineConfig(({ mode }) => ({ server: { proxy: RULES } }))",
    "export default defineConfig(async ({ mode }) => { const a = () => { return 1 }\n return { server: { proxy: RULES } } })",
    "export default function (env) { return { server: { proxy: RULES } } }",
    "export default { server: { proxy: RULES } } satisfies UserConfig",
    "export default mergeConfig(base({}), { server: { proxy: RULES } })",
    "module.exports = { server: { proxy: RULES } }",
])
def test_the_exported_config_is_found_in_its_usual_shapes(text):
    found = find_proxies(text.replace("RULES", "{ '/a': 'http://localhost:1' }"))
    assert [rule.match for rule in found.rules] == ["/a"] and found.complete is ("base(" not in text)


@pytest.mark.parametrize("text", [
    "const old = { server: { proxy: { '/a': 'http://localhost:1' } } }\nexport default {}",
    "export default { test: { server: { proxy: { '/a': 'http://localhost:1' } } } }",
])
def test_a_proxy_vite_does_not_use_is_not_recorded(text):
    assert find_proxies(text).rules == ()


@pytest.mark.parametrize("flag", ["i", "g"])
def test_a_rewrite_with_a_flag_is_not_written_as_a_plain_one(flag):
    rule = _rule(f"{{ '/api': {{ target: 'http://localhost:1', rewrite: (path) => path.replace(/^\\/API/{flag}, '') }} }}")
    assert rule.rewrite is None and rule.notes == ("rewrite_unread",)


@pytest.mark.parametrize("text", ["", "export default { plugins: [react()] }", "// server: { proxy: { '/a': 'http://localhost:1' } }\nexport default {}"])
def test_a_config_without_a_proxy_has_no_rules(text):
    assert find_proxies(text).rules == () and find_proxies(text).complete


def test_a_secret_in_the_target_never_reaches_the_result():
    rule = _rule("{ '/api': { target: 'https://user:hunter2@api.shop.com?key=hunter2', headers: { auth: 'hunter2' } } }")
    assert rule.target.value == "https://api.shop.com" and "hunter2" not in repr(rule)


@pytest.mark.parametrize("url, local", [
    ("http://localhost:8000/a", True), ("http://127.0.0.1/a", True), ("http://0.0.0.0:1/a", True), ("http://[::1]:1/a", True),
    ("//api.localhost/a", True), ("https://localhost.shop.com/a", False), ("https://my-localhost/a", False), ("https://api.shop.com/localhost", False), ("/localhost", False),
])
def test_only_this_computer_counts_as_local(url, local):
    (call,) = find_api_calls(f'fetch("{url}")')
    assert call.address.local is local


@pytest.mark.parametrize("text", [
    _config("{" + "'/a': 'http://localhost:1'," * 700 + "}"),
    "export default { " + "server: { " * 1_900,
    "export default { " + "server: { proxy: { a: " * 840 + "}}" * 840 + "}",
    "export default " + "() => " * 3_000 + "({})",
], ids=["many", "unclosed", "nested", "functions"])
def test_reading_a_full_size_config_stays_quick(text):
    started = time.perf_counter()
    find_proxies(text)
    assert time.perf_counter() - started < 5
