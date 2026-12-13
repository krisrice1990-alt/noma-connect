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
    client.local = object()
    client.devices = {str(i): NomaDevice(str(i)) for i in range(6)}
    now = 0.0
    sends = []

    async def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    client._send = lambda d, f: sends.append((now, d.key, dexor_frame(f)))
    client.request_all_status()
    task = client._status_task
    client.request_all_status()
    assert client._status_task is task
    await task
    assert [t for t, _, _ in sends] == [0, .5, 1, 1.5, 2, 2.5]
    assert all(frame == (0xA6, b"") for _, _, frame in sends)
    assert all(d.power is None for d in client.devices.values())


@pytest.mark.asyncio
async def test_unload_cancels_pending_status_requests(monkeypatch):
    import custom_components.noma_connect.api as module
    client = NomaClient(None, "", "")
    client.local = object()
    client.devices = {str(i): NomaDevice(str(i)) for i in range(3)}
    waiting = asyncio.Event()
    stop = asyncio.Event()

    async def sleep(delay):
        waiting.set()
        await stop.wait()

    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    client._send = Mock()
    client.request_all_status()
    task = client._status_task
    await waiting.wait()
    await client.async_stop()
    assert task.cancelled()
    assert client._send.call_count == 1
