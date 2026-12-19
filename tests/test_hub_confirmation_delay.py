"""Hub confirmation must not burn a full verify timeout on partial
reports or a dropped status query (the ~3.4s confirmations)."""

import asyncio
import time
from types import SimpleNamespace

import pytest

import custom_components.noma_connect.api as module
from custom_components.noma_connect.api import NomaClient, NomaApiError
from custom_components.noma_connect.const import OP_DIMMER, OP_POWER
from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame


def account():
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True)
    c.devices = {d.key: d}
    c.command_path.interval = 0
    # Verification tests use a fast clock; hub scheduling is tested separately.
    c.hub_status_path.interval = 0
    sends = []
    c._mqtt = SimpleNamespace(connected=True, publish=lambda endpoint, frame: None)
    return c, d, sends


def replying(c, d, sends, on_read):
    """Publish stub: on_read(read_count) -> updates dict or None (dropped)."""
    reads = 0

    def publish(endpoint, frame):
        nonlocal reads
        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            reads += 1
            updates = on_read(reads)
            if updates is not None:
                asyncio.get_running_loop().call_soon(
                    c._apply_updates, [StateUpdate(d.key, updates)]
                )

    c._mqtt.publish = publish


@pytest.mark.asyncio
async def test_partial_report_missing_expected_field_does_not_confirm(monkeypatch):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c, d, sends = account()
    # Brightness command expects power+brightness; power alone is partial.
    replying(c, d, sends, lambda reads: {"power": True})
    with pytest.raises(NomaApiError, match="three attempts"):
        await c.async_control(d, lambda target: c.set_brightness(target, 60))
    assert sends == [OP_DIMMER, 0xA6, 0xA6, 0xA6]
    assert not c._verifications


@pytest.mark.asyncio
async def test_mismatched_partial_report_resolves_promptly_then_retries():
    c, d, sends = account()
    # First read: partial mismatch (still on). Second: partial match.
    # With the default 3s timeout, prompt resolution is the only way
    # this finishes well under a second.
    replying(
        c, d, sends,
        lambda reads: {"power": reads == 1},
    )
    started = time.monotonic()
    await asyncio.wait_for(
        c.async_control(d, lambda target: c.set_power(target, False)), 2
    )
    assert time.monotonic() - started < 1
    assert sends == [OP_POWER, 0xA6, 0xA6]
    assert d.power is False


@pytest.mark.asyncio
async def test_dropped_first_read_reasks_within_same_attempt(monkeypatch):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.6)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.05)
    c, d, sends = account()
    # Hub drops/coalesces the first status query, answers the re-ask.
    replying(c, d, sends, lambda reads: None if reads == 1 else {"power": False})
    started = time.monotonic()
    await c.async_control(d, lambda target: c.set_power(target, False))
    elapsed = time.monotonic() - started
    # Confirmed on the re-ask, well under one full attempt budget.
    assert elapsed < 0.6
    assert sends == [OP_POWER, 0xA6, 0xA6]
    assert d.power is False


@pytest.mark.asyncio
async def test_total_budget_unchanged_when_no_reply_ever_arrives(monkeypatch):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.15)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.05)
    c, d, sends = account()
    replying(c, d, sends, lambda reads: None)
    started = time.monotonic()
    with pytest.raises(NomaApiError, match="three attempts"):
        await c.async_control(d, lambda target: c.set_power(target, False))
    elapsed = time.monotonic() - started
    # Three attempts x budget, plus the short grace that accepts a reply
    # arriving just after each deadline, with re-asks inside each attempt.
    assert 0.4 <= elapsed < 1.4
    assert sends[0] == OP_POWER
    assert sends.count(0xA6) > 3
    assert d.power is True
    assert not c._verifications


@pytest.mark.asyncio
async def test_superseded_wait_still_returns_promptly():
    c, d, sends = account()
    # Only the second command's read gets a reply.
    replying(c, d, sends, lambda reads: None if reads == 1 else {"power": True})
    first = asyncio.create_task(
        c.async_control(d, lambda target: c.set_power(target, False))
    )
    await asyncio.sleep(0.05)  # first is inside its verify wait
    started = time.monotonic()
    await asyncio.wait_for(
        asyncio.gather(
            first, c.async_control(d, lambda target: c.set_power(target, True))
        ),
        2,
    )
    assert time.monotonic() - started < 1
    assert d.power is True
    assert not c._verifications


@pytest.mark.asyncio
async def test_stale_mismatches_do_not_exhaust_attempts_before_fresh_report(monkeypatch):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.15)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.01)
    c, d, sends = account()
    replying(c, d, sends, lambda reads: {"power": reads <= 4})
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert d.power is False
    assert sends.count(OP_POWER) == 1
    assert sends.count(0xA6) >= 5


@pytest.mark.asyncio
async def test_mismatches_keep_read_cadence_and_log_only_field_names(monkeypatch, caplog):
    import logging
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.3)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.03)
    caplog.set_level(logging.DEBUG)
    c, d, sends = account()
    times = []
    def reply(reads):
        times.append(time.monotonic())
        return {"power": reads < 4}
    replying(c, d, sends, reply)
    await c.async_control(d, lambda target: c.set_power(target, False))
    assert len(times) == 4
    assert all(b - a >= 0.025 for a, b in zip(times, times[1:]))
    assert "mismatch_fields=power" in caplog.text
    assert d.mac not in caplog.text and d.hub_mac not in caplog.text
    assert sends.count(OP_POWER) == 1
