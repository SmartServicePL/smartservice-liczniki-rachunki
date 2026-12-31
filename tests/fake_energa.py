"""A simulated Energa: the Keycloak of Energa24 (realm Energa-Selfcare, the identity
provider to the simulated ORLEN ID), its API, and Mój Licznik (the API of the mobile
application and the portal's form). All data is invented for the tests.

The flow follows the public description of the services.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
import hashlib
import json
import secrets
import socket
import struct
import sys
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from aiohttp import web

E24_USER = "prad@example.com"
E24_PASSWORD = "haslo-energa"
E24_CODE = "654321"
ACCOUNT = "1000000001"
CLIENT = "9900000001"
PPE = "590000000000000001"
ML_USER = "licznik@example.com"
ML_PASSWORD = "haslo-licznik"
METER_ID = "12345"
ZONE = ZoneInfo("Europe/Warsaw")
REALM = "/auth/realms/Energa-Selfcare"
ACCESS_LIFETIME = 300
REFRESH_LIFETIME = 1800

E24_LOGIN_PAGE = """<html><body><div id="kc-content">
<form id="kc-form-login" method="post"
 action="{realm}/login-actions/authenticate?session_code=e1&amp;execution=pw&amp;tab_id=t1">
<input id="username" name="username" type="text"/>
<input id="password" name="password" type="password"/>
<input name="login" type="submit" value="Zaloguj"/>
</form>
<a id="social-keycloak-oidc"
 href="{realm}/broker/keycloak-oidc/login?session_code=e1">Kontynuuj z ORLEN ID</a>
{error}</div></body></html>"""

E24_CODE_PAGE = """<html><body><form id="kc-otp-login-form" method="post"
 action="{realm}/login-actions/authenticate?session_code=e2&amp;execution=otp&amp;tab_id=t1">
<input id="otp" name="otp" type="text" autocomplete="one-time-code"/>
<input name="login" type="submit" value="Dalej"/>
</form>{error}</body></html>"""

FIRST_BROKER_PAGE = """<html><body><div id="kc-content">
<p>Uzupełnij dane konta</p>
<form id="kc-update-profile-form" method="post"
 action="{realm}/login-actions/first-broker-login?session_code=fb&amp;execution=rp">
