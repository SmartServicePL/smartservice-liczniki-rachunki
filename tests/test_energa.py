"""Energa24 and Mój Licznik: the three cases of the wizard (linked with ORLEN ID, its
own account, none), the sessions kept every 5 minutes, and the energy by hour."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant import config_entries
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.smartservice_liczniki import const
from custom_components.smartservice_liczniki.const import (
    CONF_ORLEN_ID,
    CONF_PROVIDER,
    DOMAIN,
    ZONE,
)
from custom_components.smartservice_liczniki.energa.mojlicznik import chart_hours

from .fake_energa import (
    E24_CODE,
    E24_PASSWORD,
    E24_USER,
    ML_PASSWORD,
    ML_USER,
    FakeEnerga24,
    FakeMojLicznik,
)
from .fake_orlen import CODE, PASSWORD, USERNAME, FakeOrlen

GAS = {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}


async def step(hass: HomeAssistant, result: dict[str, Any], value: Any) -> dict[str, Any]:
    payload = {"next_step_id": value} if isinstance(value, str) else value
    return await hass.config_entries.flow.async_configure(result["flow_id"], payload)


async def wizard(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["menu_options"] == ["orlen", "orlen_konto", "pomin_orlen"]
    return result


async def after_gas(hass: HomeAssistant) -> dict[str, Any]:
    result = await step(hass, await wizard(hass), "orlen")
    result = await step(hass, result, GAS)
    assert result["step_id"] == "kod"
    return await step(hass, result, {"kod": CODE})


def refused(result: dict[str, Any], step_id: str, why: str) -> None:
    """A failed login: the menu of the step again, with why and with the way to skip it."""

    assert (result["type"], result["step_id"]) == (FlowResultType.MENU, step_id)
    assert f"pomin_{step_id}" in result["menu_options"]
    reason = result["description_placeholders"]["przyczyna"]
    assert reason and why in reason


def suggested(result: dict[str, Any]) -> str:
    [username, _password] = result["data_schema"].schema
    return username.description["suggested_value"]


def entries(hass: HomeAssistant) -> dict[str, Any]:
    return {e.data[CONF_PROVIDER]: e for e in hass.config_entries.async_entries(DOMAIN)}


# -- the three cases of Energa24 ------------------------------------------------------


async def test_linked_with_orlen_id_needs_no_second_login(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    result = await after_gas(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "energa24_polaczone"
    assert result["description_placeholders"] == {"username": USERNAME}
    result = await step(hass, result, "energa24_dodaj")
    assert result["step_id"] == "mojlicznik"
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    found = entries(hass)
    assert set(found) == {"orlen", "energa24"}
    assert found["energa24"].data[CONF_ORLEN_ID] is True
    assert found["energa24"].data[CONF_PASSWORD] == ""  # nothing to keep: the SSO did it
    assert found["energa24"].title == "Energa24 – rachunki za prąd"
    # One login, one SMS: Energa24 came through the single sign-on of the gas login.
    assert orlen.password_posts == 1
    assert orlen.sms_sent == 1
    assert energa24.password_posts == 0
    assert energa24.broker_starts == 1
    state = hass.states.get("sensor.energa24_rachunki_0001_to_pay")
    assert state is not None and float(state.state) == 245.10
    assert hass.states.get("sensor.energa24_rachunki_0001_last_bill").attributes["stan"] == (
        "do zapłaty"
    )


async def test_separate_account_says_why_and_logs_in(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    energa24.orlen_linked = False
    hass.config.language = "pl"
    result = await after_gas(hass)
    assert result["step_id"] == "energa24"
    assert result["menu_options"] == ["energa24_konto", "energa24_oid", "pomin_energa24"]
    assert "nie jest połączone z ORLEN ID" in result["description_placeholders"]["przyczyna"]
    # The page of linking accounts was shown and never filled in (the fake asserts it).
    assert energa24.first_broker_pages == 1
    result = await step(hass, result, "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: "zle"})
    refused(result, "energa24", "Energa24 nie przyjęła")
    # The e-mail is kept for the next try, for this way of the login only.
    result = await step(hass, result, "energa24_konto")
    assert suggested(result) == E24_USER
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: E24_PASSWORD})
    assert result["step_id"] == "mojlicznik"
    result = await step(hass, result, "pomin_mojlicznik")
    await hass.async_block_till_done()
    found = entries(hass)
    assert found["energa24"].data[CONF_ORLEN_ID] is False
    assert found["energa24"].data[CONF_USERNAME] == E24_USER
    assert hass.states.get("sensor.energa24_rachunki_0001_do_zaplaty") is not None


async def test_no_energa24_is_skipped(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    energa24.orlen_linked = False
    result = await after_gas(hass)
    result = await step(hass, result, "pomin_energa24")
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert set(entries(hass)) == {"orlen"}
    assert energa24.password_posts == 0


async def test_no_mojlicznik_account_shows_how_to_create_one(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    energa24.orlen_linked = False
    result = await after_gas(hass)
    result = await step(hass, result, "pomin_energa24")
    assert result["menu_options"] == [
        "mojlicznik_login", "mojlicznik_bez_konta", "pomin_mojlicznik"
    ]
    result = await step(hass, result, "mojlicznik_bez_konta")
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "mojlicznik_bez_konta"
    assert result["menu_options"] == ["mojlicznik_login", "pomin_mojlicznik"]
    # "Pomiń - dodam później": the wizard ends with the gas only.
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert set(entries(hass)) == {"orlen"}


async def test_after_the_instruction_the_usual_mojlicznik_login(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    energa24.orlen_linked = False
    result = await after_gas(hass)
    result = await step(hass, result, "pomin_energa24")
    result = await step(hass, result, "mojlicznik_bez_konta")
    result = await step(hass, result, "mojlicznik_login")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mojlicznik_login"
    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_orlen_id_login_for_energa24_with_sms(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    """No gas, Energa24 with ORLEN ID: password and SMS of ORLEN ID through Energa24."""

    result = await step(hass, await wizard(hass), "pomin_orlen")
    assert result["step_id"] == "energa24"
    assert result["description_placeholders"] == {"przyczyna": ""}
    result = await step(hass, result, "energa24_oid")
    result = await step(hass, result, GAS)
    assert result["step_id"] == "energa24_kod"
    result = await step(hass, result, {"kod": CODE})
    assert result["step_id"] == "mojlicznik"
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ORLEN_ID] is True
    assert orlen.sms_sent == 1 and orlen.other_service_logins == 1


async def test_native_account_with_a_code(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    energa24.native_code = True
    result = await step(hass, await wizard(hass), "pomin_orlen")
    result = await step(hass, result, "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: E24_PASSWORD})
    assert result["step_id"] == "energa24_kod"
    result = await step(hass, result, {"kod": "000000"})
    assert result["errors"] == {"base": "invalid_code"}
    result = await step(hass, result, {"kod": E24_CODE})
    assert result["step_id"] == "mojlicznik"


async def test_a_failed_energa24_login_can_be_skipped_and_the_gas_stays(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    """The password, and the connection lost after the code: the menu again, with why."""

    energa24.orlen_linked = False
    energa24.native_code = True
    result = await step(hass, await after_gas(hass), "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: "zle"})
    refused(result, "energa24", "refused the e-mail or the password")
    result = await step(hass, result, "energa24_oid")
    assert suggested(result) == USERNAME, "the other way keeps its own e-mail"
    result = await step(hass, result, {CONF_USERNAME: USERNAME, CONF_PASSWORD: "zle"})
    refused(result, "energa24", "refused the e-mail or the password")
    result = await step(hass, result, "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: E24_PASSWORD})
    assert result["step_id"] == "energa24_kod"
    energa24.offline = True
    result = await step(hass, result, {"kod": E24_CODE})
    refused(result, "energa24", "No connection to Energa24")
    result = await step(hass, result, "pomin_energa24")
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert set(entries(hass)) == {"orlen"}


async def test_nothing_chosen(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24
) -> None:
    result = await step(hass, await wizard(hass), "pomin_orlen")
    result = await step(hass, result, "pomin_energa24")
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "nothing_chosen"


# -- Mój Licznik -----------------------------------------------------------------------


async def meter_only(hass: HomeAssistant, password: str = ML_PASSWORD) -> dict[str, Any]:
    result = await step(hass, await wizard(hass), "pomin_orlen")
    result = await step(hass, result, "pomin_energa24")
    assert result["step_id"] == "mojlicznik"
    result = await step(hass, result, "mojlicznik_login")
    return await step(hass, result, {CONF_USERNAME: ML_USER, CONF_PASSWORD: password})


async def test_meter_with_the_api(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24, mojlicznik: FakeMojLicznik
) -> None:
    result = await meter_only(hass, "zle")
    refused(result, "mojlicznik", "refused the e-mail or the password")
    result = await step(hass, result, "mojlicznik_login")
    result = await step(hass, result, {CONF_USERNAME: ML_USER, CONF_PASSWORD: ML_PASSWORD})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Mój Licznik – prąd"
    await hass.async_block_till_done()
    # One login: the session of the wizard went on into the entry.
    assert mojlicznik.logins == 1
    # The password never in an address.
    assert not any("haslo" in q or "password" in q for q in mojlicznik.seen_queries)
    yesterday = datetime.now(ZONE).date() - timedelta(days=1)
    plus = hass.states.get("sensor.licznik_pradu_0001_from_the_grid_yesterday")
    assert plus is not None
    expected = round(sum(0.3 + 0.01 * h for h in range(24)), 2)
    assert abs(float(plus.state) - expected) < 0.05  # a day of 23/25 hours differs a bit
    days = plus.attributes["dni"]
    assert days[-1]["data"] == yesterday.isoformat()
    assert days[-1]["oddanie"] == 2.5
    total = hass.states.get("sensor.licznik_pradu_0001_meter_reading_from_the_grid")
    assert float(total.state) == 11420.5
    # The first pass reads the last week, A+ and A- (the meter gives energy back).
    assert len(mojlicznik.chart_calls) == 14


async def test_meter_falls_back_to_the_form(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24, mojlicznik: FakeMojLicznik
) -> None:
    mojlicznik.api_takes_post = False
    result = await meter_only(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    coordinator = entries(hass)["mojlicznik"].runtime_data
    assert coordinator.account.mode == "www"
    assert hass.states.get("sensor.licznik_pradu_0001_from_the_grid_yesterday") is not None
    assert not any("password" in q for q in mojlicznik.seen_queries)


async def test_meter_captcha_is_never_answered(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24, mojlicznik: FakeMojLicznik
) -> None:
    mojlicznik.api_takes_post = False
    mojlicznik.captcha = "www"
    result = await meter_only(hass)
    refused(result, "mojlicznik", "captcha")
    assert mojlicznik.password_posts == 0
    mojlicznik.api_takes_post, mojlicznik.captcha = True, "api"
    result = await step(hass, result, "mojlicznik_login")
    result = await step(hass, result, {CONF_USERNAME: ML_USER, CONF_PASSWORD: ML_PASSWORD})
    refused(result, "mojlicznik", "captcha")


async def test_a_failed_meter_login_can_be_skipped_and_the_gas_stays(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    mojlicznik: FakeMojLicznik,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A form has no way out: the failure shows the menu of the step again, with why."""

    monkeypatch.setattr(const, "MOJLICZNIK_LOGIN_RETRY_PAUSES", (0.0, 0.0))
    energa24.orlen_linked = False
    hass.config.language = "pl"
    result = await step(hass, await after_gas(hass), "pomin_energa24")
    assert result["description_placeholders"] == {"przyczyna": ""}
    result = await step(hass, result, "mojlicznik_login")
    mojlicznik.cuts = {"POST UserLogin": 100}
    result = await step(hass, result, {CONF_USERNAME: ML_USER, CONF_PASSWORD: ML_PASSWORD})
    refused(result, "mojlicznik", "Brak połączenia z Mój Licznik. Spróbuj za chwilę.")
    # The e-mail is kept for the next try.
    result = await step(hass, result, "mojlicznik_login")
    assert suggested(result) == ML_USER
    result = await step(hass, result, {CONF_USERNAME: ML_USER, CONF_PASSWORD: ML_PASSWORD})
    result = await step(hass, result, "pomin_mojlicznik")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert set(entries(hass)) == {"orlen"}


