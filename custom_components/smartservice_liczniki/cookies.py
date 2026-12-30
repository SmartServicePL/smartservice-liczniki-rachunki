"""The cookies of a supplier session, kept and sent back as a browser does (RFC 6265).

The jar of aiohttp differs in ways that can lose a login:
- a cookie removed with the date 1 January 1970 stays and goes back empty;
- a cookie removed and set again with ``max-age`` in one answer is lost;
- a value in quotes comes back without them (or a plain one with them), and a value
  with characters outside its list (JSON, a space) is not kept at all.

Here a value is never read or changed: what the server set is what it gets back.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from http.cookiejar import http2time
from http.cookies import BaseCookie, Morsel
import ipaddress
import time
from typing import Any

import aiohttp
from yarl import URL

NOWHERE = URL()


@dataclass(slots=True)
class _Kept:
    value: str
    host_only: bool
    secure: bool
    expires: float | None


def _sendable(text: str) -> bool:
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _default_path(url: URL) -> str:
    folder = url.path.rpartition("/")[0]
    return folder if folder.startswith("/") else "/"


def _path_fits(kept: str, asked: str) -> bool:
    return asked == kept or (
        asked.startswith(kept) and (kept.endswith("/") or asked[len(kept)] == "/")
    )


def _expiry(attributes: Mapping[str, str]) -> float | None:
    """When the cookie ends (``Max-Age`` before ``Expires``); None: with the session."""

    if (age := attributes.get("max-age", "").strip()).lstrip("-").isdecimal():
        return time.time() + int(age) if int(age) > 0 else 0.0
    return http2time(attributes["expires"]) if attributes.get("expires") else None


def _morsel(name: str, value: str) -> Morsel[str]:
    """The pair exactly as given (the public ``set`` would refuse or quote it)."""

    morsel: Morsel[str] = Morsel()
    morsel.__setstate__(  # type: ignore[attr-defined]
        {"key": name, "value": value, "coded_value": value}
    )
    return morsel


class BrowserCookieJar(aiohttp.CookieJar):
    """Every method that keeps or gives cookies is its own; the base is only the type
    aiohttp asks for, so a new version of it cannot refuse the jar."""

    def __init__(self) -> None:
        super().__init__()
        # (domain, path, name), in the order the cookies were first set.
        self._kept: dict[tuple[str, str, str], _Kept] = {}

    # -- what the server sets -----------------------------------------------------

    def _set(self, name: str, value: str, attributes: Mapping[str, str], url: URL) -> None:
        host = (url.raw_host or "").lower()
        domain = attributes.get("domain", "").strip().lstrip(".").lower()
        if not name or not host or not _sendable(name + value):
            return
        host_only = not domain
        if domain and domain != host and (_is_address(host) or not host.endswith("." + domain)):
            return  # a cookie for another host
        path = attributes.get("path", "").strip()
        key = (domain or host, path if path.startswith("/") else _default_path(url), name)
        expires = _expiry(attributes)
        if expires is not None and expires <= time.time():
            self._kept.pop(key, None)
            return
        # An assignment keeps the place of a cookie set before.
        self._kept[key] = _Kept(value, host_only, "secure" in attributes, expires)

    def update_cookies_from_headers(self, headers: Sequence[str], response_url: URL) -> None:
        for header in headers:
            pair, *rest = header.split(";")
            name, equals, value = pair.partition("=")
            if not equals:
                continue
            attributes = {}
            for item in rest:
                key, _, text = item.partition("=")
                attributes[key.strip().lower()] = text.strip()
            self._set(name.strip(), value.strip(), attributes, response_url)

    def update_cookies(self, cookies: Any, response_url: URL = NOWHERE) -> None:
        for name, cookie in cookies.items() if isinstance(cookies, Mapping) else cookies:
            if isinstance(cookie, Morsel):
                attributes = {key: str(value) for key, value in cookie.items() if value}
                self._set(name, cookie.coded_value, attributes, response_url)
            else:
                self._set(name, str(cookie), {"path": "/"}, response_url)

    # -- what goes back -------------------------------------------------------------

    def _drop_ended(self) -> None:
        now = time.time()
        for key in [k for k, c in self._kept.items() if c.expires is not None and c.expires <= now]:
            del self._kept[key]

    def filter_cookies(self, request_url: URL) -> BaseCookie[str]:
        """The cookies for an address. Two with one name (another path or domain) both go,
        the longer path first, then the one set first."""

        self._drop_ended()
        host = (request_url.raw_host or "").lower()
        found: list[tuple[int, str, str]] = []
        for (domain, path, name), kept in self._kept.items():
            if domain != host and (kept.host_only or not host.endswith("." + domain)):
                continue
            if kept.secure and request_url.scheme not in ("https", "wss"):
                continue
            if not _path_fits(path, request_url.path):
                continue
            found.append((-len(path), name, kept.value))
        cookies: BaseCookie[str] = BaseCookie()
        for _length, name, value in sorted(found, key=lambda item: item[0]):
            # The header is made of the morsels in the order of these keys; a second cookie
            # of one name needs a key of its own.
            key = name
            while key in cookies:
                key += "\0"
            dict.__setitem__(cookies, key, _morsel(name, value))
        return cookies

    # -- the rest of a jar -------------------------------------------------------------

    def __iter__(self) -> Iterator[Morsel[str]]:
        self._drop_ended()
        for (domain, path, name), kept in list(self._kept.items()):
            morsel = _morsel(name, kept.value)
            morsel["domain"], morsel["path"] = domain, path
            yield morsel

    def __len__(self) -> int:
        self._drop_ended()
        return len(self._kept)

    def clear(self, predicate: Callable[[Morsel[str]], bool] | None = None) -> None:
        if predicate is None:
            self._kept.clear()
            return
        for morsel in list(self):
            if predicate(morsel):
                self._kept.pop((morsel["domain"], morsel["path"], morsel.key), None)

    def clear_domain(self, domain: str) -> None:
        self.clear(lambda m: m["domain"] == domain or m["domain"].endswith("." + domain))
