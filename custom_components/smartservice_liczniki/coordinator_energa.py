"""The coordinators of Energa24 (bills) and Mój Licznik (the meter): the same pace as
the gas (coordinator.SupplierCoordinator), their own data and repairs."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .const import ZONE
from .coordinator import SupplierCoordinator
from .energa.energa24 import Energa24Account
from .energa.errors import (
    Energa24NoAccount,
    Energa24PageChanged,
    MeterMaintenance,
    MeterNoMeters,
    MeterPageChanged,
)
from .energa.models import (
    Energa24Data,
    MeterData,
    energa24_to_store,
    meters_to_store,
)
from .energa.mojlicznik import MeterAccount
from .statistics import import_energy


def _today(now: datetime) -> date:
    return now.astimezone(ZONE).date()


class Energa24Coordinator(SupplierCoordinator[Energa24Data]):
    """One account of Energa24. The refresh token ends 30 minutes after its last use."""

    account: Energa24Account
    session_gap = SupplierCoordinator.session_gap / 2
    cause_ha = "ha_e24"
    cause_network = "siec_e24"
    captcha_key = "captcha_energa24"
    named_issues = (Energa24PageChanged, Energa24NoAccount)

    @property
    def relogin_key(self) -> str:  # type: ignore[override]
        return "relogin_energa24_oid" if self.account.orlen_id else "relogin_energa24"

    async def _fetch(self, now: datetime) -> Energa24Data:
        return await self.account.fetch_all(_today(now))

    def _to_store(self, data: Energa24Data | None) -> dict[str, Any] | None:
        return energa24_to_store(data)

    def _data_diagnostics(self, data: Energa24Data | None) -> dict[str, Any]:
        accounts: list[dict[str, Any]] = []
        for index, account in enumerate(data.accounts if data else [], 1):
            issued = [b.issued for b in account.bills if b.issued]
            unpaid = [b for b in account.bills if b.paid is False]
            paid = [b for b in account.bills if b.paid is True]
            accounts.append(
                {
                    "konto": index,
                    "rodzaj": account.kind,
                    "punkty_poboru": len(account.ppes),
                    "dokumenty": len(account.bills),
                    "od": min(issued).isoformat() if issued else None,
                    "do": max(issued).isoformat() if issued else None,
                    "nieoplacone": len(unpaid),
                    # What ``paymentDate`` means is measured here, without amounts or
                    # dates: a deadline would be given for unpaid documents as well.
                    "nieoplacone_z_data_platnosci": sum(1 for b in unpaid if b.payment_date),
                    "oplacone_z_data_platnosci": sum(1 for b in paid if b.payment_date),
                    "saldo_znak": None
                    if account.balance is None
                    else "-" if account.balance < 0 else "+" if account.balance > 0 else "0",
                    "saldo_stan": account.balance_status,
                }
            )
        return {"logowanie": "ORLEN ID" if self.account.orlen_id else "Energa24",
                "konta": accounts}


class MeterCoordinator(SupplierCoordinator[MeterData]):
    """One account of Mój Licznik: the energy of finished days, by hour."""

    account: MeterAccount
    relogin_key = "relogin_mojlicznik"
    captcha_key = "captcha_mojlicznik"
    named_issues = (MeterPageChanged, MeterNoMeters, MeterMaintenance)

    async def _fetch(self, now: datetime) -> MeterData:
        return await self.account.fetch_all(self.data, _today(now))

    def _to_store(self, data: MeterData | None) -> dict[str, Any] | None:
        return meters_to_store(data)

    def _import_statistics(self, data: MeterData) -> None:
        if "recorder" not in self.hass.config.components:
            return
        for point in data.meters:
            self._imported[point.key] = import_energy(self.hass, point)

    def _data_diagnostics(self, data: MeterData | None) -> dict[str, Any]:
        meters: list[dict[str, Any]] = []
        for index, point in enumerate(data.meters if data else [], 1):
            hours = sorted(point.plus)
            meters.append(
                {
                    "licznik": index,
                    "taryfa": point.tariff,
                    "oddaje_do_sieci": point.exports,
                    "godziny_poboru": len(point.plus),
                    "godziny_oddania": len(point.minus),
                    "od": hours[0].isoformat() if hours else None,
                    "do": hours[-1].isoformat() if hours else None,
                    "dni_pelne": len(point.days),
                    "brak_danych_przed": point.floor.isoformat() if point.floor else None,
                    "godziny_statystyk": self._imported.get(point.key),
                }
            )
        return {"sposob": self.account.mode, "liczniki": meters}
