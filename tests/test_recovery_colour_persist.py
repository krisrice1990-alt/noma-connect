"""Backlog items 1-3: recovery escalation, hub colour, assumed persistence.

Simulated devices only; no hardware or live Home Assistant.
"""

import asyncio
import ipaddress
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.noma_connect import local_cache
from custom_components.noma_connect.api import NomaApiError, NomaClient
from custom_components.noma_connect.coordinator import NomaCoordinator
from custom_components.noma_connect.light import NomaLight
from custom_components.noma_connect.local import ChristmasLocal
from custom_components.noma_connect.protocol import (
    NomaDevice,
    StateUpdate,
    build_frame,
    merge_searchlist,
    parse_message,
)
from custom_components.noma_connect.providers import CHRISTMAS

HUB = "001122334455"
DIRECT = "AABBCCDDEEFF"
CHILD = "112233445566"


def entry(email="test@example.invalid"):
    return SimpleNamespace(
        entry_id="test",
        options={},
        data={"email": email, "password": "private-password"},
    )


def local_with(*devices):
    client = NomaClient(None, "", "")
    client.devices = {d.key: d for d in devices}
    local = ChristmasLocal("192.168.90.2")
    local.clients.add(client)
    return client, local


# -- Item 1: recovery escalation and logging ---------------------------------


def test_recovery_escalates_to_broadcast_after_unicast_attempts():
    hub = NomaDevice(HUB, is_hub=True)
    direct = NomaDevice(DIRECT)
    _, local = local_with(hub, direct)
    local.endpoint_addresses = {hub.key: "192.168.90.10", direct.key: "192.168.90.11"}
    healthy = SimpleNamespace(is_closing=lambda: False, close=Mock())
    local.connections[direct.key] = healthy

    assert local.discovery_targets(100) == [(("192.168.90.10", 5987), "unicast")]
    assert local.discovery_targets(160) == [(("192.168.90.10", 5987), "unicast")]
    # Third attempt escalates: one broadcast, no unicast alongside it.
    assert local.discovery_targets(220) == [(("255.255.255.255", 5987), "broadcast")]
    healthy.close.assert_not_called()
    # The cycle restarts with unicast attempts.
    assert local.discovery_targets(280) == [(("192.168.90.10", 5987), "unicast")]
    assert local.discovery_targets(340) == [(("192.168.90.10", 5987), "unicast")]
    assert local.discovery_targets(400) == [(("255.255.255.255", 5987), "broadcast")]


def test_multiple_lost_endpoints_share_one_broadcast():
    hub = NomaDevice(HUB, is_hub=True)
    direct = NomaDevice(DIRECT)
    _, local = local_with(hub, direct)
    local.endpoint_addresses = {hub.key: "192.168.90.10", direct.key: "192.168.90.11"}

    assert len(local.discovery_targets(100)) == 2
    assert len(local.discovery_targets(160)) == 2
    assert local.discovery_targets(220) == [(("255.255.255.255", 5987), "broadcast")]


def test_broadcast_throttle_holds_escalation_at_threshold():
    hub = NomaDevice(HUB, is_hub=True)
    _, local = local_with(hub)
    local.endpoint_addresses = {hub.key: "192.168.90.10"}
    local.recovery_attempts[hub.key] = 2
    local.broadcast_after = 500

    # Broadcast throttled: fall back to unicast without losing escalation.
    assert local.discovery_targets(220) == [(("192.168.90.10", 5987), "unicast")]
    assert local.discovery_targets(500) == [(("255.255.255.255", 5987), "broadcast")]


def test_vendor_app_grace_suppresses_broadcast_escalation(monkeypatch):
    import custom_components.noma_connect.local as module

    monkeypatch.setattr(module.time, "monotonic", lambda: 100)
    hub = NomaDevice(HUB, is_hub=True)
    _, local = local_with(hub)
    local.endpoint_addresses = {hub.key: "192.168.90.10"}
    local.recovery_attempts[hub.key] = 2
    local.app_discovery(ipaddress.IPv4Address("192.168.90.3").packed, "192.168.90.3")

    assert local.discovery_targets(219) == []
    assert local.discovery_targets(220) == [(("255.255.255.255", 5987), "broadcast")]


