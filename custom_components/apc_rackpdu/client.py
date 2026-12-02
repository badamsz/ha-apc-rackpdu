"""Async client for the APC AP79xx Switched Rack PDU scripting CLI.

Talks to the PDU's command line over SSH or Telnet. Logging in with the
password followed by `` -c`` selects the scripting CLI (``APC>`` prompt)
instead of the menu-driven console. Commands answer ``OK`` and then their
output, or ``Exxx: message`` on error.

This module has no Home Assistant imports, so it can be used and tested on its
own.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import contextlib
from dataclasses import dataclass, field
import importlib
import logging
import re
import sys
import time
from types import ModuleType
from typing import Protocol

_LOGGER = logging.getLogger(__name__)

PROTOCOL_SSH = "ssh"
PROTOCOL_TELNET = "telnet"
DEFAULT_PORTS = {PROTOCOL_SSH: 22, PROTOCOL_TELNET: 23}

PROMPT_RE = re.compile(r"APC>\s*$")
USER_PROMPT_RE = re.compile(r"User\s*Name\s*:\s*$", re.IGNORECASE)
PASS_PROMPT_RE = re.compile(r"Password\s*:\s*$", re.IGNORECASE)
ERROR_RE = re.compile(r"^\s*(E\d{3})\s*:\s*(.*)$")
STATUS_RE = re.compile(r"^\s*(\d+)\s*:\s*(ON|OFF)\s*(\*?)\s*:\s*(.*?)\s*$", re.IGNORECASE)
AMPS_RE = re.compile(r"(?:^|\s|:)(\d+(?:\.\d+)?)\s*A\b")
VA_RE = re.compile(r"(\d+(?:\.\d+)?)\s*VA\b", re.IGNORECASE)
# AP7901 v3.9.3 prints "132 Watts"; other firmware prints "132W".
WATTS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*W(?:atts?)?\b", re.IGNORECASE)
NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)")
SECONDS_RE = re.compile(r"^\s*(\d+)\s*:.*?\bis\s+(\d+|never)\b", re.IGNORECASE)

# Errors that mean "this command or argument isn't supported on this model".
UNSUPPORTED_CODES = {"E100", "E101"}

# How long a held session gets to answer an empty line before it is re-opened.
HELD_SESSION_PROBE_TIMEOUT = 5.0


class PduError(Exception):
    """Base error."""


class PduConnectionError(PduError):
    """Could not reach the PDU or the session dropped."""


class PduAuthError(PduError):
    """The PDU refused the credentials."""


class PduBusyError(PduConnectionError):
    """The PDU refused the session, usually because another user is logged in."""


class PduCommandError(PduError):
    """The PDU answered a command with an Exxx error."""

    def __init__(self, code: str, message: str, command: str) -> None:
        super().__init__(f"{command!r} failed: {code}: {message}")
        self.code = code
        self.message = message
        self.command = command


@dataclass(slots=True)
class Outlet:
    """State of one outlet."""

    number: int
    name: str
    is_on: bool
    pending: bool = False


@dataclass(slots=True)
class PduInfo:
    """Static facts from ``ver``."""

    aos_version: str | None = None
    app_version: str | None = None
    model: str | None = None
    outlet_count: int = 8
    max_current: float | None = None
    input_type: str | None = None


@dataclass(slots=True)
class PduThresholds:
    """Load thresholds for phase 1, in amps."""

    low_load: float | None = None
    near_overload: float | None = None
    overload: float | None = None


@dataclass(slots=True)
class PduStatus:
    """Everything one poll returns."""

    outlets: dict[int, Outlet] = field(default_factory=dict)
    current: list[float] = field(default_factory=list)
    apparent_power: float | None = None
    real_power: float | None = None
    thresholds: PduThresholds | None = None

    @property
    def total_current(self) -> float | None:
        """Sum across phases (single-phase units report one value)."""
        return round(sum(self.current), 2) if self.current else None


# --------------------------------------------------------------------------
# Parsing helpers (pure functions, unit tested)
# --------------------------------------------------------------------------


def outlet_list(numbers: list[int] | tuple[int, ...] | set[int]) -> str:
    """Return the CLI's compact outlet list form, e.g. ``1-3,5``."""
    nums = sorted(set(numbers))
    if not nums:
        raise ValueError("no outlets given")
    parts: list[str] = []
    start = prev = nums[0]
    for num in [*nums[1:], None]:
        if num is not None and num == prev + 1:
            prev = num
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        if num is not None:
            start = prev = num
    return ",".join(parts)