<input id="username" name="username" type="text" value="nowy"/>
<input id="email" name="email" type="text" value="nowy@example.com"/>
<input id="firstName" name="firstName" type="text"/>
<input id="lastName" name="lastName" type="text"/>
<input type="submit" value="Dalej"/>
</form></div></body></html>"""

CAPTCHA = '<div class="g-recaptcha" data-sitekey="test-key"></div>'


def jwt(claims: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        raw = json.dumps(value).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.c2ln"


def bill(number: str, issued: str, amount: float, status: str,
         payment: str | None) -> dict[str, Any]:
    return {
        "documentId": f"DOC-{number}",
        "invoiceNumber": f"FV/{number}",
        "documentTitle": "Faktura VAT",
        "issueDate": issued,
        "paymentDate": payment,
        "invoiceAmount": amount,
        "status": status,
        "dmsId": None,
        "accruedInterest": 0.0,
        "buttonStatus": {"shouldShow": False, "validDocument": False},
    }


def default_bills() -> list[dict[str, Any]]:
    return [
        bill("2026/10/1", "2026-10-15", 210.40, "PAID", "2026-10-28"),
        bill("2026/11/1", "2026-11-15", 198.75, "PAID", "2026-11-27"),
        bill("2026/12/1", "2026-12-02", 245.10, "UNPAID", None),
    ]


@dataclass
class FakeEnerga24:
    base: str = ""
    oid_base: str = ""
    # The ORLEN ID account has an account of Energa24 linked with it.
    orlen_linked: bool = True
    native_code: bool = False
    captcha: bool = False
    password: str = E24_PASSWORD
    bills: list[dict[str, Any]] = field(default_factory=default_bills)
    # Counters the tests read.
    password_posts: int = 0
    broker_starts: int = 0
    first_broker_pages: int = 0
    refreshes: int = 0
    dashboard_calls: int = 0
    api_calls: int = 0
    seen_queries: list[str] = field(default_factory=list)
    offline: bool = False
    # Internal state.
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    access: dict[str, datetime] = field(default_factory=dict)
    refresh: dict[str, datetime] = field(default_factory=dict)

    def end_session(self) -> None:
        """Energa24 ends every session (the refresh tokens)."""

        self.refresh.clear()
        self.access.clear()

    def _session(self, request: web.Request) -> dict[str, Any]:
        return self.sessions.setdefault(request.cookies.get("AUTH_SESSION_ID", ""), {})

    async def auth(self, request: web.Request) -> web.Response:
        self.seen_queries.append(request.query_string)
        query = request.query
        redirect = query.get("redirect_uri", "")
        if query.get("code_challenge_method") != "S256" or not query.get("code_challenge"):
            raise web.HTTPFound(f"{redirect}?error=invalid_request")
        assert query["client_id"] == "energa-selfcare"
        assert redirect == f"{self.base}/ss/"
        session_id = secrets.token_hex(6)
        self.sessions[session_id] = {
            "challenge": query["code_challenge"],
            "state": query.get("state", ""),
            "redirect": redirect,
        }
        if query.get("kc_idp_hint") == "keycloak-oidc":
            response = web.HTTPFound(f"{REALM}/broker/keycloak-oidc/login?session_code=e1")
        else:
            page = E24_LOGIN_PAGE.format(realm=REALM, error=CAPTCHA if self.captcha else "")
            response = web.Response(text=page, content_type="text/html")
        response.set_cookie("AUTH_SESSION_ID", session_id, path="/auth/realms/Energa-Selfcare/")
        if isinstance(response, web.HTTPFound):
            raise response
        return response

    async def broker_login(self, request: web.Request) -> web.Response:
        self.broker_starts += 1
        target = self.oid_base + "/realms/oid/protocol/openid-connect/auth?" + urlencode({
            "client_id": "energa24-web",
            "response_type": "code",
            "scope": "openid",
            "state": "broker-state",
            "redirect_uri": f"{self.base}{REALM}/broker/keycloak-oidc/endpoint",
        })
        raise web.HTTPFound(target)

    def _finish(self, request: web.Request, sub: str, email: str) -> web.Response:
        session = self._session(request)
        code = secrets.token_hex(8)
        self.codes[code] = {**session, "sub": sub, "email": email}
        query = urlencode({"state": session["state"], "code": code})
        raise web.HTTPFound(f"{session['redirect']}?{query}")

    async def broker_endpoint(self, request: web.Request) -> web.Response:
        assert request.query.get("code") == "oc1"
        if not self.orlen_linked:
            self.first_broker_pages += 1
            raise web.HTTPFound(f"{REALM}/login-actions/first-broker-login?session_code=fb")
        return self._finish(request, "sub-orlen-id", "test@example.com")

    async def first_broker(self, request: web.Request) -> web.Response:
        if request.method == "POST":
            raise AssertionError("the page of linking accounts is never filled in")
        return web.Response(text=FIRST_BROKER_PAGE.format(realm=REALM), content_type="text/html")

    async def authenticate(self, request: web.Request) -> web.Response:
        form = await request.post()
        if request.query.get("execution") == "otp":
            if form.get("otp") != E24_CODE:
                page = E24_CODE_PAGE.format(realm=REALM, error="<span>Zły kod</span>")
                return web.Response(text=page, content_type="text/html")
            return self._finish(request, "sub-energa", E24_USER)
        self.password_posts += 1
        if self.captcha:
            page = E24_LOGIN_PAGE.format(realm=REALM, error=CAPTCHA)
            return web.Response(text=page, content_type="text/html")
        if form.get("username") != E24_USER or form.get("password") != self.password:
            page = E24_LOGIN_PAGE.format(realm=REALM, error="<span>Nieprawidłowe dane</span>")
            return web.Response(text=page, content_type="text/html")
        if self.native_code:
            return web.Response(
                text=E24_CODE_PAGE.format(realm=REALM, error=""), content_type="text/html"
            )
        return self._finish(request, "sub-energa", E24_USER)

    def _tokens(self, sub: str, email: str) -> dict[str, Any]:
        now = datetime.now(UTC)
        access = jwt({"sub": sub, "email": email, "n": secrets.token_hex(4)})
        refresh = secrets.token_hex(12)
        self.access[access] = now + timedelta(seconds=ACCESS_LIFETIME)
        self.refresh[refresh] = now + timedelta(seconds=REFRESH_LIFETIME)
        self._owners[refresh] = (sub, email)
        return {"access_token": access, "expires_in": ACCESS_LIFETIME,
                "refresh_expires_in": REFRESH_LIFETIME, "refresh_token": refresh,
                "token_type": "Bearer"}

    _owners: dict[str, tuple[str, str]] = field(default_factory=dict)

    async def token(self, request: web.Request) -> web.Response:
        if self.offline:
            raise web.HTTPServiceUnavailable
        form = await request.post()
        assert form["client_id"] == "energa-selfcare"
        if form["grant_type"] == "authorization_code":
            pending = self.codes.pop(str(form["code"]), None)
            verifier = str(form.get("code_verifier", ""))
            digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            if (
                pending is None
                or digest.rstrip(b"=").decode() != pending["challenge"]
                or form.get("redirect_uri") != pending["redirect"]
            ):
                return web.json_response({"error": "invalid_grant"}, status=400)
            return web.json_response(self._tokens(pending["sub"], pending["email"]))
        if form["grant_type"] == "refresh_token":
            token = str(form["refresh_token"])
            expiry = self.refresh.pop(token, None)
            if expiry is None or expiry <= datetime.now(UTC):
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.refreshes += 1
            return web.json_response(self._tokens(*self._owners[token]))
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    def _authorised(self, request: web.Request) -> bool:
        if self.offline:
            raise web.HTTPServiceUnavailable
        self.api_calls += 1
        header = request.headers.get("Authorization", "")
        token = header.removeprefix("Bearer ")
        expiry = self.access.get(token)
        if expiry is None or expiry <= datetime.now(UTC):
            return False
        claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
        assert request.headers.get("KeycloakId") == claims["sub"]
        assert request.headers.get("X-Client-Type") == "WEB"
        return True

    async def dashboard(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.Response(status=401)
        self.dashboard_calls += 1
        body = await request.json()
        assert body["keycloakId"]
        return web.json_response({
            "status": "OK",
            "clients": [{
                "clientNumber": CLIENT, "clientName": "JAN TESTOWY", "clientType": "INDIVIDUAL",
                "invoiceProfile": [{
                    "accountNumber": ACCOUNT, "clientNumber": CLIENT,
                    "accountType": "ELECTRICITY", "access": "FULL", "alias": None,
                    "ppes": [{"ppeNumber": PPE, "alias": "Dom", "meterAddress": {}}],
                }],
            }],
            "b2bClients": [], "gasClients": [],
        })

    async def invoices(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.Response(status=401)
        assert request.match_info["client"] == CLIENT
        assert request.match_info["account"] == ACCOUNT
        page, size = int(request.query["page"]), int(request.query["size"])
        start = date.fromisoformat(request.query["localDateFrom"])
        rows = [b for b in self.bills if date.fromisoformat(b["issueDate"]) >= start]
        return web.json_response({"invoices": rows[page * size: (page + 1) * size]})

    async def balance(self, request: web.Request) -> web.Response:
        if not self._authorised(request):
            return web.Response(status=401)
        return web.json_response({"balance": 245.10, "status": "UNPAID", "maxLimitReached": False})

    async def portal(self, request: web.Request) -> web.Response:
        return web.Response(text="<html><body>Energa24</body></html>", content_type="text/html")

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get(f"{REALM}/protocol/openid-connect/auth", self.auth)
        app.router.add_post(f"{REALM}/protocol/openid-connect/token", self.token)
        app.router.add_get(f"{REALM}/broker/keycloak-oidc/login", self.broker_login)
        app.router.add_get(f"{REALM}/broker/keycloak-oidc/endpoint", self.broker_endpoint)
        app.router.add_route("*", f"{REALM}/login-actions/first-broker-login", self.first_broker)
        app.router.add_post(f"{REALM}/login-actions/authenticate", self.authenticate)
        app.router.add_post("/api/dashboard", self.dashboard)
        app.router.add_get("/api/clients/{client}/accounts/{account}/invoices", self.invoices)
        app.router.add_get("/api/clients/{client}/accounts/{account}/balance", self.balance)
        app.router.add_get("/ss/", self.portal)
        return app


# -- Mój Licznik ----------------------------------------------------------------------

ML_LOGIN_PAGE = """<html><body><div id="content">
<form id="loginForm" method="post" action="UserLogin.do">
<input type="hidden" name="_antixsrf" value="x1"/>
<input type="text" name="j_username"/>
<input type="password" name="j_password"/>
<input type="submit" name="loginNow" value="zaloguj się"/>
</form>{captcha}</div></body></html>"""

ML_ACCOUNT_PAGE = """<html><body><div id="content"><table><tbody>
<tr><td><a href="UserData.do?mpc={mpc}&amp;ppe={ppe}">Dom</a></td>
<td><div title="Edytuj"><img ppe="{ppe}" metername="Dom" metersn="SN0001"/></div></td></tr>
</tbody></table></div></body></html>"""

ML_DATA_PAGE = """<html><body><div id="content"><div id="right"><table>
<tr><td class="first"><div>A+ strefa 1</div><div>{day} 00:00</div></td>
<td class="last"><span>{plus}</span></td></tr>
<tr><td class="first"><div>A- strefa 1</div><div>{day} 00:00</div></td>
<td class="last"><span>{minus}</span></td></tr>
</table></div></div></body></html>"""


def hour_value(kind: str, moment: datetime) -> float:
    """Invented energy of one hour (kWh): A+ every hour, A- around noon."""

    local = moment.astimezone(ZONE)
    if kind == "plus":
        return round(0.3 + 0.01 * local.hour, 3)
    return 0.5 if 10 <= local.hour < 15 else 0.0


@dataclass
class FakeMojLicznik:
    base: str = ""
    # The API takes the login in the body of a POST (otherwise 405: the portal's form).
    api_takes_post: bool = True
    captcha: str | None = None  # "api" or "www"
    maintenance: bool = False
    exports: bool = True
    # Days before this one have no data (the meter is newer).
    first_day: date | None = None
    password: str = ML_PASSWORD
    sessions: set[str] = field(default_factory=set)
    logins: int = 0
    password_posts: int = 0
    status_calls: int = 0
    chart_calls: list[tuple[str, date]] = field(default_factory=list)
    seen_queries: list[str] = field(default_factory=list)
    devices: set[str] = field(default_factory=set)
    # Connections cut before the answer: how many of the next requests of "GET SessionStatus",
    # "POST UserLogin"... The request itself has arrived (a password too).
    cuts: dict[str, int] = field(default_factory=dict)
    # "reset" (TCP RST: ClientOSError) or "close" (a plain end: ServerDisconnectedError).
    cut_with: str = "reset"
    # Every request with the port of its connection.
    requests: list[tuple[str, int]] = field(default_factory=list)
    # The portal sends the browser on after a good login.
    www_redirects: bool = False
    # The answer to the login of the API is a redirect (its status) to the maintenance page.
    login_redirects: int | None = None
    hangs: str | None = None
    fails: str | None = None

    @web.middleware
    async def _connection(self, request: web.Request, handler: Any) -> web.StreamResponse:
        name = f"{request.method} {request.path.rsplit('/', 1)[-1].removesuffix('.do')}"
        transport = request.transport
        assert transport is not None
        self.requests.append((name, transport.get_extra_info("peername")[1]))
        if name == self.hangs:
            await asyncio.sleep(1)
        if name == self.fails:
            return web.Response(status=503)
        if self.cuts.get(name, 0) > 0:
            self.cuts[name] -= 1
            await request.read()
            if self.cut_with == "reset":
                sock = transport.get_extra_info("socket")._sock
                sock.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER,
                    struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0),
                )
            transport.abort()
            if self.cut_with == "reset" and sys.platform == "win32":
                sock.close()  # asyncio there would say goodbye (FIN) before closing
            return web.Response()
        return await handler(request)

    def count(self, name: str) -> int:
        return sum(1 for asked, _port in self.requests if asked == name)

    def end_sessions(self) -> None:
        self.sessions.clear()

    def _alive(self, request: web.Request) -> bool:
        return request.cookies.get("JSESSIONID") in self.sessions

    def _new_session(self, response: web.StreamResponse) -> None:
        session = secrets.token_hex(8)
        self.sessions.add(session)
        self.logins += 1
        response.set_cookie("JSESSIONID", session, path="/")

    def _seen(self, request: web.Request) -> None:
        self.seen_queries.append(request.query_string)
        if self.maintenance:
            raise web.HTTPFound("/maintenance.html")

    async def status(self, request: web.Request) -> web.Response:
        self._seen(request)
        self.status_calls += 1
        return web.json_response(
            {"success": True, "warning": None, "error": None,
             "response": {"active": self._alive(request)}}
        )

    async def api_login(self, request: web.Request) -> web.Response:
        self._seen(request)
        if self.login_redirects:
            return web.Response(
                status=self.login_redirects, headers={"Location": "/maintenance.html"}
            )
        if not self.api_takes_post:
            return web.Response(status=405)
        form = await request.post()
        self.password_posts += 1
        assert form["clientOS"] == "ios" and form["notifyService"] == "APNs"
        assert len(str(form["token"])) == 64
        self.devices.add(str(form["token"]))
        if self.captcha == "api":
            return web.json_response({"success": False, "error": "captcha required"})
        if form.get("username") != ML_USER or form.get("password") != self.password:
            return web.json_response({"success": False, "error": "error.login.password"})
        response = web.json_response({"success": True, "token": "", "response": {}})
        self._new_session(response)
        return response

    def _points(self) -> list[dict[str, Any]]:
        stamp = int(datetime.combine(date.today(), time(0), ZONE).timestamp() * 1000)
        measurements = [{"zone": "A+ strefa 1", "value": 11420.5, "date": str(stamp)}]
        objects = [{"obis": "1-0:1.8.0*255", "label": "A+"}]
        if self.exports:
            measurements.append({"zone": "A- strefa 1", "value": 2310.25, "date": str(stamp)})
            objects.append({"obis": "1-0:2.8.0*255", "label": "A-"})
        return [{
            "id": METER_ID, "tariff": "G11", "dev": "SN0001", "name": "Dom",
            "agreementPoints": [{"code": PPE}],
            "lastMeasurements": measurements, "meterObjects": objects,
        }]

    async def user_data(self, request: web.Request) -> web.Response:
        self._seen(request)
        if not self._alive(request):
            return web.Response(status=401)
        return web.json_response({"success": True, "response": {"meterPoints": self._points()}})

    def _chart(self, kind: str, midnight_ms: int, with_tm: bool) -> list[dict[str, Any]]:
        start = datetime.fromtimestamp(midnight_ms / 1000, UTC)
        day = start.astimezone(ZONE).date()
        self.chart_calls.append((kind, day))
        if day >= datetime.now(ZONE).date() or (self.first_day and day < self.first_day):
            return []
        end = datetime.combine(day + timedelta(days=1), time(0), ZONE).astimezone(UTC)
        points = []
        moment = start
        while moment < end:
            point: dict[str, Any] = {"zones": [hour_value(kind, moment), None, None],
                                     "est": False, "cplt": True}
            if with_tm:
                point["tm"] = str(int(moment.timestamp() * 1000))
            points.append(point)
            moment += timedelta(hours=1)
        return points

    async def mchart(self, request: web.Request) -> web.Response:
        self._seen(request)
        if not self._alive(request):
            return web.Response(status=401)
        assert request.query["type"] == "DAY"
        kind = "plus" if request.query["meterObject"].startswith("1-0:1.8.0") else "minus"
        points = self._chart(kind, int(request.query["mainChartDate"]), with_tm=False)
        return web.json_response({"success": True, "response": {"mainChart": points}})

    # -- the portal (the form) --------------------------------------------------------

    async def www_login_page(self, request: web.Request) -> web.Response:
        self._seen(request)
        captcha = '<img name="captcha" src="captcha.png"/>' if self.captcha == "www" else ""
        return web.Response(text=ML_LOGIN_PAGE.format(captcha=captcha), content_type="text/html")

    async def www_login(self, request: web.Request) -> web.Response:
        self._seen(request)
        form = await request.post()
        self.password_posts += 1
        assert form["_antixsrf"] == "x1"
        if form.get("j_username") != ML_USER or form.get("j_password") != self.password:
            return web.Response(text=ML_LOGIN_PAGE.format(captcha=""), content_type="text/html")
        response = web.Response(
            text=ML_ACCOUNT_PAGE.format(mpc=METER_ID, ppe=PPE), content_type="text/html"
        )
        if self.www_redirects:
            response = web.Response(status=302, headers={"Location": "UserAccount.do"})
        self._new_session(response)
        return response

    async def www_account(self, request: web.Request) -> web.Response:
        self._seen(request)
        if not self._alive(request):
            return web.Response(text=ML_LOGIN_PAGE.format(captcha=""), content_type="text/html")
        return web.Response(
            text=ML_ACCOUNT_PAGE.format(mpc=METER_ID, ppe=PPE), content_type="text/html"
        )

    async def www_data(self, request: web.Request) -> web.Response:
        self._seen(request)
        assert request.query["mpc"] == METER_ID
        page = ML_DATA_PAGE.format(day=date.today().isoformat(), plus="11 420,500",
                                   minus="2 310,250")
        return web.Response(text=page, content_type="text/html")

    async def www_chart(self, request: web.Request) -> web.Response:
        self._seen(request)
        if not self._alive(request):
            return web.Response(text=ML_LOGIN_PAGE.format(captcha=""), content_type="text/html")
        kind = "plus" if request.query["mo"] == "A+" else "minus"
        points = self._chart(kind, int(request.query["mainChartDate"]), with_tm=True)
        return web.json_response({"success": True, "response": {"mainChart": points}})

    async def maintenance_page(self, request: web.Request) -> web.Response:
        return web.Response(text="<html>Przerwa</html>", content_type="text/html")

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._connection])
        for root in ("/api/dp", "/www/dp"):
            app.router.add_get(f"{root}/apihelper/SessionStatus", self.status)
        app.router.add_post("/api/dp/apihelper/UserLogin", self.api_login)
        app.router.add_get("/api/dp/resources/user/data", self.user_data)
        app.router.add_get("/api/dp/resources/mchart", self.mchart)
        app.router.add_get("/www/dp/UserLogin.do", self.www_login_page)
        app.router.add_post("/www/dp/UserLogin.do", self.www_login)
        app.router.add_get("/www/dp/UserAccount.do", self.www_account)
        app.router.add_get("/www/dp/UserData.do", self.www_data)
        app.router.add_get("/www/dp/resources/chart", self.www_chart)
        app.router.add_route("*", "/maintenance.html", self.maintenance_page)
        return app
