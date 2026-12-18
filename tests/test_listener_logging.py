"""Listener diagnostics expose causes without copying private exception text."""
import errno
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from homeassistant.exceptions import HomeAssistantError
from custom_components.noma_connect.coordinator import NomaCoordinator
from custom_components.noma_connect.local import ChristmasLocal
from custom_components.noma_connect import local_network


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,stage,expected", [
    (OSError(errno.EADDRINUSE, "private 192.0.2.33 token=secret"), "listener", "TCP port 8080 is already in use"),
    (OSError(errno.EADDRNOTAVAIL, "private 192.0.2.33"), "listener", "not assigned to this host"),
    (ValueError("private 192.0.2.33"), "callback", "invalid or unsupported LAN callback address"),
    (ValueError("private secret"), "listener", "incompatible shared listener configuration"),
    (HomeAssistantError("private secret"), "callback", "could not resolve"),
])
@pytest.mark.parametrize("local_only", [False, True])
async def test_safe_listener_warnings(monkeypatch, caplog, failure, stage, expected, local_only):
    caplog.set_level(logging.WARNING)
    c = object.__new__(NomaCoordinator)
    c.entry = SimpleNamespace(options={"connection_mode": "local_only" if local_only else "auto"})
    c.local_task = SimpleNamespace(done=lambda: False)
    c.hass = None
    c.client = SimpleNamespace(local=None)
    callback = AsyncMock(return_value="192.0.2.33")
    acquire = AsyncMock()
    (callback if stage == "callback" else acquire).side_effect = failure
    monkeypatch.setattr(local_network, "async_callback_host", callback)
    monkeypatch.setattr(ChristmasLocal, "acquire", acquire)
    await c.ensure_local()
    assert expected in caplog.text
    assert f"stage={stage}" in caplog.text
    assert "192.0.2.33" not in caplog.text
    assert "secret" not in caplog.text
    assert "private" not in caplog.text
    assert c.client.local is None
    if local_only:
        assert "cloud control disabled" in caplog.text
        assert "using cloud fallback" not in caplog.text
    else:
        assert "using cloud fallback and retrying" in caplog.text
