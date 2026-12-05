"""The wizard: supplier, e-mail and password, SMS code; reauthentication."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.smartservice_liczniki.const import CONF_DEVICE_ID, DOMAIN

from .fake_orlen import CODE, PASSWORD, USERNAME, FakeOrlen

LOGIN = {CONF_USERNAME: f" {USERNAME} ", CONF_PASSWORD: PASSWORD}


async def start(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["orlen"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "orlen"}
    )


async def test_password_and_code_create_the_entry(hass: HomeAssistant, orlen: FakeOrlen) -> None:
    result = await start(hass)
    assert result["step_id"] == "orlen"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["step_id"] == "kod"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": "111111"})
    assert result["errors"] == {"base": "invalid_code"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"kod": CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY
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
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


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
