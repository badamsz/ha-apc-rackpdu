"""Tests for the CLI client against parsers and a fake AP7901."""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

# Import client.py directly so these tests don't need Home Assistant installed.
_spec = importlib.util.spec_from_file_location("apc_client", ROOT / "custom_components/apc_rackpdu/client.py")
client = importlib.util.module_from_spec(_spec)
sys.modules["apc_client"] = client
_spec.loader.exec_module(client)

from fake_pdu import FakePduState, start_ssh, start_telnet  # noqa: E402

# ---------------------------------------------------------------- parsers


def test_outlet_list() -> None:
    assert client.outlet_list([1, 2, 3, 5, 7, 8]) == "1-3,5,7-8"
    assert client.outlet_list([4]) == "4"
    assert client.outlet_list(range(1, 9)) == "1-8"


def test_split_response_strips_echo_and_ok() -> None:
    raw = "status 1-2\r\nOK\r\n1:ON:Outlet 1\r\n2:OFF*:Disk Array\r\n\r\n"
    assert client.split_response(raw, "status 1-2") == ["1:ON:Outlet 1", "2:OFF*:Disk Array"]


def test_split_response_error() -> None:
    with pytest.raises(client.PduCommandError) as exc:
        client.split_response("power\r\nE101: Invalid Argument\r\n", "power")
    assert exc.value.code == "E101"


def test_parse_status_both_formats() -> None:
    lines = ["1:ON:Database Server", "5:OFF*:Disk Array PS 1", "3: ON    : Outlet 3"]
    out = client.parse_status(lines)
    assert out[1].is_on and not out[1].pending and out[1].name == "Database Server"
    assert not out[5].is_on and out[5].pending
    assert out[3].name == "Outlet 3"


def test_parse_current_power_ver() -> None:
    assert client.parse_current(["3.4A"]) == [3.4]
    assert client.parse_current(["1: 2.0A", "2: 1.5A", "3: 0.5A"]) == [2.0, 1.5, 0.5]
    assert client.parse_power(["410VA", "388W"]) == (410.0, 388.0)
    info = client.parse_ver(
        [
            "APC OS v3.9.4",
            "Switched Rack PDU v3.9.3",
            "Model: AP7901",
            "Outlets: 8",
            "Max Current: 20A",
            "Input Type: Banked",
        ]
    )
    assert (info.aos_version, info.app_version, info.model, info.outlet_count, info.max_current) == (
        "v3.9.4",
        "v3.9.3",
        "AP7901",
        8,
        20.0,
    )


def test_parse_threshold() -> None:
    assert client.parse_first_number(["1: Near overload warning threshold is 12A."]) == 12.0


# ---------------------------------------------------------------- end to end


@pytest.fixture(params=["ssh", "telnet"])
async def pdu(request, socket_enabled):
    state = FakePduState()
    if request.param == "ssh":
        server, port = await start_ssh(state)
    else:
        server, port = await start_telnet(state)
    api = client.ApcRackPdu("127.0.0.1", "device", "apc", protocol=request.param, port=port, timeout=5)
    yield state, api, request.param
    server.close()


async def test_poll(pdu) -> None:
    state, api, _ = pdu
    status = await api.poll(include_thresholds=True)
    assert api.info.model == "AP7901"
    assert len(status.outlets) == 8 and all(o.is_on for o in status.outlets.values())
    assert status.total_current == 3.4
    assert status.real_power is None and not api.power_supported  # E101 handled
    assert status.thresholds.near_overload == 12.0 and status.thresholds.overload == 16.0
    assert state.commands[-1] == "exit"
    # second poll should not ask for power again
    state.commands.clear()
    await api.poll()
    assert "power" not in state.commands and "ver" not in state.commands


async def test_power_when_supported(pdu) -> None:
    state, api, _ = pdu
    state.power_supported = True
    status = await api.poll()
    assert (status.apparent_power, status.real_power) == (410.0, 388.0)


async def test_switch_and_reboot(pdu) -> None:
    state, api, _ = pdu
    await api.get_info()
    fresh = await api.outlet_command("off", [3])
    assert fresh == {3: client.Outlet(3, "Outlet 3", False, False)}
    assert state.on[3] is False
    fresh = await api.outlet_command("reboot", [5])
    assert fresh[5].pending
    fresh = await api.outlet_command("on", [3])
    assert fresh[3].is_on


async def test_rename(pdu) -> None:
    state, api, _ = pdu
    await api.rename_outlet(2, 'Starlink "dish"')
    assert state.names[2] == 'Starlink "dish"'
    status = await api.poll()
    assert status.outlets[2].name == 'Starlink "dish"'
    with pytest.raises(ValueError):
        await api.rename_outlet(2, "x" * 24)


async def test_delays(pdu) -> None:
    _, api, _ = pdu
    delays = await api.outlet_delays()
    assert delays[1]["reboot_duration"] == 5


async def test_bad_password(pdu) -> None:
    _, api, _ = pdu
    api.password = "wrong"
    with pytest.raises(client.PduAuthError):
        await api.get_info()


async def test_busy(pdu) -> None:
    state, api, _ = pdu
    state.busy = True
    with pytest.raises(client.PduConnectionError):
        await api.get_info()


async def test_unreachable(socket_enabled) -> None:
    api = client.ApcRackPdu("127.0.0.1", "device", "apc", protocol="ssh", port=1, timeout=2)
    with pytest.raises(client.PduConnectionError):
        await api.get_info()
