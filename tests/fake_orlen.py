"""A simulated Orlen: eBOK and the ORLEN ID login pages on one local server.

All data is invented for the tests - no real account, reading or bill.
The flow follows the public description of the service: eBOK starts the login,
ORLEN ID shows the password form, then (for an unknown device) the SMS code form,
then eBOK gives its token for the device id.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import secrets
from typing import Any

from aiohttp import web

USERNAME = "test@example.com"
PASSWORD = "haslo-testowe"
CODE = "123456"
METER = "8018000000000000000001"
OSD = "PPG0000001"
# The token of eBOK lives about an hour after the last answered call.
TOKEN_LIFETIME = timedelta(hours=1)

LOGIN_PAGE = """<html><body><div id="kc-content">
<form id="kc-form-login" method="post"
 action="/realms/oid/login-actions/authenticate?session_code=s1&amp;execution=e1&amp;tab_id=t1">
<input tabindex="1" id="username" name="username" type="text" autocomplete="off"/>
<input tabindex="2" id="password" name="password" type="password" autocomplete="off"/>
<input type="hidden" id="id-hidden-input" name="credentialId"/>
<input tabindex="4" name="login" id="kc-login" type="submit" value="Zaloguj"/>
</form>{error}</div></body></html>"""

CODE_PAGE = """<html><body><div id="kc-content">
<form id="kc-sms-code-login-form" method="post"
 action="/realms/oid/login-actions/authenticate?session_code=s2&amp;execution=sms&amp;tab_id=t1">
<input id="code" name="{field}" type="text" autocomplete="one-time-code" autofocus/>
<input type="hidden" name="trust_device" value="on"/>
<input name="login" type="submit" value="Dalej"/>
</form>{error}</div></body></html>"""

OFFER_PAGE = """<html><body><div id="kc-content">
<form id="kc-2fa-offer" method="post"
 action="/realms/oid/login-actions/required-action?session_code=s3&amp;execution=offer">
