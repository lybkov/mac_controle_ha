#!/usr/bin/env python3
"""AsyncSSH research probe for Mac Control M0.1.

Fixes F01, F07 (no known_hosts=None), F09 (exit code checks), F10 (error classification).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import asyncssh

DEFAULT_CONFIG = Path("mac_test_config.json")
DEFAULT_KNOWN_HOSTS = Path("research/.known_hosts")


def load_config(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"Config not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


async def trust_host_key(
    host: str,
    port: int,
    known_hosts_path: Path,
    timeout: float = 5.0,
    confirm_fingerprint: str | None = None,
) -> dict:
    """Verify or trust server host key (TOFU). Never auto-overwrites an existing key."""
    async with asyncio.timeout(timeout):
        key = await asyncssh.get_server_host_key(host, port=port)
    if key is None:
        raise asyncssh.HostKeyNotVerifiable("Server did not provide a host key")
    fp = key.get_fingerprint()
    host_pattern = host if port == 22 else f"[{host}]:{port}"
    pub_line = f"{host_pattern} {key.export_public_key('openssh').decode('ascii').strip()}"

    existing_lines = known_hosts_path.read_text(encoding="utf-8").splitlines() if known_hosts_path.is_file() else []
    matching = [ln for ln in existing_lines if ln.startswith(f"{host_pattern} ")]
    if matching:
        if matching[0].strip() == pub_line:
            return {"status": "ALREADY_TRUSTED", "fingerprint_sha256": fp}
        raise asyncssh.HostKeyNotVerifiable(f"Host key changed for {host_pattern} (got {fp}); refusing to overwrite")

    if confirm_fingerprint is None:
        ans = input(f"Trust SSH host key for {host_pattern} ({fp})? [y/N]: ").strip().lower()
        if ans not in {"y", "yes"}:
            raise asyncssh.HostKeyNotVerifiable("User declined host key")
    elif confirm_fingerprint != fp:
        raise asyncssh.HostKeyNotVerifiable(f"Fingerprint mismatch: expected {confirm_fingerprint}, got {fp}")

    known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines.append(pub_line)
    known_hosts_path.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
    return {"status": "TRUSTED_NEW", "fingerprint_sha256": fp}


def classify_error(exc: Exception) -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "TIMEOUT_ERROR"
    if isinstance(exc, asyncssh.PermissionDenied):
        return "AUTH_ERROR"
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        return "HOST_KEY_ERROR"
    if isinstance(exc, (OSError, asyncssh.Error)):
        return "NETWORK_ERROR"
    return "UNKNOWN_ERROR"


async def run_ssh_command(
    host: str,
    port: int,
    username: str,
    password: str,
    command: str,
    known_hosts_path: Path,
    timeout: float = 10.0,
    stdin_data: str | None = None,
) -> dict:
    """Connect with strict known_hosts verification and run a command."""
    if not known_hosts_path.is_file():
        return {"status": "ERROR", "error_class": "HOST_KEY_ERROR", "detail": "known_hosts file missing; run --trust-host first"}

    try:
        async with asyncio.timeout(timeout):
            async with asyncssh.connect(
                host,
                port=port,
                username=username,
                password=password,
                known_hosts=str(known_hosts_path),
                preferred_auth="password",
            ) as conn:
                host_key = conn.get_server_host_key()
                res = await conn.run(command, input=stdin_data, check=False)
                return {
                    "status": "PASS" if res.exit_status == 0 else "CMD_FAILED",
                    "fingerprint_sha256": host_key.get_fingerprint() if host_key else None,
                    "exit_status": res.exit_status,
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                }
    except Exception as exc:
        return {
            "status": "ERROR",
            "error_class": classify_error(exc),
            "error_type": type(exc).__name__,
            "detail": str(exc),
        }


async def run_safe_suite(cfg: dict, known_hosts_path: Path) -> dict:
    """Run safe non-mutating SSH checks: T04 (TOFU), T01 (auth), T02 (bad pw), T03 (timeout), T24 (reconnect)."""
    host = cfg["host"]
    port = int(cfg.get("port", 22))
    user = cfg["username"]
    pw = cfg["password"]

    results: dict[str, dict] = {}

    # T04: Verify already-trusted host key (no re-prompt, no auto-overwrite)
    t04_res = await trust_host_key(host, port, known_hosts_path)
    results["T04_tofu"] = {"status": "PASS", **t04_res}

    # T01: Valid login & command execution (without root/sudo)
    t01 = await run_ssh_command(host, port, user, pw, "/usr/bin/id -un && /usr/bin/uname -m", known_hosts_path)
    results["T01_auth"] = t01

    # T02: Wrong password -> AUTH_ERROR
    t02 = await run_ssh_command(host, port, user, "__wrong_password_m01__", "/usr/bin/id -un", known_hosts_path)
    results["T02_bad_password"] = {
        **t02,
        "status": "PASS" if t02.get("error_class") == "AUTH_ERROR" else "FAIL",
    }

    # T03: Unreachable host -> TIMEOUT_ERROR
    t03 = await run_ssh_command("192.0.2.1", 22, user, pw, "/usr/bin/id -un", known_hosts_path, timeout=2.0)
    results["T03_unreachable"] = {
        **t03,
        "status": "PASS" if t03.get("error_class") == "TIMEOUT_ERROR" else "FAIL",
    }

    # T24: Reconnect after closing previous connection
    t24 = await run_ssh_command(host, port, user, pw, "/bin/echo RECONNECTED", known_hosts_path)
    results["T24_reconnect"] = t24

    # T04_bad_key: Verify mismatched host key is rejected
    bad_kh = known_hosts_path.with_name(".known_hosts_bad_test")
    host_pattern = host if port == 22 else f"[{host}]:{port}"
    bad_kh.write_text(f"{host_pattern} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n", encoding="utf-8")
    try:
        t04_reject = await run_ssh_command(host, port, user, pw, "/usr/bin/id -un", bad_kh)
    finally:
        bad_kh.unlink(missing_ok=True)
    results["T04_reject_mismatch"] = {
        **t04_reject,
        "status": "PASS" if t04_reject.get("error_class") == "HOST_KEY_ERROR" else "FAIL",
    }

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Mac Control M0.1 AsyncSSH probe")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--known-hosts", type=Path, default=DEFAULT_KNOWN_HOSTS)
    parser.add_argument("--suite", action="store_true", help="Run safe SSH test suite (T01-T04, T24)")
    parser.add_argument("--command", default="", help="Run a single remote command via SSH")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()

    cfg = load_config(args.config)
    if not cfg.get("password"):
        print("Error: password is empty in mac_test_config.json", file=sys.stderr)
        return 2

    if args.suite:
        res = asyncio.run(run_safe_suite(cfg, args.known_hosts))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command:
        res = asyncio.run(
            run_ssh_command(
                cfg["host"],
                int(cfg.get("port", 22)),
                cfg["username"],
                cfg["password"],
                args.command,
                args.known_hosts,
                timeout=args.timeout,
            )
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "PASS" else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
