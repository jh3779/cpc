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
