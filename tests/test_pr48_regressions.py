"""PR48 failure/confirmation regressions; mocked transports only."""
import asyncio
from types import SimpleNamespace
import pytest
import custom_components.noma_connect.api as module
from custom_components.noma_connect.api import NomaClient, NomaApiError
from custom_components.noma_connect.protocol import NomaDevice, StateUpdate, dexor_frame


def account(monkeypatch):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.005)
    monkeypatch.setattr(module, "CONTROL_VERIFY_GRACE", 0)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.002)
    c = NomaClient(None, "", "")
    d = NomaDevice("001122334455", hub_mac="AABBCCDDEEFF", type_code="44",
                   online=True, power=True, theme=46, rgb=(0, 0, 255))
    c.devices = {d.key: d}
    c.hub_status_path.interval = 0
    c._mqtt = SimpleNamespace(connected=True, publish=lambda endpoint, payload: None)
    return c, d


@pytest.mark.asyncio
async def test_failed_superseding_command_restores_confirmed_baseline(monkeypatch):
    c, d = account(monkeypatch)
    d.mark_reported(["power"], now=100)
    first = asyncio.create_task(c.async_control(d, lambda t: c.set_power(t, False)))
    while not c._verifications.get(d.key, {}).get("reading"):
        await asyncio.sleep(0)
    second = asyncio.create_task(c.async_control(d, lambda t: c.set_power(t, True)))
    result = await asyncio.gather(first, second, return_exceptions=True)
    assert result[0] is None
    assert isinstance(result[1], NomaApiError)
    assert d.power is True
    assert d.assumed_fields == []
    assert d.reported_at["power"] == 100


@pytest.mark.asyncio
async def test_failed_colour_restores_previous_assumption_and_stamp(monkeypatch):
    c, d = account(monkeypatch)
    d.mark_assumed(["rgb"], now=100)
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda t: c.set_rgb(t, (255, 0, 0)))
    assert d.rgb == (0, 0, 255)
    assert d.assumed_fields == ["rgb"]
    assert d.assumed_at == {"rgb": 100}


@pytest.mark.asyncio
async def test_matching_optimistic_report_notifies_confirmation(monkeypatch):
    c, d = account(monkeypatch)
    notifications = []
    c.set_state_callback(lambda: notifications.append((d.power, list(d.assumed_fields))))
    def publish(endpoint, frame):
        opcode, _ = dexor_frame(frame[12:])
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(c._apply_updates,
                [StateUpdate(d.key, {"power": False})])
    c._mqtt.publish = publish
    await c.async_control(d, lambda t: c.set_power(t, False))
    assert notifications[0] == (False, ["power"])
    assert notifications[-1] == (False, [])


@pytest.mark.asyncio
async def test_superseding_transport_failure_restores_baseline(monkeypatch):
    c, d = account(monkeypatch)
    d.mark_reported(["power"], now=100)
    first = asyncio.create_task(c.async_control(d, lambda t: c.set_power(t, False)))
    while not c._verifications.get(d.key, {}).get("reading"):
        await asyncio.sleep(0)
    def fail(endpoint, frame):
        opcode, payload = dexor_frame(frame[12:])
        if opcode == 0xBD and payload == b"\x01":
            raise OSError("synthetic failure")
    c._mqtt.publish = fail
    second = asyncio.create_task(c.async_control(d, lambda t: c.set_power(t, True)))
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert results[0] is None
    assert isinstance(results[1], OSError)
    assert d.power is True
    assert d.reported_at["power"] == 100
    assert d.assumed_fields == []
    assert not c._verifications


@pytest.mark.asyncio
async def test_genuine_predecessor_report_survives_failed_successor(monkeypatch):
    c, d = account(monkeypatch)
    first = asyncio.create_task(c.async_control(d, lambda t: c.set_power(t, True)))
    while not c._verifications.get(d.key, {}).get("reading"):
        await asyncio.sleep(0)
    c._apply_updates([StateUpdate(d.key, {"power": False})])
    second = asyncio.create_task(c.async_control(d, lambda t: c.set_power(t, True)))
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert results[0] is None
    assert isinstance(results[1], NomaApiError)
    assert d.power is False
    assert "power" in d.reported_fields
    assert "power" not in d.assumed_fields


@pytest.mark.asyncio
async def test_power_rollback_keeps_unrelated_snapshot_update(monkeypatch):
    from custom_components.noma_connect.protocol import merge_searchlist
    c, d = account(monkeypatch)
    d.brightness = 20
    updated = False
    def publish(endpoint, frame):
        nonlocal updated
        opcode, _ = dexor_frame(frame[12:])
        if opcode == 0xA6 and not updated:
            updated = True
            fresh = NomaDevice(d.mac, hub_mac=d.hub_mac, online=True,
                               brightness=80, theme=d.theme, rgb=d.rgb)
            c.devices = merge_searchlist(c.devices, [fresh])
    c._mqtt.publish = publish
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda t: c.set_power(t, False))
    assert c.devices[d.key].power is True
    assert c.devices[d.key].brightness == 80
