"""The account: all pages, silent logins, the session kept between restarts."""

from __future__ import annotations

from datetime import date

import aiohttp
import pytest

from custom_components.smartservice_liczniki.const import ZONE
from custom_components.smartservice_liczniki.orlen import ebok
from custom_components.smartservice_liczniki.orlen.account import OrlenAccount
from custom_components.smartservice_liczniki.orlen.errors import CodeRequired

from .fake_orlen import PASSWORD, USERNAME, FakeOrlen, reading

DEVICE = "b" * 32


def account(http: aiohttp.ClientSession, orlen: FakeOrlen) -> OrlenAccount:
    return OrlenAccount(http, orlen.base, DEVICE, USERNAME, PASSWORD, ZONE)


def session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))


async def test_all_pages_of_readings(orlen: FakeOrlen, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ebok, "READINGS_PAGE_SIZE", 2)
    orlen.trusted_devices.add(DEVICE)
    async with session() as http:
        data = await account(http, orlen).fetch_all()
    meter = data.meters[0]
    assert [r.day for r in meter.readings] == [
        date(2026, 6, 2), date(2026, 8, 3), date(2026, 10, 5), date(2026, 11, 4), date(2026, 12, 2)
    ]
    assert [r.real for r in meter.readings] == [True, False, True, True, True]
    assert meter.latest().value == 1300.0
    assert len(data.invoices) == 2
    assert data.invoices[1].paid is False and data.invoices[1].to_pay == 600.0


async def test_utc_reading_lands_on_the_local_day(orlen: FakeOrlen) -> None:
    orlen.trusted_devices.add(DEVICE)
    row = reading("2026-12-01", 1310.0, 10.0)
    row.pop("ReadingDateLocal")
    row["ReadingDateUtc"] = "2026-11-30T23:00:00Z"
    orlen.readings.append(row)
    async with session() as http:
        data = await account(http, orlen).fetch_all()
    assert data.meters[0].readings[-1].day == date(2026, 12, 2)
    assert date(2026, 12, 1) in [r.day for r in data.meters[0].readings]


async def test_refused_token_uses_the_living_session(orlen: FakeOrlen) -> None:
    orlen.trusted_devices.add(DEVICE)
    async with session() as http:
        acc = account(http, orlen)
        await acc.fetch_all()
        posts = orlen.password_posts
        orlen.expire_tokens()
        await acc.keep_alive()
    assert orlen.password_posts == posts  # no password: the single sign-on session lives
    assert acc.measurement.token_rejections == 1
    assert acc.measurement.longest_token_seconds is not None
    assert acc.measurement.silent_logins == 2


async def test_ended_session_and_trusted_device_use_the_password(orlen: FakeOrlen) -> None:
    orlen.trusted_devices.add(DEVICE)
    async with session() as http:
        acc = account(http, orlen)
        await acc.fetch_all()
        orlen.expire_tokens()
        orlen.end_sso()
        http.cookie_jar.clear(lambda morsel: morsel.key == "KEYCLOAK_IDENTITY")
        await acc.keep_alive()
    assert orlen.password_posts == 2
    assert orlen.sms_sent == 0


async def test_sms_asked_goes_to_the_person(orlen: FakeOrlen) -> None:
    async with session() as http:
        with pytest.raises(CodeRequired):
            await account(http, orlen).keep_alive()
    assert orlen.password_posts == 1  # one try, never a loop


async def test_state_survives_a_restart(orlen: FakeOrlen) -> None:
    orlen.trusted_devices.add(DEVICE)
    async with session() as http:
        first = account(http, orlen)
        await first.fetch_all()
        state = first.export_state()
    assert "haslo" not in str(state) and PASSWORD not in str(state)
    inits = orlen.init_logins
    async with session() as http:
        second = account(http, orlen)
        second.import_state(state)
        await second.keep_alive()
        assert orlen.init_logins == inits  # the token went on, no login at all
        orlen.expire_tokens()
        await second.keep_alive()
    assert orlen.password_posts == 1  # the restored cookies kept the single sign-on session
