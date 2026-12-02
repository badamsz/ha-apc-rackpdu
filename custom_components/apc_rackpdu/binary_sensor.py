"""Load alarm binary sensor."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ApcConfigEntry, ApcPduCoordinator
from .entity import ApcPduEntity
from .sensor import load_state


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ApcConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.data.thresholds is not None:
        async_add_entities([ApcLoadAlarm(coordinator)])


class ApcLoadAlarm(ApcPduEntity, BinarySensorEntity):
    """On when the load is at or above the PDU's near-overload threshold."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "load_alarm"

    def __init__(self, coordinator: ApcPduCoordinator) -> None:
        super().__init__(coordinator, "load_alarm")

    @property
    def is_on(self) -> bool | None:
        state = load_state(self.coordinator.data)
        return None if state is None else state in ("near_overload", "overload")
