"""Synthetic logging/privacy tests; no network or physical controls."""
import asyncio
import logging
import traceback
from types import SimpleNamespace
from unittest.mock import Mock

import aiohttp
import pytest
from custom_components.noma_connect import logging_utils
from custom_components.noma_connect.api import NomaClient, NomaDevice, NomaRestClient, NomaApiError, NomaMqttClient
from custom_components.noma_connect.protocol import build_frame, dexor_frame, StateUpdate, log_packet


@pytest.fixture(autouse=True)
def fresh_samples(monkeypatch):
    monkeypatch.setattr(logging_utils, "_samples", {})


@pytest.mark.asyncio
async def test_trace_covers_dispatch_and_readback_without_private_values(caplog):
    caplog.set_level(logging.DEBUG)
    c = NomaClient(None, "secret@example.invalid", "secret-password")
    d = NomaDevice("001122334455", name="PRIVATE NAME", hub_mac="AABBCCDDEEFF", online=True, power=True)
    c.devices = {d.key: d}
    c.command_path.interval = 0
    # Verification tests use a fast clock; hub scheduling is tested separately.
    c.hub_status_path.interval = 0
    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(c._apply_updates, [StateUpdate(d.key, {
                "power": False, "brightness": 50, "theme": 6})])
    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    await c.async_control(d, lambda target: c.set_power(target, False))
    text = caplog.text
    for event in ["queued", "acquired", "wire_queued", "wire_ready", "dispatched", "wire_result", "read_request", "read_result", "complete"]:
        assert f"event={event}" in text
    assert "transport=mqtt" in text and "outcome=matched" in text
    assert "queue_ms=" in text and "pacing_ms=" in text and "wire_ms=" in text
    transactions = {r.message.split("transaction=")[1].split()[0] for r in caplog.records if "NOMA command " in r.message}
    assert len(transactions) == 1
    for secret in [d.mac, d.hub_mac, d.name, "secret@example.invalid", "secret-password", "rgb=(", "power=False"]:
        assert secret not in text
    assert logging_utils.COMMAND_TRACE.get() is None


@pytest.mark.asyncio
async def test_command_transport_error_has_no_private_traceback(caplog):
    caplog.set_level(logging.DEBUG)
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", online=True, power=True)
    c.devices = {d.key: d}
    c._mqtt = SimpleNamespace(connected=True)
    async def fail(*args, **kwargs):
        raise OSError("secret-token https://private.invalid/?token=private 192.0.2.33")
    c._async_send_paced = fail
    with pytest.raises(OSError) as caught:
        await c.async_control(d, lambda target: c.set_power(target, False))
    text = caplog.text + "".join(traceback.format_exception(caught.value))
    assert "reason=" not in str(caught.value)
    for secret in ["secret-token", "private.invalid", "192.0.2.33"]:
        assert secret not in text
    assert "outcome=failed error=network" in caplog.text
    assert logging_utils.COMMAND_TRACE.get() is None


@pytest.mark.asyncio
async def test_rest_error_suppresses_private_exception_chain():
    session = SimpleNamespace(post=Mock(side_effect=aiohttp.ClientConnectionError("secret-token private.invalid")))
    rest = NomaRestClient(session, "secret-email", "secret-password")
    with pytest.raises(NomaApiError) as caught:
        await rest.async_login()
    text = "".join(traceback.format_exception(caught.value))
    assert "secret-token" not in text and "private.invalid" not in text


