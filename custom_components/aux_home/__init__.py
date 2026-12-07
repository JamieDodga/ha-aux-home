"""AUX Home: control AUX air conditioners that use the AUX Home app."""

from __future__ import annotations

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AuxHomeClient
from .const import CONF_COUNTRY, CONF_TOKEN
from .coordinator import AuxEnergyCoordinator, AuxHomeConfigEntry, AuxHomeCoordinator

PLATFORMS: list[Platform] = [Platform.CLIMATE, Platform.SENSOR, Platform.SELECT]


async def async_setup_entry(hass: HomeAssistant, entry: AuxHomeConfigEntry) -> bool:
    """Set up AUX Home from a config entry."""

    @callback
    def save_token(token: str) -> None:
        # Keep the token so a restart doesn't need a fresh password login.
        if entry.data.get(CONF_TOKEN) != token:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: token})

    client = AuxHomeClient(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_COUNTRY],
        token=entry.data.get(CONF_TOKEN),
        on_token_change=save_token,
    )
    coordinator = AuxHomeCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    # Electricity usage is a bonus: if AUX doesn't offer it, carry on without.
    coordinator.energy = AuxEnergyCoordinator(hass, entry, coordinator)
    await coordinator.energy.async_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AuxHomeConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
