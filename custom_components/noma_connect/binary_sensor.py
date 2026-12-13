"""Hub connectivity for Christmas, plus capability-driven iQ binary sensors."""

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorDeviceClass,
)
from homeassistant.core import callback
from homeassistant.helpers.entity import EntityCategory, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN, DEFAULT_POLL_INTERVAL
from .local import KEEPALIVE_INTERVAL, MAX_MISSED_KEEPALIVES
from .connection_mode import local_only
from .coordinator import NomaHubPresenceCoordinator, ONLINE_STATUS_INTERVAL


async def async_setup_entry(hass, entry, async_add_entities):
    from .providers import setup_platform

    await setup_platform(
        hass, entry, async_add_entities, "binary_sensor", _async_setup_christmas
    )


async def _async_setup_christmas(hass, entry, async_add_entities):
    from .providers import christmas_coordinator

    coordinator = christmas_coordinator(hass, entry)
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    cloud_ids = {
        f"{device.key}_online"
        for device in (coordinator.data or {}).values()
        if device.is_hub
    }
    for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registered.domain == "binary_sensor" and registered.unique_id in cloud_ids:
            if local_only(entry) and registered.disabled_by is None:
                registry.async_update_entity(
                    registered.entity_id,
                    disabled_by=er.RegistryEntryDisabler.INTEGRATION,
                )
            elif (
                not local_only(entry)
                and registered.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            ):
                registry.async_update_entity(registered.entity_id, disabled_by=None)

    presence = NomaHubPresenceCoordinator(hass, entry, coordinator.client.rest)
    coordinator.hub_presence = presence
    # A temporary presence failure leaves this sensor unavailable, not the whole integration.
    seen = set()

    @callback
    def discover():
        entities = []
        for device in (coordinator.data or {}).values():
            if device.is_hub and device.key not in seen:
                seen.add(device.key)
                entities.append(NomaHubOnline(coordinator, device, presence))
                entities.append(NomaHubLocalOnline(coordinator, device))
                entities.append(NomaHubWifiConnected(coordinator, device))
                entities.append(NomaHubEthernetConnected(coordinator, device))
            elif device.hub_mac and device.key not in seen:
                seen.add(device.key)
                entities.append(NomaChildHubConnection(coordinator, device))
        if entities:
            async_add_entities(entities)

    discover()
    entry.async_on_unload(coordinator.async_add_listener(discover))
    # Local entities are ready before any cloud request. The independent presence
    # coordinator authenticates in the background and keeps its own 30 s timer.
    if not local_only(entry):
        task = entry.async_create_background_task(
            hass, presence.async_refresh(), "NOMA cloud hub presence"
        )
        entry.async_on_unload(task.cancel)


@callback
def sync_hub_network_visibility(hass, coordinator):
    """Show the reported active link, preserving intentional user hiding."""
    from homeassistant.helpers import entity_registry as er

    local = getattr(coordinator.client, "local", None)
    if local is None:
        return
    registry = er.async_get(hass)
    for device in (coordinator.data or {}).values():
        if not device.is_hub:
            continue
        mode = local.network_mode.get(device.key)
        if mode not in ("ethernet", "wifi"):
            # Retain the last visible link during a lost/unknown connection.
            continue
        for network in ("ethernet", "wifi"):
            entity_id = registry.async_get_entity_id(
                "binary_sensor", DOMAIN, f"{device.key}_{network}_connection"
            )
            registered = registry.async_get(entity_id) if entity_id else None
            if registered is None or registered.hidden_by is er.RegistryEntryHider.USER:
                continue
            expected = er.RegistryEntryHider.INTEGRATION if network != mode else None
            if registered.hidden_by != expected:
                registry.async_update_entity(entity_id, hidden_by=expected)


class NomaHubOnline(CoordinatorEntity, BinarySensorEntity):
    """Vendor-reported hub reachability, never inferred from a broker connection."""

    _attr_has_entity_name = True
    _attr_name = "Online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device, presence):
        super().__init__(presence, context=device.key)
        self._attr_entity_registry_enabled_default = not local_only(coordinator.entry)
        self._device_coordinator = coordinator
        self._key = device.key
        self._attr_unique_id = f"{device.key}_online"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.key)},
            name=device.name or "NOMA Hub",
            manufacturer="Gemmy",
            model="NOMA Advanced Smart 2.0 Hub",
        )

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        # Mark transport loss immediately instead of waiting for the next online-list poll.
        self.async_on_remove(
            self._device_coordinator.async_add_listener(self._handle_coordinator_update)
        )

    @property
    def available(self):
        return bool(
            not local_only(self._device_coordinator.entry)
            and super().available
            and self._key in (self._device_coordinator.data or {})
            and self.coordinator.data is not None
        )

    @property
    def is_on(self):
        if self.coordinator.data is None or self._key not in (
            self._device_coordinator.data or {}
        ):
            return None
        return self._key in self.coordinator.data

    @property
    def extra_state_attributes(self):
        return {
            "status_source": "NOMA cloud online list",
            "cloud_connected": bool(
                self.coordinator.last_update_success
                and self.coordinator.data is not None
            ),
            "mqtt_connected": self._device_coordinator.client.mqtt_connected,
            "online_status_interval_seconds": ONLINE_STATUS_INTERVAL,
            "device_refresh_interval_seconds": DEFAULT_POLL_INTERVAL,
        }


