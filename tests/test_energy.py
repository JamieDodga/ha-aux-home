"""Electricity usage from AUX's statistics endpoint."""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.aux_home.api import AuxEnergyUnavailable, energy_device_id, parse_energy
from custom_components.aux_home.const import DOMAIN

from .conftest import HOST, device

ENERGY_URL = f"{HOST}/app/bl/statistics/status"


def test_parse_energy_shapes():
    reply = {"code": "200", "list": [{"dtval": "2026-12-06", "dval": "2"}, {"dtval": "2026-12-07", "dval": 1.5}]}
    assert parse_energy(reply) == {"2026-12-06": 2.0, "2026-12-07": 1.5}
    assert parse_energy({"code": 200, "data": {"list": [{"dtval": "2026-12-01", "dval": "0.3"}]}}) == {"2026-12-01": 0.3}
    assert parse_energy({"code": "200", "list": []}) == {}
    assert parse_energy({"code": "200"}) == {}
    with pytest.raises(AuxEnergyUnavailable, match="macaddr-error"):
        parse_energy({"code": "401", "list": [{"error": "macaddr-error"}]})
    with pytest.raises(AuxEnergyUnavailable, match="code 404"):
        parse_energy({"code": 404, "message": "Not Found"})
    with pytest.raises(AuxEnergyUnavailable, match="unexpected reply"):
        parse_energy({"something": "else"})


def test_mac_format():
    assert energy_device_id("C8:F7:42:AB:CD:EF") == "c8f742abcdef"
    assert energy_device_id("") == ""


async def _setup(hass, aioclient_mock, energy_reply=None, energy_status=200, mac="C8:F7:42:AB:CD:EF"):
    dev = device()
    dev["mac"] = mac
    aioclient_mock.get(f"{HOST}/app/user_device", json={"code": 200, "data": [dev]})
    if energy_reply is not None:
        aioclient_mock.get(ENERGY_URL, json=energy_reply, status=energy_status)
    else:
        aioclient_mock.get(ENERGY_URL, text="<html>Not Found</html>", status=404)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="uid-1",
        data={"email": "jamie@example.co.uk", "password": "secret", "country": "GBR", "token": "tok-1"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_energy_sensors(hass, aioclient_mock, freezer):
    freezer.move_to("2026-12-07 12:00:00+00:00")
    reply = {"code": "200", "list": [
        {"dtval": "2026-12-05", "dval": "3"},
        {"dtval": "2026-12-06", "dval": "2"},
        {"dtval": "2026-12-07", "dval": "1.5"},
    ]}
    await _setup(hass, aioclient_mock, reply)
    assert float(hass.states.get("sensor.kitchen_energy_today").state) == 1.5
    month = hass.states.get("sensor.kitchen_energy_this_month")
    assert float(month.state) == 6.5
    assert month.attributes["unit_of_measurement"] == "kWh"
    assert month.attributes["state_class"] == "total_increasing"
    assert month.attributes["device_class"] == "energy"

    call = next(c for c in aioclient_mock.mock_calls if "statistics" in str(c[1]))
    query = call[1].query
    assert query["device_id"] == "c8f742abcdef"
    assert query["unit"] == "month"
    assert query["timestart"] == "2026-12-07"


async def test_no_energy_from_this_server(hass, aioclient_mock, caplog):
    """If AUX rejects it, there are no energy sensors, everything else works, and no re-login."""
    entry = await _setup(hass, aioclient_mock, {"code": "401", "list": [{"error": "macaddr-error"}]})
    assert hass.states.get("sensor.kitchen_energy_today") is None
    assert hass.states.get("climate.kitchen").state == "heat"
    assert not any("login" in str(c[1]) for c in aioclient_mock.mock_calls)
    assert "couldn't get electricity usage for Kitchen: AUX said: macaddr-error" in caplog.text
    assert entry.runtime_data.energy.problems == {"dev-1": "AUX said: macaddr-error (code 401)"}


async def test_energy_endpoint_missing(hass, aioclient_mock, caplog):
    """A 404 web page (endpoint doesn't exist here) gives one clear warning."""
    entry = await _setup(hass, aioclient_mock, None)
    assert hass.states.get("sensor.kitchen_energy_today") is None
    assert hass.states.get("climate.kitchen").state == "heat"
    assert "doesn't seem to offer usage" in caplog.text
    assert entry.runtime_data.energy.last_update_success
