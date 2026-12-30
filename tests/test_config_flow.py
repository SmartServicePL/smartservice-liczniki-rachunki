"""The wizard: supplier, e-mail and password, SMS code; reauthentication."""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.smartservice_liczniki.const import (
    CONF_DEVICE_ID,
    CONF_ORLEN_ID,
    DOMAIN,
)

from .fake_energa import FakeEnerga24
from .fake_orlen import CODE, PASSWORD, USERNAME, FakeOrlen

LOGIN = {CONF_USERNAME: f" {USERNAME} ", CONF_PASSWORD: PASSWORD}


@pytest.fixture(autouse=True)
def energa_answers(energa24: FakeEnerga24) -> FakeEnerga24:
    """After the gas the wizard checks Energa24: the simulated one answers here."""

    return energa24


async def skip_the_rest(hass: HomeAssistant, result: dict) -> dict:
    """Energa24 and Mój Licznik skipped: the gas alone."""

    assert result["type"] is FlowResultType.MENU
    assert "pomin_energa24" in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pomin_energa24"}
    )
    assert result["step_id"] == "mojlicznik"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "pomin_mojlicznik"}
    )


async def start(hass: HomeAssistant, step: str = "orlen") -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["orlen", "orlen_konto", "pomin_orlen"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_password_and_code_create_the_entry(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    result = await start(hass)
    assert result["step_id"] == "orlen"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["step_id"] == "kod"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": "111111"})
    assert result["errors"] == {"base": "invalid_code"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    result = await skip_the_rest(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Orlen – Gaz"
    assert result["data"][CONF_USERNAME] == USERNAME
    assert len(result["data"][CONF_DEVICE_ID]) == 32
    await hass.async_block_till_done()
    # The setup went on with the session of the wizard: one login, one SMS.
    assert orlen.init_logins == 1
    assert orlen.sms_sent == 1
    assert hass.states.get("sensor.gazomierz_0001_meter_reading").state == "1300.0"


async def test_wrong_password_shows_the_error(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: "zle"}
    )
    assert result["step_id"] == "orlen"
    assert result["errors"] == {"base": "invalid_auth"}


async def test_lockout_and_changed_page(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    orlen.locked = True
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["errors"] == {"base": "locked"}
    orlen.locked = False
    orlen.login_page_changed = True
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["errors"] == {"base": "page_changed"}


async def test_captcha_is_named_in_the_wizard(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    for where in ("login", "after"):
        orlen.captcha = where
        result = await start(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
        assert result.get("errors") == {"base": "captcha"}, (where, result)
        hass.config_entries.flow.async_abort(result["flow_id"])
    # On the login page the password is never even sent.
    assert orlen.password_posts == 1


async def test_same_account_twice(
    hass: HomeAssistant, orlen: FakeOrlen, loaded: MockConfigEntry
) -> None:
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    # The other suppliers can still be added: the step names it and can be skipped.
    assert result["step_id"] == "orlen"
    assert result["errors"] == {"base": "already_configured"}


async def test_reauthentication(
    hass: HomeAssistant, orlen: FakeOrlen, loaded: MockConfigEntry
) -> None:
    orlen.trusted_devices.clear()
    result = await loaded.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: PASSWORD}
    )
    assert result["step_id"] == "kod"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded.data[CONF_DEVICE_ID] == "d" * 32  # the same device, now trusted again


# -- an outage between the steps of a login: never a dead end at the code -------------


@pytest.mark.parametrize("outage", ["code_outages", "token_outages"])
async def test_outage_after_the_code_goes_back_to_the_password(
    hass: HomeAssistant, orlen: FakeOrlen, outage: str
) -> None:
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["step_id"] == "kod"
    setattr(orlen, outage, 1)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    # The code form is used up: the password again, with why - not the code field
    # that could only answer "log in again".
    assert result["step_id"] == "orlen"
    assert result["errors"] == {"base": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    if result.get("step_id") == "kod":
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"kod": CODE}
        )
    result = await skip_the_rest(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_outage_after_the_code_in_reauthentication(
    hass: HomeAssistant, orlen: FakeOrlen, loaded: MockConfigEntry
) -> None:
    orlen.trusted_devices.clear()
    result = await loaded.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: PASSWORD}
    )
    assert result["step_id"] == "kod"
    orlen.code_outages = 1
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: PASSWORD}
    )
    assert result["step_id"] == "kod"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


