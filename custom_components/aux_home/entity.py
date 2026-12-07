"""Shared bits for every AUX Home entity."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import AuxDevice, AuxError
from .const import DOMAIN
from .coordinator import AuxHomeCoordinator


class AuxEntity(CoordinatorEntity[AuxHomeCoordinator]):
    """An entity that belongs to one air conditioner."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AuxHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        device = coordinator.data[device_id]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=device.name,
            manufacturer="AUX",
            model=device.model_id or None,
        )

    @property
    def _device(self) -> AuxDevice | None:
        return self.coordinator.data.get(self._device_id)

    @property
    def available(self) -> bool:
        device = self._device
        return super().available and device is not None and device.online

    async def _send_intent(self, key: str, value: int | float) -> None:
        try:
            await self.coordinator.client.control(self._device_id, {key: value})
        except AuxError as err:
            raise HomeAssistantError(f"AUX cloud refused the command: {err}") from err


def entity_id_next_to_climate(
    hass: HomeAssistant, platform: str, device_id: str, key: str
) -> str | None:
    """Name a new entity after its air conditioner's climate entity.

    If the AC is climate.kitchen_kitchen_ac, its room temperature becomes
    sensor.kitchen_kitchen_ac_room_temperature, so it's easy to find and
    predictable for dashboards. Entities that already exist keep their IDs.
    """
    climate_entity_id = er.async_get(hass).async_get_entity_id("climate", DOMAIN, device_id)
    if climate_entity_id is None:
        return None
    return f"{platform}.{climate_entity_id.split('.', 1)[1]}_{key}"
