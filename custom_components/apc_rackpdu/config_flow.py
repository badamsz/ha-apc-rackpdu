"""Config flow for the APC Rack PDU integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .client import (
    DEFAULT_PORTS,
    PROTOCOL_SSH,
    PROTOCOL_TELNET,
    ApcRackPdu,
    PduAuthError,
    PduBusyError,
    PduError,
)
from .const import (
    CONF_KEEP_SESSION,
    CONF_PROTOCOL,
    CONF_SCAN_INTERVAL,
    CONF_TIMEOUT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DEFAULT_USERNAME,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from .validated import async_store_validated

_LOGGER = logging.getLogger(__name__)

PROTOCOL_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[PROTOCOL_SSH, PROTOCOL_TELNET],
        mode=SelectSelectorMode.DROPDOWN,
        translation_key="protocol",
    )
)
PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _connection_schema(defaults: Mapping[str, Any], include_name: bool) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if include_name:
        fields[vol.Optional(CONF_NAME, default=defaults.get(CONF_NAME, ""))] = str
    fields.update(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(CONF_PROTOCOL, default=defaults.get(CONF_PROTOCOL, PROTOCOL_SSH)): PROTOCOL_SELECTOR,
            vol.Optional(CONF_PORT, description={"suggested_value": defaults.get(CONF_PORT)}): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            ),
            vol.Required(CONF_USERNAME, default=defaults.get(CONF_USERNAME, DEFAULT_USERNAME)): str,
            vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
        }
    )
    return vol.Schema(fields)


async def _validate(hass: HomeAssistant, data: Mapping[str, Any]) -> tuple[dict[str, str], str | None]:
    """Log in and do a full poll. Returns (errors, model).

    On success the client and its poll are kept for entry setup to reuse, so
    adding a PDU costs one login instead of two.
    """
    client = ApcRackPdu(
        host=data[CONF_HOST],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        protocol=data[CONF_PROTOCOL],
        port=data.get(CONF_PORT) or DEFAULT_PORTS[data[CONF_PROTOCOL]],
        timeout=DEFAULT_TIMEOUT,
    )
    try:
        status = await client.poll(include_thresholds=True)
    except PduAuthError:
        return {"base": "invalid_auth"}, None
    except PduBusyError:
        return {"base": "busy"}, None
    except PduError as err:
        _LOGGER.debug("Connection test failed: %s", err)
        return {"base": "cannot_connect"}, None
    except Exception:
        _LOGGER.exception("Unexpected error talking to PDU")
        return {"base": "unknown"}, None
    async_store_validated(hass, client, status)
    return {}, client.info.model if client.info else None


class ApcRackPduConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            user_input[CONF_HOST] = host
            # A dialog closed mid-validation leaves its flow behind; don't let it
            # block adding the same PDU again.
            await self.async_set_unique_id(host.lower(), raise_on_progress=False)
            self._abort_if_unique_id_configured()
            errors, model = await _validate(self.hass, user_input)
            if not errors:
                title = user_input.pop(CONF_NAME, "").strip() or f"{model or 'APC PDU'} {host}"
                return self.async_create_entry(title=title, data=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _connection_schema(user_input or {}, include_name=True), user_input or {}
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, **user_input}
            errors, _ = await _validate(self.hass, data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=entry.data[CONF_USERNAME]): str,
                    vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                }
            ),
            description_placeholders={"host": entry.data[CONF_HOST]},
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            errors, _ = await _validate(self.hass, user_input)
            if not errors:
                await self.async_set_unique_id(user_input[CONF_HOST].lower())
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(entry, data=user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_connection_schema(entry.data, include_name=False),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlowWithReload:
        return ApcRackPduOptionsFlow()


class ApcRackPduOptionsFlow(OptionsFlowWithReload):
    """Polling options. Home Assistant reloads the entry when they change."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=3600,
                            step=5,
                            unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_KEEP_SESSION, default=opts.get(CONF_KEEP_SESSION, False)
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_TIMEOUT, default=opts.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=5, max=120, step=1, unit_of_measurement="s", mode=NumberSelectorMode.BOX
                        )
                    ),
                }
            ),
        )
