"""Gas and its cost as external statistics for the Energy dashboard.

The gas of one period between two readings is spread evenly over every hour of the
period: from the local midnight of the first reading's day to the local midnight of
the second one (days of 23 and 25 hours counted as they are). The cost of a
settlement invoice is spread the same way over its period. Every full download
writes the whole history again, so corrections of the supplier land in place.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from itertools import pairwise
import re
from typing import Any

from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .energa.models import MeterPoint
from .orlen.models import Invoice, Meter, Reading

HOUR = timedelta(hours=1)


def statistic_slug(key: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return re.sub(r"_+", "_", slug) or "licznik"


def gas_statistic_id(meter: Meter) -> str:
    return f"{DOMAIN}:gaz_{statistic_slug(meter.key)}"


def cost_statistic_id(meter: Meter) -> str:
    return f"{DOMAIN}:gaz_koszt_{statistic_slug(meter.key)}"


def _midnight(day: date, zone: tzinfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=zone).astimezone(UTC)


def _spread(first: date, last: date, amount: float, zone: tzinfo) -> list[tuple[datetime, float]]:
    """``amount`` spread over the hours from local midnight of ``first`` to that of ``last``."""

    start, end = _midnight(first, zone), _midnight(last, zone)
    hours = int((end - start) / HOUR)
    if hours <= 0:
        return []
    share = amount / hours
    return [(start + HOUR * step, share) for step in range(hours)]


def gas_hours(readings: Iterable[Reading], zone: tzinfo) -> list[tuple[datetime, float]]:
    """m³ per UTC hour from the readings (cancelled ones skipped, one per day)."""

    by_day: dict[date, Reading] = {}
    for reading in sorted((r for r in readings if not r.cancelled), key=lambda r: r.day):
        by_day[reading.day] = reading
    ordered = list(by_day.values())
    out: list[tuple[datetime, float]] = []
    for before, after in pairwise(ordered):
        used = after.value - before.value
        if used < 0:
            # A new gas meter: its own consumption, when eBOK gives it, starts from zero.
            used = after.wear if after.wear is not None and after.wear >= 0 else 0.0
        out.extend(_spread(before.day, after.day, used, zone))
    return out


def cost_hours(invoices: Iterable[Invoice], zone: tzinfo) -> list[tuple[datetime, float]]:
    """PLN per UTC hour from settlement invoices over their periods."""

    hours: dict[datetime, float] = {}
    for invoice in invoices:
        if not invoice.settlement or invoice.gross is None or not invoice.start or not invoice.end:
            continue
        for moment, share in _spread(
            invoice.start, invoice.end + timedelta(days=1), invoice.gross, zone
        ):
            hours[moment] = hours.get(moment, 0.0) + share
    return sorted(hours.items())


def cumulative(hours: list[tuple[datetime, float]], start: float = 0.0) -> list[StatisticData]:
    total = start
    out: list[StatisticData] = []
    for moment, amount in hours:
        total += amount
        out.append(StatisticData(start=moment, state=round(total, 6), sum=round(total, 6)))
    return out


def _metadata(statistic_id: str, name: str, unit: str, unit_class: str | None) -> StatisticMetaData:
    meta: dict[str, Any] = {
        "has_sum": True,
        "name": name,
        "source": DOMAIN,
        "statistic_id": statistic_id,
        "unit_of_measurement": unit,
    }
    fields = StatisticMetaData.__annotations__
    if "mean_type" in fields:
        from homeassistant.components.recorder.models import StatisticMeanType

        meta["mean_type"] = StatisticMeanType.NONE
    else:  # pragma: no cover - Home Assistant before mean_type
        meta["has_mean"] = False
    if "unit_class" in fields:
        meta["unit_class"] = unit_class
    return StatisticMetaData(**meta)  # type: ignore[typeddict-item]


def meter_label(meter: Meter) -> str:
    return f"Gaz Orlen …{meter.key[-4:]}"


def import_meter(hass: HomeAssistant, meter: Meter, invoices: list[Invoice], zone: tzinfo) -> int:
    """Writes both statistics of a meter; returns the number of gas hours."""

    from homeassistant.components.recorder.statistics import async_add_external_statistics

    gas = cumulative(gas_hours(meter.readings, zone))
    if gas:
        async_add_external_statistics(
            hass,
            _metadata(
                gas_statistic_id(meter), meter_label(meter), UnitOfVolume.CUBIC_METERS, "volume"
            ),
            gas,
        )
    cost = cumulative(cost_hours(invoices, zone))
    if cost:
        async_add_external_statistics(
            hass,
            _metadata(cost_statistic_id(meter), f"{meter_label(meter)} – koszt", "PLN", None),
            cost,
        )
    return len(gas)


# -- electricity (Mój Licznik) ---------------------------------------------------------

ENERGY_KINDS = {"plus": ("pobor", "pobór z sieci"), "minus": ("oddanie", "oddanie do sieci")}


def energy_statistic_id(point: MeterPoint, kind: str) -> str:
    return f"{DOMAIN}:prad_{ENERGY_KINDS[kind][0]}_{statistic_slug(point.key)}"


def import_energy(hass: HomeAssistant, point: MeterPoint) -> int:
    """The energy of a meter point by its real hours (kWh), A+ and, when the meter gives
    it, A-. The whole kept history is written again, so corrections land in place."""

    from homeassistant.components.recorder.statistics import async_add_external_statistics

    written = 0
    kinds = ["plus", "minus"] if point.exports else ["plus"]
    for kind in kinds:
        hours = sorted((point.plus if kind == "plus" else point.minus).items())
        # The energy of hours dropped from the kept history stays in the sum.
        rows = cumulative(hours, point.offset_plus if kind == "plus" else point.offset_minus)
        if not rows:
            continue
        label = f"Prąd …{point.key[-4:]} – {ENERGY_KINDS[kind][1]}"
        async_add_external_statistics(
            hass,
            _metadata(
                energy_statistic_id(point, kind), label, UnitOfEnergy.KILO_WATT_HOUR, "energy"
            ),
            rows,
        )
        written += len(rows)
    return written
