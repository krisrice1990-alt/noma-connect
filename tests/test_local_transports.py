"""Offline transport tests. All sockets are loopback-only fake devices."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aioayla_lan import Datapoint, WriteUnacknowledgedError
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.local import (
    ChristmasLocal,
    message_length,
)
from custom_components.noma_connect.protocol import (
    NomaDevice,
    build_frame,
    wrap_sendb,
)
from custom_components.noma_connect.iq.api import AylaTransport, NomaError
from custom_components.noma_connect.iq.model import DeviceState
from custom_components.noma_connect.iq.local import IQLocal
from custom_components.noma_connect.iq import local as iq_local
from custom_components.noma_connect.iq.coordinator import (
    NomaIQDataUpdateCoordinator,
)
from homeassistant.helpers.update_coordinator import UpdateFailed


@pytest.fixture(autouse=True)
def immediate_wire_for_codec_tests(monkeypatch):
    from custom_components.noma_connect.command_path import CommandPath
    original = CommandPath.__init__
    monkeypatch.setattr(CommandPath, "__init__", lambda self, interval=0: original(self, 0))


def bulb():
    return DeviceState(
        "TEST0001",
        "a19-edison",
        "Test bulb",
        {
            "power": {"base_type": "integer", "read_only": False, "value": 0},
            "voice_data": {"base_type": "string", "read_only": False, "value": ""},
        },
    )


def local_account(monkeypatch):
    monkeypatch.setattr(iq_local, "Store", Mock())
    entry = SimpleNamespace(
        entry_id="test",
        options={
            "local_host": "192.168.90.2",
            "iq_local_port": 8081,
        },
    )
    local = IQLocal(None, entry, SimpleNamespace(request=AsyncMock()), Mock())
    local.store = SimpleNamespace(
        async_load=AsyncMock(return_value={}), async_save=AsyncMock()
    )
    local.cloud_properties = {"a19-edison": ["voice_data"]}
    return local


@pytest.mark.asyncio
async def test_christmas_fragmented_and_coalesced_reports_route_hub_commands():
    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True, online=True)
    child = NomaDevice("AABBCCDDEEFF", hub_mac=hub.mac, online=True)
    client.devices = {d.key: d for d in (hub, child)}
    changed = asyncio.Event()
    client.set_state_callback(changed.set)
    local = ChristmasLocal("127.0.0.1")
    client.local = local
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        # Every handshake byte and every embedded frame byte can be fragmented.
        hello = b"mac" + hub.mac.encode() + b"\xff"
        writer.write(hello[:4])
        await writer.drain()
        writer.write(hello[4:])
        await writer.drain()
        await asyncio.wait_for(changed.wait(), 1)
        changed.clear()
        assert await reader.readexactly(4) == b"ble?"
        payload = bytes([1, 61, 0, 4, 6, 0, 10, 20, 30])
        report = b"Bdata" + bytes.fromhex(child.mac) + build_frame(0xA6, payload, key=7)
        for byte in report:
            writer.write(bytes([byte]))
            await writer.drain()
            await asyncio.sleep(0)
        await asyncio.wait_for(changed.wait(), 1)
        assert child.power is True
        assert child.brightness == 61
        assert child.rgb == (10, 20, 30)
        assert client.device_available(child)
        # Command goes through the exact existing sendB codec to this fake hub.
        command = build_frame(0xA3, b"\x00", key=0)
        await client._async_send_paced(child, command)
        expected = wrap_sendb(command, [child.mac])
        assert await asyncio.wait_for(reader.readexactly(len(expected)), 1) == expected
        writer.write(
            b"Bswitch"
            + bytes.fromhex(child.mac)
            + b"\x00"
            + b"Bbright"
            + bytes.fromhex(child.mac)
            + b"\x19"
        )
        await writer.drain()
        await asyncio.sleep(0.01)
        # The later positive dimmer notification marks on in APK handler 28.
        assert child.power is True
        assert child.brightness == 25
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()


@pytest.mark.asyncio
async def test_christmas_unknown_device_is_rejected_and_shutdown_closes_sessions():
    local = ChristmasLocal("127.0.0.1")
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac001122334455a")
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), 1) == b""
        assert not local.connections
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()
    assert not local.tasks


@pytest.mark.asyncio
async def test_christmas_cloud_fallback_only_before_local_command_is_queued():
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", online=True)
    client._mqtt = SimpleNamespace(publish=Mock(), connected=True)
    client.local = SimpleNamespace(async_send=AsyncMock(return_value=False), command_path=client.command_path)
    command = build_frame(0xA3, b"\x01", key=0)
    await client._async_send_paced(device, command)
    client._mqtt.publish.assert_called_once_with(device.mac, command)
    client._mqtt.publish.reset_mock()
    client.local.async_send.side_effect = OSError()
    with pytest.raises(OSError):
        await client._async_send_paced(device, command)
    client._mqtt.publish.assert_not_called()


@pytest.mark.asyncio
async def test_iq_uses_local_write_and_never_cloud_retries_uncertain_ack(monkeypatch):
    local = local_account(monkeypatch)
    snapshot = bulb()
    fake = SimpleNamespace(
        async_set_property=AsyncMock(side_effect=WriteUnacknowledgedError("test")),
        request_properties=Mock(),
    )
    local.devices[snapshot.serial] = fake
    local.confirm_readback = AsyncMock(side_effect=TimeoutError())
    local.connected = Mock(return_value=True)
    transport = AylaTransport(None)
    transport.local = local
    transport.request = AsyncMock()
    with pytest.raises(NomaError, match="could not be confirmed"):
        await transport.write(snapshot, [("power", 1)])
    fake.async_set_property.assert_awaited_once_with("power", 1, "integer")
    fake.request_properties.assert_called_once_with(["power"])
    transport.request.assert_not_called()
    assert snapshot.value("power") == 0


@pytest.mark.asyncio
async def test_iq_validation_precedes_all_writes_and_cloud_only_property_uses_cloud(
    monkeypatch,
):
    local = local_account(monkeypatch)
    local.connected = Mock(return_value=True)
    local.write = AsyncMock()
    transport = AylaTransport(None)
    transport.local = local
    transport.request = AsyncMock(return_value={"datapoint": {"value": ""}})
    with pytest.raises(ValueError):
        await transport.write(bulb(), [("power", 1), ("absent", 2)])
    local.write.assert_not_called()
    transport.request.assert_not_called()
    await transport.write(bulb(), [("voice_data", "hello")])
    local.write.assert_not_called()
    transport.request.assert_awaited_once()
    transport.request.reset_mock()
    await transport.write(bulb(), [("power", 1)])
    local.write.assert_awaited_once()
    transport.request.assert_not_called()


def test_iq_incoming_state_retains_capabilities_and_ignores_unknown_properties(
    monkeypatch,
):
    local = local_account(monkeypatch)
    snapshot = bulb()
    local.snapshots = {snapshot.serial: snapshot}
    local.datapoint(snapshot.serial, Datapoint("power", 1, "integer"))
    assert snapshot.value("power") == 1
    assert snapshot.writable("power")
    local.datapoint(snapshot.serial, Datapoint("new_property", 3))
    assert "new_property" not in snapshot.properties
    local.connected = Mock(return_value=True)
    snapshot.online = False
    fallback = local.fallback()
    assert fallback[snapshot.serial].online
    assert fallback[snapshot.serial].source == "ayla_lan"
    fallback[snapshot.serial].properties["power"]["value"] = 99
    assert snapshot.value("power") == 1


@pytest.mark.asyncio
async def test_iq_callback_uses_tcp_peer_and_forwards_query_and_partial_status(
    monkeypatch,
):
    local = local_account(monkeypatch)
    local.server = SimpleNamespace(handle=Mock(return_value=(206, {"cmds": []})))
    request = SimpleNamespace(
        transport=SimpleNamespace(get_extra_info=lambda key: ("192.168.90.10", 12345)),
        method="POST",
        match_info={"path": "property/datapoint.json"},
        query_string="cmd_id=5&status=200",
        read=AsyncMock(return_value=b"{}"),
        remote="malicious.invalid",
    )
    response = await local.handle(request)
    assert response.status == 206
    local.server.handle.assert_called_once_with(
        "192.168.90.10", "POST", "property/datapoint.json", b"{}", "cmd_id=5&status=200"
    )


@pytest.mark.asyncio
async def test_iq_sync_only_reads_and_uses_cached_keys(monkeypatch):
    local = local_account(monkeypatch)
    snapshot = bulb()
    local.keys = {snapshot.serial: {"key": "offline-test-key", "key_id": 1}}
    running = asyncio.Event()

    class FakeDevice:
        def __init__(
            self,
            session,
            host,
            dsn,
            key,
            callback_host,
            callback_port,
            on_datapoint,
            on_connection_change,
            prime_properties,
        ):
            self.host, self.dsn = host, dsn
            self.connected = False
            self.prime = prime_properties
            self.request_properties = Mock()
            self.async_set_property = AsyncMock()

        async def run(self):
            running.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(iq_local, "AylaLanDevice", FakeDevice)
    monkeypatch.setattr(iq_local, "async_get_clientsession", lambda hass: None)
    metadata = {snapshot.serial: {"lan_enabled": True, "lan_ip": "192.168.90.10"}}
    await local.sync({snapshot.serial: snapshot}, metadata)
    await running.wait()
    device = local.devices[snapshot.serial]
    assert device.prime == ["power"]
    local.transport.request.assert_not_called()
    device.async_set_property.assert_not_called()
    await local.sync({snapshot.serial: snapshot}, metadata)
    assert list(device.request_properties.call_args.args[0]) == ["power"]
    await local.stop()
    assert not local.devices and not local.tasks


@pytest.mark.asyncio
async def test_iq_cloud_outage_keeps_only_live_lan_devices_available():
    connected = bulb()
    disconnected = bulb()
    disconnected.serial = "TEST0002"
    transport = SimpleNamespace(devices=AsyncMock(side_effect=NomaError("offline")))
    coordinator = object.__new__(NomaIQDataUpdateCoordinator)
    coordinator.ensure_local = AsyncMock()
    coordinator.cache = None
    coordinator.cloud_retry_after = 0
    coordinator.cloud_authenticated = True
    coordinator.transport = transport
    coordinator.data = {connected.serial: connected, disconnected.serial: disconnected}
    connected.source = "ayla_lan"
    coordinator.local = SimpleNamespace(fallback=lambda: {connected.serial: connected})
    result = await coordinator._async_update_data()
    assert result[connected.serial].online
    assert not result[disconnected.serial].online
    coordinator.local.fallback = lambda: {}
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


@pytest.mark.asyncio
async def test_gen1_local_identity_and_ascii_state_without_cloud():
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", online=False)
    client.devices = {device.key: device}
    changed = asyncio.Event()
    client.set_state_callback(changed.set)
    local = ChristmasLocal("127.0.0.1")
    client.local = local
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac001122334455a")
        await writer.drain()
        await asyncio.wait_for(changed.wait(), 1)
        assert client.device_available(device)
        writer.write(b"switch\x00bright\x50")
        await writer.drain()
        await asyncio.sleep(0.01)
        # APK handler 5 interprets the last positive dimmer report as on.
        assert device.power is True and device.brightness == 80
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.01)
        assert not client.device_available(device)
    finally:
        server.close()
        await server.wait_closed()
        await local.close()


@pytest.mark.asyncio
async def test_christmas_accounts_share_listener_and_last_unload_closes_it(monkeypatch):
    import custom_components.noma_connect.local as module

    fake_server = SimpleNamespace(close=Mock(), wait_closed=AsyncMock())
    monkeypatch.setattr(
        module.asyncio, "start_server", AsyncMock(return_value=fake_server)
    )

    async def advertise(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(ChristmasLocal, "advertise", advertise)
    hass = SimpleNamespace(data={})
    first = NomaClient(None, "", "")
    second = NomaClient(None, "", "")
    local = await ChristmasLocal.acquire(hass, "192.168.90.2", first)
    assert await ChristmasLocal.acquire(hass, "192.168.90.2", second) is local
    with pytest.raises(ValueError):
        await ChristmasLocal.acquire(hass, "192.168.90.3", second)
    await local.release(hass, first)
    fake_server.close.assert_not_called()
    await local.release(hass, second)
    fake_server.close.assert_called_once()
    assert set(hass.data) == {"noma_christmas_lan_lock"} and local.discovery.done()


@pytest.mark.asyncio
async def test_local_address_auto_detection_and_manual_override(monkeypatch):
    import custom_components.noma_connect.local_network as network

    detect = AsyncMock(return_value="192.168.90.2")
    monkeypatch.setattr(network, "async_get_source_ip", detect)
    assert await network.async_callback_host(None, {}) == "192.168.90.2"
    assert await network.async_callback_host(None, {"local_host": ""}) == "192.168.90.2"
    assert (
        await network.async_callback_host(None, {"local_host": "192.168.90.3"})
        == "192.168.90.3"
    )
    assert detect.await_count == 2
    with pytest.raises(ValueError):
        await network.async_callback_host(None, {"local_host": "127.0.0.1"})


@pytest.mark.asyncio
async def test_iq_local_starts_by_default_and_retries_after_listener_failure(
    monkeypatch,
):
    coordinator = object.__new__(NomaIQDataUpdateCoordinator)
    coordinator.entry = SimpleNamespace(options={})
    coordinator.hass = None
    coordinator.local = None
    coordinator.transport = SimpleNamespace(local=None)
    first = SimpleNamespace(start=AsyncMock(side_effect=OSError()), stop=AsyncMock())
    second = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    factory = Mock(side_effect=[first, second])
    monkeypatch.setattr(iq_local, "IQLocal", factory)
    await coordinator.ensure_local()
    first.stop.assert_awaited_once()
    assert coordinator.local is None
    await coordinator.ensure_local()
    assert coordinator.local is second and coordinator.transport.local is second
    await coordinator.ensure_local()
    assert factory.call_count == 2


@pytest.mark.asyncio
async def test_iq_unacknowledged_write_succeeds_only_after_fresh_matching_lan_readback(
    monkeypatch,
):
    local = local_account(monkeypatch)
    snapshot = bulb()
    local.snapshots = {snapshot.serial: snapshot}

    def readback(names):
        local.datapoint(snapshot.serial, Datapoint("power", 1, "integer"))

    device = SimpleNamespace(
        async_set_property=AsyncMock(side_effect=WriteUnacknowledgedError("test")),
        request_properties=Mock(side_effect=readback),
    )
    local.devices[snapshot.serial] = device
    await local.write(snapshot, [("power", 1)])
    device.async_set_property.assert_awaited_once()
    assert snapshot.value("power") == 1


@pytest.mark.asyncio
async def test_iq_ack_disabled_property_is_queued_once_and_confirmed_by_lan(
    monkeypatch,
):
    local = local_account(monkeypatch)
    snapshot = bulb()
    snapshot.properties["power"]["ack_enabled"] = False
    local.snapshots = {snapshot.serial: snapshot}

    def readback(names):
        local.datapoint(snapshot.serial, Datapoint("power", 1, "integer"))

    device = SimpleNamespace(
        set_property=Mock(),
        async_set_property=AsyncMock(),
        request_properties=Mock(side_effect=readback),
    )
    local.devices[snapshot.serial] = device
    await local.write(snapshot, [("power", 1)])
    device.set_property.assert_called_once_with("power", 1, "integer")
    device.async_set_property.assert_not_called()


@pytest.mark.asyncio
async def test_iq_cloud_snapshot_preserves_lan_values_and_refreshes_capabilities(
    monkeypatch,
):
    local = local_account(monkeypatch)
    previous = bulb()
    local.snapshots = {previous.serial: previous}
    local.datapoint(previous.serial, Datapoint("power", 1, "integer"))
    local.connected = Mock(return_value=True)
    fresh = bulb()
    fresh.properties["power"]["read_only"] = True
    await local.sync({fresh.serial: fresh}, {})
    assert fresh.value("power") == 1
    assert not fresh.writable("power")


@pytest.mark.asyncio
async def test_iq_auth_cooldown_preserves_inventory_with_one_local_device():
    import time

    connected = bulb()
    missing = bulb()
    missing.serial = "TEST2"
    c = object.__new__(NomaIQDataUpdateCoordinator)
    c.ensure_local = AsyncMock()
    c.cloud_retry_after = time.monotonic() + 900
    c.data = {connected.serial: connected, missing.serial: missing}
    c.local = SimpleNamespace(fallback=lambda: {connected.serial: connected})
    c.transport = SimpleNamespace(authenticate=AsyncMock(), devices=AsyncMock())
    result = await c._async_update_data()
    assert result[connected.serial].online
    assert not result[missing.serial].online
    c.transport.authenticate.assert_not_called()
    c.transport.devices.assert_not_called()


@pytest.mark.asyncio
async def test_iq_disappearing_session_has_safe_error_without_cloud_retry(monkeypatch):
    local = local_account(monkeypatch)
    snapshot = bulb()

    async def disconnect(*args):
        local.devices.pop(snapshot.serial)
        raise WriteUnacknowledgedError("test")

    device = SimpleNamespace(
        async_set_property=AsyncMock(side_effect=disconnect), request_properties=Mock()
    )
    local.devices[snapshot.serial] = device
    with pytest.raises(NomaError, match="could not be confirmed"):
        await local.write(snapshot, [("power", 1)])
    with pytest.raises(NomaError, match="disconnected before"):
        await local.write(snapshot, [("power", 1)])


@pytest.mark.asyncio
async def test_iq_invalid_replacement_lan_address_removes_previous_session(monkeypatch):
    local = local_account(monkeypatch)
    snapshot = bulb()
    local.devices[snapshot.serial] = SimpleNamespace()
    local.connected = lambda serial: False
    local.remove = AsyncMock()
    await local.sync(
        {snapshot.serial: snapshot},
        {snapshot.serial: {"lan_enabled": True, "lan_ip": "8.8.8.8"}},
    )
    local.remove.assert_awaited_once_with(snapshot.serial)


@pytest.mark.asyncio
async def test_christmas_concurrent_accounts_bind_shared_listener_once(monkeypatch):
    import custom_components.noma_connect.local as module

    server = SimpleNamespace(close=Mock(), wait_closed=AsyncMock())

    async def bind(*args, **kwargs):
        await asyncio.sleep(0)
        return server

    start = AsyncMock(side_effect=bind)
    monkeypatch.setattr(module.asyncio, "start_server", start)

    async def advertise(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(ChristmasLocal, "advertise", advertise)
    hass = SimpleNamespace(data={})
    clients = [NomaClient(None, "", "") for _ in range(2)]
    first, second = await asyncio.gather(
        *[ChristmasLocal.acquire(hass, "192.168.90.2", client) for client in clients]
    )
    assert first is second
    start.assert_awaited_once()
    await asyncio.gather(*[first.release(hass, client) for client in clients])
    server.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,query", [(b"\xff", b"ble?"), (b"a", b"mac?")])
async def test_idle_endpoint_receives_only_readonly_keepalives(
    monkeypatch, kind, query
):
    import custom_components.noma_connect.local as module

    monkeypatch.setattr(module, "KEEPALIVE_INTERVAL", 0.02)
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", is_hub=kind == b"\xff")
    client.devices = {device.key: device}
    local = ChristmasLocal("127.0.0.1")
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        hello = b"mac" + device.mac.encode() + kind
        writer.write(hello)
        await writer.drain()
        if kind == b"\xff":
            assert await reader.readexactly(4) == b"ble?"
        else:
            assert await reader.readexactly(14) == b"getWifiVersion"
        # A fake firmware watchdog requires traffic sooner than the old 90 s wait.
        for _ in range(6):
            assert await asyncio.wait_for(reader.readexactly(4), 0.1) == query
            writer.write(b"ble\x00" if kind == b"\xff" else hello)
            await writer.drain()
            assert local.connected(device.mac)
        assert device.power is None
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()


@pytest.mark.asyncio
async def test_silent_endpoint_is_removed_after_bounded_keepalive_retries(monkeypatch):
    import custom_components.noma_connect.local as module

    monkeypatch.setattr(module, "KEEPALIVE_INTERVAL", 0.01)
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", is_hub=True)
    client.devices = {device.key: device}
    local = ChristmasLocal("127.0.0.1")
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac" + device.mac.encode() + b"\xff")
        await writer.drain()
        remaining = await asyncio.wait_for(reader.read(), 0.5)
        assert remaining == b"ble?" * (1 + module.MAX_MISSED_KEEPALIVES)
        assert not local.connected(device.mac)
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("flag,network", [(0, "ethernet"), (1, "wifi")])
async def test_hub_fragmented_network_flags_and_child_presence(
    monkeypatch, flag, network
):
    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True)
    client.devices = {hub.key: hub}
    local = ChristmasLocal("127.0.0.1")
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac" + hub.mac.encode() + b"\xff" + bytes([flag]))
        await writer.drain()
        await asyncio.sleep(0.01)
        assert hub.key not in local.network_mode
        writer.write(b"\x01ble\x01" + bytes.fromhex("AABBCCDDEEFF") + b"\x00")
        await writer.drain()
        assert await reader.readexactly(4) == b"ble?"
        await asyncio.sleep(0.01)
        assert local.network_mode[hub.key] == network
        assert local.child_presence[hub.key][1] == {"AABBCCDDEEFF": False}
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()


def test_christmas_discovery_stops_when_connected_and_respects_retry_deadline():
    local = ChristmasLocal("192.168.90.2")
    assert local.discovery_due(100)
    local.discovery_after = 160
    assert not local.discovery_due(159)
    assert local.discovery_due(160)
    local.connections["001122334455"] = SimpleNamespace(is_closing=lambda: False)
    assert not local.discovery_due(1000)


@pytest.mark.parametrize("framed", [False, True])
def test_christmas_yields_to_vendor_app_without_control_commands(monkeypatch, framed):
    import ipaddress
    import custom_components.noma_connect.local as module

    monkeypatch.setattr(module.time, "monotonic", lambda: 100)
    local = ChristmasLocal("192.168.90.2")
    writer = Mock()
    local.connections["001122334455"] = writer
    payload = ipaddress.IPv4Address("192.168.90.3").packed
    if framed:
        payload = b"\xa5\x01" + payload + b"\x5a"
    local.app_discovery(payload, "192.168.90.3")
    writer.close.assert_called_once()
    writer.write.assert_not_called()
    assert local.discovery_after == 220
    assert not local.discovery_due(219)


def test_christmas_ignores_own_discovery_and_unrelated_packets():
    import ipaddress

    local = ChristmasLocal("192.168.90.2")
    writer = Mock()
    local.connections["001122334455"] = writer
    local.app_discovery(ipaddress.IPv4Address(local.host).packed, local.host)
    local.app_discovery(b"noise", "192.168.90.3")
    local.app_discovery(b"\x01\x02\x03\x04", "192.168.90.3")
    writer.close.assert_not_called()
    assert local.discovery_after == 0


@pytest.mark.asyncio
async def test_christmas_advertiser_sends_once_then_stays_quiet(monkeypatch):
    import custom_components.noma_connect.local as module

    local = ChristmasLocal("192.168.90.2")
    sock = Mock()
    monkeypatch.setattr(module.socket, "socket", Mock(return_value=sock))
    loop = SimpleNamespace(sock_sendto=AsyncMock(), sock_recvfrom=AsyncMock())

    async def receive(*args):
        await asyncio.Event().wait()

    loop.sock_recvfrom.side_effect = receive
    monkeypatch.setattr(module.asyncio, "get_running_loop", lambda: loop)
    tick = 0

    async def pause(seconds):
        nonlocal tick
        tick += 1
        if tick == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(module.asyncio, "sleep", pause)
    with pytest.raises(asyncio.CancelledError):
        await local.advertise()
    loop.sock_sendto.assert_awaited_once_with(
        sock, b"\xc0\xa8\x5a\x02", ("255.255.255.255", 5987)
    )
    sock.close.assert_called_once()


@pytest.mark.asyncio
async def test_connected_christmas_advertiser_never_broadcasts(monkeypatch):
    import custom_components.noma_connect.local as module

    local = ChristmasLocal("192.168.90.2")
    local.connections["001122334455"] = SimpleNamespace(is_closing=lambda: False)
    sock = Mock()
    monkeypatch.setattr(module.socket, "socket", Mock(return_value=sock))
    loop = SimpleNamespace(sock_sendto=AsyncMock(), sock_recvfrom=AsyncMock())
    monkeypatch.setattr(module.asyncio, "get_running_loop", lambda: loop)

    async def stop(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(module.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await local.advertise()
    loop.sock_sendto.assert_not_awaited()
    sock.close.assert_called_once()


@pytest.mark.asyncio
async def test_gen1_startup_and_fragmented_real_state_reports():
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", online=True)
    client.devices = {device.key: device}
    local = ChristmasLocal("127.0.0.1")
    client.local = local
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac" + device.mac.encode() + b"a")
        await writer.drain()
        assert await reader.readexactly(14) == b"getWifiVersion"
        assert device.power is None
        # Version/timer values must never be interpreted as current power.
        writer.write(b"wifiv=V20.")
        await writer.drain()
        await asyncio.sleep(0)
        writer.write(b"12.24\x00")
        await writer.drain()
        assert await reader.readexactly(4) == b"getT"
        writer.write(b"timer=\x01\x06\x00\x01\x17\x00")
        await writer.drain()
        await asyncio.sleep(0.01)
        assert device.power is None
        writer.write(b"switch\x00bright\x32")
        await writer.drain()
        for _ in range(20):
            if device.brightness == 50:
                break
            await asyncio.sleep(0.001)
        assert device.power is True
        assert device.brightness == 50
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()


def test_lost_hub_retries_while_gen1_stays_connected(monkeypatch):
    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True)
    direct = NomaDevice("AABBCCDDEEFF")
    client.devices = {d.key: d for d in (hub, direct)}
    local = ChristmasLocal("192.168.90.2")
    local.clients.add(client)
    local.endpoint_addresses = {hub.key: "192.168.90.10", direct.key: "192.168.90.11"}
    healthy = SimpleNamespace(is_closing=lambda: False, close=Mock())
    local.connections[direct.key] = healthy
    assert local.discovery_targets(100) == [(("192.168.90.10", 5987), "unicast")]
    assert local.discovery_targets(101) == []
    assert local.discovery_targets(160) == [(("192.168.90.10", 5987), "unicast")]
    healthy.close.assert_not_called()
    local.connections[hub.key] = SimpleNamespace(is_closing=lambda: False)
    assert local.discovery_targets(220) == []
    local.connections.pop(hub.key)
    local.clients.clear()
    assert local.discovery_targets(280) == []


def test_targeted_recovery_respects_vendor_app_grace(monkeypatch):
    import ipaddress
    import custom_components.noma_connect.local as module
    monkeypatch.setattr(module.time, "monotonic", lambda: 100)
    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True)
    client.devices = {hub.key: hub}
    local = ChristmasLocal("192.168.90.2")
    local.clients.add(client)
    local.endpoint_addresses[hub.key] = "192.168.90.10"
    local.app_discovery(ipaddress.IPv4Address("192.168.90.3").packed, "192.168.90.3")
    assert local.discovery_targets(219) == []
    assert local.discovery_targets(220) == [(("192.168.90.10", 5987), "unicast")]


@pytest.mark.asyncio
async def test_stalled_drain_retires_socket_without_cloud_replay(monkeypatch):
    import custom_components.noma_connect.local as module
    monkeypatch.setattr(module, "WRITE_TIMEOUT", 0.01)
    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True, online=True)
    client.devices = {hub.key: hub}
    client._mqtt = SimpleNamespace(publish=Mock(), connected=True)
    local = ChristmasLocal("127.0.0.1")
    client.local = local
    async def stalled():
        await asyncio.Event().wait()
    writer = Mock()
    writer.is_closing.return_value = False
    writer.drain = stalled
    local.connections[hub.key] = writer
    with pytest.raises(TimeoutError):
        await client._async_send_paced(hub, build_frame(0xA6))
    writer.close.assert_called_once()
    client._mqtt.publish.assert_not_called()


@pytest.mark.asyncio
async def test_reconnected_hub_verifies_real_socket_reports_without_reload(monkeypatch):
    import custom_components.noma_connect.local as module
    from custom_components.noma_connect.protocol import dexor_frame
    from custom_components.noma_connect.const import OP_POWER, OP_READ_STATUS

    monkeypatch.setattr(module, "KEEPALIVE_INTERVAL", 0.02)
    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True, online=True)
    child = NomaDevice("AABBCCDDEEFF", hub_mac=hub.mac, online=True, power=True)
    client.devices = {d.key: d for d in (hub, child)}
    local = ChristmasLocal("127.0.0.1")
    client.local = local
    local.clients.add(client)
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    writers = []
    async def connect():
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writers.append(writer)
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac" + hub.mac.encode() + b"\xff")
        await writer.drain()
        assert await reader.readexactly(4) == b"ble?"
        return reader, writer
    try:
        reader, _ = await connect()
        assert await asyncio.wait_for(reader.read(), 1) == b"ble?" * module.MAX_MISSED_KEEPALIVES
        assert not local.connected(hub.mac)
        assert local.discovery_targets(asyncio.get_running_loop().time()) == [(("127.0.0.1", 5987), "unicast")]
        reader, writer = await connect()
        writer.write(b"ble\x01" + bytes.fromhex(child.mac) + b"\x01")
        await writer.drain()
        await asyncio.sleep(0.01)
        reads = []
        async def fake_hub():
            power = True
            while True:
                assert await reader.readexactly(12) == b"sendB\x01" + bytes.fromhex(child.mac)
                header = await reader.readexactly(2)
                frame = header + await reader.readexactly(header[1] + 1)
                opcode, payload = dexor_frame(frame)
                if opcode == OP_POWER:
                    power = bool(payload[0])
                elif opcode == OP_READ_STATUS:
                    reads.append(opcode)
                    report = b"Bdata" + bytes.fromhex(child.mac) + build_frame(
                        0xA6, bytes([int(power), 50, 0, 4, 6, 0, 10, 20, 30]), key=7)
                    writer.write(report)
                    await writer.drain()
        responder = asyncio.create_task(fake_hub())
        try:
            await asyncio.wait_for(client.async_control(child, lambda d: client.set_power(d, False)), 1)
            assert child.power is False
            assert len(reads) == 1
            assert not child.assumed_fields
        finally:
            responder.cancel()
            await asyncio.gather(responder, return_exceptions=True)
    finally:
        for writer in writers:
            writer.close()
            await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()
