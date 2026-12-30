"""Shared fixtures: the simulated Orlen on a local port and a logged-in entry."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import aiohttp
from aiohttp.test_utils import TestServer
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from custom_components.smartservice_liczniki import const
from custom_components.smartservice_liczniki.const import (
    CONF_DEVICE_ID,
    CONF_PROVIDER,
    DOMAIN,
    PROVIDER_ORLEN,
    ZONE,
)
from custom_components.smartservice_liczniki.cookies import BrowserCookieJar
from custom_components.smartservice_liczniki.orlen.account import OrlenAccount
from custom_components.smartservice_liczniki.orlen.login import OrlenLogin

from .fake_energa import FakeEnerga24, FakeMojLicznik
from .fake_orlen import PASSWORD, USERNAME, FakeOrlen


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Any, enable_custom_integrations: Any) -> None:
    """The recorder first (the integration depends on it), then custom integrations."""
    return


@pytest.fixture(autouse=True)
def statistics_only_where_checked(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writing years of hourly statistics is slow in the test recorder: only the tests
    marked ``statystyki`` write them."""

    if request.node.get_closest_marker("statystyki") is None:
        from custom_components.smartservice_liczniki import coordinator, coordinator_energa

        monkeypatch.setattr(coordinator, "import_meter", lambda *args: 0)
        monkeypatch.setattr(coordinator_energa, "import_energy", lambda *args: 0)


@pytest.fixture
def local_sockets(socket_enabled: Any) -> None:
    """The simulated services listen on 127.0.0.1: sockets are allowed for them. Connections
    still go only to 127.0.0.1 (the test plugin keeps its allowed hosts), never outside."""

    return


@pytest.fixture
async def orlen(
    local_sockets: None, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[FakeOrlen]:
    fake = FakeOrlen()
    server = TestServer(fake.app(), host="127.0.0.1")
    await server.start_server()
    fake.base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(const, "ORLEN_EBOK_URL", fake.base)
    yield fake
    await server.close()


@pytest.fixture
async def energa24(
    orlen: FakeOrlen, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[FakeEnerga24]:
    """Energa24 on a local port; its ORLEN ID is the simulated Orlen."""

    fake = FakeEnerga24(oid_base=orlen.base)
    server = TestServer(fake.app(), host="127.0.0.1")
    await server.start_server()
    fake.base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(const, "ENERGA24_URL", fake.base)
    yield fake
    await server.close()


@pytest.fixture
async def mojlicznik(
    local_sockets: None, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[FakeMojLicznik]:
    fake = FakeMojLicznik()
    server = TestServer(fake.app(), host="127.0.0.1")
    await server.start_server()
    fake.base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(const, "MOJLICZNIK_API_URL", fake.base + "/api/dp")
    monkeypatch.setattr(const, "MOJLICZNIK_WWW_URL", fake.base + "/www/dp")
    monkeypatch.setattr(const, "MOJLICZNIK_CALL_GAP", 0.0)
    yield fake
    await server.close()


def entry_for(device_id: str = "d" * 32) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Orlen – Gaz",
        unique_id=f"orlen_{USERNAME}",
        data={
            CONF_PROVIDER: PROVIDER_ORLEN,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_DEVICE_ID: device_id,
        },
    )


async def logged_in(http: aiohttp.ClientSession, orlen: FakeOrlen, device_id: str) -> OrlenAccount:
    """An account after the person's login (the device is trusted: no SMS)."""

    orlen.trusted_devices.add(device_id)
    login = OrlenLogin(http, orlen.base, device_id)
    assert await login.start(USERNAME, PASSWORD)
    info = await login.fetch_token()
    account = OrlenAccount(http, orlen.base, device_id, USERNAME, PASSWORD, ZONE)
    account.set_token(info.token, info.expires)
    account.measurement.logins = 1
    return account


async def wizard_login(hass: HomeAssistant, orlen: FakeOrlen, entry: MockConfigEntry) -> None:
    """What the wizard leaves for the entry: the session of the person's login."""

    from custom_components.smartservice_liczniki import PENDING

    async with aiohttp.ClientSession(cookie_jar=BrowserCookieJar()) as http:
        account = await logged_in(http, orlen, entry.data[CONF_DEVICE_ID])
        state = account.export_state()
    hass.data.setdefault(DOMAIN, {}).setdefault(PENDING, {})[entry.unique_id] = state


@pytest.fixture
async def loaded(hass: HomeAssistant, orlen: FakeOrlen) -> MockConfigEntry:
    """An entry set up right after the wizard (the person logged in)."""

    entry = entry_for()
    await wizard_login(hass, orlen, entry)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
