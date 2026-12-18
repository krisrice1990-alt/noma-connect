"""Password input privacy for setup, options, shared/separate, and reauth."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.const import CONF_PASSWORD
from homeassistant.helpers import selector
from custom_components.noma_connect.config_flow import NomaConfigFlow, NomaOptionsFlow, STEP_USER_SCHEMA


def check_password(schema):
    validator = next(value for key, value in schema.schema.items() if key.schema == CONF_PASSWORD)
    assert isinstance(validator, selector.TextSelector)
    assert validator.config["type"] == selector.TextSelectorType.PASSWORD
    # Display masking must preserve the submitted password, including whitespace.
    assert validator(" private password ") == " private password "


def test_all_shared_schema_builders_mask_password():
    check_password(STEP_USER_SCHEMA)
    config = NomaConfigFlow()
    for provider in ["advanced_christmas", "noma_iq", "auto"]:
        check_password(config._credentials_schema(provider))
    # Both flows inherit the same schema implementation.
    assert NomaOptionsFlow._credentials_schema is NomaConfigFlow._credentials_schema


@pytest.mark.asyncio
async def test_reauth_form_masks_password():
    config = NomaConfigFlow()
    config._get_reauth_entry = Mock(return_value=SimpleNamespace(data={}))
    config.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    result = await config.async_step_reauth_confirm()
    check_password(result["data_schema"])
