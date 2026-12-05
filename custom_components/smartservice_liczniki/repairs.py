"""Repairs: the captcha of ORLEN ID - the way out is a new login by the person."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult


class CaptchaRepairFlow(ConfirmRepairFlow):
    """After the person logged in once in a browser: starts the reauthentication."""

    def __init__(self, entry_id: str | None) -> None:
        super().__init__()
        self._entry_id = entry_id

    async def async_step_confirm(self, user_input: dict[str, str] | None = None) -> FlowResult:
        if user_input is not None and self._entry_id:
            entry = self.hass.config_entries.async_get_entry(self._entry_id)
            if entry is not None:
                entry.async_start_reauth(self.hass)
        return await super().async_step_confirm(user_input)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    entry_id = data.get("entry_id") if data else None
    return CaptchaRepairFlow(entry_id if isinstance(entry_id, str) else None)
