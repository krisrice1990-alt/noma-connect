"""Wire protocol for NOMA Advanced Christmas devices.

Pure-stdlib implementation of the frame codec, the hub ``sendB`` wrapper,
the /device/searchlist device model and the incoming status-message parser,
mirroring the Android app (MyApp.java, i0/j0 parsers and the frame builders
G0/B0/M0 and friends). No Home Assistant imports live in this module so it
can be unit-tested standalone.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time

try:
    from .logging_utils import sample
except ImportError:
    from logging_utils import sample
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

try:  # Home Assistant package context
    from .const import (
        FRAME_HEADER,
        FRAME_TRAILER,
        HUB_TYPE_CODES,
        OP_READ_STATUS,
        SOLID_THEME_IDS,
        THEME_RGB,
    )
except ImportError:  # standalone / test context
    from const import (  # type: ignore[no-redef]
        FRAME_HEADER,
        FRAME_TRAILER,
        HUB_TYPE_CODES,
        OP_READ_STATUS,
        SOLID_THEME_IDS,
        THEME_RGB,
    )


# ---------------------------------------------------------------------------
# Frame codec
# ---------------------------------------------------------------------------
# Frame layout (built exactly like the app):
#   [0]    0xD5 header
#   [1]    length byte = total frame bytes - 3  (= 3 + len(payload))
#          Verified against the app's own templates: the read-status
#          template is D5 03 .. 5D with an empty payload, and the power
#          template is D5 04 .. 5D with a 1-byte payload.
#   [2]    random XOR key
#   [3]    opcode XOR key
#   [4..]  payload bytes, each XOR key
#   [-2]   checksum = (1 - sum(bytes[1..-2] as transmitted, i.e. after XOR))
#          & 0xFF
#   [-1]   0x5D trailer


def build_frame(opcode: int, payload: bytes = b"", key: Optional[int] = None) -> bytes:
    """Build one command frame exactly like the app's builders do."""
    if key is None:
        key = secrets.randbelow(256)
    key &= 0xFF
    length = 3 + len(payload)
    body = bytearray()
    body.append(length)
    body.append(key)
    body.append((opcode & 0xFF) ^ key)
    body.extend(b ^ key for b in payload)
    checksum = (1 - sum(body)) & 0xFF
    return bytes([FRAME_HEADER]) + bytes(body) + bytes([checksum, FRAME_TRAILER])


def build_rgb_frames(
    type_code: str, rgb: tuple[int, int, int], *, key: Optional[int] = None
) -> list[bytes]:
    """App 4.2.2 MainActivity.u6 -> MyApp.w0/x0/y0, all bulbs one RGB.

    The app chooses 24/48-slot palettes by product type; its 500-light
    product uses ten pages of 50. A 12-light palette repeats twice.
    No preset lookup, gamma conversion, or brightness scaling is applied.
    """
    if len(rgb) != 3 or any(type(v) is not int or not 0 <= v <= 255 for v in rgb):
        raise ValueError("RGB must contain three integer values from 0 to 255")
    kind = type_code.upper()
    color = bytes(rgb)
    if kind == "8B":
        return [
            build_frame(0x93, bytes([page]) + color * 50, key=key) for page in range(10)
        ]
    if kind in {"5B", "50", "51", "58", "56", "8D"}:
        return [build_frame(0xA8, color * 48, key=key)]
    return [build_frame(0xA0, color * 24, key=key)]


def verify_frame(frame: bytes) -> bool:
    """Check header, trailer, length byte and checksum of a raw frame."""
    if len(frame) < 6:
        return False
    if frame[0] != FRAME_HEADER or frame[-1] != FRAME_TRAILER:
        return False
    if frame[1] != len(frame) - 3:
        return False
    return (1 - sum(frame[1:-2])) & 0xFF == frame[-2]


