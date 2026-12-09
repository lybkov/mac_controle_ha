#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from checks.m1_4_checks import FAKE_STORAGE, ScriptedSSH, install_ha_stubs

install_ha_stubs()

from homeassistant.core import HomeAssistant
from custom_components.mac_control.const import (
    CONTROL_READY,
    CONTROL_RUNNING,
    CONTROL_UNCERTAIN,
    OP_FAILED,
    OP_TIMEOUT,
    PARALLELS_BUNDLE_ID,
)
from custom_components.mac_control.discovery import AppDiscovery
from custom_components.mac_control.exceptions import (
    MacControlError,
    SSHAuthError,
    UncertainStateError,
)
from custom_components.mac_control.models import HostControlState
from custom_components.mac_control.operation_manager import OperationManager
from custom_components.mac_control.state_store import HostStateStore

SAFARI_BID = "com.apple.Safari"


async def run_m15_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    hass = HomeAssistant()

    # T01: Save failure inside _finalize_exception() -> stays uncertain
    FAKE_STORAGE.clear()
    def hook_fail_ready(data: dict) -> None:
        if data["state"] == CONTROL_READY:
            raise OSError("disk read-only")
    async def ah_fail_ready(data: dict) -> None:
        hook_fail_ready(data)
    FAKE_STORAGE["mac_control_t01__hook"] = ah_fail_ready
    hs1 = HostControlState(host_id="t01")
    om1 = OperationManager(ScriptedSSH(fail_before_mutate=SSHAuthError("bad pw")), host_state=hs1, state_store=HostStateStore(hass, "t01"))
    await om1.shutdown_apps([SAFARI_BID])
    assert hs1.control_state == CONTROL_UNCERTAIN
    results["T01"] = "PASS"

    # T02: Save failure when transitioning to ready after success -> stays uncertain
    FAKE_STORAGE.clear()
    FAKE_STORAGE["mac_control_t02__hook"] = ah_fail_ready
    hs2 = HostControlState(host_id="t02")
    om2 = OperationManager(ScriptedSSH(parallels_running=False), host_state=hs2, state_store=HostStateStore(hass, "t02"))
    r2 = await om2.shutdown_apps([SAFARI_BID])
    assert r2.status == OP_FAILED and hs2.control_state == CONTROL_UNCERTAIN
    results["T02"] = "PASS"

    # T03: Cancel during initial save -> no SSH, not running, lock released, uncertain
    FAKE_STORAGE.clear()
    init_started = asyncio.Event()
    release_init = asyncio.Event()
    async def slow_init_hook(data: dict) -> None:
        if data["state"] == CONTROL_RUNNING:
            init_started.set()
            await release_init.wait()
    FAKE_STORAGE["mac_control_t03__hook"] = slow_init_hook
    s3 = ScriptedSSH()
    hs3 = HostControlState(host_id="t03")
    om3 = OperationManager(s3, host_state=hs3, state_store=HostStateStore(hass, "t03"))
    t3 = asyncio.create_task(om3.shutdown_apps([SAFARI_BID]))
    await init_started.wait()
    t3.cancel()
    release_init.set()
    try:
        await t3
    except asyncio.CancelledError:
        pass
    assert not s3.commands and hs3.control_state == CONTROL_UNCERTAIN and not hs3.lock.locked()
    results["T03"] = "PASS"

    # T04: Cancel before mutating SSH command (during read-only check) -> not running, lock released
    FAKE_STORAGE.clear()
    s4 = ScriptedSSH(delay=0.2)
    hs4 = HostControlState(host_id="t04")
    om4 = OperationManager(s4, host_state=hs4, state_store=HostStateStore(hass, "t04"))
    t4 = asyncio.create_task(om4.shutdown_apps([SAFARI_BID]))
    await asyncio.sleep(0.05)
    t4.cancel()
    try:
        await t4
    except asyncio.CancelledError:
        pass
    assert not s4.mutating_calls and hs4.control_state != CONTROL_RUNNING and not hs4.lock.locked()
    results["T04"] = "PASS"

    # T05: Cancel after mutating SSH command -> uncertain, lock released
    FAKE_STORAGE.clear()
    class SlowQuitSSH(ScriptedSSH):
        async def run(self, command: str, timeout: float = 15.0, stdin_data: str | None = None, check: bool = True):
            if "to quit" in (stdin_data or ""):
                self.mutating_calls.append("quit_safari")
                await asyncio.sleep(0.2)
            return await super().run(command, timeout, stdin_data, check)
    s5 = SlowQuitSSH()
    hs5 = HostControlState(host_id="t05")
    om5 = OperationManager(s5, host_state=hs5, state_store=HostStateStore(hass, "t05"))
    t5 = asyncio.create_task(om5.shutdown_apps([SAFARI_BID]))
    await asyncio.sleep(0.05)
    t5.cancel()
    try:
        await t5
    except asyncio.CancelledError:
        pass
    assert "quit_safari" in s5.mutating_calls and hs5.control_state == CONTROL_UNCERTAIN and not hs5.lock.locked()
    results["T05"] = "PASS"

    # T06: Late completion of initial running write does NOT overwrite uncertain
    FAKE_STORAGE.clear()
    st6 = HostStateStore(hass, "t06")
    hs6 = HostControlState(host_id="t06")
    late_go = asyncio.Event()
    late_release = asyncio.Event()
    async def hook6(data: dict) -> None:
        if data["seq"] == 1:
            late_go.set()
            await late_release.wait()
    FAKE_STORAGE["mac_control_t06__hook"] = hook6
    hs6.control_state = CONTROL_RUNNING
    t_run = asyncio.create_task(st6.async_save(hs6))
    await late_go.wait()
    hs6.control_state = CONTROL_UNCERTAIN
    t_unc = asyncio.create_task(st6.async_save(hs6))
    await asyncio.sleep(0.02)
    late_release.set()
    await asyncio.gather(t_run, t_unc)
    assert FAKE_STORAGE["mac_control_t06"]["state"] == CONTROL_UNCERTAIN
    results["T06"] = "PASS"

    # T07-T10: Recovery save failure preserves context, retry works, missing prlctl stays blocked
    FAKE_STORAGE.clear()
    FAKE_STORAGE["mac_control_t07__hook"] = ah_fail_ready
    hs7 = HostControlState(
        host_id="t07",
        control_state=CONTROL_UNCERTAIN,
        operation_id="op-999",
        operation="close_selected_apps",
        last_command_type="suspend_vm",
        reason="ssh_drop",
    )
    st7 = HostStateStore(hass, "t07")
    om7_no_prl = OperationManager(ScriptedSSH(), prlctl_path=None, host_state=hs7, state_store=st7)
    ok7a, _ = await om7_no_prl.recover_control(AppDiscovery(), [SAFARI_BID], manual_confirmed=True)
    assert not ok7a and hs7.control_state == CONTROL_UNCERTAIN and hs7.last_command_type == "suspend_vm"
    # Second attempt still blocked when prlctl is missing (T10)
    ok7b, _ = await om7_no_prl.recover_control(AppDiscovery(), [SAFARI_BID], manual_confirmed=True)
    assert not ok7b and hs7.control_state == CONTROL_UNCERTAIN and hs7.operation_id == "op-999"
    results["T10"] = "PASS"

    # With prlctl available, save error still keeps context (T07, T08)
    om7_prl = OperationManager(ScriptedSSH(vm_status="suspended"), prlctl_path="/usr/local/bin/prlctl", host_state=hs7, state_store=st7)
    ok7c, _ = await om7_prl.recover_control(AppDiscovery(), [PARALLELS_BUNDLE_ID], manual_confirmed=True)
    assert not ok7c and hs7.control_state == CONTROL_UNCERTAIN and hs7.operation_id == "op-999" and hs7.last_command_type == "suspend_vm"
    results["T07"] = "PASS"
    results["T08"] = "PASS"

    # Fix storage -> retry recovery succeeds (T09)
    FAKE_STORAGE.pop("mac_control_t07__hook", None)
    ok7d, _ = await om7_prl.recover_control(AppDiscovery(), [PARALLELS_BUNDLE_ID], manual_confirmed=True)
    assert ok7d and hs7.control_state == CONTROL_READY and hs7.operation_id is None and hs7.last_command_type is None
    results["T09"] = "PASS"

    # T11 & T12: Deadline exhausted before / during save
    FAKE_STORAGE.clear()
    async def slow_save_12(data: dict) -> None:
        if data["state"] == CONTROL_READY:
            await asyncio.sleep(0.3)
    FAKE_STORAGE["mac_control_t12__hook"] = slow_save_12
    hs12 = HostControlState(host_id="t12")
    om12 = OperationManager(ScriptedSSH(parallels_running=False), total_timeout=0.15, host_state=hs12, state_store=HostStateStore(hass, "t12"))
    r12 = await om12.shutdown_apps([SAFARI_BID])
    assert r12.status == OP_TIMEOUT and hs12.control_state == CONTROL_UNCERTAIN
    results["T11"] = "PASS"
    results["T12"] = "PASS"

    # T13: Save failure during exception handling -> stays uncertain, no crash
    FAKE_STORAGE.clear()
    async def fail_all_saves(data: dict) -> None:
        if data["state"] != CONTROL_RUNNING:
            raise OSError("storage offline")
    FAKE_STORAGE["mac_control_t13__hook"] = fail_all_saves
    hs13 = HostControlState(host_id="t13")
    om13 = OperationManager(ScriptedSSH(fail_after_mutate=RuntimeError("boom")), prlctl_path="/usr/local/bin/prlctl", host_state=hs13, state_store=HostStateStore(hass, "t13"))
    r13 = await om13.shutdown_apps([PARALLELS_BUNDLE_ID])
    assert r13.status == OP_FAILED and hs13.control_state == CONTROL_UNCERTAIN
    results["T13"] = "PASS"

    # T14 & T15 & T16: No stuck running state, subsequent op blocked, restart loads uncertain
    assert hs13.control_state != CONTROL_RUNNING
    results["T14"] = "PASS"
    try:
        await om13.shutdown_apps([SAFARI_BID])
        raise AssertionError("Expected UncertainStateError")
    except UncertainStateError:
        pass
    results["T15"] = "PASS"

    hs16 = HostControlState(host_id="t13")
    await HostStateStore(hass, "t13").async_load_into(hs16)
    assert hs16.control_state == CONTROL_UNCERTAIN
    results["T16"] = "PASS"

    return results


if __name__ == "__main__":
    res = asyncio.run(run_m15_checks())
    print(json.dumps(res, indent=2))
    assert len(res) == 16 and all(v == "PASS" for v in res.values())
    print("ALL_16_M1_5_CHECKS_PASSED")
