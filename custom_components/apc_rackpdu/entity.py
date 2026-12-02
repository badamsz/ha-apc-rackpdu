"""Base entity for the APC Rack PDU integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ApcPduCoordinator


class ApcPduEntity(CoordinatorEntity[ApcPduCoordinator]):
    """Common device info and naming."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ApcPduCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        base = entry.unique_id or entry.entry_id
        self._attr_unique_id = f"{base}_{key}"
        info = coordinator.client.info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)},
            name=entry.title,
            manufacturer="APC by Schneider Electric",
            model=info.model if info else "Switched Rack PDU",
            sw_version=(
                f"rpdu {info.app_version} / AOS {info.aos_version}" if info and info.app_version else None
            ),
            configuration_url=f"http://{coordinator.client.host}",
        )


class ApcOutletEntity(ApcPduEntity):
    """Entity tied to one outlet."""

    def __init__(self, coordinator: ApcPduCoordinator, outlet: int, key: str) -> None:
        super().__init__(coordinator, f"outlet_{outlet}_{key}")
        self.outlet = outlet

    @property
    def outlet_label(self) -> str:
        data = self.coordinator.data
        if data and (o := data.outlets.get(self.outlet)):
            return o.name
        return f"Outlet {self.outlet}"

    @property
    def available(self) -> bool:
        return super().available and self.outlet in self.coordinator.data.outlets
