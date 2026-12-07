"""Sensors, swing, presets, display and the protocol fixes."""

from datetime import timedelta
import time

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from homeassistant.components.climate import (
    ATTR_PRESET_MODE,
    ATTR_SWING_HORIZONTAL_MODE,
    ATTR_SWING_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_SWING_HORIZONTAL_MODE,
    SERVICE_SET_SWING_MODE,
)
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN, SERVICE_SELECT_OPTION
from homeassistant.const import ATTR_ENTITY_ID, ATTR_OPTION
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.aux_home.api import AuxHomeClient
from custom_components.aux_home.const import DOMAIN

from .conftest import HOST, device, mock_login

CLIMATE = "climate.kitchen"


def _intents(aioclient_mock):
    return [c[2]["intent"] for c in aioclient_mock.mock_calls if str(c[1]).endswith("/app/device/v2/control")]


async def _setup(hass, aioclient_mock, dev=None, pre_climate_id=None):
    aioclient_mock.get(f"{HOST}/app/user_device", json={"code": 200, "data": [dev or device()]})
    aioclient_mock.post(f"{HOST}/app/device/v2/control", json={"code": 200, "data": None})
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="uid-1",
        data={"email": "jamie@example.co.uk", "password": "secret", "country": "GBR", "token": "tok-1"},
    )
    entry.add_to_hass(hass)
    if pre_climate_id:
        er.async_get(hass).async_get_or_create(
            "climate", DOMAIN, "dev-1", suggested_object_id=pre_climate_id, config_entry=entry
        )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_new_entities_exist(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(room=19))
    assert hass.states.get("sensor.kitchen_room_temperature").state == "19.0"
    assert hass.states.get("sensor.kitchen_running_time_today").state == "0.0"
    assert hass.states.get("select.kitchen_display") is not None


async def test_new_entities_named_after_existing_climate(hass, aioclient_mock):
    """With an AC already set up as climate.kitchen_kitchen_ac, the new ones follow its name."""
    await _setup(hass, aioclient_mock, pre_climate_id="kitchen_kitchen_ac")
    assert hass.states.get("climate.kitchen_kitchen_ac") is not None
    assert hass.states.get("sensor.kitchen_kitchen_ac_room_temperature").state == "20.0"
    assert hass.states.get("sensor.kitchen_kitchen_ac_running_time_today") is not None
    assert hass.states.get("select.kitchen_kitchen_ac_display") is not None


async def test_swing(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_SWING_MODE, {ATTR_ENTITY_ID: CLIMATE, ATTR_SWING_MODE: "position_3"}, blocking=True
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_SWING_HORIZONTAL_MODE,
        {ATTR_ENTITY_ID: CLIMATE, ATTR_SWING_HORIZONTAL_MODE: "position_4"}, blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_SWING_MODE, {ATTR_ENTITY_ID: CLIMATE, ATTR_SWING_MODE: "on"}, blocking=True
    )
    assert _intents(aioclient_mock) == [{"up_down_swing": 3}, {"left_right_swing": 6}, {"up_down_swing": 0}]
    state = hass.states.get(CLIMATE)
    assert state.attributes[ATTR_SWING_MODE] == "on"
    assert state.attributes[ATTR_SWING_HORIZONTAL_MODE] == "position_4"


async def test_eco_only_when_cooling(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(mode=4))  # heating
    with pytest.raises(HomeAssistantError, match="cool mode"):
        await hass.services.async_call(
            CLIMATE_DOMAIN, SERVICE_SET_PRESET_MODE, {ATTR_ENTITY_ID: CLIMATE, ATTR_PRESET_MODE: "eco"}, blocking=True
        )
    assert _intents(aioclient_mock) == []


async def test_presets_switch_each_other_off(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(mode=1))  # cooling
    for preset in ("eco", "sleep", "none"):
        await hass.services.async_call(
            CLIMATE_DOMAIN, SERVICE_SET_PRESET_MODE, {ATTR_ENTITY_ID: CLIMATE, ATTR_PRESET_MODE: preset}, blocking=True
        )
    assert _intents(aioclient_mock) == [
        {"sleep_mode": 0}, {"eco": 1},   # eco (sleep state unknown, so cleared)
        {"eco": 0}, {"sleep_mode": 1},   # eco -> sleep
        {"sleep_mode": 0},               # sleep -> none
    ]
    assert hass.states.get(CLIMATE).attributes[ATTR_PRESET_MODE] == "none"


