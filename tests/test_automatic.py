from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from custom_components.noma_connect.automatic import AutomaticAccount
from custom_components.noma_connect.providers import (
    CHRISTMAS,
    IQ,
    setup_platform,
)
from custom_components.noma_connect import config_flow as flows
from custom_components.noma_connect import diagnostics
from custom_components.noma_connect.const import DOMAIN
from custom_components.noma_connect.api import NomaAuthError, NomaApiError


def coordinator():
    return SimpleNamespace(
        data={},
        client=SimpleNamespace(async_stop=AsyncMock()),
        async_shutdown=AsyncMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("working", [{CHRISTMAS}, {IQ}, {CHRISTMAS, IQ}])
async def test_independent_provider_success(working):
    async def factory(provider):
        if provider not in working:
            raise ConfigEntryAuthFailed("not registered")
        return coordinator()

    runtime = AutomaticAccount(None, None, factory)
    await runtime.start()
    assert set(runtime.coordinators) == working
    assert not runtime.pending
    await runtime.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("network", [False, True])
async def test_neither_provider_success(network):
    factory = AsyncMock(
        side_effect=ConfigEntryNotReady("offline")
        if network
        else ConfigEntryAuthFailed("rejected")
    )
    runtime = AutomaticAccount(None, None, factory)
    with pytest.raises(ConfigEntryNotReady if network else ConfigEntryAuthFailed):
        await runtime.start()


@pytest.mark.asyncio
async def test_partial_outage_recovers_and_discovers_once(monkeypatch):
    c, iq = coordinator(), coordinator()
    failures = [True]

    async def factory(provider):
        if provider == CHRISTMAS:
            return c
        if failures:
            failures.pop()
            raise ConfigEntryNotReady("offline")
        return iq

    runtime = AutomaticAccount(None, None, factory)
    await runtime.start()
    assert runtime.pending == {IQ}
    discovered = AsyncMock()
    await runtime.when_ready(IQ, discovered)
    discovered.assert_not_called()
    await runtime._retry()
    discovered.assert_awaited_once()
    assert runtime.coordinators[CHRISTMAS] is c
    assert runtime.coordinators[IQ] is iq
    await runtime._retry()
    discovered.assert_awaited_once()
    await runtime.async_shutdown()
    c.client.async_stop.assert_awaited_once()
    c.async_shutdown.assert_awaited_once()
    iq.async_shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_retry_backoff_and_unload_cancellation(monkeypatch):
    from custom_components.noma_connect import automatic

    timers = []
    cancel = Mock()
    monkeypatch.setattr(
        automatic,
        "async_call_later",
        lambda hass, delay, cb: timers.append(delay) or cancel,
    )

    async def factory(provider):
        if provider == CHRISTMAS:
            return coordinator()
        raise ConfigEntryNotReady("offline")

    runtime = AutomaticAccount(None, None, factory)
    await runtime.start()
    runtime.start_retry()
    await runtime._retry()
    assert timers == [60, 120]
    await runtime.async_shutdown()
    cancel.assert_called_once()
    await runtime._retry()
    assert timers == [60, 120]


@pytest.mark.asyncio
async def test_shutdown_waits_for_both_startup_attempts():
    import asyncio

    c = coordinator()

    async def factory(provider):
        if provider == CHRISTMAS:
            await asyncio.sleep(0)
            return c
        raise RuntimeError("unexpected")

    runtime = AutomaticAccount(None, None, factory)
    with pytest.raises(RuntimeError):
        await runtime.start()
    await runtime.async_shutdown()
    c.client.async_stop.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("working", [{CHRISTMAS}, {IQ}, {CHRISTMAS, IQ}])
async def test_validation_tries_both_without_writes(monkeypatch, working):
    seen = []
    original = flows.NomaConfigFlow._validate_provider

    async def validate(self, email, password):
        if self._provider == "auto":
            return await original(self, email, password)
        seen.append((self._provider, email, password))
        if self._provider not in working:
            raise NomaAuthError("missing")

    monkeypatch.setattr(flows.NomaConfigFlow, "_validate_provider", validate)
    f = flows.NomaConfigFlow()
    f.hass = SimpleNamespace()
    await f._validate_provider("test@example.invalid", "unused")
    assert {p for p, e, pw in seen} == {CHRISTMAS, IQ}
    assert set(f._detected) == working


@pytest.mark.asyncio
async def test_one_entry_routes_both_platforms_without_duplicates(monkeypatch):
    import custom_components.noma_connect.iq.light as iq_light

    runtime = AutomaticAccount(None, None, None)
    runtime.coordinators = {CHRISTMAS: coordinator(), IQ: coordinator()}
    hass = SimpleNamespace(data={DOMAIN: {"entry": runtime}})
    entry = SimpleNamespace(
        entry_id="entry", data={"provider": "auto"}, runtime_data=runtime
    )
    iq = AsyncMock()
    christmas = AsyncMock()
    monkeypatch.setattr(iq_light, "async_setup_entry", iq)
    add = Mock()
    await setup_platform(hass, entry, add, "light", christmas)
    iq.assert_awaited_once_with(hass, entry, add)
    christmas.assert_awaited_once_with(hass, entry, add)


@pytest.mark.asyncio
async def test_automatic_diagnostics_omit_credentials():
    runtime = AutomaticAccount(None, None, None)
    runtime.status = {CHRISTMAS: "connected", IQ: "not_authenticated"}
    runtime.coordinators = {CHRISTMAS: coordinator()}
    hass = SimpleNamespace(data={DOMAIN: {"entry": runtime}})
    entry = SimpleNamespace(
        entry_id="entry", data={"provider": "auto", "password": "must-not-leak"}
    )
    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert "must-not-leak" not in str(result)
    assert result["services"][IQ]["status"] == "not_authenticated"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected",
    [
        (NomaAuthError("missing"), NomaAuthError),
        (NomaApiError("offline"), NomaApiError),
    ],
)
async def test_reauth_does_not_drop_previously_linked_service(
    monkeypatch, failure, expected
):
    original = flows.NomaConfigFlow._validate_provider

    async def validate(self, email, password):
        if self._provider == "auto":
            return await original(self, email, password)
        if self._provider == IQ:
            raise failure

    monkeypatch.setattr(flows.NomaConfigFlow, "_validate_provider", validate)
    f = flows.NomaConfigFlow()
    f.hass = SimpleNamespace()
    f._required_providers = [CHRISTMAS, IQ]
    with pytest.raises(expected):
        await f._validate_provider("test@example.invalid", "unused")


