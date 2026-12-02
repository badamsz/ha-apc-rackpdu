"""Tests for the CLI client against parsers and a fake AP7901."""

from __future__ import annotations

import pytest

from custom_components.apc_rackpdu import client

from .fake_pdu import FakePduState, start_ssh, start_telnet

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


# Replies captured from a real AP7901 (AOS v3.9.4, rpdu v3.9.3) over SSH.
REAL_VER = (
    "ver\r\n OK\r\n AOS v3.9.4\r\n Switched Rack PDU v3.9.3\r\n Model: AP7901\r\n"
    " Outlets: 8\r\n Max Current: 20 A\r\n Input Type: Single\r\n"
)
REAL_STATUS = (
    "status 1-8\r\n OK\r\n 1: ON   : Harvester 01\r\n 2: ON   : Harvester 02\r\n"
    " 3: ON   : Harvester 03\r\n 4: OFF  : Outlet 4\r\n 5: ON   : Microtik 10g\r\n"
    " 6: ON   : Outlet 6\r\n 7: ON   : Outlet 7\r\n 8: OFF  : eGPU\r\n"
)
REAL_CURRENT = "current\r\n OK\r\n Phase 1: 1.1A\r\n"
REAL_POWER = "power\r\n OK\r\n 132 VA\r\n 132 Watts\r\n"
REAL_NEAR = "nearoverloadwarning\r\n OK\r\n Near overload warning threshold for phase 1 is 12A.\r\n"
REAL_LOW = "lowloadwarning\r\n OK\r\n Low load warning threshold for phase 1 is 0A.\r\n"


def test_real_ap7901_replies() -> None:
    info = client.parse_ver(client.split_response(REAL_VER, "ver"))
    assert (info.aos_version, info.app_version, info.model, info.outlet_count, info.max_current) == (
        "v3.9.4",
        "v3.9.3",
        "AP7901",
        8,
        20.0,
    )
    outlets = client.parse_status(client.split_response(REAL_STATUS, "status 1-8"))
    assert [o.name for o in outlets.values()][:3] == ["Harvester 01", "Harvester 02", "Harvester 03"]
    assert not outlets[4].is_on and not outlets[8].is_on and outlets[5].name == "Microtik 10g"
    assert client.parse_current(client.split_response(REAL_CURRENT, "current")) == [1.1]
    assert client.parse_power(client.split_response(REAL_POWER, "power")) == (132.0, 132.0)
    assert client.parse_first_number(client.split_response(REAL_NEAR, "nearoverloadwarning")) == 12.0
    assert client.parse_first_number(client.split_response(REAL_LOW, "lowloadwarning")) == 0.0


def test_parse_power_variants() -> None:
    assert client.parse_power(["410VA", "388W"]) == (410.0, 388.0)
    assert client.parse_power(["410 VA", "388 Watt"]) == (410.0, 388.0)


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
    await api.close()
    server.close()


async def test_poll_without_power(pdu) -> None:
    state, api, _ = pdu
    state.power_supported = False
    state.current = 3.4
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
    assert (status.apparent_power, status.real_power) == (132.0, 132.0)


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


async def test_keep_session_reuses_login(pdu, caplog) -> None:
    state, api, _ = pdu
    api.keep_session = True
    caplog.set_level("DEBUG", logger="custom_components.apc_rackpdu.client")
    await api.poll()
    assert "Keeping the session to 127.0.0.1 open" in caplog.text
    await api.poll()
    assert "Reusing held session to 127.0.0.1" in caplog.text
    await api.outlet_command("off", [3])
    assert state.logins == 1
    assert api.holding_session
    assert "exit" not in state.commands
    assert state.on[3] is False


async def test_keep_session_survives_command_error(pdu) -> None:
    state, api, _ = pdu
    api.keep_session = True
    state.power_supported = False  # 'power' answers E101 every poll
    await api.poll()
    with pytest.raises(client.PduCommandError):
        async with api.session() as sess:
            await sess.run("bogus")
    await api.poll()
    assert state.logins == 1


async def test_keep_session_reconnects_after_card_drops_it(pdu) -> None:
    state, api, _ = pdu
    api.keep_session = True
    await api.poll()
    state.kick()  # card's idle timeout logs us off
    status = await api.poll()
    assert len(status.outlets) == 8
    assert state.logins == 2


async def test_release_and_close(pdu) -> None:
    state, api, _ = pdu
    api.keep_session = True
    await api.poll()
    await api.release(600)
    assert not api.holding_session and api.released
    assert state.commands[-1] == "exit"
    # Commands still work while released, but log out afterwards.
    await api.outlet_command("on", [2])
    assert state.logins == 2 and not api.holding_session
    api._released_until = 0  # release period over
    await api.poll()
    assert api.holding_session
    await api.close()
    assert not api.holding_session and state.commands[-1] == "exit"


async def test_asyncssh_imported_off_the_event_loop(monkeypatch) -> None:
    """Importing asyncssh does blocking file I/O, so it must not run on the loop."""
    import importlib
    import sys
    import threading

    real_import = importlib.import_module
    seen: list[str] = []

    def spy(name: str):
        seen.append(threading.current_thread().name)
        return real_import(name)

    monkeypatch.delitem(sys.modules, "asyncssh")
    monkeypatch.setattr(importlib, "import_module", spy)
    module = await client.load_asyncssh()
    assert module.__name__ == "asyncssh"
    assert seen and seen[0] != threading.main_thread().name
    # Once loaded, no further imports happen.
    seen.clear()
    await client.load_asyncssh()
    assert not seen


async def test_unreachable(socket_enabled) -> None:
    api = client.ApcRackPdu("127.0.0.1", "device", "apc", protocol="ssh", port=1, timeout=2)
    with pytest.raises(client.PduConnectionError):
        await api.get_info()
