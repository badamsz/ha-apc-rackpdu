"""Outlet switches."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
import voluptuous as vol

from .const import ATTR_OUTLET_NAME, SERVICE_RENAME_OUTLET
from .coordinator import ApcConfigEntry, ApcPduCoordinator
from .entity import ApcOutletEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ApcConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(ApcOutletSwitch(coordinator, num) for num in sorted(coordinator.data.outlets))

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_RENAME_OUTLET,
        {vol.Required(ATTR_OUTLET_NAME): vol.All(cv.string, vol.Length(min=1, max=23))},
        "async_rename_outlet",
    )


class ApcOutletSwitch(ApcOutletEntity, SwitchEntity):
    """One switched outlet."""

    _attr_device_class = SwitchDeviceClass.OUTLET

    def __init__(self, coordinator: ApcPduCoordinator, outlet: int) -> None:
        super().__init__(coordinator, outlet, "switch")

    @property
    def name(self) -> str:
        return self.outlet_label

    @property
    def suggested_object_id(self) -> str:
        # Keep entity IDs as switch.<pdu>_outlet_N whatever the outlet is named.
        return f"outlet {self.outlet}"

    @property
    def is_on(self) -> bool | None:
        o = self.coordinator.data.outlets.get(self.outlet)
        return o.is_on if o else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        o = self.coordinator.data.outlets.get(self.outlet)
        return {"outlet": self.outlet, "command_pending": bool(o and o.pending)}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_outlet_command("on", [self.outlet])

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_outlet_command("off", [self.outlet])

    async def async_rename_outlet(self, outlet_name: str) -> None:
        await self.coordinator.async_rename_outlet(self.outlet, outlet_name)
