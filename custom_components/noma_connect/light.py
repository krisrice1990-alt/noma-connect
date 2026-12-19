"""Light platform for NOMA Advanced Christmas.

One light entity per controllable device: every Gen 1 standalone device
and every Gen 2 hub product. Entities are built from whatever the
account's device list reports (capability/type-driven), never from a
hard-coded product list, so any product type the app supports gets a
working light.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .device_metadata import (
    CHRISTMAS_MANUFACTURER, CHRISTMAS_HUB_MODEL, christmas_model,
)
from .const import (
    DOMAIN,
    EFFECT_MODE_NAMES,
    SOLID_THEME_IDS,
    THEME_ID_BY_NAME,
    THEME_NAMES,
    THEME_RGB,
)
from homeassistant.exceptions import HomeAssistantError
from .api import NomaError
from .coordinator import NomaCoordinator
from .protocol import NomaDevice, normalize_mac, packet_identity

_LOGGER = logging.getLogger(__name__)

# Color lives in the RGB picker / Color preset selector. Effects contain
# only shows and multi-color themes; Solid color exits a running show.
SOLID_COLOR_EFFECT = "Solid color"
EFFECT_LIST = [SOLID_COLOR_EFFECT] + [
    THEME_NAMES[tid] for tid in sorted(THEME_NAMES) if tid not in SOLID_THEME_IDS
]


async def async_setup_entry(hass, entry, async_add_entities):
    from .providers import setup_platform

    await setup_platform(
        hass, entry, async_add_entities, "light", _async_setup_christmas
    )


async def _async_setup_christmas(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NOMA lights from a config entry."""
    from .providers import christmas_coordinator

    coordinator: NomaCoordinator = christmas_coordinator(hass, entry)

    # Register hub devices first so products can link to them with
    # via_device_id (the current HA device-registry form).
    from homeassistant.helpers import device_registry as dr

    registry = dr.async_get(hass)
    hub_ids: dict[str, str] = {}
    for device in coordinator.data.values():
        if device.is_hub:
            hub_entry = registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, device.key)},
                name=device.name or "NOMA Hub",
                manufacturer=CHRISTMAS_MANUFACTURER,
                model=CHRISTMAS_HUB_MODEL,
            )
            hub_ids[device.key] = hub_entry.id

    entities = [
        NomaLight(
            coordinator,
            device,
            hub_ids.get(normalize_mac(device.hub_mac)) if device.hub_mac else None,
        )
        for device in coordinator.data.values()
        if not device.is_hub
    ]
    async_add_entities(entities)


