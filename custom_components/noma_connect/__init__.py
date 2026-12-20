"""The NOMA Advanced Christmas integration.

Cloud integration that controls Gemmy NOMA Advanced Christmas lights
(Gen 1 Wi-Fi strings and Gen 2 Smart 2.0 hub products) exactly the way
the official app does: REST login + AWS IoT MQTT.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import NomaClient, NomaError
from .const import CONF_EMAIL, CONF_PASSWORD, DOMAIN
from .coordinator import NomaCoordinator
from .providers import is_iq, CONF_PROVIDER, AUTO, CHRISTMAS, credentials

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
]

IQ_PLATFORMS = [
    Platform.LIGHT,
    Platform.COVER,
    Platform.CLIMATE,
    Platform.HUMIDIFIER,
    Platform.FAN,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]


def platforms_for(entry):
    if entry.data.get(CONF_PROVIDER) == AUTO:
        return list(dict.fromkeys([*PLATFORMS, *IQ_PLATFORMS]))
    return IQ_PLATFORMS if is_iq(entry) else PLATFORMS


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up NOMA Advanced Christmas from a config entry."""
    if entry.data.get(CONF_PROVIDER) == AUTO:
        from .automatic import AutomaticAccount
        from .iq.setup import setup_coordinator

        async def factory(provider):
            if provider == CHRISTMAS:
                return await setup_christmas(hass, entry)
            return await setup_coordinator(hass, entry)

        runtime = AutomaticAccount(hass, entry, factory)
        try:
            await runtime.start()
            entry.runtime_data = runtime
            hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime
            await hass.config_entries.async_forward_entry_setups(
                entry, platforms_for(entry)
            )
        except Exception:
            hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
            await runtime.async_shutdown()
            raise
        runtime.start_retry()
        return True
    if is_iq(entry):
        from .iq.setup import setup_coordinator

        coordinator = await setup_coordinator(hass, entry)
        entry.runtime_data = coordinator
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
        try:
            await hass.config_entries.async_forward_entry_setups(entry, IQ_PLATFORMS)
        except Exception:
            hass.data[DOMAIN].pop(entry.entry_id, None)
            await coordinator.async_shutdown()
            raise
        return True
    coordinator = await setup_christmas(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await coordinator.async_shutdown()
        await coordinator.client.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, platforms_for(entry)
    )
    if unload_ok:
        coordinator: NomaCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        if is_iq(entry) or entry.data.get(CONF_PROVIDER) == AUTO:
            await coordinator.async_shutdown()
        else:
            await coordinator.client.async_stop()
            await coordinator.async_shutdown()
    return unload_ok


async def setup_christmas(hass, entry):
    session = async_get_clientsession(hass)
    email, password = credentials(entry.data, CHRISTMAS)
    client = NomaClient(session, email, password)
    coordinator = NomaCoordinator(hass, client, entry)

    # First refresh logs in and fetches the device list; it raises
    # ConfigEntryAuthFailed / ConfigEntryNotReady on failure.
    from .providers import first_refresh

    from .connection_mode import local_only
    from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client.local_only = local_only(entry)
    cached = False
    try:
        cached = await coordinator.async_restore_local()
        await first_refresh(coordinator, entry)
    except (
        NomaError,
        OSError,
        ValueError,
        ConfigEntryAuthFailed,
        ConfigEntryNotReady,
        UpdateFailed,
    ):
        if not cached:
            await coordinator.async_shutdown()
            await client.async_stop()
            raise
        coordinator.startup_discovery_failed = True
        coordinator.async_set_updated_data(dict(client.devices))
        _LOGGER.warning("NOMA Christmas startup discovery failed; using saved devices")
    except BaseException:
        await coordinator.async_shutdown()
        await client.async_stop()
        raise
    finally:
        coordinator.initial_discovery = False
        if client.local_only:
            # Commands stay on LAN. Keep the login so the read-only
            # searchlist poll can still sync official-app changes.
            client.rest.cloud_allowed = True

    if client.local_only:
        return coordinator

    # The client owns MQTT retries, including a failed first connection.
    # Entities remain unavailable until MQTT connects; REST is discovery only.
    try:
        await client.async_start_mqtt()
    except Exception:  # noqa: BLE001 - never fail setup over MQTT
        _LOGGER.warning(
            "NOMA MQTT initial connect failed; recovery remains scheduled"
        )

    return coordinator
