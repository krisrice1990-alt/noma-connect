"""Offline tests for the NOMA protocol codec, device model and parser.

Plain python, no Home Assistant required:

    python3 tests/test_codec.py

Covers:
  1. build_frame reproduces the app's frame algorithm byte-for-byte
     (expected bytes constructed independently, by hand, in the test),
     de-XOR round trip, and checksum verification.
  2. A synthetic /device/searchlist response (one hub + two products of
     different types + one Gen 1 device) parses into the right model.
  3. A synthetic hub "Bdata" 0xA6 status frame parses into the right
     power / dimmer / theme / effect / speed / RGB state.
  4. The sendB hub wrapper produces the exact bytes the app produces.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "custom_components"
        / "noma_connect"
    ),
)

from const import (  # noqa: E402
    EFFECT_MODE_NAMES,
    EFFECT_MODE_RAW,
    OP_COMBO,
    SOLID_THEME_IDS,
    THEME_NAMES,
    THEME_RGB,
)
from protocol import (  # noqa: E402
    build_frame,
    dexor_frame,
    normalize_mac,
    parse_message,
    parse_searchlist,
    verify_frame,
    wrap_sendb,
)


def test_frame_codec() -> None:
    # Power-on frame with a fixed key, expected bytes built by hand from
    # the app's algorithm:
    #   D5 | len=4 | key | opcode^key | value^key | checksum | 5D
    #   checksum = (1 - sum(len, key, opcode^key, value^key)) & 0xFF
    key = 0x42
    body = [4, key, 0xBD ^ key, 0x01 ^ key]
    checksum = (1 - sum(body)) & 0xFF
    expected = bytes([0xD5] + body + [checksum, 0x5D])
    frame = build_frame(0xBD, b"\x01", key=key)
    assert frame == expected, f"power frame mismatch: {frame.hex()} != {expected.hex()}"
    assert len(frame) == 7

    # Read-status frame with key 0: D5 03 00 A6 chk 5D,
    # chk = (1 - (3 + 0 + 0xA6)) & 0xFF = 0x58.
    read_frame = build_frame(0xA6, b"", key=0x00)
    assert read_frame == bytes([0xD5, 0x03, 0x00, 0xA6, 0x58, 0x5D]), read_frame.hex()

    # De-XOR round trip.
    assert dexor_frame(frame) == (0xBD, b"\x01")
    assert dexor_frame(read_frame) == (0xA6, b"")

    # Checksum verification accepts good frames and rejects bad ones.
    assert verify_frame(frame)
    assert verify_frame(read_frame)
    corrupted = bytearray(frame)
    corrupted[-2] ^= 0xFF
    assert not verify_frame(bytes(corrupted))
    assert not verify_frame(b"\x00\x01\x02")

    print("PASS test_frame_codec")


def test_searchlist_model() -> None:
    data = {
        "devices": [
            {
                "mac": "A1B2C3D4E5F6",
                "aws_name": "Hub",
                "online": 1,
                "brightness": 0,
                "mode": 0,
                "effect": 0,
                "speed": 0,
                "color": 0,
                "aws_type": "0",
                "sub": [
                    {
                        "mac": "112233445566",
                        "aws_name": "Tree Strings",
                        "online": 1,
                        "brightness": 80,
                        "mode": 11,
                        "effect": 2,
                        "speed": 5,
                        "color": 0xFF1122,
                        "aws_type": "50",
                    },
                    {
                        "mac": "778899AABBCC",
                        "aws_name": "Inflatable Trio",
                        "online": 0,
                        "brightness": 100,
                        "mode": 4,
                        "effect": 1,
                        "speed": 3,
                        "color": 0x00FF00,
                        "aws_type": "8D",
                    },
                ],
            },
            {
                "mac": "DDEEFF001122",
                "aws_name": "Porch String",
                "online": 1,
                "brightness": 60,
                "mode": 5,
                "effect": 0,
                "speed": 2,
                "color": 0x0000FF,
                "aws_type": "2A",
            },
        ]
    }
    devices = parse_searchlist(data)
    assert len(devices) == 4, f"expected 4 devices, got {len(devices)}"
    by_key = {d.key: d for d in devices}

    hub = by_key["A1B2C3D4E5F6"]
    assert hub.is_hub and hub.hub_mac is None and hub.online
    assert hub.rgb is None  # colour 0 in the snapshot means "no colour"

    tree = by_key["112233445566"]
    assert not tree.is_hub
    assert tree.hub_mac == "A1B2C3D4E5F6"
    assert tree.endpoint_mac == "A1B2C3D4E5F6"
    assert tree.type_code == "50"
    assert tree.name == "Tree Strings"
    assert tree.brightness == 80
    assert tree.theme == 11  # searchlist "mode" is the theme id
    assert tree.effect == 2
    assert tree.speed == 5
    assert tree.rgb == (0xFF, 0x11, 0x22)
    assert tree.power is None  # power only comes from a status frame

    trio = by_key["778899AABBCC"]
    assert trio.type_code == "8D"
    assert trio.online is False
    assert trio.rgb == (0x00, 0xFF, 0x00)

    gen1 = by_key["DDEEFF001122"]
    assert not gen1.is_hub and gen1.hub_mac is None
    assert gen1.endpoint_mac == "DDEEFF001122"
    assert gen1.rgb == (0x00, 0x00, 0xFF)

    print("PASS test_searchlist_model")


def test_bdata_status() -> None:
    hub_mac = "A1B2C3D4E5F6"
    product_mac = "112233445566"
    # Status payload after the 0xA6 opcode:
    #   flags, dimmer, effect raw, speed, theme, unused, R, G, B
    # flags=0x03 -> power on + motion on; effect raw 0 -> remapped to 2.
    payload = bytes([0x03, 80, 0, 5, 11, 0, 255, 0, 0])
    frame = build_frame(0xA6, payload, key=0x77)
    message = b"Bdata" + bytes.fromhex(product_mac) + frame

    updates = parse_message(hub_mac, message)
    assert len(updates) == 1, updates
    update = updates[0]
    assert update.mac_key == normalize_mac(product_mac)
    assert update.updates["power"] is True
    assert update.updates["motion"] is True
    assert update.updates["brightness"] == 80
    assert update.updates["effect"] == 2  # raw 0 remapped to 2, like the app
    assert update.updates["speed"] == 5
    assert update.updates["theme"] == 11
    assert update.updates["rgb"] == (255, 0, 0)

    # Second frame: power off, effect raw 2 -> 1, speed 0 -> 1 (app rules).
    payload2 = bytes([0x00, 0, 2, 0, 4, 0, 1, 2, 3])
    frame2 = build_frame(0xA6, payload2, key=0x01)
    updates2 = parse_message(hub_mac, b"Bdata" + bytes.fromhex(product_mac) + frame2)
    assert updates2[0].updates["power"] is False
    assert updates2[0].updates["effect"] == 1
    assert updates2[0].updates["speed"] == 1
    assert updates2[0].updates["rgb"] == (1, 2, 3)

    # Handler 29: power bit on with dimmer 0 is still off.
    payload3 = bytes([0x01, 0, 2, 1, 13, 0, 255, 0, 0])
    frame3 = build_frame(0xA6, payload3, key=0x02)
    updates3 = parse_message(hub_mac, b"Bdata" + bytes.fromhex(product_mac) + frame3)
    assert updates3[0].updates["power"] is False
    assert updates3[0].updates["brightness"] == 0

    print("PASS test_bdata_status")


def test_sendb_wrap() -> None:
    frame = build_frame(0xBD, b"\x01", key=0x42)
    wrapped = wrap_sendb(frame, ["AABBCCDDEEFF"])
    expected = b"sendB" + b"\x01" + bytes.fromhex("AABBCCDDEEFF") + frame
    assert wrapped == expected, f"{wrapped.hex()} != {expected.hex()}"
    # Lowercase MACs wrap identically.
    assert wrap_sendb(frame, ["aabbccddeeff"]) == expected
    print("PASS test_sendb_wrap")


def test_ascii_and_safety() -> None:
    # Direct ASCII reports.
    updates = parse_message("DDEEFF001122", b"switch\x01")
    assert updates[0].updates == {"power": True}
    updates = parse_message("DDEEFF001122", b"bright\x3c")
    assert updates[0].updates == {"brightness": 60, "power": True}
    updates = parse_message("DDEEFF001122", b"mode\x0b")
    assert updates[0].updates == {"theme": 11, "power": True, "rgb": (255, 190, 120)}

    # Hub-forwarded ASCII reports.
    updates = parse_message(
        "A1B2C3D4E5F6", b"Bswitch" + bytes.fromhex("112233445566") + b"\x00"
    )
    assert updates[0].mac_key == "112233445566"
    assert updates[0].updates == {"power": False}
    updates = parse_message(
        "A1B2C3D4E5F6",
        b"Bcolor" + bytes.fromhex("112233445566") + bytes([10, 20, 30]),
    )
    assert updates[0].updates == {"rgb": (10, 20, 30), "theme": 46, "power": True}

    # Garbage and state-free reports never crash and yield nothing.
    assert parse_message("AABBCCDDEEFF", b"") == []
    assert parse_message("AABBCCDDEEFF", b"\x00\xff\x10garbage") == []
    assert parse_message("AABBCCDDEEFF", b"timer=1 8:0-0 9:0") == []
    assert parse_message("AABBCCDDEEFF", b"Htimer=\x02whatever") == []
    assert parse_message("AABBCCDDEEFF", b"Bdata\x01\x02") == []

    print("PASS test_ascii_and_safety")


def test_programme_map() -> None:
    # The programme byte -> name map is the app's own programme list
    # (MainActivity.K6, displayed as K6[byte - 1]). v0.1.x wrongly used
    # the strings.xml theme01..39 numbering, which sent the wrong
    # programme for almost every colour.
    assert len(THEME_NAMES) == 44
    assert THEME_NAMES[1] == "Christmas LightShow"
    assert THEME_NAMES[2] == "Rainbow Wave"
    assert THEME_NAMES[3] == "Frozen Fire"  # v0.1.x called byte 3 "Multi"
    assert THEME_NAMES[4] == "Multichange"
    assert THEME_NAMES[5] == "Colour Frenzy"
    assert THEME_NAMES[6] == "Cool White"
    assert THEME_NAMES[7] == "Warm White"
    assert THEME_NAMES[8] == "Pure White"
    assert THEME_NAMES[13] == "Red"  # v0.1.x sent byte 11 for Red
    assert THEME_NAMES[21] == "Blue"
    assert THEME_NAMES[34] == "Red & White"
    assert THEME_NAMES[35] == "Red & Green"
    assert THEME_NAMES[36] == "White & Blue"
    assert THEME_NAMES[37] == "Red, White & Chartreuse"
    assert THEME_NAMES[44] == "Classic Multi Colour"
    # Names are unique so HA effect selection is unambiguous.
    assert len(set(THEME_NAMES.values())) == 44

    # Solid-colour programmes and their representative RGB values.
    assert SOLID_THEME_IDS == frozenset(range(6, 27))
    assert set(THEME_RGB) == set(SOLID_THEME_IDS)
    assert THEME_RGB[13] == (255, 0, 0)
    assert THEME_RGB[21] == (0, 0, 255)
    assert THEME_RGB[18] == (0, 255, 0)

    # Animation modes: internal numbering (status/searchlist) and the
    # raw wire byte (B0 / t0) are different encodings of the same three
    # modes, both taken from the app.
    assert EFFECT_MODE_NAMES == {1: "Steady", 2: "Glimmer", 3: "Chasing"}
    assert EFFECT_MODE_RAW == {1: 2, 2: 0, 3: 1}

    # The t0 combo frame (programme, raw mode, speed) round-trips.
    frame = build_frame(OP_COMBO, bytes([13, 2, 0]), key=0x11)
    assert dexor_frame(frame) == (OP_COMBO, bytes([13, 2, 0]))
    assert verify_frame(frame)

    print("PASS test_programme_map")


if __name__ == "__main__":
    test_frame_codec()
    test_searchlist_model()
    test_bdata_status()
    test_sendb_wrap()
    test_ascii_and_safety()
    test_programme_map()
    print("ALL TESTS PASSED")


def test_gen1_does_not_infer_power_from_hub_only_binary_layout():
    from custom_components.noma_connect.protocol import parse_message

    mac = "001122334455"
    frame = build_frame(0xA6, bytes([1, 50, 0, 4, 6, 0, 10, 20, 30]), key=0)
    assert parse_message(mac, frame) == []
    actual_hub_reply = parse_message(
        "AABBCCDDEEFF", b"Bdata" + bytes.fromhex(mac) + frame
    )
    assert len(actual_hub_reply) == 1
    assert actual_hub_reply[0].updates["power"] is True
    assert parse_message(mac, b"switch\x00")[0].updates["power"] is False


def test_gen1_switch_and_color_reports_update_state():
    from custom_components.noma_connect.protocol import parse_message

    mac = "001122334455"
    switch = parse_message(mac, b"switch" + bytes([0]))
    assert switch and switch[0].updates == {"power": False}
    colour = parse_message(mac, b"color" + bytes([0, 0, 255]))
    assert colour and colour[0].updates == {
        "rgb": (0, 0, 255),
        "theme": 46,
        "power": True,
    }
    assert parse_message(mac, b"color" + bytes([0, 0, 0])) == []
