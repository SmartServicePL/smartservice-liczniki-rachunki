"""Diagnostics: counts, dates and the session measurement - nothing personal."""

from __future__ import annotations

import json

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.smartservice_liczniki.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .fake_orlen import METER, OSD, PASSWORD, USERNAME, FakeOrlen


async def test_diagnostics_have_no_personal_data(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    calls = orlen.api_calls
    result = await async_get_config_entry_diagnostics(hass, loaded)
    assert orlen.api_calls == calls  # no new calls
    text = json.dumps(result, ensure_ascii=False)
    for secret in (USERNAME, PASSWORD, METER, OSD, "F/2/2026", "d" * 32):
        assert secret not in text
    data = result["dane"]
    assert data["liczniki"] == [
        {"licznik": 1, "odczyty": 5, "rzeczywiste": 4, "od": "2026-06-02", "do": "2026-12-02",
         "godziny_statystyk": 0}
    ]
    assert data["rachunki"]["faktury"] == 2
    assert data["rachunki"]["rodzaje"] == {"R": 2}
    assert (data["rachunki"]["rozliczeniowe"], data["rachunki"]["bez_licznika"]) == (2, 0)
    session = data["sesja"]
    assert session["logins"] == 1 and session["token_obtained"]
    assert set(session) >= {"longest_token_seconds", "token_rejections", "last_reported_expiry"}
