"""Login to Orlen eBOK through ORLEN ID.

eBOK starts the login (``/auth/oid/init-login``) and sends the browser to the ORLEN ID
pages. After the password ORLEN ID may ask for an SMS code. Back on eBOK the token
for its API comes from ``/auth/get-auth-token-v2`` for the device id. eBOK itself
exchanges the authorization code, so the token of eBOK is the only token there is.

The pages are read as forms: the login form is the one with a password field, the
code form is the one with a single visible field. Field names are taken from the
page, never guessed. A page that is neither is a named failure (``PageChanged``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from yarl import URL

from ..const import ORLEN_API_VERSION, ORLEN_DEVICE_COOKIE, ORLEN_DEVICE_NAME
from .errors import (
    CannotConnect,
    CaptchaRequired,
    CodeRequired,
    InvalidAuth,
    InvalidCode,
    LockedOut,
    PageChanged,
)

TIMEOUT = aiohttp.ClientTimeout(total=30)
LOCKED_CODE = 1025
VISIBLE_TYPES = frozenset({"text", "email", "tel", "number", "password", ""})
IGNORED_TYPES = frozenset({"hidden", "submit", "button", "checkbox", "radio", "image", "reset"})
# The challenge widgets of the common captcha services (the visible element, not a script
# alone). A page with one of them is a captcha: never answered, never bypassed.
CAPTCHA_MARKERS = ("g-recaptcha", "h-captcha", "cf-turnstile", "frc-captcha")


def has_captcha(html: str) -> bool:
    text = html.lower()
    return any(
        f'class="{marker}' in text or f"class='{marker}" in text for marker in CAPTCHA_MARKERS
    )


@dataclass(slots=True)
class Form:
    """One ``<form>`` of a page: where it goes and its inputs."""

    action: str
    method: str
    hidden: dict[str, str] = field(default_factory=dict)
    visible: list[tuple[str, str]] = field(default_factory=list)  # (name, type)

    @property
    def password_field(self) -> str | None:
        return next((name for name, kind in self.visible if kind == "password"), None)

    @property
    def user_field(self) -> str | None:
        return next(
            (name for name, kind in self.visible if kind in {"text", "email", ""}), None
        )


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[Form] = []
        self._current: Form | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "form":
            self._current = Form(
                action=values.get("action", ""), method=values.get("method", "get").lower()
            )
            self.forms.append(self._current)
        elif tag == "input" and self._current is not None:
            name = values.get("name")
            if not name:
                return
            kind = values.get("type", "").lower()
            if kind == "hidden":
                self._current.hidden[name] = values.get("value", "")
            elif kind not in IGNORED_TYPES and kind in VISIBLE_TYPES:
                self._current.visible.append((name, kind))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._current = None


def parse_forms(html: str) -> list[Form]:
    parser = _FormParser()
    parser.feed(html)
    return parser.forms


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


class OrlenLogin:
    """The login steps. One instance holds the pending code form between steps."""

    def __init__(self, session: aiohttp.ClientSession, ebok_url: str, device_id: str) -> None:
        self._session = session
        self._ebok = ebok_url.rstrip("/")
        self._device_id = device_id
        self._pending: tuple[str, Form] | None = None
        self.code_requests = 0

    # -- helpers -------------------------------------------------------------

    def _set_device_cookie(self) -> None:
        self._session.cookie_jar.update_cookies(
            {ORLEN_DEVICE_COOKIE: self._device_id}, URL(self._ebok + "/")
        )

    def _on_ebok(self, url: URL) -> bool:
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
                if resp.status >= 500:
                    raise CannotConnect(f"HTTP {resp.status}")
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError) as err:
                    raise CannotConnect("answer is not JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(type(err).__name__) from err
        if not isinstance(data, dict):
            raise CannotConnect("answer is not an object")
        if data.get("Code") == LOCKED_CODE:
            raise LockedOut
        return data

    async def _page(self, method: str, url: str, **kwargs: Any) -> tuple[URL, str]:
        try:
            async with self._session.request(
                method, url, timeout=TIMEOUT, allow_redirects=True, **kwargs
            ) as resp:
                if resp.status >= 500:
                    raise CannotConnect(f"HTTP {resp.status}")
                return resp.url, await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(type(err).__name__) from err

    async def _submit(self, page_url: URL, form: Form, values: dict[str, str]) -> tuple[URL, str]:
        target = urljoin(str(page_url), form.action) if form.action else str(page_url)
        data = {**form.hidden, **values}
        if form.method == "post":
            return await self._page("POST", target, data=data)
        return await self._page("GET", target, params=data)

    # -- steps ---------------------------------------------------------------

    async def _init(self) -> tuple[URL, str]:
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

    async def start(self, username: str, password: str) -> bool:
        """Password step. True: logged in; False: the SMS code is needed."""

        self._pending = None
        url, html = await self._init()
        if self._on_ebok(url):
            return True
        form = next((f for f in parse_forms(html) if f.password_field), None)
        if has_captcha(html):
            raise CaptchaRequired
        if form is None or form.user_field is None:
            raise PageChanged("no login form")
        assert form.password_field is not None
        url, html = await self._submit(
            url, form, {form.user_field: username, form.password_field: password}
        )
        return self._after(url, html, InvalidAuth)

    async def submit_code(self, code: str) -> bool:
        """SMS code step. True: logged in."""

        if self._pending is None:
            raise CodeRequired("no code form waiting")
        page_url, form = self._pending
        self._pending = None
        name = form.visible[0][0]
        url, html = await self._submit(page_url, form, {name: code.strip()})
        return self._after(url, html, InvalidCode)

    def _after(self, url: URL, html: str, refused: type[Exception]) -> bool:
        if self._on_ebok(url):
            return True
        if has_captcha(html):
            raise CaptchaRequired
        forms = parse_forms(html)
        if any(f.password_field and f.user_field for f in forms):
            raise refused()
        single = [f for f in forms if len(f.visible) == 1]
        code_form = next((f for f in single if f.password_field is None), None) or next(
            iter(single), None
        )
        if code_form is None:
            raise PageChanged("unknown page after login")
        self._pending = (url, code_form)
        if refused is InvalidCode:
            raise InvalidCode()
        self.code_requests += 1
        return False

    async def fetch_token(self) -> TokenInfo:
        data = await self._json(
            "GET",
            f"{self._ebok}/auth/get-auth-token-v2",
            params={"deviceId": self._device_id, "api-version": ORLEN_API_VERSION},
        )
        token = data.get("Token")
        if not isinstance(token, str) or not token:
            raise CannotConnect("no token")
        return TokenInfo(token, parse_utc(data.get("TokenExpireDateUtc")))
