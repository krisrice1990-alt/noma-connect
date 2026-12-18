from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import json
from pathlib import Path
import pytest
from custom_components.noma_connect.config_flow import (
    NomaConfigFlow,
    NomaOptionsFlow,
)
from custom_components.noma_connect.providers import CHRISTMAS, IQ
from custom_components.noma_connect.api import NomaAuthError


def setup():
    entry = SimpleNamespace(
        entry_id="existing",
        domain="noma_connect",
        options={"keep": "setting"},
        data={"email": "c@example.invalid", "password": "old-secret"},
    )
    manager = SimpleNamespace(
        async_get_known_entry=Mock(return_value=entry),
        async_entries=Mock(return_value=[entry]),
        async_update_entry=Mock(),
        async_schedule_reload=Mock(),
    )
    f = NomaOptionsFlow()
    f.hass = SimpleNamespace(config_entries=manager)
    f.handler = entry.entry_id
    f.async_show_menu = Mock(side_effect=lambda **kwargs: kwargs)
    f.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    f.async_create_entry = Mock(side_effect=lambda **kwargs: kwargs)
    f._validate_provider = AsyncMock()
    f._validate_one = AsyncMock()
    return f, entry, manager


@pytest.mark.asyncio
async def test_configure_registered_as_native_options_flow():
    assert isinstance(NomaConfigFlow.async_get_options_flow(None), NomaOptionsFlow)
    f, entry, manager = setup()
    result = await f.async_step_init()
    assert result["step_id"] == "init"
    assert result["menu_options"] == ["christmas", "iq", "both", "local", "advanced"]
    assert f._target_entry is entry
    manager.async_update_entry.assert_not_called()
    manager.async_schedule_reload.assert_not_called()


@pytest.mark.asyncio
async def test_configure_saves_same_entry_and_keeps_options():
    f, entry, manager = setup()
    await f.async_step_init()
    await f.async_step_christmas()
    result = await f.async_step_credentials(
        {"email": "c@example.invalid", "password": "new-secret"}
    )
    assert manager.async_update_entry.call_args.args[0] is entry
    assert (
        manager.async_update_entry.call_args.kwargs["data"]["password"] == "new-secret"
    )
    manager.async_schedule_reload.assert_called_once_with("existing")
    assert result == {"title": "", "data": {"keep": "setting"}}
    assert "secret" not in str(result)


