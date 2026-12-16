"""Number platform for NOMA Advanced Christmas (effect speed)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .device_metadata import (
    CHRISTMAS_MANUFACTURER, CHRISTMAS_HUB_MODEL, christmas_model,
)
from .const import DOMAIN
from .coordinator import NomaCoordinator
from .protocol import NomaDevice, normalize_mac


async def async_setup_entry(hass, entry, async_add_entities):
    from .providers import setup_platform

    await setup_platform(
        hass, entry, async_add_entities, "number", _async_setup_christmas
    )


async def _async_setup_christmas(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NOMA speed numbers from a config entry."""
    from .providers import christmas_coordinator

    coordinator: NomaCoordinator = christmas_coordinator(hass, entry)
    registry = dr.async_get(hass)
    hub_ids: dict[str, str] = {}
    for device in coordinator.data.values():
        if device.hub_mac:
            hub_entry = registry.async_get_device(
                identifiers={(DOMAIN, normalize_mac(device.hub_mac))}
            )
            if hub_entry is not None:
                hub_ids[normalize_mac(device.hub_mac)] = hub_entry.id

    entities = [
        NomaSpeed(
            coordinator,
            device,
            hub_ids.get(normalize_mac(device.hub_mac)) if device.hub_mac else None,
        )
        for device in coordinator.data.values()
        if not device.is_hub
    ]
    async_add_entities(entities)


class NomaSpeed(CoordinatorEntity[NomaCoordinator], NumberEntity):
    """Effect/animation speed for one NOMA device (app slider range)."""

    _attr_native_min_value = 1
    _attr_native_max_value = 10
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER
    _attr_name = "Speed"
    _attr_icon = "mdi:speedometer"

    def __init__(
        self,
        coordinator: NomaCoordinator,
        device: NomaDevice,
        hub_device_id: str | None = None,
    ) -> None:
        super().__init__(coordinator, context=device.key)
        self._key = device.key
        self._attr_unique_id = f"{device.key}_speed"
        info_kwargs: dict = {
            "identifiers": {(DOMAIN, device.key)},
            "name": device.name or f"NOMA {device.key[-4:]}",
            "manufacturer": CHRISTMAS_MANUFACTURER,
            "model": christmas_model(device.type_code),
        }
        if device.hub_mac and hub_device_id:
            info_kwargs["via_device_id"] = hub_device_id
        elif device.hub_mac:
            info_kwargs["via_device"] = (DOMAIN, normalize_mac(device.hub_mac))
        self._attr_device_info = DeviceInfo(**info_kwargs)

    @property
    def _device(self) -> NomaDevice | None:
        return self.coordinator.data.get(self._key)

    @property
    def available(self) -> bool:
        device = self._device
        return (
            super().available
            and device is not None
            and self.coordinator.client.device_available(device)
            and (device.theme in range(1, 6) or device.effect in (2, 3))
        )

    @property
    def native_value(self) -> float | None:
        device = self._device
        if device is None or device.speed is None:
            return None
        return max(1, min(10, device.speed))

    async def async_set_native_value(self, value: float) -> None:
        device = self._device
        if device is None:
            return
        client = self.coordinator.client
        await client.async_control(
            device, lambda target: client.set_speed(target, int(value))
        )
        self.async_write_ha_state()