def split_response(raw: str, command: str) -> list[str]:
    """Return the output lines of one command.

    ``raw`` is everything received after sending ``command`` up to (not
    including) the next prompt. The command echo and blank lines are dropped.
    Raises PduCommandError for ``Exxx`` answers.
    """
    lines = [ln.rstrip() for ln in raw.replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if ln.strip()]
    # Find the OK / Exxx marker; anything before it is the echo.
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.upper() == "OK":
            return [ln.strip() for ln in lines[idx + 1 :]]
        if match := ERROR_RE.match(stripped):
            raise PduCommandError(match.group(1), match.group(2).strip(), command)
    # Some firmware omits OK for read commands: fall back to dropping the echo.
    if lines and lines[0].strip().lower() == command.strip().lower():
        lines = lines[1:]
    return [ln.strip() for ln in lines]


def parse_status(lines: list[str]) -> dict[int, Outlet]:
    """Parse ``status`` (or login banner) lines into outlets."""
    outlets: dict[int, Outlet] = {}
    for line in lines:
        if match := STATUS_RE.match(line):
            num = int(match.group(1))
            outlets[num] = Outlet(
                number=num,
                name=match.group(4) or f"Outlet {num}",
                is_on=match.group(2).upper() == "ON",
                pending=bool(match.group(3)),
            )
    return outlets


def parse_current(lines: list[str]) -> list[float]:
    """Parse ``current``: ``2.3A`` or ``1: 2.3A`` per phase."""
    values: list[float] = []
    for line in lines:
        if match := AMPS_RE.search(line):
            values.append(float(match.group(1)))
    return values


def parse_power(lines: list[str]) -> tuple[float | None, float | None]:
    """Parse ``power``: apparent (VA) and real (W) power."""
    apparent = real = None
    for line in lines:
        if apparent is None and (match := VA_RE.search(line)):
            apparent = float(match.group(1))
            continue
        if real is None and (match := WATTS_RE.search(line)):
            real = float(match.group(1))
    return apparent, real


def parse_first_number(lines: list[str]) -> float | None:
    """Return the last number on the first line that has one (thresholds)."""
    for line in lines:
        nums = NUMBER_RE.findall(line)
        if nums:
            return float(nums[-1])
    return None


def parse_ver(lines: list[str]) -> PduInfo:
    """Parse ``ver``."""
    info = PduInfo()
    for line in lines:
        low = line.lower()
        if low.startswith("apc os") or low.startswith("aos"):
            info.aos_version = line.split()[-1]
        elif "rack pdu" in low and not low.startswith("model"):
            info.app_version = line.split()[-1]
        elif low.startswith("model:"):
            info.model = line.split(":", 1)[1].strip()
        elif low.startswith("outlets:"):
            with contextlib.suppress(ValueError):
                info.outlet_count = int(line.split(":", 1)[1].strip())
        elif low.startswith("max current:"):
            if num := NUMBER_RE.search(line):
                info.max_current = float(num.group(1))
        elif low.startswith("input type:"):
            info.input_type = line.split(":", 1)[1].strip()
    return info


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------


class _Transport(Protocol):
    async def open(self) -> None: ...
    async def read_until(self, pattern: re.Pattern[str], timeout: float) -> str: ...
    async def read_until_match(
        self, pattern: re.Pattern[str], timeout: float
    ) -> tuple[str, re.Match[str]]: ...
    def write(self, text: str) -> None: ...
    async def close(self) -> None: ...


