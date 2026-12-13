"""Read-only initial discovery for the NOMA iQ account family."""

import logging
import ayla_iot_unofficial
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from .api import AylaTransport, NomaAuthError, NomaError
from .const import CLIENT_ID, CLIENT_SECRET
from .coordinator import NomaIQDataUpdateCoordinator


def make_transport(hass, email, password):
    api = ayla_iot_unofficial.new_ayla_api(
        email, password, CLIENT_ID, CLIENT_SECRET, async_get_clientsession(hass)
    )
    return AylaTransport(api)


async def setup_coordinator(hass, entry):
    from ..providers import credentials, IQ

    email, password = credentials(entry.data, IQ)
    transport = make_transport(hass, email, password)
    coordinator = NomaIQDataUpdateCoordinator(hass, entry, transport)
    from ..providers import first_refresh

    from homeassistant.helpers.update_coordinator import UpdateFailed
    from ..connection_mode import local_only

    cached = False
    try:
        cached = await coordinator.async_restore_local()
        await transport.authenticate()
        coordinator.cloud_authenticated = True
        await first_refresh(coordinator, entry)
    except (
        NomaError,
        OSError,
        ValueError,
        ConfigEntryAuthFailed,
        ConfigEntryNotReady,
        UpdateFailed,
    ) as err:
        if cached:
            coordinator.startup_discovery_failed = True
            coordinator.async_set_updated_data(dict(coordinator.data or {}))
            logging.getLogger(__name__).warning(
                "NOMA iQ startup discovery failed; using saved devices"
            )
        else:
            await coordinator.async_shutdown()
            if isinstance(err, NomaAuthError):
                raise ConfigEntryAuthFailed(str(err)) from err
            raise ConfigEntryNotReady("NOMA iQ discovery failed") from err
    except BaseException:
        await coordinator.async_shutdown()
        raise
    finally:
        coordinator.initial_discovery = False
        if local_only(entry):
            transport.cloud_allowed = False
            coordinator.cloud_authenticated = False
            coordinator.cloud_available = False

    if local_only(entry):
        # Discard cloud availability; only active LAN sessions can be available.
        devices = await coordinator._async_update_data()
        coordinator.async_set_updated_data(devices)
    return coordinator
