"""A fake AP7901 scripting CLI served over SSH and Telnet, for tests.

The SSH server is restricted to the algorithms a real 2009 AP7901 card
(cryptlib) negotiates: diffie-hellman-group1-sha1, ssh-rsa, aes256-cbc,
hmac-sha1.
"""

from __future__ import annotations

import asyncio
import re

import asyncssh

USER, PASSWORD = "device", "apc"


class FakePduState:
    def __init__(self, outlets: int = 8) -> None:
        self.names = {n: f"Outlet {n}" for n in range(1, outlets + 1)}
        self.on = {n: True for n in self.names}
        self.pending: set[int] = set()
        self.current = 1.1
        # A real AP7901 on rpdu v3.9.3 answers 'power'; some models reply E101.
        self.power_supported = True
        self.busy = False
        self.commands: list[str] = []
        self.logins = 0
        self.closers: list = []

    def kick(self) -> None:
        """Drop every open session, like the card's idle auto-logoff."""
        for close in list(self.closers):
            close()
        self.closers.clear()

    def outlets(self, spec: str) -> list[int]:
        if spec.lower() == "all":
            return sorted(self.names)
        result: list[int] = []
        for part in spec.split(","):
            if "-" in part:
                a, b = part.split("-")
                result += range(int(a), int(b) + 1)
            else:
                result.append(int(part))
        for n in result:
            if n not in self.names:
                raise ValueError
        return result

    def banner(self) -> str:
        lines = [
            "",
            "American Power Conversion               Network Management Card AOS      v3.9.4",
            "(c) Copyright 2021 All Rights Reserved  Rack PDU APP                     v3.9.3",
            "",
            "Rack PDU AP7901 v3.9.3",
            "AOS v3.9.4",
            f"Outlets: {len(self.names)}",
            "Unit ID: RackPDU",
            "",
        ]
        lines += [f"{n}: {'ON' if self.on[n] else 'OFF'}    : {self.names[n]}" for n in self.names]
        return "\r\n".join(lines) + "\r\n\r\nAPC> "

    def handle(self, line: str) -> tuple[str, bool]:
        """Return (response text without prompt, close_session)."""
        self.commands.append(line)
        parts = line.strip().split(None, 1)
        if not parts:
            return "", False
        cmd, arg = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
        out: list[str]
        try:
            if cmd in ("exit", "logout", "quit", "bye", "logoff"):
                return "OK\r\nBye.", True
            if cmd == "ver":
                # Verbatim from a real AP7901 (AOS v3.9.4, rpdu v3.9.3).
                out = [
                    "OK",
                    "AOS v3.9.4",
                    "Switched Rack PDU v3.9.3",
                    "Model: AP7901",
                    f"Outlets: {len(self.names)}",
                    "Max Current: 20 A",
                    "Input Type: Single",
                ]
            elif cmd == "status":
                out = ["OK"]
                for n in self.outlets(arg):
                    word = ("ON" if self.on[n] else "OFF") + ("*" if n in self.pending else "")
                    out.append(f"{n}: {word:<4} : {self.names[n]}")
            elif cmd in ("on", "off", "reboot"):
                nums = self.outlets(arg)
                out = ["OK"]
                for n in nums:
                    if cmd == "on":
                        self.on[n] = True
                        out.append(f"{n}: {self.names[n]}: Outlet turned on.")
                    elif cmd == "off":
                        self.on[n] = False
                        out.append(f"{n}: {self.names[n]}: Outlet turned off.")
                    else:
                        self.on[n] = False
                        self.pending.add(n)
                        out.append(f"{n}: {self.names[n]}: Outlet rebooting.")
            elif cmd == "current":
                out = ["OK", f"Phase 1: {self.current}A"]
            elif cmd == "power":
                if not self.power_supported:
                    return "E101: Invalid Argument", False
                out = ["OK", "132 VA", "132 Watts"]
            elif cmd == "nearoverloadwarning":
                out = ["OK", "Near overload warning threshold for phase 1 is 12A."]
            elif cmd == "overloadalarm":
                out = ["OK", "Overload alarm threshold for phase 1 is 16A."]
            elif cmd == "lowloadwarning":
                out = ["OK", "Low load warning threshold for phase 1 is 0A."]
            elif cmd == "name":
                m = re.match(r'(\d+)\s+"((?:[^"\\]|\\.)*)"$', arg) or re.match(r"(\d+)\s+(\S+)$", arg)
                if not m:
                    return "E101: Invalid Argument", False
                n = int(m.group(1))
                self.names[n] = m.group(2).replace('\\"', '"').replace("\\\\", "\\")
                out = ["OK", f"{n}: Setting name to {self.names[n]}"]
            elif cmd == "rebootduration":
                out = ["OK"] + [f"{n}: {self.names[n]}: Reboot duration is 5 seconds." for n in self.names]
            elif cmd == "powerondelay":
                out = ["OK"] + [f"{n}: {self.names[n]}: Power on delay is 0 seconds." for n in self.names]
            elif cmd == "poweroffdelay":
                out = ["OK"] + [
                    f"{n}: {self.names[n]}: Power off delay is never seconds." for n in self.names
                ]
            else:
                return "E100: Command does not exist", False
        except ValueError, KeyError:
            return "E101: Invalid Argument", False
        # The real card indents every reply line by one space.
        return "\r\n".join(f" {line}" for line in out), False


