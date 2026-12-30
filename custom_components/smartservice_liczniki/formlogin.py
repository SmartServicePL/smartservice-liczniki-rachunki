"""A login through the pages of a Keycloak server (ORLEN ID, Energa24).

The pages are read as forms: the login form is the one with a password field, the
code form is the one with a single visible field. Field names are taken from the
page, never guessed. A page that is neither is a named failure (``PageChanged``).
A captcha is never answered and never bypassed (``CaptchaRequired``).

Redirects are followed one by one, so a supplier can stop at its own address
without loading it (``_stop``): the address of the last redirect holds the code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from typing import Any
from urllib.parse import urljoin

import aiohttp
from yarl import URL

from .errors import (
    CannotConnect,
    CaptchaRequired,
    CodeRequired,
    InvalidAuth,
    InvalidCode,
    PageChanged,
)

TIMEOUT = aiohttp.ClientTimeout(total=30)
MAX_REDIRECTS = 15
REDIRECTS = frozenset({301, 302, 303, 307, 308})
VISIBLE_TYPES = frozenset({"text", "email", "tel", "number", "password", ""})
IGNORED_TYPES = frozenset({"hidden", "submit", "button", "checkbox", "radio", "image", "reset"})
# The challenge widgets of the common captcha services (the visible element, not a script
# alone). A page with one of them is a captcha: never answered, never bypassed.
CAPTCHA_MARKERS = ("g-recaptcha", "h-captcha", "cf-turnstile", "frc-captcha")

# A word of an address: letters, then parts of letters or a short number ("login-actions",
# "get-auth-token-v2", "session_code"). Anything else in a path or a name may be a code.
PLAIN_WORD = re.compile(r"[A-Za-z]{1,20}(?:[._-](?:[A-Za-z]{1,20}|v?\d{1,2}))*")
HIDDEN = "…"
# The button of ORLEN ID that leaves the offer of a second login step for later: the page
# comes after a good password, and the login goes on only when it is answered.
SKIP_OFFER = "CANCEL_2FA"


def _plain(word: str) -> str:
    return word if not word or PLAIN_WORD.fullmatch(word) else HIDDEN


def _address(text: str) -> URL:
    """An address exactly as the server gave it: its codes are never written another way."""

    return URL(text, encoded=text.isascii() and " " not in text)


def cookie_name(header: str) -> str:
    """The name of a ``Set-Cookie``; a long part of it (a nonce in the name) is hidden.
    A cookie set to nothing (removed) has "-" before it."""

    name, equals, rest = header.partition("=")
    text = ".".join(part if len(part) <= 24 else HIDDEN for part in name.strip().split("."))
    return f"-{text}" if equals and not rest.split(";", 1)[0].strip() else text


def describe_step(method: str, url: URL, status: int, set_cookies: list[str]) -> str:
    """One step of a login for the log: the host and the path, the names of the parameters
    and of the cookies it set. Never a value, a code or a token."""

    path = "/".join(_plain(part) for part in url.path.split("/"))
    text = f"{method} {url.host}{path} {status}"
    if url.query:
        text += " params " + ",".join(sorted({_plain(key) for key in url.query}))
    if set_cookies:
        text += " cookies " + ",".join(sorted({cookie_name(c) for c in set_cookies}))
    return text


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
    buttons: dict[str, str] = field(default_factory=dict)
    ident: str = ""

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
                action=values.get("action", ""),
                method=values.get("method", "get").lower(),
                ident=values.get("id", ""),
            )
            self.forms.append(self._current)
        elif tag == "button" and self._current is not None:
            if name := values.get("name"):
                self._current.buttons[name] = values.get("value", "")
        elif tag == "input" and self._current is not None:
            name = values.get("name")
            if not name:
                return
            kind = values.get("type", "").lower()
            if kind == "submit":
                self._current.buttons[name] = values.get("value", "")
            elif kind == "hidden":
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


class FormLogin:
    """The steps of a login: password, then the code when asked. One instance holds
    the waiting code form between the steps."""

    # The refusals of this supplier (subclasses with their own messages).
    invalid_auth: type[Exception] = InvalidAuth
    cannot_connect: type[Exception] = CannotConnect
    page_changed: type[Exception] = PageChanged
    captcha: type[Exception] = CaptchaRequired

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._pending: tuple[URL, Form] | None = None
        self.code_requests = 0
        # The address where the login ended (``_done``).
        self.final_url: URL | None = None
        # The steps of the login so far (``describe_step``), for the log.
        self.trail: list[str] = []

    @property
    def waiting_code(self) -> bool:
        """A code form of the supplier waits: the next code can be sent. After a
        failed sending the form is used up - only a new login asks for a code again."""

        return self._pending is not None

    # -- what a supplier gives ----------------------------------------------------

    async def _begin(self) -> tuple[URL, str]:
        """The first page of the login."""

        raise NotImplementedError

    def _done(self, url: URL) -> bool:
        """The address that means: logged in."""

        raise NotImplementedError

    def _stop(self, url: URL) -> bool:
        """A redirect not followed: its address is the result (default: none)."""

        return False

    def _page_headers(self, method: str, target: URL, referer: URL | None) -> dict[str, str]:
        """The headers of a page asked for from ``referer`` (default: none of our own)."""

        return {}

    # -- pages -------------------------------------------------------------------

    async def _page(
        self, method: str, url: str, *, referer: URL | None = None, **kwargs: Any
    ) -> tuple[URL, str]:
        """A page after its redirects, followed one by one."""

        target = _address(url)
        for _hop in range(MAX_REDIRECTS):
            try:
                async with self._session.request(
                    method, target, timeout=TIMEOUT, allow_redirects=False,
                    headers=self._page_headers(method, target, referer) or None, **kwargs
                ) as resp:
                    self.trail.append(
                        describe_step(
                            method, target, resp.status, resp.headers.getall("Set-Cookie", [])
                        )
                    )
                    if resp.status >= 500:
                        # The path only: the query of a login carries its codes.
                        raise self.cannot_connect(f"HTTP {resp.status} {target.path}")
                    location = resp.headers.get("Location")
                    if resp.status in REDIRECTS and location:
                        following = _address(urljoin(str(resp.url), location))
                    else:
                        return resp.url, await resp.text()
            except (aiohttp.ClientError, TimeoutError) as err:
                raise self.cannot_connect(f"{type(err).__name__} {target.path}") from err
            if self._stop(following):
                return following, ""
            if resp.status in (307, 308):
                target = following
                continue
            method, target, kwargs = "GET", following, {}
        raise self.page_changed("too many redirects")

    async def _submit(self, page_url: URL, form: Form, values: dict[str, str]) -> tuple[URL, str]:
        target = urljoin(str(page_url), form.action) if form.action else str(page_url)
        data = {**form.hidden, **values}
        if form.method == "post":
            return await self._page("POST", target, referer=page_url, data=data)
        return await self._page("GET", target, referer=page_url, params=data)

    async def _past_offer(self, url: URL, html: str) -> tuple[URL, str]:
        """The offer of a second login step answered with "later" (``SKIP_OFFER``): the
        account stays as it is."""

        if self._done(url):
            return url, html
        form = next((f for f in parse_forms(html) if SKIP_OFFER in f.buttons), None)
        if form is None:
            return url, html
        return await self._submit(url, form, {SKIP_OFFER: form.buttons[SKIP_OFFER]})

    # -- steps -------------------------------------------------------------------

    async def start(self, username: str, password: str) -> bool:
        """Password step. True: logged in; False: the code is needed."""

        self._pending = None
        self.trail = []
        url, html = await self._begin()
        if self._done(url):
            self.final_url = url
            return True
        form = next((f for f in parse_forms(html) if f.password_field), None)
        if has_captcha(html):
            raise self.captcha
        if form is None or form.user_field is None:
            raise self.page_changed("no login form")
        assert form.password_field is not None
        url, html = await self._submit(
            url, form, {form.user_field: username, form.password_field: password}
        )
        url, html = await self._past_offer(url, html)
        return self._after(url, html, self.invalid_auth)

    async def submit_code(self, code: str) -> bool:
        """Code step. True: logged in."""

        if self._pending is None:
            raise CodeRequired("no code form waiting")
        page_url, form = self._pending
        self._pending = None
        name = form.visible[0][0]
        url, html = await self._submit(page_url, form, {name: code.strip()})
        url, html = await self._past_offer(url, html)
        return self._after(url, html, InvalidCode)

    def _after(self, url: URL, html: str, refused: type[Exception]) -> bool:
        if self._done(url):
            self.final_url = url
            return True
        if has_captcha(html):
            raise self.captcha
        forms = parse_forms(html)
        if any(f.password_field and f.user_field for f in forms):
            raise refused()
        single = [f for f in forms if len(f.visible) == 1]
        code_form = next((f for f in single if f.password_field is None), None) or next(
            iter(single), None
        )
        if code_form is None:
            raise self.page_changed("unknown page after login")
        self._pending = (url, code_form)
        if refused is InvalidCode:
            raise InvalidCode()
        self.code_requests += 1
        return False
