"""Entities always read the current device snapshot, never a stale API object."""

from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN
from ..device_metadata import iq_model


class NomaEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, device, key, name=None, required=()):
        super().__init__(coordinator, context=device.serial)
        self.serial = device.serial
        self.required = required
        self._attr_name = name
        self._attr_unique_id = f"nomaiq_{key}_{device.serial}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.serial)},
            name=device.name,
            manufacturer="NOMA iQ",
            model=iq_model(device.model),
            serial_number=device.serial,
        )

    @property
    def device(self):
        return self.coordinator.device(self.serial)

    @property
    def available(self):
        d = self.device
        return (
            super().available and d is not None and d.online and d.has(*self.required)
        )

    @property
    def extra_state_attributes(self):
        transport = getattr(self.coordinator, "transport", None)
        local = getattr(transport, "local", None)
        return {
            "connection_type": "local"
            if local and local.connected(self.serial)
            else "cloud",
            "last_command_transport": getattr(
                transport, "last_write_transport", {}
            ).get(self.serial),
        }

    def value(self, prop, default=None):
        d = self.device
        return d.value(prop, default) if d else default

    async def write(self, *values):
        await self.coordinator.write(self.serial, list(values))


class NomaProperty(NomaEntity):
    def __init__(self, coordinator, device, spec):
        super().__init__(
            coordinator,
            device,
            spec.key,
            spec.name,
            required=(spec.state or spec.prop,),
        )
        self.spec = spec
        if spec.device_class:
            self._attr_device_class = spec.device_class
        if spec.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self):
        return super().available and (
            not self.spec.writable or self.device.writable(self.spec.prop)
        )
