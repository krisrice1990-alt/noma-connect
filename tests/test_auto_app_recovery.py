"""Offline vendor-app handoff recovery; no real devices or cloud requests."""

import asyncio
import ipaddress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.noma_connect.api import NomaClient, NomaApiError
from custom_components.noma_connect.local import ChristmasLocal, APP_DISCOVERY_GRACE
from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame

HUB = "001122334455"
CHILD = "AABBCCDDEEFF"


def setup_client():
    c = NomaClient(None, "", "")
    hub = NomaDevice(HUB, is_hub=True, online=True)
    child = NomaDevice(CHILD, hub_mac=HUB, online=True, power=True, brightness=50)
    c.devices = {hub.key: hub, child.key: child}
    local = ChristmasLocal("192.168.90.2")
    local.clients.add(c)
    c.local = local
    local.endpoint_addresses[HUB] = "192.168.90.10"
    writer = SimpleNamespace(closed=False)
    writer.is_closing = lambda: writer.closed
    writer.close = lambda: setattr(writer, "closed", True)
    local.connections[HUB] = writer
    return c, local, child


def yield_to_app(local):
    local.app_discovery(ipaddress.IPv4Address("192.168.90.3").packed, "192.168.90.3")


@pytest.mark.asyncio
async def test_auto_yield_reasserts_subscriptions_and_verifies_via_cloud(monkeypatch):
    c, local, child = setup_client()
    c.hub_status_path.interval = 0
    c.request_all_status = Mock()
    sent = []

    def publish(endpoint, payload):
        opcode, _ = dexor_frame(payload[12:])
        sent.append(opcode)
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(c._apply_updates,
                [StateUpdate(CHILD, {"power": False})])

    c._mqtt = SimpleNamespace(connected=True, set_endpoints=Mock(), publish=publish)
    yield_to_app(local)
    assert not local.connected(HUB)
    await c._yield_task
    c._mqtt.set_endpoints.assert_called_once_with([HUB])
    c.request_all_status.assert_called_once()
    # Continued app broadcasts only extend grace, never poll every 3 s.
    yield_to_app(local)
    await asyncio.sleep(0)
    c._mqtt.set_endpoints.assert_called_once()
    c.request_all_status.assert_called_once()
    # Simulated user intent only: no network socket or real device.
    await c.async_control(child, lambda d: c.set_power(d, False))
    assert child.power is False
    assert 0xA6 in sent
    assert "power" not in child.assumed_fields


@pytest.mark.asyncio
async def test_disconnected_cloud_is_recovered_on_yield_without_watchdog_delay():
    c, local, _ = setup_client()
    c.request_all_status = Mock()
    c._mqtt = SimpleNamespace(connected=False, set_endpoints=Mock())
    async def recover():
        c._mqtt.connected = True
    c._async_connect_mqtt = AsyncMock(side_effect=recover)
    yield_to_app(local)
    await c._yield_task
    c._async_connect_mqtt.assert_awaited_once()
    c._mqtt.set_endpoints.assert_called_once()
    c.request_all_status.assert_called_once()


@pytest.mark.asyncio
async def test_local_only_yield_never_starts_cloud_recovery():
    c, local, _ = setup_client()
    c.local_only = True
    c._mqtt = SimpleNamespace(connected=False, set_endpoints=Mock())
    c._async_connect_mqtt = AsyncMock()
    yield_to_app(local)
    assert c._yield_task is None
    c._async_connect_mqtt.assert_not_awaited()
    c._mqtt.set_endpoints.assert_not_called()


def test_app_recovery_broadcast_after_quiet_period_is_throttled(monkeypatch):
    import custom_components.noma_connect.local as module
    c, local, _ = setup_client()
    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    yield_to_app(local)
    assert local.discovery_targets(100 + APP_DISCOVERY_GRACE - 1) == []
    # Repeated app advertisements extend grace; HA never contests the app.
    clock[0] = 150
    yield_to_app(local)
    assert local.discovery_targets(100 + APP_DISCOVERY_GRACE) == []
    after = 150 + APP_DISCOVERY_GRACE
    assert local.discovery_targets(after) == [(("255.255.255.255", 5987), "broadcast")]
    assert local.discovery_targets(after + 1) == []
    # A healthy returned session stops further recovery traffic.
    local.connections[HUB] = SimpleNamespace(is_closing=lambda: False)
    assert local.discovery_targets(after + 60) == []


@pytest.mark.asyncio
async def test_failed_cloud_handoff_leaves_watchdog_armed(caplog):
    c, local, _ = setup_client()
    c._mqtt = SimpleNamespace(connected=False)
    c._async_connect_mqtt = AsyncMock(side_effect=NomaApiError("private-url-must-not-be-logged"))
    with caplog.at_level("DEBUG"):
        yield_to_app(local)
        await c._yield_task
    assert c._mqtt_needs_connect
    assert "private-url-must-not-be-logged" not in caplog.text
    assert "handoff pending" in caplog.text


@pytest.mark.asyncio
async def test_each_yielded_hub_refreshes_after_local_return_without_reload():
    c, local, _ = setup_client()
    other = NomaDevice("112233445566", is_hub=True, online=True)
    c.devices[other.key] = other
    local.connections[other.key] = SimpleNamespace(close=Mock(), is_closing=lambda: True)
    c.request_all_status = Mock()
    yield_to_app(local)
    assert local.refresh_after_app == {HUB, other.key}
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    sockets = []
    try:
        for index, endpoint in enumerate((HUB, other.key), 1):
            reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
            sockets.append(writer)
            assert await reader.readexactly(4) == b"mac?"
            writer.write(b"mac" + endpoint.encode() + b"\xff")
            await writer.drain()
            assert await reader.readexactly(4) == b"ble?"
            await asyncio.sleep(0)
            assert c.request_all_status.call_count == index
            assert local.connected(endpoint)
            assert endpoint not in local.refresh_after_app
        assert not local.refresh_after_app
    finally:
        for writer in sockets:
            writer.close()
            await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()
