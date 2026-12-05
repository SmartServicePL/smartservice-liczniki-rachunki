"""The session of Orlen never lapses: simulated time on the simulated Orlen.

A new login always needs the person's SMS code, so the integration keeps the token
alive (one light call every 5 minutes) and never logs in by itself. These tests move
the clock: network breaks, restarts, the daily download at the home's minute.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.smartservice_liczniki.const import DOMAIN, ZONE
from custom_components.smartservice_liczniki.coordinator import OrlenCoordinator, night_minute

from .conftest import entry_for, wizard_login
from .fake_orlen import FakeOrlen

# A day-time start, far from the night window of any home.
START = datetime(2026, 12, 7, 12, 0, tzinfo=ZONE)


async def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, c: OrlenCoordinator) -> None:
    """The next refresh after the pause the coordinator chose."""

    assert c.update_interval is not None
    freezer.tick(c.update_interval)
    await c.async_refresh()
    await hass.async_block_till_done()


@pytest.fixture
async def started(
    hass: HomeAssistant, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> MockConfigEntry:
    freezer.move_to(START)
    entry = entry_for()
    await wizard_login(hass, orlen, entry)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def jump(
    c: OrlenCoordinator, orlen: FakeOrlen, freezer: FrozenDateTimeFactory, moment: datetime
) -> None:
    """Straight to this moment, as if the light calls had gone on meanwhile; one refresh."""

    freezer.move_to(moment)
    orlen.keep_tokens()
    await c.async_refresh()


def relogin_issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{entry.entry_id}_relogin")


async def test_light_call_every_five_minutes_for_a_day(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    c = started.runtime_data
    assert c.update_interval == timedelta(minutes=5)
    renewals, calls = orlen.renewals, orlen.api_calls
    for _ in range(12 * 24):
        await tick(hass, freezer, c)
    # 288 light calls a day (12 an hour) plus one full download (3 calls) at night.
    assert orlen.renewals - renewals == 12 * 24 - 1
    assert orlen.api_calls - calls == 12 * 24 - 1 + 3
    assert relogin_issue(hass, started) is None
    assert orlen.init_logins == 1, "the person's login only, never one of ours"
    request, answer = orlen.renew_sizes[-1]
    assert request < 600 and answer < 400, orlen.renew_sizes[-1]
    print(f"\nPOMIAR podtrzymanie: zapytanie {request} B, odpowiedz {answer} B")


async def test_daily_download_at_the_homes_minute(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    c = started.runtime_data
    minute = night_minute(started.entry_id)
    assert 0 <= minute < 240
    slot = c.slot(START.date() + timedelta(days=1))
    assert slot.hour in (1, 2, 3, 4)
    assert night_minute(started.entry_id) == minute, "the same minute every day"
    assert len({night_minute(f"wpis{i}") for i in range(50)}) > 30, "homes differ"
    fetched = c.data.fetched_at
    await jump(c, orlen, freezer, slot - timedelta(minutes=1))
    assert c.data.fetched_at == fetched, "before the minute: only the light call"
    await jump(c, orlen, freezer, slot + timedelta(minutes=1))
    assert c.data.fetched_at > fetched, "the full download at the home's minute"
    fetched = c.data.fetched_at
    freezer.tick(timedelta(minutes=5))
    await c.async_refresh()
    assert c.data.fetched_at == fetched, "once a day"


async def test_failed_daily_download_tried_three_more_times(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    c = started.runtime_data
    slot = c.slot(START.date() + timedelta(days=1))
    fetched = c.data.fetched_at
    orlen.fail_full = True
    tries = orlen.ppg_calls
    await jump(c, orlen, freezer, slot)
    assert orlen.ppg_calls == tries + 1
    renewals = orlen.renewals
    await jump(c, orlen, freezer, slot + timedelta(minutes=5))
    assert orlen.renewals == renewals + 1, "the light call goes on"
    assert orlen.ppg_calls == tries + 1, "the next try not before an hour"
    for hour in (1, 2, 3):
        await jump(c, orlen, freezer, slot + timedelta(hours=hour, seconds=1))
    assert orlen.ppg_calls == tries + 4
    await jump(c, orlen, freezer, slot + timedelta(hours=4, minutes=5))
    orlen.fail_full = False
    await jump(c, orlen, freezer, slot + timedelta(hours=6))
    assert orlen.ppg_calls == tries + 4 and c.data.fetched_at == fetched, "no fifth try"
    assert relogin_issue(hass, started) is None
    await jump(c, orlen, freezer, c.slot(slot.date() + timedelta(days=1)))
    assert c.data.fetched_at > fetched, "the next night downloads again"


async def test_pauses_after_errors_grow_to_30_minutes(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    c = started.runtime_data
    c.account.ebok.token_expires = None  # the growth itself, without the expiry's limit
    orlen.offline = True
    pauses = []
    for _ in range(6):
        await tick(hass, freezer, c)
        pauses.append(int(c.update_interval.total_seconds() // 60))
    assert pauses == [5, 5, 10, 20, 30, 30]


async def test_lockout_waits_five_minutes(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    c = started.runtime_data
    orlen.locked = True
    await tick(hass, freezer, c)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{started.entry_id}_locked")
    assert issue is not None and not issue.is_fixable
    assert c.update_interval == timedelta(minutes=5)
    orlen.locked = False
    await tick(hass, freezer, c)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{started.entry_id}_locked") is None
    assert relogin_issue(hass, started) is None


async def break_of(
    hass: HomeAssistant, entry: MockConfigEntry, orlen: FakeOrlen,
    freezer: FrozenDateTimeFactory, minutes: int,
) -> bool:
    """A network break of this many minutes; True when the session lived through it."""

    c = entry.runtime_data
    end = datetime.now(ZONE) + timedelta(minutes=minutes)
    orlen.offline = True
    while datetime.now(ZONE) + c.update_interval < end:
        await tick(hass, freezer, c)
    orlen.offline = False
    await tick(hass, freezer, c)
    return c.last_update_success and relogin_issue(hass, entry) is None


async def test_network_break_of_30_minutes_is_survived(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    assert await break_of(hass, started, orlen, freezer, 30)
    assert orlen.init_logins == 1


async def test_network_break_of_2_hours_ends_in_the_login_repair(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    assert not await break_of(hass, started, orlen, freezer, 120)
    issue = relogin_issue(hass, started)
    assert issue is not None and issue.is_fixable  # the reason and „Zaloguj ponownie”
    assert issue.translation_placeholders["przyczyna"].startswith("The internet or Orlen")
    assert orlen.init_logins == 1 and orlen.password_posts == 1, "no login of ours"
    calls = orlen.api_calls
    for _ in range(3):
        await tick(hass, freezer, started.runtime_data)
    assert orlen.api_calls == calls, "nothing calls Orlen until the person logs in"


@pytest.mark.parametrize(("minutes", "lives"), [(45, True), (55, True), (65, False)])
async def test_longest_break_the_session_lives_through(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen,
    freezer: FrozenDateTimeFactory, minutes: int, lives: bool,
) -> None:
    # The last try comes a minute before the token's reported expiry.
    assert await break_of(hass, started, orlen, freezer, minutes) is lives


async def test_token_expiry_is_the_login_repair_at_once(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    orlen.expire_tokens()
    await tick(hass, freezer, started.runtime_data)
    issue = relogin_issue(hass, started)
    assert issue is not None and issue.translation_placeholders["przyczyna"] == ""
    assert started.runtime_data.stopped == "relogin"
    assert orlen.init_logins == 1


async def test_ended_single_sign_on_does_not_end_the_token(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    orlen.end_sso()
    for _ in range(3):
        await tick(hass, freezer, started.runtime_data)
    assert started.runtime_data.last_update_success
    assert relogin_issue(hass, started) is None


async def test_restart_renews_at_once_without_a_full_download(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    fetched = started.runtime_data.data.fetched_at
    calls, renewals = orlen.api_calls, orlen.renewals
    freezer.tick(timedelta(minutes=3))
    # A restart of Home Assistant or an update of the integration: the entry stops
    # and starts again.
    assert await hass.config_entries.async_reload(started.entry_id)
    await hass.async_block_till_done()
    c = started.runtime_data
    assert started.state is ConfigEntryState.LOADED
    assert (orlen.api_calls, orlen.renewals) == (calls + 1, renewals + 1), "one light call"
    assert c.data.fetched_at == fetched, "the kept data, no full download"
    assert hass.states.get("sensor.gazomierz_0001_meter_reading").state == "1300.0"
    assert orlen.init_logins == 1


async def test_restart_after_a_long_stop_names_the_login(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    assert await hass.config_entries.async_unload(started.entry_id)
    freezer.tick(timedelta(hours=2))
    assert await hass.config_entries.async_setup(started.entry_id)
    await hass.async_block_till_done()
    issue = relogin_issue(hass, started)
    assert issue is not None
    assert issue.translation_placeholders["przyczyna"].startswith("Home Assistant was off")
    assert orlen.init_logins == 1
    # The last data stay, marked as not current.
    assert hass.states.get("sensor.gazomierz_0001_meter_reading").state == "unavailable"


async def test_state_written_when_home_assistant_stops(
    hass: HomeAssistant, started: MockConfigEntry, hass_storage: dict
) -> None:
    key = f"{DOMAIN}.{started.entry_id}"
    hass_storage.pop(key, None)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    saved = hass_storage[key]["data"]
    assert saved["token"] and saved["data"]["meters"]
    assert "haslo" not in str(saved)


async def test_polish_cause_in_the_repair_text(
    hass: HomeAssistant, started: MockConfigEntry, orlen: FakeOrlen, freezer: FrozenDateTimeFactory
) -> None:
    hass.config.language = "pl"
    assert not await break_of(hass, started, orlen, freezer, 120)
    issue = relogin_issue(hass, started)
    assert issue.translation_placeholders["przyczyna"] == (
        "Internet albo Orlen nie odpowiadał dłużej niż godzinę – "
    )
