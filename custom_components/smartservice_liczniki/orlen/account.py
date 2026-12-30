"""One Orlen account: the token of eBOK kept alive, and the data.

The token of eBOK slides with every answered call. A new login is always made by the
person (ORLEN ID needs an SMS code), so this module never logs in by itself: it keeps the token
alive with the lightest call, and when eBOK refuses the token (or there is none)
``TokenRejected`` goes to the person (the login repair).

``measurement`` keeps how long the session really lives, for the diagnostics.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime, tzinfo
from typing import Any, TypeVar

import aiohttp

from ..session import Measurement, export_cookies, import_cookies, measurement_from
from .ebok import EbokClient
from .errors import TokenRejected
from .models import OrlenData, invoice_from, meter_from, reading_from

T = TypeVar("T")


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
        orlen_id: bool = True,
    ) -> None:
        self._session = session
        self._ebok_url = ebok_url
        self._device_id = device_id
        self._username = username
        self._password = password
        self._zone = zone
        # False: the person logs in with the login of eBOK itself, without a code.
        self.orlen_id = orlen_id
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

    @property
    def has_token(self) -> bool:
        return bool(self.ebok.token)

    @property
    def token_expires(self) -> datetime | None:
        """The last expiry eBOK reported (it slides with every answered call)."""

        return self.ebok.token_expires

    def session_seconds(self) -> int | None:
        """How long the living token has lived so far."""

        if self._token_since is None or not self.ebok.token:
            return None
        return int((_now() - self._token_since).total_seconds())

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
        """One call with the token; never a login (that needs the person's SMS code)."""

        if not self.ebok.token:
            raise TokenRejected("no token")
        try:
            result = await action()
        except TokenRejected:
            self._token_refused()
            raise
        self.measurement.calls = self.ebok.calls
        self.measurement.last_answer = _now().isoformat()
        if self.ebok.token_expires is not None:
            self.measurement.last_reported_expiry = self.ebok.token_expires.isoformat()
        return result

    # -- data ------------------------------------------------------------------

    async def keep_alive(self) -> None:
        """The light call that moves the token's expiry ahead."""

        await self.call(self.ebok.renew)
        self.measurement.renewals += 1
        self.measurement.last_renewal = self.measurement.last_answer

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
        cookies = export_cookies(self._session)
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
        import_cookies(self._session, state.get("cookies"), self._ebok_url)
        if isinstance(state.get("measurement"), dict):
            self.measurement = measurement_from(state["measurement"])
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