class NomaHubLocalOnline(CoordinatorEntity, BinarySensorEntity):
    """Hub LAN session status, independent of cloud polling and credentials."""

    _attr_has_entity_name = True
    _attr_name = "Local Online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device):
        super().__init__(coordinator, context=device.key)
        self._key = device.key
        self._attr_unique_id = f"{device.key}_local_online"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.key)},
            name=device.name or "NOMA Hub",
            manufacturer="Gemmy",
            model="NOMA Advanced Smart 2.0 Hub",
        )

    @property
    def available(self):
        local = getattr(self.coordinator.client, "local", None)
        return bool(
            self._key in (self.coordinator.data or {})
            and local is not None
            and local.server is not None
            and local.server.is_serving()
        )

    @property
    def is_on(self):
        if not self.available:
            return None
        return self.coordinator.client.local.connected(self._key)

    @property
    def extra_state_attributes(self):
        return {
            "status_source": "NOMA local TCP connection",
            "connection_timeout_seconds": KEEPALIVE_INTERVAL
            * (MAX_MISSED_KEEPALIVES + 1),
            "keepalive_interval_seconds": KEEPALIVE_INTERVAL,
            "status_refresh_interval_seconds": 30,
        }


class NomaHubWifiConnected(NomaHubLocalOnline):
    """Live hub session plus its reported network mode; never an RSSI estimate."""

    _attr_name = "Wi-Fi connection"
    _network_type = "wifi"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_unique_id = f"{device.key}_{self._network_type}_connection"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        sync_hub_network_visibility(self.hass, self.coordinator)

    @callback
    def _handle_coordinator_update(self):
        super()._handle_coordinator_update()
        sync_hub_network_visibility(self.hass, self.coordinator)

    @property
    def available(self):
        local = getattr(self.coordinator.client, "local", None)
        return bool(
            super().available
            and local.connected(self._key)
            and local.network_mode.get(self._key) in ("ethernet", "wifi")
        )

    @property
    def is_on(self):
        if not self.available:
            return None
        return (
            self.coordinator.client.local.network_mode[self._key] == self._network_type
        )

    @property
    def extra_state_attributes(self):
        local = getattr(self.coordinator.client, "local", None)
        return {
            "status_source": "NOMA hub identity network-mode flag and live TCP session",
            "network_type": local.network_mode.get(self._key) if local else None,
        }


class NomaHubEthernetConnected(NomaHubWifiConnected):
    """Live hub connection using its reported Ethernet network mode."""

    _attr_name = "Ethernet connection"
    _network_type = "ethernet"


class NomaChildHubConnection(CoordinatorEntity, BinarySensorEntity):
    """A child's connection reported by its own hub, independently of power."""

    _attr_has_entity_name = True
    _attr_name = "Hub connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device):
        super().__init__(coordinator, context=device.key)
        from .protocol import normalize_mac

        self._key = device.key
        self._hub = normalize_mac(device.hub_mac)
        self._attr_unique_id = f"{device.key}_hub_connection"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.key)},
            name=device.name or "NOMA light",
            manufacturer="Gemmy",
            via_device=(DOMAIN, self._hub),
        )

    def _reported_status(self):
        import time

        local = self.coordinator.client.local
        if (
            self._key not in (self.coordinator.data or {})
            or not local
            or not local.connected(self._hub)
        ):
            return None
        report = local.child_presence.get(self._hub)
        if report is None or time.monotonic() - report[0] > 90:
            return None
        return report[1].get(self._key, False)

    @property
    def available(self):
        return self._reported_status() is not None

    @property
    def is_on(self):
        return self._reported_status()

    @property
    def extra_state_attributes(self):
        return {
            "status_source": "NOMA hub child online list",
            "report_timeout_seconds": 90,
        }
