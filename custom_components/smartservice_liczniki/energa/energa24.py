"""ENERGA24: the bills of ENERGA-OBRÓT.

The portal logs in through its own Keycloak (realm ``Energa-Selfcare``, public client
``energa-selfcare``, code flow with PKCE). There are two ways in: the account of
Energa24 (e-mail and password) or ORLEN ID (the realm's identity provider
``keycloak-oidc``, the same ORLEN ID as the gas). The API takes the access token and
the ``sub`` of the token (``KeycloakId``).

ORLEN ID: right after the gas login, in the same cookie jar, the login of Energa24 is
started with ``kc_idp_hint`` (the standard Keycloak hint that skips the choice page).
A living single sign-on session of ORLEN ID answers with a redirect at once:
- back with the code: the account of Energa24 is linked with ORLEN ID - no second login;
- the page of the first broker login (linking accounts): the account is not linked.
  That page is never filled in (it would create or link an account); the person logs
  in with the account of Energa24 instead;
- a login form: ORLEN ID asks again (no living session, or a code for this service).
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
import logging
import secrets
from typing import Any

import aiohttp
from yarl import URL

from ..const import (
    ENERGA24_CLIENT,
    ENERGA24_HISTORY_DAYS,
    ENERGA24_ORLEN_ID,
    ENERGA24_PAGE_SIZE,
    ENERGA24_REALM,
    MAX_PAGES,
    RELOGIN_EVERY,
)
from ..formlogin import TIMEOUT, FormLogin, has_captcha, parse_forms
from ..session import Measurement, export_cookies, import_cookies, measurement_from
from .errors import (
    Energa24CannotConnect,
    Energa24Captcha,
    Energa24InvalidAuth,
    Energa24NoAccount,
    Energa24NotLinked,
    Energa24PageChanged,
    Energa24SessionEnded,
)
from .models import BillAccount, Energa24Data, bill_from, number, text

LOGGER = logging.getLogger(__name__)

LINKED = "polaczone"
NOT_LINKED = "osobne"
LOGIN_NEEDED = "logowanie"
# The access token is renewed when less than this is left.
TOKEN_MARGIN = timedelta(seconds=30)


def _now() -> datetime:
    return datetime.now(UTC)


def pkce_pair() -> tuple[str, str]:
    """The verifier and its S256 challenge (RFC 7636)."""

    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def token_claims(token: str) -> dict[str, Any]:
    """The claims of a JWT (only to read ``sub`` and ``email`` for the API headers)."""

    try:
        payload = token.split(".")[1]
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(raw)
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


@dataclass(slots=True)
class Tokens:
    access: str
    refresh: str | None
    access_expires: datetime
    refresh_expires: datetime | None


def tokens_from(data: dict[str, Any]) -> Tokens:
    access = data.get("access_token")
    if not isinstance(access, str) or not access:
        raise Energa24PageChanged("no access token")
    now = _now()
    lifetime = number(data.get("expires_in")) or 300
    refresh_lifetime = number(data.get("refresh_expires_in"))
    refresh = data.get("refresh_token")
    return Tokens(
        access=access,
        refresh=refresh if isinstance(refresh, str) and refresh else None,
        access_expires=now + timedelta(seconds=lifetime),
        # 0 means: no limit of its own (Keycloak's offline tokens); the session decides.
        refresh_expires=now + timedelta(seconds=refresh_lifetime)
        if refresh_lifetime
        else None,
    )


class Energa24Login(FormLogin):
    """The login of Energa24: with its own account, or with ORLEN ID (``orlen_id``)."""

    invalid_auth = Energa24InvalidAuth
    cannot_connect = Energa24CannotConnect
    page_changed = Energa24PageChanged
    captcha = Energa24Captcha

    def __init__(self, session: aiohttp.ClientSession, base_url: str, orlen_id: bool) -> None:
        super().__init__(session)
        self._base = base_url.rstrip("/")
        self._orlen_id = orlen_id
        self._verifier, self._challenge = pkce_pair()
        self._state = secrets.token_urlsafe(16)
        self.link: str | None = None

    @property
    def redirect_uri(self) -> str:
        return f"{self._base}/ss/"

    @property
    def realm_url(self) -> str:
        return f"{self._base}/auth/realms/{ENERGA24_REALM}/protocol/openid-connect"

    def auth_url(self) -> str:
        params = {
            "client_id": ENERGA24_CLIENT,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": "openid",
            "state": self._state,
            "nonce": secrets.token_urlsafe(16),
            "code_challenge": self._challenge,
            "code_challenge_method": "S256",
        }
        if self._orlen_id:
            params["kc_idp_hint"] = ENERGA24_ORLEN_ID
        return str(URL(f"{self.realm_url}/auth").with_query(params))

    def _done(self, url: URL) -> bool:
        return str(url).startswith(self.redirect_uri) and (
            "code" in url.query or "error" in url.query
        )

    def _stop(self, url: URL) -> bool:
        return self._done(url)

    async def _begin(self) -> tuple[URL, str]:
        return await self._page("GET", self.auth_url())

    def _after(self, url: URL, html: str, refused: type[Exception]) -> bool:
        if f"/realms/{ENERGA24_REALM}/" in url.path and "first-broker-login" in url.path:
            # Never filled in: it would create or link an account of Energa24.
            raise Energa24NotLinked("ORLEN ID is not linked with Energa24")
        return super()._after(url, html, refused)

    async def check_link(self) -> str:
        """After the ORLEN ID login, in the same cookie jar: is Energa24 linked with it?"""

        url, html = await self._begin()
        if self._done(url) and "code" in url.query:
            self.final_url = url
            self.link = LINKED
            return LINKED
        forms = parse_forms(html)
        on_energa = f"/realms/{ENERGA24_REALM}/" in url.path
        if on_energa and (
            "first-broker-login" in url.path
            or ("login-actions" in url.path and not any(f.password_field for f in forms))
        ):
            self.link = NOT_LINKED
        else:
            # A login form of ORLEN ID, a captcha, or a page this module does not know.
            self.link = LOGIN_NEEDED
        LOGGER.debug("Energa24 and ORLEN ID: %s (captcha: %s)", self.link, has_captcha(html))
        return self.link

    async def tokens(self) -> Tokens:
        """The code of the finished login exchanged for the tokens."""

        url = self.final_url
        if url is None or url.query.get("state") != self._state or "code" not in url.query:
            raise Energa24PageChanged("no code after the login")
        data = await token_call(
            self._session,
            f"{self.realm_url}/token",
            {
                "grant_type": "authorization_code",
                "client_id": ENERGA24_CLIENT,
                "code": url.query["code"],
                "redirect_uri": self.redirect_uri,
                "code_verifier": self._verifier,
            },
            refused=Energa24PageChanged,
        )
        return tokens_from(data)


async def token_call(
    session: aiohttp.ClientSession,
    url: str,
    form: dict[str, str],
    refused: type[Exception],
) -> dict[str, Any]:
    try:
        async with session.post(
            url, data=form, headers={"Accept": "application/json"}, timeout=TIMEOUT
        ) as resp:
            if resp.status in (400, 401):
                raise refused(f"HTTP {resp.status}")
            if resp.status >= 300:
                raise Energa24CannotConnect(f"HTTP {resp.status}")
            try:
                data = await resp.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError) as err:
                raise Energa24CannotConnect("answer is not JSON") from err
    except (aiohttp.ClientError, TimeoutError) as err:
        raise Energa24CannotConnect(type(err).__name__) from err
    if not isinstance(data, dict):
        raise Energa24CannotConnect("answer is not an object")
    return data


class Energa24Account:
    """One account of Energa24: the tokens kept alive, and the bills.

    Every 5 minutes the refresh token is used once (it ends after 30 minutes without
    use). When Energa24 refuses it:
    - own account: a new login with the saved password, at most once an hour;
    - ORLEN ID: the single sign-on of ORLEN ID is asked again (no password, no SMS);
    - otherwise ``Energa24SessionEnded`` goes to the person (the login repair).
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password: str,
        orlen_id: bool,
    ) -> None:
        self._session = session
        self._base = base_url.rstrip("/")
        self._username = username
        self._password = password
        self.orlen_id = orlen_id
        self.tokens: Tokens | None = None
        self.measurement = Measurement()
        self._token_since: datetime | None = None
        self._relogin_at: datetime | None = None
        # That login got no answer: nothing was refused, so it is no work for the person.
        self._relogin_unanswered = False
        self.calls = 0

    # -- tokens -------------------------------------------------------------------

    def set_tokens(self, tokens: Tokens) -> None:
        now = _now()
        self.tokens = tokens
        if self._token_since is None:
            self._token_since = now
            self.measurement.token_obtained = now.isoformat()
        expiry = tokens.refresh_expires or tokens.access_expires
        self.measurement.last_reported_expiry = expiry.isoformat()

    @property
    def has_token(self) -> bool:
        return self.tokens is not None

    @property
    def token_expires(self) -> datetime | None:
        """When the session ends without a call (the refresh token's end)."""

        if self.tokens is None:
            return None
        return self.tokens.refresh_expires or self.tokens.access_expires

    def session_seconds(self) -> int | None:
        if self._token_since is None or self.tokens is None:
            return None
        return int((_now() - self._token_since).total_seconds())

    def _session_ended(self) -> None:
        self.measurement.token_rejections += 1
        if self._token_since is not None:
            lived = int((_now() - self._token_since).total_seconds())
            self.measurement.last_token_seconds = lived
            longest = self.measurement.longest_token_seconds
            self.measurement.longest_token_seconds = max(lived, longest or 0)
        self.tokens = None
        self._token_since = None

    async def _refresh(self) -> None:
        if self.tokens is None or self.tokens.refresh is None:
            raise Energa24SessionEnded("no refresh token")
        data = await token_call(
            self._session,
            f"{self._base}/auth/realms/{ENERGA24_REALM}/protocol/openid-connect/token",
            {
                "grant_type": "refresh_token",
                "client_id": ENERGA24_CLIENT,
                "refresh_token": self.tokens.refresh,
            },
            refused=Energa24SessionEnded,
        )
        tokens = tokens_from(data)
        if tokens.refresh is None:
            tokens.refresh = self.tokens.refresh
            tokens.refresh_expires = self.tokens.refresh_expires
        self.set_tokens(tokens)
        self._answered()

    async def _login_again(self) -> None:
        """A new session without the person: own account with the saved password (once
        an hour at most); ORLEN ID only through its living single sign-on."""

        now = _now()
        if self._relogin_at is not None and now - self._relogin_at < RELOGIN_EVERY:
            if self._relogin_unanswered:
                raise Energa24CannotConnect("the last login got no answer, the next in an hour")
            raise Energa24SessionEnded("a new login was tried less than an hour ago")
        self._relogin_at = now
        self._relogin_unanswered = False
        try:
            await self._new_session()
        except Energa24CannotConnect:
            self._relogin_unanswered = True
            raise

    async def _new_session(self) -> None:
        login = Energa24Login(self._session, self._base, self.orlen_id)
        if self.orlen_id:
            if await login.check_link() != LINKED:
                raise Energa24SessionEnded("ORLEN ID asks for a login")
        else:
            try:
                done = await login.start(self._username, self._password)
            except Energa24InvalidAuth as err:
                raise Energa24SessionEnded("password refused", "haslo_e24") from err
            if not done:
                # A code for this login: only the person can give it.
                raise Energa24SessionEnded("Energa24 asks for a code", "kod_e24")
        self._token_since = None
        self.set_tokens(await login.tokens())
        self.measurement.logins += 1

    async def _renew(self) -> None:
        try:
            await self._refresh()
        except Energa24SessionEnded:
            self._session_ended()
            await self._login_again()

    async def _fresh(self) -> None:
        if self.tokens is None:
            await self._login_again()
        elif self.tokens.access_expires - TOKEN_MARGIN <= _now():
            await self._renew()

    def _answered(self) -> None:
        self.measurement.calls = self.calls
        self.measurement.last_answer = _now().isoformat()

    async def keep_alive(self) -> None:
        """The refresh of the token: no data, and the session stays."""

        if self.tokens is None:
            await self._login_again()
        else:
            await self._renew()
        self.measurement.renewals += 1
        self.measurement.last_renewal = self.measurement.last_answer

    # -- the API ---------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        assert self.tokens is not None
        claims = token_claims(self.tokens.access)
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise Energa24PageChanged("token without sub")
        return {
            "Authorization": f"Bearer {self.tokens.access}",
            "KeycloakId": sub,
            "X-Client-Type": "WEB",
            "Accept": "application/json",
        }

    async def _api(self, method: str, path: str, **kwargs: Any) -> Any:
        await self._fresh()
        for attempt in (1, 2):
            try:
                async with self._session.request(
                    method,
                    f"{self._base}{path}",
                    headers=self._headers(),
                    timeout=TIMEOUT,
                    **kwargs,
                ) as resp:
                    if resp.status in (401, 403):
                        if attempt == 1:
                            await self._renew()
                            continue
                        self._session_ended()
                        raise Energa24SessionEnded(f"HTTP {resp.status}")
                    if resp.status >= 400:
                        raise Energa24CannotConnect(f"HTTP {resp.status}")
                    try:
                        data = await resp.json(content_type=None)
                    except (ValueError, aiohttp.ContentTypeError) as err:
                        raise Energa24CannotConnect("answer is not JSON") from err
            except (aiohttp.ClientError, TimeoutError) as err:
                raise Energa24CannotConnect(type(err).__name__) from err
            self.calls += 1
            self._answered()
            return data
        raise Energa24SessionEnded("refused")

    async def accounts(self) -> list[BillAccount]:
        await self._fresh()
        assert self.tokens is not None
        claims = token_claims(self.tokens.access)
        data = await self._api(
            "POST",
            "/api/dashboard",
            json={"keycloakId": claims.get("sub"), "email": claims.get("email")},
        )
        out: list[BillAccount] = []
        clients = []
        if isinstance(data, dict):
            for section in ("clients", "b2bClients", "gasClients"):
                rows = data.get(section)
                clients.extend(r for r in rows or [] if isinstance(r, dict))
        for client in clients:
            for account in client.get("invoiceProfile") or []:
                if not isinstance(account, dict):
                    continue
                number_ = text(account.get("accountNumber"))
                client_number = text(account.get("clientNumber")) or text(
                    client.get("clientNumber")
                )
                if not number_ or not client_number:
                    continue
                out.append(
                    BillAccount(
                        number=number_,
                        client=client_number,
                        kind=text(account.get("accountType")),
                        ppes=[
                            p for p in (
                                text(ppe.get("ppeNumber"))
                                for ppe in account.get("ppes") or []
                                if isinstance(ppe, dict)
                            ) if p
                        ],
                    )
                )
        return out

    async def bills(self, account: BillAccount, today: date) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        start = today - timedelta(days=ENERGA24_HISTORY_DAYS)
        for page in range(MAX_PAGES):
            data = await self._api(
                "GET",
                f"/api/clients/{account.client}/accounts/{account.number}/invoices",
                params={
                    "page": page,
                    "size": ENERGA24_PAGE_SIZE,
                    "localDateFrom": start.isoformat(),
                    "localDateTo": today.isoformat(),
                },
            )
            if isinstance(data, dict):
                data = data.get("invoices", data.get("content"))
            rows = [r for r in data or [] if isinstance(r, dict)] if isinstance(data, list) else []
            out.extend(rows)
            if len(rows) < ENERGA24_PAGE_SIZE:
                break
        return out

    async def balance(self, account: BillAccount) -> dict[str, Any]:
        data = await self._api(
            "GET", f"/api/clients/{account.client}/accounts/{account.number}/balance"
        )
        return data if isinstance(data, dict) else {}

    async def fetch_all(self, today: date) -> Energa24Data:
        accounts = await self.accounts()
        if not accounts:
            raise Energa24NoAccount("no account")
        for account in accounts:
            account.bills = [bill_from(row) for row in await self.bills(account, today)]
            balance = await self.balance(account)
            account.balance = number(balance.get("balance"))
            account.balance_status = text(balance.get("status"))
        return Energa24Data(accounts=accounts, fetched_at=_now())

    # -- kept between restarts --------------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        tokens = self.tokens
        return {
            "tokens": {
                "access": tokens.access,
                "refresh": tokens.refresh,
                "access_expires": tokens.access_expires.isoformat(),
                "refresh_expires": tokens.refresh_expires.isoformat()
                if tokens.refresh_expires
                else None,
            }
            if tokens
            else None,
            "token_since": self._token_since.isoformat() if self._token_since else None,
            "relogin_at": self._relogin_at.isoformat() if self._relogin_at else None,
            "relogin_unanswered": self._relogin_unanswered,
            "cookies": export_cookies(self._session),
            "measurement": asdict(self.measurement),
        }

    def import_state(self, state: dict[str, Any], *bases: str) -> None:
        import_cookies(self._session, state.get("cookies"), self._base, *bases)
        if isinstance(state.get("measurement"), dict):
            self.measurement = measurement_from(state["measurement"])
        raw = state.get("tokens")
        if isinstance(raw, dict) and isinstance(raw.get("access"), str):
            access_expires = _parse(raw.get("access_expires"))
            if access_expires is not None:
                self.tokens = Tokens(
                    access=raw["access"],
                    refresh=raw.get("refresh") if isinstance(raw.get("refresh"), str) else None,
                    access_expires=access_expires,
                    refresh_expires=_parse(raw.get("refresh_expires")),
                )
        self._token_since = _parse(state.get("token_since"))
        self._relogin_at = _parse(state.get("relogin_at"))
        self._relogin_unanswered = state.get("relogin_unanswered") is True


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