async def test_an_account_not_linked_is_said_so(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    orlen.landing = "/?show=modal"
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    # The password again, with what to do - never "no connection".
    assert result["step_id"] == "orlen"
    assert result["errors"] == {"base": "orlen_not_linked"}


async def test_the_ebok_login_needs_no_code(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    result = await start(hass, "orlen_konto")
    assert result["step_id"] == "orlen_konto"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: "zle"}
    )
    assert result["step_id"] == "orlen_konto"
    assert result["errors"] == {"base": "ebok_invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    # No single sign-on of ORLEN ID: Energa24 asks how to log in, without a reason.
    assert result["step_id"] == "energa24"
    assert result["description_placeholders"] == {"przyczyna": ""}
    result = await skip_the_rest(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ORLEN_ID] is False
    await hass.async_block_till_done()
    assert (orlen.init_logins, orlen.sms_sent, len(orlen.ebok_logins)) == (0, 0, 2)
    assert hass.states.get("sensor.gazomierz_0001_meter_reading").state == "1300.0"


async def test_an_ended_session_of_the_ebok_login_asks_for_its_password(
    hass: HomeAssistant, orlen: FakeOrlen
) -> None:
    from homeassistant.components.repairs import repairs_flow_manager
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.setup import async_setup_component

    result = await start(hass, "orlen_konto")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    result = await skip_the_rest(hass, result)
    await hass.async_block_till_done()
    entry = result["result"]
    orlen.expire_tokens()
    await entry.runtime_data.async_refresh()
    issue = f"{entry.entry_id}_relogin_ebok"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is not None
    assert len(orlen.ebok_logins) == 1, "no login of ours"
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    flow = await manager.async_init(DOMAIN, data={"issue_id": issue})
    flow = await manager.async_configure(flow["flow_id"], {"password": PASSWORD})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is None
    assert entry.runtime_data.last_update_success
    assert (orlen.init_logins, orlen.sms_sent, len(orlen.ebok_logins)) == (0, 0, 2)


async def test_a_wrong_code_stays_at_the_code(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": "111111"})
    # Orlen shows its code form again: the next code can go there.
    assert result["step_id"] == "kod"
    assert result["errors"] == {"base": "invalid_code"}


@pytest.mark.parametrize("outage", ["code_outages", "token_outages"])
async def test_repair_outage_after_the_code_goes_back_to_the_password(
    hass: HomeAssistant, orlen: FakeOrlen, loaded: MockConfigEntry, outage: str
) -> None:
    from homeassistant.components.repairs import repairs_flow_manager
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.setup import async_setup_component

    issue = f"{loaded.entry_id}_relogin"
    ir.async_create_issue(
        hass, DOMAIN, issue, is_fixable=True, severity=ir.IssueSeverity.ERROR,
        translation_key="relogin",
        translation_placeholders={"username": USERNAME, "przyczyna": ""},
        data={"entry_id": loaded.entry_id},
    )
    orlen.trusted_devices.clear()
    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    assert manager is not None
    flow = await manager.async_init(DOMAIN, data={"issue_id": issue})
    flow = await manager.async_configure(flow["flow_id"], {"password": PASSWORD})
    assert flow["step_id"] == "kod"
    setattr(orlen, outage, 1)
    flow = await manager.async_configure(flow["flow_id"], {"kod": CODE})
    assert flow["step_id"] == "haslo"
    assert flow["errors"] == {"base": "cannot_connect"}
    flow = await manager.async_configure(flow["flow_id"], {"password": PASSWORD})
    if flow.get("step_id") == "kod":
        flow = await manager.async_configure(flow["flow_id"], {"kod": CODE})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is None
