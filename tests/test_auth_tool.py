"""Portal networking works locally and through published container ports."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest

from mass_assistant.tools import auth_tool


@pytest.fixture
def portal(monkeypatch, tmp_path):
    for name in ("AUTH_PORTAL_HOST", "AUTH_PORTAL_PORT", "AUTH_PORTAL_PUBLIC_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(auth_tool, "_portal_process", None)
    monkeypatch.setattr(auth_tool, "_portal_port", None)
    monkeypatch.setattr(auth_tool, "__file__", str(tmp_path / "mass_assistant" / "tools" / "auth_tool.py"))
    process = MagicMock()
    process.poll.return_value = None
    spawn = MagicMock(return_value=process)
    monkeypatch.setattr(auth_tool.subprocess, "Popen", spawn)
    health = MagicMock()
    health.return_value.__enter__.return_value.status = 200
    monkeypatch.setattr(auth_tool.urllib.request, "urlopen", health)
    listener = MagicMock()
    listener.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 43210)
    monkeypatch.setattr(auth_tool.socket, "socket", listener)
    browser = MagicMock()
    monkeypatch.setattr(auth_tool.webbrowser, "open", browser)
    login = MagicMock(return_value="opaque/token+with&symbols")
    monkeypatch.setattr(auth_tool, "create_login_request", login)
    return SimpleNamespace(spawn=spawn, process=process, health=health, listener=listener, browser=browser, login=login)


def test_default_portal_uses_dynamic_loopback_port_and_opens_browser(portal):
    runtime = SimpleNamespace(config={"configurable": {"thread_id": "local-thread"}})
    result = auth_tool.AUTH_TOOL.func(runtime=runtime)
    portal.listener.return_value.__enter__.return_value.bind.assert_called_once_with(("127.0.0.1", 0))
    command = portal.spawn.call_args.args[0]
    assert command[command.index("--server.address") + 1] == "127.0.0.1"
    assert command[command.index("--server.port") + 1] == "43210"
    portal.health.assert_called_once_with("http://127.0.0.1:43210/_stcore/health", timeout=0.2)
    portal.login.assert_called_once_with("local-thread")
    url = portal.browser.call_args.args[0]
    assert url in result
    assert urlsplit(url).netloc == "127.0.0.1:43210"
    assert parse_qs(urlsplit(url).query) == {"request": ["opaque/token+with&symbols"]}
    assert auth_tool._ensure_portal() == 43210
    portal.spawn.assert_called_once()


def test_container_portal_binds_fixed_port_and_returns_public_url(portal, monkeypatch):
    monkeypatch.setenv("AUTH_PORTAL_HOST", "0.0.0.0")
    monkeypatch.setenv("AUTH_PORTAL_PORT", "8501")
    monkeypatch.setenv("AUTH_PORTAL_PUBLIC_URL", "http://127.0.0.1:18501/")
    runtime = SimpleNamespace(config={"configurable": {"thread_id": "container-thread"}})
    result = auth_tool.AUTH_TOOL.func(runtime=runtime)
    command = portal.spawn.call_args.args[0]
    assert command[command.index("--server.address") + 1] == "0.0.0.0"
    assert command[command.index("--server.port") + 1] == "8501"
    portal.listener.assert_not_called()
    portal.health.assert_called_once_with("http://127.0.0.1:8501/_stcore/health", timeout=0.2)
    portal.login.assert_called_once_with("container-thread")
    assert "http://127.0.0.1:18501/?request=opaque%2Ftoken%2Bwith%26symbols" in result
    portal.browser.assert_not_called()


@pytest.mark.parametrize("name,value", [
    ("AUTH_PORTAL_HOST", "external.example.test"),
    ("AUTH_PORTAL_PORT", "0"),
    ("AUTH_PORTAL_PORT", "65536"),
    ("AUTH_PORTAL_PORT", "invalid"),
    ("AUTH_PORTAL_PUBLIC_URL", "file:///tmp/portal"),
    ("AUTH_PORTAL_PUBLIC_URL", "http://127.0.0.1:bad"),
    ("AUTH_PORTAL_PUBLIC_URL", "http://user:password@localhost:8501"),
    ("AUTH_PORTAL_PUBLIC_URL", "http://localhost:8501/?request=existing"),
    ("AUTH_PORTAL_PUBLIC_URL", "http://localhost:8501/other-path"),
    ("AUTH_PORTAL_PUBLIC_URL", "http://localhost:8501/#fragment"),
])
def test_invalid_portal_settings_do_not_launch_or_create_login(portal, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        auth_tool._portal_settings()
    runtime = SimpleNamespace(config={"configurable": {"thread_id": "invalid-config-thread"}})
    assert "portal is unavailable" in auth_tool.AUTH_TOOL.func(runtime=runtime)
    portal.spawn.assert_not_called()
    portal.login.assert_not_called()
    portal.browser.assert_not_called()