def test_app_yield_is_logged_without_addresses(caplog):
    hub = NomaDevice(HUB, is_hub=True)
    _, local = local_with(hub)
    writer = Mock()
    local.connections[hub.key] = writer

    with caplog.at_level(logging.DEBUG, logger="custom_components.noma_connect.local"):
        local.app_discovery(
            ipaddress.IPv4Address("192.168.90.3").packed, "192.168.90.3"
        )
        # A second advertisement inside the grace only extends it.
        local.app_discovery(
            ipaddress.IPv4Address("192.168.90.3").packed, "192.168.90.3"
        )

    assert caplog.text.count("yielded to vendor app") == 1
    assert "sessions=1" in caplog.text
    assert "192.168" not in caplog.text
    writer.close.assert_called()


@pytest.mark.asyncio
async def test_discovery_send_failure_is_logged_without_addresses(monkeypatch, caplog):
    import custom_components.noma_connect.local as module

    local = ChristmasLocal("192.168.90.2")
    sock = Mock()
    monkeypatch.setattr(module.socket, "socket", Mock(return_value=sock))
    loop = SimpleNamespace(
        sock_sendto=AsyncMock(side_effect=OSError("unreachable 192.168.90.10")),
        sock_recvfrom=AsyncMock(),
    )

    async def receive(*args):
        await asyncio.Event().wait()

    loop.sock_recvfrom.side_effect = receive
    monkeypatch.setattr(module.asyncio, "get_running_loop", lambda: loop)
    tick = 0

    async def pause(seconds):
        nonlocal tick
        tick += 1
        if tick == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(module.asyncio, "sleep", pause)
    with caplog.at_level(logging.DEBUG, logger="custom_components.noma_connect.local"):
        with pytest.raises(asyncio.CancelledError):
            await local.advertise()

    assert "discovery send failed kind=broadcast error=OSError" in caplog.text
    assert "192.168" not in caplog.text


@pytest.mark.asyncio
async def test_rejected_connections_are_logged_categorically(caplog):
    hub = NomaDevice(HUB, is_hub=True)
    _, local = local_with(hub)
    local.recovery_attempts[hub.key] = 2
    server = await asyncio.start_server(local.accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def hello(payload):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            assert await reader.readexactly(4) == b"mac?"
            writer.write(payload)
            await writer.drain()
            await asyncio.sleep(0.05)
        finally:
            writer.close()
            await writer.wait_closed()

    try:
        with caplog.at_level(
            logging.DEBUG, logger="custom_components.noma_connect.local"
        ):
            await hello(b"mac" + b"ZZZZZZZZZZZZ" + b"a")  # invalid identity
            await hello(b"mac" + hub.mac.encode() + b"b")  # unsupported flag
            await hello(b"mac" + CHILD.encode() + b"a")  # unconfigured endpoint
            await hello(b"mac" + hub.mac.encode() + b"\xff")  # accepted hub
    finally:
        server.close()
        await server.wait_closed()
        await local.close()

    assert "reason=invalid_identity" in caplog.text
    assert "reason=unsupported_flag" in caplog.text
    assert "reason=unconfigured_endpoint" in caplog.text
    assert HUB not in caplog.text
    assert CHILD not in caplog.text
    # A successful reconnect resets the recovery attempt count.
    assert hub.key not in local.recovery_attempts


# -- Item 2: hub colour verification ------------------------------------------


def hub_child_client(reply_updates):
    client = NomaClient(None, "", "")
    child = NomaDevice(
        CHILD,
        hub_mac=HUB,
        type_code="4C",
        online=True,
        power=True,
        brightness=50,
        theme=6,
        effect=2,
        speed=5,
        rgb=(220, 235, 255),
    )
    client.devices = {child.key: child}
    client.command_path.interval = 0
    sends = []

    def publish(endpoint, frame):
        from custom_components.noma_connect.protocol import dexor_frame

        opcode, _ = dexor_frame(frame[12:])
        sends.append(opcode)
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(
                client._apply_updates,
                [StateUpdate(child.key, dict(reply_updates))],
            )

    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    return client, child, sends


def test_status_report_black_rgb_is_omitted_not_a_colour():
    frame = b"Bdata" + bytes.fromhex(CHILD) + build_frame(
        0xA6, bytes([1, 50, 0, 4, 45, 0, 0, 0, 0]), key=7
    )
    updates = parse_message(HUB, frame)
    assert updates[0].updates["power"] is True
    assert updates[0].updates["theme"] == 45
    assert "rgb" not in updates[0].updates

    frame = b"Bdata" + bytes.fromhex(CHILD) + build_frame(
        0xA6, bytes([1, 50, 0, 4, 46, 0, 0, 0, 255]), key=7
    )
    updates = parse_message(HUB, frame)
    assert updates[0].updates["rgb"] == (0, 0, 255)


@pytest.mark.asyncio
async def test_hub_colour_with_unreported_rgb_succeeds_as_assumed():
    # Readbacks report programme 46 and no colour, like the reporter's
    # type 4c string. Other fields confirm; colour shows as assumed.
    client, child, _ = hub_child_client(
        {"power": True, "brightness": 50, "theme": 46, "effect": 2, "speed": 5}
    )
    await client.async_control(child, lambda d: client.set_rgb(d, (0, 0, 255)))

    assert child.rgb == (0, 0, 255)
    assert child.last_rgb == (0, 0, 255)
    assert child.theme == 46
    assert child.assumed_fields == ["rgb"]

    entity = object.__new__(NomaLight)
    entity.coordinator = SimpleNamespace(data={child.key: child})
    entity._key = child.key
    assert entity.assumed_state is True
    assert entity.rgb_color == (0, 0, 255)

    # A black/no-colour report does not revert it; a genuine one clears it.
    client._apply_updates([StateUpdate(child.key, {"rgb": (0, 0, 0)})])
    assert child.rgb == (0, 0, 255)
    assert child.assumed_fields == ["rgb"]
    client._apply_updates([StateUpdate(child.key, {"rgb": (0, 0, 255)})])
    assert child.assumed_fields == []
    assert entity.assumed_state is False


@pytest.mark.asyncio
async def test_hub_colour_genuine_mismatch_still_fails(monkeypatch):
    import custom_components.noma_connect.api as module
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.001)
    client, child, sends = hub_child_client(
        {
            "power": True,
            "brightness": 50,
            "theme": 46,
            "effect": 2,
            "speed": 5,
            "rgb": (255, 0, 0),
        }
    )
    with pytest.raises(NomaApiError, match="three attempts"):
        await client.async_control(child, lambda d: client.set_rgb(d, (0, 0, 255)))

    assert sends.count(0xA6) == 3
    assert "rgb" not in child.assumed_fields


