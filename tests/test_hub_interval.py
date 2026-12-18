"""One virtual paced wire across LAN/cloud; no physical-device traffic."""
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
import asyncio

import pytest
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.local import ChristmasLocal
from custom_components.noma_connect.protocol import NomaDevice, build_frame


@pytest.mark.asyncio
@pytest.mark.parametrize("interval", [0.25, 0.5, 1.0])
async def test_hub_controls_reads_keepalives_and_fallback_share_pace(interval):
    client = NomaClient(None, "", "")
    hub = NomaDevice("111111111111", is_hub=True)
    child = NomaDevice("222222222222", hub_mac=hub.mac)
    direct = NomaDevice("333333333333")
    client.devices = {d.key: d for d in (hub, child, direct)}
    local = ChristmasLocal("127.0.0.1")
    local.clients.add(client)
    client.local = local
    client.hub_command_interval = interval
    client.configure_hub_pacing()
    clock = [0.0]
    wires = []
    async def sleep(delay):
        clock[0] += delay
        await asyncio.sleep(0)
    local.command_path.clock = lambda: clock[0]
    local.command_path.sleep = sleep
    writer = Mock()
    writer.is_closing.return_value = False
    writer.drain = AsyncMock()
    writer.write.side_effect = lambda payload: wires.append((hub.mac, clock[0]))
    local.connections[hub.key] = writer
    local.writer_endpoints[writer] = hub.key
    client._mqtt = SimpleNamespace(publish=lambda endpoint, payload: wires.append((endpoint, clock[0])))
    await client._async_send_paced(child, build_frame(0xBD, b"\x01"))
    await local.async_send(hub.mac, b"ble?")
    await client._async_send_paced(child, build_frame(0xA6))
    writer.is_closing.return_value = True
    await client._async_send_paced(child, build_frame(0xA6))
    for _ in range(2):
        await client._async_send_paced(direct, build_frame(0xBD, b"\x01"))
    hub_times = [t for endpoint, t in wires if endpoint == hub.mac]
    gen1_times = [t for endpoint, t in wires if endpoint == direct.mac]
    assert hub_times == [0, interval, interval * 2, interval * 3]
    assert gen1_times[1] == gen1_times[0]
    assert local.command_path.endpoint_intervals[direct.key] == 0.0


def test_cloud_only_path_and_shared_hub_use_conservative_owner_interval():
    hub = NomaDevice("111111111111", is_hub=True)
    clients = [NomaClient(None, "", ""), NomaClient(None, "", "")]
    local = ChristmasLocal("127.0.0.1")
    for client, interval in zip(clients, [0.25, 1.0]):
        client.devices = {hub.key: hub}
        client.hub_command_interval = interval
        client.configure_hub_pacing()
        assert client.command_path.endpoint_intervals[hub.key] == interval
        client.local = local
        local.clients.add(client)
    for client in clients:
        client.configure_hub_pacing()
    assert local.command_path.endpoint_intervals[hub.key] == 1.0


@pytest.mark.asyncio
async def test_gen1_cloud_commands_are_ordered_without_hub_delay():
    client = NomaClient(None, "", "")
    device = NomaDevice("333333333333", online=True, power=True)
    hub = NomaDevice("111111111111", is_hub=True)
    client.devices = {d.key: d for d in (device, hub)}
    client.configure_hub_pacing()
    client.command_path.sleep = AsyncMock(side_effect=AssertionError("unexpected artificial delay"))
    sent = []
    client._mqtt = SimpleNamespace(connected=True, publish=lambda endpoint, frame: sent.append(endpoint))
    await client.async_control(device, lambda d: client.set_power(d, False))
    await client.async_control(device, lambda d: client.set_power(d, True))
    assert sent == [device.mac, device.mac]
    assert device.power is True
    assert client.command_path.endpoint_intervals[hub.key] == 0.5
