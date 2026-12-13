"""Independent sessions sharing one user-entered credential pair."""

import asyncio
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.event import async_call_later
from .providers import CHRISTMAS, IQ


class AutomaticAccount:
    def __init__(self, hass, entry, factory):
        self.hass = hass
        self.entry = entry
        self.factory = factory
        self.coordinators = {}
        self.status = {}
        self.listeners = {CHRISTMAS: [], IQ: []}
        self.pending = set()
        self.cancel_retry = None
        self.closed = False
        self.retry_delay = 60
        self.lock = asyncio.Lock()

    async def _connect(self, provider):
        try:
            coordinator = await self.factory(provider)
        except ConfigEntryAuthFailed:
            self.status[provider] = "not_authenticated"
            if (
                self.hass is not None
                and self.entry is not None
                and provider in self.entry.data.get("detected_providers", [])
            ):
                self.entry.async_start_reauth(self.hass)
        except ConfigEntryNotReady, OSError, TimeoutError:
            self.status[provider] = "temporarily_unavailable"
            self.pending.add(provider)
        else:
            self.coordinators[provider] = coordinator
            self.status[provider] = "connected"
            if self.hass is not None and self.entry is not None:
                known = list(self.entry.data.get("detected_providers", []))
                if provider not in known:
                    self.hass.config_entries.async_update_entry(
                        self.entry,
                        data={
                            **self.entry.data,
                            "detected_providers": [*known, provider],
                        },
                    )
            self.pending.discard(provider)
            callbacks, self.listeners[provider] = self.listeners[provider], []
            for callback in callbacks:
                await callback()

    async def start(self):
        outcomes = await asyncio.gather(
            self._connect(CHRISTMAS), self._connect(IQ), return_exceptions=True
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        if not self.coordinators:
            if self.pending:
                raise ConfigEntryNotReady(
                    "Neither NOMA service could be connected; retrying"
                )
            raise ConfigEntryAuthFailed(
                "Credentials were not accepted by either NOMA service"
            )

    def start_retry(self):
        from .connection_mode import local_only

        if local_only(self.entry):
            return
        if self.pending and not self.closed and self.cancel_retry is None:
            self.cancel_retry = async_call_later(
                self.hass, self.retry_delay, self._retry
            )

    async def _retry(self, _now=None):
        from .connection_mode import local_only

        self.cancel_retry = None
        if local_only(self.entry):
            return
        async with self.lock:
            if self.closed:
                return
            pending = tuple(self.pending)
            self.pending.clear()
            for provider in pending:
                await self._connect(provider)
            self.retry_delay = min(self.retry_delay * 2, 900)
            self.start_retry()

    async def when_ready(self, provider, callback):
        if provider in self.coordinators:
            await callback()
        else:
            self.listeners[provider].append(callback)

    async def async_shutdown(self):
        self.closed = True
        if self.cancel_retry:
            self.cancel_retry()
            self.cancel_retry = None
        async with self.lock:
            for provider, coordinator in self.coordinators.items():
                if provider == CHRISTMAS:
                    await coordinator.client.async_stop()
                await coordinator.async_shutdown()
            self.listeners = {CHRISTMAS: [], IQ: []}
