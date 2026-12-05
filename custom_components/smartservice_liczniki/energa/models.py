"""The data of Energa24 (accounts, bills) and Mój Licznik (meter points, energy by hour)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

HOUR = timedelta(hours=1)


def number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        out = float(str(value).replace(",", ".")) if isinstance(value, str) else float(value)
    except ValueError:
        return None
    return out if out == out and abs(out) != float("inf") else None


def text(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    out = str(value).strip()
    return out or None


def day_of(value: object) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def moment_of(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


# -- Energa24 --------------------------------------------------------------------


@dataclass(slots=True)
class Bill:
    """One document of Energa24. ``payment_date`` is kept as Energa24 names it
    (``paymentDate``); whether it is the deadline or the day paid is measured by the
    diagnostics at the first real login, so no entity shows it as a deadline."""

    number: str | None
    title: str | None
    issued: date | None
    amount: float | None
    paid: bool | None
    payment_date: date | None = None
    interest: float | None = None


def bill_from(raw: dict[str, Any]) -> Bill:
    status = text(raw.get("status"))
    return Bill(
        number=text(raw.get("invoiceNumber")),
        title=text(raw.get("documentTitle")),
        issued=day_of(raw.get("issueDate")),
        amount=number(raw.get("invoiceAmount")),
        paid=True if status == "PAID" else False if status == "UNPAID" else None,
        payment_date=day_of(raw.get("paymentDate")),
        interest=number(raw.get("accruedInterest")),
    )


@dataclass(slots=True)
class BillAccount:
    number: str
    client: str
    kind: str | None
    ppes: list[str] = field(default_factory=list)
    bills: list[Bill] = field(default_factory=list)
    balance: float | None = None
    balance_status: str | None = None

    @property
    def key(self) -> str:
        return self.number

    def last_bill(self) -> Bill | None:
        dated = [b for b in self.bills if b.issued]
        return max(dated, key=lambda b: b.issued or date.min) if dated else None

    def unpaid(self) -> list[Bill]:
        return [b for b in self.bills if b.paid is False and (b.amount or 0) > 0]


@dataclass(slots=True)
class Energa24Data:
    accounts: list[BillAccount]
    fetched_at: datetime | None = None


def _bill_row(bill: Bill) -> dict[str, Any]:
    return {
        "number": bill.number,
        "title": bill.title,
        "issued": bill.issued.isoformat() if bill.issued else None,
        "amount": bill.amount,
        "paid": bill.paid,
        "payment_date": bill.payment_date.isoformat() if bill.payment_date else None,
        "interest": bill.interest,
    }


def energa24_to_store(data: Energa24Data | None) -> dict[str, Any] | None:
    if data is None:
        return None
    return {
        "fetched_at": data.fetched_at.isoformat() if data.fetched_at else None,
        "accounts": [
            {
                "number": a.number,
                "client": a.client,
                "kind": a.kind,
                "ppes": list(a.ppes),
                "bills": [_bill_row(b) for b in a.bills],
                "balance": a.balance,
                "balance_status": a.balance_status,
            }
            for a in data.accounts
        ],
    }


def energa24_from_store(raw: object) -> Energa24Data | None:
    if not isinstance(raw, dict):
        return None
    try:
        accounts = [
            BillAccount(
                number=str(a["number"]),
                client=str(a["client"]),
                kind=a.get("kind"),
                ppes=[str(p) for p in a.get("ppes") or []],
                bills=[
                    Bill(
                        number=b.get("number"),
                        title=b.get("title"),
                        issued=day_of(b.get("issued")),
                        amount=number(b.get("amount")),
                        paid=b.get("paid"),
                        payment_date=day_of(b.get("payment_date")),
                        interest=number(b.get("interest")),
                    )
                    for b in a.get("bills") or []
                ],
                balance=number(a.get("balance")),
                balance_status=a.get("balance_status"),
            )
            for a in raw["accounts"]
        ]
        fetched = moment_of(raw.get("fetched_at"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if fetched is None:
        return None
    return Energa24Data(accounts=accounts, fetched_at=fetched)


# -- Mój Licznik -------------------------------------------------------------------


@dataclass(slots=True)
class MeterPoint:
    """One meter point of Mój Licznik. ``plus``/``minus``: kWh per UTC hour (the hour's
    start) of A+ (taken from the grid) and A- (given to the grid)."""

    id: str
    ppe: str | None
    tariff: str | None
    serial: str | None
    exports: bool = False
    obis_plus: str | None = None
    obis_minus: str | None = None
    total_plus: float | None = None
    total_minus: float | None = None
    measured_at: datetime | None = None
    plus: dict[datetime, float] = field(default_factory=dict)
    minus: dict[datetime, float] = field(default_factory=dict)
    # The local days already read whole (the next passes read only the newest ones).
    days: set[date] = field(default_factory=set)
    # No data before this day (the meter or the account is newer): not read again.
    floor: date | None = None
    # kWh of the hours dropped from the kept history (the statistics' sums go on).
    offset_plus: float = 0.0
    offset_minus: float = 0.0

    @property
    def key(self) -> str:
        return self.ppe or self.id

    def day_total(self, day: date, zone: tzinfo, kind: str) -> float | None:
        """kWh of one local day (23, 24 or 25 hours), None when no hour of it is known."""

        start = local_midnight(day, zone)
        end = local_midnight(day + timedelta(days=1), zone)
        hours = self.plus if kind == "plus" else self.minus
        values = [value for moment, value in hours.items() if start <= moment < end]
        return round(sum(values), 3) if values else None


def local_midnight(day: date, zone: tzinfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=zone).astimezone(UTC)


@dataclass(slots=True)
class MeterData:
    meters: list[MeterPoint]
    fetched_at: datetime | None = None


def _hours_row(hours: dict[datetime, float]) -> dict[str, float]:
    return {moment.isoformat(): value for moment, value in sorted(hours.items())}


def _hours_from(raw: object) -> dict[datetime, float]:
    out: dict[datetime, float] = {}
    for key, value in (raw or {}).items() if isinstance(raw, dict) else ():
        moment, amount = moment_of(key), number(value)
        if moment is not None and amount is not None:
            out[moment] = amount
    return out


def meters_to_store(data: MeterData | None) -> dict[str, Any] | None:
    if data is None:
        return None
    return {
        "fetched_at": data.fetched_at.isoformat() if data.fetched_at else None,
        "meters": [
            {
                "id": m.id,
                "ppe": m.ppe,
                "tariff": m.tariff,
                "serial": m.serial,
                "exports": m.exports,
                "obis_plus": m.obis_plus,
                "obis_minus": m.obis_minus,
                "total_plus": m.total_plus,
                "total_minus": m.total_minus,
                "measured_at": m.measured_at.isoformat() if m.measured_at else None,
                "plus": _hours_row(m.plus),
                "minus": _hours_row(m.minus),
                "days": sorted(d.isoformat() for d in m.days),
                "floor": m.floor.isoformat() if m.floor else None,
                "offset_plus": m.offset_plus,
                "offset_minus": m.offset_minus,
            }
            for m in data.meters
        ],
    }


def meters_from_store(raw: object) -> MeterData | None:
    if not isinstance(raw, dict):
        return None
    try:
        meters = [
            MeterPoint(
                id=str(m["id"]),
                ppe=m.get("ppe"),
                tariff=m.get("tariff"),
                serial=m.get("serial"),
                exports=bool(m.get("exports")),
                obis_plus=m.get("obis_plus"),
                obis_minus=m.get("obis_minus"),
                total_plus=number(m.get("total_plus")),
                total_minus=number(m.get("total_minus")),
                measured_at=moment_of(m.get("measured_at")),
                plus=_hours_from(m.get("plus")),
                minus=_hours_from(m.get("minus")),
                days={d for d in (day_of(x) for x in m.get("days") or []) if d},
                floor=day_of(m.get("floor")),
                offset_plus=number(m.get("offset_plus")) or 0.0,
                offset_minus=number(m.get("offset_minus")) or 0.0,
            )
            for m in raw["meters"]
        ]
        fetched = moment_of(raw.get("fetched_at"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if fetched is None:
        return None
    return MeterData(meters=meters, fetched_at=fetched)