@pytest.mark.asyncio
async def test_hub_power_verification_unchanged_and_colour_preserved():
    client, child, _ = hub_child_client(
        {"power": False, "brightness": 50, "theme": 45, "effect": 2, "speed": 5}
    )
    child.rgb = (0, 0, 255)
    await client.async_control(child, lambda d: client.set_power(d, False))

    assert child.power is False
    assert child.rgb == (0, 0, 255)
    assert child.assumed_fields == []


def test_searchlist_snapshot_does_not_revert_assumed_colour():
    old = NomaDevice(
        CHILD, hub_mac=HUB, rgb=(0, 0, 255), theme=46, assumed_fields=["rgb"]
    )
    fresh = NomaDevice(CHILD, hub_mac=HUB, rgb=(220, 235, 255), theme=6)
    merged = merge_searchlist({old.key: old}, [fresh])
    assert merged[old.key].rgb == (0, 0, 255)
    assert merged[old.key].assumed_fields == ["rgb"]


# -- Item 3: persisted Gen 1 assumed colour/effect -----------------------------


def fake_store(monkeypatch, payload=None):
    store = SimpleNamespace(
        async_load=AsyncMock(return_value=payload), async_save=AsyncMock()
    )
    monkeypatch.setattr(local_cache, "Store", lambda *args: store)
    return store


@pytest.mark.asyncio
async def test_assumed_state_cache_roundtrip_account_bound_no_identifiers(monkeypatch):
    store = fake_store(monkeypatch)
    cache = local_cache.AssumedStateCache(None, entry(), CHRISTMAS)
    key = cache.device_key(DIRECT)
    states = {
        key: {
            "rgb": [0, 0, 255],
            "theme": 45,
            "effect": 2,
            "assumed_fields": ["rgb", "theme"],
        }
    }
    await cache.save(states)
    payload = store.async_save.call_args.args[0]
    assert "test@example.invalid" not in str(payload)
    assert "private-password" not in str(payload)
    assert DIRECT not in str(payload)

    store.async_load.return_value = payload
    assert await cache.load() == {
        key: {
            "rgb": (0, 0, 255),
            "theme": 45,
            "effect": 2,
            "assumed_fields": ["rgb", "theme"],
        }
    }
    other = local_cache.AssumedStateCache(
        None, entry("different@example.invalid"), CHRISTMAS
    )
    assert await other.load() == {}


