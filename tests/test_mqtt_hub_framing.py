"""Synthetic MQTT packets; no cloud or physical-device connections."""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from custom_components.noma_connect.api import NomaClient, NomaMqttClient
from custom_components.noma_connect.const import OP_POWER, OP_DIMMER, OP_READ_STATUS
from custom_components.noma_connect.protocol import (
    NomaDevice, build_frame, dexor_frame, log_packet, packet_identity, parse_message,
)

HUB = "112233445566"
CHILD = "AABBCCDDEEFF"


def status(power=False, brightness=50):
    return b"Bdata" + bytes.fromhex(CHILD) + build_frame(
        OP_READ_STATUS, bytes([int(power), brightness, 0, 4, 6, 0, 0, 0, 255]), key=7)


@pytest.mark.parametrize("suffix", [b"", b"\x00", b"\n", b"\xff", b"\x00\r\n"])
def test_declared_frame_ignores_transport_suffix_without_trimming_fields(suffix):
    packet = status()
    assert len(packet) == 26
    updates = parse_message(HUB, packet + suffix)
    assert len(updates) == 1
    assert updates[0].mac_key == CHILD
    assert updates[0].updates["power"] is False
    assert updates[0].updates["brightness"] == 50
    assert updates[0].updates["rgb"] == (0, 0, 255)


@pytest.mark.parametrize("damage", ["checksum", "trailer", "long_length", "short_length", "truncated"])
def test_invalid_embedded_frames_cannot_confirm_even_with_suffix(damage):
    packet = bytearray(status())
    if damage == "checksum":
        packet[-2] ^= 1
    elif damage == "trailer":
        packet[-1] = 0
    elif damage == "long_length":
        packet[12] += 5
    elif damage == "short_length":
        packet[12] -= 1
    else:
        packet = packet[:-3]
    assert parse_message(HUB, bytes(packet) + b"\x00") == []


def test_27_byte_log_attributes_complete_frame_without_logging_suffix(caplog):
    caplog.set_level(logging.DEBUG)
    _, target = packet_identity(CHILD)
    log_packet("mqtt", HUB, status() + b"\x00")
    assert "bytes=27" in caplog.text
    assert "opcode=0xA6" in caplog.text
    assert "frame_bytes=15 trailing_bytes=1" in caplog.text
    assert f"target_slots=[{target}]" in caplog.text
    assert HUB not in caplog.text and CHILD not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["power", "brightness"])
async def test_cloud_only_control_verifies_via_real_mqtt_callback(operation):
    client = NomaClient(None, "", "")
    device = NomaDevice(CHILD, hub_mac=HUB, online=True, power=True, brightness=50)
    client.devices = {device.key: device}
    client.command_path.interval = 0
    receiver = NomaMqttClient(asyncio.get_running_loop(), client._apply_updates, lambda _: None)
    current = {"power": True, "brightness": 50}
    sent = []
    def publish(endpoint, payload):
        assert endpoint == HUB
        opcode, data = dexor_frame(payload[12:])
        sent.append(opcode)
        if opcode == OP_POWER:
            current["power"] = bool(data[0])
        elif opcode == OP_DIMMER:
            current["brightness"] = data[0]
        elif opcode == OP_READ_STATUS:
            # Exercise the paho receive callback, thread-to-loop dispatch,
            # parser, and transaction verification, without real MQTT traffic.
            receiver._handle_message(None, None, SimpleNamespace(
                topic=f"test/{HUB}", payload=status(**current) + b"\x00"))
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    op = (lambda d: client.set_power(d, False)) if operation == "power" else (lambda d: client.set_brightness(d, 60))
    await asyncio.wait_for(client.async_control(device, op), 1)
    assert sent == [OP_POWER if operation == "power" else OP_DIMMER, OP_READ_STATUS, OP_READ_STATUS]
    assert device.power == current["power"]
    assert device.brightness == current["brightness"]
    assert client._verification is None
    assert not device.assumed_fields


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [False, True])
async def test_suffixed_wrong_or_corrupt_report_never_claims_command_success(monkeypatch, invalid):
    from custom_components.noma_connect import api
    monkeypatch.setattr(api, "CONTROL_VERIFY_TIMEOUT", 0.01)
    client = NomaClient(None, "", "")
    device = NomaDevice(CHILD, hub_mac=HUB, online=True, power=True)
    client.devices = {device.key: device}
    client.command_path.interval = 0
    receiver = NomaMqttClient(asyncio.get_running_loop(), client._apply_updates, lambda _: None)
    def publish(endpoint, payload):
        opcode, _ = dexor_frame(payload[12:])
        if opcode == OP_READ_STATUS:
            packet = bytearray(status(power=True))  # Contradicts requested off.
            if invalid:
                packet[-2] ^= 1
            receiver._handle_message(None, None, SimpleNamespace(
                topic=f"test/{HUB}", payload=bytes(packet) + b"\x00"))
    client._mqtt = SimpleNamespace(connected=True, publish=publish)
    with pytest.raises(api.NomaApiError, match="did not confirm"):
        await client.async_control(device, lambda d: client.set_power(d, False))
    assert device.power is True
    assert not device.assumed_fields
