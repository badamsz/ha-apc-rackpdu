"""APC Switched Rack PDU (AP79xx) integration over the SSH/Telnet scripting CLI."""

from __future__ import annotations

from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant

from .client import ApcRackPdu
from .const import CONF_PROTOCOL, CONF_TIMEOUT, DEFAULT_TIMEOUT
from .coordinator import ApcConfigEntry, ApcPduCoordinator
from .validated import async_pop_validated

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: ApcConfigEntry) -> bool:
    """Set up a PDU from a config entry."""
    timeout = entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
    if validated := async_pop_validated(hass, entry.data):
        # The config flow just logged in and polled; reuse that instead of
        # logging in again straight away.
        client = validated.client
        client.timeout = timeout
    else:
        client = ApcRackPdu(
            host=entry.data[CONF_HOST],
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            protocol=entry.data[CONF_PROTOCOL],
            port=entry.data.get(CONF_PORT),
            timeout=timeout,
        )
    coordinator = ApcPduCoordinator(hass, entry, client)
    if validated:
        coordinator.async_seed(validated.status)
    else:
        await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ApcConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ApcConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