@pytest.mark.asyncio
async def test_assumed_state_cache_tolerates_corrupt_storage(monkeypatch):
    store = fake_store(monkeypatch, payload="broken")
    cache = local_cache.AssumedStateCache(None, entry(), CHRISTMAS)
    assert await cache.load() == {}

    store.async_load.return_value = {
        "account": cache.account,
        "states": {
            "a": {"rgb": "blue", "theme": "x", "effect": 2, "assumed_fields": "rgb"},
            "b": "broken",
            "c": {"rgb": [0, 0, 999], "speed": True},
        },
    }
    assert await cache.load() == {"a": {"effect": 2}}

    store.async_load.side_effect = ValueError("corrupt")
    assert await cache.load() == {}


def bare_coordinator(client):
    coordinator = object.__new__(NomaCoordinator)
    coordinator.entry, coordinator.hass = entry(), None
    coordinator.client = client
    coordinator.assumed_cache = None
    coordinator._assumed_states = {}
    coordinator._assumed_loaded = False
    coordinator._assumed_applied = set()
    return coordinator


@pytest.mark.asyncio
async def test_assumed_colour_saved_on_dispatch_and_restored(monkeypatch):
    store = fake_store(monkeypatch)
    client = NomaClient(None, "", "")
    device = NomaDevice(DIRECT, online=True, power=True, theme=6, effect=1)
    client.devices = {device.key: device}
    client.command_path.interval = 0
    client._mqtt = SimpleNamespace(connected=True, publish=Mock())
    coordinator = bare_coordinator(client)
    client.set_assumed_state_callback(coordinator._async_save_assumed_state)

    await client.async_control(device, lambda d: client.set_rgb(d, (0, 0, 255)))
    store.async_save.assert_awaited()
    assert device.rgb == (0, 0, 255)

    # Simulate a restart: fresh client/device/coordinator, same storage.
    store.async_load.return_value = store.async_save.call_args.args[0]
    client2 = NomaClient(None, "", "")
    restored = NomaDevice(DIRECT, online=True, theme=6)
    client2.devices = {restored.key: restored}
    coordinator2 = bare_coordinator(client2)
    await coordinator2._async_load_assumed_state()
    coordinator2._apply_assumed_state()

    assert restored.rgb == (0, 0, 255)
    assert restored.theme == 45
    assert restored.last_rgb == (0, 0, 255)
    assert "rgb" in restored.assumed_fields

    # A genuine report replaces it and is not overwritten by re-applying.
    client2._apply_updates([StateUpdate(restored.key, {"rgb": (255, 0, 0)})])
    assert restored.rgb == (255, 0, 0)
    assert "rgb" not in restored.assumed_fields
    coordinator2._apply_assumed_state()
    assert restored.rgb == (255, 0, 0)


@pytest.mark.asyncio
async def test_genuine_report_schedules_assumed_save():
    client = NomaClient(None, "", "")
    device = NomaDevice(
        DIRECT, online=True, rgb=(0, 0, 255), theme=45, assumed_fields=["rgb"]
    )
    client.devices = {device.key: device}
    callback = AsyncMock()
    client.set_assumed_state_callback(callback)

    client._apply_updates([StateUpdate(device.key, {"rgb": (255, 0, 0)})])
    await asyncio.sleep(0)

    callback.assert_awaited_once_with(device)
    assert device.assumed_fields == []


@pytest.mark.asyncio
async def test_restore_local_applies_persisted_assumed_colour(monkeypatch):
    from dataclasses import asdict

    device = NomaDevice(DIRECT, online=True, theme=6)
    discovery = SimpleNamespace(
        load=AsyncMock(return_value={"devices": [asdict(device)]})
    )
    monkeypatch.setattr(local_cache, "LocalDeviceCache", lambda *args: discovery)
    key = local_cache.AssumedStateCache.device_key(DIRECT)
    assumed = SimpleNamespace(
        load=AsyncMock(
            return_value={
                key: {
                    "rgb": (0, 0, 255),
                    "theme": 45,
                    "effect": 2,
                    "assumed_fields": ["rgb", "theme", "effect"],
                }
            }
        )
    )
    monkeypatch.setattr(local_cache, "AssumedStateCache", lambda *args: assumed)

    client = NomaClient(None, "", "")
    client.local = SimpleNamespace()
    coordinator = bare_coordinator(client)
    coordinator.ensure_local = AsyncMock()
    coordinator.async_set_updated_data = Mock()

    assert await coordinator.async_restore_local()
    restored = client.devices[device.key]
    assert restored.rgb == (0, 0, 255)
    assert restored.theme == 45
    assert "rgb" in restored.assumed_fields


