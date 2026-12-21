"""Offline follow-up regressions: polling lifecycle and identity framing."""
import asyncio
import errno
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from custom_components.noma_connect.coordinator import NomaCoordinator
from custom_components.noma_connect.local import ChristmasLocal
from custom_components.noma_connect.protocol import build_frame


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_hub_polling_starts_when_local_disabled_or_port_busy(monkeypatch, busy):
    from custom_components.noma_connect import local_network
    c = object.__new__(NomaCoordinator)
    c.entry = SimpleNamespace(options={"christmas_local": busy})
    c.local_task = None
    c.hass = None
    queried = asyncio.Event()
    c.client = SimpleNamespace(local=None, devices={}, request_all_status=Mock(side_effect=queried.set))
    c.async_update_listeners = Mock()
    monkeypatch.setattr(local_network, "async_callback_host", AsyncMock(return_value="127.0.0.1"))
    monkeypatch.setattr(ChristmasLocal, "acquire", AsyncMock(side_effect=OSError(errno.EADDRINUSE, "busy")))
    await c.ensure_local()
    try:
        await asyncio.wait_for(queried.wait(), 1)
        task = c.local_task
        await c.ensure_local()
        assert c.local_task is task  # no duplicate timers
        assert c.client.local is None
    finally:
        c.local_task.cancel()
        await asyncio.gather(c.local_task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("early", [b"ble\x01" + bytes.fromhex("AABBCCDDEEFF") + b"\x01",
    b"Bdata" + bytes.fromhex("AABBCCDDEEFF") + build_frame(0xA6, bytes([1, 50, 0, 4, 6, 0, 0, 0, 255]), key=7)])
async def test_known_report_before_identity_does_not_misalign_handshake(early):
    local = ChristmasLocal("127.0.0.1")
    reader = asyncio.StreamReader()
    identity = b"mac001122334455\xff"
    # A coalesced packet previously put non-MAC bytes at offsets 3..14.
    reader.feed_data(early + identity)
    reader.feed_eof()
    assert await local._read_identity(reader) == identity


@pytest.mark.asyncio
async def test_unknown_or_unbounded_identity_input_is_rejected():
    local = ChristmasLocal("127.0.0.1")
    for data in [b"GET / HTTP/1.1", b"ble\xff", (b"ble\x00" * 256) + b"mac001122334455a"]:
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        with pytest.raises((ValueError, asyncio.IncompleteReadError)):
            await local._read_identity(reader)


@pytest.mark.asyncio
@pytest.mark.parametrize("report", [
    b"wifiv=" + b"0" * 10, b"timer=" + b"0" * 6,
    b"Bswitch" + bytes.fromhex("AABBCCDDEEFF") + b"\x01",
    b"Bbright" + bytes.fromhex("AABBCCDDEEFF") + b"\x32",
    b"Btheme" + bytes.fromhex("AABBCCDDEEFF") + b"\x06",
    b"Bcolor" + bytes.fromhex("AABBCCDDEEFF") + b"\x01\x02\x03",
    b"switch\x01", b"bright\x32", b"mode\x06", b"color\x01\x02\x03",
])
async def test_app_recognized_report_before_mac_is_skipped_without_publication(report):
    local = ChristmasLocal("127.0.0.1")
    reader = asyncio.StreamReader()
    identity = b"mac001122334455a"
    info = {}
    reader.feed_data(report + identity)
    reader.feed_eof()
    assert await local._read_identity(reader, info) == identity
    assert info["skipped_bytes"] == len(report)
    assert info["pre_reports"] == 1
    assert not local.connections and not local.online


@pytest.mark.asyncio
async def test_late_matching_report_confirms_without_another_status_read(monkeypatch):
    import custom_components.noma_connect.api as module
    from custom_components.noma_connect.api import NomaClient
    from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame
    from custom_components.noma_connect.const import OP_POWER

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.05)
    monkeypatch.setattr(module, "CONTROL_VERIFY_GRACE", 0.3)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.05)
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True)
    client.devices = {device.key: device}
    client.command_path.interval = 0
    client.hub_status_path.interval = 0
    sends = []

    def publish(endpoint, frame):
        opcode, payload = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            async def reply():
                await asyncio.sleep(0.08)
                client._apply_updates([StateUpdate(device.key, {
                    "power": False, "brightness": 50, "theme": 6,
                })])
            asyncio.get_running_loop().create_task(reply())

    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    await client.async_control(device, lambda target: client.set_power(target, False))
    assert sends == [OP_POWER, 0xA6]
    assert device.power is False


