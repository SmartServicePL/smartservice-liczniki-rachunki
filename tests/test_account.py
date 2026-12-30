"""The account: all pages, never a login of its own, the session kept between restarts."""

from __future__ import annotations

from datetime import date

import aiohttp
import pytest

from custom_components.smartservice_liczniki.const import ZONE
from custom_components.smartservice_liczniki.cookies import BrowserCookieJar
from custom_components.smartservice_liczniki.orlen import ebok
from custom_components.smartservice_liczniki.orlen.account import OrlenAccount
from custom_components.smartservice_liczniki.orlen.errors import TokenRejected
from custom_components.smartservice_liczniki.orlen.models import (
    data_from_store,
    data_to_store,
)

from .conftest import logged_in
from .fake_orlen import PASSWORD, USERNAME, FakeOrlen, reading

DEVICE = "b" * 32


def account(http: aiohttp.ClientSession, orlen: FakeOrlen) -> OrlenAccount:
    return OrlenAccount(http, orlen.base, DEVICE, USERNAME, PASSWORD, ZONE)


def session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(cookie_jar=BrowserCookieJar())


async def test_all_pages_of_readings(orlen: FakeOrlen, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ebok, "READINGS_PAGE_SIZE", 2)
    async with session() as http:
        data = await (await logged_in(http, orlen, DEVICE)).fetch_all()
    meter = data.meters[0]
    assert [r.day for r in meter.readings] == [
        date(2026, 6, 2), date(2026, 8, 3), date(2026, 10, 5), date(2026, 11, 4), date(2026, 12, 2)
    ]
    assert [r.real for r in meter.readings] == [True, False, True, True, True]
    assert meter.latest().value == 1300.0
    assert len(data.invoices) == 2
    assert data.invoices[1].paid is False and data.invoices[1].to_pay == 600.0


async def test_utc_reading_lands_on_the_local_day(orlen: FakeOrlen) -> None:
    row = reading("2026-12-01", 1310.0, 10.0)
    row.pop("ReadingDateLocal")
    row["ReadingDateUtc"] = "2026-11-30T23:00:00Z"
    orlen.readings.append(row)
    async with session() as http:
        data = await (await logged_in(http, orlen, DEVICE)).fetch_all()
    assert data.meters[0].readings[-1].day == date(2026, 12, 2)
    assert date(2026, 12, 1) in [r.day for r in data.meters[0].readings]


async def test_keep_alive_is_the_light_call(orlen: FakeOrlen) -> None:
    async with session() as http:
        acc = await logged_in(http, orlen, DEVICE)
        calls = orlen.api_calls
        await acc.keep_alive()
        await acc.keep_alive()
    assert orlen.api_calls == calls + 2
    assert orlen.renewals == 2  # only the count of unread messages, no data
    assert acc.measurement.renewals == 2
    assert acc.measurement.last_renewal is not None


async def test_refused_token_never_logs_in(orlen: FakeOrlen) -> None:
    async with session() as http:
        acc = await logged_in(http, orlen, DEVICE)
        await acc.fetch_all()
        inits, posts = orlen.init_logins, orlen.password_posts
        orlen.expire_tokens()
        with pytest.raises(TokenRejected):
            await acc.keep_alive()
        # A new login needs the person's SMS code: no login, no second try.
        assert (orlen.init_logins, orlen.password_posts) == (inits, posts)
        assert not acc.has_token
        calls = orlen.api_calls
        with pytest.raises(TokenRejected):
            await acc.keep_alive()
        assert orlen.api_calls == calls, "no token, no call"
    assert acc.measurement.token_rejections == 1
    assert acc.measurement.longest_token_seconds is not None


async def test_no_token_no_call(orlen: FakeOrlen) -> None:
    async with session() as http:
        with pytest.raises(TokenRejected):
            await account(http, orlen).keep_alive()
    assert (orlen.api_calls, orlen.init_logins, orlen.password_posts) == (0, 0, 0)


async def test_state_survives_a_restart(orlen: FakeOrlen) -> None:
    async with session() as http:
        first = await logged_in(http, orlen, DEVICE)
        data = await first.fetch_all()
        state = first.export_state()
    assert "haslo" not in str(state) and PASSWORD not in str(state)
    inits = orlen.init_logins
    async with session() as http:
        second = account(http, orlen)
        second.import_state(state)
        await second.keep_alive()
    assert orlen.init_logins == inits  # the token went on, no login at all
    assert second.session_seconds() is not None
    kept = data_from_store(data_to_store(data))
    assert kept == data


def test_unreadable_kept_data_means_a_full_download() -> None:
    assert data_from_store(None) is None
    assert data_from_store({"meters": "x"}) is None
    assert data_from_store({"meters": [], "invoices": [], "fetched_at": None}) is None
