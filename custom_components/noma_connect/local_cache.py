"""Private, account-bound discovery metadata for local startup."""

import hashlib
import time
from homeassistant.helpers.storage import Store
from .providers import credentials

DISCOVERY_INTERVAL = 6 * 60 * 60


class LocalDeviceCache:
    def __init__(self, hass, entry, provider):
        email, _ = credentials(entry.data, provider)
        self.account = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        self.store = Store(hass, 1, f"noma_local_devices.{entry.entry_id}.{provider}")
        self.updated_at = 0

    async def load(self):
        payload = await self.store.async_load()
        if not isinstance(payload, dict) or payload.get("account") != self.account:
            return None
        if not isinstance(payload.get("devices"), list):
            return None
        self.updated_at = payload.get("updated_at", 0)
        if not isinstance(self.updated_at, (int, float)):
            self.updated_at = 0
        return payload

    async def save(self, devices, metadata=None):
        self.updated_at = time.time()
        await self.store.async_save(
            {
                "account": self.account,
                "updated_at": self.updated_at,
                "devices": devices,
                "metadata": metadata or {},
            }
        )

    def fresh(self):
        return 0 <= time.time() - self.updated_at < DISCOVERY_INTERVAL


# Fields that make up a string's assumed state: Gen 1 colour/effect and
# commanded power, plus hub-string colour/effect that the hub never
# reports back (type 4C reports black rgb). Hub power is genuinely
# reported, so the coordinator never saves or restores it for hub
# strings; it is persisted only for Gen 1, whose power reports are
# unreliable and whose stale cached power otherwise wins after restart.
ASSUMED_STATE_FIELDS = (
    "power",
    "brightness",
    "rgb",
    "theme",
    "effect",
    "speed",
    "last_rgb",
    "last_color_theme",
)
ASSUMED_MARKABLE_FIELDS = ("power", "brightness", "rgb", "theme", "effect", "speed")


def _valid_rgb(value):
    return (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(type(component) is int and 0 <= component <= 255 for component in value)
    )


def _valid_int(value):
    return type(value) is int


def clean_assumed_state(raw):
    """Validate one persisted assumed-state record; drop anything corrupt."""
    if not isinstance(raw, dict):
        return None
    state = {}
    if type(raw.get("power")) is bool:
        state["power"] = raw["power"]
    if type(raw.get("brightness")) is int and 0 <= raw["brightness"] <= 100:
        state["brightness"] = raw["brightness"]
    for name in ("rgb", "last_rgb"):
        if _valid_rgb(raw.get(name)):
            state[name] = tuple(raw[name])
    for name in ("theme", "effect", "speed", "last_color_theme"):
        if _valid_int(raw.get(name)):
            state[name] = raw[name]
    assumed = raw.get("assumed_fields")
    if isinstance(assumed, list):
        state["assumed_fields"] = [
            name for name in assumed if name in ASSUMED_MARKABLE_FIELDS
        ]
    return state or None


def assumed_device_key(mac):
    """Hash a device MAC for storage keys; never store it raw here."""
    normalized = mac.replace(":", "").replace("-", "").strip().upper()
    return hashlib.sha256(normalized.encode()).hexdigest()


class AssumedStateCache:
    """Private, account-bound assumed colour/effect/power state.

    Stored separately from the discovery cache because that cache is only
    rewritten on cloud discovery, which a healthy local session can defer
    for hours; assumed colour must be saved when it is commanded. Device
    keys are hashes, matching the integration's no-raw-identifiers rule
    for logs and diagnostics. No credentials are stored.
    """

    def __init__(self, hass, entry, provider):
        email, _ = credentials(entry.data, provider)
        self.account = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        self.store = Store(
            hass, 1, f"noma_assumed_state.{entry.entry_id}.{provider}"
        )

    device_key = staticmethod(assumed_device_key)

    async def load(self):
        try:
            payload = await self.store.async_load()
        except Exception:  # corrupt storage must not block setup
            return {}
        if not isinstance(payload, dict) or payload.get("account") != self.account:
            return {}
        states = payload.get("states")
        if not isinstance(states, dict):
            return {}
        cleaned = {}
        for key, raw in states.items():
            state = clean_assumed_state(raw)
            if isinstance(key, str) and state is not None:
                cleaned[key] = state
        return cleaned

    async def save(self, states):
        await self.store.async_save(
            {
                "account": self.account,
                "updated_at": time.time(),
                "states": states,
            }
        )