def test_hours_of_days_with_23_and_25_hours() -> None:
    spring, autumn = date(2026, 3, 29), date(2026, 10, 25)
    for day, hours in ((spring, 23), (autumn, 25)):
        points = [{"zones": [1.0, None]} for _ in range(hours)]
        out, whole = chart_hours(points, day, ZONE)
        assert len(out) == hours and whole
        assert min(out).astimezone(ZONE).hour == 0
    # A finished day without its last hours is not whole; null hours are not zero.
    out, whole = chart_hours([{"zones": [None]}] + [{"zones": [0.5]}] * 20, date(2026, 12, 1), ZONE)
    assert len(out) == 20 and not whole


# -- the sessions ------------------------------------------------------------------------


async def five_minutes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, entry: Any, n: int = 1
) -> None:
    """The next passes of the coordinator, 5 minutes apart (as in test_sesja)."""

    for _ in range(n):
        freezer.tick(timedelta(minutes=5))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()


async def test_energa24_refresh_every_5_minutes_and_a_new_login_once_an_hour(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    result = await step(hass, await wizard(hass), "pomin_orlen")
    result = await step(hass, result, "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: E24_PASSWORD})
    await step(hass, result, "pomin_mojlicznik")
    await hass.async_block_till_done()
    entry = entries(hass)["energa24"]
    dashboards = energa24.dashboard_calls
    await five_minutes(hass, freezer, entry, 6)
    # Six refreshes of the token in 30 minutes, no data downloaded meanwhile.
    assert energa24.refreshes == 6
    assert energa24.dashboard_calls == dashboards
    # Energa24 ends the session: one new login with the saved password, no repair.
    energa24.end_session()
    await five_minutes(hass, freezer, entry)
    assert energa24.password_posts == 2
    assert entry.runtime_data.stopped is None
    # Again within the hour: no second login; the person gets the repair.
    energa24.end_session()
    await five_minutes(hass, freezer, entry)
    assert energa24.password_posts == 2
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_relogin_energa24")
    assert issue is not None and issue.is_fixable


async def test_energa24_password_changed_names_the_cause(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    result = await step(hass, await wizard(hass), "pomin_orlen")
    result = await step(hass, result, "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: E24_PASSWORD})
    await step(hass, result, "pomin_mojlicznik")
    await hass.async_block_till_done()
    hass.config.language = "pl"
    entry = entries(hass)["energa24"]
    # The password was changed at Energa24 (the saved one is now the old one).
    energa24.password = "nowe-haslo"
    energa24.end_session()
    await five_minutes(hass, freezer, entry)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_relogin_energa24")
    assert issue is not None
    assert issue.translation_placeholders["przyczyna"].startswith(
        "Energa24 nie przyjęła zapisanego hasła"
    )


async def test_linked_energa24_comes_back_through_orlen_id(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    result = await after_gas(hass)
    result = await step(hass, result, "energa24_dodaj")
    await step(hass, result, "pomin_mojlicznik")
    await hass.async_block_till_done()
    entry = entries(hass)["energa24"]
    # The session of Energa24 ends, the single sign-on of ORLEN ID still lives.
    energa24.end_session()
    await five_minutes(hass, freezer, entry)
    assert entry.runtime_data.stopped is None
    assert energa24.broker_starts == 2 and orlen.password_posts == 1
    # Both end: no password is ever sent in the background, the person gets the repair.
    energa24.end_session()
    orlen.end_sso()
    freezer.tick(timedelta(hours=1))
    await five_minutes(hass, freezer, entry)
    assert orlen.password_posts == 1
    issue_id = f"{entry.entry_id}_relogin_energa24_oid"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
    # The repair: the password of ORLEN ID, then the SMS code.
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    flow = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    assert flow["step_id"] == "haslo"
    flow = await manager.async_configure(flow["flow_id"], {"password": PASSWORD})
    assert flow["step_id"] == "kod"
    flow = await manager.async_configure(flow["flow_id"], {"kod": CODE})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert entry.runtime_data.stopped is None


async def test_meter_session_comes_back_with_the_saved_password(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    mojlicznik: FakeMojLicznik,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    hass.config.language = "pl"
    await meter_only(hass)
    await hass.async_block_till_done()
    entry = entries(hass)["mojlicznik"]
    calls = len(mojlicznik.chart_calls)
    await five_minutes(hass, freezer, entry, 3)
    assert mojlicznik.status_calls >= 3 and len(mojlicznik.chart_calls) == calls
    mojlicznik.end_sessions()
    await five_minutes(hass, freezer, entry)
    assert mojlicznik.logins == 2 and entry.runtime_data.stopped is None
    # The password was changed at Mój Licznik: the repair with the cause.
    mojlicznik.password = "nowe-haslo"
    mojlicznik.end_sessions()
    freezer.tick(timedelta(hours=1))
    await five_minutes(hass, freezer, entry)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_relogin_mojlicznik")
    assert issue is not None
    assert issue.translation_placeholders["przyczyna"].startswith(
        "Mój Licznik nie przyjął zapisanego hasła"
    )


async def test_meter_maintenance_is_named(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    mojlicznik: FakeMojLicznik,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    await meter_only(hass)
    await hass.async_block_till_done()
    entry = entries(hass)["mojlicznik"]
    mojlicznik.maintenance = True
    await five_minutes(hass, freezer, entry)
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, f"{entry.entry_id}_ml_maintenance") is not None
    mojlicznik.maintenance = False
    await five_minutes(hass, freezer, entry)
    assert registry.async_get_issue(DOMAIN, f"{entry.entry_id}_ml_maintenance") is None


async def test_meter_history_grows_in_small_packs(
    hass: HomeAssistant,
    orlen: FakeOrlen,
    energa24: FakeEnerga24,
    mojlicznik: FakeMojLicznik,
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))
    mojlicznik.exports = False
    mojlicznik.first_day = date(2026, 11, 10)
    await meter_only(hass)
    await hass.async_block_till_done()
    entry = entries(hass)["mojlicznik"]
    assert len(mojlicznik.chart_calls) == 7
    # The next nights: the last 3 days again and 14 older days, until the meter's start.
    for _night in range(3):
        mojlicznik.chart_calls.clear()
        entry.runtime_data.request_full_refresh()
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    point = entry.runtime_data.data.meters[0]
    assert point.floor is not None and point.floor < date(2026, 11, 10)
    first = min(point.plus).astimezone(ZONE).date()
    assert first == date(2026, 11, 10)
    assert len(mojlicznik.chart_calls) <= 3 + 14