class NomaLight(CoordinatorEntity[NomaCoordinator], LightEntity):
    """One NOMA light / product."""

    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = EFFECT_LIST
    _attr_has_entity_name = True
    _attr_name = None  # use the device name

    def __init__(
        self,
        coordinator: NomaCoordinator,
        device: NomaDevice,
        hub_device_id: str | None = None,
    ) -> None:
        super().__init__(coordinator, context=device.key)
        self._key = device.key
        self._attr_unique_id = device.key
        info_kwargs: dict = {
            "identifiers": {(DOMAIN, device.key)},
            "name": device.name or f"NOMA {device.key[-4:]}",
            "manufacturer": CHRISTMAS_MANUFACTURER,
            "model": christmas_model(device.type_code),
        }
        if device.hub_mac and hub_device_id:
            info_kwargs["via_device_id"] = hub_device_id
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
        )

    @property
    def assumed_state(self) -> bool:
        """Assumed until reported: Gen 1 state, or an unverifiable colour.

        Gen 1 mirrors the app's initial on display until power is
        reported. A hub string whose colour readbacks report no colour
        shows the requested colour as assumed until a genuine non-black
        report replaces it.
        """
        device = self._device
        return bool(
            device is not None
            and not device.is_hub
            and (
                device.assumed_fields
                or (not device.hub_mac and device.power is None)
            )
        )

    @property
    def is_on(self) -> bool | None:
        device = self._device
        if self.assumed_state and device.power is None:
            return True
        return device.power if device else None

    @property
    def brightness(self) -> int | None:
        device = self._device
        if device is None or device.brightness is None:
            return None
        return round(device.brightness * 255 / 100)

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        device = self._device
        if device is None:
            return None
        # Programme 46 is the app's custom-colour state: the device
        # reports the actual RGB it is showing.
        if device.theme in (45, 46):
            return device.rgb
        # For a solid-colour programme, show the colour the device
        # reports; fall back to the programme's own colour when the
        # device has not reported one (or reported black).
        if device.theme in SOLID_THEME_IDS:
            if device.rgb and device.rgb != (0, 0, 0):
                return device.rgb
            return THEME_RGB.get(device.theme)
        # LightShows and multi-colour programmes have no single colour.
        return None

    @property
    def effect(self) -> str | None:
        device = self._device
        if device is None or device.theme is None:
            return None
        if device.theme in SOLID_THEME_IDS or device.theme in (45, 46):
            return SOLID_COLOR_EFFECT
        return THEME_NAMES.get(device.theme)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        device = self._device
        if device is None:
            return {}
        session, slot = packet_identity(device.mac)
        attrs: dict[str, Any] = {
            "packet_log_session": session,
            "packet_device_slot": slot,
            "packet_endpoint_slot": packet_identity(device.endpoint_mac)[1],
            "type_code": device.type_code or None,
        }
        if device.speed is not None:
            attrs["speed"] = device.speed
        if device.theme is not None:
            attrs["programme"] = device.theme
        if device.effect is not None:
            attrs["animation_mode"] = EFFECT_MODE_NAMES.get(
                device.effect, device.effect
            )
        if device.motion is not None:
            attrs["motion"] = device.motion
        # Airblown extras appear once a 0xAC status frame has been seen.
        if device.ab_playing is not None:
            attrs["airblown_playing"] = device.ab_playing
        if device.ab_song is not None:
            attrs["airblown_song"] = device.ab_song
        if device.ab_volume is not None:
            attrs["airblown_volume"] = device.ab_volume
        if device.ab_mode is not None:
            attrs["airblown_mode"] = device.ab_mode
        if device.ab_song_count is not None:
            attrs["airblown_song_count"] = device.ab_song_count
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        device = self._device
        if device is None:
            return
        client = self.coordinator.client

        def command(target):
            if ATTR_RGB_COLOR in kwargs:
                client.set_rgb(target, tuple(kwargs[ATTR_RGB_COLOR]))
            elif ATTR_EFFECT in kwargs:
                effect = kwargs[ATTR_EFFECT]
                if effect == SOLID_COLOR_EFFECT:
                    if target.last_color_theme is not None:
                        client.set_theme(target, target.last_color_theme)
                    else:
                        client.set_rgb(target, target.last_rgb or (255, 255, 255))
                elif (theme_id := THEME_ID_BY_NAME.get(effect)) is not None:
                    client.set_theme(target, theme_id)
            if ATTR_BRIGHTNESS in kwargs:
                client.set_brightness(
                    target, round(kwargs[ATTR_BRIGHTNESS] * 100 / 255)
                )
            if kwargs.get(ATTR_BRIGHTNESS, 255) > 0:
                client.set_power(target, True)

        await self._async_control(device, command)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        device = self._device
        if device is None:
            return
        client = self.coordinator.client
        await self._async_control(
            device, lambda target: client.set_power(target, False)
        )
        self.async_write_ha_state()

    async def _async_control(self, device, command):
        try:
            await self.coordinator.client.async_control(device, command)
        except (NomaError, OSError):
            # Expected delivery/verification failures are service errors,
            # not unhandled websocket exceptions. Never print transport text.
            raise HomeAssistantError(
                "NOMA light command could not be confirmed; check the light's "
                "state and debug command traces"
            ) from None
