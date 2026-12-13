"""Account polling and command orchestration; no writes during discovery."""

from __future__ import annotations
from datetime import timedelta
import logging
import time
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from .api import NomaAuthError, NomaError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class NomaIQDataUpdateCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, transport):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=30),
            config_entry=entry,
        )
        self.entry = entry
        self.transport = transport
        self.local = None
        self.cloud_online = {}
        self.cloud_available = False
        self.cloud_authenticated = True
        self.cache = None
        self.cloud_retry_after = 0
        self.initial_discovery = True
        self.startup_discovery_failed = False
        self.startup_source = "cloud"

    async def async_restore_local(self):
        from ..local_cache import LocalDeviceCache
        from ..providers import IQ
        from .model import DeviceState

        if not (
            self.entry.options.get("iq_local", True)
            or self.entry.options.get("connection_mode") == "local_only"
        ):
            return False
        self.cache = LocalDeviceCache(self.hass, self.entry, IQ)
        payload = await self.cache.load()
        if not payload:
            return False
        try:
            devices = {
                raw["serial"]: DeviceState(**{**raw, "online": False})
                for raw in payload["devices"]
            }
            metadata = payload["metadata"]
        except KeyError, TypeError, ValueError:
            return False
        if not devices or not isinstance(metadata, dict):
            return False
        await self.ensure_local()
        if not self.local:
            return False
        if not any(serial in self.local.keys for serial in devices):
            await self.local.stop()
            self.local = self.transport.local = None
            return False
        await self.local.sync(devices, metadata, allow_key_fetch=False)
        self.transport.metadata = metadata
        self.cloud_authenticated = False
        self.startup_source = "local_cache"
        self.async_set_updated_data(devices)
        return True

    async def ensure_local(self):
        if self.local or not (
            self.entry.options.get("iq_local", True)
            or self.entry.options.get("connection_mode") == "local_only"
        ):
            return
        from .local import IQLocal

        local = IQLocal(self.hass, self.entry, self.transport, self.local_changed)
        try:
            await local.start()
        except OSError, ValueError, HomeAssistantError:
            await local.stop()
            _LOGGER.warning(
                "NOMA iQ local listener unavailable; using cloud fallback and retrying"
            )
            return
        self.local = self.transport.local = local

    async def _async_update_data(self):
        await self.ensure_local()
        from ..connection_mode import local_only

        if local_only(getattr(self, "entry", None)) and not getattr(
            self, "initial_discovery", False
        ):
            from dataclasses import replace

            devices = {
                serial: replace(device, online=False)
                for serial, device in (self.data or {}).items()
            }
            if self.local:
                await self.local.sync(
                    self.data or {}, self.transport.metadata, allow_key_fetch=False
                )
                for serial, device in devices.items():
                    if self.local.connected(serial):
                        self.local.devices[serial].request_properties(
                            name
                            for name in device.properties
                            if self.local.supports(device, name)
                        )
                devices.update(self.local.fallback())
            return devices
        if (
            not getattr(self, "initial_discovery", False)
            and self.local
            and time.monotonic() < self.cloud_retry_after
        ):
            from dataclasses import replace

            devices = {
                serial: replace(device, online=False)
                for serial, device in (self.data or {}).items()
            }
            devices.update(self.local.fallback())
            return devices
        if (
            not getattr(self, "initial_discovery", False)
            and self.cache
            and (self.cache.fresh() or time.monotonic() < self.cloud_retry_after)
            and self.local
            and self.data
            and all(self.local.connected(serial) for serial in self.data)
        ):
            for serial, device in self.data.items():
                self.local.devices[serial].request_properties(
                    name
                    for name in device.properties
                    if self.local.supports(device, name)
                )
            return self.local.fallback()
        try:
            if not self.cloud_authenticated:
                await self.transport.authenticate()
                self.cloud_authenticated = True
            devices = await self.transport.devices()
            if self.cache:
                from dataclasses import asdict

                metadata = {
                    serial: {key: raw.get(key) for key in ("lan_ip", "lan_enabled")}
                    for serial, raw in self.transport.metadata.items()
                }
                await self.cache.save([asdict(d) for d in devices.values()], metadata)
            self.cloud_available = True
            self.cloud_online = {serial: d.online for serial, d in devices.items()}
            if self.local:
                await self.local.sync(devices, self.transport.metadata)
                for serial, device in devices.items():
                    if self.local.connected(serial):
                        device.online = True
                        device.source = "ayla_lan"
            return devices
        except NomaAuthError as err:
            if getattr(self, "initial_discovery", False):
                raise
            if self.local and self.local.fallback():
                self.cloud_available = False
                self.cloud_retry_after = time.monotonic() + 900
                self.entry.async_start_reauth(self.hass)
                return self.local.fallback()
            raise ConfigEntryAuthFailed(str(err)) from err
        except NomaError as err:
            if getattr(self, "initial_discovery", False):
                raise
            self.cloud_available = False
            if self.local and self.local.fallback():
                # Retain disconnected devices as unavailable so discovery remains stable.
                from copy import deepcopy

                devices = deepcopy(self.data or {})
                for device in devices.values():
                    device.online = False
                devices.update(self.local.fallback())
                return devices
            raise UpdateFailed(str(err)) from err

    def local_changed(self):
        if self.data:
            for serial, snapshot in self.data.items():
                connected = self.local.connected(serial)
                snapshot.online = connected or (
                    self.cloud_available and self.cloud_online.get(serial, False)
                )
                snapshot.source = "ayla_lan" if connected else "ayla"
                local_snapshot = self.local.snapshots.get(serial)
                if connected and local_snapshot:
                    snapshot.properties = local_snapshot.properties
            self.async_set_updated_data(dict(self.data))

    async def async_shutdown(self):
        if self.local:
            await self.local.stop()
        await super().async_shutdown()

    def device(self, serial):
        return (self.data or {}).get(serial)

    async def write(self, serial, values):
        device = self.device(serial)
        if device is None or not device.online:
            raise HomeAssistantError("NOMA iQ device is unavailable")
        try:
            await self.transport.write(device, values)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        except NomaAuthError as err:
            raise HomeAssistantError("NOMA iQ needs reauthentication") from err
        except NomaError as err:
            raise HomeAssistantError(str(err)) from err
        await self.async_request_refresh()
