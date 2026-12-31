"""Readings, invoices and meters of Orlen eBOK as plain data."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, tzinfo
import re
from typing import Any

from ..const import (
    CANCELLED_STATUSES,
    REAL_READING_TYPE,
    SETTLED_STATUS,
    SETTLEMENT_KINDS,
)

KIND_CODE = re.compile(r"[A-Za-z]{1,8}(?:_?\d{1,2})?")


def parse_day(value: object, zone: tzinfo) -> date | None:
    """The local day of an eBOK date.

    eBOK gives the DAY of a reading or an invoice. A text without a zone is already
    local (``…DateLocal``, plain dates); with a zone it is moved to the local zone
    first (``2026-12-01T00:00:00+00:00`` is 1.12 in Poland).
    """

    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(zone)
    return moment.date()


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if number == number and abs(number) != float("inf") else None


def _text(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    text = str(value).strip()
    return text or None


@dataclass(frozen=True, slots=True)
class Reading:
    day: date
    value: float
    wear: float | None
    kind: str | None
    status: str | None

    @property
    def real(self) -> bool:
        return self.kind == REAL_READING_TYPE and self.status == SETTLED_STATUS

    @property
    def cancelled(self) -> bool:
        return self.status in CANCELLED_STATUSES

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": self.day.isoformat(),
            "m3": self.value,
            "zuzycie_m3": self.wear,
            "typ": self.kind,
            "status": self.status,
            "rzeczywisty": self.real,
        }


def kind_code(kind: str | None) -> str:
    """The kind of an invoice for the log and the diagnostics: a short code, never
    anything else that could stand in its place."""

    if kind is None:
        return "brak"
    return kind if KIND_CODE.fullmatch(kind) else "inny"


@dataclass(frozen=True, slots=True)
class Invoice:
    number: str | None
    issued: date | None
    start: date | None
    end: date | None
    deadline: date | None
    gross: float | None
    to_pay: float | None
    paid: bool | None
    m3: float | None
    kwh: float | None
    kind: str | None
    credit_note: bool
    pp: str | None = None

    @property
    def settlement(self) -> bool:
        """An invoice for the gas used in its period - not a forecast or an instalment."""

        return self.kind in SETTLEMENT_KINDS and not self.credit_note

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        for key in ("issued", "start", "end", "deadline"):
            out[key] = out[key].isoformat() if out[key] else None
        return {
            "numer": out["number"],
            "data": out["issued"],
            "od": out["start"],
            "do": out["end"],
            "termin": out["deadline"],
            "brutto_zl": out["gross"],
            "do_zaplaty_zl": out["to_pay"],
            "oplacona": out["paid"],
            "m3": out["m3"],
            "kwh": out["kwh"],
            "rodzaj": out["kind"],
            "korekta": out["credit_note"],
            "licznik": out["pp"],
        }


@dataclass(slots=True)
class Meter:
    pp_number: str
    osd_number: str | None
    meter_number: str | None
    tariff: str | None
    readings: list[Reading] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.pp_number

    def owns(self, invoice: Invoice, alone: bool) -> bool:
        """The invoice is of this meter (by its point), or of the only meter."""

        if invoice.pp is None:
            return alone
        return invoice.pp in {self.pp_number, self.osd_number}

    def latest(self) -> Reading | None:
        kept = [r for r in self.readings if not r.cancelled]
        return max(kept, key=lambda r: r.day) if kept else None


@dataclass(slots=True)
class OrlenData:
    meters: list[Meter]
    invoices: list[Invoice]
    fetched_at: datetime | None = None


def meter_from(raw: dict[str, Any]) -> Meter | None:
    pp_number = _text(raw.get("PpNumber")) or _text(raw.get("IdPPG"))
    if pp_number is None:
        return None
    return Meter(
        pp_number=pp_number,
        osd_number=_text(raw.get("IdPPG")),
        meter_number=_text(raw.get("MeterNumber")),
        tariff=_text(raw.get("Tariff")),
    )


def reading_from(raw: dict[str, Any], zone: tzinfo) -> Reading | None:
    day = parse_day(raw.get("ReadingDateLocal"), zone) or parse_day(
        raw.get("ReadingDateUtc"), zone
    )
    value = _number(raw.get("Value"))
    if day is None or value is None or value < 0:
        return None
    return Reading(
        day=day,
        value=value,
        wear=_number(raw.get("Wear")),
        kind=_text(raw.get("Type")),
        status=_text(raw.get("Status")),
    )


def invoice_from(raw: dict[str, Any], zone: tzinfo) -> Invoice:
    paid = raw.get("IsPaid")
    return Invoice(
        number=_text(raw.get("Number")),
        issued=parse_day(raw.get("Date"), zone),
        start=parse_day(raw.get("StartDate"), zone),
        end=parse_day(raw.get("EndDate"), zone),
        deadline=parse_day(raw.get("PayingDeadlineDate"), zone),
        gross=_number(raw.get("GrossAmount")),
        to_pay=_number(raw.get("AmountToPay")),
        paid=paid if isinstance(paid, bool) else None,
        m3=_number(raw.get("WearM3") if raw.get("WearM3") is not None else raw.get("Wear")),
        kwh=_number(raw.get("WearKWH")),
        kind=_text(raw.get("Type")),
        credit_note=raw.get("IsCreditNote") is True,
        pp=_text(raw.get("IdPP")),
    )


# -- kept between restarts (a restart keeps the session alive, no full download) --


def _day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def data_to_store(data: OrlenData | None) -> dict[str, Any] | None:
    if data is None:
        return None

    def days(row: dict[str, Any]) -> dict[str, Any]:
        return {k: v.isoformat() if isinstance(v, date) else v for k, v in row.items()}

    return {
        "fetched_at": data.fetched_at.isoformat() if data.fetched_at else None,
        "meters": [
            {
                "pp_number": m.pp_number,
                "osd_number": m.osd_number,
                "meter_number": m.meter_number,
                "tariff": m.tariff,
                "readings": [days(asdict(r)) for r in m.readings],
            }
            for m in data.meters
        ],
        "invoices": [days(asdict(i)) for i in data.invoices],
    }


def data_from_store(raw: object) -> OrlenData | None:
    """The data saved before a restart; anything unreadable means a full download."""

    if not isinstance(raw, dict):
        return None
    try:
        meters = []
        for m in raw["meters"]:
            readings = [
                Reading(
                    day=_day(r["day"]) or date.min,
                    value=float(r["value"]),
                    wear=r.get("wear"),
                    kind=r.get("kind"),
                    status=r.get("status"),
                )
                for r in m.get("readings") or []
                if _day(r.get("day"))
            ]
            meters.append(
                Meter(
                    pp_number=str(m["pp_number"]),
                    osd_number=m.get("osd_number"),
                    meter_number=m.get("meter_number"),
                    tariff=m.get("tariff"),
                    readings=readings,
                )
            )
        invoices = [
            Invoice(
                **{
                    **i,
                    **{k: _day(i.get(k)) for k in ("issued", "start", "end", "deadline")},
                }
            )
            for i in raw["invoices"]
        ]
        fetched = raw.get("fetched_at")
        fetched_at = datetime.fromisoformat(fetched) if isinstance(fetched, str) else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if fetched_at is None:
        return None
    return OrlenData(meters=meters, invoices=invoices, fetched_at=fetched_at)
