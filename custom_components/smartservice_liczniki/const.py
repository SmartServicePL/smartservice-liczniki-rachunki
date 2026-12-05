"""Constants of Liczniki dostawców (Smart Service)."""

from __future__ import annotations

from datetime import time, timedelta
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
# A new login always needs an SMS code, so the session must never lapse: the lightest
# call of eBOK (the count of unread messages, no data) every 5 minutes - 12 small
# calls an hour from one home. Never more often, also after errors: after 3 failed
# calls in a row the pause grows (10, 20, then 30 minutes).
KEEP_ALIVE_INTERVAL: Final = timedelta(minutes=5)
KEEP_ALIVE_FAILURES_BEFORE_BACKOFF: Final = 3
KEEP_ALIVE_BACKOFF_STEP: Final = timedelta(minutes=10)
KEEP_ALIVE_MAX_PAUSE: Final = timedelta(minutes=30)
# A pause never runs past the token's last reported expiry: the next try comes at
# least this long before it (but never sooner than 5 minutes after the last one).
KEEP_ALIVE_EXPIRY_MARGIN: Final = timedelta(minutes=1)
# The token, the cookies and the data are written to disk at once after a full
# download or the end of the session, otherwise at most once an hour (and always when
# Home Assistant stops).
STORE_EVERY: Final = timedelta(hours=1)
# The full download (readings, invoices) once a day, at a minute of the night fixed for
# each home (01:00-05:00 local time), so homes do not call Orlen at the same moment;
# also right after the wizard and after logging in again. A failed daily download is
# tried again after an hour, at most 3 times that day.
FULL_REFRESH_WINDOW_START: Final = time(1, 0)
FULL_REFRESH_WINDOW_MINUTES: Final = 240
FULL_REFRESH_RETRY: Final = timedelta(hours=1)
FULL_REFRESH_RETRIES: Final = 3
# Orlen answers code 1025 to too many attempts: locked for 5 minutes.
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