@pytest.mark.asyncio
async def test_http_probe_is_not_logged_as_a_device_handshake(caplog):
    local = ChristmasLocal("127.0.0.1")
    reader = asyncio.StreamReader()
    reader.feed_data(b"GET / HTTP/1.1")
    reader.feed_eof()
    identity = {}
    with pytest.raises(ValueError):
        await local._read_identity(reader, identity)
    assert identity["prefix_kind"] == "http_like"
    with caplog.at_level("DEBUG"):
        local._reject("http_probe", identity)
    assert "NOMA local connection rejected" not in caplog.text


@pytest.mark.asyncio
async def test_hub_reconnect_requests_child_status():
    from custom_components.noma_connect.api import NomaClient
    from custom_components.noma_connect.protocol import NomaDevice

    client = NomaClient(None, "", "")
    hub = NomaDevice("001122334455", is_hub=True, online=True)
    child = NomaDevice("AABBCCDDEEFF", hub_mac=hub.mac, online=True)
    client.devices = {hub.key: hub, child.key: child}
    local = ChristmasLocal("127.0.0.1")
    client.local = local
    local.clients.add(client)
    local.refresh_after_app.add(hub.key)
    requested = asyncio.Event()
    client.request_all_status = requested.set
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    try:
        assert await reader.readexactly(4) == b"mac?"
        writer.write(b"mac" + hub.mac.encode() + b"\xff")
        await writer.drain()
        assert await reader.readexactly(4) == b"ble?"
        await asyncio.wait_for(requested.wait(), 1)
    finally:
        writer.close()
        await writer.wait_closed()
        server.close()
        await server.wait_closed()
        await local.close()


def test_state_report_log_records_changed_power_and_brightness(caplog):
    from custom_components.noma_connect.api import NomaClient
    from custom_components.noma_connect.protocol import NomaDevice, StateUpdate

    caplog.set_level("DEBUG")
    client = NomaClient(None, "", "")
    device = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True, brightness=100, theme=6)
    client.devices = {device.key: device}
    client._apply_updates([StateUpdate(device.key, {
        "power": False, "brightness": 50, "theme": 6, "effect": 1, "speed": 1, "motion": False,
    })])
    assert "disposition=applied" in caplog.text
    assert "power=off" in caplog.text
    assert "brightness=50" in caplog.text
    assert "changed=" in caplog.text and "power" in caplog.text
    assert "rgb=absent" in caplog.text
    assert device.power is False and device.brightness == 50


def test_searchlist_does_not_overwrite_reported_brightness():
    from custom_components.noma_connect.protocol import NomaDevice, merge_searchlist

    live = NomaDevice(
        "001122334455", brightness=50, theme=6, reported_fields=["brightness", "theme"]
    )
    stale = NomaDevice("001122334455", brightness=100, theme=1)
    merged = merge_searchlist({live.key: live}, [stale])
    assert merged[live.key].brightness == 50
    assert merged[live.key].theme == 6


def test_saved_brightness_is_accepted_and_out_of_range_is_dropped():
    from custom_components.noma_connect.local_cache import clean_assumed_state

    assert clean_assumed_state({"brightness": 50, "power": True})["brightness"] == 50
    assert clean_assumed_state({"brightness": 140}) is None
