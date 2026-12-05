"""strings.json is the English translation; Polish has the same keys."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parent.parent / "custom_components" / "smartservice_liczniki"


def keys(value: object, prefix: str = "") -> set[str]:
    if isinstance(value, dict):
        out: set[str] = set()
        for key, item in value.items():
            out |= keys(item, f"{prefix}.{key}")
        return out
    return {prefix}


def load(name: str) -> dict:
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def test_english_is_strings() -> None:
    assert (ROOT / "strings.json").read_bytes() == (ROOT / "translations" / "en.json").read_bytes()


def test_polish_has_the_same_keys() -> None:
    assert keys(load("translations/pl.json")) == keys(load("strings.json"))


def test_every_error_key_has_a_text() -> None:
    from custom_components.smartservice_liczniki import errors
    from custom_components.smartservice_liczniki.energa import errors as energa_errors

    texts = load("translations/pl.json")
    for module in (errors, energa_errors):
        for item in vars(module).values():
            if isinstance(item, type) and issubclass(item, errors.SupplierError):
                assert item.key in texts["config"]["error"], item
                assert item.key in texts["exceptions"], item


def test_every_issue_of_the_coordinators_has_a_text() -> None:
    from custom_components.smartservice_liczniki.coordinator import LOGIN_ISSUES
    from custom_components.smartservice_liczniki.coordinator_energa import (
        Energa24Coordinator,
        MeterCoordinator,
    )

    issues = load("translations/pl.json")["issues"]
    for key in LOGIN_ISSUES:
        assert "haslo" in issues[key]["fix_flow"]["step"], key
    for coordinator in (Energa24Coordinator, MeterCoordinator):
        for error in coordinator.named_issues:
            assert error.key in issues, error
