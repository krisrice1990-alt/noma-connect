"""Batch lifetime, ordering, errors and isolation; no network I/O."""
import asyncio

import pytest
from custom_components.noma_connect.hub_batch import HubBatches
from custom_components.noma_connect.protocol import NomaDevice, build_frame, dexor_frame


def device(n, hub="AABBCCDDEEFF"):
    return NomaDevice(f"0011223344{n:02X}", hub_mac=hub)


@pytest.mark.asyncio
async def test_random_frame_keys_merge_by_command_content_and_keep_callbacks():
    calls, sent = [], []
    async def wire(d, frame, targets, callback):
        calls.append((targets, dexor_frame(frame)))
        callback("mqtt")
    batches = HubBatches(wire, dexor_frame)
    await asyncio.gather(*[
        batches.submit(device(i), build_frame(0xBD, b"\x00", key=i),
                       lambda transport, i=i: sent.append((i, transport)))
        for i in range(3)])
    assert calls == [([device(i).mac for i in range(3)], (0xBD, b"\x00"))]
    assert sent == [(i, "mqtt") for i in range(3)]
    assert not batches.tasks and not batches.queues


@pytest.mark.asyncio
async def test_same_child_and_conflicting_writes_are_never_dropped_or_reordered():
    calls = []
    async def wire(d, frame, targets, callback):
        calls.append((targets, dexor_frame(frame)))
    batches = HubBatches(wire, dexor_frame)
    requests = [(device(0), b"\x00"), (device(0), b"\x00"),
                (device(1), b"\x01"), (device(2), b"\x00")]
    await asyncio.gather(*[batches.submit(d, build_frame(0xBD, value), None)
                           for d, value in requests])
    assert calls == [([d.mac], (0xBD, value)) for d, value in requests]


@pytest.mark.asyncio
async def test_failed_group_send_is_not_replayed_and_reaches_every_caller():
    calls = []
    async def wire(d, frame, targets, callback):
        calls.append(targets)
        raise OSError("synthetic transport failure")
    batches = HubBatches(wire, dexor_frame)
    results = await asyncio.gather(*[batches.submit(device(i), build_frame(0xBD, b"\x00"), None)
                                    for i in range(3)], return_exceptions=True)
    assert len(calls) == 1
    assert all(isinstance(result, OSError) for result in results)
    assert not batches.tasks


@pytest.mark.asyncio
async def test_blocked_hub_does_not_block_another_and_stop_cleans_waiters():
    entered, release = asyncio.Event(), asyncio.Event()
    async def wire(d, frame, targets, callback):
        if d.hub_mac == "AABBCCDDEEFF":
            entered.set()
            await release.wait()
    batches = HubBatches(wire, dexor_frame)
    first = asyncio.create_task(batches.submit(device(0), build_frame(0xBD, b"\x00"), None))
    await entered.wait()
    await asyncio.wait_for(batches.submit(device(1, "111111111111"),
                                          build_frame(0xBD, b"\x00"), None), 1)
    await batches.stop()
    result = await asyncio.gather(first, return_exceptions=True)
    assert isinstance(result[0], asyncio.CancelledError)
    assert not batches.tasks and not batches.queues


@pytest.mark.asyncio
async def test_cancelled_before_dispatch_does_not_touch_wire():
    calls = []
    async def wire(d, frame, targets, callback):
        calls.append(targets)
    batches = HubBatches(wire, dexor_frame)
    first = asyncio.create_task(batches.submit(device(0), build_frame(0xBD, b"\x00"), None))
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    await batches.stop()
    assert calls == []
