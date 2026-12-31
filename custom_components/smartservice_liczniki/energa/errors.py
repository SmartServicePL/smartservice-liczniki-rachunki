"""Named failures of Energa24 and Mój Licznik: the shared classes with their own keys
(their own messages in the UI), so the coordinator handles them as the Orlen ones."""

from __future__ import annotations

from ..errors import (
    CannotConnect,
    CaptchaRequired,
    InvalidAuth,
    PageChanged,
    SupplierError,
    TokenRejected,
)

# -- Energa24 (the bills) -------------------------------------------------------------


class Energa24CannotConnect(CannotConnect):
    """No answer of Energa24, or an answer it does not send."""

    key = "e24_cannot_connect"


class Energa24InvalidAuth(InvalidAuth):
    """Energa24 refused the e-mail or the password."""

    key = "e24_invalid_auth"


class Energa24PageChanged(PageChanged):
    """The login pages of Energa24 are not what this module knows."""

    key = "e24_page_changed"


class Energa24Captcha(CaptchaRequired):
    """Energa24 shows a captcha - never bypassed."""

    key = "e24_captcha"


class Energa24SessionEnded(TokenRejected):
    """Energa24 refused the session (the refresh token) - a new login is needed."""

    key = "e24_token_rejected"


class Energa24NotLinked(SupplierError):
    """The ORLEN ID login worked, but Energa24 has no account linked with it (it shows
    its page of linking accounts - never filled in by this module)."""

    key = "e24_not_linked"


class Energa24NoAccount(SupplierError):
    """The login worked, but Energa24 shows no account with bills."""

    key = "e24_no_account"


# -- Mój Licznik (the meter) --------------------------------------------------------


class MeterCannotConnect(CannotConnect):
    """No answer of Mój Licznik, or an answer it does not send."""

    key = "ml_cannot_connect"


class MeterRefused(MeterCannotConnect):
    """Mój Licznik answered the login with a refusal, but without a reason it names."""


class MeterInvalidAuth(InvalidAuth):
    """Mój Licznik refused the e-mail or the password."""

    key = "ml_invalid_auth"


class MeterPageChanged(PageChanged):
    """The pages of Mój Licznik are not what this module knows."""

    key = "ml_page_changed"


class MeterCaptcha(CaptchaRequired):
    """Mój Licznik asks for a captcha - never bypassed; a person logs in once in a browser."""

    key = "ml_captcha"


class MeterSessionEnded(TokenRejected):
    """Mój Licznik ended the session and a new login with the saved password failed."""

    key = "ml_token_rejected"


class MeterMaintenance(CannotConnect):
    """Mój Licznik has a service break (its maintenance page)."""

    key = "ml_maintenance"


class MeterTooMany(CannotConnect):
    """Mój Licznik answered 429: too many calls; the next pass waits."""

    key = "ml_too_many"


class MeterNoMeters(SupplierError):
    """The login worked, but the account shows no meter."""

    key = "ml_no_meters"
