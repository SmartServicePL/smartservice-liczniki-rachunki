"""Liczniki dostawców (Orlen/Energa): readings and bills of the energy suppliers."""

from __future__ import annotations

import ipaddress
from typing import Any

import aiohttp
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from . import const
from .const import (
    CONF_DEVICE_ID,
    CONF_ORLEN_ID,
    CONF_PROVIDER,
    DOMAIN,
    PROVIDER_ENERGA24,
    PROVIDER_MOJLICZNIK,
    STORAGE_VERSION,
    ZONE,
)
from .cookies import BrowserCookieJar
from .coordinator import OrlenCoordinator, SupplierCoordinator
from .coordinator_energa import Energa24Coordinator, MeterCoordinator
from .energa.energa24 import Energa24Account
from .energa.models import energa24_from_store, meters_from_store
from .energa.mojlicznik import MeterAccount
from .orlen.account import OrlenAccount
from .orlen.models import data_from_store
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PENDING = "pending_sessions"
# Mój Licznik has no bills: no calendar.
PLATFORMS = {
    "orlen": [Platform.SENSOR, Platform.CALENDAR],
    PROVIDER_ENERGA24: [Platform.SENSOR, Platform.CALENDAR],
    PROVIDER_MOJLICZNIK: [Platform.SENSOR],
}

type LicznikiConfigEntry = ConfigEntry[SupplierCoordinator[Any]]


def ebok_url() -> str:
    return const.ORLEN_EBOK_URL


def new_session(hass: HomeAssistant, base_url: str) -> aiohttp.ClientSession:
    """A session with its own cookies (the single sign-on session of one account)."""

    host = URL(base_url).host or ""
    try:
        ipaddress.ip_address(host)
        unsafe = True  # cookies of an address without a name (the simulated server)
    except ValueError:
        unsafe = False
    if base_url == const.ORLEN_EBOK_URL:
        return async_create_clientsession(hass, cookie_jar=BrowserCookieJar())
    # Cookies go back as the browser sends them: never quoted (a session cookie with
    # "/" or "=" in quotes is a different value for the supplier).
    return async_create_clientsession(
        hass, cookie_jar=aiohttp.CookieJar(unsafe=unsafe, quote_cookie=False)
    )


def store_for(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


def _supplier(hass: HomeAssistant, entry: ConfigEntry) -> tuple[Any, Any, Any]:
    """The account, its coordinator class and how its kept data are read."""

    provider = entry.data.get(CONF_PROVIDER, "orlen")
    if provider == PROVIDER_ENERGA24:
        base = const.ENERGA24_URL
        account = Energa24Account(
            new_session(hass, base),
            base,
            entry.data[CONF_USERNAME],
            entry.data.get(CONF_PASSWORD, ""),
            bool(entry.data.get(CONF_ORLEN_ID)),
        )
        return account, Energa24Coordinator, energa24_from_store
    if provider == PROVIDER_MOJLICZNIK:
        account = MeterAccount(
            new_session(hass, const.MOJLICZNIK_API_URL),
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            entry.data[CONF_DEVICE_ID],
            ZONE,
        )
        return account, MeterCoordinator, meters_from_store
    base = ebok_url()
    account = OrlenAccount(
        new_session(hass, base),
        base,
        entry.data[CONF_DEVICE_ID],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        ZONE,
        bool(entry.data.get(CONF_ORLEN_ID, True)),
    )
    return account, OrlenCoordinator, data_from_store


def _import_state(account: Any, state: dict[str, Any]) -> None:
    if isinstance(account, Energa24Account):
        # The cookies of ORLEN ID (the check of the link) come back with their ports.
        account.import_state(state, const.ORLEN_EBOK_URL)
    else:
        account.import_state(state)


async def async_setup_entry(hass: HomeAssistant, entry: LicznikiConfigEntry) -> bool:
    account, coordinator_class, from_store = _supplier(hass, entry)
    store = store_for(hass, entry.entry_id)
    pending = hass.data.get(DOMAIN, {}).get(PENDING, {}).pop(entry.unique_id, None)
    stored = await store.async_load()
    state = pending if pending is not None else stored
    if state:
        _import_state(account, state)
    coordinator = coordinator_class(hass, entry, account, store)
    entry.runtime_data = coordinator
    kept = from_store(stored.get("data")) if stored else None
    if kept is not None:
        coordinator.use_stored(kept, stored.get("statystyki", 1))
        if pending is not None:
            # After a new login: the full download at once, over the kept data (a
            # connection cut now does not lose them).
            coordinator.request_full_refresh()
        # A restart or an update: the session is renewed at once; a failure leaves the
        # kept data on the card and is tried again in 5 minutes, never sooner. With an
        # open login repair nothing calls the supplier and the entities are unavailable.
        await coordinator.async_refresh()
    elif coordinator.stopped is None:
        # After the wizard: the full download at once.
        await coordinator.async_config_entry_first_refresh()

    async def save(_event: Event) -> None:
        await coordinator.async_save_state()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, save))
    if coordinator.data is None:
        # An open login repair and nothing downloaded yet: the repair reloads the entry.
        return True
    await hass.config_entries.async_forward_entry_setups(entry, platforms_of(entry))
    coordinator.platforms_loaded = True
    return True


def platforms_of(entry: ConfigEntry) -> list[Platform]:
    return PLATFORMS.get(entry.data.get(CONF_PROVIDER, "orlen"), PLATFORMS["orlen"])


async def async_unload_entry(hass: HomeAssistant, entry: LicznikiConfigEntry) -> bool:
    coordinator = entry.runtime_data
    await coordinator.async_save_state()
    if not coordinator.platforms_loaded:
        return True
    return await hass.config_entries.async_unload_platforms(entry, platforms_of(entry))


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await store_for(hass, entry.entry_id).async_remove()