# -- Persisted hub assumed colour and Gen 1 assumed power ---------------------


@pytest.mark.asyncio
async def test_hub_assumed_colour_saved_on_dispatch_and_restored(monkeypatch):
    store = fake_store(monkeypatch)
    client, child, _ = hub_child_client(
        {"power": True, "brightness": 50, "theme": 46, "effect": 2, "speed": 5}
    )
    coordinator = bare_coordinator(client)
    client.set_assumed_state_callback(coordinator._async_save_assumed_state)

    await client.async_control(child, lambda d: client.set_rgb(d, (0, 0, 255)))
    await asyncio.sleep(0)
    store.async_save.assert_awaited()
    saved = store.async_save.call_args.args[0]["states"]
    (record,) = saved.values()
    assert record["rgb"] == [0, 0, 255]
    assert record["assumed_fields"] == ["rgb"]
    assert "power" not in record  # hub power is genuinely reported

    # Restart: hub snapshot carries white and no colour marking.
    store.async_load.return_value = store.async_save.call_args.args[0]
    client2 = NomaClient(None, "", "")
    restored = NomaDevice(
        CHILD, hub_mac=HUB, type_code="4C", online=True,
        power=True, rgb=(220, 235, 255), theme=6,
    )
    client2.devices = {restored.key: restored}
    coordinator2 = bare_coordinator(client2)
    await coordinator2._async_load_assumed_state()
    coordinator2._apply_assumed_state()

    assert restored.rgb == (0, 0, 255)
    assert restored.assumed_fields == ["rgb"]
    assert restored.power is True

    # A stale searchlist snapshot cannot revert the restored colour.
    fresh = NomaDevice(
        CHILD, hub_mac=HUB, power=False, rgb=(220, 235, 255), theme=6
    )
    merged = merge_searchlist(client2.devices, [fresh])
    assert merged[restored.key].rgb == (0, 0, 255)
    assert merged[restored.key].assumed_fields == ["rgb"]


@pytest.mark.asyncio
async def test_hub_genuine_colour_report_clears_saved_assumed_record(monkeypatch):
    store = fake_store(monkeypatch)
    client, child, _ = hub_child_client(
        {"power": True, "brightness": 50, "theme": 46, "effect": 2, "speed": 5}
    )
    coordinator = bare_coordinator(client)
    client.set_assumed_state_callback(coordinator._async_save_assumed_state)
    await client.async_control(child, lambda d: client.set_rgb(d, (0, 0, 255)))
    await asyncio.sleep(0)
    assert child.assumed_fields == ["rgb"]

    client._apply_updates([StateUpdate(child.key, {"rgb": (255, 0, 0)})])
    await asyncio.sleep(0)

    assert child.rgb == (255, 0, 0)
    assert child.assumed_fields == []
    saved = store.async_save.call_args.args[0]["states"]
    (record,) = saved.values()
    assert "rgb" not in record
    assert record["assumed_fields"] == []


@pytest.mark.asyncio
async def test_gen1_power_and_colour_saved_on_dispatch_and_restored(monkeypatch):
    store = fake_store(monkeypatch)
    client = NomaClient(None, "", "")
    device = NomaDevice(DIRECT, online=True, power=False, theme=6, effect=1)
    client.devices = {device.key: device}
    client.command_path.interval = 0
    client._mqtt = SimpleNamespace(connected=True, publish=Mock())
    coordinator = bare_coordinator(client)
    client.set_assumed_state_callback(coordinator._async_save_assumed_state)

    await client.async_control(device, lambda d: client.set_rgb(d, (0, 0, 255)))
    await client.async_control(device, lambda d: client.set_power(d, True))
    saved = store.async_save.call_args.args[0]["states"]
    (record,) = saved.values()
    assert record["power"] is True
    assert record["rgb"] == [0, 0, 255]

    # Restart with a stale cached power=False and no colour.
    store.async_load.return_value = store.async_save.call_args.args[0]
    client2 = NomaClient(None, "", "")
    restored = NomaDevice(DIRECT, online=True, power=False, theme=6)
    client2.devices = {restored.key: restored}
    coordinator2 = bare_coordinator(client2)
    await coordinator2._async_load_assumed_state()
    coordinator2._apply_assumed_state()

    assert restored.power is True
    assert restored.rgb == (0, 0, 255)
    assert "power" in restored.assumed_fields

    # A stale searchlist snapshot cannot beat the restored assumption.
    fresh = NomaDevice(DIRECT, power=False, rgb=(220, 235, 255), theme=6)
    merged = merge_searchlist(client2.devices, [fresh])
    assert merged[restored.key].power is True
    assert merged[restored.key].rgb == (0, 0, 255)


