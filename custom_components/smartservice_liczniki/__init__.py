"""Liczniki dostawców (Smart Service): readings and bills of the energy suppliers."""

from __future__ import annotations

import ipaddress
from typing import Any

import aiohttp
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from . import const
from .const import CONF_DEVICE_ID, DOMAIN, STORAGE_VERSION, ZONE
from .coordinator import OrlenCoordinator
from .orlen.account import OrlenAccount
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
    state = pending if pending is not None else await store.async_load()
    if state:
        account.import_state(state)
    coordinator = OrlenCoordinator(hass, entry, account, store)
    entry.runtime_data = coordinator
    if coordinator.stopped is not None:
        # An open login repair (captcha, refused password): no login and no retries
        # until the person logs in again there; the repair reloads the entry.
        return True
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.platforms_loaded = True
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LicznikiConfigEntry) -> bool:
    if not entry.runtime_data.platforms_loaded:
        return True
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await store_for(hass, entry.entry_id).async_remove()
