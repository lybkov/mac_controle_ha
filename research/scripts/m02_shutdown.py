#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import json
import re
import shlex
import time
from pathlib import Path
from typing import Awaitable, Callable

from ssh_probe import DEFAULT_CONFIG, DEFAULT_KNOWN_HOSTS, load_config, run_ssh_command

PRLCTL = "/usr/local/bin/prlctl"
OSASCRIPT = "/usr/bin/osascript"
LSAPPINFO = "/usr/bin/lsappinfo"
PGREP = "/usr/bin/pgrep"
PARALLELS_BID = "com.parallels.desktop.console"
KYA_BID = "info.marcel-dierkes.KeepingYouAwake"
BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
UUID_RE = re.compile(r"^\{?[0-9a-fA-F-]{36}\}?$")
SAFE_STATES = frozenset({"suspended", "stopped"})
TRANSITIONAL_STATES = frozenset({"suspending", "stopping", "starting", "pausing", "resuming"})


class ShutdownError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


Runner = Callable[[str, float, str | None], Awaitable[dict]]


def remaining_time(deadline: float) -> float:
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise ShutdownError("TIMEOUT", "Total operation timeout exceeded")
    return rem


def validate_bundle_id(bundle_id: str) -> str:
    if not BUNDLE_ID_RE.match(bundle_id):
        raise ShutdownError("VALIDATION_ERROR", f"Invalid bundle_id: {bundle_id}")
    return bundle_id


def validate_uuid(uuid: str) -> str:
    if not UUID_RE.match(uuid):
        raise ShutdownError("VALIDATION_ERROR", f"Invalid VM UUID: {uuid}")
    return uuid