@pytest.mark.asyncio
async def test_existing_service_auth_loss_requests_reauth():
    entry = SimpleNamespace(
        data={"detected_providers": [IQ]}, async_start_reauth=Mock()
    )
    runtime = AutomaticAccount(
        SimpleNamespace(),
        entry,
        AsyncMock(side_effect=ConfigEntryAuthFailed("expired")),
    )
    await runtime._connect(IQ)
    entry.async_start_reauth.assert_called_once()
    assert not runtime.pending


@pytest.mark.asyncio
async def test_full_entry_setup_unload_has_two_sessions_and_one_entry(monkeypatch):
    import custom_components.noma_connect as integration
    from custom_components.noma_connect.iq import setup as iq_setup

    c, iq = coordinator(), coordinator()
    monkeypatch.setattr(integration, "setup_christmas", AsyncMock(return_value=c))
    monkeypatch.setattr(iq_setup, "setup_coordinator", AsyncMock(return_value=iq))
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_forward_entry_setups=AsyncMock(),
            async_unload_platforms=AsyncMock(return_value=True),
            async_update_entry=Mock(),
        ),
    )
    entry = SimpleNamespace(
        entry_id="one", data={"provider": "auto", "detected_providers": [CHRISTMAS, IQ]}
    )
    assert await integration.async_setup_entry(hass, entry)
    assert len(hass.data[DOMAIN]) == 1
    assert set(entry.runtime_data.coordinators) == {CHRISTMAS, IQ}
    forwarded = hass.config_entries.async_forward_entry_setups.call_args.args[1]
    assert len(forwarded) == len(set(forwarded))
    assert await integration.async_unload_entry(hass, entry)
    assert not hass.data[DOMAIN]
    c.client.async_stop.assert_awaited_once()
    iq.async_shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_late_recovery_respects_ha_loaded_entry_gate():
    from homeassistant.config_entries import ConfigEntryState
    from custom_components.noma_connect.providers import first_refresh

    c = SimpleNamespace(
        async_config_entry_first_refresh=AsyncMock(
            side_effect=AssertionError("setup-only API")
        ),
        _async_update_data=AsyncMock(return_value={"device": "state"}),
        async_set_updated_data=Mock(),
    )
    await first_refresh(c, SimpleNamespace(state=ConfigEntryState.LOADED))
    c.async_config_entry_first_refresh.assert_not_called()
    c.async_set_updated_data.assert_called_once_with({"device": "state"})


@pytest.mark.asyncio
async def test_late_refresh_transport_failure_stays_retryable():
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers.update_coordinator import UpdateFailed
    from custom_components.noma_connect.providers import first_refresh

    c = SimpleNamespace(
        _async_update_data=AsyncMock(side_effect=UpdateFailed("offline")),
        async_set_updated_data=Mock(),
    )
    with pytest.raises(ConfigEntryNotReady):
        await first_refresh(c, SimpleNamespace(state=ConfigEntryState.LOADED))
    c.async_set_updated_data.assert_not_called()


@pytest.mark.asyncio
async def test_local_only_never_retries_pending_service_after_discovery(monkeypatch):
    timer = Mock()
    monkeypatch.setattr("custom_components.noma_connect.automatic.async_call_later", timer)
    factory = AsyncMock()
    runtime = AutomaticAccount(
        None, SimpleNamespace(options={"connection_mode": "local_only"}), factory
    )
    runtime.pending = {IQ}
    runtime.start_retry()
    timer.assert_not_called()
    assert runtime.cancel_retry is None
    await runtime._retry()
    factory.assert_not_called()
    assert runtime.pending == {IQ}
