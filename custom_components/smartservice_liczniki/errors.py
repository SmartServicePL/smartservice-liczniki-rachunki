"""Named failures of the suppliers - every one has its own message in the UI.

The Orlen module raises these classes; the Energa modules raise their subclasses
(energa/errors.py) with their own keys, so the coordinator handles all alike."""

from __future__ import annotations


class SupplierError(Exception):
    """Base of the failures of every supplier."""

    key = "unknown"


OrlenError = SupplierError


class CannotConnect(OrlenError):
    """No answer, a timeout or an answer that is not what the service sends."""

    key = "cannot_connect"


class NoSession(CannotConnect):
    """eBOK answered, but it has no session after a login that ORLEN ID accepted."""

    key = "orlen_no_session"


class InvalidAuth(OrlenError):
    """ORLEN ID refused the e-mail or the password."""

    key = "invalid_auth"


class EbokInvalidAuth(InvalidAuth):
    """eBOK refused the e-mail or the password of its own login."""

    key = "ebok_invalid_auth"


class InvalidCode(OrlenError):
    """ORLEN ID refused the SMS code."""

    key = "invalid_code"


class CodeRequired(OrlenError):
    """ORLEN ID asks for an SMS code - only a person can give it."""

    key = "code_required"


class LockedOut(OrlenError):
    """Code 1025: too many login attempts, logins locked for 5 minutes."""

    key = "locked"


class CaptchaRequired(OrlenError):
    """ORLEN ID shows a captcha - it is never bypassed; only a person in a browser solves it."""

    key = "captcha"


class PageChanged(OrlenError):
    """The login pages are not what this module knows - Orlen changed them."""

    key = "page_changed"


class AccountNotLinked(OrlenError):
    """ORLEN ID let the person in, but no myORLEN account is linked with it (or the account
    is not activated yet) - only the person can finish it on the page of eBOK."""

    key = "orlen_not_linked"


class TokenRejected(OrlenError):
    """The eBOK token is no longer valid - a new login is needed."""

    key = "token_rejected"

    def __init__(self, message: str = "", cause: str | None = None) -> None:
        super().__init__(message)
        # Why, when the module knows it (coordinator.CAUSES).
        self.cause = cause


class EbokCodeError(OrlenError):
    """eBOK answered with a non-zero ``Code``."""

    key = "ebok_code"

    def __init__(self, code: int, message: str | None = None) -> None:
        super().__init__(f"eBOK code {code}")
        self.code = code
        self.message = message
