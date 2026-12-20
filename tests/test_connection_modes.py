"""Connection mode lifecycle and hard cloud boundaries; entirely offline."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.noma_connect.api import NomaClient, NomaApiError
from custom_components.noma_connect.iq.api import AylaTransport, NomaError
from custom_components.noma_connect.iq.model import DeviceState
from custom_components.noma_connect.protocol import NomaDevice
from custom_components.noma_connect.coordinator import NomaCoordinator
from custom_components.noma_connect.iq.coordinator import NomaIQDataUpdateCoordinator


def entry(mode):
    return SimpleNamespace(
        entry_id="test",
        options={"connection_mode": mode},
        data={"email": "test@example.invalid", "password": "test-only"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "local_only"])
@pytest.mark.parametrize("discovery_fails", [False, True])
async def test_christmas_discovery_once_per_load_then_enforces_mode(
    monkeypatch, mode, discovery_fails
):
    import custom_components.noma_connect as integration

    client = NomaClient(None, "", "")
    client.async_start_mqtt = AsyncMock()

    async def discovery():
        assert client.rest.cloud_allowed
        if discovery_fails:
            raise NomaApiError("test discovery outage")

    c = SimpleNamespace(
        async_set_updated_data=Mock(),
        data={},
        async_restore_local=AsyncMock(return_value=True),
        async_config_entry_first_refresh=AsyncMock(side_effect=discovery),
    )
    monkeypatch.setattr(integration, "async_get_clientsession", lambda *_: None)
    monkeypatch.setattr(integration, "NomaClient", lambda *_: client)
    monkeypatch.setattr(integration, "NomaCoordinator", lambda *_: c)
    for _ in range(2):  # both initial setup and a later integration load discover
        client.rest.cloud_allowed = True
        assert await integration.setup_christmas(None, entry(mode)) is c
    assert c.async_config_entry_first_refresh.await_count == 2
    assert client.rest.cloud_allowed is True
    assert c.initial_discovery is False
    if discovery_fails:
        assert c.startup_discovery_failed
    assert client.async_start_mqtt.await_count == (2 if mode == "auto" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "local_only"])
@pytest.mark.parametrize("discovery_fails", [False, True])
async def test_iq_discovers_with_cache_and_closes_cloud_after_load(
    monkeypatch, mode, discovery_fails
):
    from custom_components.noma_connect.iq import setup

    transport = AylaTransport(SimpleNamespace(async_sign_in=AsyncMock()))
    transport.authenticate = AsyncMock()

    async def discovery():
        assert transport.cloud_allowed
        if discovery_fails:
            raise NomaError("test discovery outage")

    c = SimpleNamespace(
        async_restore_local=AsyncMock(return_value=True),
        async_config_entry_first_refresh=AsyncMock(side_effect=discovery),
        data={},
        _async_update_data=AsyncMock(return_value={}),
        async_set_updated_data=Mock(),
    )
    monkeypatch.setattr(setup, "make_transport", lambda *_: transport)
    monkeypatch.setattr(setup, "NomaIQDataUpdateCoordinator", lambda *_: c)
    assert await setup.setup_coordinator(None, entry(mode)) is c
    transport.authenticate.assert_awaited_once()
    c.async_config_entry_first_refresh.assert_awaited_once()
    assert transport.cloud_allowed is (mode == "auto")
    assert c.initial_discovery is False
    if discovery_fails:
        assert c.startup_discovery_failed
    if mode == "local_only":
        with pytest.raises(NomaError, match="disabled"):
            await transport.request("GET", "devices.json")
        assert not c.cloud_available


@pytest.mark.asyncio
async def test_christmas_local_only_never_falls_back_after_lan_loss():
    client = NomaClient(None, "", "")
    client.local_only = True
    client.local = SimpleNamespace(async_send=AsyncMock(return_value=False))
    client._mqtt = SimpleNamespace(publish=Mock())
    with pytest.raises(NomaApiError, match="fallback is disabled"):
        await client._async_send_paced(NomaDevice("001122334455"), b"offline-test")
    client._mqtt.publish.assert_not_called()


@pytest.mark.asyncio
async def test_iq_local_only_never_posts_when_lan_is_missing():
    api = SimpleNamespace(async_request=AsyncMock(), async_sign_in=AsyncMock())
    transport = AylaTransport(api)
    transport.cloud_allowed = False
    device = DeviceState(
        "TEST",
        "a19-edison",
        "Test",
        {"power": {"value": 0, "base_type": "integer", "read_only": False}},
        online=True,
    )
    with pytest.raises(NomaError, match="disabled"):
        await transport.write(device, [("power", 1)])
    api.async_request.assert_not_called()
    api.async_sign_in.assert_not_called()
    assert device.value("power") == 0


@pytest.mark.asyncio
async def test_local_only_periodic_polls_refresh_snapshot_without_mqtt():
    device = NomaDevice("001122334455", is_hub=True)
    refreshed = {device.key: device}
    christmas = object.__new__(NomaCoordinator)
    christmas.entry = entry("local_only")
    christmas.initial_discovery = False
    christmas.cloud_retry_after = 0
    christmas.startup_source = "local_cache"
    christmas.cache = None
    christmas.ensure_local = AsyncMock()
    christmas._async_load_assumed_state = AsyncMock()
    christmas._apply_assumed_state = Mock()
    christmas.client = SimpleNamespace(
        devices={device.key: device},
        async_refresh_devices=AsyncMock(return_value=refreshed),
        request_all_status=Mock(),
        local=None,
        _mqtt=None,
        local_only=True,
        async_start_mqtt=AsyncMock(),
    )
    assert await christmas._async_update_data() == refreshed
    christmas.client.async_refresh_devices.assert_awaited_once()
    christmas.client.async_start_mqtt.assert_not_called()

    iq = object.__new__(NomaIQDataUpdateCoordinator)
    iq.entry = entry("local_only")
    iq.initial_discovery = False
    iq.ensure_local = AsyncMock()
    iq.local = None
    iq.data = {"TEST": DeviceState("TEST", "a19-edison", "Test", online=True)}
    iq.transport = SimpleNamespace(authenticate=AsyncMock(), devices=AsyncMock())
    result = await iq._async_update_data()
    assert not result["TEST"].online
    iq.transport.authenticate.assert_not_called()
    iq.transport.devices.assert_not_called()


@pytest.mark.asyncio
async def test_iq_local_only_still_uses_connected_lan():
    transport = AylaTransport(SimpleNamespace(async_request=AsyncMock()))
    transport.cloud_allowed = False
    transport.local = SimpleNamespace(
        connected=lambda _: True, supports=lambda *_: True, write=AsyncMock()
    )
    device = DeviceState(
        "TEST",
        "a19-edison",
        "Test",
        {"power": {"value": 0, "base_type": "integer", "read_only": False}},
        online=True,
    )
    await transport.write(device, [("power", 1)])
    transport.local.write.assert_awaited_once_with(device, [("power", 1)])
    transport.api.async_request.assert_not_called()


@pytest.mark.asyncio
async def test_christmas_initial_discovery_failure_is_reported_with_cached_lan():
    from homeassistant.helpers.update_coordinator import UpdateFailed

    c = object.__new__(NomaCoordinator)
    c.entry = entry("local_only")
    c.initial_discovery = True
    c.ensure_local = AsyncMock()
    c.cache = None
    c.client = SimpleNamespace(
        local=SimpleNamespace(connected=lambda _: True),
        devices={},
        async_refresh_devices=AsyncMock(side_effect=NomaApiError("outage")),
    )
    with pytest.raises(UpdateFailed, match="discovery"):
        await c._async_update_data()


@pytest.mark.asyncio
async def test_auto_healthy_lan_poll_still_refreshes_searchlist():
    """Healthy LAN must not skip the Auto snapshot poll.

    Gen 1 snapshot fields and unverifiable hub colour sync from searchlist.
    """
    device = NomaDevice("001122334455", name="Test hub", is_hub=True, online=True)
    refreshed = {device.key: device}
    c = object.__new__(NomaCoordinator)
    c.entry = entry("auto")
    c.initial_discovery = False
    c.cloud_retry_after = 0
    c.startup_source = "cloud"
    c.cache = type("Cache", (), {"fresh": lambda self: True, "save": AsyncMock()})()
    c.ensure_local = AsyncMock()
    c._async_load_assumed_state = AsyncMock()
    c._apply_assumed_state = Mock()
    c.client = SimpleNamespace(
        local=SimpleNamespace(connected=lambda _mac: True),
        devices={device.key: device},
        _endpoint_macs=lambda: [device.mac],
        _mqtt=object(),
        async_refresh_devices=AsyncMock(return_value=refreshed),
        request_all_status=Mock(),
    )

    assert await c._async_update_data() == refreshed
    c.client.async_refresh_devices.assert_awaited_once()
    c.client.request_all_status.assert_called_once()
    c.cache.save.assert_awaited()


@pytest.mark.asyncio
async def test_auto_cloud_cooldown_keeps_lan_state_without_searchlist():
    device = NomaDevice("001122334455", is_hub=True)
    c = object.__new__(NomaCoordinator)
    c.entry = entry("auto")
    c.initial_discovery = False
    c.cloud_retry_after = __import__("time").monotonic() + 900
    c.client = SimpleNamespace(
        local=SimpleNamespace(connected=lambda _mac: True),
        devices={device.key: device},
        async_refresh_devices=AsyncMock(),
    )

    assert await c._async_update_data() == c.client.devices
    c.client.async_refresh_devices.assert_not_called()
