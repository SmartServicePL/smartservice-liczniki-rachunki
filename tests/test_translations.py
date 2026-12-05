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
    from custom_components.smartservice_liczniki.orlen import errors

    texts = load("translations/pl.json")
    for item in vars(errors).values():
        if isinstance(item, type) and issubclass(item, errors.OrlenError):
            assert item.key in texts["config"]["error"]
            assert item.key in texts["exceptions"]
