"""APK-style grouped sendB delivery; synthetic endpoints, no hardware."""
import asyncio
from types import SimpleNamespace

import pytest
import custom_components.noma_connect.api as module
from custom_components.noma_connect.api import NomaClient
from custom_components.noma_connect.protocol import (
    NomaDevice, StateUpdate, build_frame, dexor_frame, parse_message,
)

HUB = "AABBCCDDEEFF"


def setup_group():
    client = NomaClient(None, "", "")
    client.hub_status_path.interval = 0.001
    children = [NomaDevice(f"0011223344{i:02X}", hub_mac=HUB,
                           online=True, power=True, type_code="44") for i in range(3)]
    direct = NomaDevice("112233445566", online=True, power=True)
    client.devices = {d.key: d for d in [*children, direct]}
    return client, children, direct


def decode(payload):
    count = payload[5]
    targets = [payload[6+i*6:12+i*6].hex().upper() for i in range(count)]
    opcode, value = dexor_frame(payload[6+count*6:])
    return targets, opcode, value


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("transport", ["mqtt", "lan"])
async def test_group_writes_and_reads_share_app_target_list(monkeypatch, missing, transport):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.02)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.01)
    client, children, direct = setup_group()
    if missing:
        children[0].online = False
    active = [d for d in children if d.online]
    packets, direct_packets = [], []
    def publish(endpoint, payload):
        if endpoint != HUB:
            direct_packets.append(payload)
            return
        targets, opcode, value = decode(payload)
        packets.append((targets, opcode))
        if opcode == 0xA6:
            # Exercise the real incoming Bdata parser and target attribution.
            for target in targets:
                report = b"Bdata" + bytes.fromhex(target) + build_frame(
                    0xA6, bytes([0, 50, 2, 5, 6, 0, 0, 0, 0]))
                asyncio.get_running_loop().call_soon(
                    client._apply_updates, parse_message(HUB, report))
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    if transport == "lan":
        async def local_send(endpoint, payload, on_sent=None):
            publish(endpoint, payload)
            if on_sent:
                on_sent()
            await asyncio.sleep(0)
            return True
        client.local = SimpleNamespace(
            async_send=local_send, connected=lambda endpoint: True,
            online={HUB: {d.key: d.online for d in children}},
            command_path=client.command_path)
    await asyncio.gather(*[
        client.async_control(d, lambda target: client.set_power(target, False))
        for d in [*active, direct]])
    assert len(direct_packets) == 1
    assert direct.power is False
    assert packets[0] == ([d.key for d in active], 0xBD)
    assert packets[1:] == [([d.key], 0xA6) for d in active]
    assert all(d.power is False for d in active)
    assert not client._verifications


@pytest.mark.asyncio
async def test_missing_child_report_does_not_block_sibling_confirmation(monkeypatch):
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.02)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.01)
    client, children, direct = setup_group()
    def publish(endpoint, payload):
        targets, opcode, value = decode(payload)
        if opcode == 0xA6:
            for target in targets:
                if target != children[0].key:
                    asyncio.get_running_loop().call_soon(client._apply_updates,
                        [StateUpdate(target, {"power": False})])
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    results = await asyncio.gather(*[
        client.async_control(d, lambda target: client.set_power(target, False))
        for d in children], return_exceptions=True)
    assert isinstance(results[0], module.NomaApiError)
    assert results[1:] == [None, None]
    assert children[0].power is True
    assert all(d.power is False for d in children[1:])


@pytest.mark.asyncio
async def test_expected_verification_failure_is_a_safe_ha_service_error():
    from unittest.mock import AsyncMock
    from homeassistant.exceptions import HomeAssistantError
    from custom_components.noma_connect.light import NomaLight
    client, children, direct = setup_group()
    client.async_control = AsyncMock(side_effect=module.NomaApiError("private transport detail"))
    entity = object.__new__(NomaLight)
    entity.coordinator = SimpleNamespace(client=client, data=client.devices)
    entity._key = children[0].key
    with pytest.raises(HomeAssistantError, match="could not be confirmed") as error:
        await entity.async_turn_off()
    assert "private transport detail" not in str(error.value)


@pytest.mark.asyncio
async def test_query_queue_time_does_not_exhaust_response_budget(monkeypatch):
    import time
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.01)
    client, children, direct = setup_group()
    client.hub_status_path.interval = 0.03
    client.hub_status_path.last_sent[HUB] = time.monotonic()
    reads = []
    def publish(endpoint, payload):
        targets, opcode, value = decode(payload)
        if opcode == 0xA6:
            reads.append(targets)
            asyncio.get_running_loop().call_later(
                0.001, client._apply_updates,
                [StateUpdate(children[0].key, {"power": False})])
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    await client.async_control(children[0], lambda d: client.set_power(d, False))
    assert reads == [[children[0].key]]
    assert children[0].power is False


@pytest.mark.asyncio
async def test_superseded_queued_read_is_not_sent():
    import time
    client, children, direct = setup_group()
    client.hub_status_path.interval = 0.03
    client.hub_status_path.last_sent[HUB] = time.monotonic()
    first_sent = asyncio.Event()
    reads = []
    def publish(endpoint, payload):
        targets, opcode, value = decode(payload)
        if opcode == 0xBD and value == b"\x00":
            first_sent.set()
        elif opcode == 0xBD:
            asyncio.get_running_loop().call_soon(client._apply_updates,
                [StateUpdate(children[0].key, {"power": True})])
        elif opcode == 0xA6:
            reads.append(targets)
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    first = asyncio.create_task(client.async_control(children[0], lambda d: client.set_power(d, False)))
    await first_sent.wait()
    await client.async_control(children[0], lambda d: client.set_power(d, True))
    await first
    assert reads == []
    assert children[0].power is True


@pytest.mark.asyncio
async def test_gen1_control_does_not_wait_for_shared_hub_read_gate():
    import time
    client, children, direct = setup_group()
    client.hub_status_path.interval = 0.1
    client.hub_status_path.last_sent[HUB] = time.monotonic()
    read_packets = []
    client._mqtt = SimpleNamespace(connected=True,
        publish=lambda endpoint, payload: read_packets.append((endpoint, payload)))
    read = asyncio.create_task(client._async_send_paced(children[0], build_frame(0xA6)))
    await asyncio.sleep(0)
    try:
        await asyncio.wait_for(client.async_control(direct,
            lambda d: client.set_power(d, False)), 0.05)
        assert direct.power is False
        assert not read.done()
        assert [endpoint for endpoint, payload in read_packets] == [direct.mac]
    finally:
        read.cancel()
        await asyncio.gather(read, return_exceptions=True)


@pytest.mark.asyncio
async def test_scheduled_background_read_does_not_hold_child_control_lock():
    import time
    client, children, direct = setup_group()
    child = children[0]
    client.devices = {child.key: child}
    client.hub_status_path.interval = 0.1
    client.hub_status_path.last_sent[HUB] = time.monotonic()
    def publish(endpoint, payload):
        targets, opcode, value = decode(payload)
        if opcode == 0xBD:
            asyncio.get_running_loop().call_soon(client._apply_updates,
                [StateUpdate(child.key, {"power": False})])
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    poll = asyncio.create_task(client._request_status_sweep())
    async def queued():
        while not client.hub_status_path.waiters:
            await asyncio.sleep(0)
    await asyncio.wait_for(queued(), 1)
    try:
        await asyncio.wait_for(client.async_control(child,
            lambda d: client.set_power(d, False)), 0.05)
        assert child.power is False
        assert not poll.done()
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)
