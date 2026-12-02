"""Per-outlet power-cycle buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ApcConfigEntry, ApcPduCoordinator
from .entity import ApcOutletEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ApcConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(ApcOutletReboot(coordinator, num) for num in sorted(coordinator.data.outlets))


class ApcOutletReboot(ApcOutletEntity, ButtonEntity):
    """Power-cycle one outlet using the PDU's own reboot duration."""

    _attr_device_class = ButtonDeviceClass.RESTART

    def __init__(self, coordinator: ApcPduCoordinator, outlet: int) -> None:
        super().__init__(coordinator, outlet, "reboot")

    @property
    def name(self) -> str:
        return f"{self.outlet_label} power cycle"

    @property
    def suggested_object_id(self) -> str:
        return f"outlet {self.outlet} power cycle"

    async def async_press(self) -> None:
        await self.coordinator.async_outlet_command("reboot", [self.outlet])
