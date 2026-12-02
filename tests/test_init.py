"""Home Assistant level tests against the fake AP7901 over SSH."""

from __future__ import annotations

from homeassistant import config_entries
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.apc_rackpdu.const import DOMAIN

from .fake_pdu import FakePduState, start_ssh


@pytest.fixture
async def fake(socket_enabled):
    state = FakePduState()
    server, port = await start_ssh(state)
    yield state, port
    server.close()


async def _setup(hass: HomeAssistant, port: int, password: str = "apc"):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "apc-pdu-1",
            "host": "127.0.0.1",
            "protocol": "ssh",
            "port": port,
            "username": "device",
            "password": password,
        },
    )
    await hass.async_block_till_done()
    return result


async def test_flow_bad_password(hass: HomeAssistant, fake) -> None:
    _, port = fake
    result = await _setup(hass, port, password="nope")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_full_setup(hass: HomeAssistant, fake) -> None:
    state, port = fake
    result = await _setup(hass, port)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["title"] == "apc-pdu-1"

    # Entity IDs match the old YAML SNMP config, so dashboards keep working.
    st = hass.states.get("switch.apc_pdu_1_outlet_1")
    assert st is not None and st.state == STATE_ON
    assert hass.states.get("sensor.apc_pdu_1_load").state == "1.1"
    assert hass.states.get("sensor.apc_pdu_1_power").state == "132.0"
    assert hass.states.get("sensor.apc_pdu_1_load_state").state == "normal"
    assert hass.states.get("binary_sensor.apc_pdu_1_load_alarm").state == STATE_OFF
    assert hass.states.get("button.apc_pdu_1_outlet_8_power_cycle") is not None

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.apc_pdu_1_outlet_3"}, blocking=True
    )
    assert state.on[3] is False
    assert hass.states.get("switch.apc_pdu_1_outlet_3").state == STATE_OFF

    await hass.services.async_call(
        "button", "press", {"entity_id": "button.apc_pdu_1_outlet_5_power_cycle"}, blocking=True
    )
    assert "reboot 5" in state.commands
    assert hass.states.get("switch.apc_pdu_1_outlet_5").attributes["command_pending"] is True

    await hass.services.async_call(
        DOMAIN,
        "rename_outlet",
        {"entity_id": "switch.apc_pdu_1_outlet_2", "outlet_name": "Starlink"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert state.names[2] == "Starlink"
    assert hass.states.get("switch.apc_pdu_1_outlet_2").attributes["friendly_name"] == "apc-pdu-1 Starlink"
    # entity_id stays stable after a rename
    assert er.async_get(hass).async_get("switch.apc_pdu_1_outlet_2") is not None

    # Load alarm trips at the PDU's own near-overload threshold
    state.current = 13.0
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.apc_pdu_1_load_state").state == "near_overload"
    assert hass.states.get("binary_sensor.apc_pdu_1_load_alarm").state == STATE_ON

    # Console busy for one poll: entities keep last state instead of going unavailable
    state.busy = True
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.apc_pdu_1_outlet_1").state == STATE_ON
    state.busy = False

    # Unloading cancels the pending post-reboot refresh.
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert coordinator._cancel_delayed_refresh is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert coordinator._cancel_delayed_refresh is None


async def test_entity_ids_ignore_custom_names(hass: HomeAssistant, fake) -> None:
    state, port = fake
    state.names[1] = "Harvester 01"
    await _setup(hass, port)
    st = hass.states.get("switch.apc_pdu_1_outlet_1")
    assert st is not None and st.attributes["friendly_name"] == "apc-pdu-1 Harvester 01"
    assert hass.states.get("button.apc_pdu_1_outlet_1_power_cycle") is not None


async def test_adding_logs_in_once(hass: HomeAssistant, fake) -> None:
    """Setup reuses the config flow's login instead of logging in again."""
    state, port = fake
    result = await _setup(hass, port)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert state.logins == 1
    assert hass.states.get("switch.apc_pdu_1_outlet_1").state == STATE_ON
    assert hass.states.get("sensor.apc_pdu_1_load_state").state == "normal"

    # A later reload does log in again.
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state.logins == 2


async def test_no_power_sensor_when_unsupported(hass: HomeAssistant, fake) -> None:
    state, port = fake
    state.power_supported = False
    await _setup(hass, port)
    assert hass.states.get("sensor.apc_pdu_1_power") is None
    assert hass.states.get("sensor.apc_pdu_1_load") is not None


async def test_abandoned_flow_does_not_block(hass: HomeAssistant, fake) -> None:
    """A flow left open (e.g. dialog closed) must not block adding the PDU."""
    _, port = fake
    stale = await _setup(hass, port, password="nope")
    assert stale["type"] is FlowResultType.FORM  # still in progress, unique_id set
    result = await _setup(hass, port)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_keep_session_option(hass: HomeAssistant, fake) -> None:
    state, port = fake
    await _setup(hass, port)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert hass.states.get("button.apc_pdu_1_release_console_session") is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 60, "keep_session": True, "timeout": 45}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()  # changed options reload the entry
    assert entry.runtime_data.client.keep_session
    logins = state.logins
    coordinator = entry.runtime_data
    assert coordinator.client.holding_session
    assert hass.states.get("sensor.apc_pdu_1_console_session").state == "held"

    # Switching reuses the held session: no new login.
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.apc_pdu_1_outlet_4"}, blocking=True
    )
    await coordinator.async_refresh()
    assert state.logins == logins and state.on[4] is False

    # Release hands the console back and pauses polling.
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.apc_pdu_1_release_console_session"}, blocking=True
    )
    assert not coordinator.client.holding_session
    assert hass.states.get("sensor.apc_pdu_1_console_session").state == "released"
    commands = len(state.commands)
    await coordinator.async_refresh()
    assert len(state.commands) == commands  # no poll while released
    assert hass.states.get("switch.apc_pdu_1_outlet_1").state == STATE_ON

    # Unloading logs out of a held session.
    coordinator.client._released_until = 0
    await coordinator.async_refresh()
    assert coordinator.client.holding_session
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not coordinator.client.holding_session
    assert state.commands[-1] == "exit"


async def test_ships_brand_icons(hass: HomeAssistant) -> None:
    """Home Assistant serves the icon from the integration's brand/ folder."""
    from homeassistant.loader import async_get_custom_components

    integration = (await async_get_custom_components(hass))[DOMAIN]
    assert integration.has_branding


async def test_rename_does_not_reload(hass: HomeAssistant, fake) -> None:
    """Only option changes reload; renaming the entry must not cost a new login."""
    state, port = fake
    await _setup(hass, port)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    logins = state.logins
    hass.config_entries.async_update_entry(entry, title="Rack PDU A")
    await hass.async_block_till_done()
    assert state.logins == logins


async def test_duplicate(hass: HomeAssistant, fake) -> None:
    _, port = fake
    await _setup(hass, port)
    result = await _setup(hass, port)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
