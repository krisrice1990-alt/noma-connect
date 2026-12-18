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
