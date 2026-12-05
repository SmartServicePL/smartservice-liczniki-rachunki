"""Shared fixtures: the simulated Orlen on a local port and a logged-in entry."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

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
)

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
        from custom_components.smartservice_liczniki import coordinator

        monkeypatch.setattr(coordinator, "import_meter", lambda *args: 0)


@pytest.fixture
async def orlen(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[FakeOrlen]:
    fake = FakeOrlen()
    server = TestServer(fake.app(), host="127.0.0.1")
    await server.start_server()
    fake.base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(const, "ORLEN_EBOK_URL", fake.base)
    yield fake
    await server.close()


def entry_for(device_id: str = "d" * 32) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Orlen – gaz",
        unique_id=f"orlen_{USERNAME}",
        data={
            CONF_PROVIDER: PROVIDER_ORLEN,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_DEVICE_ID: device_id,
        },
    )


@pytest.fixture
async def loaded(hass: HomeAssistant, orlen: FakeOrlen) -> MockConfigEntry:
    """An entry set up with a device that Orlen already trusts (no SMS)."""

    entry = entry_for()
    orlen.trusted_devices.add(entry.data[CONF_DEVICE_ID])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
