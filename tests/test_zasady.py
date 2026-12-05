"""The rules of fair use (terms of ORLEN ID 4.2.3, no excessive load): fixed in the
code, tested, with no setting to make the integration faster."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.smartservice_liczniki import config_flow, const
from custom_components.smartservice_liczniki.const import DOMAIN
from custom_components.smartservice_liczniki.orlen.login import has_captcha

from .fake_orlen import FakeOrlen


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
    hass: HomeAssistant, loaded: MockConfigEntry, orlen: FakeOrlen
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
    # The repair: after the person's login in a browser, the reauthentication starts.
    from custom_components.smartservice_liczniki.repairs import async_create_fix_flow

    flow = await async_create_fix_flow(hass, issue.issue_id, issue.data)
    flow.hass = hass
    flow.issue_id = issue.issue_id
    flow.handler = DOMAIN
    result = await flow.async_step_init()
    assert result["step_id"] == "confirm"
    await flow.async_step_confirm({})
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]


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
