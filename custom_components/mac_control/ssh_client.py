from __future__ import annotations

import asyncio
import shlex
import time
from dataclasses import dataclass

import asyncssh

from .const import OSASCRIPT_PATH, PRLCTL_CANDIDATES
from .exceptions import (
    SSHAuthError,
    SSHCommandError,
    SSHHostKeyError,
    SSHNetworkError,
    SSHTimeoutError,
)
from .models import HostCapabilities, validate_host


@dataclass(slots=True)
class SSHCommandResult:
    exit_status: int
    stdout: str
    stderr: str


def _host_pattern(host: str, port: int) -> str:
    return host if port == 22 else f"[{host}]:{port}"


class MacSSHClient:
    """AsyncSSH client with strict host key verification and connection reuse."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        host_key_openssh: str,
        connect_timeout: float = 10.0,
    ) -> None:
        self._host = validate_host(host)
        self._port = int(port)
        self._username = username
        self._password = password
        self._host_key_openssh = host_key_openssh
        self._connect_timeout = connect_timeout
        self._conn: asyncssh.SSHClientConnection | None = None
        self._conn_lock = asyncio.Lock()

    @staticmethod
    async def fetch_host_key(host: str, port: int, timeout: float = 10.0) -> tuple[str, str]:
        """Fetch server public key in OpenSSH format and its SHA-256 fingerprint."""
        valid_host = validate_host(host)
        try:
            async with asyncio.timeout(timeout):
                key = await asyncssh.get_server_host_key(valid_host, port=port)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise SSHTimeoutError("Timed out fetching SSH host key") from exc
        except (OSError, asyncssh.Error) as exc:
            raise SSHNetworkError(f"Failed to fetch SSH host key: {exc}") from exc
        if key is None:
            raise SSHHostKeyError("SSH server did not provide a host key")
        pub = key.export_public_key("openssh").decode("ascii").strip()
        return pub, key.get_fingerprint()

    def _build_known_hosts(self) -> asyncssh.SSHKnownHosts:
        if not self._host_key_openssh:
            raise SSHHostKeyError("Trusted SSH host key is missing")
        line = f"{_host_pattern(self._host, self._port)} {self._host_key_openssh}\n"
        return asyncssh.import_known_hosts(line)

    async def _ensure_connected(self, deadline: float) -> asyncssh.SSHClientConnection:
        rem_lock = deadline - time.monotonic()
        if rem_lock <= 0:
            raise SSHTimeoutError("SSH timeout exhausted waiting for connection lock")
        try:
            async with asyncio.timeout(rem_lock):
                async with self._conn_lock:
                    if self._conn is not None and not self._conn.is_closed():
                        return self._conn
                    rem_conn = deadline - time.monotonic()
                    if rem_conn <= 0:
                        raise SSHTimeoutError("SSH timeout exhausted before connecting")
                    known_hosts = self._build_known_hosts()
                    eff_timeout = min(rem_conn, self._connect_timeout)
                    async with asyncio.timeout(eff_timeout):
                        self._conn = await asyncssh.connect(
                            self._host,
                            port=self._port,
                            username=self._username,
                            password=self._password,
                            known_hosts=known_hosts,
                            preferred_auth="password",
                        )
                        return self._conn
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise SSHTimeoutError("SSH connection timed out") from exc
        except asyncssh.PermissionDenied as exc:
            raise SSHAuthError("SSH authentication failed") from exc
        except asyncssh.HostKeyNotVerifiable as exc:
            raise SSHHostKeyError("SSH host key verification failed") from exc
        except (OSError, asyncssh.Error) as exc:
            raise SSHNetworkError(f"SSH connection error: {exc}") from exc

    async def run(
        self,
        command: str,
        timeout: float = 15.0,
        stdin_data: str | None = None,
        check: bool = True,
    ) -> SSHCommandResult:
        """Execute a remote command within a single combined timeout budget."""
        deadline = time.monotonic() + timeout
        conn = await self._ensure_connected(deadline=deadline)
        cmd_rem = deadline - time.monotonic()
        if cmd_rem <= 0:
            raise SSHTimeoutError("SSH timeout exhausted during connection")
        try:
            async with asyncio.timeout(cmd_rem):
                res = await conn.run(command, input=stdin_data, check=False)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise SSHTimeoutError(f"Remote command timed out after {timeout:.1f}s") from exc
        except asyncssh.ConnectionLost as exc:
            await self.close()
            raise SSHNetworkError("SSH connection lost during command execution") from exc
        except (OSError, asyncssh.Error) as exc:
            await self.close()
            raise SSHNetworkError(f"SSH execution error: {exc}") from exc

        result = SSHCommandResult(
            exit_status=res.exit_status if res.exit_status is not None else -1,
            stdout=res.stdout or "",
            stderr=res.stderr or "",
        )
        if check and result.exit_status != 0:
            raise SSHCommandError(
                f"Command exited with {result.exit_status}",
                exit_status=result.exit_status,
                stderr=result.stderr.strip(),
            )
        return result

    async def check_capabilities(self, timeout: float = 15.0) -> HostCapabilities:
        """Verify user session, osascript, and locate prlctl."""
        id_res = await self.run("/usr/bin/id -un && /usr/bin/uname -m", timeout=timeout)
        lines = [ln.strip() for ln in id_res.stdout.splitlines() if ln.strip()]
        username = lines[0] if lines else self._username
        arch = lines[1] if len(lines) > 1 else "unknown"

        osa_res = await self.run(f"/bin/test -x {shlex.quote(OSASCRIPT_PATH)}", timeout=timeout, check=False)
        if osa_res.exit_status != 0:
            raise SSHCommandError("osascript not found on target Mac", exit_status=osa_res.exit_status)

        prlctl_path: str | None = None
        for cand in PRLCTL_CANDIDATES:
            probe = await self.run(f"/bin/test -x {shlex.quote(cand)}", timeout=timeout, check=False)
            if probe.exit_status == 0:
                prlctl_path = cand
                break
        if prlctl_path is None:
            which_res = await self.run("command -v prlctl", timeout=timeout, check=False)
            if which_res.exit_status == 0 and which_res.stdout.strip():
                prlctl_path = which_res.stdout.strip().splitlines()[0]

        return HostCapabilities(
            username=username,
            arch=arch,
            osascript_available=True,
            prlctl_path=prlctl_path,
        )

    async def close(self) -> None:
        async with self._conn_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