# ---------------------------------------------------------------- SSH


class _SshServer(asyncssh.SSHServer):
    def __init__(self, state: FakePduState) -> None:
        self.state = state

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == USER and password == f"{PASSWORD} -c"


async def _cli_session(state: FakePduState, read, write, close) -> None:
    state.closers.append(close)
    write(state.banner())
    buf = ""
    while True:
        chunk = await read()
        if not chunk:
            break
        for ch in chunk:
            if ch in "\r\n":
                if not buf and ch == "\n":
                    continue
                write("\r\n")  # echo newline
                resp, done = state.handle(buf)
                buf = ""
                write((resp + "\r\n" if resp else "") + ("" if done else "\r\nAPC> "))
                if done:
                    close()
                    return
            else:
                buf += ch
                write(ch)  # echo


async def start_ssh(state: FakePduState, port: int = 0) -> tuple[asyncssh.SSHAcceptor, int]:
    key = asyncssh.generate_private_key("ssh-rsa", key_size=1024)

    async def handle(process: asyncssh.SSHServerProcess) -> None:
        state.logins += 1
        if state.busy:
            process.exit(1)
            return

        async def read() -> str:
            return await process.stdin.read(1024)

        await _cli_session(state, read, process.stdout.write, lambda: process.exit(0))

    server = await asyncssh.create_server(
        lambda: _SshServer(state),
        "127.0.0.1",
        port,
        server_host_keys=[key],
        process_factory=handle,
        kex_algs=["diffie-hellman-group1-sha1"],
        encryption_algs=["aes256-cbc"],
        mac_algs=["hmac-sha1"],
        signature_algs=["ssh-rsa"],
        encoding="latin-1",
    )
    return server, server.sockets[0].getsockname()[1]


# ---------------------------------------------------------------- Telnet


async def start_telnet(state: FakePduState, port: int = 0) -> tuple[asyncio.Server, int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def write(text: str) -> None:
            writer.write(text.encode("latin-1"))

        # Real cards open with negotiation: IAC WILL ECHO, IAC WILL SGA
        writer.write(bytes([255, 251, 1, 255, 251, 3]))

        async def read_line() -> str:
            data = b""
            while not data.endswith(b"\r") and not data.endswith(b"\n"):
                ch = await reader.read(1)
                if not ch:
                    return ""
                if ch == b"\xff":
                    await reader.read(2)  # swallow client's negotiation reply
                    continue
                data += ch
            return data.decode("latin-1").strip()

        for _attempt in range(3):
            write("\r\nUser Name : ")
            user = await read_line()
            write("\r\nPassword  : ")
            pw = await read_line()
            if user == USER and pw == f"{PASSWORD} -c":
                break
        else:
            writer.close()
            return
        state.logins += 1
        if state.busy:
            write("\r\nSomeone is currently logged in. Logged off, try again later.\r\n")
            writer.close()
            return

        async def read() -> str:
            data = await reader.read(1024)
            return data.decode("latin-1")

        await _cli_session(state, read, write, writer.close)

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    return server, server.sockets[0].getsockname()[1]
