"""DataUpdateCoordinator for NOMA Advanced Christmas.

Owns the single NomaClient for the account. State is seeded from the
cloud's /device/searchlist snapshot, kept fresh by MQTT push updates, and
reconciled on a slow poll (devices are poll-triggered responders, so each
poll also re-asks every device for a fresh status frame).
"""

from __future__ import annotations

import errno
import logging
import asyncio
import time
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import NomaApiError, NomaAuthError, NomaClient
from .const import DEFAULT_POLL_INTERVAL, DOMAIN
from .protocol import NomaDevice

_LOGGER = logging.getLogger(__name__)


def _safe_listener_failure(error, stage):
    """Explain startup failures without logging exception text or addresses."""
    if isinstance(error, OSError):
        reasons = {
            errno.EADDRINUSE: "TCP port 8080 is already in use",
            errno.EADDRNOTAVAIL: "callback address is not assigned to this host",
            errno.EACCES: "permission denied while opening the local listener",
            errno.ENETUNREACH: "no route to the selected callback network",
        }
        code = errno.errorcode.get(error.errno, "UNKNOWN")
        return f"{reasons.get(error.errno, 'operating system network error')} (errno={code})"
    if isinstance(error, ValueError):
        return ("invalid or unsupported LAN callback address" if stage == "callback"
                else "incompatible shared listener configuration")
    return ("Home Assistant could not resolve the callback address" if stage == "callback"
            else "Home Assistant could not initialize the local listener")


