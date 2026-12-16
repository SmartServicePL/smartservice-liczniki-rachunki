"""Login to Orlen eBOK through ORLEN ID.

eBOK starts the login (``/auth/oid/init-login``) and sends the browser to the ORLEN ID
pages. After the password ORLEN ID may ask for an SMS code. Back on eBOK the token
for its API comes from ``/auth/get-auth-token-v2`` for the device id. eBOK itself
exchanges the authorization code, so the token of eBOK is the only token there is.
The pages of ORLEN ID are read as forms (formlogin.py).

Like the browser, the token is asked for from the eBOK home page (``/home``, with its
address as the referrer and JSON accepted). Without a session eBOK answers the token
call with HTTP 401 and an empty body: the older ``/auth/get-auth-token`` is then
asked once more. The log gets the status, the content type, the length and the key
names of each answer, never its content.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from ..const import ORLEN_API_VERSION, ORLEN_DEVICE_COOKIE, ORLEN_DEVICE_NAME
from ..formlogin import TIMEOUT, Form, FormLogin, has_captcha, parse_forms
from .errors import CannotConnect, LockedOut, PageChanged

__all__ = ["TIMEOUT", "Form", "OrlenLogin", "TokenInfo", "has_captcha", "parse_forms", "parse_utc"]

LOCKED_CODE = 1025
# The token of eBOK: the current call first, then the older one of the same session.
TOKEN_PATHS = ("/auth/get-auth-token-v2", "/auth/get-auth-token")
NO_SESSION = (401, 403)
JSON_ACCEPT = "application/json, text/plain, */*"


def describe(status: int, path: str, content_type: str, body: bytes, data: object) -> str:
    """One answer of eBOK for the log: never its content, tokens or codes."""

    if isinstance(data, dict):
        shape = "keys " + ",".join(sorted(str(key) for key in data)[:12])
    elif isinstance(data, list):
        shape = f"list of {len(data)}"
    elif data is None:
        shape = "empty" if not body.strip() else "not JSON"
    else:
        shape = type(data).__name__
    return f"HTTP {status} {path} {content_type or '-'} {len(body)} B, {shape}"


@dataclass(frozen=True, slots=True)
class TokenInfo:
    token: str
    expires: datetime | None


def parse_utc(value: object) -> datetime | None:
    """A UTC moment of eBOK (``TokenExpireDateUtc``): without a zone it is UTC."""

    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment


class OrlenLogin(FormLogin):
    """The login steps of eBOK. One instance holds the pending code form between steps."""

    def __init__(self, session: aiohttp.ClientSession, ebok_url: str, device_id: str) -> None:
        super().__init__(session)
        self._ebok = ebok_url.rstrip("/")
        self._device_id = device_id

    # -- helpers -------------------------------------------------------------

    def _set_device_cookie(self) -> None:
        self._session.cookie_jar.update_cookies(
            {ORLEN_DEVICE_COOKIE: self._device_id}, URL(self._ebok + "/")
        )

    def _done(self, url: URL) -> bool:
        base = urlsplit(self._ebok)
        return (
            url.scheme == base.scheme
            and url.host == base.hostname
            and (url.port or 443) == (base.port or 443)
            and "/realms/" not in url.path
        )

    def _headers(self, referer: str | None = None) -> dict[str, str]:
        return {
            "Accept": JSON_ACCEPT,
            "Origin": self._ebok,
            "Referer": referer or f"{self._ebok}/",
        }

    async def _json(
        self, method: str, url: str, *, referer: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method, url, timeout=TIMEOUT, headers=self._headers(referer), **kwargs
            ) as resp:
                path = resp.url.path
                status = resp.status
                content_type = resp.content_type
                if status >= 500:
                    raise CannotConnect(f"HTTP {status} {path}")
                body = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"{type(err).__name__} {URL(url).path}") from err
        try:
            data: object = json.loads(body) if body.strip() else None
        except ValueError:
            data = None
        if status in NO_SESSION or not isinstance(data, dict):
            # Never the content: it may carry a token or a personal detail.
            raise CannotConnect(
                ("no session: " if status in NO_SESSION else "answer is not an object: ")
                + describe(status, path, content_type, body, data)
            )
        if data.get("Code") == LOCKED_CODE:
            raise LockedOut
        return data

    async def _begin(self) -> tuple[URL, str]:
        """eBOK starts the login and returns the ORLEN ID address."""

        self._set_device_cookie()
        data = await self._json(
            "POST",
            f"{self._ebok}/auth/oid/init-login?api-version={ORLEN_API_VERSION}",
            json={
                "DeviceId": self._device_id,
                "DeviceType": "Web",
                "DeviceName": ORLEN_DEVICE_NAME,
                "LightweightRedirectUrl": f"{self._ebok}/?show=modal",
                "FinalizeRegistrationRedirectUrl": f"{self._ebok}/aktywuj-oid/",
            },
        )
        redirect = data.get("RedirectUrl")
        if data.get("Code") not in (0, None) or not isinstance(redirect, str) or not redirect:
            raise PageChanged("init-login without an address")
        if not redirect.startswith(("http://", "https://")):
            redirect = "https://" + redirect
        return await self._page("GET", redirect)

    async def _open_home(self) -> None:
        """The browser lands on the eBOK home page after ORLEN ID; so does the login."""

        final = self.final_url
        if final is not None and final.path.rstrip("/") == "/home":
            return
        referer = str(final.with_query(None)) if final is not None else f"{self._ebok}/"
        await self._page("GET", f"{self._ebok}/home", headers={"Referer": referer})

    async def fetch_token(self) -> TokenInfo:
        await self._open_home()
        refused: CannotConnect | None = None
        for path in TOKEN_PATHS:
            try:
                data = await self._json(
                    "GET",
                    f"{self._ebok}{path}",
                    referer=f"{self._ebok}/home",
                    params={"deviceId": self._device_id, "api-version": ORLEN_API_VERSION},
                )
            except CannotConnect as err:
                if not str(err).startswith("no session: "):
                    raise
                refused = err
                continue
            token = data.get("Token")
            if not isinstance(token, str) or not token:
                # eBOK's own answer code says why (2: no session after the login).
                raise CannotConnect(f"no token: Code {data.get('Code')}")
            return TokenInfo(token, parse_utc(data.get("TokenExpireDateUtc")))
        assert refused is not None
        raise refused
