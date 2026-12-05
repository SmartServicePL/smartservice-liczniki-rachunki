"""Setup, entities, statistics, keep-alive and the named failures."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from homeassistant.components.recorder.statistics import get_last_statistics
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.smartservice_liczniki.const import DOMAIN

from .fake_orlen import FakeOrlen

PREFIX = "sensor.gazomierz_0001_"
ACCOUNT = "sensor.orlen_rachunki_za_gaz_"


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


async def test_keep_alive_is_one_light_call(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    coordinator = loaded.runtime_data
    assert coordinator.update_interval == timedelta(minutes=45)
    calls = orlen.api_calls
    await loaded.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert orlen.api_calls == calls + 1
    # After 6 hours the next tick downloads everything again.
    coordinator.data.fetched_at -= timedelta(hours=6)
    await coordinator.async_refresh()
    assert orlen.api_calls == calls + 4  # meters, readings, invoices


async def test_refused_token_logs_in_silently(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    await loaded.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert loaded.runtime_data.last_update_success
    assert loaded.runtime_data.account.measurement.token_rejections == 1


async def test_sms_needed_starts_reauthentication(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    orlen.end_sso()
    orlen.trusted_devices.clear()
    await loaded.runtime_data.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
    assert orlen.password_posts == 2  # one silent try, never a loop


async def test_changed_page_is_a_repair_issue(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    orlen.end_sso()
    orlen.login_page_changed = True
    await loaded.runtime_data.async_refresh()
    await hass.async_block_till_done()
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, f"{loaded.entry_id}_page_changed") is not None
    orlen.login_page_changed = False
    await loaded.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, f"{loaded.entry_id}_page_changed") is None


async def test_unload(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert loaded.state is ConfigEntryState.NOT_LOADED


async def test_restart_keeps_the_session(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    from .conftest import entry_for

    entry = entry_for()
    orlen.trusted_devices.add(entry.data["device_id"])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert orlen.init_logins == 1
