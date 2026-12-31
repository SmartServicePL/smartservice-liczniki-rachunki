"""The coordinators of the supplier accounts.

``SupplierCoordinator`` holds the pace that is the same for every supplier: one light
call every 5 minutes keeps the session, the full download runs once a day at a minute
of the night fixed for the home (and right after the wizard or a new login), errors
make the pause grow, and a session that ended goes to the person at once with the
reason and „Zaloguj ponownie” (repairs.py).

Orlen: a new login is always made by the person, so nothing here ever logs in.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
import hashlib
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    FULL_REFRESH_RETRIES,
    FULL_REFRESH_RETRY,
    FULL_REFRESH_WINDOW_MINUTES,
    FULL_REFRESH_WINDOW_START,
    KEEP_ALIVE_BACKOFF_STEP,
    KEEP_ALIVE_EXPIRY_MARGIN,
    KEEP_ALIVE_FAILURES_BEFORE_BACKOFF,
    KEEP_ALIVE_INTERVAL,
    KEEP_ALIVE_MAX_PAUSE,
    LOCKOUT_RETRY,
    SETTLEMENT_KINDS,
    STORE_EVERY,
    ZONE,
)
from .errors import (
    CaptchaRequired,
    LockedOut,
    PageChanged,
    SupplierError,
    TokenRejected,
)
from .orlen.account import OrlenAccount
from .orlen.models import OrlenData, data_to_store, kind_code
from .statistics import import_meter

LOGGER = logging.getLogger(__name__)


# The repairs whose way out is a new login (repairs.LoginRepairFlow), per supplier.
RELOGIN = "relogin"
LOGIN_ISSUES = (
    CaptchaRequired.key,
    RELOGIN,
    "relogin_ebok",
    "relogin_energa24",
    "relogin_energa24_oid",
    "captcha_energa24",
    "relogin_mojlicznik",
    "captcha_mojlicznik",
)
# Why the session ended, when it is known: said before the general sentence of the
# repair ({przyczyna}). The token of Orlen lives about an hour after the last answered
# call; the refresh token of Energa24 30 minutes after its last use.
CAUSES: dict[str, dict[str, str]] = {
    "ha": {
        "pl": "Home Assistant nie działał dłużej niż godzinę – ",
        "en": "Home Assistant was off for more than an hour - ",
    },
    "siec": {
        "pl": "Internet albo Orlen nie odpowiadał dłużej niż godzinę – ",
        "en": "The internet or Orlen did not answer for more than an hour - ",
    },
    "ha_e24": {
        "pl": "Home Assistant nie działał dłużej niż pół godziny – ",
        "en": "Home Assistant was off for more than half an hour - ",
    },
    "siec_e24": {
        "pl": "Internet albo Energa24 nie odpowiadała dłużej niż pół godziny – ",
        "en": "The internet or Energa24 did not answer for more than half an hour - ",
    },
    "haslo_e24": {
        "pl": "Energa24 nie przyjęła zapisanego hasła – ",
        "en": "Energa24 did not accept the saved password - ",
    },
    "kod_e24": {
        "pl": "Energa24 poprosiła o dodatkowy kod – ",
        "en": "Energa24 asked for an extra code - ",
    },
    "haslo_ml": {
        "pl": "Mój Licznik nie przyjął zapisanego hasła – ",
        "en": "Mój Licznik did not accept the saved password - ",
    },
}
SESSION_GAP = timedelta(minutes=55)


def issue_id(entry: ConfigEntry, key: str) -> str:
    return f"{entry.entry_id}_{key}"


def night_minute(entry_id: str) -> int:
    """The minute of the night window for this home: random between homes, the same
    every day for one home."""

    digest = hashlib.sha256(entry_id.encode()).digest()
    return int.from_bytes(digest[:4], "big") % FULL_REFRESH_WINDOW_MINUTES


def _now() -> datetime:
    return datetime.now(UTC)


class SupplierCoordinator[D](DataUpdateCoordinator[D]):
    """The pace of one supplier account (see the module's description)."""

    config_entry: ConfigEntry
    # The repair of a session that ended, and of a captcha at a login of the module.
    relogin_key = RELOGIN
    captcha_key = CaptchaRequired.key
    # Gap without answers after which the session is known to be gone, and the causes.
    session_gap = SESSION_GAP
    cause_ha = "ha"
    cause_network = "siec"
    # Failures named in the repairs (no button; gone after the next good download).
    named_issues: tuple[type[SupplierError], ...] = (PageChanged,)
    # Raised when the statistics are made differently from the same data: the kept data
    # then write them again at the first start, without a download.
    statistics_version = 1

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, account: Any, store: Store) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=KEEP_ALIVE_INTERVAL,
        )
        self.account = account
        self.store = store
        self.last_error: str | None = None
        self._force_full = True
        self._imported: dict[str, int] = {}
        self._minute = night_minute(entry.entry_id)
        # Failed calls in a row (the pause grows after 3) and the daily download's tries.
        self.failures = 0
        self._tries: dict[date, int] = {}
        self._retry_at: datetime | None = None
        self._saved_at: datetime | None = None
        self.platforms_loaded = False
        self.cause: str | None = None
        # The open login repair is the memory, also after a restart: nothing calls
        # Orlen until the person logs in again there.
        registry = ir.async_get(hass)
        self.stopped: str | None = next(
            (
                key
                for key in LOGIN_ISSUES
                if registry.async_get_issue(DOMAIN, issue_id(entry, key)) is not None
            ),
            None,
        )

    @property
    def has_current_data(self) -> bool:
        """The last data hold through calls without an answer (the next try comes by
        itself). Not when nothing was downloaded, nor when the person has to log in."""

        return self.data is not None and self.stopped is None

    # -- the daily download ------------------------------------------------------

    def request_full_refresh(self) -> None:
        self._force_full = True
        self._retry_at = None

    def use_stored(self, data: D, statistics_version: object = 1) -> None:
        """Data kept from before a restart: the session is renewed at once, the full
        download waits for its night. ``statistics_version``: of the statistics written
        from these data (versions up to 1.0.6 did not keep it)."""

        self.data = data
        self._force_full = False
        if statistics_version != self.statistics_version:
            self._import_statistics(data)

    def slot(self, day: date) -> datetime:
        start = datetime.combine(day, FULL_REFRESH_WINDOW_START, ZONE)
        return start + timedelta(minutes=self._minute)

    def _last_slot(self, now: datetime) -> datetime:
        local = now.astimezone(ZONE)
        slot = self.slot(local.date())
        return slot if local >= slot else self.slot(local.date() - timedelta(days=1))

    def next_full(self, now: datetime) -> datetime:
        if self._retry_at is not None and self._retry_at > now:
            return self._retry_at
        local = now.astimezone(ZONE)
        slot = self.slot(local.date())
        return slot if local < slot else self.slot(local.date() + timedelta(days=1))

    def _full_due(self, now: datetime) -> bool:
        if self.data is None or self.data.fetched_at is None:
            return True
        if self._retry_at is not None and now < self._retry_at:
            return False
        if self._force_full:
            return True
        last = self._last_slot(now)
        if self.data.fetched_at >= last:
            return False
        return self._tries.get(last.date(), 0) <= FULL_REFRESH_RETRIES

    # -- the pace ----------------------------------------------------------------

    def _pause(self, now: datetime) -> timedelta:
        if self.failures < KEEP_ALIVE_FAILURES_BEFORE_BACKOFF:
            return KEEP_ALIVE_INTERVAL
        steps = self.failures - KEEP_ALIVE_FAILURES_BEFORE_BACKOFF + 1
        pause = min(KEEP_ALIVE_MAX_PAUSE, KEEP_ALIVE_BACKOFF_STEP * steps)
        # While the token lives, the next try comes before its reported expiry.
        last_try = self.account.token_expires
        if last_try is not None and last_try - KEEP_ALIVE_EXPIRY_MARGIN > now:
            pause = min(pause, last_try - KEEP_ALIVE_EXPIRY_MARGIN - now)
        return max(KEEP_ALIVE_INTERVAL, pause)

    # -- one pass ------------------------------------------------------------------

    # -- what a supplier gives ---------------------------------------------------------

    async def _fetch(self, now: datetime) -> D:
        raise NotImplementedError

    def _to_store(self, data: D | None) -> dict[str, Any] | None:
        raise NotImplementedError

    def _import_statistics(self, data: D) -> None:
        return

    def _data_diagnostics(self, data: D | None) -> dict[str, Any]:
        return {}

    async def _async_update_data(self) -> D:
        if self.stopped is not None:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=self.stopped)
        now = _now()
        full = self._full_due(now)
        try:
            if full:
                last = self._last_slot(now).date()
                self._tries[last] = self._tries.get(last, 0) + 1
                data = await self._fetch(now)
            else:
                await self.account.keep_alive()
                data = self.data
        except TokenRejected as err:
            await self.session_ended(getattr(err, "cause", None))
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        except CaptchaRequired as err:
            # Only at a login of the module itself (never Orlen): the person logs in once
            # in a browser, then in the repair. Nothing calls the supplier until then.
            self.last_error = err.key
            self.stopped = self.captcha_key
            self.async_update_listeners()
            self._raise_issue(self.captcha_key, fixable=True)
            await self.async_save_state(self.data)
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        except LockedOut as err:
            self._failed(err, full, now)
            self.update_interval = LOCKOUT_RETRY
            self._raise_issue(err.key)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=err.key,
                retry_after=LOCKOUT_RETRY.total_seconds(),
            ) from err
        except SupplierError as err:
            self._failed(err, full, now)
            if isinstance(err, self.named_issues):
                self._raise_issue(err.key)
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        self.last_error = None
        self.failures = 0
        self.update_interval = KEEP_ALIVE_INTERVAL
        if full:
            self._force_full = False
            self._retry_at = None
            week = now.date() - timedelta(days=7)
            self._tries = {day: n for day, n in self._tries.items() if day >= week}
            self._import_statistics(data)
            await self.async_save_state(data)
        else:
            self._save_later(now)
        for key in (LockedOut.key, self.captcha_key, *(c.key for c in self.named_issues)):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(self.config_entry, key))
        return data

    def _failed(self, err: SupplierError, full: bool, now: datetime) -> None:
        self.last_error = err.key
        self.failures += 1
        if full:
            self._retry_at = now + FULL_REFRESH_RETRY
        self.update_interval = self._pause(now)
        self._save_later(now)
        # Home Assistant tells the entities only of the first failure in a row; "yesterday"
        # is another day after midnight also without an answer.
        self.async_update_listeners()

    async def session_ended(self, cause: str | None = None) -> None:
        """The supplier refused the session: the reason and „Zaloguj ponownie” at once,
        no tries."""

        self.last_error = TokenRejected.key
        self.stopped = self.relogin_key
        # Said here: after a failure Home Assistant does not tell the entities of the next.
        self.async_update_listeners()
        self.cause = cause or self._cause()
        language = "pl" if str(self.hass.config.language).startswith("pl") else "en"
        text = CAUSES[self.cause][language] if self.cause in CAUSES else ""
        self._raise_issue(self.relogin_key, fixable=True, przyczyna=text)
        await self.async_save_state(self.data)

    # -- kept between restarts ----------------------------------------------------

    def _stored(self, data: D | None) -> dict[str, Any]:
        return {
            **self.account.export_state(),
            "data": self._to_store(data),
            "statystyki": self.statistics_version,
        }

    async def async_save_state(self, data: D | None = None) -> None:
        self._saved_at = _now()
        await self.store.async_save(self._stored(data if data is not None else self.data))

    def _save_later(self, now: datetime) -> None:
        if self._saved_at is None or now - self._saved_at >= STORE_EVERY:
            self.hass.async_create_task(self.async_save_state(), eager_start=True)
            return
        # Written when Home Assistant stops, if nothing writes it sooner.
        self.store.async_delay_save(lambda: self._stored(self.data), STORE_EVERY.total_seconds())

    def _cause(self) -> str | None:
        """Calls that failed before the refusal: the network; no call answered for an
        hour without failures: Home Assistant was off; otherwise not known."""

        if self.failures > 0:
            return self.cause_network
        last = self.account.measurement.last_answer
        try:
            answered = datetime.fromisoformat(last) if last else None
        except ValueError:
            answered = None
        if answered is not None and _now() - answered >= self.session_gap:
            return self.cause_ha
        return None

    def _raise_issue(self, key: str, fixable: bool = False, **placeholders: str) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id(self.config_entry, key),
            is_fixable=fixable,
            severity=ir.IssueSeverity.ERROR,
            translation_key=key,
            translation_placeholders={
                "username": self.config_entry.data[CONF_USERNAME],
                **placeholders,
            },
            data={"entry_id": self.config_entry.entry_id},
        )

    def diagnostics(self) -> dict[str, Any]:
        data = self.data
        now = _now()
        lived = self.account.session_seconds()
        expires = self.account.token_expires
        return {
            "ostatnie_pelne_pobranie": data.fetched_at.isoformat()  # type: ignore[attr-defined]
            if data is not None and data.fetched_at  # type: ignore[attr-defined]
            else None,
            "nastepne_pelne_pobranie": self.next_full(now).isoformat(),
            "ostatni_blad": self.last_error,
            **self._data_diagnostics(data),
            "sesja": {
                **self.account.export_state()["measurement"],
                "czas_zycia_min": lived // 60 if lived is not None else None,
                "token_wazny_jeszcze_min": int((expires - now).total_seconds() // 60)
                if expires is not None and self.account.has_token
                else None,
                "bledy_z_rzedu": self.failures,
                "nastepne_odnowienie_min": int(self.update_interval.total_seconds() // 60)
                if self.update_interval
                else None,
                "zatrzymana": self.stopped,
            },
        }


class OrlenCoordinator(SupplierCoordinator[OrlenData]):
    """One Orlen account (gas): nothing here ever logs in."""

    account: OrlenAccount
    # 2: the cost also from the bills of the kind PPG.
    statistics_version = 2

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._named_kinds: set[str] = set()

    @property
    def relogin_key(self) -> str:  # type: ignore[override]
        return RELOGIN if self.account.orlen_id else "relogin_ebok"

    async def _fetch(self, now: datetime) -> OrlenData:
        data = await self.account.fetch_all()
        self._name_other_kinds(data)
        return data

    def use_stored(self, data: OrlenData, statistics_version: object = 1) -> None:
        super().use_stored(data, statistics_version)
        self._name_other_kinds(data)

    def _name_other_kinds(self, data: OrlenData) -> None:
        """Invoices of a kind that is not counted as a bill of a period: said once per kind
        (until a restart), with the code of the kind only."""

        kinds = {kind_code(i.kind) for i in data.invoices if i.kind not in SETTLEMENT_KINDS}
        for kind in sorted(kinds - self._named_kinds):
            LOGGER.warning("Orlen: invoices of the kind %s are not counted as bills", kind)
        self._named_kinds |= kinds

    def _to_store(self, data: OrlenData | None) -> dict[str, Any] | None:
        return data_to_store(data)

    def _import_statistics(self, data: OrlenData) -> None:
        if "recorder" not in self.hass.config.components:
            return
        alone = len(data.meters) == 1
        for meter in data.meters:
            invoices = [i for i in data.invoices if meter.owns(i, alone)]
            self._imported[meter.key] = import_meter(self.hass, meter, invoices, ZONE)

    def _data_diagnostics(self, data: OrlenData | None) -> dict[str, Any]:
        meters: list[dict[str, Any]] = []
        invoices: dict[str, Any] = {}
        if data is not None:
            for index, meter in enumerate(data.meters, 1):
                days = [r.day for r in meter.readings]
                meters.append(
                    {
                        "licznik": index,
                        "odczyty": len(meter.readings),
                        "rzeczywiste": sum(1 for r in meter.readings if r.real),
                        "od": min(days).isoformat() if days else None,
                        "do": max(days).isoformat() if days else None,
                        "godziny_statystyk": self._imported.get(meter.key),
                    }
                )
            issued = [i.issued for i in data.invoices if i.issued]
            invoices = {
                "faktury": len(data.invoices),
                "od": min(issued).isoformat() if issued else None,
                "do": max(issued).isoformat() if issued else None,
                "nieoplacone": sum(1 for i in data.invoices if i.paid is False),
                "rodzaje": dict(sorted(Counter(kind_code(i.kind) for i in data.invoices).items())),
                "rozliczeniowe": sum(1 for i in data.invoices if i.settlement),
                # The cost is counted for a meter: an invoice of no known one is left out.
                "bez_licznika": sum(
                    1
                    for i in data.invoices
                    if not any(m.owns(i, len(data.meters) == 1) for m in data.meters)
                ),
            }
        return {"liczniki": meters, "rachunki": invoices}
