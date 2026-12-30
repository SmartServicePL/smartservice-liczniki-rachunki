"""Login through the simulated ORLEN ID: forms read from the page, never guessed."""

from __future__ import annotations

import logging

import aiohttp
import pytest
from yarl import URL

from custom_components.smartservice_liczniki.cookies import BrowserCookieJar
from custom_components.smartservice_liczniki.formlogin import describe_step
from custom_components.smartservice_liczniki.orlen.errors import (
    AccountNotLinked,
    CannotConnect,
    CodeRequired,
    EbokCodeError,
    EbokInvalidAuth,
    InvalidAuth,
    InvalidCode,
    LockedOut,
    NoSession,
    PageChanged,
)
from custom_components.smartservice_liczniki.orlen.login import (
    EbokLogin,
    OrlenLogin,
    describe,
    parse_forms,
)

from .fake_orlen import CODE, CODE_PAGE, LOGIN_PAGE, PASSWORD, USERNAME, FakeOrlen

DEVICE = "a" * 32


def session() -> aiohttp.ClientSession:
    # As the integration's own session (new_session).
    return aiohttp.ClientSession(cookie_jar=BrowserCookieJar())


def test_forms_are_read_by_type() -> None:
    login_form = parse_forms(LOGIN_PAGE.format(error=""))[0]
    assert login_form.user_field == "username"
    assert login_form.password_field == "password"
    assert login_form.hidden == {"credentialId": ""}
    code_form = parse_forms(CODE_PAGE.format(field="otp", error=""))[0]
    assert code_form.visible == [("otp", "text")]
    assert code_form.password_field is None


async def test_password_then_sms_code(orlen: FakeOrlen) -> None:
    async with session() as http:
        login = OrlenLogin(http, orlen.base, DEVICE)
        assert await login.start(USERNAME, PASSWORD) is False
        assert orlen.sms_sent == 1
        with pytest.raises(InvalidCode):
            await login.submit_code("000000")
        # The code form stays: the person can type the code again.
        assert await login.submit_code(f" {CODE} ") is True
        token = await login.fetch_token()
        assert token.token in orlen.tokens
        assert token.expires is not None
        assert DEVICE in orlen.trusted_devices


@pytest.mark.parametrize("field", ["otp", "smsCode", "kod"])
async def test_code_field_name_comes_from_the_page(orlen: FakeOrlen, field: str) -> None:
    orlen.code_field = field
    async with session() as http:
        login = OrlenLogin(http, orlen.base, DEVICE)
        assert await login.start(USERNAME, PASSWORD) is False
        assert await login.submit_code(CODE) is True


async def test_trusted_device_needs_no_sms(orlen: FakeOrlen) -> None:
    orlen.trusted_devices.add(DEVICE)
    async with session() as http:
        assert await OrlenLogin(http, orlen.base, DEVICE).start(USERNAME, PASSWORD) is True
    assert orlen.sms_sent == 0


async def test_living_session_logs_in_without_the_form(orlen: FakeOrlen) -> None:
    orlen.trusted_devices.add(DEVICE)
    async with session() as http:
        assert await OrlenLogin(http, orlen.base, DEVICE).start(USERNAME, PASSWORD)
        assert orlen.password_posts == 1
        assert await OrlenLogin(http, orlen.base, DEVICE).start(USERNAME, PASSWORD)
        assert orlen.password_posts == 1


async def test_wrong_password(orlen: FakeOrlen) -> None:
    async with session() as http:
        with pytest.raises(InvalidAuth):
            await OrlenLogin(http, orlen.base, DEVICE).start(USERNAME, "zle")
    assert orlen.password_posts == 1


async def test_lockout_1025(orlen: FakeOrlen) -> None:
    orlen.locked = True
    async with session() as http:
        with pytest.raises(LockedOut):
            await OrlenLogin(http, orlen.base, DEVICE).start(USERNAME, PASSWORD)
    assert orlen.password_posts == 0


async def test_changed_login_page_is_named(orlen: FakeOrlen) -> None:
    orlen.login_page_changed = True
    async with session() as http:
        with pytest.raises(PageChanged):
            await OrlenLogin(http, orlen.base, DEVICE).start(USERNAME, PASSWORD)


async def test_an_outage_names_the_step_never_the_code(orlen: FakeOrlen) -> None:
    async with session() as http:
        login = OrlenLogin(http, orlen.base, DEVICE)
        assert await login.start(USERNAME, PASSWORD) is False
        orlen.code_outages = 1
        with pytest.raises(CannotConnect) as sending:
            await login.submit_code(CODE)
        # For the log: the status and the path of the step, never its query.
        assert str(sending.value).startswith("HTTP 502 /")
        assert CODE not in str(sending.value) and "?" not in str(sending.value)
        assert login.waiting_code is False, "the code form is used up"
        assert await login.start(USERNAME, PASSWORD) is False
        assert await login.submit_code(CODE) is True
        orlen.token_outages = 1
        with pytest.raises(CannotConnect) as token:
            await login.fetch_token()
        assert str(token.value) == "HTTP 503 /auth/get-auth-token-v2"


