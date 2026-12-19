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
    d = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True)
    c.devices = {d.key: d}
    c.command_path.interval = 0
    # Verification tests use a fast clock; hub scheduling is tested separately.
    c.hub_status_path.interval = 0
    physical = {"power": True}
    sends = []

    def publish(endpoint, frame):
        opcode, payload = dexor_frame(frame[12:] if d.hub_mac else frame)
        sends.append(opcode)
        if opcode == OP_POWER:
            assert d.power is True  # no optimistic success
            physical["power"] = bool(payload[0])
            c._apply_updates([StateUpdate(d.key, {"power": True})])  # old feedback
        if opcode == 0xA6 and reply:
            asyncio.get_running_loop().call_soon(
                c._apply_updates, [StateUpdate(d.key, dict(physical, brightness=50, theme=6))]
            )

    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    return c, d, sends


@pytest.mark.asyncio
async def test_power_requires_fresh_matching_readback_and_drops_old_report():
    c, d, sends = account()
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6]
    assert d.power is False
    assert not c._verifications


@pytest.mark.asyncio
async def test_missing_reply_retries_three_times_then_errors_without_false_success(
    monkeypatch,
):
    import custom_components.noma_connect.api as module

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account(reply=False)
    with pytest.raises(NomaApiError, match="three attempts"):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6, 0xA6, 0xA6]
    assert d.power is True
    assert not c._verifications


@pytest.mark.asyncio
async def test_unload_cancels_verification_and_never_sends_a_late_retry():
    from unittest.mock import AsyncMock

    c, d, sends = account(reply=False)
    c._mqtt.async_disconnect = AsyncMock()
    task = asyncio.create_task(
        c.async_control(d, lambda target: c.set_power(target, False))
    )
    async def wait_for_read():
        while 0xA6 not in sends:
            await asyncio.sleep(0)
    await asyncio.wait_for(wait_for_read(), 1)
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

    path = CommandPath(interval=0.5, clock=lambda: now, sleep=sleep)
    for kind in ["control", "read", "keepalive", "cloud"]:
        await path.send("hub", lambda: writes.append((kind, now)))
    assert [t for _, t in writes] == [100, 100.5, 101, 101.5]
    await path.send("other hub", lambda: writes.append(("independent", now)))
    assert writes[-1][1] == 101.5


@pytest.mark.asyncio
async def test_hub_partial_power_report_confirms_power_only_command():
    # A report carrying every expected field confirms, even without the
    # brightness/theme a full A6 readback would include; demanding all
    # three burned the whole verify timeout on partial reports.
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
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert d.power is False
    assert sends == [OP_POWER, 0xA6]


@pytest.mark.asyncio
async def test_hub_mismatch_retries_read_then_accepts_one_full_matching_reply():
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
    assert sends == [OP_POWER, 0xA6, 0xA6]
    assert d.power is False


@pytest.mark.asyncio
async def test_gen1_accepts_real_power_reply_during_control_without_a6():
    from custom_components.noma_connect.protocol import parse_message

    c, d, sends = account()
    d.hub_mac = None

    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame)
        sends.append(opcode)
        assert d.power is True
        asyncio.get_running_loop().call_soon(
            c._apply_updates, parse_message(d.mac, b"switch\x00")
        )

    c._mqtt.publish = publish
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER]
    assert d.power is False


@pytest.mark.asyncio
async def test_gen1_brightness_needs_brightness_report_not_unchanged_power():
    from custom_components.noma_connect.protocol import parse_message

    c, d, sends = account()
    d.hub_mac = None

    def publish(endpoint, frame):
        sends.append(dexor_frame(frame)[0])
        asyncio.get_running_loop().call_soon(
            c._apply_updates, parse_message(d.mac, b"bright\x3c")
        )

    c._mqtt.publish = publish
    await c.async_control(d, lambda target: c.set_brightness(target, 60))
    assert sends == [OP_DIMMER]
    assert d.brightness == 60
    assert d.power is True


