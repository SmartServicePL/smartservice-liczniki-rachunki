"""Mój Licznik cuts about every fifth connection: a question is asked again on a new one,
the login only when no answer came, and never after a refusal."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
import errno
from typing import Any

import aiohttp
import pytest
import pytest_asyncio

from custom_components.smartservice_liczniki import const
from custom_components.smartservice_liczniki.const import ZONE
from custom_components.smartservice_liczniki.energa import (
    energa24 as energa24_module,
    mojlicznik as module,
)
from custom_components.smartservice_liczniki.energa.energa24 import Energa24Account
from custom_components.smartservice_liczniki.energa.errors import (
    Energa24CannotConnect,
    MeterCannotConnect,
    MeterCaptcha,
    MeterInvalidAuth,
    MeterMaintenance,
    MeterRefused,
    MeterSessionEnded,
)
from custom_components.smartservice_liczniki.energa.mojlicznik import MeterAccount

from .fake_energa import (
    E24_PASSWORD,
    E24_USER,
    ML_PASSWORD,
    ML_USER,
    FakeEnerga24,
    FakeMojLicznik,
)

STATUS, LOGIN, FORM = "GET SessionStatus", "POST UserLogin", "GET UserLogin"
PAUSES = {
    name: getattr(const, name, ())
    for name in ("MOJLICZNIK_RETRY_PAUSES", "MOJLICZNIK_LOGIN_RETRY_PAUSES")
}
CUTS = pytest.mark.parametrize("cut_with", ["reset", "close"])


@pytest_asyncio.fixture
async def http(local_sockets: None) -> AsyncGenerator[aiohttp.ClientSession]:
    jar = aiohttp.CookieJar(unsafe=True, quote_cookie=False)
    async with aiohttp.ClientSession(cookie_jar=jar) as session:
        # aiohttp repeats a GET once by itself; off (as in its own test client), so that only
        # the tries of the integration are counted.
        session._retry_connection = False
        yield session


@pytest.fixture(autouse=True)
def short_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same number of tries, without the waiting."""

    for name, pauses in PAUSES.items():
        monkeypatch.setattr(const, name, tuple(0.0 for _ in pauses), raising=False)


def account(http: aiohttp.ClientSession, password: str = ML_PASSWORD) -> MeterAccount:
    return MeterAccount(http, ML_USER, password, "a" * 64, ZONE)


@CUTS
async def test_a_question_is_asked_again_on_a_new_connection(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, cut_with: str
) -> None:
    mojlicznik.cut_with, mojlicznik.cuts = cut_with, {STATUS: 3}
    meter = account(http)
    await meter.login()
    assert await meter.session_active()
    ports = [port for name, port in mojlicznik.requests if name == STATUS]
    assert len(set(ports[:4])) == 4, "every try has its own connection"
    assert mojlicznik.password_posts == 1


@CUTS
async def test_the_fourth_cut_is_said_so(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, cut_with: str
) -> None:
    mojlicznik.cut_with, mojlicznik.cuts = cut_with, {STATUS: 100}
    with pytest.raises(MeterCannotConnect) as failed:
        await account(http).login()
    named = {"reset": "ClientOSError", "close": "ServerDisconnectedError"}
    assert str(failed.value) == named[cut_with]
    assert mojlicznik.count(STATUS) == 4
    assert mojlicznik.password_posts == 0


@CUTS
@pytest.mark.parametrize("api", [True, False])
async def test_a_login_cut_before_the_answer_is_sent_again(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, cut_with: str, api: bool
) -> None:
    mojlicznik.api_takes_post = api
    mojlicznik.cut_with, mojlicznik.cuts = cut_with, {LOGIN: 2}
    meter = account(http)
    await meter.login()
    assert meter.mode == ("api" if api else "www")
    assert mojlicznik.logins == 1


@CUTS
async def test_a_login_is_sent_at_most_three_times(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, cut_with: str
) -> None:
    mojlicznik.cut_with, mojlicznik.cuts = cut_with, {LOGIN: 100}
    with pytest.raises(MeterCannotConnect):
        await account(http).login()
    assert mojlicznik.count(LOGIN) == 3


@pytest.mark.parametrize("api", [True, False])
async def test_a_refused_password_is_never_sent_again(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, api: bool
) -> None:
    mojlicznik.api_takes_post = api
    with pytest.raises(MeterInvalidAuth):
        await account(http, "zle").login()
    assert mojlicznik.password_posts == 1


async def test_a_captcha_is_never_asked_for_again(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik
) -> None:
    mojlicznik.captcha = "api"
    with pytest.raises(MeterCaptcha):
        await account(http).login()
    assert mojlicznik.password_posts == 1


async def test_an_answered_login_is_not_repeated_when_the_next_page_is_cut(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik
) -> None:
    """The portal answered the password with a redirect: only the page after it is asked again."""

    mojlicznik.api_takes_post, mojlicznik.www_redirects = False, True
    mojlicznik.cuts = {"GET UserAccount": 3}
    meter = account(http)
    await meter.login()
    assert meter.mode == "www"
    assert mojlicznik.password_posts == mojlicznik.logins == 1
    mojlicznik.cuts = {"GET UserAccount": 100}
    with pytest.raises(MeterCannotConnect):
        await account(http).login()
    assert mojlicznik.password_posts == 2, "one more login, one more password"


@CUTS
async def test_the_data_survive_cut_connections(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, cut_with: str
) -> None:
    meter = account(http)
    await meter.login()
    mojlicznik.cut_with, mojlicznik.cuts = cut_with, {"GET data": 2, "GET mchart": 3}
    data = await meter.fetch_all(None, datetime.now(ZONE).date())
    assert len(data.meters) == 1
    assert mojlicznik.logins == 1


