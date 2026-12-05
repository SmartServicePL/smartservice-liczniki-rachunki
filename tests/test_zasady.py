"""The rules of fair use (terms of ORLEN ID 4.2.3, no excessive load): fixed in the
code, tested, with no setting to make the integration faster."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.smartservice_liczniki import config_flow, const
from custom_components.smartservice_liczniki.const import DOMAIN
from custom_components.smartservice_liczniki.orlen.login import has_captcha

from .fake_orlen import CODE, PASSWORD, USERNAME, FakeOrlen


def test_the_pace_is_fixed() -> None:
    assert timedelta(minutes=45) == const.KEEP_ALIVE_INTERVAL
    assert timedelta(hours=6) == const.FULL_REFRESH_INTERVAL
    assert timedelta(minutes=5) == const.LOCKOUT_RETRY


def test_no_setting_can_change_the_pace() -> None:
    assert "async_get_options_flow" not in vars(config_flow.LicznikiConfigFlow), "no options"
    assert not [name for name in vars(config_flow) if "OptionsFlow" in name], "no options flow"


def test_the_captcha_widgets_and_not_a_script_alone() -> None:
    assert has_captcha('<div class="g-recaptcha" data-sitekey="x"></div>')
    assert has_captcha("<div class='h-captcha'></div>")
    assert has_captcha('<div class="cf-turnstile"></div>')
    assert not has_captcha('<script src="https://www.google.com/recaptcha/api.js"></script>')
    assert not has_captcha("<p>Zaloguj</p>")


async def test_a_captcha_stops_the_logins_until_the_repair(
    hass: HomeAssistant, hass_client: Any, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    orlen.end_sso()
    orlen.captcha = "after"
    coordinator = loaded.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{loaded.entry_id}_captcha")
    assert issue is not None and issue.is_fixable
    posts = orlen.password_posts
    init = orlen.init_logins
    for _ in range(3):
        await coordinator.async_refresh()
    assert (orlen.password_posts, orlen.init_logins) == (posts, init), "no login meanwhile"
    # Also after a restart: the open repair keeps the stop, no login on setup.
    assert await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    assert loaded.runtime_data.stopped == "captcha"
    assert hass.states.get("sensor.gazomierz_0001_meter_reading").state == "unavailable"
    assert (orlen.password_posts, orlen.init_logins) == (posts, init), "no login after a restart"
    # The repair is the new login itself (password, SMS code), through Home Assistant's API.
    orlen.captcha = None
    orlen.trusted_devices.clear()
    client = await repairs_client(hass, hass_client)
    result = await fix(client, {"handler": DOMAIN, "issue_id": issue.issue_id})
    assert result["step_id"] == "haslo"
    assert result["description_placeholders"] == {"username": USERNAME}
    result = await fix(client, {"password": "zle"}, result["flow_id"])
    assert result["errors"] == {"base": "invalid_auth"}
    result = await fix(client, {"password": PASSWORD}, result["flow_id"])
    assert result["step_id"] == "kod"
    result = await fix(client, {"kod": CODE}, result["flow_id"])
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue.issue_id) is None
    assert loaded.runtime_data.stopped is None
    assert loaded.runtime_data.last_update_success
    assert orlen.sms_sent == 1


async def repairs_client(hass: HomeAssistant, hass_client: Any) -> Any:
    assert await async_setup_component(hass, "repairs", {})
    return await hass_client()


async def fix(client: Any, body: dict[str, Any], flow_id: str = "") -> dict[str, Any]:
    path = "/api/repairs/issues/fix" + (f"/{flow_id}" if flow_id else "")
    answer = await client.post(path, json=body)
    assert answer.status == 200, await answer.text()
    return await answer.json()


async def test_a_refused_password_is_a_login_repair(
    hass: HomeAssistant, hass_client: Any, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    orlen.end_sso()
    orlen.trusted_devices.clear()
    coordinator = loaded.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert orlen.password_posts == 2  # one silent try, never a loop
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{loaded.entry_id}_relogin")
    assert issue is not None and issue.is_fixable
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    for _ in range(3):
        await coordinator.async_refresh()
    assert orlen.password_posts == 2, "no login until the person logs in again"
    client = await repairs_client(hass, hass_client)
    result = await fix(client, {"handler": DOMAIN, "issue_id": issue.issue_id})
    result = await fix(client, {"password": PASSWORD}, result["flow_id"])
    result = await fix(client, {"kod": CODE}, result["flow_id"])
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue.issue_id) is None
    assert loaded.runtime_data.last_update_success


async def test_a_lockout_is_said_and_goes_away(
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    orlen.end_sso()
    orlen.locked = True
    coordinator = loaded.runtime_data
    await coordinator.async_refresh()
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, f"{loaded.entry_id}_locked") is not None
    assert orlen.password_posts == 1, "no password sent while locked"
    orlen.locked = False
    coordinator.request_full_refresh()
    await coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, f"{loaded.entry_id}_locked") is None
