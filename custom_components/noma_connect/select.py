"""Select platform for NOMA Advanced Christmas (animation mode).

In the app, the programme (colour/show) and the animation mode are two
separate choices: for a solid programme the user can pick Steady,
Glimmer or Chasing. The light entity's effect is the programme; this
select is the animation mode.
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .device_metadata import (
    CHRISTMAS_MANUFACTURER, CHRISTMAS_HUB_MODEL, christmas_model,
)
from .const import (
    DOMAIN,
    EFFECT_MODE_BY_NAME,
    EFFECT_MODE_NAMES,
    COLOR_PRESET_IDS,
    THEME_NAMES,
    THEME_ID_BY_NAME,
)
from .coordinator import NomaCoordinator
from .protocol import NomaDevice, normalize_mac

OPTIONS = [EFFECT_MODE_NAMES[mode] for mode in sorted(EFFECT_MODE_NAMES)]


async def async_setup_entry(hass, entry, async_add_entities):
    from .providers import setup_platform

    await setup_platform(
        hass, entry, async_add_entities, "select", _async_setup_christmas
    )


async def _async_setup_christmas(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NOMA animation-mode selects from a config entry."""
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
        NomaAnimationMode(
            coordinator,
            device,
            hub_ids.get(normalize_mac(device.hub_mac)) if device.hub_mac else None,
        )
        for device in coordinator.data.values()
        if not device.is_hub
    ]
    entities.extend(
        NomaColorPreset(
            coordinator,
            device,
            hub_ids.get(normalize_mac(device.hub_mac)) if device.hub_mac else None,
        )
        for device in coordinator.data.values()
        if not device.is_hub
    )
    async_add_entities(entities)


class NomaAnimationMode(CoordinatorEntity[NomaCoordinator], SelectEntity):
    """Steady / Glimmer / Chasing for one NOMA device."""

    _attr_name = "Animation"
    _attr_has_entity_name = True
    _attr_icon = "mdi:animation"
    _attr_options = OPTIONS

    def __init__(
        self,
        coordinator: NomaCoordinator,
        device: NomaDevice,
        hub_device_id: str | None = None,
    ) -> None:
        super().__init__(coordinator, context=device.key)
        self._key = device.key
        self._attr_unique_id = f"{device.key}_animation"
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
    def _device_available(self) -> bool:
        device = self._device
        return (
            super().available
            and device is not None
            and self.coordinator.client.device_available(device)
        )

    @property
    def available(self) -> bool:
        device = self._device
        return self._device_available and device.theme not in range(1, 6)

    @property
    def current_option(self) -> str | None:
        device = self._device
        if device is None or device.effect is None:
            return None
        return EFFECT_MODE_NAMES.get(device.effect)

    async def async_select_option(self, option: str) -> None:
        device = self._device
        mode = EFFECT_MODE_BY_NAME.get(option)
        if device is None or mode is None:
            return
        client = self.coordinator.client
        await client.async_control(
            device, lambda target: client.set_effect_mode(target, mode)
        )
        self.async_write_ha_state()


class NomaColorPreset(NomaAnimationMode):
    """App whites, solid colors and multicolor themes, separate from LightShows."""

    _attr_name = "Color preset"
    _attr_icon = "mdi:palette"
    _attr_options = [THEME_NAMES[tid] for tid in sorted(COLOR_PRESET_IDS)]

    def __init__(self, coordinator, device, hub_device_id=None) -> None:
        super().__init__(coordinator, device, hub_device_id)
        self._attr_unique_id = f"{device.key}_color_preset"

    @property
    def available(self) -> bool:
        return self._device_available

    @property
    def current_option(self) -> str | None:
        device = self._device
        if device is None or device.theme not in COLOR_PRESET_IDS:
            return None
        return THEME_NAMES[device.theme]

    async def async_select_option(self, option: str) -> None:
        device = self._device
        theme_id = THEME_ID_BY_NAME.get(option)
        if device is None or theme_id not in COLOR_PRESET_IDS:
            return
        client = self.coordinator.client
        await client.async_control(
            device, lambda target: client.set_theme(target, theme_id)
        )
        self.async_write_ha_state()
