"""The bills of eBOK of the kind ``PPG`` (monthly, with their period, m³ and kWh) are
settlement invoices like ``R``. The amounts are invented."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.smartservice_liczniki.const import ZONE
from custom_components.smartservice_liczniki.orlen.models import Invoice, invoice_from, kind_code

from .fake_orlen import ppg_invoices


def bills(**changes: Any) -> list[Invoice]:
    return [invoice_from({**raw, **changes}, ZONE) for raw in ppg_invoices()]


@pytest.mark.parametrize("kind", ["R", "PPG"])
def test_a_settlement_invoice_and_never_its_correction(kind: str) -> None:
    assert all(bill.settlement for bill in bills(Type=kind))
    assert not any(bill.settlement for bill in bills(Type=kind, IsCreditNote=True))


@pytest.mark.parametrize("kind", ["P", "ppg", "PPGX", "", None])
def test_another_kind_is_not_a_settlement(kind: str | None) -> None:
    assert not any(bill.settlement for bill in bills(Type=kind))


def test_the_period_the_gas_and_the_amounts_of_ppg() -> None:
    paid, due = bills()
    assert (paid.kind, paid.m3, paid.kwh) == ("PPG", 90.0, 1035.0)
    assert (paid.gross, paid.paid) == (450.0, True)
    assert (str(due.start), str(due.end), str(due.deadline)) == (
        "2026-11-04", "2026-12-01", "2026-12-21"
    )
    assert (due.paid, due.to_pay) == (False, 550.0)


def test_only_the_code_of_a_kind_is_said() -> None:
    """A log and the diagnostics never get a number, an amount or a name."""

    assert [kind_code(kind) for kind in ("PPG", "KOR_2", None)] == ["PPG", "KOR_2", "brak"]
    assert kind_code("F/123/2026") == kind_code("123456") == kind_code("Jan Kowalski") == "inny"
