"""What every supplier session keeps: the measurement of how it lives and its cookies
(kept between restarts; nothing else of the cookie jar is stored)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import aiohttp
from yarl import URL

MAX_COOKIES = 60


@dataclass(slots=True)
class Measurement:
    """How the session behaves - no personal data, only moments and counters."""

    token_obtained: str | None = None
    last_answer: str | None = None
    last_reported_expiry: str | None = None
    logins: int = 0
    code_requests: int = 0
    token_rejections: int = 0
    # The longest time a token lived from being obtained to the first refusal.
    longest_token_seconds: int | None = None
    last_token_seconds: int | None = None
    calls: int = 0
    # The light calls that kept the session (renewals) and the last one.
    renewals: int = 0
    last_renewal: str | None = None


def measurement_from(raw: object) -> Measurement:
    if not isinstance(raw, dict):
        return Measurement()
    known = set(Measurement.__dataclass_fields__)
    return Measurement(**{key: value for key, value in raw.items() if key in known})


def export_cookies(session: aiohttp.ClientSession) -> list[dict[str, str]]:
    return [
        {"name": morsel.key, "value": morsel.value, "domain": morsel["domain"],
         "path": morsel["path"] or "/"}
        for morsel in session.cookie_jar
        if morsel["domain"]
    ][:MAX_COOKIES]


def import_cookies(session: aiohttp.ClientSession, cookies: object, *bases: str) -> None:
    """Cookies back into the jar. A host of one of ``bases`` gets its scheme and port
    (the simulated servers of the tests run on local ports)."""

    known = {URL(base).host: URL(base) for base in bases if URL(base).host}
    for cookie in cookies if isinstance(cookies, list) else []:
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "").lstrip(".")
        if not domain:
            continue
        base = known.get(domain)
        scheme = base.scheme if base is not None else "https"
        port = base.port if base is not None and base.explicit_port else None
        netloc = f"{domain}:{port}" if port else domain
        session.cookie_jar.update_cookies(
            {str(cookie.get("name")): str(cookie.get("value", ""))},
            URL(f"{scheme}://{netloc}{cookie.get('path') or '/'}"),
        )


def state_of(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
