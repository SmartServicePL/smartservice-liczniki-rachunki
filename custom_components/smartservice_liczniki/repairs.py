"""Repairs: a new login by the person - after a captcha or when the supplier ended
the session. The whole login (password, and the code when asked) is in the repair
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
from .const import (
    CONF_DEVICE_ID,
    CONF_ORLEN_ID,
    CONF_PROVIDER,
    DOMAIN,
    PROVIDER_ENERGA24,
    PROVIDER_MOJLICZNIK,
)
from .coordinator import LOGIN_ISSUES
from .errors import SupplierError
from .logins import Energa24Driver, MeterDriver, OrlenDriver

LOGGER = logging.getLogger(__name__)
# The repairs whose way out is a new login (coordinator.LOGIN_ISSUES).
LOGIN_KEYS = LOGIN_ISSUES


class LoginRepairFlow(RepairsFlow):
    """Password, then the code when the supplier asks; then the entry runs again."""

    def __init__(self, entry_id: str | None, cause: str = "") -> None:
        super().__init__()
        self._entry_id = entry_id
        # Why the session ended, when the issue knows it (coordinator.CAUSES).
        self._cause = cause
        self._driver: Any = None

    def _entry(self) -> Any:
        if not self._entry_id:
            return None
        return self.hass.config_entries.async_get_entry(self._entry_id)

    def _new_driver(self, entry: Any) -> Any:
        provider = entry.data.get(CONF_PROVIDER)
        username = entry.data[CONF_USERNAME]
        if provider == PROVIDER_ENERGA24:
            return Energa24Driver(self.hass, username, bool(entry.data.get(CONF_ORLEN_ID)))
        if provider == PROVIDER_MOJLICZNIK:
            return MeterDriver(self.hass, username, entry.data[CONF_DEVICE_ID])
        return OrlenDriver(
            self.hass, username, entry.data[CONF_DEVICE_ID],
            orlen_id=bool(entry.data.get(CONF_ORLEN_ID, True)),
        )

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_haslo()

    async def async_step_haslo(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        entry = self._entry()
        if entry is None:
            return self.async_abort(reason="entry_gone")
        errors: dict[str, str] = {}
        if user_input is not None:
            self._driver = self._new_driver(entry)
            try:
                done = await self._driver.start(user_input[CONF_PASSWORD])
            except SupplierError as err:
                LOGGER.warning("Login: password step refused - %s (%s)", err.key, err)
                errors["base"] = err.key
            except Exception:
                LOGGER.exception("Login failed")
                errors["base"] = "unknown"
            else:
                if not done:
                    return await self.async_step_kod()
                result = await self._finish(errors)
                if result is not None:
                    return result
        return self._password_form(entry, errors)

    def _password_form(self, entry: Any, errors: dict[str, str]) -> FlowResult:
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
        if user_input is not None and self._driver is not None:
            try:
                done = await self._driver.code(user_input[CONF_CODE])
            except SupplierError as err:
                LOGGER.warning("Login: code step refused - %s (%s)", err.key, err)
                errors["base"] = err.key
            except Exception:
                LOGGER.exception("Code failed")
                errors["base"] = "unknown"
            else:
                if done:
                    result = await self._finish(errors)
                    if result is not None:
                        return result
                else:
                    errors["base"] = "invalid_code"
        # No code form waits any more (the sending failed, or the session after the
        # code did): a second code cannot go anywhere - back to the password, with why.
        if errors and (self._driver is None or not self._driver.waiting_code):
            entry = self._entry()
            if entry is None:
                return self.async_abort(reason="entry_gone")
            return self._password_form(entry, errors)
        return self.async_show_form(step_id="kod", data_schema=CODE_SCHEMA, errors=errors)

    async def _finish(self, errors: dict[str, str]) -> FlowResult | None:
        from . import PENDING
        from .coordinator import issue_id

        entry = self._entry()
        if entry is None:
            return self.async_abort(reason="entry_gone")
        assert self._driver is not None
        try:
            state = await self._driver.finish()
        except SupplierError as err:
            LOGGER.warning("Login: session after the login refused - %s (%s)", err.key, err)
            errors["base"] = err.key
            return None
        # The session of this login goes to the entry: no second login, no second SMS.
        self.hass.data.setdefault(DOMAIN, {}).setdefault(PENDING, {})[entry.unique_id] = state
        for key in LOGIN_KEYS:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(entry, key))
        keeps_password = not (
            entry.data.get(CONF_PROVIDER) == PROVIDER_ENERGA24
            and entry.data.get(CONF_ORLEN_ID)
        )
        if keeps_password:
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_PASSWORD: self._driver.password}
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