def dexor_frame(frame: bytes) -> Optional[tuple[int, bytes]]:
    """De-XOR a received frame.

    Returns (opcode, payload) where payload is everything between the
    opcode byte and the checksum byte, de-XORed. Returns None if the
    frame is not a plausible NOMA frame.
    """
    if len(frame) < 6 or frame[0] != FRAME_HEADER or frame[-1] != FRAME_TRAILER:
        return None
    length = frame[1]
    if length != len(frame) - 3:
        return None
    key = frame[2]
    plain = bytes(b ^ key for b in frame[3:-2])
    if not plain:
        return None
    return plain[0], plain[1:]


def _remap_effect(raw: int) -> int:
    """The app remaps the status-frame effect byte: 0->2, 1->3, 2->1."""
    return {0: 2, 1: 3, 2: 1}.get(raw, raw)


# ---------------------------------------------------------------------------
# Hub sendB wrapper
# ---------------------------------------------------------------------------


def mac_to_bytes(mac: str) -> bytes:
    """Convert a 12-hex-digit MAC string to 6 raw bytes."""
    cleaned = mac.replace(":", "").replace("-", "").strip()
    return bytes.fromhex(cleaned)


def wrap_sendb(frame: bytes, product_macs: Iterable[str]) -> bytes:
    """Wrap a frame for hub products, exactly like the app's send path.

    Layout: ASCII "sendB" + 1-byte count + each product MAC as 6 raw
    bytes + the frame. A count of 0xFF means "all products of the hub";
    the app uses it only when every product of a hub is targeted, so for
    an explicit list the real count is used.
    """
    macs = list(product_macs)
    out = bytearray(b"sendB")
    out.append(len(macs) & 0xFF)
    for mac in macs:
        out.extend(mac_to_bytes(mac))
    out.extend(frame)
    return bytes(out)


# ---------------------------------------------------------------------------
# Device model (from /device/searchlist)
# ---------------------------------------------------------------------------


# Fields the /device/searchlist snapshot carries. Power is not among
# them: the app seeds brightness/theme/effect/speed/colour from the
# snapshot after login and learns power only from live reports.
SEARCHLIST_FIELDS = ("brightness", "theme", "effect", "speed", "rgb")

# How long a just-commanded (assumed) or just-reported value wins over
# the searchlist snapshot. The snapshot poll runs every 300 s and can
# lag a command. This is the conservative fallback for known stale or
# ambiguous snapshots, not a blanket delay: a distinct account change can
# sync immediately when its baseline is known.
SEARCHLIST_PROTECTION_WINDOW = 660.0
SNAPSHOT_HISTORY_LIMIT = 32


def normalize_mac(mac: str) -> str:
    """Normal form used as a dict key (server MACs keep their own case for
    topic building; embedded report MACs are lowercase hex)."""
    return mac.replace(":", "").replace("-", "").strip().upper()