<input type="hidden" name="offer" value="sms"/>
<input name="ENABLE_2FA" type="submit" value="Wlacz"/>
<input name="CANCEL_2FA" type="submit" value="Pomin"/>
</form></div></body></html>"""

CAPTCHA = '<div class="g-recaptcha" data-sitekey="test-key"></div>'

UNKNOWN_PAGE = "<html><body><p>Nowy wygląd strony logowania.</p></body></html>"


def reading(day: str, value: float, wear: float | None, kind: str = "Receiver",
            status: str = "ROZL") -> dict[str, Any]:
    return {
        "ReadingDateLocal": f"{day}T00:00:00",
        "ReadingDateUtc": f"{day}T00:00:00",
        "Value": value,
        "Wear": wear,
        "Type": kind,
        "Status": status,
        "MeterNumber": "M0001",
    }


def invoice(number: str, issued: str, start: str, end: str, deadline: str, gross: float,
            to_pay: float, paid: bool, m3: float, kwh: float, kind: str = "R") -> dict[str, Any]:
    return {
        "Number": number,
        "Date": f"{issued}T00:00:00",
        "StartDate": f"{start}T00:00:00",
        "EndDate": f"{end}T00:00:00",
        "PayingDeadlineDate": f"{deadline}T00:00:00",
        "GrossAmount": gross,
        "AmountToPay": to_pay,
        "IsPaid": paid,
        "WearM3": m3,
        "WearKWH": kwh,
        "Type": kind,
        "IsCreditNote": False,
        "IdPP": OSD,
    }


def default_readings() -> list[dict[str, Any]]:
    return [
        reading("2026-06-02", 1000.0, None),
        reading("2026-08-03", 1040.0, 40.0, kind="Estimated", status="SZAC"),
        reading("2026-10-05", 1100.0, 60.0),
        reading("2026-11-04", 1180.0, 80.0),
        reading("2026-12-02", 1300.0, 120.0),
    ]


def default_invoices() -> list[dict[str, Any]]:
    return [
        invoice("F/1/2026", "2026-11-06", "2026-10-05", "2026-11-03", "2026-11-20",
                400.0, 0.0, True, 80.0, 950.0),
        invoice("F/2/2026", "2026-12-03", "2026-11-04", "2026-12-01", "2026-12-17",
                600.0, 600.0, False, 120.0, 1428.0),
    ]


def ppg_invoices() -> list[dict[str, Any]]:
    """The monthly bills of the kind PPG: one paid, one waiting."""

    return [
        invoice("G/1/2026", "2026-11-06", "2026-10-05", "2026-11-03", "2026-11-20",
                450.0, 0.0, True, 90.0, 1035.0, "PPG"),
        invoice("G/2/2026", "2026-12-04", "2026-11-04", "2026-12-01", "2026-12-21",
                550.0, 550.0, False, 110.0, 1265.0, "PPG"),
    ]


@dataclass
class FakeOrlen:
    """State of the simulated service; tests change it to steer the answers."""

    base: str = ""
    require_code: bool = True
    code_field: str = "code"
    locked: bool = False
    login_page_changed: bool = False
    # "login": the captcha on the login page; "after": shown after the password.
    captcha: str | None = None
    readings: list[dict[str, Any]] = field(default_factory=default_readings)
    invoices: list[dict[str, Any]] = field(default_factory=default_invoices)
    send_code: int = 0
    # Counters the tests read.
    init_logins: int = 0
    password_posts: int = 0
    sms_sent: int = 0
    api_calls: int = 0
    sent_readings: list[dict[str, Any]] = field(default_factory=list)
    renewals: int = 0
    # The size of the light call that keeps the session: (request, answer) in bytes.
    renew_sizes: list[tuple[int, int]] = field(default_factory=list)
    # No network: every call of eBOK fails (as when the home's internet is down).
    offline: bool = False
    # The full download fails (the list of meters answers 503); the light call works.
    fail_full: bool = False
    # The next sending of the SMS code answers 502 / the next token of eBOK 503
    # (an outage between the steps of a login).
    code_outages: int = 0
    token_outages: int = 0
    # Where eBOK sends the browser after ORLEN ID; other than /home: without a session.
    landing: str = "/home"
    # How the callback replaces a session cookie from before the login: as eBOK may do it.
    old_session: tuple[str, ...] = ()
    session_format: str = "{}"
    # ORLEN ID offers a second login step after the password.
    offer: bool = False
    offer_answers: list[dict[str, str]] = field(default_factory=list)
    # The login of eBOK itself: a ``Code`` it answers with; calls it got.
    ebok_code: int = 0
    ebok_logins: list[dict[str, Any]] = field(default_factory=list)
    # Requests that did not look like the ones of a browser (method, path, what).
    not_browser: list[str] = field(default_factory=list)
    # The page of eBOK was opened before the login began.
    page_opened: bool = False
    begun_from_page: list[bool] = field(default_factory=list)
    token_calls: list[str] = field(default_factory=list)
    ppg_calls: int = 0
    # Internal state: every token with its own expiry, moved an hour ahead by every
    # answered call (the sliding token of eBOK).
    tokens: dict[str, datetime] = field(default_factory=dict)
    identities: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)
    trusted_devices: set[str] = field(default_factory=set)
    pending_device: str | None = None
    pending_redirect: str | None = None
    other_service_logins: int = 0
    seen_passwords: list[str] = field(default_factory=list)

    def expire_tokens(self) -> None:
        self.tokens.clear()

    def keep_tokens(self) -> None:
        """As if the light calls had gone on meanwhile (a jump of the clock)."""

        now = datetime.now(UTC)
        for token in self.tokens:
            self.tokens[token] = now + TOKEN_LIFETIME

    def token_minutes_left(self) -> float | None:
        expiry = self.tokens.get(self._token or "")
        return (expiry - datetime.now(UTC)).total_seconds() / 60 if expiry else None

    def end_sso(self) -> None:
        self.identities.clear()
        self.sessions.clear()

    # -- eBOK ------------------------------------------------------------------

    async def init_login(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.init_logins += 1
        self.begun_from_page.append(self.page_opened)
        if self.locked:
            return web.json_response({"Code": 1025, "Message": "locked"})
        assert body["DeviceId"] == request.cookies.get("pgnig-ebok-device-token")
        self.pending_device = body["DeviceId"]
        return web.json_response(
            {"Code": 0, "RedirectUrl": f"{self.base}/realms/oid/protocol/openid-connect/auth"
                                      "?client_id=ebok&response_type=code&state=st1"}
        )

    async def callback(self, request: web.Request) -> web.Response:
        if self.landing != "/home":
            raise web.HTTPFound(self.landing)
        # A session value as eBOK gives it (base64): "/" and "=" must come back unquoted.
        session = self.session_format.format(secrets.token_hex(8) + "/a+b==")
        self.sessions.add(session)
        response = web.HTTPFound("/home")
        for header in self.old_session:
            response.headers.add("Set-Cookie", header)
        response.headers.add("Set-Cookie", f"ebok_session={session}; path=/; HttpOnly")
        raise response

    async def ebok_login(self, request: web.Request) -> web.Response:
        """The login of eBOK itself: the token at once, no code."""

        assert request.query["api-version"] == "3.0"
        body = await request.json()
        self.ebok_logins.append(body)
        assert body["DeviceId"] == request.cookies.get("pgnig-ebok-device-token")
        if self.ebok_code:
            return web.json_response({"Code": self.ebok_code, "Message": "x"})
        if (body["identificator"], body["accessPin"]) != (USERNAME, PASSWORD):
            return web.Response(status=401)
        token = secrets.token_hex(16)
        self.tokens[token] = datetime.now(UTC) + TOKEN_LIFETIME
        self._token = token
        return self._envelope(Token=token, AutomaticLoginToken="", NewUser=False)

    async def home(self, request: web.Request) -> web.Response:
        """Any address eBOK does not know is its page too (HTTP 200)."""

        self.page_opened = self.page_opened or request.path == "/"
        return web.Response(text="<html><body>eBOK</body></html>", content_type="text/html")

    async def get_token(self, request: web.Request) -> web.Response:
        if self.token_outages:
            self.token_outages -= 1
            raise web.HTTPServiceUnavailable
        self.token_calls.append(request.path)
        raw = request.headers.get("Cookie", "")
        session = next(
            (part.split("=", 1)[1] for part in raw.split("; ") if part.startswith("ebok_session=")),
            None,
        )
        if session not in self.sessions:
            # As eBOK: no session = HTTP 401 with an empty body.
            return web.Response(status=401)
        assert request.headers.get("Accept", "").startswith("application/json")
        assert request.headers.get("Referer", "").endswith("/home")
        token = secrets.token_hex(16)
        self.tokens[token] = datetime.now(UTC) + TOKEN_LIFETIME
        self._token = token
        return web.json_response(
            {"Token": token, "TokenExpireDateUtc": self._expiry()}
        )

    _token: str | None = None

    def _expiry(self) -> str:
        expiry = self.tokens.get(self._token or "") or datetime.now(UTC) + TOKEN_LIFETIME
        return expiry.strftime("%Y-%m-%dT%H:%M:%S")

    def _authorised(self, request: web.Request) -> bool:
        if self.offline:
            raise web.HTTPServiceUnavailable
        self.api_calls += 1
        assert request.query.get("api-version") == "3.0"
        token = request.headers.get("AuthToken") or ""
        expiry = self.tokens.get(token)
        now = datetime.now(UTC)
        if expiry is None or expiry <= now:
            self.tokens.pop(token, None)
            return False
        self.tokens[token] = now + TOKEN_LIFETIME
        self._token = token
        return True

    def _envelope(self, **payload: Any) -> web.Response:
        return web.json_response({"Code": 0, "TokenExpireDateUtc": self._expiry(), **payload})

    async def unread_count(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.json_response(
                {"Message": "Authorization has been denied for this request."}, status=401
            )
        if self.locked:
            return web.json_response({"Code": 1025, "Message": "locked"})
        self.renewals += 1
        expiry = self._expiry()
        # The whole envelope of eBOK (public description of the service), so the
        # measured size is the real one.
        answer = web.json_response({
            "UnreadedCount": 0, "Code": 0, "Message": None, "DisplayToEndUser": False,
            "EndUserMessage": None, "TokenExpireDate": expiry, "TokenExpireDateUtc": expiry,
            "ConfigUpdateDateUtc": "2026-11-20T08:00:00",
        })
        line = f"{request.method} {request.path_qs} HTTP/1.1\r\n"
        headers = sum(len(k) + len(v) + 4 for k, v in request.headers.items())
        self.renew_sizes.append((len(line) + headers + 2, len(answer.body or b"")))
        return answer

    async def ppg_list(self, request: web.Request) -> web.Response:
        self.ppg_calls += 1
        if self.fail_full:
            raise web.HTTPServiceUnavailable
        if not self._authorised(request):
            return web.Response(status=401)
        return self._envelope(PpgList=[{"IdPPG": OSD, "PpNumber": METER, "MeterNumber": "M0001",
                                        "Tariff": "W-3.6"}])

    async def readings_page(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.Response(status=401)
        assert request.query["idPpg"] == METER
        assert request.query["ignoreStartDate"] == "true"
        size, page = int(request.query["pageSize"]), int(request.query["pageNumber"])
        rows = list(reversed(self.readings))[(page - 1) * size: page * size]
        return self._envelope(MeterReadings=rows, HasMoreRecords=page * size < len(self.readings))

    async def invoices_page(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.Response(status=401)
        size, page = int(request.query["pageSize"]), int(request.query["pageNumber"])
        return self._envelope(InvoicesList=self.invoices[(page - 1) * size: page * size])

    async def add_reading(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.Response(status=401)
        body = await request.json()
        if self.send_code:
            return web.json_response({"Code": self.send_code, "Message": "refused"})
        self.sent_readings.append(body)
        return self._envelope(Reading={"MeterNumber": body["OsdNumber"], "Value": body["Value"],
                                       "ReadingDateAddedUtc": "2026-12-05T10:00:00",
                                       "CanBeCancelled": True})

    # -- ORLEN ID -----------------------------------------------------------------

    async def auth(self, request: web.Request) -> web.Response:
        # Another service of ORLEN ID (Energa24 through its identity provider) comes
        # back to its own address; eBOK to its callback.
        redirect = request.query.get("redirect_uri")
        self.pending_redirect = (
            f"{redirect}?code=oc1&state={request.query.get('state', '')}"
            if redirect and request.query.get("client_id") == "energa24-web"
            else None
        )
        if self.pending_redirect:
            self.pending_device = None
            self.other_service_logins += 1
        if request.cookies.get("KEYCLOAK_IDENTITY") in self.identities:
            raise web.HTTPFound(self.pending_redirect or "/auth/oid/callback?code=c1&state=st1")
        if self.login_page_changed:
            return web.Response(text=UNKNOWN_PAGE, content_type="text/html")
        error = CAPTCHA if self.captcha == "login" else ""
        return web.Response(text=LOGIN_PAGE.format(error=error), content_type="text/html")

    async def authenticate(self, request: web.Request) -> web.Response:
        form = await request.post()
        if request.query.get("execution") == "sms":
            if self.code_outages:
                self.code_outages -= 1
                raise web.HTTPBadGateway
            if form.get(self.code_field) != CODE:
                page = CODE_PAGE.format(field=self.code_field,
                                        error='<span id="input-error">Nieprawidłowy kod</span>')
                return web.Response(text=page, content_type="text/html")
            return self._logged_in()
        self.password_posts += 1
        self.seen_passwords.append(str(form.get("password")))
        if self.captcha:
            return web.Response(text=LOGIN_PAGE.format(error=CAPTCHA), content_type="text/html")
        if form.get("username") != USERNAME or form.get("password") != PASSWORD:
            page = LOGIN_PAGE.format(error='<span id="input-error">Nieprawidłowe dane</span>')
            return web.Response(text=page, content_type="text/html")
        if self.require_code and self.pending_device not in self.trusted_devices:
            self.sms_sent += 1
            return web.Response(text=CODE_PAGE.format(field=self.code_field, error=""),
                                content_type="text/html")
        if self.offer:
            return web.Response(text=OFFER_PAGE, content_type="text/html")
        return self._logged_in()

    async def answer_offer(self, request: web.Request) -> web.Response:
        form = await request.post()
        self.offer_answers.append({key: str(value) for key, value in form.items()})
        if "CANCEL_2FA" not in form:
            return web.Response(text=UNKNOWN_PAGE, content_type="text/html")
        return self._logged_in()

    def _logged_in(self) -> web.Response:
        if self.pending_device:
            self.trusted_devices.add(self.pending_device)
        identity = secrets.token_hex(8)
        self.identities.add(identity)
        response = web.HTTPFound(self.pending_redirect or "/auth/oid/callback?code=c1&state=st1")
        response.set_cookie("KEYCLOAK_IDENTITY", identity, path="/realms/oid/")
        raise response

    def _look(self, request: web.Request) -> None:
        """What a browser always sends with a page and a call of the login."""

        if not request.path.startswith(("/auth/", "/realms/")) and request.path not in (
            "/", "/home"
        ):
            return
        sent = request.headers
        call = request.path.startswith(("/auth/get-", "/auth/login", "/auth/oid/init"))
        first = request.path == "/" and request.method == "GET" and not self.page_opened
        checks = {
            "User-Agent": "Mozilla/5.0" in sent.get("User-Agent", ""),
            "Accept-Language": sent.get("Accept-Language", "").startswith("pl"),
            "Accept": sent.get("Accept", "").startswith(
                "application/json" if call else "text/html"
            ),
            "Sec-Fetch-Mode": sent.get("Sec-Fetch-Mode") == ("cors" if call else "navigate"),
            "Referer": first or sent.get("Referer", "").startswith(self.base),
            "Origin": request.method != "POST" or sent.get("Origin") == self.base,
        }
        self.not_browser += [
            f"{request.method} {request.path} {name}" for name, good in checks.items() if not good
        ]

    def app(self) -> web.Application:
        @web.middleware
        async def browser(request: web.Request, handler: Any) -> web.StreamResponse:
            self._look(request)
            return await handler(request)

        app = web.Application(middlewares=[browser])
        app.router.add_post("/auth/oid/init-login", self.init_login)
        app.router.add_post("/auth/login-v3", self.ebok_login)
        app.router.add_get("/auth/oid/callback", self.callback)
        app.router.add_get("/auth/get-auth-token-v2", self.get_token)
        app.router.add_get("/", self.home)
        app.router.add_get("/home", self.home)
        app.router.add_get("/crm/get-ppg-list", self.ppg_list)
        app.router.add_get("/notification/get-unreaded-count", self.unread_count)
        app.router.add_get("/crm/get-all-ppg-readings-for-meter", self.readings_page)
        app.router.add_get("/crm/get-invoices-v2", self.invoices_page)
        app.router.add_post("/crm/add-ppg-reading-v2", self.add_reading)
        app.router.add_get("/realms/oid/protocol/openid-connect/auth", self.auth)
        app.router.add_post("/realms/oid/login-actions/authenticate", self.authenticate)
        app.router.add_post("/realms/oid/login-actions/required-action", self.answer_offer)
        app.router.add_get("/{unknown:.*}", self.home)
        return app
