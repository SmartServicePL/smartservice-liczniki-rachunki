"""The cookies of a session go back exactly as a browser sends them."""

from __future__ import annotations

import email.message
import http.cookiejar
import itertools
import json
import urllib.request

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest
from yarl import URL

from custom_components.smartservice_liczniki.cookies import BrowserCookieJar
from custom_components.smartservice_liczniki.session import export_cookies, import_cookies

CALLBACK = "https://ebok.example.pl/auth/oid/callback?code=1"
CALL = "https://ebok.example.pl/auth/get-auth-token-v2"
GONE = "Thu, 01 Jan 1970 00:00:00 GMT"
LATER = "Wed, 30 Dec 2099 10:00:00 GMT"


def held(jar: aiohttp.CookieJar, url: str = CALL) -> list[tuple[str, str]]:
    return [(m.key, m.coded_value) for m in jar.filter_cookies(URL(url)).values()]


def names(jar: aiohttp.CookieJar, url: str = CALL) -> set[str]:
    return {name for name, _value in held(jar, url)}


def after(*answers: list[str]) -> list[tuple[str, str]]:
    jar = BrowserCookieJar()
    for headers in answers:
        jar.update_cookies_from_headers(headers, URL(CALLBACK))
    return held(jar)


def reference(*answers: list[str]) -> list[tuple[str, str]]:
    """The same through the jar of the standard library."""

    jar = http.cookiejar.CookieJar()
    for headers in answers:
        message = email.message.Message()
        for header in headers:
            message["Set-Cookie"] = header
        answer = type("Answer", (), {"info": lambda self, m=message: m})()
        jar.extract_cookies(answer, urllib.request.Request(CALLBACK))
    request = urllib.request.Request(CALL)
    jar.add_cookie_header(request)
    sent = request.get_header("Cookie")
    pairs = (part.partition("=") for part in sent.split("; ")) if sent else ()
    return [(name, value) for name, _, value in pairs]


async def test_a_removed_cookie_does_not_go_back() -> None:
    assert after(["s=old; path=/"], [f"s=; expires={GONE}; path=/"]) == []
    assert after(["s=old; path=/"], ["s=; max-age=0; path=/"]) == []


async def test_a_cookie_removed_and_set_in_one_answer_stays() -> None:
    assert after(["s=; max-age=0; path=/", "s=new; path=/"]) == [("s", "new")]
    assert after([f"s=; expires={GONE}; path=/", "s=new; path=/"]) == [("s", "new")]


async def test_a_removed_copy_of_another_scope_does_not_hide_the_living_one() -> None:
    assert after(["s=live; domain=.example.pl; path=/", f"s=; expires={GONE}; path=/"]) == [
        ("s", "live")
    ]


@pytest.mark.usefixtures("local_sockets")
async def test_two_of_one_name_both_go_the_longer_path_first() -> None:
    seen: list[str] = []

    async def page(request: web.Request) -> web.Response:
        seen.append(request.headers.get("Cookie", ""))
        answer = web.Response()
        for header in ("s=1; path=/", "s=2; path=/auth", "a=3; path=/"):
            answer.headers.add("Set-Cookie", header)
        return answer

    app = web.Application()
    app.router.add_get("/auth/x", page)
    async with (
        TestServer(app, host="127.0.0.1") as server,
        aiohttp.ClientSession(cookie_jar=BrowserCookieJar()) as http_session,
    ):
        for _ in range(2):
            async with http_session.get(server.make_url("/auth/x")):
                pass
    assert seen == ["", "a=3; s=2; s=1"]


async def test_a_cookie_set_again_without_an_end_has_no_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jar = BrowserCookieJar()
    jar.update_cookies_from_headers(["s=a; max-age=60; path=/"], URL(CALLBACK))
    jar.update_cookies_from_headers(["s=b; path=/", "t=c; max-age=60; path=/"], URL(CALLBACK))
    import custom_components.smartservice_liczniki.cookies as cookies

    now = cookies.time.time()
    monkeypatch.setattr(cookies.time, "time", lambda: now + 120)
    assert held(jar) == [("s", "b")] and len(jar) == 1


@pytest.mark.parametrize("value", [
    "plain", '"in/quotes=="', "CfDJ8%2Fabc%2B==", '{"a":1,"b":"c d"}', "a b", "x|y@z", "zażółć",
    '"half', "", "a=b=c",
])
@pytest.mark.usefixtures("local_sockets")
async def test_a_value_goes_back_unchanged(value: str) -> None:
    """Over the wire as well, and after a restart (kept as text)."""

    seen: list[str] = []

    async def page(request: web.Request) -> web.Response:
        seen.append(request.headers.get("Cookie", ""))
        return web.Response(headers={"Set-Cookie": f"s={value}; path=/; HttpOnly"})

    app = web.Application()
    app.router.add_get("/", page)
    async with (
        TestServer(app, host="127.0.0.1") as server,
        aiohttp.ClientSession(cookie_jar=BrowserCookieJar()) as http_session,
        aiohttp.ClientSession(cookie_jar=BrowserCookieJar()) as later,
    ):
        address = str(server.make_url("/"))
        for _ in range(2):
            async with http_session.get(address):
                pass
        import_cookies(later, json.loads(json.dumps(export_cookies(http_session))), address)
        async with later.get(address):
            pass
    assert seen == ["", f"s={value}", f"s={value}"]


async def test_a_cookie_goes_only_where_it_belongs() -> None:
    jar = BrowserCookieJar()
    jar.update_cookies_from_headers([
        "host=1; path=/", "wide=1; domain=example.pl; path=/", "deep=1; path=/auth",
        "default=1", "safe=1; path=/; secure", "foreign=1; domain=other.pl; path=/",
        "part=1; domain=bok.example.pl; path=/", "no-value", "=empty; path=/",
    ], URL(CALLBACK))
    assert names(jar) == {"host", "wide", "deep", "safe"}
    assert names(jar, "https://ebok.example.pl/auth/oid/x") == {
        "host", "wide", "deep", "safe", "default"
    }
    assert names(jar, "https://ebok.example.pl/authority") == {"host", "wide", "safe"}
    assert names(jar, "http://ebok.example.pl/") == {"host", "wide"}
    assert names(jar, "https://oid.example.pl/") == {"wide"}
    assert held(jar, "https://example.pl.evil.com/") == []
    jar.clear_domain("ebok.example.pl")
    assert names(jar) == {"wide"}
    jar.clear()
    assert len(jar) == 0


async def test_the_same_as_the_standard_library() -> None:
    """Three answers in every order: what is held is what the reference sends. One cookie an
    answer - of two in one answer the reference takes the removals first."""

    pool = [
        "s=1; path=/", "s=2; path=/auth", "s=3; domain=.example.pl; path=/",
        f"s=4; path=/; expires={LATER}; secure", "s=5; max-age=3600; path=/",
        f"s=; expires={GONE}; path=/", "s=; max-age=0; path=/",
        f"s=; expires={GONE}; domain=.example.pl; path=/", "t=a/b+c==; path=/",
        "s=6", "s=7; path=/auth/oid", "s=8; domain=other.pl; path=/",
    ]
    for first, second, third in itertools.product(pool, repeat=3):
        answers = ([first], [second], [third])
        assert sorted(after(*answers)) == sorted(reference(*answers)), answers