async def _logged_in(http: aiohttp.ClientSession, orlen: FakeOrlen) -> OrlenLogin:
    login = OrlenLogin(http, orlen.base, DEVICE)
    assert await login.start(USERNAME, PASSWORD) is False
    assert await login.submit_code(CODE) is True
    return login


async def test_token_is_asked_from_the_home_page_with_json(orlen: FakeOrlen) -> None:
    async with session() as http:
        token = await (await _logged_in(http, orlen)).fetch_token()
    assert token.token
    assert orlen.token_calls == ["/auth/get-auth-token-v2"]


async def test_no_session_is_described_without_content(orlen: FakeOrlen) -> None:
    async with session() as http:
        login = await _logged_in(http, orlen)
        orlen.sessions.clear()
        with pytest.raises(CannotConnect) as refused:
            await login.fetch_token()
    text = str(refused.value)
    assert text.startswith("no session: HTTP 401 /auth/get-auth-token-v2 ")
    assert "0 B, empty" in text
    assert DEVICE not in text and CODE not in text and "?" not in text
    assert orlen.token_calls == ["/auth/get-auth-token-v2"]


async def test_quoted_session_cookie_is_not_a_session(orlen: FakeOrlen) -> None:
    # aiohttp quotes a cookie with "/" or "=" unless told not to; eBOK does not unquote.
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
        login = await _logged_in(http, orlen)
        with pytest.raises(CannotConnect, match=r"^no session: HTTP 401"):
            await login.fetch_token()


def test_answers_are_described_by_shape_only() -> None:
    assert describe(200, "/p", "text/html", b"<html>tok</html>", None) == (
        "HTTP 200 /p text/html 16 B, not JSON"
    )
    assert describe(
        200, "/p", "application/json", b'{"Token":"x","Code":0}', {"Token": "x", "Code": 0}
    ) == "HTTP 200 /p application/json 22 B, keys Code,Token"
    assert describe(200, "/p", "", b'"x"', "x") == "HTTP 200 /p - 3 B, str"


# -- the end of a login outside the account -------------------------------------------


async def test_the_page_of_ebok_is_opened_before_the_login(orlen: FakeOrlen) -> None:
    async with session() as http:
        await _logged_in(http, orlen)
    assert orlen.begun_from_page == [True]


@pytest.mark.parametrize("landing", [
    "/?show=modal",
    "/aktywuj-oid/?state=tajny-stan",
    "/aktywuj-oid?state=tajny-stan",
    "/?action=login&connect=true&email=test%40example.com&state=tajny-stan",
    "/?action=login&error=1",
    "/?error=1006",
    "/?error=1700",
    "/?error=1701",
])
async def test_an_account_not_linked_has_its_own_failure(orlen: FakeOrlen, landing: str) -> None:
    orlen.landing = landing
    async with session() as http:
        login = await _logged_in(http, orlen)
        with pytest.raises(AccountNotLinked) as refused:
            await login.fetch_token()
    assert refused.value.key == "orlen_not_linked"
    assert str(refused.value).startswith("no session: HTTP 401 /auth/get-auth-token-v2 ")


@pytest.mark.parametrize("landing", ["/?error=1", "/", "/kontakt"])
async def test_another_end_without_a_session_is_not_called_so(
    orlen: FakeOrlen, landing: str
) -> None:
    orlen.landing = landing
    async with session() as http:
        login = await _logged_in(http, orlen)
        with pytest.raises(NoSession, match=r"^no session: HTTP 401 /auth/get-auth") as refused:
            await login.fetch_token()
    assert refused.value.key == "orlen_no_session"


async def test_the_log_has_the_steps_after_the_code_and_no_value(
    orlen: FakeOrlen, caplog: pytest.LogCaptureFixture
) -> None:
    orlen.landing = "/?action=login&connect=true&email=test%40example.com&state=tajny-stan"
    with caplog.at_level(logging.WARNING):
        async with session() as http:
            login = await _logged_in(http, orlen)
            with pytest.raises(AccountNotLinked):
                await login.fetch_token()
    lines = [r.getMessage() for r in caplog.records if "Login: steps" in r.getMessage()]
    assert lines == [
        "Login: steps - GET 127.0.0.1/ 200; "
        "POST 127.0.0.1/auth/oid/init-login 200 params api-version; "
        "GET 127.0.0.1/realms/oid/protocol/openid-connect/auth 200"
        " params client_id,response_type,state; "
        "POST 127.0.0.1/realms/oid/login-actions/authenticate 200"
        " params execution,session_code,tab_id; "
        "POST 127.0.0.1/realms/oid/login-actions/authenticate 302"
        " params execution,session_code,tab_id cookies KEYCLOAK_IDENTITY; "
        "GET 127.0.0.1/auth/oid/callback 302 params code,state; "
        "GET 127.0.0.1/ 200 params action,connect,email,state; "
        "GET 127.0.0.1/home 200; "
        "GET 127.0.0.1/auth/get-auth-token-v2 401 params api-version,deviceId; "
        "held for eBOK: pgnig-ebok-device-token"
    ]
    for secret in (CODE, PASSWORD, USERNAME, "example", DEVICE, "tajny", "c1", "st1"):
        assert secret not in lines[0]
    assert not any(identity in lines[0] for identity in orlen.identities)


