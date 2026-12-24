import sys

import pytest


def test_public_service_does_not_transmit_analysis(monkeypatch, tmp_path):
    from server_guard.analyzer_llm import suggest_profile
    monkeypatch.setenv("SERVER_GUARD_WEB_AUTH", "github")
    calls = []
    result = suggest_profile(tmp_path, None, calls.append)
    assert result.status == "service_disabled" and not calls
    assert not result.files and not result.raw_response


@pytest.mark.parametrize("role", ["all", "approver"])
def test_service_rejects_demo_roles_before_credentials(monkeypatch, capsys, role):
    pytest.importorskip("mcp")
    from server_guard import mcp_server
    monkeypatch.setenv("SERVER_GUARD_WEB_PUBLIC_URL", "https://example.invalid")
    monkeypatch.setattr(sys, "argv", ["guard", "--role", role])
    monkeypatch.setattr(mcp_server, "GuardSession", lambda **_: pytest.fail("session created"))
    with pytest.raises(PermissionError):
        mcp_server.main()
    with pytest.raises(PermissionError):
        mcp_server.build_server(None, role)
    assert not capsys.readouterr().err


def test_service_cannot_load_demo_llm_credentials(monkeypatch):
    from server_guard import llm_arm
    monkeypatch.setenv("SERVER_GUARD_WEB_PUBLIC_URL", "https://example.invalid")
    with pytest.raises(PermissionError):
        llm_arm.load_key()
    with pytest.raises(PermissionError):
        llm_arm.Chat("placeholder", "mock")


@pytest.mark.parametrize("origin", ["http://localhost", "http://127.0.0.1", "https://LOCALHOST:443",
                                    "http://127.0.0.1:5173", "http://localhost/", "http://127.0.0.1:5173/", ""])
def test_local_url_alone_preserves_experiments(origin, monkeypatch, tmp_path):
    from server_guard import llm_arm, web_auth
    from server_guard.analyzer_rules import ProjectProfile
    from server_guard.analyzer_llm import suggest_profile
    monkeypatch.delenv(web_auth.ENV_AUTH, raising=False)
    monkeypatch.setenv(web_auth.ENV_PUBLIC_URL, origin)
    monkeypatch.setenv(llm_arm.KEY_ENV, "placeholder")
    assert not web_auth.restrict_demo_tools()
    assert llm_arm.load_key() == "placeholder"
    llm_arm.Chat("placeholder", "mock")
    assert suggest_profile(tmp_path, ProjectProfile("demo"), lambda *_: pytest.fail()).status != "service_disabled"


@pytest.mark.parametrize("origin", ["http://localhost", "http://127.0.0.1", "http://localhost/", "http://127.0.0.1:5173/"])
@pytest.mark.parametrize("role", ["all", "approver"])
def test_local_mcp_roles_remain_available(origin, role, monkeypatch):
    pytest.importorskip("mcp")
    from server_guard import mcp_server
    monkeypatch.delenv("SERVER_GUARD_WEB_AUTH", raising=False)
    monkeypatch.setenv("SERVER_GUARD_WEB_PUBLIC_URL", origin)
    assert mcp_server.build_server(mcp_server.GuardSession(), role)


@pytest.mark.parametrize("origin,mode", [
    ("http://localhost", "github"), ("http://localhost", "invalid"), ("https://example.invalid", ""),
    ("http://localhost/path/", ""), ("https://example.invalid/", ""), ("/", ""), ("http://localhost/", "github"),
    ("http://localhost.example.invalid", ""), ("http://127.0.0.1:99999", ""), ("http://localhost@site", ""),
])
def test_bad_or_nonlocal_configuration_fails_closed(origin, mode, monkeypatch):
    from server_guard import llm_arm, web_auth
    monkeypatch.setenv(web_auth.ENV_AUTH, mode)
    monkeypatch.setenv(web_auth.ENV_PUBLIC_URL, origin)
    assert web_auth.restrict_demo_tools()
    with pytest.raises(PermissionError):
        llm_arm.load_key()
