"""Load, power and threshold sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import PduStatus
from .coordinator import ApcConfigEntry, ApcPduCoordinator
from .entity import ApcPduEntity

LOAD_STATES = ["normal", "low", "near_overload", "overload"]


def load_state(status: PduStatus) -> str | None:
    """Classify the load against the PDU's own thresholds."""
    amps, th = status.total_current, status.thresholds
    if amps is None or th is None:
        return None
    if th.overload is not None and amps >= th.overload:
        return "overload"
    if th.near_overload is not None and amps >= th.near_overload:
        return "near_overload"
    if th.low_load is not None and amps < th.low_load:
        return "low"
    return "normal"


@dataclass(frozen=True, kw_only=True)
class ApcSensorDescription(SensorEntityDescription):
    value_fn: Callable[[PduStatus], float | str | None]
    exists_fn: Callable[[PduStatus], bool] = lambda _s: True


SENSORS: tuple[ApcSensorDescription, ...] = (
    ApcSensorDescription(
        key="load",
        translation_key="load",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        value_fn=lambda s: s.total_current,
    ),
    ApcSensorDescription(
        key="power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda s: s.real_power,
        exists_fn=lambda s: s.real_power is not None,
    ),
    ApcSensorDescription(
        key="apparent_power",
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        value_fn=lambda s: s.apparent_power,
        exists_fn=lambda s: s.apparent_power is not None,
    ),
    ApcSensorDescription(
        key="load_state",
        translation_key="load_state",
        device_class=SensorDeviceClass.ENUM,
        options=LOAD_STATES,
        value_fn=load_state,
        exists_fn=lambda s: s.thresholds is not None,
    ),
    ApcSensorDescription(
        key="near_overload_threshold",
        translation_key="near_overload_threshold",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.thresholds.near_overload if s.thresholds else None,
        exists_fn=lambda s: s.thresholds is not None,
    ),
    ApcSensorDescription(
        key="overload_threshold",
        translation_key="overload_threshold",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.thresholds.overload if s.thresholds else None,
        exists_fn=lambda s: s.thresholds is not None,
    ),
    ApcSensorDescription(
        key="low_load_threshold",
        translation_key="low_load_threshold",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.thresholds.low_load if s.thresholds else None,
        exists_fn=lambda s: s.thresholds is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ApcConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(ApcSensor(coordinator, desc) for desc in SENSORS if desc.exists_fn(coordinator.data))


class ApcSensor(ApcPduEntity, SensorEntity):
    entity_description: ApcSensorDescription

    def __init__(self, coordinator: ApcPduCoordinator, description: ApcSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | str | None:
        return self.entity_description.value_fn(self.coordinator.data)