class _BufferedReader:
    """Shared read-until-prompt logic over a chunk source."""

    def __init__(self) -> None:
        self._buf = ""

    async def _read_chunk(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    async def read_until(self, pattern: re.Pattern[str], timeout: float) -> str:
        text, _ = await self.read_until_match(pattern, timeout)
        return text

    async def read_until_match(self, pattern: re.Pattern[str], timeout: float) -> tuple[str, re.Match[str]]:
        """Read until ``pattern`` matches; return text before it and the match."""

        async def _loop() -> tuple[str, re.Match[str]]:
            while True:
                if match := pattern.search(self._buf):
                    out = self._buf[: match.start()]
                    self._buf = self._buf[match.end() :]
                    return out, match
                chunk = await self._read_chunk()
                if not chunk:
                    tail = self._buf[-200:]
                    if re.search(r"logged off|try again|in use|already", tail, re.IGNORECASE):
                        raise PduBusyError(f"PDU refused the session: {tail.strip()!r}")
                    raise PduConnectionError(f"Connection closed by PDU. Last output: {tail!r}")
                self._buf += chunk

        try:
            return await asyncio.wait_for(_loop(), timeout)
        except TimeoutError as err:
            raise PduConnectionError(
                f"Timed out waiting for {pattern.pattern!r}. Last output: {self._buf[-200:]!r}"
            ) from err


async def load_asyncssh() -> ModuleType:
    """Import asyncssh in a worker thread.

    Importing asyncssh does blocking I/O: it searches the library path for the
    optional liboqs (post-quantum key exchange) and fido2 reads its public
    suffix list. Home Assistant flags that when it happens on the event loop.
    """
    if (module := sys.modules.get("asyncssh")) is not None:
        return module
    return await asyncio.get_running_loop().run_in_executor(None, importlib.import_module, "asyncssh")


class SshTransport(_BufferedReader):
    """SSH transport. Enables the legacy algorithms old NMC cards need."""

    def __init__(self, host: str, port: int, username: str, password: str, timeout: float) -> None:
        super().__init__()
        self._host, self._port = host, port
        self._username, self._password = username, password
        self._timeout = timeout
        self._conn = None
        self._proc = None

    @staticmethod
    def _algs(asyncssh: ModuleType) -> dict[str, list[str]]:
        """Every algorithm asyncssh supports, modern ones first.

        AP79xx cards from ~2009 only offer things like diffie-hellman-group1-sha1,
        ssh-dss/ssh-rsa host keys, 3des-cbc/aes-cbc and hmac-sha1, all of which
        asyncssh disables by default.
        """

        def _names(getter_all, getter_default) -> list[str]:
            default = [a.decode() if isinstance(a, bytes) else a for a in getter_default()]
            extra = [a.decode() if isinstance(a, bytes) else a for a in getter_all()]
            return default + [a for a in extra if a not in default]

        return {
            "kex_algs": _names(asyncssh.kex.get_kex_algs, asyncssh.kex.get_default_kex_algs),
            "encryption_algs": _names(
                asyncssh.encryption.get_encryption_algs,
                asyncssh.encryption.get_default_encryption_algs,
            ),
            "mac_algs": _names(asyncssh.mac.get_mac_algs, asyncssh.mac.get_default_mac_algs),
            "server_host_key_algs": _names(
                asyncssh.public_key.get_public_key_algs,
                asyncssh.public_key.get_default_public_key_algs,
            ),
        }

    async def open(self) -> None:
        asyncssh = await load_asyncssh()
        try:
            self._conn = await asyncio.wait_for(
                asyncssh.connect(
                    self._host,
                    port=self._port,
                    username=self._username,
                    password=f"{self._password} -c",
                    known_hosts=None,
                    client_keys=None,
                    agent_path=None,
                    preferred_auth=("password", "keyboard-interactive"),
                    login_timeout=self._timeout,
                    keepalive_interval=0,
                    **self._algs(asyncssh),
                ),
                self._timeout,
            )
            self._proc = await self._conn.create_process(
                term_type="vt100", term_size=(160, 48), encoding="latin-1"
            )
        except asyncssh.PermissionDenied as err:
            raise PduAuthError(str(err)) from err
        except asyncssh.DisconnectError as err:
            # AOS drops the connection when someone else holds the console.
            raise PduBusyError(f"PDU closed the SSH session: {err}") from err
        except (OSError, TimeoutError, asyncssh.Error) as err:
            raise PduConnectionError(f"SSH to {self._host}:{self._port} failed: {err}") from err

    async def _read_chunk(self) -> str:
        asyncssh = sys.modules["asyncssh"]  # loaded by open()
        assert self._proc is not None
        try:
            return await self._proc.stdout.read(4096)
        except (asyncssh.Error, OSError) as err:
            raise PduConnectionError(f"SSH session to {self._host} lost: {err}") from err

    def write(self, text: str) -> None:
        assert self._proc is not None
        self._proc.stdin.write(text)

    async def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._conn.wait_closed(), 3)
        self._conn = self._proc = None


IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
ECHO, SGA = 1, 3


class TelnetTransport(_BufferedReader):
    """Minimal Telnet client (telnetlib was removed in Python 3.13)."""

    def __init__(self, host: str, port: int, username: str, password: str, timeout: float) -> None:
        super().__init__()
        self._host, self._port = host, port
        self._username, self._password = username, password
        self._timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._pending_iac = b""

    async def open(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), self._timeout
            )
        except (OSError, TimeoutError) as err:
            raise PduConnectionError(f"Telnet to {self._host}:{self._port} failed: {err}") from err
        await self._login()

    async def _login(self) -> None:
        await self.read_until(USER_PROMPT_RE, self._timeout)
        self.write(f"{self._username}\r")
        await self.read_until(PASS_PROMPT_RE, self._timeout)
        self.write(f"{self._password} -c\r")

    def _strip_iac(self, data: bytes) -> bytes:
        """Remove Telnet negotiation, answering it, and return plain data."""
        data = self._pending_iac + data
        self._pending_iac = b""
        out = bytearray()
        i = 0
        while i < len(data):
            byte = data[i]
            if byte != IAC:
                out.append(byte)
                i += 1
                continue
            if i + 1 >= len(data):
                self._pending_iac = data[i:]
                break
            cmd = data[i + 1]
            if cmd == IAC:
                out.append(IAC)
                i += 2
            elif cmd in (DO, DONT, WILL, WONT):
                if i + 2 >= len(data):
                    self._pending_iac = data[i:]
                    break
                opt = data[i + 2]
                assert self._writer is not None
                if cmd == DO:
                    self._writer.write(bytes([IAC, WONT, opt]))
                elif cmd == WILL:
                    # Let the server echo and suppress go-ahead; refuse the rest.
                    reply = DO if opt in (ECHO, SGA) else DONT
                    self._writer.write(bytes([IAC, reply, opt]))
                i += 3
            elif cmd == SB:
                end = data.find(bytes([IAC, SE]), i)
                if end == -1:
                    self._pending_iac = data[i:]
                    break
                i = end + 2
            else:
                i += 2
        return bytes(out)

    async def _read_chunk(self) -> str:
        assert self._reader is not None
        while True:
            try:
                data = await self._reader.read(4096)
            except OSError as err:
                raise PduConnectionError(f"Telnet session to {self._host} lost: {err}") from err
            if not data:
                return ""
            text = self._strip_iac(data).decode("latin-1")
            if text:
                return text

    def write(self, text: str) -> None:
        assert self._writer is not None
        self._writer.write(text.encode("latin-1"))

    async def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._writer.wait_closed(), 3)
        self._reader = self._writer = None


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


class PduSession:
    """One logged-in CLI session."""

    def __init__(self, transport: _Transport, timeout: float) -> None:
        self._t = transport
        self._timeout = timeout
        self.banner_outlets: dict[int, Outlet] = {}

    @property
    def transport(self) -> _Transport:
        return self._t

    async def ping(self, timeout: float) -> None:
        """Check a held session is still alive with a harmless command.

        ``ver`` answers in ~0.1 s on a real AP7901; an empty line isn't reliably
        answered by every CLI, so a real command is used.
        """
        self._t.write("ver\r")
        raw = await self._t.read_until(PROMPT_RE, timeout)
        split_response(raw, "ver")

    async def wait_ready(self) -> None:
        """Wait for the first ``APC>`` prompt; a repeated login prompt means bad credentials."""
        pattern = re.compile(r"(?P<prompt>APC>\s*$)|(?P<login>(User\s*Name|Password)\s*:\s*$)", re.IGNORECASE)
        text, match = await self._t.read_until_match(pattern, self._timeout)
        if match.group("login"):
            raise PduAuthError("PDU did not accept the username/password")
        self.banner_outlets = parse_status(text.replace("\r", "\n").split("\n"))

    async def run(self, command: str) -> list[str]:
        """Run one command and return its output lines."""
        _LOGGER.debug("PDU >> %s", command)
        self._t.write(f"{command}\r")
        raw = await self._t.read_until(PROMPT_RE, self._timeout)
        _LOGGER.debug("PDU << %r", raw)
        return split_response(raw, command)

    async def logout(self) -> None:
        with contextlib.suppress(Exception):
            self._t.write("exit\r")
            await asyncio.sleep(0.2)


