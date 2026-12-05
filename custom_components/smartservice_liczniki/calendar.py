"""Invoices as a calendar: one all-day event on the payment deadline of each."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import LicznikiConfigEntry
from .coordinator import OrlenCoordinator
from .coordinator_energa import Energa24Coordinator
from .energa.models import Bill
from .orlen.models import Invoice
from .sensor import account_device, payment_state
from .sensor_energa import bill_device, bill_state

PARALLEL_UPDATES = 0


def _amount(value: float | None) -> str:
    if value is None:
        return "?"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " zł"


def invoice_event(invoice: Invoice) -> CalendarEvent | None:
    if invoice.deadline is None:
        return None
    state = payment_state(invoice)
    amount = invoice.to_pay if invoice.paid is False else invoice.gross
    summary = f"Rachunek za gaz: {_amount(amount)}" + (f" – {state}" if state else "")
    period = (
        f"Okres {invoice.start:%d.%m.%Y}–{invoice.end:%d.%m.%Y}"
        if invoice.start and invoice.end
        else None
    )
    return CalendarEvent(
        start=invoice.deadline,
        end=invoice.deadline + timedelta(days=1),
        summary=summary,
        description=period,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LicznikiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, Energa24Coordinator):
        async_add_entities(
            BillCalendar(coordinator, account.key) for account in coordinator.data.accounts
        )
        return
    async_add_entities([InvoiceCalendar(coordinator)])  # type: ignore[arg-type]


class InvoiceCalendar(CoordinatorEntity[OrlenCoordinator], CalendarEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "rachunki"

    def __init__(self, coordinator: OrlenCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_rachunki"
        self._attr_device_info = account_device(coordinator)

    def _events(self) -> list[CalendarEvent]:
        events = [invoice_event(i) for i in self.coordinator.data.invoices]
        return sorted((e for e in events if e), key=lambda e: e.start)

    @property
    def event(self) -> CalendarEvent | None:
        today = dt_util.now().date()
        return next((e for e in self._events() if e.end > today), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        first, last = start_date.date(), end_date.date()
        return [e for e in self._events() if e.end > first and e.start < last]


def bill_event(bill: Bill) -> CalendarEvent | None:
    """Energa24 gives the day a bill was issued; the event stands on that day."""

    if bill.issued is None:
        return None
    state = bill_state(bill.paid)
    summary = f"Rachunek za prąd: {_amount(bill.amount)}" + (f" – {state}" if state else "")
    return CalendarEvent(
        start=bill.issued,
        end=bill.issued + timedelta(days=1),
        summary=summary,
        description=bill.title,
    )


class BillCalendar(CoordinatorEntity[Energa24Coordinator], CalendarEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "rachunki_prad"

    def __init__(self, coordinator: Energa24Coordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}_rachunki"
        self._attr_device_info = bill_device(coordinator, key)

    def _events(self) -> list[CalendarEvent]:
        account = next((a for a in self.coordinator.data.accounts if a.key == self._key), None)
        events = [bill_event(b) for b in account.bills] if account else []
        return sorted((e for e in events if e), key=lambda e: e.start)

    @property
    def event(self) -> CalendarEvent | None:
        today = dt_util.now().date()
        return next((e for e in self._events() if e.end > today), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        first, last = start_date.date(), end_date.date()
        return [e for e in self._events() if e.end > first and e.start < last]
