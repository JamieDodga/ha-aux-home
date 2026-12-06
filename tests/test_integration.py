"""End-to-end tests against a fake AUX Home cloud."""

import json

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_FAN_MODE,
    ATTR_HVAC_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_FAN_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE
from homeassistant.data_entry_flow import FlowResultType

from custom_components.aux_home.const import DOMAIN

from .conftest import HOST, device, mock_login

ENTITY = "climate.kitchen"
USER_INPUT = {"email": " Jamie@Example.co.uk ", "password": "secret", "country": "GBR"}


def _control_bodies(aioclient_mock):
    out = []
    for method, url, data, _headers in aioclient_mock.mock_calls:
        if str(url).endswith("/app/device/v2/control"):
            out.append(data if isinstance(data, dict) else json.loads(data))
    return out


async def test_flow_success(hass, aioclient_mock):
    mock_login(aioclient_mock)
    aioclient_mock.get(f"{HOST}/app/user_device", json={"code": 200, "data": [device()]})

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["data"]["email"] == "Jamie@Example.co.uk"
    assert result["data"]["token"] == "tok-1"
    assert result["result"].unique_id == "uid-1"

    # The login request carried the scrambled email and RSA password.
    login_call = next(c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/login/pwd"))
    body = login_call[2]
    assert set(body) == {"password", "account", "ts", "publicKeyBase64"}
    assert len(body["password"]) == 172
    assert login_call[3]["country"] == "GBR"


async def test_flow_wrong_password(hass, aioclient_mock):
    mock_login(aioclient_mock, code=60009)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_flow_locked(hass, aioclient_mock):
    mock_login(aioclient_mock, code=9021)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "locked"}


async def test_flow_no_devices(hass, aioclient_mock):
    mock_login(aioclient_mock)
    aioclient_mock.get(f"{HOST}/app/user_device", json={"code": 200, "data": []})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "no_devices"}


async def _setup(hass, aioclient_mock, dev=None, token="tok-1"):
    aioclient_mock.get(f"{HOST}/app/user_device", json={"code": 200, "data": [dev or device()]})
    aioclient_mock.post(f"{HOST}/app/device/v2/control", json={"code": 200, "data": None})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="uid-1",
        data={"email": "jamie@example.co.uk", "password": "secret", "country": "GBR", "token": token},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_state_is_decoded(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(mode=4, temp=22.5, wire_fan=5, room=19))
    state = hass.states.get(ENTITY)
    assert state is not None
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_TEMPERATURE] == 22.5
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 19
    assert state.attributes[ATTR_FAN_MODE] == "auto"


async def test_off_unit_shows_off(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(power=False))
    assert hass.states.get(ENTITY).state == HVACMode.OFF


async def test_turning_on_into_cool_sends_two_commands(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, device(power=False))
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE, {ATTR_ENTITY_ID: ENTITY, ATTR_HVAC_MODE: HVACMode.COOL}, blocking=True
    )
    bodies = _control_bodies(aioclient_mock)
    assert [b["intent"] for b in bodies] == [{"on_off": 1}, {"air_con_func": 1}]
    assert all(b["deviceId"] == "dev-1" and b["dst"] == 1 for b in bodies)
    # Shown straight away, before the cloud catches up.
    assert hass.states.get(ENTITY).state == HVACMode.COOL


async def test_set_temperature_and_fan(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE, {ATTR_ENTITY_ID: ENTITY, ATTR_TEMPERATURE: 21.5}, blocking=True
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_TEMPERATURE, {ATTR_ENTITY_ID: ENTITY, ATTR_TEMPERATURE: 23}, blocking=True
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_FAN_MODE, {ATTR_ENTITY_ID: ENTITY, ATTR_FAN_MODE: "medium_low"}, blocking=True
    )
    intents = [b["intent"] for b in _control_bodies(aioclient_mock)]
    assert intents == [{"temperature": 21.5}, {"temperature": 23}, {"wind_speed": 6}]
    assert isinstance(intents[1]["temperature"], int)
    state = hass.states.get(ENTITY)
    assert state.attributes[ATTR_TEMPERATURE] == 23
    assert state.attributes[ATTR_FAN_MODE] == "medium_low"


async def test_turn_off(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_SET_HVAC_MODE, {ATTR_ENTITY_ID: ENTITY, ATTR_HVAC_MODE: HVACMode.OFF}, blocking=True
    )
    assert [b["intent"] for b in _control_bodies(aioclient_mock)] == [{"on_off": 0}]
    assert hass.states.get(ENTITY).state == HVACMode.OFF


async def test_no_saved_token_logs_in_and_saves_it(hass, aioclient_mock):
    mock_login(aioclient_mock, token="fresh")
    entry = await _setup(hass, aioclient_mock, token=None)
    assert entry.data["token"] == "fresh"
    assert hass.states.get(ENTITY).state == HVACMode.HEAT


async def test_rejected_password_starts_reauth(hass, aioclient_mock):
    mock_login(aioclient_mock, code=60009)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="uid-1",
        data={"email": "jamie@example.co.uk", "password": "old", "country": "GBR", "token": None},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_reauth_flow(hass, aioclient_mock):
    mock_login(aioclient_mock, token="tok-new")
    entry = await _setup(hass, aioclient_mock)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "newpass"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "newpass"
    assert entry.data["token"] == "tok-new"


async def test_expired_token_logs_in_again(hass, aioclient_mock):
    """An old token gets one fresh login, then the poll succeeds."""
    from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

    seen_tokens = []

    async def devices(method, url, data):
        # The mocker doesn't pass headers to side effects, so read the last call.
        auth = aioclient_mock.mock_calls[-1][3]["Authorization"]
        seen_tokens.append(auth)
        if auth == "bearer old":
            return AiohttpClientMockResponse(method, url, json={"code": 401, "message": "token expired"})
        return AiohttpClientMockResponse(method, url, json={"code": 200, "data": [device()]})

    mock_login(aioclient_mock, token="renewed")
    aioclient_mock.get(f"{HOST}/app/user_device", side_effect=devices)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="uid-1",
        data={"email": "jamie@example.co.uk", "password": "secret", "country": "GBR", "token": "old"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert seen_tokens == ["bearer old", "bearer renewed"]
    assert entry.data["token"] == "renewed"
    assert hass.states.get(ENTITY).state == HVACMode.HEAT
