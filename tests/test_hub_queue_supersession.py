"""Rapid-tap regression against the v0.4.14 report; synthetic endpoints only."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame


@pytest.mark.asyncio
async def test_eighteen_writes_do_not_wait_for_eighteen_confirmations(caplog):
    caplog.set_level(logging.DEBUG)
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True)
    c.devices = {d.key: d}
    writes = []
    complete = asyncio.Event()
    def publish(endpoint, frame):
        opcode, data = dexor_frame(frame[12:])
        if opcode == 0xBD:
            writes.append(bool(data[0]))
            if len(writes) == 18:
                complete.set()
    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    tasks = [asyncio.create_task(c.async_control(d, lambda target, value=bool((i+1) % 2): c.set_power(target, value))) for i in range(18)]
    try:
        await asyncio.wait_for(complete.wait(), 1)
        async def dispatched_off():
            while d.power is not False:
                await asyncio.sleep(0)
        await asyncio.wait_for(dispatched_off(), 1)
        # No readbacks yet. Every requested write has reached the fake wire,
        # and the latest dispatched intent is visible while confirmation waits.
        assert writes == [bool((i+1) % 2) for i in range(18)]
        assert d.power is False
        assert "power" in d.assumed_fields
        assert len(c._verifications) == 1
        c._apply_updates([StateUpdate(d.key, {"power": False, "brightness": 50, "theme": 6})])
        await asyncio.wait_for(asyncio.gather(*tasks), 1)
        assert d.power is False
        assert not c._verifications
        assert sum("event=complete" in r.message and "outcome=superseded" in r.message for r in caplog.records) == 17
        assert "superseded_by=" in caplog.text
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_old_confirmation_cleanup_does_not_remove_latest_transaction():
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True)
    c.devices = {d.key: d}
    read = asyncio.Event()
    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        if opcode == 0xA6:
            read.set()
    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    first = asyncio.create_task(c.async_control(d, lambda target: c.set_power(target, False)))
    await asyncio.wait_for(read.wait(), 1)
    previous = c._verifications[d.key]
    second_sent = asyncio.Event()
    original_publish = c._mqtt.publish
    def second_publish(endpoint, frame):
        original_publish(endpoint, frame)
        if dexor_frame(frame[12:])[0] == 0xBD:
            second_sent.set()
    c._mqtt.publish = second_publish
    second = asyncio.create_task(c.async_control(d, lambda target: c.set_power(target, False)))
    try:
        await asyncio.sleep(0)
        await asyncio.wait_for(first, 1)
        assert c._verifications[d.key] is not previous
        assert previous["superseded"]
        await asyncio.wait_for(second_sent.wait(), 1)
        c._apply_updates([StateUpdate(d.key, {"power": False, "brightness": 50, "theme": 6})])
        await asyncio.wait_for(second, 1)
        assert d.power is False
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
