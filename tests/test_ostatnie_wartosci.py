"""Data that come once a day do not vanish with one call without an answer: the last values
stay (also after a restart) until the supplier needs a new login of the person."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from custom_components.smartservice_liczniki import const

from .conftest import entry_for, wizard_login
from .fake_energa import E24_PASSWORD, E24_USER, FakeEnerga24, FakeMojLicznik
from .fake_orlen import FakeOrlen
from .test_energa import entries, five_minutes, meter_only, step, wizard

START = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
CUT = 10**6


@pytest.fixture(autouse=True)
def short_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "MOJLICZNIK_RETRY_PAUSES", (0.0, 0.0, 0.0))
    monkeypatch.setattr(const, "MOJLICZNIK_LOGIN_RETRY_PAUSES", (0.0, 0.0))


def shown(hass: HomeAssistant, entry: Any) -> dict[str, tuple[str, Any]]:
    """Every entity of the entry: its state and when its data were downentry."""

    out = {}
    for one in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        state = hass.states.get(one.entity_id)
        assert state is not None
        out[one.entity_id] = (state.state, state.attributes.get("pobrano"))
    return out


def issues(hass: HomeAssistant) -> list[str]:
    return [key for domain, key in ir.async_get(hass).issues if domain == const.DOMAIN]


async def gas(hass: HomeAssistant, orlen: FakeOrlen, freezer: FrozenDateTimeFactory) -> Any:
    """The gas account after the wizard, by day (far from the nightly download)."""

    freezer.move_to(START)
    entry = entry_for()
    await wizard_login(hass, orlen, entry)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def survives(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, entry: Any, cut: Callable[[bool], None]
) -> None:
    before = shown(hass, entry)
    assert before and "unavailable" not in {state for state, _ in before.values()}
    sensors = {k: when for k, (_, when) in before.items() if k.startswith("sensor.")}
    assert set(sensors.values()) == {entry.runtime_data.data.fetched_at.isoformat()}
    cut(True)
    await five_minutes(hass, freezer, entry)
    assert not entry.runtime_data.last_update_success
    assert shown(hass, entry) == before, "one connection cut"
    await five_minutes(hass, freezer, entry, 3)
    assert entry.runtime_data.update_interval > timedelta(minutes=5), "the pause grows"
    assert shown(hass, entry) == before, "four in a row"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert shown(hass, entry) == before, "a restart without a connection"
    cut(False)
    await five_minutes(hass, freezer, entry)
    assert entry.runtime_data.last_update_success and shown(hass, entry) == before
    assert issues(hass) == []


async def test_mojlicznik_keeps_the_last_values(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24,
    mojlicznik: FakeMojLicznik, freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to(START)
    await meter_only(hass)
    await hass.async_block_till_done()
    entry = entries(hass)["mojlicznik"]
    assert len(shown(hass, entry)) == 5

    def cut(on: bool) -> None:
        mojlicznik.cuts = {"GET SessionStatus": CUT, "POST UserLogin": CUT} if on else {}

    await survives(hass, freezer, entry, cut)


async def test_energa24_keeps_the_last_values(
    hass: HomeAssistant, orlen: FakeOrlen, energa24: FakeEnerga24, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to(START)
    result = await step(hass, await wizard(hass), "pomin_orlen")
    result = await step(hass, result, "energa24_konto")
    result = await step(hass, result, {CONF_USERNAME: E24_USER, CONF_PASSWORD: E24_PASSWORD})
    await step(hass, result, "pomin_mojlicznik")
    await hass.async_block_till_done()
    await survives(
        hass, freezer, entries(hass)["energa24"], lambda on: setattr(energa24, "offline", on)
    )


async def test_orlen_keeps_the_last_values(
    hass: HomeAssistant, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    entry = await gas(hass, orlen, freezer)
    await survives(hass, freezer, entry, lambda on: setattr(orlen, "offline", on))


async def test_a_needed_login_is_shown_also_after_failed_calls(
    hass: HomeAssistant, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    entry = await gas(hass, orlen, freezer)
    orlen.offline = True
    await five_minutes(hass, freezer, entry, 2)
    orlen.offline = False
    orlen.expire_tokens()
    await five_minutes(hass, freezer, entry)
    assert {state for state, _ in shown(hass, entry).values()} == {"unavailable"}
    assert issues(hass) == [f"{entry.entry_id}_relogin"]


async def test_a_cut_right_after_a_new_login_keeps_the_data(
    hass: HomeAssistant, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    entry = await gas(hass, orlen, freezer)
    before = shown(hass, entry)
    await wizard_login(hass, orlen, entry)
    orlen.offline = True
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert shown(hass, entry) == before
    # The full download of the new login comes an hour later, by itself.
    orlen.offline = False
    calls = orlen.ppg_calls
    orlen.keep_tokens()
    await five_minutes(hass, freezer, entry)
    assert orlen.ppg_calls == calls
    freezer.tick(timedelta(hours=1))
    orlen.keep_tokens()
    await five_minutes(hass, freezer, entry)
    assert orlen.ppg_calls == calls + 1
