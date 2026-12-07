"""Polls the AUX Home cloud once a minute for every air conditioner."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import AuxAuthError, AuxDevice, AuxEnergyUnavailable, AuxError, AuxHomeClient
from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type AuxHomeConfigEntry = ConfigEntry[AuxHomeCoordinator]


class AuxHomeCoordinator(DataUpdateCoordinator[dict[str, AuxDevice]]):
    """Fetches all devices in one request and shares the result."""

    config_entry: AuxHomeConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: AuxHomeConfigEntry, client: AuxHomeClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.energy: AuxEnergyCoordinator | None = None

    async def _async_update_data(self) -> dict[str, AuxDevice]:
        try:
            devices = await self.client.get_devices()
        except AuxAuthError as err:
            # Stops polling and asks you to sign in again, so we never keep
            # hammering AUX with a bad password and get the account locked.
            raise ConfigEntryAuthFailed(
                f"AUX Home rejected the login ({err.reason})"
            ) from err
        except AuxError as err:
            raise UpdateFailed(str(err)) from err

        for device in devices:
            _LOGGER.debug(
                "%s: online=%s state=%s control=%s running=%s",
                device.name,
                device.online,
                device.state,
                device.raw.get("status", {}).get("control") if isinstance(device.raw.get("status"), dict) else None,
                device.raw.get("status", {}).get("running") if isinstance(device.raw.get("status"), dict) else None,
            )
        return {device.device_id: device for device in devices}


ENERGY_UPDATE_INTERVAL = timedelta(minutes=30)


class AuxEnergyCoordinator(DataUpdateCoordinator[dict[str, dict[str, float]]]):
    """Fetches each unit's daily electricity use for this month, every 30 minutes.

    Data is {device_id: {"2026-12-07": kWh, ...}}. Units AUX won't give
    usage for are left out, and the reason is kept in `problems` so it can
    be logged once and shown in diagnostics.
    """

    config_entry: AuxHomeConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: AuxHomeConfigEntry, main: AuxHomeCoordinator
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} energy",
            update_interval=ENERGY_UPDATE_INTERVAL,
        )
        self.main = main
        self.problems: dict[str, str] = {}
        self._logged: set[str] = set()

    async def _async_update_data(self) -> dict[str, dict[str, float]]:
        today = dt_util.now().date().isoformat()
        result: dict[str, dict[str, float]] = {}
        failures = 0
        for device_id, device in (self.main.data or {}).items():
            try:
                result[device_id] = await self.main.client.get_month_usage(device.mac, today)
                self.problems.pop(device_id, None)
            except AuxAuthError as err:
                raise ConfigEntryAuthFailed(f"AUX Home rejected the login ({err.reason})") from err
            except AuxEnergyUnavailable as err:
                self.problems[device_id] = str(err)
                if device_id not in self._logged:
                    self._logged.add(device_id)
                    _LOGGER.warning(
                        "AUX Home couldn't get electricity usage for %s: %s", device.name, err
                    )
            except AuxError as err:
                failures += 1
                self.problems[device_id] = str(err)
                if self.data and device_id in self.data:
                    # Keep the last numbers rather than dropping the sensor.
                    result[device_id] = self.data[device_id]
        if failures and not result:
            raise UpdateFailed("Couldn't reach AUX for electricity usage")
        return result
