"""Hand a fresh config-flow login over to entry setup.

The AP79xx card is slow (an SSH key exchange takes ~17 s on 2009 hardware) and
serves one console session at a time. Without this, adding a PDU logs in twice
back to back: once to validate, once for setup's first poll. The second login
then waits for the card to release the first, and the whole add-PDU request runs
past Home Assistant's limit and is cancelled. The flow's validation already does
a full poll, so setup reuses it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import time
from typing import Any

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback

from .client import ApcRackPdu, PduStatus
from .const import CONF_PROTOCOL, DOMAIN, VALIDATED_CLIENT_MAX_AGE

_KEY = f"{DOMAIN}_validated"


@dataclass(slots=True)
class ValidatedPdu:
    """A client that just logged in successfully, and what it read."""

    client: ApcRackPdu
    status: PduStatus
    created: float = field(default_factory=time.monotonic)


@callback
def async_store_validated(hass: HomeAssistant, client: ApcRackPdu, status: PduStatus) -> None:
    hass.data.setdefault(_KEY, {})[client.host.lower()] = ValidatedPdu(client, status)


@callback
def async_pop_validated(hass: HomeAssistant, data: Mapping[str, Any]) -> ValidatedPdu | None:
    """Return the stored login for this entry's settings if it is recent, else None."""
    found: ValidatedPdu | None = hass.data.get(_KEY, {}).pop(data[CONF_HOST].lower(), None)
    if found is None or time.monotonic() - found.created > VALIDATED_CLIENT_MAX_AGE:
        return None
    if not found.client.same_connection(
        data[CONF_HOST],
        data.get(CONF_PORT),
        data[CONF_PROTOCOL],
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
    ):
        return None
    return found
