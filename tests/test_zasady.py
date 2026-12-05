"""The rules of fair use (terms of ORLEN ID 4.2.3, no excessive load): fixed in the
code, tested, with no setting to make the integration faster."""

from __future__ import annotations

from datetime import time, timedelta
from pathlib import Path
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
    # The light call every 5 minutes: 12 small calls an hour from one home.
    assert timedelta(minutes=5) == const.KEEP_ALIVE_INTERVAL
    assert const.KEEP_ALIVE_FAILURES_BEFORE_BACKOFF == 3
    assert timedelta(minutes=10) == const.KEEP_ALIVE_BACKOFF_STEP
    assert timedelta(minutes=30) == const.KEEP_ALIVE_MAX_PAUSE
    assert timedelta(minutes=5) == const.LOCKOUT_RETRY
    # The full download once a day in the night window, 3 more tries an hour apart.
    assert time(1, 0) == const.FULL_REFRESH_WINDOW_START
    assert const.FULL_REFRESH_WINDOW_MINUTES == 240
    assert timedelta(hours=1) == const.FULL_REFRESH_RETRY
    assert const.FULL_REFRESH_RETRIES == 3
    assert not hasattr(const, "FULL_REFRESH_INTERVAL")


def test_nothing_logs_in_by_itself() -> None:
    """A new login always needs the person's SMS code: only the wizard and the repair
    log in, never the coordinator or the account."""

    root = Path(const.__file__).parent
    for name in ("coordinator.py", "orlen/account.py", "__init__.py", "services.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "OrlenLogin" not in text and "login_silently" not in text, name


def test_no_setting_can_change_the_pace() -> None:
    assert "async_get_options_flow" not in vars(config_flow.LicznikiConfigFlow), "no options"
    assert not [name for name in vars(config_flow) if "OptionsFlow" in name], "no options flow"


def test_the_captcha_widgets_and_not_a_script_alone() -> None:
    assert has_captcha('<div class="g-recaptcha" data-sitekey="x"></div>')
    assert has_captcha("<div class='h-captcha'></div>")
    assert has_captcha('<div class="cf-turnstile"></div>')
    assert not has_captcha('<script src="https://www.google.com/recaptcha/api.js"></script>')
    assert not has_captcha("<p>Zaloguj</p>")


async def test_ended_session_is_the_login_repair_and_nothing_else(
    hass: HomeAssistant, hass_client: Any, loaded: MockConfigEntry, orlen: FakeOrlen
) -> None:
    orlen.expire_tokens()
    coordinator = loaded.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{loaded.entry_id}_relogin")
    assert issue is not None and issue.is_fixable
    assert (orlen.init_logins, orlen.password_posts) == (1, 1), "no login of ours"
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    calls = orlen.api_calls
    for _ in range(3):
        await coordinator.async_refresh()
    assert orlen.api_calls == calls, "nothing calls Orlen until the person logs in"
    # Also after a restart: the open repair keeps the stop.
    assert await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    assert loaded.runtime_data.stopped == "relogin"
    assert hass.states.get("sensor.gazomierz_0001_meter_reading").state == "unavailable"
    assert orlen.api_calls == calls
    # The repair is the new login itself (password, SMS code), through Home Assistant's API;
    # a captcha of ORLEN ID is named there and never bypassed.
    orlen.trusted_devices.clear()
    client = await repairs_client(hass, hass_client)
    result = await fix(client, {"handler": DOMAIN, "issue_id": issue.issue_id})
    assert result["step_id"] == "haslo"
    assert result["description_placeholders"] == {"username": USERNAME, "przyczyna": ""}
    result = await fix(client, {"password": "zle"}, result["flow_id"])
    assert result["errors"] == {"base": "invalid_auth"}
    orlen.captcha = "after"
    result = await fix(client, {"password": PASSWORD}, result["flow_id"])
    assert result["errors"] == {"base": "captcha"}
    orlen.captcha = None
    result = await fix(client, {"password": PASSWORD}, result["flow_id"])
    assert result["step_id"] == "kod"
    ppg = orlen.ppg_calls
    result = await fix(client, {"kod": CODE}, result["flow_id"])
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue.issue_id) is None
    assert loaded.runtime_data.stopped is None
    assert loaded.runtime_data.last_update_success
    assert orlen.ppg_calls == ppg + 1, "the full download right after the new login"
    assert orlen.sms_sent == 1


async def repairs_client(hass: HomeAssistant, hass_client: Any) -> Any:
    assert await async_setup_component(hass, "repairs", {})
    return await hass_client()


async def fix(client: Any, body: dict[str, Any], flow_id: str = "") -> dict[str, Any]:
    path = "/api/repairs/issues/fix" + (f"/{flow_id}" if flow_id else "")
    answer = await client.post(path, json=body)
    assert answer.status == 200, await answer.text()
    return await answer.json()
