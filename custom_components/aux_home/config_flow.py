"""The screens you see when adding AUX Home in Home Assistant."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import AuxAuthError, AuxConnectionError, AuxError, AuxHomeClient
from .const import CONF_COUNTRY, CONF_TOKEN, COUNTRIES, DOMAIN, ISO2_TO_ISO3

_LOGGER = logging.getLogger(__name__)

COUNTRY_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[SelectOptionDict(value=code, label=name) for code, name in COUNTRIES.items()],
        mode=SelectSelectorMode.DROPDOWN,
    )
)
PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
EMAIL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL))


class AuxHomeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in to an AUX Home account."""

    VERSION = 1

    async def _try_login(
        self, email: str, password: str, country: str
    ) -> tuple[dict[str, str], AuxHomeClient | None]:
        """Log in and check the account can see at least one air conditioner."""
        client = AuxHomeClient(async_get_clientsession(self.hass), email, password, country)
        errors: dict[str, str] = {}
        self._found_device_ids: set[str] = set()
        try:
            await client.login()
            devices = await client.get_devices()
        except AuxAuthError as err:
            _LOGGER.debug("AUX Home login refused: %s", err)
            errors["base"] = "locked" if err.reason in ("locked", "lock_warning") else "invalid_auth"
        except AuxConnectionError:
            errors["base"] = "cannot_connect"
        except AuxError as err:
            _LOGGER.warning("AUX Home login failed: %s", err)
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error signing in to AUX Home")
            errors["base"] = "unknown"
        else:
            self._found_device_ids = {device.device_id for device in devices}
            if not devices:
                errors["base"] = "no_devices"
            return errors, client
        return errors, None

    def _default_country(self) -> str:
        return ISO2_TO_ISO3.get((self.hass.config.country or "").upper(), "GBR")

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """First screen: email, password and country."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            errors, client = await self._try_login(
                email, user_input[CONF_PASSWORD], user_input[CONF_COUNTRY]
            )
            if not errors and client is not None:
                await self.async_set_unique_id(client.uid or email.lower())
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=email,
                    data={
                        CONF_EMAIL: email,
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_COUNTRY: user_input[CONF_COUNTRY],
                        CONF_TOKEN: client.token,
                    },
                )

        defaults = user_input or {CONF_COUNTRY: self._default_country()}
        return self.async_show_form(
            step_id="user", data_schema=self._account_schema(defaults), errors=errors
        )

    @staticmethod
    def _account_schema(defaults: Mapping[str, Any]) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_EMAIL, default=defaults.get(CONF_EMAIL, "")): EMAIL_SELECTOR,
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                vol.Required(CONF_COUNTRY, default=defaults.get(CONF_COUNTRY, "GBR")): COUNTRY_SELECTOR,
            }
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Switch to a different AUX account, keeping devices, rooms and dashboards.

        Handy for moving Home Assistant onto a second account that your air
        conditioners are shared with, so it stops signing the phone app out.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        placeholders = {"missing": ""}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            errors, client = await self._try_login(
                email, user_input[CONF_PASSWORD], user_input[CONF_COUNTRY]
            )
            if not errors and client is not None:
                # Every air conditioner Home Assistant already knows about has
                # to be visible on the new account, or its card would go dead.
                registry = dr.async_get(self.hass)
                missing = [
                    device.name_by_user or device.name or device_id
                    for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
                    for domain, device_id in device.identifiers
                    if domain == DOMAIN and device_id not in self._found_device_ids
                ]
                new_unique_id = client.uid or email.lower()
                if missing:
                    errors["base"] = "not_shared"
                    placeholders["missing"] = ", ".join(sorted(missing))
                elif any(
                    other.unique_id == new_unique_id and other.entry_id != entry.entry_id
                    for other in self._async_current_entries(include_ignore=False)
                ):
                    return self.async_abort(reason="already_configured")
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        unique_id=new_unique_id,
                        title=email,
                        data={
                            CONF_EMAIL: email,
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                            CONF_COUNTRY: user_input[CONF_COUNTRY],
                            CONF_TOKEN: client.token,
                        },
                    )

        defaults = user_input or {
            CONF_EMAIL: entry.data[CONF_EMAIL],
            CONF_COUNTRY: entry.data[CONF_COUNTRY],
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._account_schema(defaults),
            description_placeholders=placeholders,
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Started by Home Assistant when AUX rejects the saved login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, client = await self._try_login(
                entry.data[CONF_EMAIL], user_input[CONF_PASSWORD], entry.data[CONF_COUNTRY]
            )
            if not errors and client is not None:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_TOKEN: client.token,
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )
