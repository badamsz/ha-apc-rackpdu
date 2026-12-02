# APC Switched Rack PDU (AP79xx) for Home Assistant

[![CI](https://github.com/badamsz/ha-apc-rackpdu/actions/workflows/ci.yml/badge.svg)](https://github.com/badamsz/ha-apc-rackpdu/actions/workflows/ci.yml) [![Validate](https://github.com/badamsz/ha-apc-rackpdu/actions/workflows/validate.yml/badge.svg)](https://github.com/badamsz/ha-apc-rackpdu/actions/workflows/validate.yml) [![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)

A UI-configured integration for APC AP79xx Switched Rack PDUs (AP7900, AP7901, AP7902, AP7911, AP7920…) that talks to the PDU's **scripting CLI over SSH** (or Telnet). It doesn't use SNMP.

One config entry per PDU gives you:

| Entity | What it is |
|---|---|
| `switch.<pdu>_outlet_N` | Outlet on/off. The friendly name comes from the outlet name stored on the PDU. The `command_pending` attribute shows a pending delayed or reboot action. |
| `button.<pdu>_outlet_N_power_cycle` | Reboots the outlet using the PDU's own reboot duration. |
| `sensor.<pdu>_load` | Total current draw (A). |
| `sensor.<pdu>_load_state` | `normal` / `low` / `near_overload` / `overload`, measured against the PDU's own thresholds. |
| `binary_sensor.<pdu>_load_alarm` | On at or above the near-overload threshold. |
| `sensor.<pdu>_power`, `_apparent_power` | Only on models whose CLI supports `power`. The non-B AP7901 doesn't. |
| Threshold sensors (diagnostic) | Near-overload, overload and low-load thresholds, read from the PDU. |
| Service `apc_rackpdu.rename_outlet` | Writes the outlet name to the PDU, so the name lives in one place. |

The device page shows the model and the rpdu/AOS firmware versions.

## How it works

Logging in with the password followed by ` -c` puts an AP79xx into its scripting CLI (`APC>` prompt). In that mode commands return `OK` plus output, or an `Exxx:` error. The integration handles the ` -c` itself, so enter the plain password.

Each poll opens a session, runs `status 1-8`, `current` and every 30th poll the threshold commands, then logs out. Switching an outlet runs `on N`/`off N`, reads that outlet's status back in the same session and updates HA right away.

### Old SSH algorithms

The 2009-era management card runs a cryptlib SSH server. It only negotiates `diffie-hellman-group1-sha1`, `ssh-rsa`, `aes256-cbc` and `hmac-sha1`, which modern clients refuse by default. The client enables asyncssh's legacy algorithms after the modern ones, so newer cards still get modern crypto. The card's host key isn't pinned, so use the PDU on a trusted management network.

`cryptography` (which Home Assistant ships) has deprecated finite-field Diffie-Hellman, which `diffie-hellman-group1-sha1` relies on. When a future HA release ships a `cryptography` without it, SSH to these old cards will stop working. Switch the entry to Telnet (*Reconfigure*) if that happens.

### One console session at a time

The card serves **one** console/web session at a time. While HA is logged in (a few seconds per poll), you can't log into the PDU, and if you are logged in, HA's poll fails. Two misses in a row are tolerated (entities keep their last state) before anything goes unavailable. The default poll interval is 60 s and can be changed in the integration's options (minimum 15 s).

### Keeping the session open

Each login to a 2009-era card spends about 17 s on the SSH key exchange. The card only offers `diffie-hellman-group1-sha1`, so there's nothing faster to negotiate. By default every poll and every outlet switch is a separate login.

Turn on **Keep the session open** in the integration's options to log in once and reuse that session. Polls and outlet switches then take well under a second. Before each use the integration sends `ver` to check the session is still alive. If the card has logged it out (its idle timeout) or the network dropped it, the integration logs in again automatically.

While the session is held, nobody else can use the PDU's console. Two entities appear when the option is on:

- **Release console session** (button): logs out and leaves the console free for 10 minutes. Polling pauses during that time; outlet switches still work, logging in and out each time. Afterwards the next poll takes the session again.
- **Console session** (diagnostic sensor): `held`, `released` or `not_held`.

Keep the poll interval below the card's idle timeout (*Network → Console → Auto log off* on most cards), or the card will log the session out between polls and every poll pays for a fresh login.

## PDU setup

1. **Network → Console → Access**: choose *Enable SSH v2 only* (or *Telnet*).
2. **Security → Local Users**: use the **Device Manager** account (default `device` / `apc`), and change its password. That keeps the Administrator account free for you. An Outlet User assigned to all outlets also works for outlet control.

## Install

**HACS:** add this repository as a custom repository (type *Integration*), install, restart.
**Manual:** copy `custom_components/apc_rackpdu` into `<config>/custom_components/`, restart.

Then go to **Settings → Devices & services → Add integration → APC Switched Rack PDU**.

## Migrating from the YAML SNMP config

Entity IDs are built as `<device name>_outlet_N` regardless of the outlet's name. If you name the devices **`apc-pdu-1`** and **`apc-pdu-2`**, you get the same IDs your dashboards already use (`switch.apc_pdu_1_outlet_1`, `sensor.apc_pdu_1_load`, …).

1. Remove the `switch:` and `sensor:` `platform: snmp` blocks from `configuration.yaml` and restart. Otherwise the old entities hold the IDs and the new ones get a `_2` suffix.
2. Add the integration once per PDU with those names.
3. Optionally, push your dashboard names onto the PDU with `apc_rackpdu.rename_outlet` (max 23 ASCII chars), then drop the `name:` overrides from the dashboard.

## Troubleshooting

```yaml
logger:
  logs:
    custom_components.apc_rackpdu: debug   # every command and raw reply
    asyncssh: info                         # SSH negotiation
```

- *Busy* error during setup: someone is logged into the PDU web UI or console. Log out and retry.
- *Cannot connect*: check that SSH/Telnet is enabled and the port. Card firmware below AOS 2.7.0 / app 2.7.3 doesn't have the scripting CLI.

## Development

```bash
pip install -r requirements_test.txt -r requirements_lint.txt
ruff check . && ruff format --check .
pytest
```

`tests/fake_pdu.py` is a simulated AP7901 CLI over SSH (restricted to the real card's legacy algorithms) and Telnet.

`requirements_test.txt` pins `pytest-homeassistant`, which Home Assistant releases in lockstep with itself (`pytest-homeassistant==2026.12.0` installs `homeassistant==2026.12.0`). Each Renovate bump of it therefore tests against a newer HA. CI also checks that `manifest.json` requirements resolve under that HA's `package_constraints.txt`.

Requires Home Assistant 2026.10 or newer, the first release that ships asyncssh 2.24 (and the `cryptography` it needs).

Releases: publish a GitHub release tagged `vX.Y.Z`. The release workflow stamps that version into `manifest.json` and attaches `apc_rackpdu.zip`, which HACS installs.
