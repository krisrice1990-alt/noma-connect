"""Searchlist sync: bounded protection, then official-app changes sync in."""

from custom_components.noma_connect.const import SOLID_THEME_IDS, THEME_RGB
from custom_components.noma_connect.protocol import (
    SEARCHLIST_PROTECTION_WINDOW,
    NomaDevice,
    merge_searchlist,
    parse_message,
)

DIRECT = "001122334455"
HUB = "AABBCCDDEEFF"
CHILD = "112233445566"
NOW = 10_000.0
AFTER = NOW + SEARCHLIST_PROTECTION_WINDOW + 1


def test_gen1_searchlist_updates_after_window_without_genuine_report():
    live = NomaDevice(
        DIRECT, online=True, power=True, brightness=80, theme=13,
        effect=1, speed=5, rgb=(255, 0, 0),
    )
    live.mark_assumed(
        ["power", "brightness", "theme", "effect", "speed", "rgb"], now=NOW
    )
    # Official-app change reaches the account snapshot.
    fresh = NomaDevice(
        DIRECT, online=True, brightness=40, theme=21,
        effect=2, speed=8, rgb=(0, 0, 255),
    )
    merged = merge_searchlist({live.key: live}, [fresh], now=AFTER)[live.key]
    assert merged.brightness == 40
    assert merged.theme == 21
    assert merged.effect == 2
    assert merged.speed == 8
    assert merged.rgb == (0, 0, 255)
    assert merged.last_rgb == (0, 0, 255)
    # Power has no snapshot field: assumed power is kept, never invented.
    assert merged.power is True
    assert merged.assumed_fields == ["power"]


def test_just_commanded_gen1_colour_not_reverted_on_next_poll():
    live = NomaDevice(DIRECT, online=True, brightness=80, theme=45, rgb=(0, 0, 255))
    live.mark_assumed(["brightness", "theme", "rgb"], now=NOW)
    stale = NomaDevice(DIRECT, online=True, brightness=100, theme=6, rgb=(255, 255, 255))
    merged = merge_searchlist({live.key: live}, [stale], now=NOW + 300)[live.key]
    assert merged.brightness == 80
    assert merged.theme == 45
    assert merged.rgb == (0, 0, 255)
    assert set(merged.assumed_fields) == {"brightness", "theme", "rgb"}


def test_just_commanded_hub_colour_not_reverted_on_next_poll():
    live = NomaDevice(CHILD, hub_mac=HUB, online=True, theme=46, rgb=(0, 0, 255))
    live.mark_assumed(["rgb"], now=NOW)
    stale = NomaDevice(CHILD, hub_mac=HUB, online=True, theme=6, rgb=(255, 255, 255))
    merged = merge_searchlist({live.key: live}, [stale], now=NOW + 300)[live.key]
    assert merged.rgb == (0, 0, 255)
    assert merged.theme == 46
    assert merged.assumed_fields == ["rgb"]


def test_reported_value_protected_then_snapshot_syncs():
    live = NomaDevice(DIRECT, online=True, brightness=50, theme=6)
    live.mark_reported(["brightness", "theme"], now=NOW)
    fresh = NomaDevice(DIRECT, online=True, brightness=90, theme=13)
    merged = merge_searchlist({live.key: live}, [fresh], now=NOW + 300)[live.key]
    assert merged.brightness == 50 and merged.theme == 6
    fresh = NomaDevice(DIRECT, online=True, brightness=90, theme=13)
    merged = merge_searchlist({merged.key: merged}, [fresh], now=AFTER)[live.key]
    assert merged.brightness == 90 and merged.theme == 13
    assert merged.reported_fields == []