@pytest.mark.asyncio
async def test_old_assumed_record_without_power_or_marking_restores(monkeypatch):
    # Records written before power persistence / assumed marking.
    key = local_cache.AssumedStateCache.device_key(DIRECT)
    store = fake_store(monkeypatch)
    cache = local_cache.AssumedStateCache(None, entry(), CHRISTMAS)
    store.async_load.return_value = {
        "account": cache.account,
        "states": {key: {"rgb": [0, 0, 255], "theme": 45, "effect": 2}},
    }
    client = NomaClient(None, "", "")
    restored = NomaDevice(DIRECT, online=True, power=False, theme=6)
    client.devices = {restored.key: restored}
    coordinator = bare_coordinator(client)
    await coordinator._async_load_assumed_state()
    coordinator._apply_assumed_state()

    assert restored.rgb == (0, 0, 255)
    assert restored.theme == 45
    assert restored.power is False  # nothing saved, nothing invented
    assert set(restored.assumed_fields) == {"rgb", "theme", "effect"}


@pytest.mark.asyncio
async def test_empty_save_never_overwrites_saved_assumed_record(monkeypatch):
    store = fake_store(monkeypatch)
    client = NomaClient(None, "", "")
    device = NomaDevice(
        DIRECT, online=True, power=True, rgb=(0, 0, 255),
        assumed_fields=["power", "rgb"],
    )
    client.devices = {device.key: device}
    coordinator = bare_coordinator(client)
    await coordinator._async_save_assumed_state(device)

    # A device list that has not relearned anything yet saves nothing.
    blank = NomaDevice(DIRECT, online=True)
    await coordinator._async_save_assumed_state(blank)
    saved = store.async_save.call_args.args[0]["states"]
    (record,) = saved.values()
    assert record["power"] is True
    assert record["rgb"] == [0, 0, 255]


@pytest.mark.asyncio
async def test_concurrent_cache_load_cannot_save_before_restoration(monkeypatch):
    store = fake_store(monkeypatch)
    cache = local_cache.AssumedStateCache(None, entry(), CHRISTMAS)
    key = cache.device_key(DIRECT)
    started, release = asyncio.Event(), asyncio.Event()
    async def load():
        started.set()
        await release.wait()
        return {"account": cache.account, "states": {key: {
            "power": True, "rgb": [0, 0, 255], "assumed_fields": ["power", "rgb"]}}}
    store.async_load.side_effect = load
    client = NomaClient(None, "", "")
    coordinator = bare_coordinator(client)
    first = asyncio.create_task(coordinator._async_load_assumed_state())
    await started.wait()
    second = asyncio.create_task(coordinator._async_load_assumed_state())
    await asyncio.sleep(0)
    try:
        assert not second.done()
    finally:
        release.set()
        await asyncio.gather(first, second)
    assert coordinator._assumed_states[key]["power"] is True


@pytest.mark.asyncio
async def test_hub_colour_survives_restart_with_no_programme(monkeypatch):
    store = fake_store(monkeypatch)
    client, child, _ = hub_child_client(
        {"power": True, "brightness": 50, "theme": 46, "effect": 2, "speed": 5})
    coordinator = bare_coordinator(client)
    client.set_assumed_state_callback(coordinator._async_save_assumed_state)
    await client.async_control(child, lambda d: client.set_rgb(d, (0, 0, 255)))
    await asyncio.sleep(0)
    store.async_load.return_value = store.async_save.call_args.args[0]
    client2 = NomaClient(None, "", "")
    restored = NomaDevice(CHILD, hub_mac=HUB, online=True, power=True)
    client2.devices = {restored.key: restored}
    coordinator2 = bare_coordinator(client2)
    await coordinator2._async_load_assumed_state()
    coordinator2._apply_assumed_state()
    entity = object.__new__(NomaLight)
    entity.coordinator = SimpleNamespace(data=client2.devices)
    entity._key = restored.key
    assert entity.rgb_color == (0, 0, 255)


