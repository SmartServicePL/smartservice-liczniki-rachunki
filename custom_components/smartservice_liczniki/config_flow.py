"""The wizard: the supplier, then e-mail and password, then the SMS code when asked."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_DEVICE_ID, CONF_PROVIDER, DOMAIN, PROVIDER_ORLEN, ZONE
from .orlen.account import OrlenAccount
from .orlen.errors import OrlenError
from .orlen.login import OrlenLogin

LOGGER = logging.getLogger(__name__)
CONF_CODE = "kod"

LOGIN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)
PASSWORD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        )
    }
)
CODE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CODE): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="one-time-code")
        )
    }
)


class LicznikiConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._username = ""
        self._password = ""
        self._device_id = ""
        self._login: OrlenLogin | None = None
        self._session = None

    # -- the supplier ------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=[PROVIDER_ORLEN])

    # -- Orlen -----------------------------------------------------------------------

    def _start_session(self) -> None:
        from . import ebok_url, new_session

        self._session = new_session(self.hass, ebok_url())
        self._login = OrlenLogin(self._session, ebok_url(), self._device_id)

    async def async_step_orlen(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._username = user_input[CONF_USERNAME].strip()
            self._password = user_input[CONF_PASSWORD]
            await self.async_set_unique_id(f"orlen_{self._username.lower()}")
            self._abort_if_unique_id_configured()
            self._device_id = uuid.uuid4().hex
            result = await self._password_step(errors)
            if result is not None:
                return result
        return self.async_show_form(
            step_id="orlen",
            data_schema=self.add_suggested_values_to_schema(
                LOGIN_SCHEMA, {CONF_USERNAME: self._username}
            ),
            errors=errors,
        )

    async def _password_step(self, errors: dict[str, str]) -> ConfigFlowResult | None:
        self._start_session()
        assert self._login is not None
        try:
            done = await self._login.start(self._username, self._password)
        except OrlenError as err:
            errors["base"] = err.key
            return None
        except Exception:
            LOGGER.exception("Orlen login failed")
            errors["base"] = "unknown"
            return None
        if not done:
            return await self.async_step_kod()
        return await self._finish(errors)

    async def async_step_kod(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and self._login is not None:
            try:
                done = await self._login.submit_code(user_input[CONF_CODE])
            except OrlenError as err:
                errors["base"] = err.key
            except Exception:
                LOGGER.exception("Orlen code failed")
                errors["base"] = "unknown"
            else:
                if done:
                    result = await self._finish(errors)
                    if result is not None:
                        return result
                else:
                    errors["base"] = "invalid_code"
        return self.async_show_form(step_id="kod", data_schema=CODE_SCHEMA, errors=errors)

    async def _finish(self, errors: dict[str, str]) -> ConfigFlowResult | None:
        from . import PENDING, ebok_url

        assert self._login is not None and self._session is not None
        try:
            info = await self._login.fetch_token()
        except OrlenError as err:
            errors["base"] = err.key
            return None
        account = OrlenAccount(
            self._session, ebok_url(), self._device_id, self._username, self._password, ZONE
        )
        account.set_token(info.token, info.expires)
        account.measurement.logins = 1
        account.measurement.code_requests = self._login.code_requests
        # The session of this login goes to the setup: no second login, no second SMS.
        self.hass.data.setdefault(DOMAIN, {}).setdefault(PENDING, {})[self.unique_id] = (
            account.export_state()
        )
        data = {
            CONF_PROVIDER: PROVIDER_ORLEN,
            CONF_USERNAME: self._username,
            CONF_PASSWORD: self._password,
            CONF_DEVICE_ID: self._device_id,
        }
        if self.source == "reauth":
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=data)
        return self.async_create_entry(title="Orlen – gaz", data=data)

    # -- reauthentication --------------------------------------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._username = entry_data[CONF_USERNAME]
        self._device_id = entry_data[CONF_DEVICE_ID]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            await self.async_set_unique_id(f"orlen_{self._username.lower()}")
            self._abort_if_unique_id_mismatch()
            result = await self._password_step(errors)
            if result is not None:
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=PASSWORD_SCHEMA,
            errors=errors,
            description_placeholders={"username": self._username},
        )
