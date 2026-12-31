"""Home Assistant device registry helpers for Christmas devices."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .device_metadata import CHRISTMAS_HUB_MODEL, CHRISTMAS_MANUFACTURER, christmas_model
from .protocol import NomaDevice, normalize_mac


def ensure_hub_device_ids(
    hass: HomeAssistant,
    entry: ConfigEntry,
    devices: Mapping[str, NomaDevice] | Iterable[NomaDevice],
) -> dict[str, str]:
    """Create hub devices and return hub MAC -> HA device id."""
    registry = dr.async_get(hass)
    items = devices.values() if hasattr(devices, "values") else devices
    hub_ids: dict[str, str] = {}
    for device in items:
        if not device.is_hub:
            continue
        hub_entry = registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, device.key)},
            name=device.name or "NOMA Hub",
            manufacturer=CHRISTMAS_MANUFACTURER,
            model=CHRISTMAS_HUB_MODEL,
        )
        hub_ids[device.key] = hub_entry.id
        hub_ids[normalize_mac(device.key)] = hub_entry.id
    return hub_ids


def hub_via_device_id(hub_ids: dict[str, str], hub_mac: str | None) -> str | None:
    if not hub_mac:
        return None
    return hub_ids.get(normalize_mac(hub_mac))


def christmas_child_device_info(
    device: NomaDevice, via_device_id: str | None = None
) -> dict:
    info_kwargs: dict = {
        "identifiers": {(DOMAIN, device.key)},
        "name": device.name or f"NOMA {device.key[-4:]}",
        "manufacturer": CHRISTMAS_MANUFACTURER,
        "model": christmas_model(device.type_code),
    }
    if device.hub_mac and via_device_id:
        info_kwargs["via_device_id"] = via_device_id
    return info_kwargs
