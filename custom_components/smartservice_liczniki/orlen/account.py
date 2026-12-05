"""One Orlen account: the token of eBOK, a silent login when it ends, the data.

The token of eBOK slides with every answered call. When eBOK refuses it, a silent
login tries once: the living ORLEN ID session (cookies) logs in without a form, and
the remembered device logs in with the password alone. When ORLEN ID asks for an SMS
code, only the person can go on - ``CodeRequired`` goes to the reauthentication flow.
A refused password is never tried again by itself (5 failed logins lock eBOK).

``measurement`` keeps how long the session really lives, for the diagnostics.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, tzinfo
from typing import Any, TypeVar

import aiohttp
from yarl import URL

from .ebok import EbokClient
from .errors import CodeRequired, TokenRejected
from .login import OrlenLogin
from .models import OrlenData, invoice_from, meter_from, reading_from

T = TypeVar("T")
# Cookies of these hosts are kept between restarts (the single sign-on session and
# the device of eBOK); nothing else of the cookie jar is stored.
MAX_COOKIES = 60


@dataclass(slots=True)
class Measurement:
    """How the session behaves - no personal data, only moments and counters."""

    token_obtained: str | None = None
    last_answer: str | None = None
    last_reported_expiry: str | None = None
    logins: int = 0
    silent_logins: int = 0
    code_requests: int = 0
    token_rejections: int = 0
    # The longest time a token lived from being obtained to the first refusal.
    longest_token_seconds: int | None = None
    last_token_seconds: int | None = None
    calls: int = 0


def _now() -> datetime:
    return datetime.now(UTC)


class OrlenAccount:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        ebok_url: str,
        device_id: str,
        username: str,
        password: str,
        zone: tzinfo,
    ) -> None:
        self._session = session
        self._ebok_url = ebok_url
        self._device_id = device_id
        self._username = username
        self._password = password
        self._zone = zone
        self.ebok = EbokClient(session, ebok_url)
        self.measurement = Measurement()
        self._token_since: datetime | None = None

    # -- token -----------------------------------------------------------------

    def set_token(self, token: str, expires: datetime | None) -> None:
        now = _now()
        self.ebok.token = token
        self.ebok.token_expires = expires
        self._token_since = now
        self.measurement.token_obtained = now.isoformat()
        if expires is not None:
            self.measurement.last_reported_expiry = expires.isoformat()

    async def login_silently(self) -> None:
        """One login without a person; ``CodeRequired`` when ORLEN ID wants the SMS."""

        login = OrlenLogin(self._session, self._ebok_url, self._device_id)
        self.measurement.logins += 1
        done = await login.start(self._username, self._password)
        if not done:
            self.measurement.code_requests += 1
            raise CodeRequired
        self.measurement.silent_logins += 1
        info = await login.fetch_token()
        self.set_token(info.token, info.expires)

    def _token_refused(self) -> None:
        self.measurement.token_rejections += 1
        if self._token_since is not None:
            lived = int((_now() - self._token_since).total_seconds())
            self.measurement.last_token_seconds = lived
            longest = self.measurement.longest_token_seconds
            self.measurement.longest_token_seconds = max(lived, longest or 0)
        self.ebok.token = None
        self._token_since = None

    async def call(self, action: Callable[[], Awaitable[T]]) -> T:
        if not self.ebok.token:
            await self.login_silently()
        try:
            result = await action()
        except TokenRejected:
            self._token_refused()
            await self.login_silently()
            result = await action()
        self.measurement.calls = self.ebok.calls
        self.measurement.last_answer = _now().isoformat()
        if self.ebok.token_expires is not None:
            self.measurement.last_reported_expiry = self.ebok.token_expires.isoformat()
        return result

    # -- data ------------------------------------------------------------------

    async def keep_alive(self) -> None:
        """The light call that moves the token's expiry ahead."""

        await self.call(self.ebok.meters)

    async def fetch_all(self) -> OrlenData:
        raw_meters = await self.call(self.ebok.meters)
        meters = [m for m in (meter_from(raw) for raw in raw_meters) if m is not None]
        for meter in meters:
            rows = await self.call(lambda key=meter.pp_number: self.ebok.readings(key))
            readings = [r for r in (reading_from(row, self._zone) for row in rows) if r]
            meter.readings = sorted(readings, key=lambda r: r.day)
        raw_invoices = await self.call(self.ebok.invoices)
        invoices = [invoice_from(raw, self._zone) for raw in raw_invoices]
        return OrlenData(meters=meters, invoices=invoices, fetched_at=_now())

    # -- persistence -------------------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        cookies = [
            {"name": morsel.key, "value": morsel.value, "domain": morsel["domain"],
             "path": morsel["path"] or "/"}
            for morsel in self._session.cookie_jar
            if morsel["domain"]
        ][:MAX_COOKIES]
        return {
            "token": self.ebok.token,
            "token_expires": self.ebok.token_expires.isoformat()
            if self.ebok.token_expires
            else None,
            "token_since": self._token_since.isoformat() if self._token_since else None,
            "cookies": cookies,
            "measurement": asdict(self.measurement),
        }

    def import_state(self, state: dict[str, Any]) -> None:
        for cookie in state.get("cookies") or []:
            if not isinstance(cookie, dict):
                continue
            domain = str(cookie.get("domain") or "").lstrip(".")
            if not domain:
                continue
            scheme = URL(self._ebok_url).scheme or "https"
            port = URL(self._ebok_url).port if domain == URL(self._ebok_url).host else None
            netloc = f"{domain}:{port}" if port else domain
            self._session.cookie_jar.update_cookies(
                {str(cookie.get("name")): str(cookie.get("value", ""))},
                URL(f"{scheme}://{netloc}{cookie.get('path') or '/'}"),
            )
        measurement = state.get("measurement")
        if isinstance(measurement, dict):
            known = set(Measurement.__dataclass_fields__)
            self.measurement = Measurement(
                **{key: value for key, value in measurement.items() if key in known}
            )
        token = state.get("token")
        if isinstance(token, str) and token:
            self.ebok.token = token
            self.ebok.token_expires = _parse(state.get("token_expires"))
            self._token_since = _parse(state.get("token_since"))


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