async def test_a_timeout_and_an_answer_of_the_server_are_not_repeated(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "TIMEOUT", aiohttp.ClientTimeout(total=0.3))
    mojlicznik.hangs = STATUS
    with pytest.raises(MeterCannotConnect):
        await account(http).login()
    assert mojlicznik.count(STATUS) == 1
    mojlicznik.hangs, mojlicznik.requests = None, []
    mojlicznik.fails = STATUS
    with pytest.raises(MeterCannotConnect, match="HTTP 503"):
        await account(http).login()
    assert mojlicznik.count(STATUS) == 1


@pytest.mark.parametrize("status", [302, 307])
async def test_the_maintenance_page_after_the_login_is_still_named(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, status: int
) -> None:
    mojlicznik.login_redirects = status
    with pytest.raises(MeterMaintenance):
        await account(http).login()
    assert mojlicznik.count(LOGIN) == 1


def test_the_tries_are_few_and_slower_each_time() -> None:
    assert PAUSES["MOJLICZNIK_RETRY_PAUSES"] == (1.0, 2.0, 4.0)
    assert PAUSES["MOJLICZNIK_LOGIN_RETRY_PAUSES"] == (1.0, 2.0)


@pytest.mark.parametrize("error", [
    aiohttp.ServerTimeoutError(), aiohttp.ClientOSError(errno.ETIMEDOUT, "timed out"),
    aiohttp.InvalidURL("x"), TimeoutError(),
])
async def test_only_a_cut_is_tried_again(
    http: aiohttp.ClientSession, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    tries = 0

    async def request(*_args: object, **_kwargs: object) -> None:
        nonlocal tries
        tries += 1
        raise error

    monkeypatch.setattr(type(http), "request", lambda self, *a, **k: request())
    with pytest.raises(MeterCannotConnect):
        await account(http).login()
    assert tries == 1


def test_a_timeout_or_a_bad_certificate_is_not_a_cut() -> None:
    assert module.cut_off(aiohttp.ClientOSError(104, "Connection reset by peer"))
    assert module.cut_off(aiohttp.ServerDisconnectedError())
    assert not module.cut_off(aiohttp.ClientOSError(errno.ETIMEDOUT, "timed out"))
    assert not module.cut_off(aiohttp.ServerTimeoutError())
    assert not module.cut_off(TimeoutError())


# -- the login with the saved password, made in the background --------------------------


def clock(monkeypatch: pytest.MonkeyPatch, timed: Any) -> list[timedelta]:
    """The time of the module, moved by ``shift[0]``."""

    shift = [timedelta(0)]
    monkeypatch.setattr(timed, "_now", lambda: datetime.now(UTC) + shift[0])
    return shift


async def test_a_login_without_an_answer_is_no_work_for_the_person(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, monkeypatch: pytest.MonkeyPatch
) -> None:
    shift = clock(monkeypatch, module)
    meter = account(http)
    await meter.login()
    mojlicznik.end_sessions()
    mojlicznik.cuts = {LOGIN: 100}
    with pytest.raises(MeterCannotConnect):
        await meter.keep_alive()
    sent = mojlicznik.count(LOGIN)
    mojlicznik.cuts = {}
    # Within the hour: no more passwords, but no "log in again" either, also after a restart.
    after_restart = account(http)
    after_restart.import_state(meter.export_state())
    for one in (meter, after_restart):
        shift[0] = timedelta(minutes=30)
        with pytest.raises(MeterCannotConnect):
            await one.keep_alive()
    assert mojlicznik.count(LOGIN) == sent
    shift[0] = timedelta(minutes=61)
    await after_restart.keep_alive()
    assert mojlicznik.count(LOGIN) == sent + 1


async def test_a_refusal_without_a_reason_is_not_repeated_every_hour(
    http: aiohttp.ClientSession, mojlicznik: FakeMojLicznik, monkeypatch: pytest.MonkeyPatch
) -> None:
    meter = account(http)
    await meter.login()
    mojlicznik.end_sessions()

    async def refuse() -> bool:
        raise MeterRefused("the API refused without a reason")

    monkeypatch.setattr(meter, "_login_api", refuse)
    with pytest.raises(MeterCannotConnect):
        await meter.keep_alive()
    with pytest.raises(MeterSessionEnded):
        await meter.keep_alive()


async def test_energa24_without_an_answer_is_no_work_for_the_person(
    http: aiohttp.ClientSession, energa24: FakeEnerga24, monkeypatch: pytest.MonkeyPatch
) -> None:
    shift = clock(monkeypatch, energa24_module)
    bills = Energa24Account(http, energa24.base, E24_USER, E24_PASSWORD, False)
    await bills.keep_alive()
    energa24.end_session()
    shift[0] = timedelta(minutes=61)
    # The refresh token is refused; the new login then finds no connection.
    login = Energa24Account._new_session

    async def no_answer(self: Energa24Account) -> None:
        raise Energa24CannotConnect("ServerDisconnectedError")

    monkeypatch.setattr(Energa24Account, "_new_session", no_answer)
    with pytest.raises(Energa24CannotConnect):
        await bills.keep_alive()
    monkeypatch.setattr(Energa24Account, "_new_session", login)
    posts = energa24.password_posts
    after_restart = Energa24Account(http, energa24.base, E24_USER, E24_PASSWORD, False)
    after_restart.import_state(bills.export_state())
    for one in (bills, after_restart):
        with pytest.raises(Energa24CannotConnect):
            await one.keep_alive()
    assert energa24.password_posts == posts
    shift[0] = timedelta(minutes=123)
    await after_restart.keep_alive()
    assert energa24.password_posts == posts + 1