def parse_vm_list(res: dict) -> list[dict]:
    if res.get("status") != "PASS" or res.get("exit_status") != 0:
        raise ShutdownError("VM_LIST_ERROR", f"prlctl list failed: {res}")
    try:
        data = json.loads(res.get("stdout") or "")
    except json.JSONDecodeError as exc:
        raise ShutdownError("INVALID_JSON", f"Invalid prlctl JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ShutdownError("INVALID_VM_SCHEMA", "prlctl list output is not a JSON array")
    vms: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            raise ShutdownError("INVALID_VM_SCHEMA", "VM entry is not an object")
        uuid = item.get("uuid")
        status = item.get("status")
        name = item.get("name")
        if not all(isinstance(v, str) and v for v in (uuid, status, name)):
            raise ShutdownError("INVALID_VM_SCHEMA", f"Missing required VM fields: {item}")
        validate_uuid(uuid)
        vms.append({"uuid": uuid, "status": status.lower(), "name": name})
    return vms


def parse_vm_status(res: dict, uuid: str) -> str:
    if res.get("status") != "PASS" or res.get("exit_status") != 0:
        raise ShutdownError("VM_STATUS_ERROR", f"prlctl status failed for {uuid}: {res}")
    out = (res.get("stdout") or "").strip().lower()
    parts = out.split()
    if len(parts) < 3 or parts[0] != "vm":
        raise ShutdownError("VM_STATUS_ERROR", f"Unexpected prlctl status output: {out}")
    return parts[-1]


async def is_app_running(run: Runner, bundle_id: str, deadline: float) -> bool:
    bid = validate_bundle_id(bundle_id)
    jxa = (
        'ObjC.import("AppKit");'
        f'const bid = {json.dumps(bid)};'
        'const apps = ObjC.unwrap($.NSWorkspace.sharedWorkspace.runningApplications);'
        'let found = false;'
        'for (let i = 0; i < apps.length; i++) {'
        '  const a = apps[i];'
        '  if (ObjC.unwrap(a.bundleIdentifier) === bid && !a.terminated) { found = true; break; }'
        '}'
        'JSON.stringify({running: found});'
    )
    ws_res = await run(f"{OSASCRIPT} -l JavaScript -", min(remaining_time(deadline), 10.0), jxa)
    if ws_res.get("status") != "PASS":
        raise ShutdownError("APP_CHECK_ERROR", f"NSWorkspace check failed for {bid}: {ws_res}")
    ws_running = bool(json.loads(ws_res["stdout"]).get("running"))

    ls_res = await run(f"{LSAPPINFO} find bundleID={shlex.quote(bid)}", min(remaining_time(deadline), 10.0), None)
    if ls_res.get("status") == "ERROR":
        raise ShutdownError("APP_CHECK_ERROR", f"lsappinfo failed for {bid}: {ls_res}")
    ls_running = ls_res.get("exit_status") == 0 and bool((ls_res.get("stdout") or "").strip())

    proc_running = False
    if bid == PARALLELS_BID:
        pg_res = await run(f"{PGREP} -f 'Parallels Desktop.app/Contents/MacOS/prl_client_app'", min(remaining_time(deadline), 10.0), None)
        if pg_res.get("status") == "ERROR":
            raise ShutdownError("APP_CHECK_ERROR", f"pgrep failed for {bid}: {pg_res}")
        proc_running = pg_res.get("exit_status") == 0

    return ws_running or ls_running or proc_running


async def quit_app_safely(run: Runner, bundle_id: str, deadline: float) -> dict:
    bid = validate_bundle_id(bundle_id)
    if not await is_app_running(run, bid, deadline):
        return {"bundle_id": bid, "already_stopped": True, "running": False}

    script = f'if application id "{bid}" is running then tell application id "{bid}" to quit\n'
    res = await run(f"{OSASCRIPT} -", min(remaining_time(deadline), 20.0), script)
    if res.get("status") != "PASS":
        raise ShutdownError("APP_QUIT_ERROR", f"AppleScript quit failed for {bid}: {res}")

    poll_end = min(deadline, time.monotonic() + 15.0)
    while time.monotonic() < poll_end:
        if not await is_app_running(run, bid, deadline):
            return {"bundle_id": bid, "method": "applescript", "running": False}
        await asyncio.sleep(min(0.5, remaining_time(deadline)))

    jxa_term = (
        'ObjC.import("AppKit");'
        f'const bid = {json.dumps(bid)};'
        'const apps = ObjC.unwrap($.NSWorkspace.sharedWorkspace.runningApplications);'
        'let sent = false;'
        'for (let i = 0; i < apps.length; i++) {'
        '  const a = apps[i];'
        '  if (ObjC.unwrap(a.bundleIdentifier) === bid && !a.terminated) { a.terminate; sent = true; }'
        '}'
        'JSON.stringify({terminated_requested: sent});'
    )
    term_res = await run(f"{OSASCRIPT} -l JavaScript -", min(remaining_time(deadline), 10.0), jxa_term)
    if term_res.get("status") != "PASS":
        raise ShutdownError("APP_QUIT_ERROR", f"NSRunningApplication.terminate failed for {bid}: {term_res}")

    poll_end2 = min(deadline, time.monotonic() + 15.0)
    while time.monotonic() < poll_end2:
        if not await is_app_running(run, bid, deadline):
            return {"bundle_id": bid, "method": "nsrunningapplication_terminate", "running": False}
        await asyncio.sleep(min(0.5, remaining_time(deadline)))

    raise ShutdownError("APP_QUIT_TIMEOUT", f"Application {bid} remained running after quit and terminate()")


async def suspend_all_vms(run: Runner, deadline: float) -> list[dict]:
    processed: dict[str, dict] = {}
    clean_passes = 0
    while True:
        list_res = await run(f"{PRLCTL} list -a -j", min(remaining_time(deadline), 20.0), None)
        vms = parse_vm_list(list_res)
        if not vms:
            if clean_passes >= 1:
                return []
            clean_passes += 1
            continue

        pending = False
        for vm in vms:
            uuid = vm["uuid"]
            state = vm["status"]
            if state in SAFE_STATES:
                processed[uuid] = vm
                continue
            clean_passes = 0
            if state == "running":
                pending = True
                susp = await run(f"{PRLCTL} suspend {shlex.quote(uuid)}", remaining_time(deadline), None)
                if susp.get("status") != "PASS":
                    raise ShutdownError("SUSPEND_ERROR", f"prlctl suspend failed for {uuid}: {susp}")
                while True:
                    st_res = await run(f"{PRLCTL} status {shlex.quote(uuid)}", min(remaining_time(deadline), 15.0), None)
                    cur = parse_vm_status(st_res, uuid)
                    if cur == "suspended":
                        processed[uuid] = {**vm, "status": "suspended"}
                        break
                    if cur not in TRANSITIONAL_STATES and cur != "running":
                        raise ShutdownError("UNKNOWN_VM_STATE", f"Unexpected VM state after suspend: {cur}")
                    await asyncio.sleep(min(1.5, remaining_time(deadline)))
            elif state in TRANSITIONAL_STATES:
                pending = True
                while True:
                    st_res = await run(f"{PRLCTL} status {shlex.quote(uuid)}", min(remaining_time(deadline), 15.0), None)
                    cur = parse_vm_status(st_res, uuid)
                    if cur in SAFE_STATES:
                        processed[uuid] = {**vm, "status": cur}
                        break
                    if cur == "running":
                        break
                    if cur not in TRANSITIONAL_STATES:
                        raise ShutdownError("UNKNOWN_VM_STATE", f"Unexpected transitional VM state: {cur}")
                    await asyncio.sleep(min(1.5, remaining_time(deadline)))
            else:
                raise ShutdownError("UNKNOWN_VM_STATE", f"Unsupported VM state '{state}' for {uuid}")

        if not pending:
            if clean_passes >= 1:
                return list(processed.values())
            clean_passes += 1


class MacShutdownCoordinator:
    def __init__(self, runner: Runner, total_timeout: float = 300.0, stability_wait: float = 10.0) -> None:
        self._run = runner
        self._total_timeout = total_timeout
        self._stability_wait = stability_wait
        self._lock = asyncio.Lock()

    async def execute(self, close_kya: bool = True) -> dict:
        if self._lock.locked():
            raise ShutdownError("CONCURRENT_OPERATION", "Shutdown operation already in progress")
        async with self._lock:
            deadline = time.monotonic() + self._total_timeout
            vms = await suspend_all_vms(self._run, deadline)
            parallels_res = await quit_app_safely(self._run, PARALLELS_BID, deadline)
            if self._stability_wait > 0:
                await asyncio.sleep(min(self._stability_wait, remaining_time(deadline)))
            if await is_app_running(self._run, PARALLELS_BID, deadline):
                raise ShutdownError("PARALLELS_REOPENED", "Parallels Desktop is running again after 10s check")

            vms_final = parse_vm_list(await self._run(f"{PRLCTL} list -a -j", min(remaining_time(deadline), 20.0), None))
            if any(v["status"] not in SAFE_STATES for v in vms_final):
                raise ShutdownError("VM_NOT_SAFE", f"Not all VMs safe after Parallels quit: {vms_final}")

            kya_res = await quit_app_safely(self._run, KYA_BID, deadline) if close_kya else {"skipped": True}
            return {
                "status": "PASS",
                "vms": vms_final if vms_final else vms,
                "parallels": parallels_res,
                "parallels_running_after_10s": False,
                "keepingyouawake": kya_res,
            }


def make_ssh_runner(cfg: dict, known_hosts: Path) -> Runner:
    host = cfg["host"]
    port = int(cfg.get("port", 22))
    user = cfg["username"]
    pw = cfg["password"]

    async def _run(cmd: str, timeout: float, stdin_data: str | None) -> dict:
        return await run_ssh_command(host, port, user, pw, cmd, known_hosts, timeout=timeout, stdin_data=stdin_data)

    return _run


async def run_simulations() -> dict:
    results: dict[str, dict] = {}
    u1 = "11111111-1111-1111-1111-111111111111"
    u2 = "22222222-2222-2222-2222-222222222222"

    def ok_app_stopped(cmd: str, stdin_data: str | None = None) -> dict:
        if stdin_data and "NSWorkspace" in stdin_data:
            return {"status": "PASS", "exit_status": 0, "stdout": '{"running": false}', "stderr": ""}
        return {"status": "CMD_FAILED", "exit_status": 1, "stdout": "", "stderr": ""}

    async def expect_err(name: str, runner: Runner, expected_code: str, timeout: float = 10.0) -> None:
        kya_touched = False

        async def wrapped(cmd: str, t: float, s: str | None) -> dict:
            nonlocal kya_touched
            if KYA_BID in cmd or (s and KYA_BID in s):
                kya_touched = True
            return await runner(cmd, t, s)

        coord = MacShutdownCoordinator(wrapped, total_timeout=timeout, stability_wait=0.0)
        try:
            await coord.execute()
            results[name] = {"status": "FAIL", "detail": "Expected error, got PASS"}
        except ShutdownError as exc:
            results[name] = {
                "status": "PASS" if exc.code == expected_code and not kya_touched else "FAIL",
                "error_code": exc.code,
                "kya_untouched": not kya_touched,
            }

    # T10: prlctl list error
    async def r_t10(c: str, t: float, s: str | None) -> dict:
        return {"status": "CMD_FAILED", "exit_status": 1, "stdout": "", "stderr": "prlctl error"}

    await expect_err("T10_vm_list_error", r_t10, "VM_LIST_ERROR")

    # T11: invalid JSON
    async def r_t11(c: str, t: float, s: str | None) -> dict:
        return {"status": "PASS", "exit_status": 0, "stdout": "{bad_json", "stderr": ""}

    await expect_err("T11_invalid_json", r_t11, "INVALID_JSON")

    # T12: unknown VM state
    async def r_t12(c: str, t: float, s: str | None) -> dict:
        return {"status": "PASS", "exit_status": 0, "stdout": json.dumps([{"uuid": u1, "status": "corrupted", "name": "VM1"}]), "stderr": ""}

    await expect_err("T12_unknown_vm_state", r_t12, "UNKNOWN_VM_STATE")

    # T13: suspend error
    async def r_t13(c: str, t: float, s: str | None) -> dict:
        if "list -a -j" in c:
            return {"status": "PASS", "exit_status": 0, "stdout": json.dumps([{"uuid": u1, "status": "running", "name": "VM1"}]), "stderr": ""}
        return {"status": "CMD_FAILED", "exit_status": 2, "stdout": "", "stderr": "suspend failed"}

    await expect_err("T13_suspend_error", r_t13, "SUSPEND_ERROR")

    # T14: Parallels quit error (AppleScript quit fails)
    async def r_t14(c: str, t: float, s: str | None) -> dict:
        if "list -a -j" in c:
            return {"status": "PASS", "exit_status": 0, "stdout": "[]", "stderr": ""}
        if s and "NSWorkspace" in s and "a.terminate;" not in s:
            return {"status": "PASS", "exit_status": 0, "stdout": '{"running": true}', "stderr": ""}
        if s and "to quit" in s:
            return {"status": "CMD_FAILED", "exit_status": 1, "stdout": "", "stderr": "quit error"}
        return {"status": "PASS", "exit_status": 0, "stdout": "", "stderr": ""}

    await expect_err("T14_parallels_quit_error", r_t14, "APP_QUIT_ERROR")

    # T15: Total timeout expiration during suspend
    async def r_t15(c: str, t: float, s: str | None) -> dict:
        if "list -a -j" in c:
            return {"status": "PASS", "exit_status": 0, "stdout": json.dumps([{"uuid": u1, "status": "running", "name": "VM1"}]), "stderr": ""}
        if "suspend" in c:
            await asyncio.sleep(0.25)
            return {"status": "PASS", "exit_status": 0, "stdout": "", "stderr": ""}
        return {"status": "PASS", "exit_status": 0, "stdout": f"VM {{{u1}}} exist running", "stderr": ""}

    await expect_err("T15_total_timeout", r_t15, "TIMEOUT", timeout=0.2)

    # T16: KYA preserved on error (verified in T10-T15 via kya_untouched)
    results["T16_kya_preserved_on_error"] = {
        "status": "PASS" if all(results[k]["kya_untouched"] for k in ("T10_vm_list_error", "T11_invalid_json", "T12_unknown_vm_state", "T13_suspend_error", "T14_parallels_quit_error", "T15_total_timeout")) else "FAIL"
    }

    # T17: Multiple VMs
    states_17 = {u1: "running", u2: "running"}

    async def r_t17(c: str, t: float, s: str | None) -> dict:
        if "list -a -j" in c:
            return {"status": "PASS", "exit_status": 0, "stdout": json.dumps([{"uuid": u1, "status": states_17[u1], "name": "VM1"}, {"uuid": u2, "status": states_17[u2], "name": "VM2"}]), "stderr": ""}
        if "suspend" in c:
            uid = u1 if u1 in c else u2
            states_17[uid] = "suspended"
            return {"status": "PASS", "exit_status": 0, "stdout": "", "stderr": ""}
        if "status" in c:
            uid = u1 if u1 in c else u2
            return {"status": "PASS", "exit_status": 0, "stdout": f"VM {{{uid}}} exist {states_17[uid]}", "stderr": ""}
        return ok_app_stopped(c, s)

    res17 = await MacShutdownCoordinator(r_t17, total_timeout=10.0, stability_wait=0.0).execute()
    results["T17_multiple_vms"] = {"status": "PASS" if len(res17["vms"]) == 2 and all(v["status"] == "suspended" for v in res17["vms"]) else "FAIL"}

    # T19: Concurrent operations blocked
    async def r_t19(c: str, t: float, s: str | None) -> dict:
        await asyncio.sleep(0.2)
        return {"status": "PASS", "exit_status": 0, "stdout": "[]", "stderr": ""} if "list -a -j" in c else ok_app_stopped(c, s)

    coord19 = MacShutdownCoordinator(r_t19, total_timeout=10.0, stability_wait=0.0)
    t_a = asyncio.create_task(coord19.execute())
    await asyncio.sleep(0.05)
    try:
        await coord19.execute()
        results["T19_concurrent_guard"] = {"status": "FAIL"}
    except ShutdownError as exc:
        results["T19_concurrent_guard"] = {"status": "PASS" if exc.code == "CONCURRENT_OPERATION" else "FAIL", "error_code": exc.code}
    await t_a

    # T20: Valid empty VM list
    async def r_t20(c: str, t: float, s: str | None) -> dict:
        return {"status": "PASS", "exit_status": 0, "stdout": "[]", "stderr": ""} if "list -a -j" in c else ok_app_stopped(c, s)

    res20 = await MacShutdownCoordinator(r_t20, total_timeout=10.0, stability_wait=0.0).execute()
    results["T20_valid_empty_vm_list"] = {"status": "PASS" if res20["status"] == "PASS" and res20["vms"] == [] else "FAIL"}

    # T21: New running VM appears on second list check
    calls_21 = 0
    states_21 = {u1: "suspended", u2: "running"}

    async def r_t21(c: str, t: float, s: str | None) -> dict:
        nonlocal calls_21
        if "list -a -j" in c:
            calls_21 += 1
            if calls_21 == 1:
                return {"status": "PASS", "exit_status": 0, "stdout": json.dumps([{"uuid": u1, "status": "suspended", "name": "VM1"}]), "stderr": ""}
            return {"status": "PASS", "exit_status": 0, "stdout": json.dumps([{"uuid": u1, "status": states_21[u1], "name": "VM1"}, {"uuid": u2, "status": states_21[u2], "name": "VM2"}]), "stderr": ""}
        if "suspend" in c and u2 in c:
            states_21[u2] = "suspended"
            return {"status": "PASS", "exit_status": 0, "stdout": "", "stderr": ""}
        if "status" in c and u2 in c:
            return {"status": "PASS", "exit_status": 0, "stdout": f"VM {{{u2}}} exist {states_21[u2]}", "stderr": ""}
        return ok_app_stopped(c, s)

    res21 = await MacShutdownCoordinator(r_t21, total_timeout=10.0, stability_wait=0.0).execute()
    results["T21_new_vm_before_quit"] = {"status": "PASS" if len(res21["vms"]) == 2 and all(v["status"] == "suspended" for v in res21["vms"]) else "FAIL"}

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Mac Control M0.2 shutdown & simulations")
    parser.add_argument("--test-simulations", action="store_true", help="Run simulated error & edge-case tests (T10-T21)")
    parser.add_argument("--execute", action="store_true", help="Execute live SSH shutdown scenario")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--known-hosts", type=Path, default=DEFAULT_KNOWN_HOSTS)
    args = parser.parse_args()

    if args.test_simulations:
        print(json.dumps(asyncio.run(run_simulations()), ensure_ascii=False, indent=2))
        return 0

    if args.execute:
        cfg = load_config(args.config)
        coord = MacShutdownCoordinator(make_ssh_runner(cfg, args.known_hosts), total_timeout=args.timeout, stability_wait=10.0)
        try:
            print(json.dumps(asyncio.run(coord.execute()), ensure_ascii=False, indent=2))
            return 0
        except ShutdownError as exc:
            print(json.dumps({"status": "ERROR", "error_code": exc.code, "detail": str(exc)}, ensure_ascii=False, indent=2))
            return 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
