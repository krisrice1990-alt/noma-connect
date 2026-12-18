"""Config flow for NOMA Advanced Christmas.

The user signs in with the same email/password they use in the official
NOMA Advanced Christmas app. Credentials are validated with a real login
plus a device-list fetch before the entry is created.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.helpers import selector

from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import NomaApiError, NomaAuthError, NomaRestClient
from .const import DOMAIN
from .providers import CONF_PROVIDER, CHRISTMAS, IQ, AUTO
import asyncio

_LOGGER = logging.getLogger(__name__)

PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
    }
)


async def _async_validate(hass: HomeAssistant, email: str, password: str) -> None:
    """Raise NomaAuthError / NomaApiError if the credentials don't work."""
    session = async_get_clientsession(hass)
    client = NomaRestClient(session, email, password)
    await client.async_validate()


class AccountFlowMixin:
    """Shared validated account steps for setup and Configure."""

    VERSION = 1
    _provider = AUTO

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(
            step_id="user", menu_options=["christmas", "iq", "both"]
        )

    async def async_step_christmas(self, user_input=None):
        self._provider = CHRISTMAS
        self._shared = True
        return await self.async_step_credentials(user_input)

    async def async_step_iq(self, user_input=None):
        self._provider = IQ
        self._shared = True
        return await self.async_step_credentials(user_input)

    async def async_step_both(self, user_input=None):
        self._provider = AUTO
        self._required_providers = [CHRISTMAS, IQ]
        if user_input is not None:
            self._shared = user_input["shared_credentials"]
            if self._shared:
                return await self.async_step_credentials()
            return await self.async_step_christmas_credentials()
        return self.async_show_form(
            step_id="both",
            data_schema=vol.Schema(
                {vol.Required("shared_credentials", default=True): bool}
            ),
        )

    async def _validate_provider(self, email, password):
        if self._provider == AUTO:

            async def check(provider):
                candidate = NomaConfigFlow()
                candidate.hass = self.hass
                candidate._provider = provider
                try:
                    await candidate._validate_provider(email, password)
                except NomaAuthError:
                    return provider, "not_authenticated"
                except NomaApiError:
                    return provider, "temporarily_unavailable"
                return provider, "authenticated"

            outcomes = dict(await asyncio.gather(check(CHRISTMAS), check(IQ)))
            self._validation_results = outcomes
            self._detected = [
                p for p, status in outcomes.items() if status == "authenticated"
            ]
            if not self._detected:
                if "temporarily_unavailable" in outcomes.values():
                    raise NomaApiError("NOMA services are temporarily unavailable")
                raise NomaAuthError("Neither service accepted the credentials")
            required = getattr(self, "_required_providers", [])
            if any(outcomes.get(p) == "not_authenticated" for p in required):
                raise NomaAuthError(
                    "A previously connected service rejected the credentials"
                )
            if any(outcomes.get(p) == "temporarily_unavailable" for p in required):
                raise NomaApiError("A previously connected service is unavailable")
            return
        if self._provider == CHRISTMAS:
            await _async_validate(self.hass, email, password)
            return
        from .iq.setup import make_transport
        from .iq.api import NomaAuthError as IQAuthError, NomaError

        transport = make_transport(self.hass, email, password)
        try:
            await transport.authenticate()
            await transport.devices()
        except IQAuthError as err:
            raise NomaAuthError("NOMA iQ credentials rejected") from err
        except NomaError as err:
            raise NomaApiError("NOMA iQ service unavailable") from err

    def _error_key(self, category):
        if self._provider != AUTO:
            return category
        wanted = (
            "not_authenticated"
            if category == "invalid_auth"
            else "temporarily_unavailable"
        )
        failed = [
            p
            for p, status in getattr(self, "_validation_results", {}).items()
            if status == wanted
        ]
        if len(failed) == 1:
            return category + ("_iq" if failed[0] == IQ else "_christmas")
        return category

    async def _finish(self, data):
        from .providers import account_keys

        target = getattr(self, "_target_entry", None)
        wanted = account_keys(data)
        for entry in self._async_current_entries():
            if target is not None and entry.entry_id == target.entry_id:
                continue
            if wanted & account_keys(entry.data):
                return self.async_abort(reason="already_configured")
        if target is not None:
            return self._save_existing(target, data)
        unique_id = ("noma_iq:" if data[CONF_PROVIDER] == IQ else "") + data[
            CONF_EMAIL
        ].lower()
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"NOMA Connect ({data[CONF_EMAIL]})", data=data
        )

    def _save_existing(self, entry, data):
        return self.async_update_reload_and_abort(entry, data=data)

    def _credentials_schema(self, provider=None):
        target = getattr(self, "_target_entry", None)
        default = None
        if target is not None:
            from .providers import credentials

            try:
                default = credentials(target.data, provider or self._provider)[0]
            except KeyError:
                pass
        email_field = (
            vol.Required(CONF_EMAIL, default=default)
            if default
            else vol.Required(CONF_EMAIL)
        )
        return vol.Schema({email_field: str, vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR})

    async def async_step_credentials(self, user_input=None):
        errors = {}
        if user_input is not None:
            email, password = user_input[CONF_EMAIL].strip(), user_input[CONF_PASSWORD]
            try:
                await self._validate_provider(email, password)
            except NomaAuthError:
                errors["base"] = self._error_key("invalid_auth")
            except NomaApiError:
                errors["base"] = self._error_key("cannot_connect")
            except Exception:
                _LOGGER.error("Unexpected NOMA account validation failure")
                errors["base"] = "unknown"
            else:
                return await self._finish(
                    {
                        CONF_EMAIL: email,
                        CONF_PASSWORD: password,
                        CONF_PROVIDER: self._provider,
                        "credential_mode": "shared",
                        "detected_providers": getattr(
                            self, "_detected", [self._provider]
                        ),
                    }
                )
        return self.async_show_form(
            step_id="credentials", data_schema=self._credentials_schema(), errors=errors
        )

    async def _validate_one(self, provider, email, password):
        candidate = NomaConfigFlow()
        candidate.hass = self.hass
        candidate._provider = provider
        await candidate._validate_provider(email, password)

    async def async_step_christmas_credentials(self, user_input=None):
        errors = {}
        if user_input is not None:
            email, password = user_input[CONF_EMAIL].strip(), user_input[CONF_PASSWORD]
            if getattr(self, "_reauth", False):
                from .providers import credentials

                if (
                    email.lower()
                    != credentials(self._target_entry.data, CHRISTMAS)[0]
                    .strip()
                    .lower()
                ):
                    return self.async_show_form(
                        step_id="christmas_credentials",
                        data_schema=self._credentials_schema(CHRISTMAS),
                        errors={"base": "wrong_account"},
                    )
            try:
                await self._validate_one(CHRISTMAS, email, password)
            except NomaAuthError:
                errors["base"] = "invalid_auth"
            except NomaApiError:
                errors["base"] = "cannot_connect"
            else:
                self._christmas_login = {CONF_EMAIL: email, CONF_PASSWORD: password}
                return await self.async_step_iq_credentials()
        return self.async_show_form(
            step_id="christmas_credentials",
            data_schema=self._credentials_schema(CHRISTMAS),
            errors=errors,
        )

    async def async_step_iq_credentials(self, user_input=None):
        if not hasattr(self, "_christmas_login"):
            return await self.async_step_christmas_credentials()
        errors = {}
        if user_input is not None:
            email, password = user_input[CONF_EMAIL].strip(), user_input[CONF_PASSWORD]
            if getattr(self, "_reauth", False):
                from .providers import credentials

                if (
                    email.lower()
                    != credentials(self._target_entry.data, IQ)[0].strip().lower()
                ):
                    return self.async_show_form(
                        step_id="iq_credentials",
                        data_schema=self._credentials_schema(IQ),
                        errors={"base": "wrong_account"},
                    )
            try:
                await self._validate_one(IQ, email, password)
            except NomaAuthError:
                errors["base"] = "invalid_auth"
            except NomaApiError:
                errors["base"] = "cannot_connect"
            else:
                return await self._finish(
                    {
                        **self._christmas_login,
                        CONF_PROVIDER: AUTO,
                        "credential_mode": "separate",
                        "iq_email": email,
                        "iq_password": password,
                        "detected_providers": [CHRISTMAS, IQ],
                    }
                )
        return self.async_show_form(
            step_id="iq_credentials",
            data_schema=self._credentials_schema(IQ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        self._target_entry = self._get_reauth_entry()
        self._reauth = True
        self._provider = self._target_entry.data.get(CONF_PROVIDER, CHRISTMAS)
        self._required_providers = self._target_entry.data.get("detected_providers", [])
        if self._target_entry.data.get("credential_mode") == "separate":
            return await self.async_step_christmas_credentials(user_input)
        errors = {}
        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            try:
                await self._validate_provider(
                    self._target_entry.data[CONF_EMAIL], password
                )
            except NomaAuthError:
                errors["base"] = self._error_key("invalid_auth")
            except NomaApiError:
                errors["base"] = self._error_key("cannot_connect")
            else:
                return self.async_update_reload_and_abort(
                    self._target_entry, data_updates={CONF_PASSWORD: password}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            errors=errors,
        )


class NomaConfigFlow(AccountFlowMixin, config_entries.ConfigFlow, domain=DOMAIN):
    """Set up NOMA Connect and provide the normal Configure button."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NomaOptionsFlow()


class NomaOptionsFlow(AccountFlowMixin, config_entries.OptionsFlow):
    """Configure account services without creating or removing an entry."""

    async def async_step_init(self, user_input=None):
        self._target_entry = self.config_entry
        return self.async_show_menu(
            step_id="init", menu_options=["christmas", "iq", "both", "local", "advanced"]
        )

    async def async_step_local(self, user_input=None):
        import ipaddress

        errors = {}
        if user_input is not None:
            enabled = True
            if user_input.get("local_host"):
                try:
                    host = ipaddress.IPv4Address(user_input["local_host"])
                    if not host.is_private or host.is_loopback or host.is_unspecified:
                        raise ValueError
                except ValueError:
                    if enabled:
                        errors["local_host"] = "invalid_local_host"
            if user_input.get("iq_local_port") == 8080:
                errors["iq_local_port"] = "invalid_local_port"
            if not errors:
                options = dict(self.config_entry.options)
                options.update(user_input)
                if options.get("connection_mode") == "local_only":
                    options.update(christmas_local=True, iq_local=True)
                self.hass.config_entries.async_update_entry(
                    self.config_entry, options=options
                )
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )
                return self.async_create_entry(title="", data=options)
        options = self.config_entry.options
        return self.async_show_form(
            step_id="local",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "connection_mode",
                        default=options.get("connection_mode", "auto"),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=["auto", "local_only"],
                            translation_key="connection_mode",
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(
                        "local_host", default=options.get("local_host", "")
                    ): str,
                    vol.Optional(
                        "iq_local_port", default=options.get("iq_local_port", 0)
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Any(0, vol.Range(min=1024, max=65535)),
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_advanced(self, user_input=None):
        errors = {}
        if user_input is not None:
            value = user_input.get("hub_command_interval_ms", 500)
            if (type(value) not in (int, float) or not 100 <= value <= 5000
                    or int(value) != value):
                errors["hub_command_interval_ms"] = "invalid_hub_interval"
            else:
                options = dict(self.config_entry.options)
                options["hub_command_interval_ms"] = int(value)
                self.hass.config_entries.async_update_entry(self.config_entry, options=options)
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return self.async_create_entry(title="", data=options)
        return self.async_show_form(
            step_id="advanced",
            data_schema=vol.Schema({vol.Required(
                "hub_command_interval_ms",
                default=self.config_entry.options.get("hub_command_interval_ms", 500),
            ): selector.NumberSelector(selector.NumberSelectorConfig(
                min=100, max=5000, step=1, mode=selector.NumberSelectorMode.BOX,
                unit_of_measurement="ms",
            ))}),
            errors=errors,
        )

    def _async_current_entries(self):
        return self.hass.config_entries.async_entries(DOMAIN)

    def _save_existing(self, entry, data):
        # Credentials belong to config-entry data, never to options or form results.
        self.hass.config_entries.async_update_entry(entry, data=data)
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(title="", data=dict(entry.options))
