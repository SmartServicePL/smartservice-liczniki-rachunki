"""One login of the person, the same in the wizard and in the repair „Zaloguj ponownie”.

Every supplier has the steps: the password (``start``), the code when the supplier
asks (``code``), then the state of the new session for the entry (``finish``): the
entry takes this session, so there is no second login and no second SMS.
"""

from __future__ import annotations

from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant

from . import const
from .const import ZONE
from .energa.energa24 import Energa24Account, Energa24Login
from .energa.mojlicznik import MeterAccount
from .orlen.account import OrlenAccount
from .orlen.login import EbokLogin, OrlenLogin


def new_session(hass: HomeAssistant, base_url: str) -> aiohttp.ClientSession:
    from . import new_session as make

    return make(hass, base_url)


class OrlenDriver:
    """eBOK through ORLEN ID (password, then the SMS code), or with the login of eBOK
    itself (password only)."""

    def __init__(
        self, hass: HomeAssistant, username: str, device_id: str, orlen_id: bool = True,
    ) -> None:
        self.username = username
        self.device_id = device_id
        self.orlen_id = orlen_id
        self.session = new_session(hass, const.ORLEN_EBOK_URL)
        login = OrlenLogin if orlen_id else EbokLogin
        self.login = login(self.session, const.ORLEN_EBOK_URL, device_id)
        self.password = ""

    async def start(self, password: str) -> bool:
        self.password = password
        return await self.login.start(self.username, password)

    async def code(self, code: str) -> bool:
        return await self.login.submit_code(code)

    @property
    def waiting_code(self) -> bool:
        return self.login.waiting_code

    async def finish(self) -> dict[str, Any]:
        info = await self.login.fetch_token()
        account = OrlenAccount(
            self.session, const.ORLEN_EBOK_URL, self.device_id, self.username,
            self.password, ZONE, self.orlen_id,
        )
        account.set_token(info.token, info.expires)
        account.measurement.logins = 1
        account.measurement.code_requests = self.login.code_requests
        return account.export_state()


class Energa24Driver:
    """Energa24: its own account (password), or ORLEN ID through the portal (password,
    then the SMS code of ORLEN ID). ``linked``: the tokens of a check in the cookie jar
    of the gas login (no login at all)."""

    def __init__(
        self, hass: HomeAssistant, username: str, orlen_id: bool,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.username = username
        self.orlen_id = orlen_id
        self.session = session or new_session(hass, const.ENERGA24_URL)
        self.login = Energa24Login(self.session, const.ENERGA24_URL, orlen_id)
        self.password = ""

    async def check_link(self) -> str:
        return await self.login.check_link()

    async def start(self, password: str) -> bool:
        self.password = password
        return await self.login.start(self.username, password)

    async def code(self, code: str) -> bool:
        return await self.login.submit_code(code)

    @property
    def waiting_code(self) -> bool:
        return self.login.waiting_code

    async def finish(self) -> dict[str, Any]:
        account = Energa24Account(
            self.session, const.ENERGA24_URL, self.username, self.password, self.orlen_id
        )
        account.set_tokens(await self.login.tokens())
        account.measurement.logins = 1
        account.measurement.code_requests = self.login.code_requests
        return account.export_state()


class MeterDriver:
    """Mój Licznik: e-mail and password, no code."""

    def __init__(self, hass: HomeAssistant, username: str, device_token: str) -> None:
        self.username = username
        self.device_token = device_token
        self.session = new_session(hass, const.MOJLICZNIK_API_URL)
        self.password = ""
        self._account: MeterAccount | None = None

    async def start(self, password: str) -> bool:
        self.password = password
        self._account = MeterAccount(
            self.session, self.username, password, self.device_token, ZONE
        )
        await self._account.login()
        return True

    async def code(self, code: str) -> bool:  # pragma: no cover - Mój Licznik has no code
        return True

    waiting_code = False

    async def finish(self) -> dict[str, Any]:
        assert self._account is not None
        return self._account.export_state()
