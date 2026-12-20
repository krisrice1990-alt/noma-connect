"""Independent fake endpoints; no hardware commands."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.const import OP_POWER, OP_READ_STATUS
from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame


@pytest.mark.asyncio
@pytest.mark.parametrize("same_hub", [False, True])
async def test_waiting_light_does_not_block_another_light_or_gen1(same_hub):
    c = NomaClient(None, "", "")
    a = NomaDevice("001122334455", hub_mac="111111111111", online=True, power=True)
    b = NomaDevice("AABBCCDDEEFF", hub_mac=a.hub_mac if same_hub else "222222222222", online=True, power=True)
    direct = NomaDevice("333333333333", online=True, power=True)
    c.devices = {d.key: d for d in (a, b, direct)}
    c.command_path.interval = 0
    first_read = asyncio.Event()
    def publish(endpoint, frame):
        if endpoint == direct.mac:
            return
        target = frame[6:12].hex().upper()
        opcode, _ = dexor_frame(frame[12:])
        if opcode == OP_READ_STATUS:
            if target == a.key:
                first_read.set()  # This endpoint never replies.
            else:
                asyncio.get_running_loop().call_soon(c._apply_updates, [StateUpdate(b.key, {
                    "power": False, "brightness": 50, "theme": 6})])
    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    stuck = asyncio.create_task(c.async_control(a, lambda d: c.set_power(d, False)))
    try:
        await asyncio.wait_for(first_read.wait(), 1)
        await asyncio.wait_for(asyncio.gather(
            c.async_control(b, lambda d: c.set_power(d, False)),
            c.async_control(direct, lambda d: c.set_power(d, False)),
        ), 1)
        assert b.power is False and direct.power is False
        # The waiting light shows the dispatched intent immediately, but
        # the service call still waits for a matching report.
        assert a.power is False and "power" in a.assumed_fields and not stuck.done()
        assert set(c._verifications) == {a.key}
    finally:
        stuck.cancel()
        await asyncio.gather(stuck, return_exceptions=True)
    assert not c._verifications
    assert a.power is True


@pytest.mark.asyncio
async def test_two_pending_hubs_do_not_cross_confirm_and_unload_cancels_both():
    c = NomaClient(None, "", "")
    devices = [NomaDevice("001122334455", hub_mac="111111111111", online=True, power=True),
               NomaDevice("AABBCCDDEEFF", hub_mac="222222222222", online=True, power=True)]
    c.devices = {d.key: d for d in devices}
    c.command_path.interval = 0
    ready = {d.key: asyncio.Event() for d in devices}
    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        if opcode == OP_READ_STATUS:
            ready[frame[6:12].hex().upper()].set()
    c._mqtt = SimpleNamespace(connected=True, publish=publish, async_disconnect=AsyncMock())
    tasks = [asyncio.create_task(c.async_control(d, lambda target: c.set_power(target, False))) for d in devices]
    await asyncio.wait_for(asyncio.gather(*(e.wait() for e in ready.values())), 1)
    assert len(c._verifications) == 2
    c._apply_updates([StateUpdate(devices[1].key, {"power": False, "brightness": 50, "theme": 6})])
    assert not c._verifications[devices[0].key]["event"].is_set()
    await c.async_stop()
    assert all(t.done() for t in tasks)
    assert not c._verifications


@pytest.mark.asyncio
async def test_same_hub_status_reads_follow_app_cadence_without_holding_wire():
    from custom_components.noma_connect.protocol import build_frame
    c = NomaClient(None, "", "")
    devices = [NomaDevice("001122334455", hub_mac="111111111111"),
               NomaDevice("AABBCCDDEEFF", hub_mac="111111111111")]
    clock = [0.0]
    wire_times = []
    async def sleep(delay):
        clock[0] += delay
        await asyncio.sleep(0)
    c.hub_status_path.clock = lambda: clock[0]
    c.hub_status_path.sleep = sleep
    c._mqtt = SimpleNamespace(publish=lambda endpoint, payload: wire_times.append(clock[0]))
    await asyncio.gather(*(c._async_send_paced(d, build_frame(OP_READ_STATUS)) for d in devices * 3))
    assert len(wire_times) == 6
    assert wire_times == [i * 0.5 for i in range(6)]


@pytest.mark.asyncio
async def test_status_sweep_on_other_hub_does_not_wait_for_busy_light():
    c = NomaClient(None, "", "")
    a = NomaDevice("001122334455", hub_mac="111111111111")
    b = NomaDevice("AABBCCDDEEFF", hub_mac="222222222222")
    c.devices = {d.key: d for d in (a, b)}
    c.command_path.interval = 0
    other_sent = asyncio.Event()
    c._mqtt = SimpleNamespace(publish=lambda endpoint, payload: other_sent.set() if endpoint == b.hub_mac else None)
    lock = c._control_locks.setdefault(a.key, asyncio.Lock())
    await lock.acquire()
    sweep = asyncio.create_task(c._request_status_sweep())
    try:
        await asyncio.wait_for(other_sent.wait(), 1)
        await asyncio.wait_for(asyncio.shield(sweep), 1)
    finally:
        lock.release()
        await sweep