class NomaCoordinator(DataUpdateCoordinator[dict[str, NomaDevice]]):
    """Coordinator for one NOMA account."""

    def __init__(
        self, hass: HomeAssistant, client: NomaClient, entry: ConfigEntry
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_POLL_INTERVAL),
            config_entry=entry,
        )
        self.entry = entry
        self.local_task = None
        self.cache = None
        self.assumed_cache = None
        self._assumed_states = {}
        self._assumed_loaded = False
        self._assumed_applied = set()
        self.cloud_retry_after = 0
        self.initial_discovery = True
        self.startup_discovery_failed = False
        self.startup_source = "cloud"
        self.client = client
        self.client.set_state_callback(self._handle_push_update)
        if hasattr(client, "set_assumed_state_callback"):
            client.set_assumed_state_callback(self._async_save_assumed_state)

    def _handle_push_update(self) -> None:
        """Called by the client (on the event loop) when MQTT push or a
        connection change alters device state."""
        self.async_set_updated_data(dict(self.client.devices))

    async def _async_load_assumed_state(self):
        """Share completion of the initial disk read with concurrent callers."""
        if not hasattr(self, "_assumed_load_lock"):
            self._assumed_load_lock = asyncio.Lock()
        async with self._assumed_load_lock:
            await self._async_load_assumed_state_locked()

    async def _async_load_assumed_state_locked(self):
        """Load persisted assumed state once per coordinator."""
        if getattr(self, "_assumed_loaded", False) or getattr(self, "entry", None) is None:
            return
        from .local_cache import AssumedStateCache
        from .providers import CHRISTMAS

        try:
            self.assumed_cache = AssumedStateCache(
                self.hass, self.entry, CHRISTMAS
            )
            self._assumed_states = await self.assumed_cache.load()
        except Exception as err:  # persistence must never block setup
            _LOGGER.debug(
                "NOMA assumed state unavailable (%s)", type(err).__name__
            )
            self.assumed_cache = None
            self._assumed_states = {}
        self._assumed_loaded = True

    def _apply_assumed_state(self):
        """Restore saved assumed state onto strings, once each.

        Covers Gen 1 strings (colour/effect and commanded power) and hub
        strings (colour/effect the hub never reports; hub power is
        genuinely reported and is never restored). Applied once per
        device so a genuine report received later in the session is
        never overwritten by the older persisted assumption.

        Gen 1 restores all cached fields as assumed, even when a prior
        account snapshot cleared their command marking. Hub fields keep
        their saved assumed marking. Both are stamped at restore time, which makes them win over a stale discovery-cache
        or searchlist snapshot for the bounded protection window in
        merge_searchlist; a genuine report clears it, and after the
        window a newer snapshot value syncs in. A restart therefore
        restores the last commanded state without re-arming a permanent
        override. An older saved record with no assumed_fields marking
        at all has every restored field marked assumed, for the same
        reason.
        """
        if not getattr(self, "_assumed_states", None):
            return
        if not hasattr(self, "_assumed_applied"):
            self._assumed_applied = set()
        from .local_cache import (
            ASSUMED_STATE_FIELDS,
            ASSUMED_MARKABLE_FIELDS,
            assumed_device_key,
        )

        for device in list(self.client.devices.values()):
            if device.is_hub or device.key in self._assumed_applied:
                continue
            self._assumed_applied.add(device.key)
            state = self._assumed_states.get(
                assumed_device_key(device.mac)
            )
            if not state:
                continue
            for name in ASSUMED_STATE_FIELDS:
                if name in state and not (device.hub_mac and name == "power"):
                    setattr(device, name, state[name])
            marked = state.get("assumed_fields")
            if not device.hub_mac:
                # Gen 1 account snapshots clear command assumptions when
                # they catch up. On restart these are still cached values,
                # so protect every restored field against stale discovery.
                marked = ASSUMED_MARKABLE_FIELDS
            if marked is None:  # pre-marking record: assume all restored
                marked = ASSUMED_MARKABLE_FIELDS
            restored = [
                name
                for name in marked
                if name in ASSUMED_MARKABLE_FIELDS
                and name in state
                and not (device.hub_mac and name == "power")
            ]
            device.mark_assumed(restored)
            if "brightness" in state:
                device.mark_reported(["brightness"])

    async def _async_save_assumed_state(self, device):
        """Persist one string's assumed state.

        Gen 1 strings save colour/effect and commanded power; hub
        strings save colour/effect only, since hub power is genuinely
        reported and must never be overridden by a persisted value.
        """
        if device.is_hub or getattr(self, "entry", None) is None:
            return
        await self._async_load_assumed_state()
        if getattr(self, "assumed_cache", None) is None:
            return
        if not hasattr(self, "_assumed_states"):
            self._assumed_states = {}
        if not hasattr(self, "_assumed_applied"):
            self._assumed_applied = set()
        from .local_cache import (
            ASSUMED_MARKABLE_FIELDS,
            ASSUMED_STATE_FIELDS,
            assumed_device_key,
        )

        state = {}
        for name in ASSUMED_STATE_FIELDS:
            if device.hub_mac and name == "power":
                continue
            if (
                device.hub_mac
                and name in ASSUMED_MARKABLE_FIELDS
                and name not in device.assumed_fields
                and not (name == "theme" and "rgb" in device.assumed_fields)
            ):
                # Hub colour/effect is persisted only while assumed; a
                # genuinely reported value needs no record and must not
                # resurrect as assumed after a restart.
                continue
            value = getattr(device, name, None)
            if value is not None:
                state[name] = list(value) if isinstance(value, tuple) else value
        state["assumed_fields"] = [
            name
            for name in device.assumed_fields
            if name in ASSUMED_MARKABLE_FIELDS
            and not (device.hub_mac and name == "power")
        ]
        key = assumed_device_key(device.mac)
        if len(state) > 1:
            # Merge over any existing record: a device list that has
            # not relearned a field yet (value None above) must never
            # erase the saved value for it, and an empty state must
            # never replace a good record.
            previous = self._assumed_states.get(key, {})
            merged = {**previous, **state}
            # A field not learned this session retains both its value and
            # its assumption. Otherwise a partial startup save silently
            # removes the protection against stale discovery snapshots.
            merged["assumed_fields"] = sorted(
                set(state["assumed_fields"]) | {
                    name for name in previous.get("assumed_fields", [])
                    if getattr(device, name, None) is None
                }
            )
            if device.hub_mac:
                merged.pop("power", None)
                # A hub field now carrying a genuine (unassumed) value
                # replaces any older assumed record for it; a field the
                # device has not relearned yet (None) keeps its record.
                for name in ASSUMED_MARKABLE_FIELDS:
                    if (
                        name not in device.assumed_fields
                        and not (name == "theme" and "rgb" in device.assumed_fields)
                        and getattr(device, name, None) is not None
                    ):
                        merged.pop(name, None)
            self._assumed_states[key] = merged
        self._assumed_applied.add(device.key)
        try:
            await self.assumed_cache.save(self._assumed_states)
        except Exception as err:  # a dispatched command must not fail on storage
            _LOGGER.debug(
                "NOMA assumed state save failed (%s)", type(err).__name__
            )

    async def ensure_local(self):
        # State polling is needed even when the listener is disabled or busy.
        if self.local_task is None or self.local_task.done():
            self.local_task = asyncio.create_task(self.poll_local())
            from .logging_utils import background_done
            self.local_task.add_done_callback(lambda task: background_done(task, _LOGGER, "status_poll"))
        if (
            not (
                self.entry.options.get("christmas_local", True)
                or self.entry.options.get("connection_mode") == "local_only"
            )
            or self.client.local
        ):
            return
        from .local import ChristmasLocal
        from .local_network import async_callback_host

        stage = "callback"
        try:
            host = await async_callback_host(self.hass, self.entry.options)
            stage = "listener"
            self.client.local = await ChristmasLocal.acquire(
                self.hass, host, self.client
            )
        except (OSError, ValueError, HomeAssistantError) as error:
            from .connection_mode import local_only

            recovery = ("cloud control disabled in Local only; retrying local listener"
                        if local_only(self.entry) else "using cloud fallback and retrying")
            _LOGGER.warning(
                "NOMA Christmas local listener unavailable (%s, stage=%s): %s; %s",
                type(error).__name__, stage, _safe_listener_failure(error, stage), recovery,
            )

    async def async_restore_local(self):
        from .local_cache import LocalDeviceCache
        from .providers import CHRISTMAS

        # Assumed colour/effect persists whether or not local control is
        # enabled; load it before any device list exists to apply it to.
        await self._async_load_assumed_state()
        if not (
            self.entry.options.get("christmas_local", True)
            or self.entry.options.get("connection_mode") == "local_only"
        ):
            return False
        self.cache = LocalDeviceCache(self.hass, self.entry, CHRISTMAS)
        payload = await self.cache.load()
        if not payload:
            return False
        try:
            devices = {}
            for raw in payload["devices"]:
                device = NomaDevice(**{**raw, "online": False})
                for name in ("rgb", "last_rgb"):
                    if isinstance(getattr(device, name), list):
                        setattr(device, name, tuple(getattr(device, name)))
                # Monotonic stamps from a previous boot can sit in the
                # future; clamp them so protection stays bounded.
                stamp = time.monotonic()
                for attr in ("assumed_at", "reported_at"):
                    stamps = getattr(device, attr)
                    if not isinstance(stamps, dict):
                        setattr(device, attr, {})
                        continue
                    for field_name, marked_at in list(stamps.items()):
                        if not isinstance(marked_at, (int, float)) or marked_at > stamp:
                            stamps[field_name] = stamp
                devices[device.key] = device
        except TypeError, ValueError, AttributeError:
            return False
        if not devices:
            return False
        self.client.devices = devices
        self._apply_assumed_state()
        await self.ensure_local()
        if not self.client.local:
            return False
        self.startup_source = "local_cache"
        self.async_set_updated_data(dict(devices))
        return True

    async def _async_update_data(self) -> dict[str, NomaDevice]:
        from .connection_mode import local_only

        if local_only(getattr(self, "entry", None)) and not getattr(
            self, "initial_discovery", False
        ):
            return dict(self.client.devices)
        if (
            not getattr(self, "initial_discovery", False)
            and self.client.local
            and time.monotonic() < self.cloud_retry_after
        ):
            return dict(self.client.devices)
        # Keep the 300 s searchlist poll even when every LAN session is
        # healthy. Hub children still get live A6 reads, but Gen 1
        # brightness/colour/preset/animation/speed and unverifiable hub
        # colour come from the account snapshot in Auto. Local only
        # returns above: its cloud access ends after startup discovery.
        # The cloud auth cooldown still skips the refresh.
        try:
            devices = await self.client.async_refresh_devices()
            await self._async_load_assumed_state()
            self._apply_assumed_state()
            # Account refreshes can be the only source of Gen 1 app changes.
            # Persist the accepted values, not just HA-issued commands.
            for device in devices.values():
                if not device.is_hub and not device.hub_mac:
                    await self._async_save_assumed_state(device)
            await self.ensure_local()
            if self.cache:
                from dataclasses import asdict

                await self.cache.save([asdict(d) for d in devices.values()])
            if (
                not getattr(self, "initial_discovery", False)
                and self.startup_source == "local_cache"
                and self.client._mqtt is None
                and not local_only(getattr(self, "entry", None))
            ):
                await self.client.async_start_mqtt()
        except NomaAuthError as err:
            if getattr(self, "initial_discovery", False):
                raise ConfigEntryAuthFailed(
                    "NOMA discovery authentication failed"
                ) from err
            if self.client.local and any(
                self.client.local.connected(mac) for mac in self.client._endpoint_macs()
            ):
                self.cloud_retry_after = time.monotonic() + 900
                self.entry.async_start_reauth(self.hass)
                return dict(self.client.devices)
            raise ConfigEntryAuthFailed(str(err)) from err
        except (OSError, ValueError) as err:
            raise UpdateFailed(
                "NOMA LAN listener could not start; check its address and port"
            ) from err
        except NomaApiError as err:
            if getattr(self, "initial_discovery", False):
                raise UpdateFailed("NOMA discovery is unavailable") from err
            if self.client.local and any(
                self.client.local.connected(d.endpoint_mac)
                for d in self.client.devices.values()
            ):
                return dict(self.client.devices)
            raise UpdateFailed(str(err)) from err
        # Re-ask every device for a live status frame (power is not in
        # the searchlist snapshot). No-op until MQTT is connected.
        self.client.request_all_status()
        return dict(devices)

    async def poll_local(self):
        async def presence(device):
            try:
                await self.client.local.async_send(device.mac, b"ble?")
            except OSError:
                _LOGGER.debug("NOMA local presence query failed; retrying on next poll")

        while True:
            self.client.request_all_status()
            if self.client.local:
                await asyncio.gather(*(presence(device)
                    for device in list(self.client.devices.values())
                    if device.is_hub and self.client.local.connected(device.mac)))
            self.async_update_listeners()
            await asyncio.sleep(30)

    async def async_shutdown(self):
        # Backstop: capture any assumed state whose save was scheduled
        # but had not run yet, or that only ever arrived via a snapshot
        # (never dispatched, so no dispatch-time save fired). Covers
        # Gen 1 and hub strings; the save itself skips hubs.
        await self._async_load_assumed_state()
        if getattr(self, "assumed_cache", None) is not None:
            for device in list(self.client.devices.values()):
                await self._async_save_assumed_state(device)
        if getattr(self, "local_task", None):
            self.local_task.cancel()
            await asyncio.gather(self.local_task, return_exceptions=True)
            self.local_task = None
        if getattr(self.client, "local", None):
            await self.client.local.release(self.hass, self.client)
            self.client.local = None
        presence = getattr(self, "hub_presence", None)
        if presence is not None:
            await presence.async_shutdown()
        await super().async_shutdown()


ONLINE_STATUS_INTERVAL = 30


class NomaHubPresenceCoordinator(DataUpdateCoordinator):
    """The app's lightweight online list, separate from full discovery/status requests."""

    def __init__(self, hass, entry, rest):
        super().__init__(
            hass,
            _LOGGER,
            name="NOMA hub online status",
            update_interval=timedelta(seconds=ONLINE_STATUS_INTERVAL),
            config_entry=entry,
        )
        self.rest = rest

    async def _async_update_data(self):
        from .protocol import normalize_mac

        try:
            macs = await self.rest.async_get_linelist()
        except NomaAuthError as err:
            raise ConfigEntryAuthFailed(
                "NOMA online-status authentication failed"
            ) from err
        except NomaApiError as err:
            raise UpdateFailed("NOMA online status is unavailable") from err
        return {normalize_mac(mac) for mac in macs}
