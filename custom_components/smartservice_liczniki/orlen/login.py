"""Login to Orlen eBOK: through ORLEN ID (``OrlenLogin``), or with the login of eBOK
itself (``EbokLogin``, at the end).

eBOK starts the login (``/auth/oid/init-login``) and sends the browser to the ORLEN ID
pages. After the password ORLEN ID may ask for an SMS code. Back on eBOK the token
for its API comes from ``/auth/get-auth-token-v2`` for the device id. eBOK itself
exchanges the authorization code, so the token of eBOK is the only token there is.
The pages of ORLEN ID are read as forms (formlogin.py).

Every request looks like the one of the browser (browser.py), and the token is asked for
from the eBOK home page (``/home``). Without a session eBOK answers the token
call with HTTP 401 and an empty body. The older ``/auth/get-auth-token`` is gone: eBOK
answers any unknown address with its HTML page and HTTP 200, so it is never asked.
The log gets the status, the content type, the length and the key names of each
answer, never its content, and the steps of the login (formlogin.describe_step) with the
names of the cookies held for eBOK at its end.

Where eBOK sends the browser after ORLEN ID says why there is no session (the page's own
script): ``action=login&connect=true`` - an account of this e-mail that is not linked,
``/aktywuj-oid`` - no active account, ``error`` 1006, 1700, 1701 or ``action=login&error=1``
- not linked. ``/?show=modal`` is the address this login gives itself for a "lightweight"
return; the script does nothing with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from ..const import ORLEN_API_VERSION, ORLEN_DEVICE_COOKIE, ORLEN_DEVICE_NAME
from ..formlogin import (
    TIMEOUT,
    Form,
    FormLogin,
    cookie_name,
    describe_step,
    has_captcha,
    parse_forms,
)
from .browser import call_headers, page_headers
from .errors import (
    AccountNotLinked,
    CannotConnect,
    CodeRequired,
    EbokCodeError,
    EbokInvalidAuth,
    LockedOut,
    NoSession,
    PageChanged,
)

__all__ = [
    "TIMEOUT",
    "EbokLogin",
    "Form",
    "OrlenLogin",
    "TokenInfo",
    "has_captcha",
    "parse_forms",
    "parse_utc",
]

LOGGER = logging.getLogger(__name__)
LOCKED_CODE = 1025
TOKEN_PATH = "/auth/get-auth-token-v2"
# The ``error`` of the return address that the page explains with the account.
NOT_LINKED_ERRORS = frozenset({"1006", "1700", "1701"})
NO_SESSION = (401, 403)
LOGIN_PATH = "/auth/login-v3"
# The codes of ``LOGIN_PATH`` that mean: no such login, or a wrong password.
REFUSED_CODES = frozenset({1005, 1015})


def not_linked(url: URL) -> bool:
    """The address after ORLEN ID that means: no myORLEN account linked with it."""

    query = url.query
    return (
        url.path.rstrip("/") == "/aktywuj-oid"
        or query.get("show") == "modal"
        or query.get("connect") == "true"
        or query.get("error") in NOT_LINKED_ERRORS
        or (query.get("action") == "login" and query.get("error") == "1")
    )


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

    def _page_headers(self, method: str, target: URL, referer: URL | None) -> dict[str, str]:
        return page_headers(method, target, referer)

    async def _json(
        self, method: str, url: str, *, referer: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                url,
                timeout=TIMEOUT,
                headers=call_headers(self._ebok, referer or f"{self._ebok}/"),
                **kwargs,
            ) as resp:
                path = resp.url.path
                self.trail.append(
                    describe_step(
                        method, resp.url, resp.status, resp.headers.getall("Set-Cookie", [])
                    )
                )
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
            answer = describe(status, path, content_type, body, data)
            if status in NO_SESSION:
                raise NoSession(f"no session: {answer}")
            raise CannotConnect(f"answer is not an object: {answer}")
        if data.get("Code") == LOCKED_CODE:
            raise LockedOut
        return data

    async def _begin(self) -> tuple[URL, str]:
        """eBOK starts the login and returns the ORLEN ID address. Its page is opened
        first, as in the browser: the login then has the cookies of that page."""

        await self._page("GET", f"{self._ebok}/")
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
        return await self._page("GET", redirect, referer=URL(f"{self._ebok}/"))

    async def _open_home(self) -> None:
        """The browser lands on the eBOK home page after ORLEN ID; so does the login."""

        final = self.final_url
        if final is not None and final.path.rstrip("/") == "/home":
            return
        await self._page("GET", f"{self._ebok}/home", referer=final or URL(f"{self._ebok}/"))

    async def submit_code(self, code: str) -> bool:
        try:
            return await super().submit_code(code)
        except (CannotConnect, PageChanged):
            self._log_steps()
            raise

    def _log_steps(self) -> None:
        """The steps, and the names of the cookies that go to eBOK: a cookie it set and
        that is not here was lost on our side."""

        held = self._session.cookie_jar.filter_cookies(URL(f"{self._ebok}{TOKEN_PATH}"))
        names = ",".join(sorted({cookie_name(morsel.key) for morsel in held.values()})) or "none"
        LOGGER.warning("Login: steps - %s; held for eBOK: %s", "; ".join(self.trail), names)

    async def fetch_token(self) -> TokenInfo:
        try:
            return await self._fetch_token()
        except CannotConnect as err:
            self._log_steps()
            final = self.final_url
            if isinstance(err, NoSession) and final is not None and not_linked(final):
                raise AccountNotLinked(str(err)) from err
            raise

    async def _fetch_token(self) -> TokenInfo:
        await self._open_home()
        data = await self._json(
            "GET",
            f"{self._ebok}{TOKEN_PATH}",
            referer=f"{self._ebok}/home",
            params={"deviceId": self._device_id, "api-version": ORLEN_API_VERSION},
        )
        token = data.get("Token")
        if not isinstance(token, str) or not token:
            # eBOK's own answer code says why (2: no session after the login).
            raise NoSession(f"no token: Code {data.get('Code')}")
        return TokenInfo(token, parse_utc(data.get("TokenExpireDateUtc")))


class EbokLogin:
    """The login of eBOK itself (e-mail and password of eBOK, not of ORLEN ID).

    One call answers with the token. The page of eBOK has no step with a code for it.
    """

    waiting_code = False
    code_requests = 0

    def __init__(self, session: aiohttp.ClientSession, ebok_url: str, device_id: str) -> None:
        self._session = session
        self._ebok = ebok_url.rstrip("/")
        self._device_id = device_id
        self._token: TokenInfo | None = None

    async def start(self, username: str, password: str) -> bool:
        self._token = None
        self._session.cookie_jar.update_cookies(
            {ORLEN_DEVICE_COOKIE: self._device_id}, URL(self._ebok + "/")
        )
        try:
            async with self._session.post(
                f"{self._ebok}{LOGIN_PATH}",
                params={"api-version": ORLEN_API_VERSION},
                headers=call_headers(self._ebok, f"{self._ebok}/"),
                json={
                    "identificator": username,
                    "accessPin": password,
                    "rememberLogin": False,
                    "DeviceId": self._device_id,
                    "DeviceName": ORLEN_DEVICE_NAME,
                    "DeviceType": "Web",
                },
                timeout=TIMEOUT,
            ) as resp:
                status, content_type = resp.status, resp.content_type
                body = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(f"{type(err).__name__} {LOGIN_PATH}") from err
        try:
            data: object = json.loads(body) if body.strip() else None
        except ValueError:
            data = None
        answer = describe(status, LOGIN_PATH, content_type, body, data)
        code = data.get("Code") if isinstance(data, dict) else None
        if code == LOCKED_CODE:
            raise LockedOut(answer)
        if code in REFUSED_CODES or (status in NO_SESSION and not code):
            raise EbokInvalidAuth(answer)
        if isinstance(code, int) and code:
            raise EbokCodeError(code)
        if not isinstance(data, dict) or status >= 400:
            raise CannotConnect(f"answer is not a login: {answer}")
        token = data.get("Token")
        if not isinstance(token, str) or not token:
            raise CannotConnect(f"no token: {answer}")
        self._token = TokenInfo(token, parse_utc(data.get("TokenExpireDateUtc")))
        return True

    async def submit_code(self, code: str) -> bool:
        raise CodeRequired("the login of eBOK has no code")

    async def fetch_token(self) -> TokenInfo:
        if self._token is None:
            raise CannotConnect("no login before the token")
        return self._token