async def test_sleep_needs_unit_on(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(power=False))
    with pytest.raises(HomeAssistantError, match="Turn the air con on"):
        await hass.services.async_call(
            CLIMATE_DOMAIN, SERVICE_SET_PRESET_MODE, {ATTR_ENTITY_ID: CLIMATE, ATTR_PRESET_MODE: "sleep"}, blocking=True
        )


async def test_display(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        SELECT_DOMAIN, SERVICE_SELECT_OPTION, {ATTR_ENTITY_ID: "select.kitchen_display", ATTR_OPTION: "off"}, blocking=True
    )
    assert _intents(aioclient_mock) == [{"screen": 0}]
    assert hass.states.get("select.kitchen_display").state == "off"


async def test_named_status_fields_are_read(hass, aioclient_mock):
    dev = device()
    dev["data"] = {"on_off": 1, "air_con_func": 1, "up_down_swing": 7, "left_right_swing": 4,
                   "eco": 1, "sleep_mode": 0, "screen_on_off": 1, "auto_screen": 0}
    await _setup(hass, aioclient_mock, dev)
    state = hass.states.get(CLIMATE)
    assert state.attributes[ATTR_SWING_MODE] == "off"
    assert state.attributes[ATTR_SWING_HORIZONTAL_MODE] == "on"
    assert state.attributes[ATTR_PRESET_MODE] == "eco"
    assert hass.states.get("select.kitchen_display").state == "on"


async def test_running_time_counts_on_time_only(hass, aioclient_mock, freezer):
    freezer.move_to("2026-12-07 10:00:00+00:00")
    entry = await _setup(hass, aioclient_mock)  # unit is on
    coordinator = entry.runtime_data
    sensor = "sensor.kitchen_running_time_today"

    freezer.tick(timedelta(minutes=5))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert float(hass.states.get(sensor).state) == pytest.approx(5 / 60, abs=0.002)

    # A long gap (HA off, AUX down) isn't counted
    freezer.tick(timedelta(minutes=45))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert float(hass.states.get(sensor).state) == pytest.approx(5 / 60, abs=0.002)


async def test_running_time_resets_at_midnight(hass, aioclient_mock, freezer):
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-07 23:58:00+00:00")
    entry = await _setup(hass, aioclient_mock)
    coordinator = entry.runtime_data
    freezer.move_to("2026-12-08 00:03:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    # Only the 3 minutes after midnight count towards the new day
    assert float(hass.states.get("sensor.kitchen_running_time_today").state) == pytest.approx(0.05, abs=0.002)


async def test_60106_means_log_in_again(hass, aioclient_mock):
    """AUX's 'account signed in elsewhere' code triggers a fresh login."""
    seen = []

    async def devices(method, url, data):
        auth = aioclient_mock.mock_calls[-1][3]["Authorization"]
        seen.append(auth)
        if auth == "bearer old":
            return AiohttpClientMockResponse(method, url, json={"code": 60106, "fail": True, "message": "cache expired"})
        return AiohttpClientMockResponse(method, url, json={"code": 200, "data": [device()]})

    mock_login(aioclient_mock, token="renewed")
    aioclient_mock.get(f"{HOST}/app/user_device", side_effect=devices)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="uid-1",
        data={"email": "jamie@example.co.uk", "password": "secret", "country": "GBR", "token": "old"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert seen == ["bearer old", "bearer renewed"]


async def test_commands_to_one_unit_are_spaced_out(hass, aioclient_mock):
    aioclient_mock.post(f"{HOST}/app/device/v2/control", json={"code": 200, "data": None})
    client = AuxHomeClient(async_get_clientsession(hass), "a@b.c", "pw", "GBR", token="tok")
    client.min_control_interval = 0.3
    start = time.monotonic()
    await client.control("dev-1", {"on_off": 1})
    await client.control("dev-1", {"air_con_func": 1})
    await client.control("dev-2", {"on_off": 1})  # a different unit doesn't wait
    assert time.monotonic() - start == pytest.approx(0.3, abs=0.15)