def test_heartbeats_sampled_but_full_reports_retained(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    clock = [0.0]
    monkeypatch.setattr(logging_utils, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    for _ in range(20):
        log_packet("lan", "001122334455", b"mac001122334455a")
    assert caplog.text.count("kind=mac") == 1
    clock[0] = 61
    log_packet("lan", "001122334455", b"mac001122334455a")
    assert "suppressed=19" in caplog.text
    report = b"Bdata" + bytes.fromhex("AABBCCDDEEFF") + build_frame(0xA6, bytes([1, 50, 0, 4, 6, 0, 0, 0, 255]), key=7)
    for _ in range(3):
        log_packet("lan", "001122334455", report)
    assert caplog.text.count("kind=Bdata") == 3


@pytest.mark.asyncio
async def test_background_failure_and_mqtt_callback_do_not_print_exception_text(caplog):
    caplog.set_level(logging.DEBUG)
    async def fail():
        raise ValueError("secret-token private.invalid")
    task = asyncio.create_task(fail())
    await asyncio.gather(task, return_exceptions=True)
    logging_utils.background_done(task, logging.getLogger(__name__), "status_poll")
    receiver = NomaMqttClient(asyncio.get_running_loop(), lambda _: None, lambda _: None)
    class BadMessage:
        @property
        def topic(self):
            raise ValueError("secret-token private.invalid")
    receiver._handle_message(None, None, BadMessage())
    assert "background task stopped" in caplog.text
    assert "callback failed" in caplog.text
    assert "secret-token" not in caplog.text and "private.invalid" not in caplog.text


@pytest.mark.asyncio
async def test_concurrent_commands_have_separate_transactions(caplog):
    caplog.set_level(logging.DEBUG)
    c = NomaClient(None, "", "")
    devices = [NomaDevice("001122334455", online=True, power=True),
               NomaDevice("AABBCCDDEEFF", online=True, power=True)]
    c.devices = {d.key: d for d in devices}
    c.command_path.interval = 0
    # Verification tests use a fast clock; hub scheduling is tested separately.
    c.hub_status_path.interval = 0
    c._mqtt = SimpleNamespace(connected=True, publish=Mock())
    await asyncio.gather(*(c.async_control(d, lambda target: c.set_power(target, False)) for d in devices))
    records = [r.message for r in caplog.records if "event=complete" in r.message]
    assert len(records) == 2
    assert len({t.split("transaction=")[1].split()[0] for t in records}) == 2
    assert all("outcome=assumed" in t for t in records)
    assert logging_utils.COMMAND_TRACE.get() is None


@pytest.mark.asyncio
async def test_timeouts_and_retries_are_traceable(caplog, monkeypatch):
    from custom_components.noma_connect import api
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(api, "CONTROL_VERIFY_TIMEOUT", 0.001)
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", online=True, power=True)
    c.devices = {d.key: d}
    c.command_path.interval = 0
    # Verification tests use a fast clock; hub scheduling is tested separately.
    c.hub_status_path.interval = 0
    c._mqtt = SimpleNamespace(connected=True, publish=Mock())
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda target: c.set_power(target, False))
    assert caplog.text.count("event=read_result") == 3
    for attempt in (1, 2, 3):
        assert f"event=attempt" in caplog.text and f"attempt={attempt}" in caplog.text
    assert "outcome=timeout" in caplog.text
    assert "event=complete" in caplog.text and "outcome=failed" in caplog.text
    assert logging_utils.COMMAND_TRACE.get() is None


@pytest.mark.asyncio
async def test_queued_cancellation_is_logged_without_dispatch(caplog):
    caplog.set_level(logging.DEBUG)
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", online=True, power=True)
    lock = c._gen1_locks.setdefault(d.key, asyncio.Lock())
    await lock.acquire()
    task = asyncio.create_task(c.async_control(d, lambda target: c.set_power(target, False)))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    lock.release()
    assert "outcome=cancelled" in caplog.text
    assert "event=dispatched" not in caplog.text
    assert not c._control_tasks


def test_unchanged_online_reports_are_sampled_but_changes_are_not(caplog):
    caplog.set_level(logging.DEBUG)
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", online=True)
    c.devices = {d.key: d}
    for _ in range(20):
        c._apply_updates([StateUpdate(d.key, {"online": True})])
    assert caplog.text.count("NOMA state report fields") == 1
    c._apply_updates([StateUpdate(d.key, {"online": False})])
    assert caplog.text.count("NOMA state report fields") == 2
    assert not d.online


@pytest.mark.asyncio
async def test_iq_write_trace_has_no_serial_property_value_or_name(caplog):
    from unittest.mock import AsyncMock
    from custom_components.noma_connect.iq.api import AylaTransport
    from custom_components.noma_connect.iq.model import DeviceState
    caplog.set_level(logging.DEBUG)
    transport = AylaTransport(None)
    transport.request = AsyncMock(return_value={"datapoint": {"value": 1}})
    device = DeviceState("PRIVATE-DSN", "plug-1", "PRIVATE NAME", {
        "outlet1": {"value": 0, "base_type": "boolean", "read_only": False}})
    await transport.write(device, [("outlet1", 1)])
    assert "transport=ayla_cloud" in caplog.text
    assert "outcome=acknowledged" in caplog.text
    for secret in ["PRIVATE-DSN", "PRIVATE NAME", "outlet1"]:
        assert secret not in caplog.text
    assert logging_utils.COMMAND_TRACE.get() is None


@pytest.mark.asyncio
async def test_background_reads_do_not_inherit_command_trace():
    from unittest.mock import AsyncMock
    c = NomaClient(None, "", "")
    c._mqtt = SimpleNamespace(connected=True)
    seen = []
    async def sweep():
        seen.append(logging_utils.COMMAND_TRACE.get())
    c._request_status_sweep = AsyncMock(side_effect=sweep)
    token = logging_utils.COMMAND_TRACE.set({"transaction": "parent"})
    try:
        c.request_all_status()
        await c._status_task
        assert seen == [None]
        assert logging_utils.COMMAND_TRACE.get() == {"transaction": "parent"}
    finally:
        logging_utils.COMMAND_TRACE.reset(token)


def test_repeated_identity_rejections_are_sampled(monkeypatch, caplog):
    from custom_components.noma_connect import local
    caplog.set_level(logging.DEBUG)
    clock = [0]
    monkeypatch.setattr(local, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    listener = local.ChristmasLocal("127.0.0.1")
    for _ in range(20):
        listener._reject("invalid_identity")
    assert caplog.text.count("reason=invalid_identity") == 1
    clock[0] = 61
    listener._reject("invalid_identity")
    assert "suppressed=19" in caplog.text
