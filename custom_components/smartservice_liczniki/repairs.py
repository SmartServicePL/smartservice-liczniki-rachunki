"""Repairs: a new login by the person - after a captcha of ORLEN ID or when Orlen
refuses the saved password. The whole login (password, SMS code) is in the repair
itself, so any panel that draws a repair flow can do it in one window."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.repairs import RepairsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir

from .config_flow import CODE_SCHEMA, CONF_CODE, PASSWORD_SCHEMA
from .const import CONF_DEVICE_ID, DOMAIN, ZONE
from .orlen.account import OrlenAccount
from .orlen.errors import CaptchaRequired, OrlenError
from .orlen.login import OrlenLogin

LOGGER = logging.getLogger(__name__)
# The repairs whose way out is a new login (coordinator.LOGIN_ISSUES).
LOGIN_KEYS = (CaptchaRequired.key, "relogin")


class LoginRepairFlow(RepairsFlow):
    """Password, then the SMS code when Orlen asks; then the entry runs again."""

    def __init__(self, entry_id: str | None, cause: str = "") -> None:
        super().__init__()
        self._entry_id = entry_id
        # Why the session ended, when the issue knows it (coordinator.CAUSES).
        self._cause = cause
        self._password = ""
        self._login: OrlenLogin | None = None
        self._session: Any = None

    def _entry(self) -> Any:
        if not self._entry_id:
            return None
        return self.hass.config_entries.async_get_entry(self._entry_id)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_haslo()

    async def async_step_haslo(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        entry = self._entry()
        if entry is None:
            return self.async_abort(reason="entry_gone")
        errors: dict[str, str] = {}
        if user_input is not None:
            from . import ebok_url, new_session

            self._password = user_input[CONF_PASSWORD]
            self._session = new_session(self.hass, ebok_url())
            self._login = OrlenLogin(self._session, ebok_url(), entry.data[CONF_DEVICE_ID])
            try:
                done = await self._login.start(entry.data[CONF_USERNAME], self._password)
            except OrlenError as err:
                errors["base"] = err.key
            except Exception:
                LOGGER.exception("Orlen login failed")
                errors["base"] = "unknown"
            else:
                if not done:
                    return await self.async_step_kod()
                result = await self._finish(errors)
                if result is not None:
                    return result
        return self.async_show_form(
            step_id="haslo",
            data_schema=PASSWORD_SCHEMA,
            errors=errors,
            description_placeholders={
                "username": entry.data[CONF_USERNAME],
                "przyczyna": self._cause,
            },
        )

    async def async_step_kod(self, user_input: dict[str, Any] | None = None) -> FlowResult:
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

    async def _finish(self, errors: dict[str, str]) -> FlowResult | None:
        from . import PENDING, ebok_url
        from .coordinator import issue_id

        entry = self._entry()
        if entry is None:
            return self.async_abort(reason="entry_gone")
        assert self._login is not None and self._session is not None
        try:
            info = await self._login.fetch_token()
        except OrlenError as err:
            errors["base"] = err.key
            return None
        account = OrlenAccount(
            self._session,
            ebok_url(),
            entry.data[CONF_DEVICE_ID],
            entry.data[CONF_USERNAME],
            self._password,
            ZONE,
        )
        account.set_token(info.token, info.expires)
        account.measurement.logins = 1
        account.measurement.code_requests = self._login.code_requests
        # The session of this login goes to the entry: no second login, no second SMS.
        self.hass.data.setdefault(DOMAIN, {}).setdefault(PENDING, {})[entry.unique_id] = (
            account.export_state()
        )
        for key in LOGIN_KEYS:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(entry, key))
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PASSWORD: self._password}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    entry_id = data.get("entry_id") if data else None
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    placeholders = (issue.translation_placeholders if issue else None) or {}
    cause = placeholders.get("przyczyna")
    return LoginRepairFlow(
        entry_id if isinstance(entry_id, str) else None,
        cause if isinstance(cause, str) else "",
    )
