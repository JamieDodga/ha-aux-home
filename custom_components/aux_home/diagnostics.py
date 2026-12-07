"""Download diagnostics: the raw status from AUX, with your login removed."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN
from .coordinator import AuxHomeConfigEntry

TO_REDACT = {CONF_EMAIL, CONF_PASSWORD, CONF_TOKEN, "mac", "deviceId", "uid", "ssid", "ip"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AuxHomeConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "devices": [
            {
                "decoded": vars(device.state),
                "raw": async_redact_data(device.raw, TO_REDACT),
            }
            for device in (coordinator.data or {}).values()
        ],
        "energy": {
            "days_per_unit": [len(days) for days in (coordinator.energy.data or {}).values()]
            if coordinator.energy
            else None,
            "usage": list((coordinator.energy.data or {}).values()) if coordinator.energy else None,
            "problems": list(coordinator.energy.problems.values()) if coordinator.energy else None,
        },
    }
