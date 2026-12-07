"""Second (guest) accounts that the air conditioners are shared with."""

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.aux_home.api import describe_shape, find_device_dicts
from custom_components.aux_home.const import DOMAIN

from .conftest import HOST, device, mock_login

GUEST = {"email": "jamie.ha@example.com", "password": "guestpass", "country": "GBR"}


def test_finds_devices_in_nested_replies():
    reply = {
        "homes": [{"name": "Home", "devices": [device("a", "Kitchen")]}],
        "shared": [device("b", "Bedroom"), device("a", "Kitchen again")],
    }
    found = find_device_dicts(reply)
    assert sorted(d["deviceId"] for d in found) == ["a", "b"]
    assert [d["deviceId"] for d in find_device_dicts([device("x")])] == ["x"]
    assert find_device_dicts(None) == [] and find_device_dicts({"list": []}) == []


def test_shape_has_no_values():
    shape = describe_shape({"shared": [device("secret-id", "Secret name")], "total": 1})
    assert "secret" not in shape.lower()
    assert shape.startswith("{shared: [1 x {deviceId: str")


def _devices_by_token(aioclient_mock, lists):
    """Reply to the device list depending on which account's token is used."""

    async def reply(method, url, data):
        auth = aioclient_mock.mock_calls[-1][3]["Authorization"].removeprefix("bearer ")
        return AiohttpClientMockResponse(method, url, json={"code": 200, "data": lists[auth]})

    aioclient_mock.get(f"{HOST}/app/user_device", side_effect=reply)


async def _owner_entry(hass, aioclient_mock):
    aioclient_mock.post(f"{HOST}/app/device/v2/control", json={"code": 200, "data": None})
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="uid-owner", title="owner@example.com",
        data={"email": "owner@example.com", "password": "ownerpass", "country": "GBR", "token": "owner-tok"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_switch_to_guest_account_keeps_entities(hass, aioclient_mock):
    mock_login(aioclient_mock, token="guest-tok", uid="uid-guest")
    _devices_by_token(aioclient_mock, {"owner-tok": [device()], "guest-tok": {"shared": [device()]}})
    entry = await _owner_entry(hass, aioclient_mock)
    ent_reg = er.async_get(hass)
    entity_id = ent_reg.async_get_entity_id("climate", DOMAIN, "dev-1")
    # Pretend the user renamed it, like climate.kitchen_kitchen_ac
    ent_reg.async_update_entity(entity_id, new_entity_id="climate.kitchen_kitchen_ac")

    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], GUEST)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "uid-guest"
    assert entry.title == "jamie.ha@example.com"
    assert entry.data["email"] == "jamie.ha@example.com"
    assert entry.data["token"] == "guest-tok"
    # Same entity, same ID, still working, now through the guest account
    assert ent_reg.async_get_entity_id("climate", DOMAIN, "dev-1") == "climate.kitchen_kitchen_ac"
    assert hass.states.get("climate.kitchen_kitchen_ac").state == "heat"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_switch_refused_if_not_everything_is_shared(hass, aioclient_mock):
    mock_login(aioclient_mock, token="guest-tok", uid="uid-guest")
    _devices_by_token(aioclient_mock, {
        "owner-tok": [device("dev-1", "Kitchen AC"), device("dev-2", "Master bedroom AC")],
        "guest-tok": [device("dev-1", "Kitchen AC")],
    })
    entry = await _owner_entry(hass, aioclient_mock)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], GUEST)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_shared"}
    assert result["description_placeholders"]["missing"] == "Master bedroom AC"
    assert entry.unique_id == "uid-owner"


async def test_switch_refused_if_guest_sees_nothing(hass, aioclient_mock, caplog):
    mock_login(aioclient_mock, token="guest-tok", uid="uid-guest")
    _devices_by_token(aioclient_mock, {"owner-tok": [device()], "guest-tok": {"homeList": [], "total": 0}})
    entry = await _owner_entry(hass, aioclient_mock)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], GUEST)
    assert result["errors"] == {"base": "no_devices"}
    assert "Reply shape: {homeList: [], total: int}" in caplog.text


async def test_add_guest_account_from_scratch(hass, aioclient_mock):
    """A guest account whose devices come back wrapped still sets up."""
    mock_login(aioclient_mock, token="guest-tok", uid="uid-guest")
    _devices_by_token(aioclient_mock, {"guest-tok": {"shareList": [{"device": device()}]}})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], GUEST)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert hass.states.get("climate.kitchen").state == "heat"
