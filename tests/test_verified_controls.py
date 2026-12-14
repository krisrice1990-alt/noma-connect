"""Simulated devices only; verify reports rather than optimistic setters."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from custom_components.noma_connect.api import NomaClient, NomaApiError
from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame
from custom_components.noma_connect.command_path import CommandPath
from custom_components.noma_connect.const import OP_POWER, OP_DIMMER


def account(reply=True):
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", online=True, power=True)
    c.devices = {d.key: d}
    c.command_path.interval = 0
    physical = {"power": True}
    sends = []

    def publish(endpoint, frame):
        opcode, payload = dexor_frame(frame)
        sends.append(opcode)
        if opcode == OP_POWER:
            assert d.power is True  # no optimistic success
            physical["power"] = bool(payload[0])
            c._apply_updates([StateUpdate(d.key, {"power": True})])  # old feedback
        if opcode == 0xA6 and reply:
            asyncio.get_running_loop().call_soon(
                c._apply_updates, [StateUpdate(d.key, dict(physical))]
            )

    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    return c, d, sends


@pytest.mark.asyncio
async def test_power_requires_fresh_matching_readback_and_drops_old_report():
    c, d, sends = account()
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6, 0xA6]
    assert d.power is False
    assert c._verification is None


@pytest.mark.asyncio
async def test_missing_reply_retries_three_times_then_errors_without_false_success(
    monkeypatch,
):
    import custom_components.noma_connect.api as module

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account(reply=False)
    with pytest.raises(NomaApiError, match="three attempts"):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6] * 3
    assert d.power is True
    assert c._verification is None


@pytest.mark.asyncio
async def test_unload_cancels_verification_and_never_sends_a_late_retry():
    from unittest.mock import AsyncMock

    c, d, sends = account(reply=False)
    c._mqtt.async_disconnect = AsyncMock()
    task = asyncio.create_task(
        c.async_control(d, lambda target: c.set_power(target, False))
    )
    await asyncio.sleep(0)
    await c.async_stop()
    assert task.cancelled()
    assert sends == [OP_POWER, 0xA6]
    assert d.power is True


@pytest.mark.asyncio
async def test_shared_endpoint_budget_paces_read_control_and_keepalive():
    now = 100.0
    writes = []

    async def sleep(delay):
        nonlocal now
        now += delay
        await asyncio.sleep(0)

    path = CommandPath(clock=lambda: now, sleep=sleep)
    for kind in ["control", "read", "keepalive", "cloud"]:
        await path.send("hub", lambda: writes.append((kind, now)))
    assert [t for _, t in writes] == [100, 100.5, 101, 101.5]
    await path.send("other hub", lambda: writes.append(("independent", now)))
    assert writes[-1][1] == 101.5


@pytest.mark.asyncio
async def test_hub_partial_power_notification_is_not_a_status_confirmation(monkeypatch):
    import custom_components.noma_connect.api as module

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    d.hub_mac = "AABBCCDDEEFF"

    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(
                c._apply_updates, [StateUpdate(d.key, {"power": False})]
            )

    c._mqtt.publish = publish
    with pytest.raises(NomaApiError, match="three attempts"):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert d.power is True
    assert sends == [OP_POWER, 0xA6] * 3


@pytest.mark.asyncio
async def test_hub_mismatch_retries_and_requires_two_full_matching_replies():
    c, d, sends = account()
    d.hub_mac = "AABBCCDDEEFF"
    reads = 0

    def publish(endpoint, frame):
        nonlocal reads
        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            reads += 1
            reply = {"power": reads == 1, "brightness": 50, "theme": 6}
            asyncio.get_running_loop().call_soon(
                c._apply_updates, [StateUpdate(d.key, reply)]
            )

    c._mqtt.publish = publish
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6, OP_POWER, 0xA6, 0xA6]
    assert d.power is False


@pytest.mark.asyncio
async def test_gen1_verifies_separate_post_read_property_reports():
    c, d, sends = account()

    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame)
        sends.append(opcode)
        if opcode == 0xA6:
            loop = asyncio.get_running_loop()
            loop.call_soon(c._apply_updates, [StateUpdate(d.key, {"power": True})])
            loop.call_soon(c._apply_updates, [StateUpdate(d.key, {"brightness": 60})])

    c._mqtt.publish = publish
    await c.async_control(d, lambda target: c.set_brightness(target, 60))
    assert d.brightness == 60
    assert sends.count(0xA6) == 2


@pytest.mark.asyncio
async def test_concurrent_controls_are_serialized_and_use_confirmed_previous_state():
    c, d, sends = account()

    def publish(endpoint, frame):
        opcode, payload = dexor_frame(frame)
        sends.append(opcode)
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(
                c._apply_updates,
                [StateUpdate(d.key, {"power": False, "brightness": 60})],
            )

    c._mqtt.publish = publish

    def second(target):
        assert target.power is False
        c.set_brightness(target, 60)

    await asyncio.gather(
        c.async_control(d, lambda target: c.set_power(target, False)),
        c.async_control(d, second),
    )
    assert sends == [OP_POWER, 0xA6, 0xA6, OP_DIMMER, 0xA6, 0xA6]
    assert d.power is False
    assert d.brightness == 60


@pytest.mark.asyncio
async def test_failed_wire_write_still_consumes_pacing_budget():
    now = 0.0

    async def sleep(delay):
        nonlocal now
        now += delay

    path = CommandPath(clock=lambda: now, sleep=sleep)

    def uncertain_write():
        raise OSError("drain failed")

    with pytest.raises(OSError):
        await path.send("hub", uncertain_write)
    await path.send("hub", lambda: None)
    assert now == 0.5
