"""Constants of Liczniki dostawców (Smart Service)."""

from __future__ import annotations

from datetime import timedelta
from typing import Final
from zoneinfo import ZoneInfo

DOMAIN: Final = "smartservice_liczniki"
NAME: Final = "Liczniki dostawców (Smart Service)"
TIME_ZONE: Final = "Europe/Warsaw"
ZONE: Final = ZoneInfo(TIME_ZONE)

# Config entry keys.
CONF_PROVIDER: Final = "provider"
CONF_DEVICE_ID: Final = "device_id"
PROVIDER_ORLEN: Final = "orlen"

# Orlen eBOK (gas). The base address is a constructor argument of the clients, so
# the tests point it at the local simulated server.
ORLEN_EBOK_URL: Final = "https://ebok.myorlen.pl"
ORLEN_API_VERSION: Final = "3.0"
ORLEN_DEVICE_COOKIE: Final = "pgnig-ebok-device-token"
ORLEN_DEVICE_NAME: Final = "Home Assistant"

# The eBOK token slides: every answered call moves its expiry about an hour ahead.
# A light call every 45 minutes keeps it alive instead of re-opening the single
# sign-on session; the full download (readings, invoices) runs every 6 hours.
KEEP_ALIVE_INTERVAL: Final = timedelta(minutes=45)
FULL_REFRESH_INTERVAL: Final = timedelta(hours=6)
# Orlen answers code 1025 to too many login attempts: logins are locked for 5 minutes.
LOCKOUT_RETRY: Final = timedelta(minutes=5)

# Paging limits: a page of readings or invoices and the most pages read in one pass.
READINGS_PAGE_SIZE: Final = 50
INVOICES_PAGE_SIZE: Final = 100
MAX_PAGES: Final = 40

# A reading read by the supplier: the exact pair (type, status) seen on a bill.
REAL_READING_TYPE: Final = "Receiver"
SETTLED_STATUS: Final = "ROZL"
CANCELLED_STATUSES: Final = frozenset({"ANUL_KLIENT", "ANUL"})

# Sending a reading: a jump above this many m³ needs the confirmation flag.
READING_JUMP_M3: Final = 500.0

STORAGE_VERSION: Final = 1
