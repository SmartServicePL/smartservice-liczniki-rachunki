"""The wizard: one step for every supplier, each can be skipped.

1. Orlen - Gaz: e-mail and password of ORLEN ID, then the SMS code; or the login of
   eBOK itself (no code).
2. Energa24 (bills for electricity): right after the gas login the wizard checks in
   the same session whether the account of Energa24 is linked with ORLEN ID. Linked:
   no second login. Not linked: the person logs in with the account of Energa24 (or
   with ORLEN ID), and the step says in one sentence why.
3. Mój Licznik (the meter of ENERGA-OPERATOR): always its own login.

Every supplier becomes its own entry (its own devices and repairs); the first one is
the entry of this flow, the next ones come in through ``import`` with the session of
the login made here (no second login, no second SMS).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
import secrets
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import SOURCE_IMPORT, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.translation import async_get_translations

from .const import (
    CONF_DEVICE_ID,
    CONF_ORLEN_ID,
    CONF_PROVIDER,
    DOMAIN,
    PROVIDER_ENERGA24,
    PROVIDER_MOJLICZNIK,
    PROVIDER_ORLEN,
)
from .energa.energa24 import LINKED, NOT_LINKED
from .errors import SupplierError
from .logins import Energa24Driver, MeterDriver, OrlenDriver

LOGGER = logging.getLogger(__name__)
CONF_CODE = "kod"

LOGIN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)
PASSWORD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        )
    }
)
CODE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CODE): TextSelector(
            TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="one-time-code")
        )
    }
)

TITLES = {
    PROVIDER_ORLEN: "Orlen – Gaz",
    PROVIDER_ENERGA24: "Energa24 – rachunki za prąd",
    PROVIDER_MOJLICZNIK: "Mój Licznik – prąd",
}
# Why the step of Energa24 asks for a login (``{przyczyna}``), after the gas login.
WHY_NOT_LINKED = "osobne"
WHY_ASKED_AGAIN = "ponownie"
WHY_NO_ANSWER = "brak_odpowiedzi"


def unique_id(provider: str, username: str) -> str:
    return f"{provider}_{username.strip().lower()}"


@dataclass(slots=True)
class Chosen:
    """One supplier logged in in this wizard."""

    provider: str
    unique_id: str
    data: dict[str, Any]
    state: dict[str, Any]


class LicznikiConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._username = ""
        self._device_id = ""
        self._chosen: list[Chosen] = []
        self._orlen: OrlenDriver | None = None
        self._orlen_id = True
        self._energa: Energa24Driver | None = None
        self._why = ""
        # The e-mails typed at Energa24, by the way of the login (ORLEN ID or not).
        self._energa_usernames: dict[bool, str] = {}
        self._meter_username = ""

    def _taken(self, provider: str, username: str) -> bool:
        uid = unique_id(provider, username)
        return uid in self._async_current_ids(include_ignore=False) or any(
            c.unique_id == uid for c in self._chosen
        )

    async def _password(
        self, driver: Any, password: str, errors: dict[str, str], code_step: str
    ) -> ConfigFlowResult | bool:
        """The password step of a driver: True when logged in, a form of the code
        step, or False with the error named."""

        try:
            done = await driver.start(password)
        except SupplierError as err:
            LOGGER.warning("Login: password step refused - %s (%s)", err.key, err)
            errors["base"] = err.key
            return False
        except Exception:
            LOGGER.exception("Login failed")
            errors["base"] = "unknown"
            return False
        if not done:
            return self.async_show_form(step_id=code_step, data_schema=CODE_SCHEMA)
        return True

    async def _code(self, driver: Any, code: str, errors: dict[str, str]) -> bool:
        try:
            done = await driver.code(code)
        except SupplierError as err:
            LOGGER.warning("Login: code step refused - %s (%s)", err.key, err)
            errors["base"] = err.key
            return False
        except Exception:
            LOGGER.exception("Code failed")
            errors["base"] = "unknown"
            return False
        if not done:
            errors["base"] = "invalid_code"
        return done

    async def _keep(
        self, provider: str, driver: Any, data: dict[str, Any], errors: dict[str, str]
    ) -> bool:
        try:
            state = await driver.finish()
        except SupplierError as err:
            LOGGER.warning("Login: session after the login refused - %s (%s)", err.key, err)
            errors["base"] = err.key
            return False
        self._chosen.append(
            Chosen(provider, unique_id(provider, data[CONF_USERNAME]), data, state)
        )
        return True

    # -- 1. Orlen - Gaz -----------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user", menu_options=["orlen", "orlen_konto", "pomin_orlen"]
        )

    async def async_step_pomin_orlen(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self.async_step_energa24()

    async def async_step_orlen(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._orlen_login(True, user_input)

    async def async_step_orlen_konto(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._orlen_login(False, user_input)

    async def _orlen_login(
        self, orlen_id: bool, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        self._orlen_id = orlen_id
        errors: dict[str, str] = {}
        if user_input is not None:
            self._username = user_input[CONF_USERNAME].strip()
            if self._taken(PROVIDER_ORLEN, self._username):
                errors["base"] = "already_configured"
            else:
                self._device_id = uuid.uuid4().hex
                self._orlen = OrlenDriver(
                    self.hass, self._username, self._device_id, orlen_id=orlen_id
                )
                result = await self._password(
                    self._orlen, user_input[CONF_PASSWORD], errors, "kod"
                )
                if result is True:
                    return await self._orlen_done(errors) or self._orlen_form(errors)
                if result is not False:
                    return result
        return self._orlen_form(errors)

    def _orlen_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="orlen" if self._orlen_id else "orlen_konto",
            data_schema=self.add_suggested_values_to_schema(
                LOGIN_SCHEMA, {CONF_USERNAME: self._username}
            ),
            errors=errors,
        )

    async def async_step_kod(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if (
            user_input is not None
            and self._orlen is not None
            and await self._code(self._orlen, user_input[CONF_CODE], errors)
        ):
            result = await self._orlen_done(errors)
            if result is not None:
                return result
        # No code form waits any more: back to the password, with why.
        if errors and (self._orlen is None or not self._orlen.waiting_code):
            if self.source == "reauth":
                return self._reauth_form(errors)
            return self._orlen_form(errors)
        return self.async_show_form(step_id="kod", data_schema=CODE_SCHEMA, errors=errors)

    async def _orlen_done(self, errors: dict[str, str]) -> ConfigFlowResult | None:
        assert self._orlen is not None
        data = {
            CONF_PROVIDER: PROVIDER_ORLEN,
            CONF_USERNAME: self._username,
            CONF_PASSWORD: self._orlen.password,
            CONF_DEVICE_ID: self._device_id,
            CONF_ORLEN_ID: self._orlen_id,
        }
        if self.source == "reauth":
            try:
                state = await self._orlen.finish()
            except SupplierError as err:
                LOGGER.warning("Login: session after the login refused - %s (%s)", err.key, err)
                errors["base"] = err.key
                return None
            self._pending(unique_id(PROVIDER_ORLEN, self._username), state)
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=data)
        if not await self._keep(PROVIDER_ORLEN, self._orlen, data, errors):
            return None
        return await self.async_step_energa24()

    # -- 2. Energa24 ------------------------------------------------------------------

    async def async_step_energa24(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        # Without a login through ORLEN ID there is no single sign-on to check.
        if self._orlen is None or not self._orlen_id or not self._chosen:
            self._why = ""
            return self._energa_menu("")
        if self._taken(PROVIDER_ENERGA24, self._username):
            return await self.async_step_mojlicznik()
        # The same cookie jar as the gas login: the single sign-on of ORLEN ID.
        self._energa = Energa24Driver(
            self.hass, self._username, orlen_id=True, session=self._orlen.session
        )
        try:
            link = await self._energa.check_link()
        except SupplierError:
            LOGGER.debug("Energa24 did not answer the check of ORLEN ID")
            link = None
        if link == LINKED:
            return await self.async_step_energa24_polaczone()
        self._why = (
            WHY_NOT_LINKED if link == NOT_LINKED else WHY_NO_ANSWER if link is None
            else WHY_ASKED_AGAIN
        )
        return self._energa_menu(self._why_text())

    def _energa_menu(self, why: str) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="energa24",
            menu_options=["energa24_konto", "energa24_oid", "pomin_energa24"],
            description_placeholders={"przyczyna": why},
        )

    async def _energa_failed(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Back to the menu of this step with why: a form has no way out, and closing the
        window would lose the gas logged in before."""

        return self._energa_menu(f"{await self._error_text(errors['base'])}\n\n")

    async def async_step_energa24_polaczone(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Linked with ORLEN ID: the tokens are there, nothing to log in."""

        return self.async_show_menu(
            step_id="energa24_polaczone",
            menu_options=["energa24_dodaj", "pomin_energa24"],
            description_placeholders={"username": self._username},
        )

    def _why_text(self) -> str:
        language = "pl" if str(self.hass.config.language).startswith("pl") else "en"
        texts = {
            WHY_NOT_LINKED: {
                "pl": "Twoje konto Energa24 nie jest połączone z ORLEN ID, dlatego potrzebne "
                "jest osobne logowanie do Energa24.\n\n",
                "en": "Your Energa24 account is not linked with ORLEN ID, so a separate "
                "login to Energa24 is needed.\n\n",
            },
            WHY_ASKED_AGAIN: {
                "pl": "ORLEN ID poprosił o ponowne logowanie do Energa24, dlatego potrzebne "
                "jest osobne logowanie.\n\n",
                "en": "ORLEN ID asked to log in to Energa24 again, so a separate login is "
                "needed.\n\n",
            },
            WHY_NO_ANSWER: {
                "pl": "Energa24 nie odpowiedziała przy sprawdzaniu połączenia z ORLEN ID, "
                "dlatego potrzebne jest osobne logowanie.\n\n",
                "en": "Energa24 did not answer the check of the ORLEN ID link, so a separate "
                "login is needed.\n\n",
            },
        }
        return texts[self._why][language] if self._why in texts else ""

    async def async_step_energa24_dodaj(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._energa is not None
        errors: dict[str, str] = {}
        data = {
            CONF_PROVIDER: PROVIDER_ENERGA24,
            CONF_USERNAME: self._username,
            CONF_PASSWORD: "",
            CONF_ORLEN_ID: True,
        }
        if await self._keep(PROVIDER_ENERGA24, self._energa, data, errors):
            return await self.async_step_mojlicznik()
        return await self._energa_failed(errors)

    async def async_step_pomin_energa24(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self.async_step_mojlicznik()

    async def _energa_login(
        self, step_id: str, orlen_id: bool, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            self._energa_usernames[orlen_id] = username
            if self._taken(PROVIDER_ENERGA24, username):
                errors["base"] = "already_configured"
            else:
                self._energa = Energa24Driver(self.hass, username, orlen_id=orlen_id)
                result = await self._password(
                    self._energa, user_input[CONF_PASSWORD], errors, "energa24_kod"
                )
                if result is True:
                    done = await self._energa_done(errors)
                    if done is not None:
                        return done
                elif result is not False:
                    return result
            return await self._energa_failed(errors)
        username = self._energa_usernames.get(orlen_id, self._username if orlen_id else "")
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                LOGIN_SCHEMA, {CONF_USERNAME: username}
            ),
            description_placeholders={"przyczyna": self._why_text()},
        )

    async def async_step_energa24_konto(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._energa_login("energa24_konto", False, user_input)

    async def async_step_energa24_oid(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._energa_login("energa24_oid", True, user_input)

    async def async_step_energa24_kod(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if (
            user_input is not None
            and self._energa is not None
            and await self._code(self._energa, user_input[CONF_CODE], errors)
        ):
            done = await self._energa_done(errors)
            if done is not None:
                return done
        # No code form waits any more: a new login is needed, or the step is skipped.
        if errors and self._energa is not None and not self._energa.waiting_code:
            return await self._energa_failed(errors)
        return self.async_show_form(
            step_id="energa24_kod", data_schema=CODE_SCHEMA, errors=errors
        )

    async def _energa_done(self, errors: dict[str, str]) -> ConfigFlowResult | None:
        assert self._energa is not None
        data = {
            CONF_PROVIDER: PROVIDER_ENERGA24,
            CONF_USERNAME: self._energa.username,
            CONF_PASSWORD: "" if self._energa.orlen_id else self._energa.password,
            CONF_ORLEN_ID: self._energa.orlen_id,
        }
        if not await self._keep(PROVIDER_ENERGA24, self._energa, data, errors):
            return None
        return await self.async_step_mojlicznik()

    # -- 3. Mój Licznik ----------------------------------------------------------------

    async def async_step_mojlicznik(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self._meter_menu("")

    def _meter_menu(self, why: str) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="mojlicznik",
            menu_options=["mojlicznik_login", "mojlicznik_bez_konta", "pomin_mojlicznik"],
            description_placeholders={"przyczyna": why},
        )

    async def _error_text(self, key: str) -> str:
        """The text of an error, for a menu (a menu shows no ``errors``)."""

        texts = await async_get_translations(
            self.hass, self.hass.config.language, "config", [DOMAIN]
        )
        return texts.get(f"component.{DOMAIN}.config.error.{key}", key)

    async def async_step_mojlicznik_bez_konta(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """No Mój Licznik account yet: how to create one, then log in or skip."""

        return self.async_show_menu(
            step_id="mojlicznik_bez_konta",
            menu_options=["mojlicznik_login", "pomin_mojlicznik"],
        )

    async def async_step_pomin_mojlicznik(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._create()

    async def async_step_mojlicznik_login(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The login. A failure goes back to the menu of this step with why: a form has no
        way out, and closing the window would lose the suppliers logged in before."""

        errors: dict[str, str] = {}
        if user_input is not None:
            self._meter_username = username = user_input[CONF_USERNAME].strip()
            if self._taken(PROVIDER_MOJLICZNIK, username):
                errors["base"] = "already_configured"
            else:
                device = secrets.token_hex(32)
                driver = MeterDriver(self.hass, username, device)
                result = await self._password(
                    driver, user_input[CONF_PASSWORD], errors, "mojlicznik_login"
                )
                data = {
                    CONF_PROVIDER: PROVIDER_MOJLICZNIK,
                    CONF_USERNAME: username,
                    CONF_PASSWORD: driver.password,
                    CONF_DEVICE_ID: device,
                }
                if result is True and await self._keep(
                    PROVIDER_MOJLICZNIK, driver, data, errors
                ):
                    return await self._create()
            return self._meter_menu(await self._error_text(errors["base"]))
        return self.async_show_form(
            step_id="mojlicznik_login",
            data_schema=self.add_suggested_values_to_schema(
                LOGIN_SCHEMA, {CONF_USERNAME: self._meter_username}
            ),
        )

    # -- the entries --------------------------------------------------------------------

    def _pending(self, uid: str, state: dict[str, Any]) -> None:
        from . import PENDING

        self.hass.data.setdefault(DOMAIN, {}).setdefault(PENDING, {})[uid] = state

    async def _create(self) -> ConfigFlowResult:
        if not self._chosen:
            return self.async_abort(reason="nothing_chosen")
        first, *others = self._chosen
        for chosen in self._chosen:
            # The session of the login made here goes to the entry.
            self._pending(chosen.unique_id, chosen.state)
        for chosen in others:
            self.hass.async_create_task(
                self.hass.config_entries.flow.async_init(
                    DOMAIN,
                    context={"source": SOURCE_IMPORT},
                    data={"unique_id": chosen.unique_id, "data": chosen.data},
                )
            )
        await self.async_set_unique_id(first.unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=TITLES[first.provider], data=first.data)

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """The second and third supplier of the wizard (never from YAML)."""

        await self.async_set_unique_id(import_data["unique_id"])
        self._abort_if_unique_id_configured()
        data = import_data["data"]
        return self.async_create_entry(title=TITLES[data[CONF_PROVIDER]], data=data)

    # -- reauthentication (Orlen) ---------------------------------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._username = entry_data[CONF_USERNAME]
        self._device_id = entry_data[CONF_DEVICE_ID]
        self._orlen_id = bool(entry_data.get(CONF_ORLEN_ID, True))
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(unique_id(PROVIDER_ORLEN, self._username))
            self._abort_if_unique_id_mismatch()
            self._orlen = OrlenDriver(
                self.hass, self._username, self._device_id, orlen_id=self._orlen_id
            )
            result = await self._password(self._orlen, user_input[CONF_PASSWORD], errors, "kod")
            if result is True:
                done = await self._orlen_done(errors)
                if done is not None:
                    return done
            elif result is not False:
                return result
        return self._reauth_form(errors)

    def _reauth_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=PASSWORD_SCHEMA,
            errors=errors,
            description_placeholders={"username": self._username},
        )
