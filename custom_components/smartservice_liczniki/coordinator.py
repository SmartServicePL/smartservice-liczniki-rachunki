"""The coordinator of one Orlen account: keep-alive every 45 min, full download every 6 h."""

from __future__ import annotations

from datetime import UTC, datetime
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
    FULL_REFRESH_INTERVAL,
    KEEP_ALIVE_INTERVAL,
    LOCKOUT_RETRY,
    ZONE,
)
from .orlen.account import OrlenAccount
from .orlen.errors import (
    CannotConnect,
    CaptchaRequired,
    CodeRequired,
    EbokCodeError,
    InvalidAuth,
    LockedOut,
    OrlenError,
    PageChanged,
)
from .orlen.models import OrlenData
from .statistics import import_meter

LOGGER = logging.getLogger(__name__)


# The repairs whose way out is a new login (repairs.LoginRepairFlow).
RELOGIN = "relogin"
LOGIN_ISSUES = (CaptchaRequired.key, RELOGIN)


def issue_id(entry: ConfigEntry, key: str) -> str:
    return f"{entry.entry_id}_{key}"


class OrlenCoordinator(DataUpdateCoordinator[OrlenData]):
    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, account: OrlenAccount, store: Store
    ) -> None:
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
        # A captcha or a refused password stops every login until the person logs in
        # again in the repair (repairs.py); no automatic attempt meanwhile, also after a
        # restart: the open repair is the memory.
        self.platforms_loaded = False
        registry = ir.async_get(hass)
        self.stopped: str | None = next(
            (
                key
                for key in LOGIN_ISSUES
                if registry.async_get_issue(DOMAIN, issue_id(entry, key)) is not None
            ),
            None,
        )

    def request_full_refresh(self) -> None:
        self._force_full = True

    def _full_due(self) -> bool:
        if self._force_full or self.data is None or self.data.fetched_at is None:
            return True
        return datetime.now(UTC) - self.data.fetched_at >= FULL_REFRESH_INTERVAL

    async def _async_update_data(self) -> OrlenData:
        if self.stopped is not None:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=self.stopped)
        try:
            if self._full_due():
                data = await self.account.fetch_all()
                self._force_full = False
                self._import_statistics(data)
            else:
                await self.account.keep_alive()
                data = self.data
        except (CodeRequired, InvalidAuth) as err:
            self.last_error = err.key
            self.stopped = RELOGIN
            self._raise_issue(RELOGIN, fixable=True)
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        except CaptchaRequired as err:
            self.last_error = err.key
            self.stopped = err.key
            self._raise_issue(err.key, fixable=True)
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        except LockedOut as err:
            self.last_error = err.key
            self._raise_issue(err.key)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=err.key,
                retry_after=LOCKOUT_RETRY.total_seconds(),
            ) from err
        except PageChanged as err:
            self.last_error = err.key
            self._raise_issue(err.key)
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        except (CannotConnect, EbokCodeError, OrlenError) as err:
            self.last_error = err.key
            raise UpdateFailed(translation_domain=DOMAIN, translation_key=err.key) from err
        finally:
            await self.store.async_save(self.account.export_state())
        self.last_error = None
        for key in (PageChanged.key, LockedOut.key, CaptchaRequired.key):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(self.config_entry, key))
        return data

    def _raise_issue(self, key: str, fixable: bool = False) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id(self.config_entry, key),
            is_fixable=fixable,
            severity=ir.IssueSeverity.ERROR,
            translation_key=key,
            translation_placeholders={"username": self.config_entry.data[CONF_USERNAME]},
            data={"entry_id": self.config_entry.entry_id},
        )

    def _import_statistics(self, data: OrlenData) -> None:
        if "recorder" not in self.hass.config.components:
            return
        alone = len(data.meters) == 1
        for meter in data.meters:
            invoices = [i for i in data.invoices if meter.owns(i, alone)]
            self._imported[meter.key] = import_meter(self.hass, meter, invoices, ZONE)

    def diagnostics(self) -> dict[str, Any]:
        data = self.data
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
            }
        return {
            "ostatnie_pelne_pobranie": data.fetched_at.isoformat()
            if data is not None and data.fetched_at
            else None,
            "ostatni_blad": self.last_error,
            "liczniki": meters,
            "rachunki": invoices,
            "sesja": self.account.export_state()["measurement"],
        }
