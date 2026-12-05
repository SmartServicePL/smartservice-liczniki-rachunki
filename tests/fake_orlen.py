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
            to_pay: float, paid: bool, m3: float, kwh: float) -> dict[str, Any]:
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
        "Type": "R",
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
    # Internal state.
    tokens: set[str] = field(default_factory=set)
    identities: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)
    trusted_devices: set[str] = field(default_factory=set)
    pending_device: str | None = None
    seen_passwords: list[str] = field(default_factory=list)

    def expire_tokens(self) -> None:
        self.tokens.clear()

    def end_sso(self) -> None:
        self.identities.clear()
        self.sessions.clear()

    # -- eBOK ------------------------------------------------------------------

    async def init_login(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.init_logins += 1
        if self.locked:
            return web.json_response({"Code": 1025, "Message": "locked"})
        assert body["DeviceId"] == request.cookies.get("pgnig-ebok-device-token")
        self.pending_device = body["DeviceId"]
        return web.json_response(
            {"Code": 0, "RedirectUrl": f"{self.base}/realms/oid/protocol/openid-connect/auth"
                                      "?client_id=ebok&response_type=code&state=st1"}
        )

    async def callback(self, request: web.Request) -> web.Response:
        session = secrets.token_hex(8)
        self.sessions.add(session)
        response = web.HTTPFound("/?show=modal")
        response.set_cookie("ebok_session", session)
        raise response

    async def home(self, request: web.Request) -> web.Response:
        return web.Response(text="<html><body>eBOK</body></html>", content_type="text/html")

    async def get_token(self, request: web.Request) -> web.Response:
        if request.cookies.get("ebok_session") not in self.sessions:
            return web.json_response({"Code": 2, "Message": "no session"})
        token = secrets.token_hex(16)
        self.tokens.add(token)
        return web.json_response(
            {"Token": token, "TokenExpireDateUtc": self._expiry()}
        )

    def _expiry(self) -> str:
        return (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")

    def _authorised(self, request: web.Request) -> bool:
        self.api_calls += 1
        assert request.query.get("api-version") == "3.0"
        return request.headers.get("AuthToken") in self.tokens

    def _envelope(self, **payload: Any) -> web.Response:
        return web.json_response({"Code": 0, "TokenExpireDateUtc": self._expiry(), **payload})

    async def ppg_list(self, request: web.Request) -> web.Response:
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
        if request.cookies.get("KEYCLOAK_IDENTITY") in self.identities:
            raise web.HTTPFound("/auth/oid/callback?code=c1&state=st1")
        if self.login_page_changed:
            return web.Response(text=UNKNOWN_PAGE, content_type="text/html")
        error = CAPTCHA if self.captcha == "login" else ""
        return web.Response(text=LOGIN_PAGE.format(error=error), content_type="text/html")

    async def authenticate(self, request: web.Request) -> web.Response:
        form = await request.post()
        if request.query.get("execution") == "sms":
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
        return self._logged_in()

    def _logged_in(self) -> web.Response:
        if self.pending_device:
            self.trusted_devices.add(self.pending_device)
        identity = secrets.token_hex(8)
        self.identities.add(identity)
        response = web.HTTPFound("/auth/oid/callback?code=c1&state=st1")
        response.set_cookie("KEYCLOAK_IDENTITY", identity, path="/realms/oid/")
        raise response

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/auth/oid/init-login", self.init_login)
        app.router.add_get("/auth/oid/callback", self.callback)
        app.router.add_get("/auth/get-auth-token-v2", self.get_token)
        app.router.add_get("/", self.home)
        app.router.add_get("/crm/get-ppg-list", self.ppg_list)
        app.router.add_get("/crm/get-all-ppg-readings-for-meter", self.readings_page)
        app.router.add_get("/crm/get-invoices-v2", self.invoices_page)
        app.router.add_post("/crm/add-ppg-reading-v2", self.add_reading)
        app.router.add_get("/realms/oid/protocol/openid-connect/auth", self.auth)
        app.router.add_post("/realms/oid/login-actions/authenticate", self.authenticate)
        return app
