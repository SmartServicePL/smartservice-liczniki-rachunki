"""Liczniki dostawców (Smart Service): readings and bills of the energy suppliers."""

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
from .const import CONF_DEVICE_ID, DOMAIN, STORAGE_VERSION, ZONE
from .coordinator import OrlenCoordinator
from .orlen.account import OrlenAccount
from .orlen.models import data_from_store
from .services import async_setup_services

PLATFORMS = [Platform.SENSOR, Platform.CALENDAR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PENDING = "pending_sessions"

type LicznikiConfigEntry = ConfigEntry[OrlenCoordinator]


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
    return async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar(unsafe=unsafe))


def store_for(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LicznikiConfigEntry) -> bool:
    base = ebok_url()
    session = new_session(hass, base)
    account = OrlenAccount(
        session,
        base,
        entry.data[CONF_DEVICE_ID],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        ZONE,
    )
    store = store_for(hass, entry.entry_id)
    pending = hass.data.get(DOMAIN, {}).get(PENDING, {}).pop(entry.unique_id, None)
    stored = await store.async_load()
    state = pending if pending is not None else stored
    if state:
        account.import_state(state)
    coordinator = OrlenCoordinator(hass, entry, account, store)
    entry.runtime_data = coordinator
    kept = data_from_store(stored.get("data")) if pending is None and stored else None
    if kept is not None:
        coordinator.use_stored(kept)
    if kept is not None:
        # A restart or an update: the session is renewed at once; a failure is named
        # on the card and tried again in 5 minutes, never sooner. With an open login
        # repair nothing calls Orlen: the kept data stay, marked as not current.
        await coordinator.async_refresh()
    elif coordinator.stopped is None:
        # After the wizard or a new login: the full download at once.
        await coordinator.async_config_entry_first_refresh()

    async def save(_event: Event) -> None:
        await coordinator.async_save_state()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, save))
    if coordinator.data is None:
        # An open login repair and nothing downloaded yet: the repair reloads the entry.
        return True
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.platforms_loaded = True
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LicznikiConfigEntry) -> bool:
    coordinator = entry.runtime_data
    await coordinator.async_save_state()
    if not coordinator.platforms_loaded:
        return True
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await store_for(hass, entry.entry_id).async_remove()
