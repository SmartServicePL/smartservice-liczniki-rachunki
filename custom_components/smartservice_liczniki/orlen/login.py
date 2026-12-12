"""Login to Orlen eBOK through ORLEN ID.

eBOK starts the login (``/auth/oid/init-login``) and sends the browser to the ORLEN ID
pages. After the password ORLEN ID may ask for an SMS code. Back on eBOK the token
for its API comes from ``/auth/get-auth-token-v2`` for the device id. eBOK itself
exchanges the authorization code, so the token of eBOK is the only token there is.
The pages of ORLEN ID are read as forms (formlogin.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from ..const import ORLEN_API_VERSION, ORLEN_DEVICE_COOKIE, ORLEN_DEVICE_NAME
from ..formlogin import TIMEOUT, Form, FormLogin, has_captcha, parse_forms
from .errors import CannotConnect, LockedOut, PageChanged

__all__ = ["TIMEOUT", "Form", "OrlenLogin", "TokenInfo", "has_captcha", "parse_forms", "parse_utc"]

LOCKED_CODE = 1025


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

    async def _json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with self._session.request(method, url, timeout=TIMEOUT, **kwargs) as resp:
                path = resp.url.path
                if resp.status >= 500:
                    raise CannotConnect(f"HTTP {resp.status} {path}")
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError) as err:
                    raise CannotConnect(
                        f"answer is not JSON: HTTP {resp.status} {path} "
                        f"{resp.content_type}"
                    ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"{type(err).__name__} {URL(url).path}") from err
        if not isinstance(data, dict):
            raise CannotConnect(f"answer is not an object: {path}")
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

    async def fetch_token(self) -> TokenInfo:
        data = await self._json(
            "GET",
            f"{self._ebok}/auth/get-auth-token-v2",
            params={"deviceId": self._device_id, "api-version": ORLEN_API_VERSION},
        )
        token = data.get("Token")
        if not isinstance(token, str) or not token:
            # eBOK's own answer code says why (2: no session after the login).
            raise CannotConnect(f"no token: Code {data.get('Code')}")
        return TokenInfo(token, parse_utc(data.get("TokenExpireDateUtc")))
