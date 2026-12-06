"""The thermostat card for each AUX air conditioner."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_MEDIUM_HIGH,
    FAN_MEDIUM_LOW,
    FAN_MUTE,
    FAN_TURBO,
    MODE_AUTO,
    MODE_COOL,
    MODE_DRY,
    MODE_FAN,
    MODE_HEAT,
    AuxDevice,
    AuxError,
)
from .const import DOMAIN
from .coordinator import AuxHomeConfigEntry, AuxHomeCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

AUX_TO_HVAC = {
    MODE_AUTO: HVACMode.AUTO,
    MODE_COOL: HVACMode.COOL,
    MODE_DRY: HVACMode.DRY,
    MODE_HEAT: HVACMode.HEAT,
    MODE_FAN: HVACMode.FAN_ONLY,
}
HVAC_TO_AUX = {value: key for key, value in AUX_TO_HVAC.items()}

FAN_NAMES = {
    FAN_AUTO: "auto",
    FAN_MUTE: "silent",
    FAN_LOW: "low",
    FAN_MEDIUM_LOW: "medium_low",
    FAN_MEDIUM: "medium",
    FAN_MEDIUM_HIGH: "medium_high",
    FAN_HIGH: "high",
    FAN_TURBO: "turbo",
}
FAN_VALUES = {value: key for key, value in FAN_NAMES.items()}

# How long to trust a value we just sent before believing the cloud again.
# AUX's status can lag behind a command by a while.
OPTIMISTIC_SECONDS = 90
# Wait a little after a command before asking the cloud for fresh status.
REFRESH_DELAY = 5


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AuxHomeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one climate entity per air conditioner."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new_devices() -> None:
        new = [device_id for device_id in coordinator.data if device_id not in known]
        if new:
            known.update(new)
            async_add_entities(AuxClimate(coordinator, device_id) for device_id in new)

    add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(add_new_devices))


class AuxClimate(CoordinatorEntity[AuxHomeCoordinator], ClimateEntity):
    """An AUX air conditioner."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "aux_ac"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_precision = 0.5
    _attr_min_temp = 16
    _attr_max_temp = 32
    _attr_hvac_modes = [HVACMode.OFF, *AUX_TO_HVAC.values()]
    _attr_fan_modes = list(FAN_NAMES.values())
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: AuxHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        self._attr_unique_id = device_id
        device = coordinator.data[device_id]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=device.name,
            manufacturer="AUX",
            model=device.model_id or None,
        )
        # Values we've just sent: name -> (value, time it stops being trusted)
        self._pending: dict[str, tuple[Any, float]] = {}
        self._last_fan: int | None = None

    @property
    def _device(self) -> AuxDevice | None:
        return self.coordinator.data.get(self._device_id)

    def _value(self, key: str, actual: Any) -> Any:
        pending = self._pending.get(key)
        if pending and pending[1] > time.monotonic():
            return pending[0]
        return actual

    @property
    def available(self) -> bool:
        device = self._device
        return super().available and device is not None and device.online

    @property
    def hvac_mode(self) -> HVACMode | None:
        device = self._device
        if device is None:
            return None
        power = self._value("power", device.state.power)
        if power is None:
            return None
        if not power:
            return HVACMode.OFF
        mode = self._value("mode", device.state.mode)
        return AUX_TO_HVAC.get(mode, HVACMode.AUTO)

    @property
    def target_temperature(self) -> float | None:
        device = self._device
        return self._value("temperature", device.state.target_temperature if device else None)

    @property
    def current_temperature(self) -> float | None:
        device = self._device
        return device.state.current_temperature if device else None

    @property
    def fan_mode(self) -> str | None:
        device = self._device
        actual = device.state.fan_speed if device else None
        if actual is None:
            # silent / medium-low / medium-high can't be read back, so keep
            # showing the last one we set.
            actual = self._last_fan
        value = self._value("fan", actual)
        return FAN_NAMES.get(value) if value is not None else None

    @callback
    def _handle_coordinator_update(self) -> None:
        device = self._device
        if device is not None:
            actual = {
                "power": device.state.power,
                "mode": device.state.mode,
                "temperature": device.state.target_temperature,
                "fan": device.state.fan_speed,
            }
            # Once the cloud agrees with what we sent, stop overriding it.
            for key in list(self._pending):
                if actual.get(key) == self._pending[key][0]:
                    del self._pending[key]
        super()._handle_coordinator_update()

    async def _send(self, key: str, intent_key: str, value: float | int) -> None:
        try:
            await self.coordinator.client.control(self._device_id, {intent_key: value})
        except AuxError as err:
            raise HomeAssistantError(f"AUX cloud refused the command: {err}") from err
        self._pending[key] = (value, time.monotonic() + OPTIMISTIC_SECONDS)

    async def _after_command(self) -> None:
        self.async_write_ha_state()
        # Check the real status a few seconds later without making you wait.
        self.hass.async_create_background_task(
            self._delayed_refresh(), f"{DOMAIN} refresh {self._device_id}"
        )

    async def _delayed_refresh(self) -> None:
        await asyncio.sleep(REFRESH_DELAY)
        await self.coordinator.async_request_refresh()

    async def _ensure_on(self) -> None:
        if self.hvac_mode == HVACMode.OFF:
            await self._send("power", "on_off", 1)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._send("power", "on_off", 0)
        else:
            # The unit can ignore settings sent together while it's off, so
            # power on first, then change the mode as a separate command.
            await self._ensure_on()
            await self._send("mode", "air_con_func", HVAC_TO_AUX[hvac_mode])
        await self._after_command()

    async def async_turn_on(self) -> None:
        await self._send("power", "on_off", 1)
        await self._after_command()

    async def async_turn_off(self) -> None:
        await self._send("power", "on_off", 0)
        await self._after_command()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        if hvac_mode is not None and hvac_mode != self.hvac_mode:
            if hvac_mode == HVACMode.OFF:
                await self._send("power", "on_off", 0)
            else:
                await self._ensure_on()
                await self._send("mode", "air_con_func", HVAC_TO_AUX[hvac_mode])
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is not None:
            rounded = round(float(temperature) * 2) / 2
            rounded = min(max(rounded, self.min_temp), self.max_temp)
            await self._send("temperature", "temperature", rounded)
        await self._after_command()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if fan_mode not in FAN_VALUES:
            raise HomeAssistantError(f"Unknown fan speed {fan_mode}")
        value = FAN_VALUES[fan_mode]
        await self._send("fan", "wind_speed", value)
        self._last_fan = value
        await self._after_command()
