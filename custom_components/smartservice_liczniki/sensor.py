"""Few small entities of the current state; the history lives in statistics and actions."""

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
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import LicznikiConfigEntry
from .const import DOMAIN
from .coordinator import OrlenCoordinator
from .coordinator_energa import Energa24Coordinator, MeterCoordinator
from .orlen.models import Invoice, Meter, OrlenData
from .sensor_energa import bill_entities, point_entities

PARALLEL_UPDATES = 0
# The readings of the last years on the meter's entity, for programs that build
# their own view of the gas (e.g. a year to year comparison). Kept out of the
# recorder: the full history is in the statistics and the ``historia`` action.
HISTORY_ATTRIBUTE = "odczyty"
HISTORY_DAYS = 800
HISTORY_MAX = 60


def last_settlement(data: OrlenData) -> Invoice | None:
    kept = [i for i in data.invoices if i.settlement and i.issued]
    return max(kept, key=lambda i: i.issued or date.min) if kept else None


def unpaid(data: OrlenData) -> list[Invoice]:
    return [i for i in data.invoices if i.paid is False and (i.to_pay or 0) > 0]


def next_unpaid(data: OrlenData) -> Invoice | None:
    with_deadline = [i for i in unpaid(data) if i.deadline]
    return min(with_deadline, key=lambda i: i.deadline or date.max) if with_deadline else None


def payment_state(invoice: Invoice | None) -> str | None:
    if invoice is None or invoice.paid is None:
        return None
    return "opłacona" if invoice.paid else "do zapłaty"


# -- the meter -----------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class MeterDescription(SensorEntityDescription):
    value: Callable[[Meter], Any]
    attributes: Callable[[Meter], dict[str, Any]] | None = None


def _reading_attributes(meter: Meter) -> dict[str, Any]:
    latest = meter.latest()
    if latest is None:
        return {}
    since = latest.day - timedelta(days=HISTORY_DAYS)
    recent = [r for r in meter.readings if r.day >= since][-HISTORY_MAX:]
    return {
        "reading_date": latest.day.isoformat(),
        "reading_type": latest.kind,
        "reading_status": latest.status,
        "wear": latest.wear,
        HISTORY_ATTRIBUTE: [
            {"data": r.day.isoformat(), "m3": r.value, "typ": r.kind, "status": r.status}
            for r in recent
        ],
    }


METER_SENSORS = (
    MeterDescription(
        key="stan_licznika",
        translation_key="stan_licznika",
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        # No state class: the Energy dashboard takes the gas from the statistics of the
        # integration (by its real periods), never twice from this entity as well.
        value=lambda meter: latest.value if (latest := meter.latest()) else None,
        attributes=_reading_attributes,
    ),
    MeterDescription(
        key="data_odczytu",
        translation_key="data_odczytu",
        device_class=SensorDeviceClass.DATE,
        value=lambda meter: latest.day if (latest := meter.latest()) else None,
    ),
)


# -- the bills of the account ------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class AccountDescription(SensorEntityDescription):
    value: Callable[[OrlenData], Any]
    attributes: Callable[[OrlenData], dict[str, Any]] | None = None


def _due_attributes(data: OrlenData) -> dict[str, Any]:
    first = next_unpaid(data)
    return {
        "next_payment_date": first.deadline.isoformat() if first and first.deadline else None,
        "next_payment_amount_to_pay": first.to_pay if first else None,
    }


def _bill_attributes(data: OrlenData) -> dict[str, Any]:
    bill = last_settlement(data)
    if bill is None:
        return {}
    return {
        "last_invoice_date": bill.issued.isoformat() if bill.issued else None,
        "last_invoice_gross_amount": bill.gross,
        "last_invoice_wear_m3": bill.m3,
        "last_invoice_wear_KWH": bill.kwh,
        "okres_od": bill.start.isoformat() if bill.start else None,
        "okres_do": bill.end.isoformat() if bill.end else None,
        "termin": bill.deadline.isoformat() if bill.deadline else None,
        "stan": payment_state(bill),
    }


def _kwh_per_m3(data: OrlenData) -> float | None:
    bill = last_settlement(data)
    if bill is None or not bill.m3 or not bill.kwh:
        return None
    return round(bill.kwh / bill.m3, 3)


ACCOUNT_SENSORS = (
    AccountDescription(
        key="do_zaplaty",
        translation_key="do_zaplaty",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="PLN",
        suggested_display_precision=2,
        value=lambda data: round(sum(i.to_pay or 0.0 for i in unpaid(data)), 2),
        attributes=_due_attributes,
    ),
    AccountDescription(
        key="termin_platnosci",
        translation_key="termin_platnosci",
        device_class=SensorDeviceClass.DATE,
        value=lambda data: first.deadline if (first := next_unpaid(data)) else None,
    ),
    AccountDescription(
        key="ostatni_rachunek",
        translation_key="ostatni_rachunek",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="PLN",
        suggested_display_precision=2,
        value=lambda data: bill.gross if (bill := last_settlement(data)) else None,
        attributes=_bill_attributes,
    ),
    AccountDescription(
        key="kwh_na_m3",
        translation_key="kwh_na_m3",
        native_unit_of_measurement="kWh/m³",
        suggested_display_precision=2,
        value=_kwh_per_m3,
    ),
)


def account_device(coordinator: OrlenCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.config_entry.entry_id)},
        name="Orlen – rachunki za gaz",
        manufacturer="ORLEN",
        model="eBOK myORLEN",
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LicznikiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, Energa24Coordinator):
        async_add_entities(bill_entities(coordinator))
        return
    if isinstance(coordinator, MeterCoordinator):
        async_add_entities(point_entities(coordinator))
        return
    assert isinstance(coordinator, OrlenCoordinator)
    entities: list[SensorEntity] = [
        AccountSensor(coordinator, description) for description in ACCOUNT_SENSORS
    ]
    for meter in coordinator.data.meters:
        entities.extend(
            MeterSensor(coordinator, meter.key, description) for description in METER_SENSORS
        )
    async_add_entities(entities)


class AccountSensor(CoordinatorEntity[OrlenCoordinator], SensorEntity):
    _attr_has_entity_name = True
    entity_description: AccountDescription

    def __init__(self, coordinator: OrlenCoordinator, description: AccountDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{description.key}"
        self._attr_device_info = account_device(coordinator)

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        build = self.entity_description.attributes
        return build(self.coordinator.data) if build else None


class MeterSensor(CoordinatorEntity[OrlenCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({HISTORY_ATTRIBUTE})
    entity_description: MeterDescription

    def __init__(
        self, coordinator: OrlenCoordinator, key: str, description: MeterDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._key = key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{coordinator.config_entry.entry_id}_{key}")},
            name=f"Gazomierz …{key[-4:]}",
            manufacturer="ORLEN",
            model="Punkt poboru gazu",
        )

    def _meter(self) -> Meter | None:
        return next((m for m in self.coordinator.data.meters if m.key == self._key), None)

    @property
    def available(self) -> bool:
        return super().available and self._meter() is not None

    @property
    def native_value(self) -> Any:
        meter = self._meter()
        return self.entity_description.value(meter) if meter else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        meter = self._meter()
        build = self.entity_description.attributes
        return build(meter) if meter and build else None