@pytest.mark.asyncio
async def test_gen1_presence_alone_never_confirms_power(monkeypatch):
    import custom_components.noma_connect.api as module

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    d.hub_mac = None
    d.power = None

    def publish(endpoint, frame):
        sends.append(dexor_frame(frame)[0])
        asyncio.get_running_loop().call_soon(
            c._apply_updates, [StateUpdate(d.key, {"online": True})]
        )

    c._mqtt.publish = publish
    await c.async_control(d, lambda target: c.set_power(target, False))
    await asyncio.sleep(0)
    assert sends == [OP_POWER]
    assert d.power is False
    assert d.assumed_fields == ["power"]


@pytest.mark.asyncio
async def test_concurrent_writes_are_ordered_and_use_previous_dispatched_intent():
    c, d, sends = account()

    def publish(endpoint, frame):
        opcode, payload = dexor_frame(frame[12:] if d.hub_mac else frame)
        sends.append(opcode)
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(
                c._apply_updates,
                [StateUpdate(d.key, {"power": False, "brightness": 60, "theme": 6})],
            )

    c._mqtt.publish = publish

    def second(target):
        assert target.power is False
        c.set_brightness(target, 60)

    await asyncio.gather(
        c.async_control(d, lambda target: c.set_power(target, False)),
        c.async_control(d, second),
    )
    assert sends == [OP_POWER, 0xA6, OP_DIMMER, 0xA6]
    assert d.power is False
    assert d.brightness == 60


@pytest.mark.asyncio
async def test_failed_wire_write_still_consumes_pacing_budget():
    now = 0.0

    async def sleep(delay):
        nonlocal now
        now += delay

    path = CommandPath(interval=0.5, clock=lambda: now, sleep=sleep)

    def uncertain_write():
        raise OSError("drain failed")

    with pytest.raises(OSError):
        await path.send("hub", uncertain_write)
    await path.send("hub", lambda: None)
    assert now == 0.5


@pytest.mark.asyncio
async def test_gen1_reply_before_local_send_returns_is_preserved():
    from custom_components.noma_connect.protocol import parse_message
    from unittest.mock import AsyncMock

    c, d, sends = account()
    d.hub_mac = None

    async def send(endpoint, payload, on_sent=None):
        sends.append(dexor_frame(payload)[0])
        on_sent()
        # Model the receive task running while writer.drain is pending.
        c._apply_updates(parse_message(d.mac, b"switch\x00"))
        await asyncio.sleep(0)
        return True

    c.local = SimpleNamespace(connected=lambda endpoint: True, async_send=AsyncMock(side_effect=send))
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER]
    assert d.power is False


@pytest.mark.asyncio
async def test_gen1_real_report_overrides_command_assumption(monkeypatch):
    import custom_components.noma_connect.api as module
    from custom_components.noma_connect.protocol import parse_message

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    d.hub_mac = None

    def publish(endpoint, payload):
        sends.append(dexor_frame(payload)[0])
        asyncio.get_running_loop().call_soon(
            c._apply_updates, parse_message(d.mac, b"switch\x01")
        )

    c._mqtt.publish = publish
    await c.async_control(d, lambda target: c.set_power(target, False))
    await asyncio.sleep(0)
    assert d.power is True
    assert d.assumed_fields == []
    assert sends == [OP_POWER]


@pytest.mark.asyncio
async def test_blocked_gen1_dispatch_does_not_block_verified_hub():
    c, child, sends = account()
    direct = NomaDevice("112233445566", online=True)
    c.devices[direct.key] = direct
    started, release = asyncio.Event(), asyncio.Event()
    original_send = c._async_send_paced

    async def send(device, frame, on_sent=None):
        if device.key == direct.key:
            started.set()
            await release.wait()
            if on_sent:
                on_sent()
        else:
            await original_send(device, frame, on_sent=on_sent)

    c._async_send_paced = send
    gen1 = asyncio.create_task(c.async_control(direct, lambda d: c.set_power(d, False)))
    try:
        await started.wait()
        await asyncio.wait_for(c.async_control(child, lambda d: c.set_power(d, False)), 1)
        assert child.power is False
        assert not gen1.done()
    finally:
        release.set()
        await gen1
    assert direct.power is False
    assert direct.assumed_fields == ["power"]


