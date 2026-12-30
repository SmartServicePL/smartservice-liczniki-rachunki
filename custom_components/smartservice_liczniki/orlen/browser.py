"""What a browser adds to its requests, for the login pages of Orlen.

A page is asked for as a page and a call of the page's script as a call; a form says
which page it was on (``Referer``, ``Origin``). Nothing here names the person or the home.
"""

from __future__ import annotations

from yarl import URL

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
)
COMMON = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
    "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}
PAGE_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
JSON_ACCEPT = "application/json, text/plain, */*"


def page_headers(method: str, target: URL, referer: URL | None) -> dict[str, str]:
    """A page opened by an address, a link, a form or a redirect."""

    headers = {
        **COMMON,
        "Accept": PAGE_ACCEPT,
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-User": "?1",
    }
    if referer is None:
        headers["Sec-Fetch-Site"] = "none"
        return headers
    same = referer.origin() == target.origin()
    headers["Sec-Fetch-Site"] = "same-origin" if same else "cross-site"
    # Another host gets the origin only: an address of a login carries its codes.
    headers["Referer"] = str(referer.with_fragment(None)) if same else f"{referer.origin()}/"
    if method == "POST":
        headers["Origin"] = str(referer.origin())
    return headers


def call_headers(ebok: str, referer: str) -> dict[str, str]:
    """A call of the page's script to its own host."""

    return {
        **COMMON,
        "Accept": JSON_ACCEPT,
        "Origin": ebok,
        "Referer": referer,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    }
