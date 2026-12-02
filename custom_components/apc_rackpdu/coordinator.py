"""Data coordinator for the APC Rack PDU integration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    ApcRackPdu,
    PduAuthError,
    PduBusyError,
    PduError,
    PduStatus,
    PduThresholds,
)
from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_TOLERATED_FAILURES,
    REBOOT_REFRESH_DELAY,
    RELEASE_CONSOLE_SECONDS,
    THRESHOLD_EVERY_N_POLLS,
)

_LOGGER = logging.getLogger(__name__)

type ApcConfigEntry = ConfigEntry[ApcPduCoordinator]


class ApcPduCoordinator(DataUpdateCoordinator[PduStatus]):
    """Polls one PDU over a short CLI session per update."""

    config_entry: ApcConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ApcConfigEntry, client: ApcRackPdu) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {client.host}",
            update_interval=timedelta(seconds=interval),
        )
        self.client = client
        self._polls = 0
        self._failures = 0
        self._thresholds: PduThresholds | None = None
        self._cancel_delayed_refresh: Callable[[], None] | None = None

    @callback
    def async_seed(self, status: PduStatus) -> None:
        """Start from a poll that was just done elsewhere (the config flow)."""
        self._polls = 1
        if status.thresholds is not None:
            self._thresholds = status.thresholds
        self.async_set_updated_data(status)

    async def _async_update_data(self) -> PduStatus:
        if self.client.released and self.data is not None:
            # The console was handed back with "Release console session";
            # polling would take it again.
            _LOGGER.debug(
                "PDU %s console released for another %.0f s; skipping poll",
                self.client.host,
                self.client.released_for,
            )
            return self.data
        want_thresholds = self._polls % THRESHOLD_EVERY_N_POLLS == 0
        try:
            status = await self.client.poll(include_thresholds=want_thresholds)
        except PduAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except PduError as err:
            # The card serves one console session at a time and old NMCs drop
            # sessions now and then. Ride out a couple of misses with the last
            # data instead of flapping every entity to unavailable.
            self._failures += 1
            if self.data is not None and self._failures <= MAX_TOLERATED_FAILURES:
                kind = "busy (console in use?)" if isinstance(err, PduBusyError) else "unreachable"
                _LOGGER.info(
                    "PDU %s %s, keeping last state (%s/%s): %s",
                    self.client.host,
                    kind,
                    self._failures,
                    MAX_TOLERATED_FAILURES,
                    err,
                )
                return self.data
            raise UpdateFailed(str(err)) from err
        self._failures = 0
        self._polls += 1
        if status.thresholds is not None:
            self._thresholds = status.thresholds
        status.thresholds = self._thresholds
        return status

    async def async_outlet_command(self, action: str, outlets: list[int]) -> None:
        """Switch outlets and push their new state to entities right away."""
        try:
            fresh = await self.client.outlet_command(action, outlets)
        except PduAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(f"PDU rejected the login: {err}") from err
        except PduError as err:
            raise HomeAssistantError(f"PDU command '{action}' failed: {err}") from err
        if self.data is not None:
            self.data.outlets.update(fresh)
            self.async_set_updated_data(self.data)
        if action == "reboot" or any(o.pending for o in fresh.values()):
            self._cancel_pending_refresh()
            self._cancel_delayed_refresh = async_call_later(
                self.hass, REBOOT_REFRESH_DELAY, self._delayed_refresh
            )

    async def _delayed_refresh(self, _now) -> None:
        self._cancel_delayed_refresh = None
        await self.async_request_refresh()

    def _cancel_pending_refresh(self) -> None:
        if self._cancel_delayed_refresh is not None:
            self._cancel_delayed_refresh()
            self._cancel_delayed_refresh = None

    async def async_shutdown(self) -> None:
        """Cancel the post-reboot check when the entry unloads."""
        self._cancel_pending_refresh()
        await super().async_shutdown()

    async def async_release_console(self) -> None:
        """Log out of the held session and leave the console free for a while."""
        await self.client.release(RELEASE_CONSOLE_SECONDS)
        _LOGGER.info(
            "Released the console session on PDU %s for %d minutes",
            self.client.host,
            RELEASE_CONSOLE_SECONDS // 60,
        )

    async def async_rename_outlet(self, outlet: int, name: str) -> None:
        try:
            await self.client.rename_outlet(outlet, name)
        except (PduError, ValueError) as err:
            raise HomeAssistantError(f"Renaming outlet {outlet} failed: {err}") from err
        await self.async_request_refresh()