@pytest.mark.asyncio
async def test_gen1_failed_dispatch_does_not_apply_commanded_state():
    c, d, _ = account()
    d.hub_mac = None
    c._mqtt.publish = Mock(side_effect=OSError("test write failure"))
    with pytest.raises(OSError):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert d.power is True
    assert d.assumed_fields == []
    assert c._gen1_reports == {}


@pytest.mark.asyncio
async def test_real_power_clears_assumption_even_when_value_matches():
    c, d, _ = account()
    d.hub_mac = None
    c._mqtt.publish = Mock()
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert d.power is False and d.assumed_fields == ["power"]
    c._apply_updates([StateUpdate(d.key, {"power": False})])
    assert d.power is False and d.assumed_fields == []


@pytest.mark.asyncio
async def test_delayed_colour_verification_retries_reads_without_replaying_writes(monkeypatch):
    import custom_components.noma_connect.api as module
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    reads = 0
    def publish(endpoint, frame):
        nonlocal reads
        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            reads += 1
            if reads > 1:
                asyncio.get_running_loop().call_soon(c._apply_updates, [StateUpdate(d.key, {
                    "power": True, "brightness": 50, "theme": 46, "effect": 1,
                    "rgb": (12, 34, 56)})])
    c._mqtt.publish = publish
    def colour_and_power(target):
        c.set_rgb(target, (12, 34, 56))
        c.set_power(target, True)
    await c.async_control(d, colour_and_power)
    # Same three-frame write sequence as the reporter's slow transactions,
    # but a missing first reply causes only another read, never another write.
    assert sends == [0xA0, 0xCD, OP_POWER, 0xA6, 0xA6]
    assert d.rgb == (12, 34, 56)
    assert not d.assumed_fields


@pytest.mark.asyncio
async def test_all_mismatched_reports_fail_without_replaying_write(monkeypatch):
    import custom_components.noma_connect.api as module
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(c._apply_updates, [StateUpdate(d.key, {
                "power": True, "brightness": 50, "theme": 6})])
    c._mqtt.publish = publish
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6, 0xA6, 0xA6]
    assert d.power is True


@pytest.mark.asyncio
async def test_full_matching_report_before_final_write_dispatch_cannot_confirm(monkeypatch):
    import custom_components.noma_connect.api as module
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == OP_POWER:
            # Even an apparently matching full report arriving before the
            # read dispatch cannot satisfy the pending command.
            c._apply_updates([StateUpdate(d.key, {
                "power": False, "brightness": 50, "theme": 6})])
    c._mqtt.publish = publish
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER, 0xA6, 0xA6, 0xA6]
    assert d.power is True


@pytest.mark.asyncio
async def test_first_matching_report_releases_light_without_second_query():
    c, d, sends = account()
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends.count(0xA6) == 1
    assert d.power is False
    assert not c._verifications


@pytest.mark.asyncio
async def test_post_write_complete_report_avoids_unnecessary_status_query():
    c, d, sends = account()
    async def send(target, frame, on_sent=None):
        opcode, _ = dexor_frame(frame)
        sends.append(opcode)
        assert opcode == OP_POWER  # No A6 should be required.
        if on_sent:
            on_sent()
        c._apply_updates([StateUpdate(d.key, {"power": False, "brightness": 50, "theme": 6})])
        await asyncio.sleep(0)  # Report delivered while the write drains.
    c._async_send_paced = send
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert sends == [OP_POWER]
    assert d.power is False
    assert not d.assumed_fields