@pytest.mark.asyncio
async def test_unknown_startup_save_preserves_saved_power_marking(monkeypatch):
    store = fake_store(monkeypatch)
    client = NomaClient(None, "", "")
    coordinator = bare_coordinator(client)
    device = NomaDevice(DIRECT, power=True, rgb=(0, 0, 255),
                        assumed_fields=["power", "rgb"])
    await coordinator._async_save_assumed_state(device)
    await coordinator._async_save_assumed_state(NomaDevice(DIRECT, theme=6))
    record = next(iter(store.async_save.call_args.args[0]["states"].values()))
    assert record["power"] is True
    assert "power" in record["assumed_fields"]


@pytest.mark.asyncio
async def test_restart_restores_gen1_power_and_hub_colour_through_discovery(monkeypatch):
    from dataclasses import asdict
    # Use independent discovery and assumed stores, serialized like disk.
    import json
    disks = {}
    def store_factory(hass, version, key):
        async def load():
            return json.loads(disks[key]) if key in disks else None
        async def save(payload):
            disks[key] = json.dumps(payload)
        return SimpleNamespace(async_load=load, async_save=save)
    monkeypatch.setattr(local_cache, "Store", store_factory)
    client, child, _ = hub_child_client(
        {"power": True, "brightness": 50, "theme": 46, "effect": 2, "speed": 5})
    direct = NomaDevice(DIRECT, online=True, power=False, theme=6)
    client.devices[direct.key] = direct
    coordinator = bare_coordinator(client)
    client.set_assumed_state_callback(coordinator._async_save_assumed_state)
    hub_publish = client._mqtt.publish
    client._mqtt.publish = lambda endpoint, frame: None
    await client.async_control(direct, lambda d: client.set_rgb(d, (0, 0, 255)))
    await client.async_control(direct, lambda d: client.set_power(d, True))
    client._mqtt.publish = hub_publish
    await client.async_control(child, lambda d: client.set_rgb(d, (0, 0, 255)))
    # Independently cached discovery is intentionally stale.
    stale = [NomaDevice(DIRECT, power=False, theme=6),
             NomaDevice(CHILD, hub_mac=HUB, theme=6)]
    discovery = local_cache.LocalDeviceCache(None, entry(), CHRISTMAS)
    await discovery.save([asdict(d) for d in stale])
    client2 = NomaClient(None, "", "")
    client2.local = SimpleNamespace()
    coordinator2 = bare_coordinator(client2)
    coordinator2.ensure_local = AsyncMock()
    coordinator2.async_set_updated_data = Mock()
    assert await coordinator2.async_restore_local()
    client2.devices = merge_searchlist(client2.devices, stale)
    coordinator2._apply_assumed_state()
    assert client2.devices[direct.key].power is True
    assert client2.devices[direct.key].rgb == (0, 0, 255)
    assert client2.devices[child.key].rgb == (0, 0, 255)
    client2._apply_updates([StateUpdate(child.key, {
        "power": True, "brightness": 50, "theme": 46, "rgb": (0, 0, 0)})])
    assert client2.devices[child.key].rgb == (0, 0, 255)
    assert "rgb" in client2.devices[child.key].assumed_fields
    # Real power/colour reports still replace saved assumptions.
    client2._apply_updates([StateUpdate(direct.key, {"power": False}),
                           StateUpdate(child.key, {"rgb": (255, 0, 0)})])
    assert client2.devices[direct.key].power is False
    assert "power" not in client2.devices[direct.key].assumed_fields
    assert client2.devices[child.key].rgb == (255, 0, 0)
    assert "rgb" not in client2.devices[child.key].assumed_fields


@pytest.mark.asyncio
async def test_hub_command_returns_only_after_assumed_colour_saved(monkeypatch):
    client, child, _ = hub_child_client(
        {"power": True, "brightness": 50, "theme": 46, "effect": 2, "speed": 5})
    started, release = asyncio.Event(), asyncio.Event()
    saved = []
    async def save(device):
        started.set()
        await release.wait()
        saved.append((device.rgb, list(device.assumed_fields), device.theme))
    client.set_assumed_state_callback(save)
    task = asyncio.create_task(client.async_control(
        child, lambda d: client.set_rgb(d, (0, 0, 255))))
    await asyncio.wait_for(started.wait(), 1)
    try:
        assert not task.done()
    finally:
        release.set()
        await task
    assert saved == [((0, 0, 255), ["rgb"], 46)]


