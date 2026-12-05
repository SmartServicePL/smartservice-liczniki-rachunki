"""The entities of Energa24 (bills) and Mój Licznik (the meter)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, ZONE
from .coordinator_energa import Energa24Coordinator, MeterCoordinator
from .energa.models import BillAccount, MeterPoint

# The days of the last two months on the meter's entity, for programs that draw their
# own bars; kept out of the recorder (the hours are in the statistics).
DAYS_ATTRIBUTE = "dni"
DAYS_KEPT = 62


def bill_state(paid: bool | None) -> str | None:
    if paid is None:
        return None
    return "opłacona" if paid else "do zapłaty"


# -- Energa24 ---------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class BillDescription(SensorEntityDescription):
    value: Callable[[BillAccount], Any]
    attributes: Callable[[BillAccount], dict[str, Any]] | None = None


def _last_bill_attributes(account: BillAccount) -> dict[str, Any]:
    bill = account.last_bill()
    if bill is None:
        return {}
    return {
        "data_wystawienia": bill.issued.isoformat() if bill.issued else None,
        "dokument": bill.title,
        "stan": bill_state(bill.paid),
        "rodzaj": account.kind,
    }


def _unpaid_attributes(account: BillAccount) -> dict[str, Any]:
    return {"nieoplacone": len(account.unpaid())}


BILL_SENSORS = (
    BillDescription(
        key="do_zaplaty",
        translation_key="do_zaplaty",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="PLN",
        suggested_display_precision=2,
        value=lambda account: round(sum(b.amount or 0.0 for b in account.unpaid()), 2),
        attributes=_unpaid_attributes,
    ),
    BillDescription(
        key="ostatni_rachunek",
        translation_key="ostatni_rachunek",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="PLN",
        suggested_display_precision=2,
        value=lambda account: bill.amount if (bill := account.last_bill()) else None,
        attributes=_last_bill_attributes,
    ),
)


def bill_device(coordinator: Energa24Coordinator, key: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.config_entry.entry_id}_{key}")},
        name=f"Energa24 – rachunki …{key[-4:]}",
        manufacturer="ENERGA-OBRÓT",
        model="ENERGA24",
    )


class BillSensor(CoordinatorEntity[Energa24Coordinator], SensorEntity):
    _attr_has_entity_name = True
    entity_description: BillDescription

    def __init__(
        self, coordinator: Energa24Coordinator, key: str, description: BillDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._key = key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}_{description.key}"
        self._attr_device_info = bill_device(coordinator, key)

    def _account(self) -> BillAccount | None:
        return next((a for a in self.coordinator.data.accounts if a.key == self._key), None)

    @property
    def available(self) -> bool:
        return super().available and self._account() is not None

    @property
    def native_value(self) -> Any:
        account = self._account()
        return self.entity_description.value(account) if account else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        account = self._account()
        build = self.entity_description.attributes
        return build(account) if account and build else None


def bill_entities(coordinator: Energa24Coordinator) -> list[SensorEntity]:
    return [
        BillSensor(coordinator, account.key, description)
        for account in coordinator.data.accounts
        for description in BILL_SENSORS
    ]


# -- Mój Licznik ---------------------------------------------------------------------


def _yesterday() -> date:
    return dt_util.now(ZONE).date() - timedelta(days=1)


@dataclass(frozen=True, kw_only=True)
class PointDescription(SensorEntityDescription):
    value: Callable[[MeterPoint], Any]
    attributes: Callable[[MeterPoint], dict[str, Any]] | None = None
    exports_only: bool = False


def _days_attributes(point: MeterPoint) -> dict[str, Any]:
    last = _yesterday()
    rows = []
    for n in range(DAYS_KEPT - 1, -1, -1):
        day = last - timedelta(days=n)
        plus = point.day_total(day, ZONE, "plus")
        minus = point.day_total(day, ZONE, "minus") if point.exports else None
        if plus is None and minus is None:
            continue
        rows.append({"data": day.isoformat(), "pobor": plus, "oddanie": minus})
    return {"dzien": last.isoformat(), DAYS_ATTRIBUTE: rows}


POINT_SENSORS = (
    PointDescription(
        key="stan_poboru",
        translation_key="stan_poboru",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        # No state class: the Energy dashboard takes the energy from the statistics of
        # the integration (by the real hours), never twice from this entity as well.
        value=lambda point: point.total_plus,
    ),
    PointDescription(
        key="stan_oddania",
        translation_key="stan_oddania",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value=lambda point: point.total_minus,
        exports_only=True,
    ),
    PointDescription(
        key="pobor_wczoraj",
        translation_key="pobor_wczoraj",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value=lambda point: point.day_total(_yesterday(), ZONE, "plus"),
        attributes=_days_attributes,
    ),
    PointDescription(
        key="oddanie_wczoraj",
        translation_key="oddanie_wczoraj",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value=lambda point: point.day_total(_yesterday(), ZONE, "minus"),
        exports_only=True,
    ),
    PointDescription(
        key="czas_odczytu",
        translation_key="czas_odczytu",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda point: point.measured_at,
    ),
)


class PointSensor(CoordinatorEntity[MeterCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({DAYS_ATTRIBUTE})
    entity_description: PointDescription

    def __init__(
        self, coordinator: MeterCoordinator, key: str, description: PointDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._key = key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{coordinator.config_entry.entry_id}_{key}")},
            name=f"Licznik prądu …{key[-4:]}",
            manufacturer="ENERGA-OPERATOR",
            model="Mój Licznik",
        )

    def _point(self) -> MeterPoint | None:
        return next((m for m in self.coordinator.data.meters if m.key == self._key), None)

    @property
    def available(self) -> bool:
        return super().available and self._point() is not None

    @property
    def native_value(self) -> Any:
        point = self._point()
        return self.entity_description.value(point) if point else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        point = self._point()
        build = self.entity_description.attributes
        return build(point) if point and build else None


def point_entities(coordinator: MeterCoordinator) -> list[SensorEntity]:
    return [
        PointSensor(coordinator, point.key, description)
        for point in coordinator.data.meters
        for description in POINT_SENSORS
        if point.exports or not description.exports_only
    ]
