#!/usr/bin/env python3
"""Read-only Parallels Desktop CLI (/usr/local/bin/prlctl) inspection over SSH or locally."""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import subprocess
import sys
from pathlib import Path

from ssh_probe import DEFAULT_CONFIG, DEFAULT_KNOWN_HOSTS, load_config, run_ssh_command

PRLCTL = "/usr/local/bin/prlctl"

STATE_ACTIONS = {
    "running": "suspend",
    "stopped": "skip",
    "suspended": "skip",
    "paused": "investigate_suspend_from_paused",
    "suspending": "wait",
    "stopping": "wait",
    "starting": "wait",
    "pausing": "wait",
    "resuming": "wait",
}


async def inspect_ssh(cfg: dict, known_hosts: Path) -> dict:
    host = cfg["host"]
    port = int(cfg.get("port", 22))
    user = cfg["username"]
    pw = cfg["password"]

    ver_res = await run_ssh_command(host, port, user, pw, f"{PRLCTL} --version", known_hosts)
    if ver_res.get("status") != "PASS":
        return {"available": False, "error": ver_res}

    list_res = await run_ssh_command(host, port, user, pw, f"{PRLCTL} list -a -j", known_hosts)
    if list_res.get("status") != "PASS":
        return {"available": True, "version": ver_res["stdout"].strip(), "error": list_res}

    vms = json.loads(list_res["stdout"] or "[]")
    details = []
    for vm in vms:
        uuid = str(vm.get("uuid", ""))
        st_res = await run_ssh_command(host, port, user, pw, f"{PRLCTL} status {shlex.quote(uuid)}", known_hosts)
        state = str(vm.get("status", "")).lower()
        details.append(
            {
                "uuid": uuid,
                "name": vm.get("name"),
                "list_status": vm.get("status"),
                "status_exit": st_res.get("exit_status"),
                "status_output": (st_res.get("stdout") or "").strip(),
                "planned_action": STATE_ACTIONS.get(state, "abort_unknown_state"),
            }
        )
    return {"available": True, "path": PRLCTL, "version": ver_res["stdout"].strip(), "vm_count": len(details), "vms": details}


def inspect_local() -> dict:
    ver = subprocess.run([PRLCTL, "--version"], capture_output=True, text=True, timeout=15)
    lst = subprocess.run([PRLCTL, "list", "-a", "-j"], capture_output=True, text=True, timeout=15)
    if lst.returncode != 0:
        return {"available": True, "version": ver.stdout.strip(), "error": lst.stderr.strip()}
    vms = json.loads(lst.stdout or "[]")
    details = []
    for vm in vms:
        uuid = str(vm.get("uuid", ""))
        st = subprocess.run([PRLCTL, "status", uuid], capture_output=True, text=True, timeout=15)
        state = str(vm.get("status", "")).lower()
        details.append(
            {
                "uuid": uuid,
                "name": vm.get("name"),
                "list_status": vm.get("status"),
                "status_exit": st.returncode,
                "status_output": st.stdout.strip(),
                "planned_action": STATE_ACTIONS.get(state, "abort_unknown_state"),
            }
        )
    return {"available": True, "path": PRLCTL, "version": ver.stdout.strip(), "vm_count": len(details), "vms": details}


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect Parallels Desktop VMs via prlctl")
    parser.add_argument("--ssh", action="store_true", help="Inspect over SSH")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--known-hosts", type=Path, default=DEFAULT_KNOWN_HOSTS)
    args = parser.parse_args()

    res = asyncio.run(inspect_ssh(load_config(args.config), args.known_hosts)) if args.ssh else inspect_local()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 1 if "error" in res else 0


if __name__ == "__main__":
    raise SystemExit(main())