@dataclass
class NomaDevice:
    """One hub, one hub product, or one standalone (Gen 1) device."""

    mac: str  # MAC exactly as the server reported it (used for topics)
    name: str = ""
    type_code: str = ""  # aws_type from searchlist / 0xB1 product type
    hub_mac: Optional[str] = None  # set for hub products
    is_hub: bool = False
    online: bool = False
    # State seeded from reports/snapshots, or explicit Gen 1 commands.
    # assumed_fields records which commanded values remain unconfirmed.
    power: Optional[bool] = None
    assumed_fields: list[str] = field(default_factory=list)
    # Fields learned from a genuine report or restored command this session.
    # A later searchlist snapshot must not replace these with stale cloud values.
    reported_fields: list[str] = field(default_factory=list)
    # Monotonic timestamps for the two markings above. Assumed/reported
    # values only win over the searchlist snapshot for a bounded window
    # (SEARCHLIST_PROTECTION_WINDOW); after that a newer snapshot value
    # syncs in, which is how official-app changes reach Home Assistant
    # for fields the snapshot carries. Power has no snapshot field, so
    # assumed power never expires this way.
    assumed_at: dict[str, float] = field(default_factory=dict)
    reported_at: dict[str, float] = field(default_factory=dict)
    # Raw account observations stay separate from live/commanded values.
    snapshot_values: dict[str, Any] = field(default_factory=dict)
    snapshot_targets: dict[str, Any] = field(default_factory=dict)
    snapshot_stale: dict[str, list[Any]] = field(default_factory=dict)
    snapshot_overflow: list[str] = field(default_factory=list)
    snapshot_decisions: dict[str, list[str]] = field(default_factory=dict)
    brightness: Optional[int] = None  # 0-100, the app's dimmer percent
    theme: Optional[int] = None  # theme id (searchlist "mode")
    effect: Optional[int] = None  # lightshow/effect index
    speed: Optional[int] = None
    rgb: Optional[tuple[int, int, int]] = None
    motion: Optional[bool] = None
    last_rgb: Optional[tuple[int, int, int]] = (
        None  # last HA color for returning from a show
    )
    last_color_theme: Optional[int] = None
    # Airblown extras (only filled when a 0xAC status frame arrives)
    ab_playing: Optional[bool] = None
    ab_song: Optional[int] = None
    ab_volume: Optional[int] = None
    ab_mode: Optional[int] = None
    ab_song_count: Optional[int] = None

    @property
    def key(self) -> str:
        return normalize_mac(self.mac)

    @property
    def endpoint_mac(self) -> str:
        """The MAC whose MQTT topic this device is reached on."""
        return self.hub_mac if self.hub_mac else self.mac

    def mark_assumed(self, fields, now: Optional[float] = None) -> None:
        """Mark commanded-but-unconfirmed fields, stamping the window."""
        stamp = time.monotonic() if now is None else now
        self.assumed_fields = sorted(set(self.assumed_fields) | set(fields))
        for name in fields:
            self.assumed_at[name] = stamp
            if name not in SEARCHLIST_FIELDS:
                continue
            current = getattr(self, name)
            history = self.snapshot_stale.setdefault(name, [])
            for value in (self.snapshot_values.get(name), self.snapshot_targets.get(name)):
                if value is not None and value != current and value not in history:
                    history.append(value)
            if len(history) > SNAPSHOT_HISTORY_LIMIT and name not in self.snapshot_overflow:
                self.snapshot_overflow.append(name)
            self.snapshot_stale[name] = history[-SNAPSHOT_HISTORY_LIMIT:]
            self.snapshot_targets[name] = current

    def clear_assumed(self, fields) -> None:
        drop = set(fields)
        self.assumed_fields = [f for f in self.assumed_fields if f not in drop]
        for name in drop:
            self.assumed_at.pop(name, None)

    def mark_reported(self, fields, now: Optional[float] = None) -> None:
        """Mark genuinely reported fields, stamping the window."""
        stamp = time.monotonic() if now is None else now
        for name in fields:
            if name not in self.reported_fields:
                self.reported_fields.append(name)
            self.reported_at[name] = stamp
            if name in SEARCHLIST_FIELDS:
                previous = getattr(self, name)
                history = self.snapshot_stale.setdefault(name, [])
                if previous is not None and previous not in history:
                    history.append(previous)
                if len(history) > SNAPSHOT_HISTORY_LIMIT and name not in self.snapshot_overflow:
                    self.snapshot_overflow.append(name)
                self.snapshot_stale[name] = history[-SNAPSHOT_HISTORY_LIMIT:]