def test_hub_solid_theme_fallback_when_rgb_black():
    # A hub status report with black RGB carries no rgb update at all.
    from custom_components.noma_connect.protocol import build_frame

    payload = b"Bdata" + bytes.fromhex(CHILD) + build_frame(
        0xA6, bytes([1, 50, 0, 4, 13, 0, 0, 0, 0]), key=7
    )
    updates = parse_message(HUB, payload)
    assert updates and "rgb" not in updates[0].updates
    assert updates[0].updates["theme"] == 13
    # Solid theme colour is the fallback the light entity shows.
    assert 13 in SOLID_THEME_IDS
    assert THEME_RGB[13] == (255, 0, 0)


def test_theme_45_46_uses_real_searchlist_colour():
    live = NomaDevice(CHILD, hub_mac=HUB, online=True, theme=46, rgb=None)
    fresh = NomaDevice(CHILD, hub_mac=HUB, online=True, theme=46, rgb=(12, 34, 56))
    merged = merge_searchlist({live.key: live}, [fresh], now=NOW)[live.key]
    assert merged.theme == 46
    assert merged.rgb == (12, 34, 56)
    # After an assumed custom colour's window, a real snapshot colour wins.
    live = NomaDevice(CHILD, hub_mac=HUB, online=True, theme=45, rgb=(0, 0, 255))
    live.mark_assumed(["rgb"], now=NOW)
    fresh = NomaDevice(CHILD, hub_mac=HUB, online=True, theme=46, rgb=(12, 34, 56))
    merged = merge_searchlist({live.key: live}, [fresh], now=AFTER)[live.key]
    assert merged.rgb == (12, 34, 56)
    assert merged.assumed_fields == []


def test_snapshot_with_no_colour_keeps_known_colour_after_window():
    live = NomaDevice(DIRECT, online=True, theme=45, rgb=(0, 0, 255))
    live.mark_assumed(["theme", "rgb"], now=NOW)
    fresh = NomaDevice(DIRECT, online=True, theme=45, rgb=None)
    merged = merge_searchlist({live.key: live}, [fresh], now=AFTER)[live.key]
    assert merged.rgb == (0, 0, 255)


def test_restored_assumed_state_protected_bounded_not_permanent():
    # Coordinator restore stamps assumed fields at restore time; the
    # first snapshot poll cannot revert them, a later one can sync.
    restored = NomaDevice(
        DIRECT, online=True, power=False, brightness=35, theme=45,
        effect=2, speed=6, rgb=(0, 0, 255),
    )
    restored.mark_assumed(
        ["power", "brightness", "theme", "effect", "speed", "rgb"], now=NOW
    )
    stale = NomaDevice(
        DIRECT, online=True, brightness=100, theme=6,
        effect=1, speed=5, rgb=(255, 255, 255),
    )
    merged = merge_searchlist({restored.key: restored}, [stale], now=NOW + 300)[
        restored.key
    ]
    assert merged.power is False
    assert merged.brightness == 35
    assert merged.rgb == (0, 0, 255)
    fresh = NomaDevice(
        DIRECT, online=True, brightness=100, theme=6,
        effect=1, speed=5, rgb=(255, 255, 255),
    )
    merged = merge_searchlist({merged.key: merged}, [fresh], now=AFTER)[restored.key]
    assert merged.brightness == 100
    assert merged.rgb == (255, 255, 255)
    assert merged.power is False
    assert merged.assumed_fields == ["power"]


def test_matching_snapshot_releases_protection_early():
    live = NomaDevice(DIRECT, online=True, brightness=40, theme=21, rgb=(0, 0, 255))
    live.mark_assumed(["brightness", "theme", "rgb"], now=NOW)
    caught_up = NomaDevice(DIRECT, online=True, brightness=40, theme=21, rgb=(0, 0, 255))
    merged = merge_searchlist({live.key: live}, [caught_up], now=NOW + 300)[live.key]
    assert merged.brightness == 40
    assert "brightness" not in merged.assumed_fields
    later = NomaDevice(DIRECT, online=True, brightness=15, theme=21, rgb=(0, 0, 255))
    merged = merge_searchlist({merged.key: merged}, [later], now=NOW + 301)[live.key]
    assert merged.brightness == 15
