"""Actions: the full history (with a response) and sending a gas reading."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .const import CONF_PROVIDER, DOMAIN, PROVIDER_ORLEN, READING_JUMP_M3, ZONE
from .orlen.ebok import READING_CODES
from .orlen.errors import EbokCodeError, OrlenError, TokenRejected

if TYPE_CHECKING:
    from .coordinator import OrlenCoordinator

ATTR_ENTRY = "config_entry_id"
SERVICE_HISTORY = "historia"
SERVICE_SEND = "wyslij_odczyt"

HISTORY_SCHEMA = vol.Schema({vol.Required(ATTR_ENTRY): cv.string})
SEND_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTRY): cv.string,
        vol.Required("wartosc"): vol.All(vol.Coerce(float), vol.Range(min=0)),
        vol.Optional("licznik"): cv.string,
        vol.Optional("data"): cv.date,
        vol.Optional("potwierdzam", default=False): cv.boolean,
    }
)


def _coordinator(hass: HomeAssistant, entry_id: str) -> OrlenCoordinator:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_entry")
    if entry.data.get(CONF_PROVIDER, PROVIDER_ORLEN) != PROVIDER_ORLEN:
        # The history of readings and sending a reading are the gas of Orlen only.
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="only_gas")
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    return entry.runtime_data


async def _history(call: ServiceCall) -> dict[str, Any]:
    coordinator = _coordinator(call.hass, call.data[ATTR_ENTRY])
    data = coordinator.data
    return {
        "pobrano": data.fetched_at.isoformat() if data.fetched_at else None,
        "liczniki": [
            {
                "licznik": meter.key,
                "taryfa": meter.tariff,
                "odczyty": [r.as_dict() for r in meter.readings],
            }
            for meter in data.meters
        ],
        "rachunki": [i.as_dict() for i in data.invoices],
    }


async def _send(call: ServiceCall) -> dict[str, Any]:
    coordinator = _coordinator(call.hass, call.data[ATTR_ENTRY])
    meters = coordinator.data.meters
    wanted = call.data.get("licznik")
    meter = next((m for m in meters if wanted in (None, m.key, m.osd_number)), None)
    if meter is None or meter.osd_number is None or (wanted is None and len(meters) > 1):
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="which_meter")
    value: float = call.data["wartosc"]
    confirmed: bool = call.data["potwierdzam"]
    latest = meter.latest()
    lower = latest is not None and value < latest.value
    if lower and not confirmed:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="lower_than_last",
            translation_placeholders={"last": f"{latest.value:g}"},
        )
    if latest is not None and value - latest.value > READING_JUMP_M3 and not confirmed:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="jump",
            translation_placeholders={"limit": f"{READING_JUMP_M3:g}"},
        )
    day: date = call.data.get("data") or datetime.now(tz=ZONE).date()
    try:
        answer = await coordinator.account.call(
            lambda: coordinator.account.ebok.send_reading(meter.osd_number, value, day, lower)
        )
    except EbokCodeError as err:
        key = READING_CODES.get(err.code)
        if key is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ebok_code",
                translation_placeholders={"code": str(err.code)},
            ) from err
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key=key) from err
    except TokenRejected as err:
        await coordinator.session_ended()
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="relogin") from err
    except OrlenError as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key=err.key) from err
    coordinator.request_full_refresh()
    await coordinator.async_request_refresh()
    return {
        "przyjety": True,
        "wartosc": answer.get("Value", value),
        "dodano": answer.get("ReadingDateAddedUtc"),
        "mozna_anulowac": answer.get("CanBeCancelled"),
    }


def async_setup_services(hass: HomeAssistant) -> None:
    hass.services.async_register(
        DOMAIN, SERVICE_HISTORY, _history, schema=HISTORY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    service.async_register_admin_service(
        hass, DOMAIN, SERVICE_SEND, _send, schema=SEND_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