@pytest.mark.asyncio
async def test_invalid_login_and_cancel_do_not_change_saved_data():
    f, entry, manager = setup()
    await f.async_step_init()
    f._validate_provider.side_effect = NomaAuthError("rejected")
    result = await f.async_step_christmas(
        {"email": "c@example.invalid", "password": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    manager.async_update_entry.assert_not_called()
    manager.async_schedule_reload.assert_not_called()
    assert entry.data["password"] == "old-secret"


@pytest.mark.asyncio
async def test_configure_both_separate_saves_once_after_both_logins():
    f, entry, manager = setup()
    await f.async_step_init()
    await f.async_step_both({"shared_credentials": False})
    await f.async_step_christmas_credentials(
        {"email": "c@example.invalid", "password": "christmas-secret"}
    )
    manager.async_update_entry.assert_not_called()
    await f.async_step_iq_credentials(
        {"email": "i@example.invalid", "password": "iq-secret"}
    )
    data = manager.async_update_entry.call_args.kwargs["data"]
    assert data["password"] == "christmas-secret" and data["iq_password"] == "iq-secret"
    assert data["detected_providers"] == [CHRISTMAS, IQ]
    manager.async_update_entry.assert_called_once()
    manager.async_schedule_reload.assert_called_once()


def test_options_steps_have_translations():
    path = (
        Path(__file__).parents[1]
        / "custom_components/noma_connect/strings.json"
    )
    options = json.loads(path.read_text())["options"]
    assert set(options["step"]) == {
        "advanced",
        "local",
        "init",
        "both",
        "credentials",
        "christmas_credentials",
        "iq_credentials",
    }
    assert options["error"]["invalid_auth_iq"]


@pytest.mark.asyncio
async def test_configure_blocks_duplicate_account_without_mutation():
    f, entry, manager = setup()
    other = SimpleNamespace(
        entry_id="other", data={"provider": IQ, "email": "i@example.invalid"}
    )
    manager.async_entries.return_value = [entry, other]
    f.async_abort = Mock(return_value={"reason": "already_configured"})
    await f.async_step_init()
    await f.async_step_both({"shared_credentials": False})
    await f.async_step_christmas_credentials(
        {"email": "c@example.invalid", "password": "unused"}
    )
    result = await f.async_step_iq_credentials(
        {"email": "i@example.invalid", "password": "unused"}
    )
    assert result["reason"] == "already_configured"
    manager.async_update_entry.assert_not_called()
    manager.async_schedule_reload.assert_not_called()


def test_only_configure_and_reauthentication_are_exposed():
    assert not hasattr(NomaConfigFlow, "async_step_reconfigure")
    assert callable(NomaConfigFlow.async_get_options_flow)
    assert callable(NomaConfigFlow.async_step_reauth)


@pytest.mark.asyncio
async def test_local_options_preserve_accounts_and_reject_invalid_address():
    flow, entry, manager = setup()
    await flow.async_step_init()
    original = dict(entry.data)
    result = await flow.async_step_local(
        {
            "iq_local": True,
            "christmas_local": True,
            "local_host": "https://example.invalid",
            "iq_local_port": 8081,
        }
    )
    assert result["errors"] == {"local_host": "invalid_local_host"}
    manager.async_update_entry.assert_not_called()
    result = await flow.async_step_local(
        {
            "iq_local": True,
            "christmas_local": True,
            "local_host": "192.168.90.2",
            "iq_local_port": 8081,
        }
    )
    assert result["data"]["keep"] == "setting"
    assert result["data"]["iq_local"] is True
    assert entry.data == original
    manager.async_update_entry.assert_called_once_with(entry, options=result["data"])
    manager.async_schedule_reload.assert_called_once_with(entry.entry_id)


@pytest.mark.asyncio
async def test_connection_mode_form_serializes_for_home_assistant_frontend():
    import probatio
    from homeassistant.helpers import config_validation as cv

    flow, _, manager = setup()
    await flow.async_step_init()
    result = await flow.async_step_local()
    fields = probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert {field["name"] for field in fields} == {
        "connection_mode", "local_host", "iq_local_port"
    }
    manager.async_update_entry.assert_not_called()
    manager.async_schedule_reload.assert_not_called()


@pytest.mark.asyncio
async def test_connection_mode_rejects_christmas_listener_port_without_saving():
    flow, _, manager = setup()
    await flow.async_step_init()
    result = await flow.async_step_local({"connection_mode": "auto", "iq_local_port": 8080})
    assert result["errors"] == {"iq_local_port": "invalid_local_port"}
    manager.async_update_entry.assert_not_called()
    manager.async_schedule_reload.assert_not_called()


@pytest.mark.asyncio
async def test_advanced_pace_defaults_and_preserves_other_options():
    f, entry, manager = setup()
    form = await f.async_step_advanced()
    key = next(iter(form["data_schema"].schema))
    assert key.default() == 500
    before = dict(entry.data)
    result = await f.async_step_advanced({"hub_command_interval_ms": 250})
    assert result["data"] == dict(entry.options, hub_command_interval_ms=250)
    assert entry.data == before
    manager.async_schedule_reload.assert_called_once_with(entry.entry_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0, 99, 5001, 250.5, True, None, "250"])
async def test_advanced_pace_rejects_invalid_values(value):
    f, entry, manager = setup()
    result = await f.async_step_advanced({"hub_command_interval_ms": value})
    assert result["errors"] == {"hub_command_interval_ms": "invalid_hub_interval"}
    manager.async_update_entry.assert_not_called()
