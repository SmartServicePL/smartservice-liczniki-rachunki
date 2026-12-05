"""Diagnostics from the data already downloaded - no new calls, no personal data."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import LicznikiConfigEntry
from .const import CONF_DEVICE_ID

TO_REDACT = {CONF_USERNAME, CONF_PASSWORD, CONF_DEVICE_ID}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LicznikiConfigEntry
) -> dict[str, Any]:
    return {
        "wpis": async_redact_data(dict(entry.data), TO_REDACT),
        "dane": entry.runtime_data.diagnostics(),
    }
