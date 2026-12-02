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
from .const import CONF_KEEP_SESSION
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


def console_session_state(coordinator: ApcPduCoordinator) -> str:
    client = coordinator.client
    if client.released:
        return "released"
    return "held" if client.holding_session else "not_held"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ApcConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        ApcSensor(coordinator, desc) for desc in SENSORS if desc.exists_fn(coordinator.data)
    ]
    if entry.options.get(CONF_KEEP_SESSION, False):
        entities.append(ApcConsoleSessionSensor(coordinator))
    async_add_entities(entities)


class ApcSensor(ApcPduEntity, SensorEntity):
    entity_description: ApcSensorDescription

    def __init__(self, coordinator: ApcPduCoordinator, description: ApcSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | str | None:
        return self.entity_description.value_fn(self.coordinator.data)


class ApcConsoleSessionSensor(ApcPduEntity, SensorEntity):
    """Whether Home Assistant is holding the PDU's single console session."""

    _attr_translation_key = "console_session"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["held", "released", "not_held"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: ApcPduCoordinator) -> None:
        super().__init__(coordinator, "console_session")

    @property
    def native_value(self) -> str:
        return console_session_state(self.coordinator)