class ApcRackPdu:
    """High-level client.

    The AP79xx management card serves one console session at a time, and on
    2009-era cards an SSH login costs ~17 s of key exchange. Two modes:

    * default: each call logs in, runs its commands and logs out, so the console
      is free between polls;
    * ``keep_session``: the first call logs in and the session is held and reused,
      checked with an empty line before each use and re-opened if the card has
      dropped it. Nobody else can use the console meanwhile; ``release()`` hands
      it back for a while.
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        protocol: str = PROTOCOL_SSH,
        port: int | None = None,
        timeout: float = 20.0,
        keep_session: bool = False,
    ) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.protocol = protocol
        self.port = port or DEFAULT_PORTS[protocol]
        self.timeout = timeout
        self.info: PduInfo | None = None
        self._lock = asyncio.Lock()
        self._power_supported = True
        self._thresholds_supported = True
        self.keep_session = keep_session
        self._held: PduSession | None = None
        self._released_until = 0.0

    def same_connection(
        self, host: str, port: int | None, protocol: str, username: str, password: str
    ) -> bool:
        """True if this client was built for exactly these connection settings."""
        return (
            self.host == host
            and self.port == (port or DEFAULT_PORTS[protocol])
            and self.protocol == protocol
            and self.username == username
            and self.password == password
        )

    def _transport(self) -> _Transport:
        cls = SshTransport if self.protocol == PROTOCOL_SSH else TelnetTransport
        return cls(self.host, self.port, self.username, self.password, self.timeout)

    @property
    def holding_session(self) -> bool:
        """True while a logged-in session is being held open."""
        return self._held is not None

    @property
    def released(self) -> bool:
        """True while the console has been handed back (see ``release``)."""
        return time.monotonic() < self._released_until

    @property
    def released_for(self) -> float:
        """Seconds left until a held session may be re-opened."""
        return max(0.0, self._released_until - time.monotonic())

    async def _open(self) -> PduSession:
        transport = self._transport()
        await transport.open()
        sess = PduSession(transport, self.timeout)
        try:
            await sess.wait_ready()
        except BaseException:
            await transport.close()
            raise
        return sess

    @staticmethod
    async def _close(sess: PduSession, logout: bool = True) -> None:
        if logout:
            await sess.logout()
        await sess.transport.close()

    async def _drop_held(self, logout: bool = True) -> None:
        if (held := self._held) is not None:
            self._held = None
            _LOGGER.debug("Closing held session to %s", self.host)
            await self._close(held, logout)

    @contextlib.asynccontextmanager
    async def session(self) -> AsyncIterator[PduSession]:
        async with self._lock:
            persist = self.keep_session and not self.released
            sess: PduSession | None = None
            if self._held is not None:
                if persist:
                    try:
                        await self._held.ping(min(self.timeout, HELD_SESSION_PROBE_TIMEOUT))
                        sess = self._held
                        _LOGGER.debug("Reusing held session to %s", self.host)
                    except PduError as err:
                        _LOGGER.debug("Held session to %s is gone (%s); logging in again", self.host, err)
                        await self._drop_held(logout=False)
                else:
                    await self._drop_held()
            if sess is None:
                sess = await self._open()
            keep = False
            try:
                yield sess
            except PduCommandError:
                # The PDU answered Exxx; the session itself is fine.
                keep = persist
                raise
            except BaseException:
                keep = False
                raise
            else:
                keep = persist
            finally:
                if keep:
                    if self._held is not sess:
                        _LOGGER.debug("Keeping the session to %s open", self.host)
                    self._held = sess
                else:
                    if self._held is sess:
                        self._held = None
                    await self._close(sess)

    async def close(self) -> None:
        """Log out of a held session, if any."""
        async with self._lock:
            await self._drop_held()

    async def release(self, seconds: float) -> None:
        """Log out of a held session and don't hold one again for ``seconds``.

        Commands still work meanwhile; they log in and out each time.
        """
        async with self._lock:
            self._released_until = time.monotonic() + seconds
            await self._drop_held()

    async def get_info(self) -> PduInfo:
        async with self.session() as sess:
            self.info = parse_ver(await sess.run("ver"))
        return self.info

    async def _read_status(self, sess: PduSession, outlets: list[int] | None = None) -> dict[int, Outlet]:
        count = self.info.outlet_count if self.info else 8
        target = outlet_list(outlets or range(1, count + 1))
        return parse_status(await sess.run(f"status {target}"))

    async def poll(self, include_thresholds: bool = False) -> PduStatus:
        """Read outlets, current, power and (optionally) thresholds."""
        async with self.session() as sess:
            if self.info is None:
                self.info = parse_ver(await sess.run("ver"))
            status = PduStatus(outlets=await self._read_status(sess))
            try:
                status.current = parse_current(await sess.run("current"))
            except PduCommandError as err:
                if err.code not in UNSUPPORTED_CODES:
                    raise
            if self._power_supported:
                try:
                    status.apparent_power, status.real_power = parse_power(await sess.run("power"))
                except PduCommandError as err:
                    if err.code not in UNSUPPORTED_CODES:
                        raise
                    _LOGGER.debug("PDU %s does not support 'power'", self.host)
                    self._power_supported = False
            if include_thresholds and self._thresholds_supported:
                status.thresholds = await self._read_thresholds(sess)
        return status

    async def _read_thresholds(self, sess: PduSession) -> PduThresholds | None:
        result = PduThresholds()
        try:
            result.low_load = parse_first_number(await sess.run("lowloadwarning"))
            result.near_overload = parse_first_number(await sess.run("nearoverloadwarning"))
            result.overload = parse_first_number(await sess.run("overloadalarm"))
        except PduCommandError as err:
            if err.code not in UNSUPPORTED_CODES:
                raise
            self._thresholds_supported = False
            return None
        return result

    @property
    def power_supported(self) -> bool:
        return self._power_supported

    async def outlet_command(self, action: str, outlets: list[int]) -> dict[int, Outlet]:
        """Run ``on``/``off``/``reboot`` and return the fresh status of those outlets."""
        if action not in ("on", "off", "reboot"):
            raise ValueError(f"unknown action {action}")
        async with self.session() as sess:
            await sess.run(f"{action} {outlet_list(outlets)}")
            return await self._read_status(sess, outlets)

    async def outlet_delays(self, outlets: list[int] | None = None) -> dict[int, dict[str, int | None]]:
        """Read power-on delay, power-off delay and reboot duration (seconds; None = never)."""
        result: dict[int, dict[str, int | None]] = {}
        arg = f" {outlet_list(outlets)}" if outlets else ""
        async with self.session() as sess:
            for key, cmd in (
                ("power_on_delay", "powerondelay"),
                ("power_off_delay", "poweroffdelay"),
                ("reboot_duration", "rebootduration"),
            ):
                for line in await sess.run(cmd + arg):
                    if match := SECONDS_RE.match(line):
                        val = match.group(2)
                        result.setdefault(int(match.group(1)), {})[key] = (
                            None if val.lower() == "never" else int(val)
                        )
        return result

    async def rename_outlet(self, outlet: int, name: str) -> None:
        """Set an outlet's name on the PDU (max 23 printable ASCII chars)."""
        if not name or len(name) > 23 or not name.isascii():
            raise ValueError("Outlet names are 1-23 printable ASCII characters")
        escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        async with self.session() as sess:
            await sess.run(f'name {outlet} "{escaped}"')
