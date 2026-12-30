"""The failures of the Orlen module (the shared classes, errors.py)."""

from __future__ import annotations

from ..errors import (
    AccountNotLinked,
    CannotConnect,
    CaptchaRequired,
    CodeRequired,
    EbokCodeError,
    InvalidAuth,
    InvalidCode,
    LockedOut,
    OrlenError,
    PageChanged,
    SupplierError,
    TokenRejected,
)

__all__ = [
    "AccountNotLinked",
    "CannotConnect",
    "CaptchaRequired",
    "CodeRequired",
    "EbokCodeError",
    "InvalidAuth",
    "InvalidCode",
    "LockedOut",
    "OrlenError",
    "PageChanged",
    "SupplierError",
    "TokenRejected",
]