@pytest.mark.asyncio
@pytest.mark.parametrize("cached_discovery", [False, True])
async def test_gen1_app_snapshot_survives_restart_and_stale_discovery(monkeypatch, cached_discovery):
    import json
    from dataclasses import asdict
    from custom_components.noma_connect.protocol import SEARCHLIST_PROTECTION_WINDOW

    disks = {}
    def store_factory(hass, version, key):
        async def load():
            return json.loads(disks[key]) if key in disks else None
        async def save(payload):
            disks[key] = json.dumps(payload)
        return SimpleNamespace(async_load=load, async_save=save)
    monkeypatch.setattr(local_cache, "Store", store_factory)
    client = NomaClient(None, "", "")
    client.devices = {DIRECT: NomaDevice(DIRECT, power=True, theme=1, brightness=100)}
    coordinator = bare_coordinator(client)
    coordinator.initial_discovery = True
    coordinator.cache = None
    coordinator.ensure_local = AsyncMock()
    client.request_all_status = Mock()
    # No HA command: an app change arrives only through account refresh.
    client.rest.async_get_searchlist = AsyncMock(return_value=[
        NomaDevice(DIRECT, theme=45, rgb=(255, 0, 0), brightness=40)])
    await coordinator._async_update_data()
    key = local_cache.assumed_device_key(DIRECT)
    assert coordinator._assumed_states[key]["brightness"] == 40
    assert coordinator._assumed_states[key]["theme"] == 45
    # Snapshot synchronization removes command-assumption markings.
    assert coordinator._assumed_states[key]["assumed_fields"] == []
    stale = NomaDevice(DIRECT, theme=1, brightness=100)
    if cached_discovery:
        await local_cache.LocalDeviceCache(None, entry(), CHRISTMAS).save([asdict(stale)])
    restarted = NomaClient(None, "", "")
    restored_coordinator = bare_coordinator(restarted)
    restored_coordinator.ensure_local = AsyncMock()
    restored_coordinator.async_set_updated_data = Mock()
    if cached_discovery:
        restarted.local = SimpleNamespace()
        assert await restored_coordinator.async_restore_local()
    else:
        restarted.devices = {DIRECT: stale}
        await restored_coordinator._async_load_assumed_state()
        restored_coordinator._apply_assumed_state()
    restarted.devices = merge_searchlist(restarted.devices, [
        NomaDevice(DIRECT, theme=1, brightness=100)])
    restored_coordinator._apply_assumed_state()
    d = restarted.devices[DIRECT]
    assert (d.power, d.theme, d.rgb, d.brightness) == (True, 45, (255, 0, 0), 40)
    # Protection expires: future app changes must still synchronize.
    later = max(d.assumed_at.values()) + SEARCHLIST_PROTECTION_WINDOW + 1
    d = merge_searchlist(restarted.devices, [
        NomaDevice(DIRECT, theme=13, rgb=(255, 0, 0), brightness=25)], now=later)[DIRECT]
    assert (d.theme, d.brightness) == (13, 25)
    # A genuine report supersedes restored assumptions immediately.
    restarted._apply_updates([StateUpdate(DIRECT, {"brightness": 30, "theme": 13})])
    assert restarted.devices[DIRECT].brightness == 30
    assert "brightness" not in restarted.devices[DIRECT].assumed_fields


def test_snapshot_without_assumed_markings_is_protected_after_restore():
    client = NomaClient(None, "", "")
    client.devices = {DIRECT: NomaDevice(DIRECT, theme=1, brightness=100)}
    coordinator = bare_coordinator(client)
    coordinator._assumed_states = {local_cache.assumed_device_key(DIRECT): {
        "power": True, "theme": 45, "rgb": (0, 0, 255),
        "brightness": 25, "assumed_fields": [],
    }}
    coordinator._apply_assumed_state()
    d = merge_searchlist(client.devices, [NomaDevice(DIRECT, theme=1, brightness=100)])[DIRECT]
    assert (d.power, d.theme, d.rgb, d.brightness) == (True, 45, (0, 0, 255), 25)
