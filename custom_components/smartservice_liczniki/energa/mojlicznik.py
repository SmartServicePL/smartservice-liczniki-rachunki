"""Mój Licznik: the meter of ENERGA-OPERATOR (energy by hour, A+ and A-).

Two ways, both with the password in the body of a POST, never in an address:
- the API of the mobile application (``/apihelper/UserLogin``, then
  ``/resources/user/data`` and ``/resources/mchart``);
- when that API refuses the login in the body: the portal's own form
  (``UserLogin.do``, then ``UserAccount.do``, ``UserData.do`` and ``/resources/chart``).

The session is a cookie (a few hours). The call every 5 minutes is
``/apihelper/SessionStatus`` (no data). When the session ended, it is opened again
with the saved password, at most once an hour; a captcha is never answered: the
person logs in once in a browser, then in „Zaloguj ponownie”.

Data come for finished days; hours are read by their own time (``tm``) when the
answer gives it, otherwise by their place from the local midnight (days of 23 and
25 hours counted as they are).
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta, tzinfo
import errno
from html.parser import HTMLParser
import logging
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import aiohttp

from .. import const
from ..const import (
    MOJLICZNIK_BACKFILL_DAYS,
    MOJLICZNIK_FIRST_DAYS,
    MOJLICZNIK_HISTORY_DAYS,
    MOJLICZNIK_RECHECK_DAYS,
    RELOGIN_EVERY,
    USER_AGENT,
)
from ..formlogin import REDIRECTS, TIMEOUT, has_captcha, parse_forms
from ..session import Measurement, export_cookies, import_cookies, measurement_from
from .errors import (
    MeterCannotConnect,
    MeterCaptcha,
    MeterInvalidAuth,
    MeterMaintenance,
    MeterNoMeters,
    MeterPageChanged,
    MeterRefused,
    MeterSessionEnded,
    MeterTooMany,
)
from .models import HOUR, MeterData, MeterPoint, local_midnight, number, text

LOGGER = logging.getLogger(__name__)

MODE_API = "api"
MODE_WWW = "www"
OBIS_PLUS = "1-0:1.8.0"
OBIS_MINUS = "1-0:2.8.0"
# Answers of the API to a login it does not take in the body of a POST.
NOT_TAKEN = frozenset({400, 404, 405, 415})
REFUSALS = ("login", "password", "username", "credentials", "auth")


def _now() -> datetime:
    return datetime.now(UTC)


def is_captcha(html: str) -> bool:
    return has_captcha(html) or 'name="captcha"' in html.lower()


def chart_hours(
    points: object, day: date, zone: tzinfo
) -> tuple[dict[datetime, float], bool]:
    """kWh per UTC hour of one local day from the chart, and whether the day is whole."""

    start = local_midnight(day, zone)
    end = local_midnight(day + timedelta(days=1), zone)
    expected = int((end - start) / HOUR)
    out: dict[datetime, float] = {}
    rows = [p for p in points if isinstance(p, dict)] if isinstance(points, list) else []
    for index, point in enumerate(rows):
        tm = number(point.get("tm"))
        moment = datetime.fromtimestamp(tm / 1000, UTC) if tm else start + HOUR * index
        if not start <= moment < end:
            continue
        zones = point.get("zones")
        values = [number(v) for v in zones] if isinstance(zones, list) else []
        known = [v for v in values if v is not None]
        if known:
            out[moment] = round(sum(known), 5)
    return out, len(out) >= expected


def cut_off(err: BaseException) -> bool:
    """The connection was cut before the answer. Not a time that ran out (the server may
    still be working on the request), not a certificate that does not fit."""

    if isinstance(err, (TimeoutError, aiohttp.ClientConnectorCertificateError)):
        return False
    if isinstance(err, aiohttp.ClientOSError):
        return err.errno != errno.ETIMEDOUT
    return isinstance(err, aiohttp.ServerDisconnectedError)


class _AccountPage(HTMLParser):
    """The meter list of the portal (``UserAccount.do``): per row the link with ``mpc``
    and the picture carrying ``ppe``/``metersn``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, str]] = []
        self._row: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if tag == "tr":
            self._row = {}
        elif self._row is None:
            return
        elif tag == "a" and "mpc=" in values.get("href", ""):
            query = parse_qs(urlsplit(values["href"]).query)
            self._row.setdefault("mpc", (query.get("mpc") or [""])[0])
            self._row.setdefault("ppe", (query.get("ppe") or [""])[0])
        elif tag == "img" and values.get("ppe"):
            self._row["ppe"] = values["ppe"]
            self._row["serial"] = values.get("metersn", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "tr" and self._row is not None:
            if self._row.get("mpc"):
                self.rows.append(self._row)
            self._row = None


class _DataPage(HTMLParser):
    """The readings of the portal (``UserData.do``): rows of name, time and value."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._cells: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._cells = []
        elif tag == "td" and self._cells is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None and data.strip():
            self._cell.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._cells is not None and self._cell is not None:
            self._cells.append(" ".join(self._cell))
            self._cell = None
        elif tag == "tr" and self._cells is not None:
            if self._cells:
                self.rows.append(self._cells)
            self._cells = None


class MeterAccount:
    """One account of Mój Licznik."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        device_token: str,
        zone: tzinfo,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._device = device_token
        self._zone = zone
        self.mode: str | None = None
        self._server_token: str | None = None
        self._since: datetime | None = None
        self._relogin_at: datetime | None = None
        # That login got no answer: nothing was refused, so it is no work for the person.
        self._relogin_unanswered = False
        self.measurement = Measurement()
        self.calls = 0

    # -- addresses (read at call time: the tests point them at a local server) --------

    @property
    def _api(self) -> str:
        return const.MOJLICZNIK_API_URL.rstrip("/")

    @property
    def _www(self) -> str:
        return const.MOJLICZNIK_WWW_URL.rstrip("/")

    @property
    def _base(self) -> str:
        return self._www if self.mode == MODE_WWW else self._api

    def bases(self) -> tuple[str, str]:
        return self._api, self._www

    # -- calls -------------------------------------------------------------------------

    async def _open(
        self, method: str, url: str, login: bool, **kwargs: Any
    ) -> aiohttp.ClientResponse:
        """The answer of the server; a connection cut before it is tried again on a new one
        (aiohttp drops the broken one). aiohttp itself repeats a GET once, at once; never a
        POST.

        The login (the password) is sent again too, and this does not lock the account:
        - only when no answer came at all: any answer - a refused password, a captcha, an
          error, a redirect - ends the tries, so a password known as wrong is never repeated;
        - a good password sent again is just one more good login;
        - a wrong one, when the server had read it before the cut, counts at most three times
          instead of once, and only after two cuts in a row. The limit of Mój Licznik is not
          known, so the tries stay this few; the logins with the saved password also stay at
          one an hour (``_login_again``), and a refused one stops them.
        """

        pauses: tuple[float, ...] = ()
        if method == "GET":
            pauses = const.MOJLICZNIK_RETRY_PAUSES
        elif login:
            pauses = const.MOJLICZNIK_LOGIN_RETRY_PAUSES
        for pause in pauses:
            try:
                return await self._session.request(method, url, **kwargs)
            except aiohttp.ClientError as err:
                if not cut_off(err):
                    raise
                LOGGER.debug(
                    "Mój Licznik cut the connection (%s %s, %s), next try in %s s",
                    method, urlsplit(url).path, type(err).__name__, pause,
                )
            await asyncio.sleep(pause)
        return await self._session.request(method, url, **kwargs)

    async def _request(
        self, method: str, url: str, *, want: str = "json", login: bool = False, **kwargs: Any
    ) -> tuple[int, Any, str]:
        """(status, answer, final address); a JSON answer that is not JSON is ``None``.

        ``login``: the POST with the password. Its redirect is followed here: the server has
        answered, so a cut of the next page must not send the password again."""

        headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html"}
        await asyncio.sleep(0)
        try:
            if login:
                kwargs["allow_redirects"] = False
            async with await self._open(
                method, url, login, headers=headers, timeout=TIMEOUT, **kwargs
            ) as resp:
                status, final = resp.status, str(resp.url)
                location = resp.headers.get("Location") if login else None
                if location and status in REDIRECTS:
                    following = urljoin(final, location)
                    if status in (307, 308):  # the same POST at another address, once
                        kwargs["allow_redirects"] = True
                        return await self._request("POST", following, want=want, **kwargs)
                    return await self._request("GET", following, want=want)
                if status == 429:
                    raise MeterTooMany("HTTP 429")
                if status >= 500:
                    raise MeterCannotConnect(f"HTTP {status}")
                if "maintenance" in urlsplit(final).path:
                    raise MeterMaintenance("maintenance page")
                if want == "text":
                    return status, await resp.text(), final
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    data = None
                return status, data, final
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MeterCannotConnect(type(err).__name__) from err

    def _answered(self) -> None:
        self.calls += 1
        self.measurement.calls = self.calls
        self.measurement.last_answer = _now().isoformat()

    def _params(self, **params: Any) -> dict[str, str]:
        out = {key: str(value) for key, value in params.items()}
        if self.mode == MODE_API and self._server_token:
            out["token"] = self._server_token
        return out

    async def _json(self, path: str, **params: Any) -> dict[str, Any]:
        status, data, _final = await self._request(
            "GET", f"{self._base}{path}", params=self._params(**params)
        )
        if status in (401, 403):
            raise MeterSessionEnded(f"HTTP {status}")
        if status >= 400 or not isinstance(data, dict):
            if self.mode == MODE_WWW and data is None:
                # The portal answers a dead session with its login page.
                raise MeterSessionEnded("login page")
            raise MeterPageChanged(f"HTTP {status}")
        self._answered()
        if data.get("success") is False:
            raise MeterPageChanged(str(data.get("error") or "success=false"))
        return data

    # -- login ---------------------------------------------------------------------------

    async def login(self) -> None:
        """The API first; the portal's form when the API does not take the POST."""

        if not await self._login_api():
            await self._login_www()
        self._since = _now()
        self.measurement.token_obtained = self._since.isoformat()
        self.measurement.logins += 1

    async def _login_api(self) -> bool:
        await self._request("GET", f"{self._api}/apihelper/SessionStatus")
        status, data, _final = await self._request(
            "POST",
            f"{self._api}/apihelper/UserLogin",
            login=True,
            data={
                "clientOS": "ios",
                "notifyService": "APNs",
                "username": self._username,
                "password": self._password,
                "token": self._device,
            },
        )
        if status in NOT_TAKEN or not isinstance(data, dict):
            LOGGER.debug("Mój Licznik: the API did not take the login (HTTP %s)", status)
            return False
        if not data.get("success"):
            reason = f"{data.get('error') or ''} {data.get('message') or ''}".lower()
            if "captcha" in reason:
                raise MeterCaptcha
            if any(word in reason for word in REFUSALS):
                raise MeterInvalidAuth
            raise MeterRefused("the API refused without a reason")
        response = data.get("response") if isinstance(data.get("response"), dict) else {}
        token = data.get("token") or response.get("token")
        self._server_token = token if isinstance(token, str) and token else None
        self.mode = MODE_API
        if not await self.session_active():
            raise MeterPageChanged("logged in, but the session is not active")
        return True

    async def _login_www(self) -> None:
        status, html, final = await self._request(
            "GET", f"{self._www}/UserLogin.do", want="text"
        )
        if is_captcha(html):
            raise MeterCaptcha
        form = next((f for f in parse_forms(html) if "j_password" in dict(f.visible)), None)
        if status >= 400 or form is None:
            raise MeterPageChanged("no login form")
        target = urljoin(final, form.action) if form.action else final
        status, html, final = await self._request(
            "POST",
            target,
            want="text",
            login=True,
            data={
                **form.hidden,
                "j_username": self._username,
                "j_password": self._password,
                "selectedForm": "1",
                "save": "save",
                "clientOS": "web",
                "rememberMe": "on",
                "loginNow": "zaloguj się",
            },
        )
        if is_captcha(html):
            raise MeterCaptcha
        if any("j_password" in dict(f.visible) for f in parse_forms(html)):
            raise MeterInvalidAuth
        self.mode = MODE_WWW
        self._server_token = None

    async def session_active(self) -> bool:
        status, data, _final = await self._request(
            "GET", f"{self._base}/apihelper/SessionStatus", params=self._params()
        )
        if status >= 400 or not isinstance(data, dict):
            raise MeterPageChanged(f"session status HTTP {status}")
        self._answered()
        response = data.get("response")
        return bool(isinstance(response, dict) and response.get("active"))

    async def _login_again(self) -> None:
        now = _now()
        if self._relogin_at is not None and now - self._relogin_at < RELOGIN_EVERY:
            if self._relogin_unanswered:
                raise MeterCannotConnect("the last login got no answer, the next in an hour")
            raise MeterSessionEnded("a new login was tried less than an hour ago")
        self._relogin_at = now
        self._relogin_unanswered = False
        self._session_ended()
        try:
            await self.login()
        except MeterInvalidAuth as err:
            raise MeterSessionEnded("the saved password was refused", "haslo_ml") from err
        except MeterCannotConnect as err:
            # A refusal, also an unnamed one, is not repeated every hour.
            self._relogin_unanswered = not isinstance(err, MeterRefused)
            raise

    def _session_ended(self) -> None:
        if self._since is None:
            return
        self.measurement.token_rejections += 1
        lived = int((_now() - self._since).total_seconds())
        self.measurement.last_token_seconds = lived
        self.measurement.longest_token_seconds = max(
            lived, self.measurement.longest_token_seconds or 0
        )
        self._since = None

    # -- the session ----------------------------------------------------------------

    @property
    def has_token(self) -> bool:
        return self.mode is not None and self._since is not None

    @property
    def token_expires(self) -> datetime | None:
        """Mój Licznik does not say when its session ends."""

        return None

    def session_seconds(self) -> int | None:
        if self._since is None:
            return None
        return int((_now() - self._since).total_seconds())

    async def keep_alive(self) -> None:
        if self.mode is None or not await self.session_active():
            await self._login_again()
        self.measurement.renewals += 1
        self.measurement.last_renewal = self.measurement.last_answer

    async def _with_session(self, action: Any) -> Any:
        if self.mode is None:
            await self._login_again()
        try:
            return await action()
        except MeterSessionEnded:
            await self._login_again()
            return await action()

    # -- data -----------------------------------------------------------------------

    async def _meters_api(self) -> list[MeterPoint]:
        data = await self._json("/resources/user/data")
        response = data.get("response") if isinstance(data.get("response"), dict) else {}
        out: list[MeterPoint] = []
        for row in response.get("meterPoints") or []:
            if not isinstance(row, dict) or not text(row.get("id")):
                continue
            agreements = [a for a in row.get("agreementPoints") or [] if isinstance(a, dict)]
            ppe = next((text(a.get("code")) for a in agreements if text(a.get("code"))), None)
            obis = [
                str(o.get("obis"))
                for o in row.get("meterObjects") or []
                if isinstance(o, dict) and o.get("obis")
            ]
            point = MeterPoint(
                id=str(text(row.get("id"))),
                ppe=ppe,
                tariff=text(row.get("tariff")),
                serial=text(row.get("dev")) or text(row.get("meterNumber")),
                exports=any(o.startswith(OBIS_MINUS) for o in obis),
            )
            point.obis_plus = next((o for o in obis if o.startswith(OBIS_PLUS)), None)
            point.obis_minus = next((o for o in obis if o.startswith(OBIS_MINUS)), None)
            plus = minus = 0.0
            seen_plus = seen_minus = False
            latest: datetime | None = None
            for measurement in row.get("lastMeasurements") or []:
                if not isinstance(measurement, dict):
                    continue
                zone_name = str(measurement.get("zone") or "")
                value = number(measurement.get("value"))
                if value is None:
                    continue
                if "A+" in zone_name:
                    plus, seen_plus = plus + value, True
                elif "A-" in zone_name:
                    minus, seen_minus = minus + value, True
                    point.exports = True
                stamp = number(measurement.get("date"))
                if stamp:
                    moment = datetime.fromtimestamp(stamp / 1000, UTC)
                    latest = max(latest, moment) if latest else moment
            point.total_plus = round(plus, 3) if seen_plus else None
            point.total_minus = round(minus, 3) if seen_minus else None
            point.measured_at = latest
            out.append(point)
        return out

    async def _meters_www(self) -> list[MeterPoint]:
        _status, html, _final = await self._request(
            "GET", f"{self._www}/UserAccount.do", want="text"
        )
        if any("j_password" in dict(f.visible) for f in parse_forms(html)):
            raise MeterSessionEnded("login page")
        page = _AccountPage()
        page.feed(html)
        self._answered()
        out: list[MeterPoint] = []
        for row in page.rows:
            point = MeterPoint(
                id=row["mpc"], ppe=row.get("ppe") or None, tariff=None,
                serial=row.get("serial") or None,
            )
            point.obis_plus, point.obis_minus = "A+", "A-"
            await self._totals_www(point)
            out.append(point)
        return out

    async def _totals_www(self, point: MeterPoint) -> None:
        _status, html, _final = await self._request(
            "GET",
            f"{self._www}/UserData.do",
            want="text",
            params={"mpc": point.id, "ppe": point.ppe or ""},
        )
        page = _DataPage()
        page.feed(html)
        self._answered()
        plus = minus = 0.0
        seen_plus = seen_minus = False
        for cells in page.rows:
            if len(cells) < 2:
                continue
            name, value = cells[0], number(cells[-1].replace(" ", "").replace(",", "."))
            if value is None:
                continue
            if "A+" in name:
                plus, seen_plus = plus + value, True
            elif "A-" in name:
                minus, seen_minus = minus + value, True
                point.exports = True
            for part in cells:
                try:
                    moment = datetime.strptime(part[-16:], "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
                stamp = moment.replace(tzinfo=self._zone).astimezone(UTC)
                point.measured_at = max(point.measured_at or stamp, stamp)
        point.total_plus = round(plus, 3) if seen_plus else None
        point.total_minus = round(minus, 3) if seen_minus else None

    async def _chart(self, point: MeterPoint, kind: str, day: date) -> Any:
        midnight = int(local_midnight(day, self._zone).timestamp() * 1000)
        if self.mode == MODE_WWW:
            data = await self._json(
                "/resources/chart",
                mainChartDate=midnight,
                type="DAY",
                meterPoint=point.id,
                mo="A+" if kind == "plus" else "A-",
            )
        else:
            obis = point.obis_plus if kind == "plus" else point.obis_minus
            data = await self._json(
                "/resources/mchart",
                meterPoint=point.id,
                type="DAY",
                meterObject=obis or "",
                mainChartDate=midnight,
            )
        response = data.get("response")
        return response.get("mainChart") if isinstance(response, dict) else None

    def _days_to_read(self, point: MeterPoint, yesterday: date, first: bool) -> list[date]:
        """The first pass: the last week. Then the last days again (late data,
        corrections), the missing days of the last week, and older missing days in
        small packs back to the history's limit."""

        days = [yesterday - timedelta(days=n) for n in range(MOJLICZNIK_RECHECK_DAYS)]
        for n in range(MOJLICZNIK_FIRST_DAYS):
            day = yesterday - timedelta(days=n)
            if day not in point.days and day not in days:
                days.append(day)
        if first:
            return days
        oldest = yesterday - timedelta(days=MOJLICZNIK_HISTORY_DAYS)
        older = [
            yesterday - timedelta(days=n)
            for n in range(MOJLICZNIK_FIRST_DAYS, MOJLICZNIK_HISTORY_DAYS)
        ]
        pack = [
            d for d in older
            if d not in point.days and d >= oldest and (point.floor is None or d > point.floor)
        ][:MOJLICZNIK_BACKFILL_DAYS]
        return days + pack

    async def fetch_all(self, previous: MeterData | None, today: date) -> MeterData:
        async def meters() -> list[MeterPoint]:
            if self.mode == MODE_WWW:
                return await self._meters_www()
            return await self._meters_api()

        points = await self._with_session(meters)
        if not points:
            raise MeterNoMeters("no meter")
        kept = {m.id: m for m in previous.meters} if previous else {}
        yesterday = today - timedelta(days=1)
        recheck = yesterday - timedelta(days=MOJLICZNIK_RECHECK_DAYS)
        for point in points:
            old = kept.get(point.id)
            if old is not None:
                point.plus, point.minus = dict(old.plus), dict(old.minus)
                point.days, point.floor = set(old.days), old.floor
                point.offset_plus, point.offset_minus = old.offset_plus, old.offset_minus
            kinds = ["plus", "minus"] if point.exports else ["plus"]
            for day in self._days_to_read(point, yesterday, first=old is None):
                empty = True
                for kind in kinds:
                    rows = await self._with_session(
                        lambda point=point, kind=kind, day=day: self._chart(point, kind, day)
                    )
                    await asyncio.sleep(const.MOJLICZNIK_CALL_GAP)
                    hours, _whole = chart_hours(rows, day, self._zone)
                    target = point.plus if kind == "plus" else point.minus
                    start = local_midnight(day, self._zone)
                    end = local_midnight(day + timedelta(days=1), self._zone)
                    for moment in [m for m in target if start <= m < end]:
                        del target[moment]
                    target.update(hours)
                    empty = empty and not hours
                if day <= recheck:
                    point.days.add(day)
                    if empty and day < yesterday - timedelta(days=MOJLICZNIK_FIRST_DAYS):
                        # Nothing before this day (the meter or the account is newer).
                        point.floor = max(point.floor or day, day)
            limit = local_midnight(yesterday - timedelta(days=MOJLICZNIK_HISTORY_DAYS), self._zone)
            point.offset_plus += sum(v for m, v in point.plus.items() if m < limit)
            point.offset_minus += sum(v for m, v in point.minus.items() if m < limit)
            point.plus = {m: v for m, v in point.plus.items() if m >= limit}
            point.minus = {m: v for m, v in point.minus.items() if m >= limit}
            first = yesterday - timedelta(days=MOJLICZNIK_HISTORY_DAYS)
            point.days = {d for d in point.days if d >= first}
        return MeterData(meters=points, fetched_at=_now())

    # -- kept between restarts -----------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "server_token": self._server_token,
            "since": self._since.isoformat() if self._since else None,
            "relogin_at": self._relogin_at.isoformat() if self._relogin_at else None,
            "relogin_unanswered": self._relogin_unanswered,
            "cookies": export_cookies(self._session),
            "measurement": asdict(self.measurement),
        }

    def import_state(self, state: dict[str, Any]) -> None:
        import_cookies(self._session, state.get("cookies"), *self.bases())
        if isinstance(state.get("measurement"), dict):
            self.measurement = measurement_from(state["measurement"])
        mode = state.get("mode")
        self.mode = mode if mode in (MODE_API, MODE_WWW) else None
        token = state.get("server_token")
        self._server_token = token if isinstance(token, str) and token else None
        self._since = _parse(state.get("since"))
        self._relogin_at = _parse(state.get("relogin_at"))
        self._relogin_unanswered = state.get("relogin_unanswered") is True


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
