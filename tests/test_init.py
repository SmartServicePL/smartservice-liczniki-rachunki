"""Setup, entities and statistics (the session itself: test_sesja.py)."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from homeassistant.components.recorder.statistics import get_last_statistics
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.smartservice_liczniki import coordinator as pace, store_for

from .conftest import entry_for, wizard_login
from .fake_orlen import FakeOrlen, ppg_invoices

PREFIX = "sensor.gazomierz_0001_"
ACCOUNT = "sensor.orlen_rachunki_za_gaz_"
INTEGRATION = "custom_components.smartservice_liczniki"


async def test_entities(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    assert loaded.state is ConfigEntryState.LOADED
    meter = hass.states.get(f"{PREFIX}meter_reading")
    assert meter.state == "1300.0"
    assert meter.attributes["reading_date"] == "2026-12-02"
    assert meter.attributes["reading_type"] == "Receiver"
    assert meter.attributes["reading_status"] == "ROZL"
    assert "state_class" not in meter.attributes
    history = meter.attributes["odczyty"]
    assert [item["data"] for item in history] == [
        "2026-06-02", "2026-08-03", "2026-10-05", "2026-11-04", "2026-12-02"
    ]
    assert history[1] == {"data": "2026-08-03", "m3": 1040.0, "typ": "Estimated",
                          "status": "SZAC"}
    assert hass.states.get(f"{PREFIX}reading_date").state == "2026-12-02"
    due = hass.states.get(f"{ACCOUNT}to_pay")
    assert due.state == "600.0"
    assert due.attributes["next_payment_date"] == "2026-12-17"
    assert hass.states.get(f"{ACCOUNT}payment_deadline").state == "2026-12-17"
    bill = hass.states.get(f"{ACCOUNT}last_bill")
    assert bill.state == "600.0"
    assert bill.attributes["last_invoice_wear_m3"] == 120.0
    assert bill.attributes["last_invoice_wear_KWH"] == 1428.0
    assert bill.attributes["stan"] == "do zapłaty"
    assert hass.states.get(f"{ACCOUNT}conversion_factor").state == "11.9"
    calendar = hass.states.get("calendar.orlen_rachunki_za_gaz_gas_bills")
    assert calendar is not None


@pytest.mark.statystyki
async def test_statistics_written(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    await async_wait_recording_done(hass)
    stat_id = "smartservice_liczniki:gaz_8018000000000000000001"
    last = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, stat_id, True, {"sum"}
    )
    assert last[stat_id][0]["sum"] == 300.0  # 1300 - 1000 over the readings' periods
    cost_id = "smartservice_liczniki:gaz_koszt_8018000000000000000001"
    cost = await hass.async_add_executor_job(get_last_statistics, hass, 1, cost_id, True, {"sum"})
    assert round(cost[cost_id][0]["sum"], 2) == 1000.0


async def test_unload(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert loaded.state is ConfigEntryState.NOT_LOADED


async def test_the_session_of_orlen_keeps_cookies_as_a_browser(
    hass: HomeAssistant, orlen: FakeOrlen
) -> None:
    from custom_components.smartservice_liczniki import const, new_session
    from custom_components.smartservice_liczniki.cookies import BrowserCookieJar

    assert isinstance(new_session(hass, const.ORLEN_EBOK_URL).cookie_jar, BrowserCookieJar)
    assert not isinstance(new_session(hass, const.ENERGA24_URL).cookie_jar, BrowserCookieJar)


async def ppg_entry(hass: HomeAssistant, orlen: FakeOrlen) -> MockConfigEntry:
    orlen.invoices = ppg_invoices()
    entry = entry_for()
    await wizard_login(hass, orlen, entry)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_monthly_bills_of_the_kind_ppg(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    await ppg_entry(hass, orlen)
    due = hass.states.get(f"{ACCOUNT}to_pay")
    assert due.state == "550.0"
    assert due.attributes["next_payment_date"] == "2026-12-21"
    assert hass.states.get(f"{ACCOUNT}payment_deadline").state == "2026-12-21"
    bill = hass.states.get(f"{ACCOUNT}last_bill")
    assert bill.state == "550.0"
    assert bill.attributes["last_invoice_wear_m3"] == 110.0
    assert bill.attributes["stan"] == "do zapłaty"
    assert hass.states.get(f"{ACCOUNT}conversion_factor").state == "11.5"


@pytest.mark.statystyki
async def test_the_cost_of_ppg_bills_in_the_statistics(
    hass: HomeAssistant, orlen: FakeOrlen
) -> None:
    await ppg_entry(hass, orlen)
    await async_wait_recording_done(hass)
    cost_id = "smartservice_liczniki:gaz_koszt_8018000000000000000001"
    cost = await hass.async_add_executor_job(get_last_statistics, hass, 1, cost_id, True, {"sum"})
    assert round(cost[cost_id][0]["sum"], 2) == 1000.0


async def test_bills_kept_by_an_older_version_work_right_after_the_update(
    hass: HomeAssistant, orlen: FakeOrlen, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The data of 1.0.6 are kept without the version of their statistics."""

    entry = await ppg_entry(hass, orlen)
    written: list[int] = []
    monkeypatch.setattr(
        pace, "import_meter", lambda _hass, _meter, invoices, _zone: written.append(len(invoices))
    )
    assert await hass.config_entries.async_unload(entry.entry_id)
    store = store_for(hass, entry.entry_id)
    kept = await store.async_load()
    assert kept is not None and kept.pop("statystyki") == 2
    await store.async_save(kept)
    orlen.invoices, logins = [], orlen.init_logins  # a download would lose the bills
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert written == [2], "the cost of the past months, from the kept bills"
    assert hass.states.get(f"{ACCOUNT}last_bill").state == "550.0"
    assert orlen.init_logins == logins
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert written == [2], "once, not at every restart"


async def test_another_kind_is_named_once_without_its_data(
    hass: HomeAssistant, orlen: FakeOrlen, caplog: pytest.LogCaptureFixture
) -> None:
    default = orlen.invoices
    entry = await ppg_entry(hass, orlen)
    assert "are not counted as bills" not in caplog.text
    orlen.invoices = [{**raw, "Type": "PRG"} for raw in default]
    for _ in range(2):
        entry.runtime_data.request_full_refresh()
        await entry.runtime_data.async_refresh()
    assert caplog.text.count("invoices of the kind PRG are not counted as bills") == 1
    # Only what the integration says: the test tools of Home Assistant log the kept data too.
    said = [r.getMessage() for r in caplog.records if r.name.startswith(INTEGRATION)]
    assert any("PRG" in one for one in said)
    assert not any("F/2/2026" in one for one in said)
    assert hass.states.get(f"{ACCOUNT}last_bill").state == "unknown"
    assert hass.states.get(f"{ACCOUNT}to_pay").state == "600.0", "still to pay"
