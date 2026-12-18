"""Read-only status sweeps preserve APK spacing and never invent power."""

import asyncio
from unittest.mock import Mock
import pytest
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.protocol import NomaDevice, dexor_frame


@pytest.mark.asyncio
async def test_status_sweep_is_paced_and_duplicate_triggers_are_coalesced(monkeypatch):
    import custom_components.noma_connect.api as module

    client = NomaClient(None, "", "")
    client._mqtt = Mock(connected=True)
    client.devices = {
        f"{i:012X}": NomaDevice(f"{i:012X}", hub_mac="AABBCCDDEEFF") for i in range(6)
    }
    now = 0.0
    sends = []

    async def sleep(delay):
        nonlocal now
        now += delay

    client.command_path.sleep = sleep
    client.status_sleep = sleep
    client.command_path.clock = lambda: now
    client._mqtt.publish.side_effect = lambda endpoint, frame: sends.append(
        (now, endpoint, dexor_frame(frame[12:]))
    )
    client.request_all_status()
    task = client._status_task
    client.request_all_status()
    assert client._status_task is task
    await task
    assert [t for t, _, _ in sends] == [0, 0.5, 1, 1.5, 2, 2.5]
    assert all(frame == (0xA6, b"") for _, _, frame in sends)
    assert all(d.power is None for d in client.devices.values())


@pytest.mark.asyncio
async def test_unload_cancels_pending_status_requests(monkeypatch):
    import custom_components.noma_connect.api as module

    client = NomaClient(None, "", "")
    client._mqtt = Mock(connected=True)
    client.devices = {
        f"{i:012X}": NomaDevice(f"{i:012X}", hub_mac="AABBCCDDEEFF") for i in range(3)
    }
    waiting = asyncio.Event()
    stop = asyncio.Event()

    async def sleep(delay):
        waiting.set()
        await stop.wait()

    client.command_path.sleep = sleep
    client.status_sleep = sleep
    client._mqtt.publish = Mock()
    client._mqtt.async_disconnect = __import__(
        "unittest.mock", fromlist=["AsyncMock"]
    ).AsyncMock()
    client.request_all_status()
    task = client._status_task
    await waiting.wait()
    publish = client._mqtt.publish
    await client.async_stop()
    assert task.cancelled()
    assert publish.call_count == 1


@pytest.mark.asyncio
async def test_background_read_stagger_does_not_hold_command_wire():
    from custom_components.noma_connect.protocol import build_frame
    client = NomaClient(None, "", "")
    devices = [NomaDevice("111111111111", hub_mac="AABBCCDDEEFF"),
               NomaDevice("222222222222", hub_mac="AABBCCDDEEFF")]
    client.devices = {d.key: d for d in devices}
    waiting, release = asyncio.Event(), asyncio.Event()
    sent = []
    async def pause(delay):
        assert delay == 0.5
        waiting.set()
        await release.wait()
    client.status_sleep = pause
    client._mqtt = Mock(connected=True)
    client._mqtt.publish.side_effect = lambda endpoint, frame: sent.append(dexor_frame(frame[12:])[0])
    task = asyncio.create_task(client._request_status_sweep())
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        await asyncio.wait_for(client._async_send_paced(devices[0], build_frame(0xBD, b"\x01")), 1)
        assert sent == [0xA6, 0xBD]
    finally:
        release.set()
        await task
    assert sent == [0xA6, 0xBD, 0xA6]
