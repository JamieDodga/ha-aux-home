"""Polls the AUX Home cloud once a minute for every air conditioner."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuxAuthError, AuxDevice, AuxError, AuxHomeClient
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