async def test_a_good_login_leaves_no_steps_in_the_log(
    orlen: FakeOrlen, caplog: pytest.LogCaptureFixture
) -> None:
    async with session() as http:
        login = await _logged_in(http, orlen)
        assert (await login.fetch_token()).token
    assert login.trail and "Login: steps" not in caplog.text


def test_a_code_in_a_path_or_a_name_is_hidden() -> None:
    url = URL("https://ebok.example/aktywacja/9f3kD82hs71kQ?5f0c9d1e77=1&state=x")
    step = describe_step("GET", url, 302, [
        "ebok_session=tajne; path=/",
        ".AspNetCore.OpenIdConnect.Nonce.CfDJ8Kq3vZr9XwYtB2mN7pLsD4fG6hJ=N; path=/",
    ])
    assert step == (
        "GET ebok.example/aktywacja/… 302 params state,…"
        " cookies .AspNetCore.OpenIdConnect.Nonce.…,ebok_session"
    )
    removed = describe_step("GET", URL("https://ebok.example/"), 200, [
        "old=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/",
    ])
    assert removed == "GET ebok.example/ 200 cookies -old"


# -- the session of eBOK as a browser keeps it ---------------------------------------


@pytest.mark.parametrize("old", [
    ("ebok_session=; max-age=0; path=/",),
    ("ebok_session=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/",),
    ("ebok_session=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/auth/get-auth-token-v2",),
])
@pytest.mark.parametrize("form", ["{}", '"{}"', "{} x", '{{"id":"{}"}}'])
async def test_the_session_is_what_ebok_set(
    orlen: FakeOrlen, old: tuple[str, ...], form: str
) -> None:
    """A cookie from before the login removed next to the new one, and a value in any
    form: the token comes."""

    orlen.old_session, orlen.session_format = old, form
    async with session() as http:
        assert (await (await _logged_in(http, orlen)).fetch_token()).token


async def test_every_request_of_the_login_looks_like_the_browser(orlen: FakeOrlen) -> None:
    async with session() as http:
        await (await _logged_in(http, orlen)).fetch_token()
    assert orlen.password_posts == 1 and orlen.token_calls
    assert orlen.not_browser == []


async def test_the_offer_of_a_second_step_is_left_for_later(orlen: FakeOrlen) -> None:
    orlen.offer, orlen.require_code = True, False
    async with session() as http:
        login = OrlenLogin(http, orlen.base, DEVICE)
        assert await login.start(USERNAME, PASSWORD) is True
        assert (await login.fetch_token()).token
    # Only "later" is answered; the button that turns it on is never sent.
    assert orlen.offer_answers == [{"offer": "sms", "CANCEL_2FA": "Pomin"}]


# -- the login of eBOK itself ------------------------------------------------------------


async def test_the_ebok_login_gives_the_token_without_a_code(orlen: FakeOrlen) -> None:
    async with session() as http:
        login = EbokLogin(http, orlen.base, DEVICE)
        assert await login.start(USERNAME, PASSWORD) is True
        info = await login.fetch_token()
        assert not login.waiting_code
        with pytest.raises(CodeRequired):
            await login.submit_code(CODE)
    assert info.token in orlen.tokens and info.expires is not None
    assert orlen.ebok_logins == [{
        "identificator": USERNAME, "accessPin": PASSWORD, "rememberLogin": False,
        "DeviceId": DEVICE, "DeviceName": "Home Assistant", "DeviceType": "Web",
    }]
    assert (orlen.init_logins, orlen.sms_sent, orlen.token_calls) == (0, 0, [])
    assert orlen.not_browser == []


async def test_a_refused_ebok_login_is_named(orlen: FakeOrlen) -> None:
    async with session() as http:
        login = EbokLogin(http, orlen.base, DEVICE)
        with pytest.raises(EbokInvalidAuth) as refused:
            await login.start(USERNAME, "zle")
        assert refused.value.key == "ebok_invalid_auth"
        assert USERNAME not in str(refused.value) and "zle" not in str(refused.value)
        for code, error in (
            (1005, EbokInvalidAuth), (1015, EbokInvalidAuth), (1025, LockedOut),
            (1018, EbokCodeError), (1011, EbokCodeError), (1, EbokCodeError),
        ):
            orlen.ebok_code = code
            with pytest.raises(error):
                await login.start(USERNAME, PASSWORD)
        with pytest.raises(CannotConnect):
            await login.fetch_token()
