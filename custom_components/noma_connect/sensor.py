"""NOMA Connect sensor platform."""

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass
from homeassistant.core import callback
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .device_metadata import (
    CHRISTMAS_MANUFACTURER, CHRISTMAS_HUB_MODEL, christmas_model,
)
from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    from .providers import setup_platform

    await setup_platform(
        hass, entry, async_add_entities, "sensor", _async_setup_christmas
    )


async def _async_setup_christmas(hass, entry, async_add_entities):
    from .providers import christmas_coordinator

    coordinator = christmas_coordinator(hass, entry)
    seen = set()

    @callback
    def discover():
        entities = []
        for device in (coordinator.data or {}).values():
            if device.is_hub and device.key not in seen:
                seen.add(device.key)
                entities.append(NomaHubConnection(coordinator, device))
        if entities:
            async_add_entities(entities)

    discover()
    entry.async_on_unload(coordinator.async_add_listener(discover))


class NomaHubConnection(CoordinatorEntity, SensorEntity):
    """Active link type explicitly reported by the hub, independent of cloud."""

    _attr_has_entity_name = True
    _attr_name = "Method"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["Wi-Fi", "Ethernet"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device):
        super().__init__(coordinator, context=device.key)
        self._key = device.key
        self._attr_unique_id = f"{device.key}_connection"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.key)},
            name=device.name or "NOMA Hub",
            manufacturer=CHRISTMAS_MANUFACTURER,
            model=CHRISTMAS_HUB_MODEL,
        )

    @property
    def available(self):
        local = getattr(self.coordinator.client, "local", None)
        return bool(
            self._key in (self.coordinator.data or {})
            and local
            and local.connected(self._key)
            and local.network_mode.get(self._key) in ("wifi", "ethernet")
        )

    @property
    def icon(self):
        return {
            "Ethernet": "mdi:ethernet",
            "Wi-Fi": "mdi:wifi",
        }.get(self.native_value, "mdi:network-off-outline")

    @property
    def native_value(self):
        if not self.available:
            return None
        return {"wifi": "Wi-Fi", "ethernet": "Ethernet"}[
            self.coordinator.client.local.network_mode[self._key]
        ]
