"""Constants of Liczniki dostawców (Orlen/Energa)."""

from __future__ import annotations

from datetime import time, timedelta
from typing import Final
from zoneinfo import ZoneInfo

DOMAIN: Final = "smartservice_liczniki"
NAME: Final = "Liczniki dostawców (Orlen/Energa)"
TIME_ZONE: Final = "Europe/Warsaw"
ZONE: Final = ZoneInfo(TIME_ZONE)

# Config entry keys.
CONF_PROVIDER: Final = "provider"
CONF_DEVICE_ID: Final = "device_id"
CONF_ORLEN_ID: Final = "orlen_id"
PROVIDER_ORLEN: Final = "orlen"
PROVIDER_ENERGA24: Final = "energa24"
PROVIDER_MOJLICZNIK: Final = "mojlicznik"
PROVIDERS: Final = (PROVIDER_ORLEN, PROVIDER_ENERGA24, PROVIDER_MOJLICZNIK)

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
# The kinds of an invoice for the gas used in a period (with m³, kWh and the period). Other
# kinds (forecasts, instalments) are shown to pay, but are no bill of a period.
SETTLEMENT_KINDS: Final = ("R", "PPG")
CANCELLED_STATUSES: Final = frozenset({"ANUL_KLIENT", "ANUL"})

# Sending a reading: a jump above this many m³ needs the confirmation flag.
READING_JUMP_M3: Final = 500.0

# Energa24 (the bills of ENERGA-OBRÓT): the portal's Keycloak (public client with PKCE).
# Its access token lives about 5 minutes and its refresh token ends after 30 minutes
# without use, so the call every 5 minutes is a refresh of the token (no data). The
# ORLEN ID login is the realm's identity provider ``keycloak-oidc``.
ENERGA24_URL: Final = "https://24.energa.pl"
ENERGA24_REALM: Final = "Energa-Selfcare"
ENERGA24_CLIENT: Final = "energa-selfcare"
ENERGA24_ORLEN_ID: Final = "keycloak-oidc"
ENERGA24_PAGE_SIZE: Final = 50
ENERGA24_HISTORY_DAYS: Final = 730

# Mój Licznik (the meter of ENERGA-OPERATOR): the API of the mobile application, the
# password in the body of a POST (never in an address); when the API refuses that
# login, the portal's own form (also a POST). Data come for finished days (hours
# 3-6 hours late), Energa corrects earlier days: every pass reads the last days again.
MOJLICZNIK_API_URL: Final = "https://api-mojlicznik.energa-operator.pl/dp"
MOJLICZNIK_WWW_URL: Final = "https://mojlicznik.energa-operator.pl/dp"
MOJLICZNIK_FIRST_DAYS: Final = 7
MOJLICZNIK_RECHECK_DAYS: Final = 3
MOJLICZNIK_BACKFILL_DAYS: Final = 14
MOJLICZNIK_HISTORY_DAYS: Final = 400
# At most one call a second (more gives 429 according to the users of the API).
MOJLICZNIK_CALL_GAP: Final = 1.0
# Its servers cut about every fifth connection before any answer (measured 31.12.2026: 5 of
# 28). Seconds before every next try: a question up to three times more, the login up to
# twice (energa/mojlicznik.py, ``_open``, says why that does not lock the account).
MOJLICZNIK_RETRY_PAUSES: Final = (1.0, 2.0, 4.0)
MOJLICZNIK_LOGIN_RETRY_PAUSES: Final = (1.0, 2.0)

# Energa24 with its own account and Mój Licznik have no SMS code: a session that
# ended is opened again with the saved password, at most once an hour (more often a
# portal may answer with a captcha). Orlen never: its login always needs the SMS code.
RELOGIN_EVERY: Final = timedelta(hours=1)

USER_AGENT: Final = "SmartServiceLiczniki/1.0 (Home Assistant)"

STORAGE_VERSION: Final = 1