def _device_from_entry(entry: dict[str, Any], hub_mac: Optional[str]) -> NomaDevice:
    color = entry.get("color")
    rgb = None
    if isinstance(color, int) and color != 0:
        # The app ORs the colour with opaque alpha; the low 24 bits are
        # R, G, B. A colour of 0 in the snapshot means "no colour".
        rgb = ((color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF)
    aws_type = str(entry.get("aws_type", ""))
    return NomaDevice(
        mac=str(entry.get("mac", "")),
        name=str(entry.get("aws_name", "") or ""),
        type_code=aws_type,
        hub_mac=hub_mac,
        is_hub=aws_type in HUB_TYPE_CODES,
        online=bool(entry.get("online", 0)),
        brightness=_opt_int(entry.get("brightness")),
        theme=_opt_int(entry.get("mode")),
        effect=_opt_int(entry.get("effect")),
        speed=_opt_int(entry.get("speed")),
        rgb=rgb,
    )


def _opt_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except TypeError, ValueError:
        return None


def parse_searchlist(data: dict[str, Any]) -> list[NomaDevice]:
    """Parse a /device/searchlist response into the flat device model.

    Hubs come back as devices in their own right (aws_type "0"/"00") with
    a "sub" list of products; every other top-level device is a
    standalone Gen 1 device.
    """
    devices: list[NomaDevice] = []
    for entry in data.get("devices", []) or []:
        if not isinstance(entry, dict) or not entry.get("mac"):
            continue
        device = _device_from_entry(entry, hub_mac=None)
        devices.append(device)
        if device.is_hub:
            for sub in entry.get("sub", []) or []:
                if isinstance(sub, dict) and sub.get("mac"):
                    devices.append(_device_from_entry(sub, hub_mac=device.mac))
    return devices


def merge_searchlist(
    existing: dict[str, NomaDevice],
    fresh: list[NomaDevice],
    now: Optional[float] = None,
) -> dict[str, NomaDevice]:
    """Merge a fresh searchlist snapshot into the live device dict.

    Raw account baselines are separate from the displayed state. Inside
    the protection window, snapshots matching a pre-command or older
    command value stay held; distinct account changes can sync on the
    next refresh. Unknown baselines retain conservative bounded protection.
    Theme/RGB move together. Power has no account-snapshot field and is
    always kept from live/assumed state; a snapshot never confirms a write.
    """
    stamp = time.monotonic() if now is None else now
    merged: dict[str, NomaDevice] = {}
    for device in fresh:
        old = existing.get(device.key)
        if old is not None:
            # Keep live-only state the server snapshot cannot provide.
            device.power = old.power
            device.assumed_fields = list(old.assumed_fields)
            device.reported_fields = list(old.reported_fields)
            device.assumed_at = dict(old.assumed_at)
            device.reported_at = dict(old.reported_at)
            device.last_rgb = old.last_rgb
            device.last_color_theme = old.last_color_theme
            device.motion = old.motion
            device.ab_playing = old.ab_playing
            device.ab_song = old.ab_song
            device.ab_volume = old.ab_volume
            device.ab_mode = old.ab_mode
            device.ab_song_count = old.ab_song_count
            device.snapshot_values = dict(old.snapshot_values)
            device.snapshot_targets = dict(old.snapshot_targets)
            device.snapshot_stale = {k: list(v) for k, v in old.snapshot_stale.items()}
            device.snapshot_overflow = list(old.snapshot_overflow)
            snapshot_values = {
                field_name: getattr(device, field_name)
                for field_name in SEARCHLIST_FIELDS
            }
            for field_name in SEARCHLIST_FIELDS:
                if getattr(device, field_name) is None:
                    setattr(device, field_name, getattr(old, field_name))
            if not device.type_code:
                device.type_code = old.type_code

            def protected(marked, stamps, field_name):
                if field_name not in marked:
                    return False
                marked_at = stamps.get(field_name)
                if marked_at is None:
                    # Legacy/restored marking with no stamp: protect this
                    # merge and stamp it, so protection stays bounded.
                    stamps[field_name] = stamp
                    return True
                return stamp - marked_at <= SEARCHLIST_PROTECTION_WINDOW

            active = {
                name for name in SEARCHLIST_FIELDS
                if protected(old.assumed_fields, device.assumed_at, name)
                or protected(old.reported_fields, device.reported_at, name)
            }
            decisions: dict[str, list[str]] = {}

            def same(name, left, right):
                if name == "rgb" and left is not None and right is not None:
                    return tuple(left) == tuple(right)
                return left == right

            for group in (("brightness",), ("effect",), ("speed",), ("theme", "rgb")):
                present = [name for name in group if snapshot_values[name] is not None]
                differing = [name for name in present
                             if not same(name, snapshot_values[name], getattr(old, name))]
                guarded = bool(active.intersection(group))
                reason = "unprotected"
                hold = False
                if guarded and differing:
                    known = True
                    stale = False
                    overflow = False
                    for name in differing:
                        history = [value for value in old.snapshot_stale.get(name, [])
                                   if not same(name, value, getattr(old, name))]
                        baseline = old.snapshot_values.get(name)
                        if baseline is not None:
                            history.append(baseline)
                        target = old.snapshot_targets.get(name)
                        if target is not None and not same(name, target, getattr(old, name)):
                            history.append(target)
                        if not history:
                            known = False
                        if name in old.snapshot_overflow:
                            overflow = True
                            known = False
                        if any(same(name, snapshot_values[name], value) for value in history):
                            stale = True
                    hold = stale or not known
                    reason = ("known_stale" if stale else "history_limit" if overflow
                              else "unknown_baseline" if not known else "new_snapshot")
                elif guarded:
                    reason = "partial_snapshot" if active.intersection(group) - set(present) else "caught_up"
                elif differing and any(name in old.assumed_fields or name in old.reported_fields for name in group):
                    reason = "protection_expired"
                decisions.setdefault(reason, []).extend(present)
                if hold:
                    # Colour is a unit: matching theme alone cannot release
                    # protection while the RGB from this snapshot is stale.
                    for name in group:
                        setattr(device, name, getattr(old, name))
                    continue
                release = [] if reason == "partial_snapshot" else group if reason == "new_snapshot" else present
                for name in release:
                    device.clear_assumed([name])
                    if name in device.reported_fields:
                        device.reported_fields.remove(name)
                    device.reported_at.pop(name, None)
                    device.snapshot_targets.pop(name, None)
                    device.snapshot_stale.pop(name, None)
                    if name in device.snapshot_overflow:
                        device.snapshot_overflow.remove(name)
            # Always retain raw observations, even when they were held. Never
            # turn an omitted/black colour into an observed colour value.
            device.snapshot_values.update({k: v for k, v in snapshot_values.items() if v is not None})
            device.snapshot_decisions = {k: sorted(v) for k, v in decisions.items() if v}
            session, slot = packet_identity(device.key)
            logging.getLogger(__name__).debug(
                "NOMA snapshot merge session=%s target_slot=%d decisions=%s",
                session, slot, device.snapshot_decisions,
            )
            # Assumed fields the snapshot does not carry (power, motion)
            # keep their marking until a genuine report replaces them.
            for field_name in old.assumed_fields:
                if field_name not in SEARCHLIST_FIELDS and hasattr(
                    device, field_name
                ):
                    setattr(device, field_name, getattr(old, field_name))
            # Keep the return-to-colour memory in step with a colour or
            # theme the snapshot just synced in.
            if device.rgb is not None and device.rgb != old.rgb:
                device.last_rgb = device.rgb
            if (
                device.theme is not None
                and device.theme != old.theme
                and device.theme not in (45, 46)
            ):
                device.last_color_theme = device.theme
        if old is None:
            device.snapshot_values = {
                name: getattr(device, name) for name in SEARCHLIST_FIELDS
                if getattr(device, name) is not None
            }
            device.snapshot_decisions = {"initial": sorted(device.snapshot_values)}
        merged[device.key] = device
    return merged


# ---------------------------------------------------------------------------
# Incoming message parsing (mirror of MyApp.i0 / MyApp.j0)
# ---------------------------------------------------------------------------


@dataclass
class StateUpdate:
    """A partial state change for one device, keyed by normalized MAC."""

    mac_key: str
    updates: dict[str, Any] = field(default_factory=dict)
    # APK display semantics may derive companion fields from a notification.
    # They must not substitute for explicit fields during command verification.
    derived_fields: tuple[str, ...] = ()


def _signed_byte(value: int) -> int:
    """Match Java byte-to-int promotion used by the APK's dimmer handlers."""
    return value if value < 128 else value - 256


def _dimmer_updates(value: int) -> dict[str, Any]:
    """Apply APK signed dimmer power semantics without fabricating brightness.

    Handlers 5/28 treat the signed byte as on only when positive. Values
    outside HA's 0-100 scale cannot confirm a valid brightness command;
    omit brightness and retain its last known value instead of clamping.
    """
    dimmer = _signed_byte(value)
    updates: dict[str, Any] = {"power": dimmer > 0}
    if 0 <= dimmer <= 100:
        updates["brightness"] = dimmer
    return updates


def _programme_update(mac_key: str, theme: int) -> StateUpdate:
    """Apply a programme notification, including the APK power-on display.

    A solid preset also replaces an earlier custom RGB value with that
    preset's colour, matching the Home Assistant preset command path.
    """
    updates: dict[str, Any] = {"theme": theme, "power": True}
    derived = ["power"]
    if theme in SOLID_THEME_IDS:
        updates["rgb"] = THEME_RGB[theme]
        derived.append("rgb")
    return StateUpdate(mac_key, updates, tuple(derived))


def _status_updates(payload: bytes) -> Optional[dict[str, Any]]:
    """Parse a de-XORed 0xA6 status payload.

    Payload here is the frame content after the opcode byte, laid out
    exactly as the app reads the Bdata-embedded frame:
      [0] flags (bit0 power, bit1 motion/music)
      [1] dimmer, [2] effect raw, [3] speed, [4] theme, [5] unused,
      [6..8] R, G, B
    (Absolute offsets in the Bdata message are these + 15.)
    """
    if len(payload) < 9:
        return None
    flags = payload[0]
    speed = payload[3]
    dimmer = _signed_byte(payload[1])
    updates = {
        # Handler 29 marks a hub child off when the switch is off or the
        # signed dimmer is nonpositive. The power bit alone is not enough.
        "power": bool(flags & 0x01) and dimmer > 0,
        "motion": bool(flags & 0x02),
        "effect": _remap_effect(payload[2]),
        "speed": speed if speed != 0 else 1,
        "theme": payload[4],
    }
    if 0 <= dimmer <= 100:
        updates["brightness"] = dimmer
    rgb = (payload[6], payload[7], payload[8])
    # Some hub strings report black here whatever colour they are showing.
    # As in the searchlist snapshot, colour 0 means "no colour reported",
    # so omit it rather than overwriting a known/commanded colour or
    # failing command verification against a value the device never
    # actually reported. A genuine non-black report still replaces it.
    if rgb != (0, 0, 0):
        updates["rgb"] = rgb
    return updates


def _airblown_updates(payload: bytes) -> dict[str, Any]:
    """Parse a de-XORed 0xAC Airblown payload (frame-relative layout:
    song, playing, volume, mode, song count — Bdata absolute 15..19)."""
    updates: dict[str, Any] = {}
    if len(payload) > 0:
        updates["ab_song"] = payload[0]
    if len(payload) > 1:
        updates["ab_playing"] = payload[1] != 0
    if len(payload) > 2:
        updates["ab_volume"] = payload[2]
    if len(payload) > 3:
        updates["ab_mode"] = payload[3]
    if len(payload) > 4:
        updates["ab_song_count"] = payload[4]
    return updates


def report_frame(payload: bytes) -> bytes:
    """Extract the declared binary report, leaving transport suffix bytes out.

    MyApp.i0/j0 accept Bdata when its enclosing message is at least length+14
    bytes. MQTT can deliver that whole message whereas LAN extracts the frame.
    Never trim binary field values or search for an arbitrary trailer byte.
    """
    if not payload.startswith(b"Bdata"):
        return payload
    frame = payload[11:]
    if len(frame) >= 2 and frame[0] == FRAME_HEADER:
        length = frame[1] + 3
        if length >= 6 and len(frame) >= length:
            return frame[:length]
    return frame


def _binary_frame_updates(
    frame: bytes, *, hub_forwarded: bool = False
) -> Optional[dict[str, Any]]:
    """Handle a raw 0xD5 binary frame (direct device or Bdata-embedded)."""
    if not verify_frame(frame):
        return None
    decoded = dexor_frame(frame)
    if decoded is None:
        return None
    opcode, payload = decoded
    if opcode == OP_READ_STATUS:  # 0xA6 light status
        # MyApp.i0/j0 decode this layout only inside Bdata. A bare
        # direct-device A6 frame is not an established Gen 1 power report.
        if not hub_forwarded:
            return None
        return _status_updates(payload)
    if opcode == 0xB1:  # product type report; value is one byte
        if payload:
            return {"type_code": f"{payload[0]:02X}"}
        return None
    if opcode == 0xAC:  # Airblown status
        return _airblown_updates(payload)
    # 0xA2 MCU version and anything else: not state we track.
    return None


def parse_message(endpoint_mac: str, payload: bytes) -> list[StateUpdate]:
    """Parse one incoming MQTT payload into state updates.

    ``endpoint_mac`` is the topic suffix: the MAC of the device or hub the
    message arrived from. Unknown or malformed messages return an empty
    list — this function never raises.
    """
    try:
        return _parse_message(endpoint_mac, payload)
    except Exception:  # parser must never crash the MQTT callback
        suppressed = sample(("parser", "unexpected"))
        if suppressed is not None:
            logging.getLogger(__name__).debug("NOMA report parser rejected reason=unexpected suppressed=%d", suppressed)
        return []


def _parse_message(endpoint_mac: str, payload: bytes) -> list[StateUpdate]:
    if not payload:
        return []
    endpoint_key = normalize_mac(endpoint_mac)

    # --- Hub-forwarded reports -------------------------------------------
    if payload.startswith(b"Bdata") and len(payload) >= 11:
        product_key = payload[5:11].hex().upper()
        updates = _binary_frame_updates(report_frame(payload), hub_forwarded=True)
        if updates:
            return [StateUpdate(product_key, updates)]
        return []

    if payload.startswith(b"Btheme") and len(payload) >= 13:
        product_key = payload[6:12].hex().upper()
        return [_programme_update(product_key, payload[12])]

    if payload.startswith(b"Bcolor") and len(payload) >= 15:
        product_key = payload[6:12].hex().upper()
        rgb = (payload[12], payload[13], payload[14])
        if rgb == (0, 0, 0):
            # Colour 0 is "no colour reported", not a black light.
            return []
        # MainActivity handler 30 selects custom colour (46) and marks
        # this child on when the genuine Bcolor notification arrives.
        return [StateUpdate(product_key, {"rgb": rgb, "theme": 46, "power": True}, ("theme", "power"))]

    if payload.startswith(b"Bswitch") and len(payload) >= 14:
        product_key = payload[7:13].hex().upper()
        return [StateUpdate(product_key, {"power": payload[13] != 0})]

    if payload.startswith(b"Bbright") and len(payload) >= 14:
        product_key = payload[7:13].hex().upper()
        # Handlers 5/28 use a received dimmer value as the power display:
        # positive is on, zero is off (not an assumed command result).
        return [StateUpdate(product_key, _dimmer_updates(payload[13]), ("power",))]

    # Hub product online list: "ble" + count + per-product
    # (6-byte MAC + 1 online byte). Seen on the local path in the app;
    # handled here too so the same parser serves both transports.
    if payload.startswith(b"ble") and len(payload) >= 4:
        count = payload[3]
        updates: list[StateUpdate] = []
        for i in range(count):
            off = 4 + i * 7
            if off + 7 > len(payload):
                break
            product_key = payload[off : off + 6].hex().upper()
            updates.append(StateUpdate(product_key, {"online": payload[off + 6] != 0}))
        return updates

    # --- ASCII reports that carry no state we track ----------------------
    if payload.startswith((b"timer=", b"Htimer=", b"wifiv=", b"resetHUB", b"Log:")):
        return []

    # --- Direct-device ASCII reports (sender is the endpoint itself) -----
    if payload.startswith(b"switch") and len(payload) >= 7:
        return [StateUpdate(endpoint_key, {"power": payload[6] != 0})]

    if payload.startswith(b"bright") and len(payload) >= 7:
        return [StateUpdate(endpoint_key, _dimmer_updates(payload[6]), ("power",))]

    if payload.startswith(b"mode") and len(payload) >= 5:
        # The app files the "mode" report under "theme".
        # MainActivity handler 27 also marks the reporting string on.
        return [_programme_update(endpoint_key, payload[4])]

    if payload.startswith(b"color") and len(payload) >= 8:
        rgb = (payload[5], payload[6], payload[7])
        if rgb == (0, 0, 0):
            return []
        return [StateUpdate(endpoint_key, {"rgb": rgb, "theme": 46, "power": True}, ("theme", "power"))]

    # --- Direct binary frame ---------------------------------------------
    if payload[0] == FRAME_HEADER:
        updates = _binary_frame_updates(payload)
        if updates:
            return [StateUpdate(endpoint_key, updates)]
        return []

    return []


_packet_slots: dict[str, int] = {}
_packet_slot_lock = threading.Lock()
_packet_session = secrets.token_hex(4)


def packet_identity(mac: str) -> tuple[str, int]:
    """Process-local log identity; never derived from private address bytes."""
    key = normalize_mac(mac)
    with _packet_slot_lock:
        slot = _packet_slots.setdefault(key, len(_packet_slots) + 1)
    return _packet_session, slot


def log_packet(transport: str, endpoint: str, payload: bytes) -> None:
    """Log only allowlisted framing metadata, never values or identifiers."""
    logger = logging.getLogger(__name__)
    if not logger.isEnabledFor(logging.DEBUG):
        return
    session, slot = packet_identity(endpoint)
    kind = "unknown"
    for prefix in (b"Bdata", b"Bswitch", b"Bbright", b"Btheme", b"Bcolor",
                   b"wifiv=", b"timer=", b"switch", b"bright", b"mode",
                   b"color", b"mac", b"ble", b"Log:"):
        if payload.startswith(prefix):
            kind = prefix.decode("ascii")
            break
    suppressed = sample((session, slot, transport, kind)) if kind in {"mac", "ble"} else 0
    if suppressed is None:
        return
    frame = report_frame(payload)
    opcode = "none"
    if frame.startswith(bytes([FRAME_HEADER])):
        kind = "Bdata" if kind == "Bdata" else "binary"
        if verify_frame(frame):
            decoded = dexor_frame(frame)
            if decoded is not None:
                opcode = f"0x{decoded[0]:02X}"
    # Parse only complete recognized reports. A partial/coalesced chunk must
    # not pretend its receiver is the embedded light addressed by Bdata.
    reports = (parse_message(endpoint, payload)
               if not frame.startswith(bytes([FRAME_HEADER])) or verify_frame(frame)
               else [])
    targets = sorted({packet_identity(update.mac_key)[1] for update in reports})
    frame_bytes = len(frame) if frame.startswith(bytes([FRAME_HEADER])) and verify_frame(frame) else 0
    trailing_bytes = len(payload) - 11 - frame_bytes if kind == "Bdata" and frame_bytes else 0
    logger.debug(
        "NOMA packet session=%s transport=%s endpoint_slot=%d target_slots=%s kind=%s bytes=%d opcode=%s frame_bytes=%d trailing_bytes=%d suppressed=%d",
        session, transport, slot, targets, kind, len(payload), opcode, frame_bytes, trailing_bytes, suppressed,
    )
