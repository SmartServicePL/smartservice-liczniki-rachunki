"""Client of the eBOK API (meters, readings, invoices, sending a reading)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import aiohttp

from ..const import INVOICES_PAGE_SIZE, MAX_PAGES, ORLEN_API_VERSION, READINGS_PAGE_SIZE
from .browser import USER_AGENT
from .errors import CannotConnect, EbokCodeError, LockedOut, TokenRejected
from .login import LOCKED_CODE, TIMEOUT, parse_utc

# Codes of sending a reading that the person can act on (messages in the UI).
READING_CODES = {
    1: "invalid_value",
    1031: "invalid_value",
    1032: "already_sent",
    1040: "lower_than_last",
    1072: "confirm_on_page",
}


class EbokClient:
    """Calls of eBOK with the token in the ``AuthToken`` header."""

    def __init__(self, session: aiohttp.ClientSession, ebok_url: str) -> None:
        self._session = session
        self._ebok = ebok_url.rstrip("/")
        self.token: str | None = None
        # The last expiry eBOK reported (it slides with every answered call).
        self.token_expires: datetime | None = None
        self.calls = 0

    async def _call(
        self, method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None
    ) -> dict[str, Any]:
        if not self.token:
            raise TokenRejected("no token")
        query = {"api-version": ORLEN_API_VERSION, **(params or {})}
        try:
            async with self._session.request(
                method,
                f"{self._ebok}{path}",
                params={key: _query_value(value) for key, value in query.items()},
                json=body,
                # The same browser as at the login (browser.py).
                headers={"AuthToken": self.token, "User-Agent": USER_AGENT},
                timeout=TIMEOUT,
            ) as resp:
                if resp.status in (401, 403):
                    raise TokenRejected(f"HTTP {resp.status}")
                if resp.status >= 400:
                    raise CannotConnect(f"HTTP {resp.status}")
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError) as err:
                    raise CannotConnect("answer is not JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(type(err).__name__) from err
        self.calls += 1
        if not isinstance(data, dict):
            raise CannotConnect("answer is not an object")
        expires = parse_utc(data.get("TokenExpireDateUtc"))
        if expires is not None:
            self.token_expires = expires
        code = data.get("Code")
        if code == LOCKED_CODE:
            raise LockedOut
        if isinstance(code, int) and code != 0:
            message = data.get("EndUserMessage") if data.get("DisplayToEndUser") else None
            raise EbokCodeError(code, message if isinstance(message, str) else None)
        return data

    async def renew(self) -> None:
        """The lightest call of eBOK - the count of unread messages, no data of the
        account; its answer moves the token's expiry ahead (keeps the session)."""

        await self._call("GET", "/notification/get-unreaded-count")

    async def meters(self) -> list[dict[str, Any]]:
        data = await self._call("GET", "/crm/get-ppg-list")
        return _objects(data.get("PpgList"))

    async def readings(self, pp_number: str) -> list[dict[str, Any]]:
        """All readings of a meter: page after page until a short page."""

        out: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            data = await self._call(
                "GET",
                "/crm/get-all-ppg-readings-for-meter",
                params={
                    "idPpg": pp_number,
                    "pageNumber": page,
                    "pageSize": READINGS_PAGE_SIZE,
                    "ignoreStartDate": True,
                },
            )
            rows = _objects(data.get("MeterReadings"))
            out.extend(rows)
            if len(rows) < READINGS_PAGE_SIZE or data.get("HasMoreRecords") is False:
                break
        return out

    async def invoices(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            data = await self._call(
                "GET",
                "/crm/get-invoices-v2",
                params={"pageNumber": page, "pageSize": INVOICES_PAGE_SIZE},
            )
            rows = _objects(data.get("InvoicesList"))
            out.extend(rows)
            if len(rows) < INVOICES_PAGE_SIZE:
                break
        return out

    async def send_reading(
        self, osd_number: str, value: float, day: date, consent_reset: bool
    ) -> dict[str, Any]:
        data = await self._call(
            "POST",
            "/crm/add-ppg-reading-v2",
            body={
                "DateReading": day.isoformat(),
                "OsdNumber": osd_number,
                "Value": value,
                "ConsentMeterReset": consent_reset,
                "UseDate": True,
                "SourceFromWWW": True,
            },
        )
        reading = data.get("Reading")
        return reading if isinstance(reading, dict) else {}


def _objects(value: object) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _query_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
