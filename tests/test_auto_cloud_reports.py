"""Cloud callback -> APK state semantics -> HA, without polls or device I/O."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from custom_components.noma_connect.api import NomaClient, NomaMqttClient
from custom_components.noma_connect.const import SUBSCRIBE_TOPIC_TEMPLATE
from custom_components.noma_connect.light import NomaLight
from custom_components.noma_connect.protocol import NomaDevice, build_frame

HUB = "AABBCCDDEEFF"
CHILD = "001122334455"
DIRECT = "112233445566"


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint,payload,target,expected", [
    (HUB, b"Bcolor" + bytes.fromhex(CHILD) + b"\xff\x00\x00", CHILD,
     {"power": True, "theme": 46, "rgb": (255, 0, 0)}),
    (HUB, b"Btheme" + bytes.fromhex(CHILD) + b"\x0d", CHILD,
     {"power": True, "theme": 13, "rgb": (255, 0, 0)}),
    (HUB, b"Bbright" + bytes.fromhex(CHILD) + b"\x3c", CHILD,
     {"power": True, "brightness": 60}),
    (HUB, b"Bbright" + bytes.fromhex(CHILD) + b"\x00", CHILD,
     {"power": False, "brightness": 0}),
    (DIRECT, b"bright\x3c", DIRECT, {"power": True, "brightness": 60}),
    (DIRECT, b"bright\x00", DIRECT, {"power": False, "brightness": 0}),
    (DIRECT, b"mode\x0d", DIRECT, {"power": True, "theme": 13, "rgb": (255, 0, 0)}),
    (HUB, b"Bswitch" + bytes.fromhex(CHILD) + b"\x01", CHILD, {"power": True}),
    (HUB, b"Bdata" + bytes.fromhex(CHILD) + build_frame(
        0xA6, bytes([1, 60, 2, 5, 46, 0, 255, 0, 0])), CHILD,
     {"power": True, "brightness": 60, "theme": 46, "rgb": (255, 0, 0)}),
])
async def test_auto_mqtt_report_updates_ha_on_next_loop_turn(endpoint, payload, target, expected):
    c = NomaClient(None, "", "")
    c.rest.async_get_searchlist = AsyncMock(side_effect=AssertionError("No poll allowed"))
    c.devices = {
        CHILD: NomaDevice(CHILD, hub_mac=HUB, online=True, power=False,
                          brightness=10, theme=1, rgb=(0, 0, 255)),
        DIRECT: NomaDevice(DIRECT, online=True, power=False,
                           brightness=10, theme=1, rgb=(0, 0, 255)),
    }
    # Reports must replace even recently assumed fields immediately.
    c.devices[target].mark_assumed(list(expected))
    notifications = []
    c.set_state_callback(lambda: notifications.append({k: getattr(c.devices[target], k) for k in expected}))
    mqtt = NomaMqttClient(asyncio.get_running_loop(), c._apply_updates, lambda connected: None)
    mqtt.set_endpoints([HUB, DIRECT])
    mqtt._handle_message(None, None, SimpleNamespace(
        topic=SUBSCRIBE_TOPIC_TEMPLATE.format(mac=endpoint), payload=payload))
    await asyncio.sleep(0)
    assert notifications[-1] == expected
    assert all(k not in c.devices[target].assumed_fields for k in expected)
    untouched = DIRECT if target == CHILD else CHILD
    assert c.devices[untouched].power is False
    c.rest.async_get_searchlist.assert_not_called()
    if "rgb" in expected or expected.get("theme") == 13:
        entity = object.__new__(NomaLight)
        entity.coordinator = SimpleNamespace(data=c.devices)
        entity._key = target
        assert entity.rgb_color == (255, 0, 0)


@pytest.mark.asyncio
async def test_later_cloud_switch_off_wins_over_positive_brightness():
    c = NomaClient(None, "", "")
    d = NomaDevice(DIRECT, power=False, brightness=0)
    c.devices = {DIRECT: d}
    mqtt = NomaMqttClient(asyncio.get_running_loop(), c._apply_updates, lambda connected: None)
    topic = SUBSCRIBE_TOPIC_TEMPLATE.format(mac=DIRECT)
    for payload in (b"bright\x3c", b"switch\x00"):
        mqtt._handle_message(None, None, SimpleNamespace(topic=topic, payload=payload))
        await asyncio.sleep(0)
    assert d.power is False and d.brightness == 60


@pytest.mark.asyncio
async def test_later_positive_brightness_wins_over_switch_off():
    c = NomaClient(None, "", "")
    d = NomaDevice(DIRECT, power=True, brightness=60)
    c.devices = {DIRECT: d}
    mqtt = NomaMqttClient(asyncio.get_running_loop(), c._apply_updates, lambda connected: None)
    topic = SUBSCRIBE_TOPIC_TEMPLATE.format(mac=DIRECT)
    for payload in (b"switch\x00", b"bright\x3c"):
        mqtt._handle_message(None, None, SimpleNamespace(topic=topic, payload=payload))
        await asyncio.sleep(0)
    assert d.power is True and d.brightness == 60


@pytest.mark.asyncio
async def test_cloud_identity_and_black_colour_do_not_invent_power():
    c = NomaClient(None, "", "")
    d = NomaDevice(CHILD, hub_mac=HUB)
    c.devices = {CHILD: d}
    notifications = []
    c.set_state_callback(lambda: notifications.append(True))
    mqtt = NomaMqttClient(asyncio.get_running_loop(), c._apply_updates, lambda connected: None)
    topic = SUBSCRIBE_TOPIC_TEMPLATE.format(mac=HUB)
    for payload in (b"mac" + bytes.fromhex(HUB),
                    b"Bcolor" + bytes.fromhex(CHILD) + b"\x00\x00\x00"):
        mqtt._handle_message(None, None, SimpleNamespace(topic=topic, payload=payload))
        await asyncio.sleep(0)
    assert d.power is None and d.rgb is None
    assert notifications == []


@pytest.mark.asyncio
async def test_signed_negative_dimmer_marks_off_without_inventing_brightness():
    c = NomaClient(None, "", "")
    d = NomaDevice(CHILD, hub_mac=HUB, power=False, brightness=10)
    c.devices = {CHILD: d}
    mqtt = NomaMqttClient(asyncio.get_running_loop(), c._apply_updates, lambda connected: None)
    mqtt._handle_message(None, None, SimpleNamespace(
        topic=SUBSCRIBE_TOPIC_TEMPLATE.format(mac=HUB),
        payload=b"Bbright" + bytes.fromhex(CHILD) + b"\xff"))
    await asyncio.sleep(0)
    assert d.power is False and d.brightness == 10


@pytest.mark.asyncio
async def test_hub_status_power_bit_with_zero_dimmer_is_off():
    from custom_components.noma_connect.protocol import parse_message

    c = NomaClient(None, "", "")
    d = NomaDevice(CHILD, hub_mac=HUB, power=True, brightness=40)
    c.devices = {CHILD: d}
    c._apply_updates(parse_message(
        HUB,
        b"Bdata" + bytes.fromhex(CHILD) + build_frame(
            0xA6, bytes([1, 0, 2, 5, 13, 0, 255, 0, 0])),
    ))
    assert d.power is False and d.brightness == 0


@pytest.mark.asyncio
async def test_display_derived_power_does_not_confirm_a_hub_write(monkeypatch):
    import custom_components.noma_connect.api as module
    from custom_components.noma_connect.api import NomaApiError
    from custom_components.noma_connect.protocol import dexor_frame, parse_message
    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.002)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.001)
    monkeypatch.setattr(module, "CONTROL_VERIFY_GRACE", 0)
    c = NomaClient(None, "", "")
    d = NomaDevice(CHILD, hub_mac=HUB, online=True, power=False)
    c.devices = {CHILD: d}
    c.hub_status_path.interval = 0
    def publish(endpoint, payload):
        opcode, _ = dexor_frame(payload[12:])
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(c._apply_updates,
                parse_message(HUB, b"Bbright" + bytes.fromhex(CHILD) + b"\x3c"))
    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda target: c.set_power(target, True))


@pytest.mark.parametrize("raw,power,brightness", [
    (0, False, 0), (100, True, 100), (101, True, None),
    (127, True, None), (128, False, None), (255, False, None),
])
@pytest.mark.parametrize("kind", ["bright", "Bbright", "Bdata"])
def test_signed_dimmer_boundaries(raw, power, brightness, kind):
    from custom_components.noma_connect.protocol import parse_message

    if kind == "bright":
        endpoint, payload = DIRECT, b"bright" + bytes([raw])
    elif kind == "Bbright":
        endpoint, payload = HUB, b"Bbright" + bytes.fromhex(CHILD) + bytes([raw])
    else:
        endpoint = HUB
        payload = b"Bdata" + bytes.fromhex(CHILD) + build_frame(
            0xA6, bytes([1, raw, 2, 5, 13, 0, 255, 0, 0]))
    update = parse_message(endpoint, payload)[0]
    assert update.updates["power"] is power
    if brightness is None:
        assert "brightness" not in update.updates
    else:
        assert update.updates["brightness"] == brightness


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [101, 127, 128, 255])
async def test_invalid_status_dimmer_cannot_confirm_max_brightness(monkeypatch, raw):
    import custom_components.noma_connect.api as module
    from custom_components.noma_connect.api import NomaApiError
    from custom_components.noma_connect.protocol import dexor_frame, parse_message

    monkeypatch.setattr(module, "CONTROL_VERIFY_TIMEOUT", 0.002)
    monkeypatch.setattr(module, "CONTROL_VERIFY_REASK_INTERVAL", 0.001)
    monkeypatch.setattr(module, "CONTROL_VERIFY_GRACE", 0)
    c = NomaClient(None, "", "")
    d = NomaDevice(CHILD, hub_mac=HUB, online=True, power=True, brightness=50)
    c.devices = {CHILD: d}
    c.hub_status_path.interval = 0

    def publish(endpoint, payload):
        opcode, _ = dexor_frame(payload[12:])
        if opcode == 0xA6:
            asyncio.get_running_loop().call_soon(c._apply_updates, parse_message(
                HUB, b"Bdata" + bytes.fromhex(CHILD) + build_frame(
                    0xA6, bytes([1, raw, 2, 5, 13, 0, 255, 0, 0]))))

    c._mqtt = SimpleNamespace(connected=True, publish=publish)
    with pytest.raises(NomaApiError):
        await c.async_control(d, lambda target: c.set_brightness(target, 100))
