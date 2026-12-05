"""Gas spread over the real periods, with days of 23 and 25 hours."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from custom_components.smartservice_liczniki.const import ZONE
from custom_components.smartservice_liczniki.orlen.models import Invoice, Meter, Reading
from custom_components.smartservice_liczniki.statistics import (
    _metadata,
    cost_hours,
    cumulative,
    gas_hours,
    gas_statistic_id,
)


def r(day: date, value: float, wear: float | None = None, status: str = "ROZL") -> Reading:
    return Reading(day=day, value=value, wear=wear, kind="Receiver", status=status)


def test_autumn_change_of_time_has_25_hour_day() -> None:
    hours = gas_hours([r(date(2026, 10, 5), 1100), r(date(2026, 11, 4), 1180)], ZONE)
    assert len(hours) == 30 * 24 + 1
    assert hours[0][0] == datetime(2026, 10, 4, 22, tzinfo=UTC)  # 5.10 00:00 local
    assert sum(v for _, v in hours) == pytest.approx(80)


def test_spring_change_of_time_has_23_hour_day() -> None:
    hours = gas_hours([r(date(2026, 3, 28), 500), r(date(2026, 3, 30), 510)], ZONE)
    assert len(hours) == 47


def test_cancelled_skipped_and_new_meter_uses_its_own_wear() -> None:
    readings = [
        r(date(2026, 1, 1), 900),
        r(date(2026, 1, 2), 950, status="ANUL_KLIENT"),
        r(date(2026, 1, 3), 920),
        r(date(2026, 1, 4), 5, wear=5),
    ]
    hours = gas_hours(readings, ZONE)
    assert sum(v for _, v in hours) == pytest.approx(20 + 5)


def test_cost_spread_over_the_invoice_period_with_its_last_day() -> None:
    bill = Invoice(None, date(2026, 12, 3), date(2026, 11, 4), date(2026, 12, 1),
                   date(2026, 12, 17), 600.0, 600.0, False, 120.0, 1428.0, "R", False)
    hours = cost_hours([bill], ZONE)
    assert len(hours) == 28 * 24
    assert sum(v for _, v in hours) == pytest.approx(600)
    stats = cumulative(hours)
    assert stats[-1]["sum"] == pytest.approx(600)


def test_metadata_for_new_home_assistant() -> None:
    meter = Meter("8018-0000 0001", "PPG1", None, None)
    meta = _metadata(gas_statistic_id(meter), "x", "m³", "volume")
    assert meta["statistic_id"] == "smartservice_liczniki:gaz_8018_0000_0001"
    assert meta["source"] == "smartservice_liczniki"
    assert meta["has_sum"] is True
    assert meta["unit_class"] == "volume"
    assert int(meta["mean_type"]) == 0
