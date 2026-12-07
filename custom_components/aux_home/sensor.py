"""Room temperature and running time for each AUX air conditioner."""

from __future__ import annotations

from datetime import date, datetime

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import AuxEnergyCoordinator, AuxHomeConfigEntry, AuxHomeCoordinator
from .entity import AuxEntity, entity_id_next_to_climate

# If two status checks are further apart than this (Home Assistant was off,
# or AUX was unreachable), don't count the gap as running time.
MAX_GAP_SECONDS = 10 * 60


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
        entities: list[SensorEntity] = []
        for device_id in new:
            for entity in (
                AuxRoomTemperatureSensor(coordinator, device_id),
                AuxRunningTimeSensor(coordinator, device_id),
            ):
                entity.entity_id = entity_id_next_to_climate(
                    hass, "sensor", device_id, entity.entity_description_key
                )
                entities.append(entity)
        async_add_entities(entities)

    add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(add_new_devices))

    energy = coordinator.energy
    if energy is None:
        return
    known_energy: set[str] = set()

    @callback
    def add_energy_sensors() -> None:
        new = [device_id for device_id in (energy.data or {}) if device_id not in known_energy]
        if not new:
            return
        known_energy.update(new)
        entities: list[SensorEntity] = []
        for device_id in new:
            for kind in ("today", "this_month"):
                entity = AuxEnergySensor(energy, device_id, kind)
                entity.entity_id = entity_id_next_to_climate(hass, "sensor", device_id, f"energy_{kind}")
                entities.append(entity)
        async_add_entities(entities)

    add_energy_sensors()
    entry.async_on_unload(energy.async_add_listener(add_energy_sensors))


class AuxRoomTemperatureSensor(AuxEntity, SensorEntity):
    """The room temperature the indoor unit measures."""

    entity_description_key = "room_temperature"
    _attr_translation_key = "room_temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: AuxHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_room_temperature"

    @property
    def native_value(self) -> float | None:
        device = self._device
        return device.state.current_temperature if device else None


class AuxRunningTimeSensor(AuxEntity, RestoreSensor):
    """Hours the AC has been switched on today. Resets at midnight."""

    entity_description_key = "running_time_today"
    _attr_translation_key = "running_time_today"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: AuxHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_running_time_today"
        self._hours = 0.0
        self._day: date = dt_util.now().date()
        self._last_seen: datetime | None = None
        self._last_on: bool | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_data = await self.async_get_last_sensor_data()
        last_state = await self.async_get_last_state()
        if (
            last_data is not None
            and last_state is not None
            and dt_util.as_local(last_state.last_updated).date() == self._day
        ):
            try:
                self._hours = float(last_data.native_value or 0)
            except (TypeError, ValueError):
                self._hours = 0.0
        self._accumulate()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._accumulate()
        super()._handle_coordinator_update()

    def _accumulate(self) -> None:
        now = dt_util.now()
        if now.date() != self._day:
            self._day = now.date()
            self._hours = 0.0
        if self._last_on and self._last_seen is not None:
            gap = (now - self._last_seen).total_seconds()
            if 0 < gap <= MAX_GAP_SECONDS:
                # Only count the part of the gap that falls on today.
                start = max(self._last_seen, dt_util.start_of_local_day(now))
                self._hours += max((now - start).total_seconds(), 0) / 3600
        device = self._device
        power = device.state.power if device else None
        self._last_seen = now
        self._last_on = power

    @property
    def native_value(self) -> float:
        return round(self._hours, 3)


class AuxEnergySensor(CoordinatorEntity[AuxEnergyCoordinator], SensorEntity):
    """Electricity used, as AUX's own app reports it.

    "This month" is the one to add to the Energy dashboard: it only resets
    once a month, so less is lost if AUX's numbers arrive late.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: AuxEnergyCoordinator, device_id: str, kind: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        self._kind = kind
        self._attr_translation_key = f"energy_{kind}"
        self._attr_unique_id = f"{device_id}_energy_{kind}"
        # Attach to the AC's existing device
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, device_id)})

    @property
    def available(self) -> bool:
        return super().available and self._device_id in (self.coordinator.data or {})

    @property
    def native_value(self) -> float | None:
        usage = (self.coordinator.data or {}).get(self._device_id)
        if usage is None:
            return None
        today = dt_util.now().date().isoformat()
        if self._kind == "today":
            return usage.get(today, 0.0)
        return round(sum(kwh for day, kwh in usage.items() if day.startswith(today[:7])), 3)
