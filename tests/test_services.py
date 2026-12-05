"""The history action and sending a reading with its checks."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.smartservice_liczniki.const import DOMAIN

from .fake_orlen import OSD, FakeOrlen


async def test_history(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    answer = await hass.services.async_call(
        DOMAIN, "historia", {"config_entry_id": loaded.entry_id}, blocking=True,
        return_response=True,
    )
    readings = answer["liczniki"][0]["odczyty"]
    assert [r["data"] for r in readings][-2:] == ["2026-11-04", "2026-12-02"]
    assert readings[1]["rzeczywisty"] is False
    assert answer["rachunki"][1]["do_zaplaty_zl"] == 600.0
    assert answer["rachunki"][1]["termin"] == "2026-12-17"


async def send(hass: HomeAssistant, entry: MockConfigEntry, **data):
    return await hass.services.async_call(
        DOMAIN, "wyslij_odczyt", {"config_entry_id": entry.entry_id, **data}, blocking=True,
        return_response=True,
    )


async def test_send_reading(hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen) -> None:
    answer = await send(hass, loaded, wartosc=1350, data="2026-12-05")
    assert answer["przyjety"] is True
    assert orlen.sent_readings == [
        {"DateReading": "2026-12-05", "OsdNumber": OSD, "Value": 1350.0,
         "ConsentMeterReset": False, "UseDate": True, "SourceFromWWW": True}
    ]


async def test_lower_reading_needs_confirmation(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await send(hass, loaded, wartosc=10)
    assert err.value.translation_key == "lower_than_last"
    assert orlen.sent_readings == []
    await send(hass, loaded, wartosc=10, potwierdzam=True)
    assert orlen.sent_readings[0]["ConsentMeterReset"] is True


async def test_jump_needs_confirmation(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await send(hass, loaded, wartosc=2000)
    assert err.value.translation_key == "jump"


@pytest.mark.parametrize(
    ("code", "key"),
    [(1031, "invalid_value"), (1032, "already_sent"), (1040, "lower_than_last"),
     (1072, "confirm_on_page")],
)
async def test_refusals_are_named(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen, code: int, key: str
) -> None:
    orlen.send_code = code
    with pytest.raises(ServiceValidationError) as err:
        await send(hass, loaded, wartosc=1350)
    assert err.value.translation_key == key


async def test_unknown_refusal(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.send_code = 9999
    with pytest.raises(HomeAssistantError) as err:
        await send(hass, loaded, wartosc=1350)
    assert err.value.translation_key == "ebok_code"
