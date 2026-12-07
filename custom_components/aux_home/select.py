"""Display light setting for each AUX air conditioner."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .api import DISPLAY_NAMES, DISPLAY_VALUES
from .coordinator import AuxHomeConfigEntry, AuxHomeCoordinator
from .entity import AuxEntity, entity_id_next_to_climate

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AuxHomeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new_devices() -> None:
        new = [device_id for device_id in coordinator.data if device_id not in known]
        if not new:
            return
        known.update(new)
        entities = []
        for device_id in new:
            entity = AuxDisplaySelect(coordinator, device_id)
            entity.entity_id = entity_id_next_to_climate(hass, "select", device_id, "display")
            entities.append(entity)
        async_add_entities(entities)

    add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(add_new_devices))


class AuxDisplaySelect(AuxEntity, SelectEntity, RestoreEntity):
    """The light on the front of the indoor unit: on, off or automatic."""

    _attr_translation_key = "display"
    _attr_options = list(DISPLAY_VALUES)

    def __init__(self, coordinator: AuxHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_display"
        self._assumed: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in DISPLAY_VALUES:
            self._assumed = last.state

    @property
    def assumed_state(self) -> bool:
        device = self._device
        return device is None or device.state.display is None

    @property
    def current_option(self) -> str | None:
        device = self._device
        if device is not None and device.state.display in DISPLAY_NAMES:
            return DISPLAY_NAMES[device.state.display]
        return self._assumed

    async def async_select_option(self, option: str) -> None:
        await self._send_intent("screen", DISPLAY_VALUES[option])
        self._assumed = option
        self.async_write_ha_state()
