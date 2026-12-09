#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import time
import types
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FAKE_STORAGE: dict[str, dict] = {}
ISSUES: set[str] = set()


class FakeStore:
    def __init__(self, hass: object, version: int, key: str) -> None:
        self.key = key

    async def async_load(self):
        return FAKE_STORAGE.get(self.key)

    async def async_save(self, data: dict) -> None:
        hook = FAKE_STORAGE.get(f"{self.key}__hook")
        if callable(hook):
            await hook(data)
        FAKE_STORAGE[self.key] = dict(data)

    async def async_remove(self) -> None:
        FAKE_STORAGE.pop(self.key, None)


def install_ha_stubs() -> None:
    ha_mod = types.ModuleType("homeassistant")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_core = types.ModuleType("homeassistant.core")
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_def = types.ModuleType("homeassistant.data_entry_flow")
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_storage = types.ModuleType("homeassistant.helpers.storage")
    ha_ir = types.ModuleType("homeassistant.helpers.issue_registry")
    ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")
    ha_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_ep = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_rep = types.ModuleType("homeassistant.components.repairs")
    ha_btn = types.ModuleType("homeassistant.components.button")
    ha_sen = types.ModuleType("homeassistant.components.sensor")
    ha_bsen = types.ModuleType("homeassistant.components.binary_sensor")

    class FakeConfigEntry:
        def __init__(self, entry_id: str, unique_id: str, data: dict, options: dict, version: int = 2) -> None:
            self.entry_id = entry_id
            self.unique_id = unique_id
            self.data = dict(data)
            self.options = dict(options)
            self.version = version

        def async_on_unload(self, cb: object) -> None:
            pass

        def add_update_listener(self, fn: object) -> object:
            return fn

    class FakeHass:
        def __init__(self) -> None:
            self.data: dict = {}
            self.config = types.SimpleNamespace(language="ru")
            self.config_entries = types.SimpleNamespace(
                async_forward_entry_setups=AsyncMock(return_value=True),
                async_unload_platforms=AsyncMock(return_value=True),
            )

    class FakeDUC:
        def __init__(self, hass: object, logger: object, name: str, update_interval: object) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.data = None

        def __class_getitem__(cls, item: object):
            return cls

        async def async_config_entry_first_refresh(self) -> None:
            self.data = await self._async_update_data()

        async def async_request_refresh(self) -> None:
            self.data = await self._async_update_data()

        def async_set_updated_data(self, data: object) -> None:
            self.data = data

    ha_ce.ConfigEntry = FakeConfigEntry
    ha_core.HomeAssistant = FakeHass
    ha_exc.HomeAssistantError = RuntimeError
    ha_def.FlowResult = dict
    ha_storage.Store = FakeStore
    ha_ir.IssueSeverity = types.SimpleNamespace(WARNING="warning")
    ha_ir.async_create_issue = lambda h, d, iid, **kw: ISSUES.add(iid)
    ha_ir.async_delete_issue = lambda h, d, iid: ISSUES.discard(iid)
    ha_uc.DataUpdateCoordinator = FakeDUC
    ha_dr.DeviceInfo = dict
    ha_ep.AddEntitiesCallback = object
    ha_rep.RepairsFlow = object
    ha_btn.ButtonEntity = object
    ha_sen.SensorEntity = object
    ha_bsen.BinarySensorEntity = object
    ha_bsen.BinarySensorDeviceClass = types.SimpleNamespace(CONNECTIVITY="connectivity", RUNNING="running", PROBLEM="problem")

    for n, m in [
        ("homeassistant", ha_mod),
        ("homeassistant.config_entries", ha_ce),
        ("homeassistant.core", ha_core),
        ("homeassistant.exceptions", ha_exc),
        ("homeassistant.data_entry_flow", ha_def),
        ("homeassistant.helpers", ha_helpers),
        ("homeassistant.helpers.storage", ha_storage),
        ("homeassistant.helpers.issue_registry", ha_ir),
        ("homeassistant.helpers.update_coordinator", ha_uc),
        ("homeassistant.helpers.device_registry", ha_dr),
        ("homeassistant.helpers.entity_platform", ha_ep),
        ("homeassistant.components", ha_comp),
        ("homeassistant.components.repairs", ha_rep),
        ("homeassistant.components.button", ha_btn),
        ("homeassistant.components.sensor", ha_sen),
        ("homeassistant.components.binary_sensor", ha_bsen),
    ]:
        sys.modules[n] = m


install_ha_stubs()

import custom_components.mac_control as mc_init
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from custom_components.mac_control.const import (
    CONTROL_READY,
    CONTROL_RECOVERING,
    CONTROL_UNCERTAIN,
    KEEPING_YOU_AWAKE_BUNDLE_ID,
    OP_TIMEOUT,
    OP_UNAVAILABLE,
    PARALLELS_BUNDLE_ID,
)
from custom_components.mac_control.coordinator import MacControlCoordinator
from custom_components.mac_control.discovery import AppDiscovery
from custom_components.mac_control.exceptions import (
    MacControlError,
    SSHAuthError,
    SSHHostKeyError,
    SSHNetworkError,
    UncertainStateError,
)
from custom_components.mac_control.models import HostControlState
from custom_components.mac_control.operation_manager import OperationManager
from custom_components.mac_control.ssh_client import SSHCommandResult
from custom_components.mac_control.state_store import HostStateStore

U1 = "591cf88d-c8da-48c1-9244-bd239fe3ac7e"
SAFARI_BID = "com.apple.Safari"


class ScriptedSSH:
    def __init__(
        self,
        vm_status: str = "running",
        vm_list_override: str | None = None,
        parallels_running: bool = True,
        fail_before_mutate: Exception | None = None,
        fail_after_mutate: Exception | None = None,
        fail_suspend: Exception | None = None,
        parallels_reopen: bool = False,
        delay: float = 0.0,
    ) -> None:
        self.vm_status = vm_status
        self.vm_list_override = vm_list_override
        self.parallels_running = parallels_running
        self.safari_running = True
        self.kya_running = True
        self.fail_before_mutate = fail_before_mutate
        self.fail_after_mutate = fail_after_mutate
        self.fail_suspend = fail_suspend
        self.parallels_reopen = parallels_reopen
        self.delay = delay
        self.commands: list[str] = []
        self.mutating_calls: list[str] = []

    async def run(self, command: str, timeout: float = 15.0, stdin_data: str | None = None, check: bool = True) -> SSHCommandResult:
        if self.delay:
            await asyncio.sleep(self.delay)
        self.commands.append(command)

        if self.fail_before_mutate is not None:
            raise self.fail_before_mutate

        if "URLForApplicationWithBundleIdentifier" in (stdin_data or ""):
            return SSHCommandResult(
                0,
                json.dumps(
                    {
                        "states": {
                            PARALLELS_BUNDLE_ID: "running" if self.parallels_running else "stopped",
                            SAFARI_BID: "running" if self.safari_running else "stopped",
                            KEEPING_YOU_AWAKE_BUNDLE_ID: "running" if self.kya_running else "stopped",
                        }
                    }
                ),
                "",
            )

        if "list -a -j" in command:
            if self.vm_list_override is not None:
                return SSHCommandResult(0, self.vm_list_override, "")
            return SSHCommandResult(0, json.dumps([{"uuid": U1, "name": "Windows 11", "status": self.vm_status}]), "")

        if "suspend" in command:
            self.mutating_calls.append("suspend")
            if self.fail_suspend is not None:
                raise self.fail_suspend
            self.vm_status = "suspended"
            if self.fail_after_mutate is not None:
                raise self.fail_after_mutate
            return SSHCommandResult(0, "", "")

        if "status" in command and "prlctl" in command:
            return SSHCommandResult(0, f"VM {{{U1}}} exist {self.vm_status}", "")

        if "to quit" in (stdin_data or ""):
            if PARALLELS_BUNDLE_ID in stdin_data:
                self.mutating_calls.append("quit_parallels")
                if not self.parallels_reopen:
                    self.parallels_running = False
            elif SAFARI_BID in stdin_data:
                self.mutating_calls.append("quit_safari")
                self.safari_running = False
            elif KEEPING_YOU_AWAKE_BUNDLE_ID in stdin_data:
                self.mutating_calls.append("quit_kya")
                self.kya_running = False
            if self.fail_after_mutate is not None:
                raise self.fail_after_mutate
            return SSHCommandResult(0, "", "")

        if "JSON.stringify({running:" in (stdin_data or ""):
            if PARALLELS_BUNDLE_ID in stdin_data:
                return SSHCommandResult(0, json.dumps({"running": self.parallels_running}), "")
            if SAFARI_BID in stdin_data:
                return SSHCommandResult(0, json.dumps({"running": self.safari_running}), "")
            if KEEPING_YOU_AWAKE_BUNDLE_ID in stdin_data:
                return SSHCommandResult(0, json.dumps({"running": self.kya_running}), "")

        if "lsappinfo" in command:
            return SSHCommandResult(0, "", "")
        if "pgrep" in command:
            return SSHCommandResult(1, "", "")
        return SSHCommandResult(0, "", "")

    async def close(self) -> None:
        pass


async def run_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    hass = HomeAssistant()

    # T01: Safe failure before mutating command -> ready
    FAKE_STORAGE.clear()
    hs1 = HostControlState(host_id="t01")
    st1 = HostStateStore(hass, "t01")
    s1 = ScriptedSSH(fail_before_mutate=SSHAuthError("bad pw"))
    om1 = OperationManager(s1, host_state=hs1, state_store=st1)
    r1 = await om1.shutdown_apps([SAFARI_BID])
    assert r1.status == OP_UNAVAILABLE and hs1.control_state == CONTROL_READY and not s1.mutating_calls
    results["T01"] = "PASS"

    # T02-T06: Exceptions after mutating command -> uncertain
    for tid, exc in [
        ("T02", SSHNetworkError("lost")),
        ("T03", SSHAuthError("auth lost")),
        ("T04", SSHHostKeyError("key changed")),
        ("T05", MacControlError("mac err")),
        ("T06", RuntimeError("unexpected")),
    ]:
        FAKE_STORAGE.clear()
        hs = HostControlState(host_id=tid)
        st = HostStateStore(hass, tid)
        ssh = ScriptedSSH(fail_after_mutate=exc)
        om = OperationManager(ssh, prlctl_path="/usr/local/bin/prlctl", host_state=hs, state_store=st)
        await om.shutdown_apps([PARALLELS_BUNDLE_ID, KEEPING_YOU_AWAKE_BUNDLE_ID])
        assert hs.control_state == CONTROL_UNCERTAIN, f"{tid}: got {hs.control_state}"
        assert FAKE_STORAGE[f"mac_control_{tid}"]["state"] == CONTROL_UNCERTAIN
        assert "quit_kya" not in ssh.mutating_calls
        results[tid] = "PASS"

    # T07-T10: Polling doesn't unlock; unconfirmed recovery rejected; manual confirm succeeds/fails
    FAKE_STORAGE.clear()
    ISSUES.clear()
    hs7 = HostControlState(host_id="t07")
    st7 = HostStateStore(hass, "t07")
    s7_bad = ScriptedSSH(fail_after_mutate=SSHNetworkError("drop"))
    om7 = OperationManager(s7_bad, prlctl_path="/usr/local/bin/prlctl", host_state=hs7, state_store=st7)
    await om7.shutdown_apps([PARALLELS_BUNDLE_ID])
    assert hs7.control_state == CONTROL_UNCERTAIN

    s7_ok = ScriptedSSH(vm_status="running", parallels_running=True)
    om7_poll = OperationManager(s7_ok, prlctl_path="/usr/local/bin/prlctl", host_state=hs7, state_store=st7)
    entry7 = ConfigEntry("e7", "t07", {"host": "192.168.1.76", "username": "u", "password": "p", "host_key": "k", "prlctl_path": "/usr/local/bin/prlctl"}, {"selected_apps": [PARALLELS_BUNDLE_ID]})
    coord7 = MacControlCoordinator(hass, entry7, "Mac", s7_ok, AppDiscovery(), om7_poll, [PARALLELS_BUNDLE_ID], "/usr/local/bin/prlctl", 30, 15)
    await coord7.async_config_entry_first_refresh()
    assert hs7.control_state == CONTROL_UNCERTAIN
    results["T07"] = "PASS"

    ok_no, _ = await coord7.async_recover_control(manual_confirmed=False)
    assert not ok_no and hs7.control_state == CONTROL_UNCERTAIN and "uncertain_e7" in ISSUES
    results["T08"] = "PASS"

    s7_trans = ScriptedSSH(vm_status="suspending", parallels_running=True)
    coord7.operation_manager = OperationManager(s7_trans, prlctl_path="/usr/local/bin/prlctl", host_state=hs7, state_store=st7)
    ok_tr, _ = await coord7.async_recover_control(manual_confirmed=True)
    assert not ok_tr and hs7.control_state == CONTROL_UNCERTAIN
    results["T10"] = "PASS"

    coord7.operation_manager = om7_poll
    ok_yes, _ = await coord7.async_recover_control(manual_confirmed=True)
    assert ok_yes and hs7.control_state == CONTROL_READY and "uncertain_e7" not in ISSUES
    assert not s7_ok.mutating_calls
    results["T09"] = "PASS"

    # T11-T13: Delete entry while uncertain preserves lock; re-add & IP change still blocked
    FAKE_STORAGE.clear()
    FAKE_STORAGE["mac_control_uid123"] = {"host_id": "uid123", "state": CONTROL_UNCERTAIN, "last_command_type": "suspend_vm", "reason": "drop", "seq": 1}
    entry_del = ConfigEntry("e11", "uid123", {"host": "192.168.1.76", "username": "u", "password": "p", "host_key": "k"}, {})
    await mc_init.async_remove_entry(hass, entry_del)
    assert "mac_control_uid123" in FAKE_STORAGE
    results["T11"] = "PASS"

    hs_readd = HostControlState(host_id="uid123")
    await HostStateStore(hass, "uid123").async_load_into(hs_readd)
    assert hs_readd.control_state == CONTROL_UNCERTAIN
    results["T12"] = "PASS"

    entry_new_ip = ConfigEntry("e13", "uid123", {"host": "10.0.0.50", "username": "u2", "password": "p2", "host_key": "k"}, {})
    hs_ip, st_ip = mc_init._get_host_bundle(hass, entry_new_ip)
    await st_ip.async_load_into(hs_ip)
    assert hs_ip.control_state == CONTROL_UNCERTAIN
    results["T13"] = "PASS"

    # T14-T16: Missing prlctl after suspend, valid empty VM list, unknown VM state
    hs14 = HostControlState(host_id="t14", control_state=CONTROL_UNCERTAIN, last_command_type="suspend_vm")
    om14 = OperationManager(ScriptedSSH(), prlctl_path=None, host_state=hs14, state_store=HostStateStore(hass, "t14"))
    ok14, _ = await om14.recover_control(AppDiscovery(), [SAFARI_BID], manual_confirmed=True)
    assert not ok14 and hs14.control_state == CONTROL_UNCERTAIN
    results["T14"] = "PASS"

    hs15 = HostControlState(host_id="t15", control_state=CONTROL_UNCERTAIN, last_command_type="suspend_vm")
    om15 = OperationManager(ScriptedSSH(vm_list_override="[]"), prlctl_path="/usr/local/bin/prlctl", host_state=hs15, state_store=HostStateStore(hass, "t15"))
    ok15, _ = await om15.recover_control(AppDiscovery(), [SAFARI_BID], manual_confirmed=True)
    assert ok15 and hs15.control_state == CONTROL_READY
    results["T15"] = "PASS"

    hs16 = HostControlState(host_id="t16", control_state=CONTROL_UNCERTAIN)
    om16 = OperationManager(ScriptedSSH(vm_list_override=json.dumps([{"uuid": U1, "name": "W", "status": "corrupted"}])), prlctl_path="/usr/local/bin/prlctl", host_state=hs16, state_store=HostStateStore(hass, "t16"))
    ok16, _ = await om16.recover_control(AppDiscovery(), [SAFARI_BID], manual_confirmed=True)
    assert not ok16 and hs16.control_state == CONTROL_UNCERTAIN
    results["T16"] = "PASS"

    # T17-T18: Cancel recovery & restart during recovery
    hs17 = HostControlState(host_id="t17", control_state=CONTROL_UNCERTAIN, reason="prev_drop")
    om17 = OperationManager(ScriptedSSH(delay=0.2), prlctl_path="/usr/local/bin/prlctl", host_state=hs17, state_store=HostStateStore(hass, "t17"))
    t_rec = asyncio.create_task(om17.recover_control(AppDiscovery(), [SAFARI_BID], manual_confirmed=True))
    await asyncio.sleep(0.05)
    t_rec.cancel()
    try:
        await t_rec
    except asyncio.CancelledError:
        pass
    assert hs17.control_state == CONTROL_UNCERTAIN and not hs17.lock.locked()
    results["T17"] = "PASS"

    FAKE_STORAGE["mac_control_t18"] = {"host_id": "t18", "state": CONTROL_RECOVERING, "seq": 2}
    hs18 = HostControlState(host_id="t18")
    await HostStateStore(hass, "t18").async_load_into(hs18)
    assert hs18.control_state == CONTROL_UNCERTAIN
    results["T18"] = "PASS"

    # T19-T21: Save timeouts & late stale write guard
    FAKE_STORAGE.clear()
    async def slow_save(_data):
        await asyncio.sleep(0.3)
    FAKE_STORAGE["mac_control_t19__hook"] = slow_save
    s19 = ScriptedSSH()
    hs19 = HostControlState(host_id="t19")
    om19 = OperationManager(s19, total_timeout=0.1, host_state=hs19, state_store=HostStateStore(hass, "t19"))
    try:
        await om19.shutdown_apps([SAFARI_BID])
        raise AssertionError("Expected MacControlError")
    except MacControlError:
        pass
    assert not s19.mutating_calls and hs19.control_state == CONTROL_UNCERTAIN
    results["T19"] = "PASS"

    FAKE_STORAGE.clear()
    calls_20 = 0
    async def fail_final_save(data):
        nonlocal calls_20
        calls_20 += 1
        if data["state"] == CONTROL_READY:
            await asyncio.sleep(0.3)
    FAKE_STORAGE["mac_control_t20__hook"] = fail_final_save
    s20 = ScriptedSSH(parallels_running=False)
    hs20 = HostControlState(host_id="t20")
    om20 = OperationManager(s20, total_timeout=0.15, host_state=hs20, state_store=HostStateStore(hass, "t20"))
    r20 = await om20.shutdown_apps([SAFARI_BID])
    assert r20.status == OP_TIMEOUT and hs20.control_state == CONTROL_UNCERTAIN
    results["T20"] = "PASS"

    FAKE_STORAGE.clear()
    st21 = HostStateStore(hass, "t21")
    hs21 = HostControlState(host_id="t21")
    late_started = asyncio.Event()
    release_late = asyncio.Event()
    async def race_hook(data):
        if data["seq"] == 1:
            late_started.set()
            await release_late.wait()
    FAKE_STORAGE["mac_control_t21__hook"] = race_hook
    hs21.control_state = CONTROL_READY
    t_late = asyncio.create_task(st21.async_save(hs21))
    await late_started.wait()
    hs21.control_state = CONTROL_UNCERTAIN
    t_second = asyncio.create_task(st21.async_save(hs21))
    await asyncio.sleep(0.02)
    release_late.set()
    await asyncio.gather(t_late, t_second)
    assert FAKE_STORAGE["mac_control_t21"]["state"] == CONTROL_UNCERTAIN
    results["T21"] = "PASS"

    # T22: Total deadline enforced
    s22 = ScriptedSSH(delay=0.2)
    om22 = OperationManager(s22, total_timeout=0.15, host_state=HostControlState(host_id="t22"), state_store=HostStateStore(hass, "t22"))
    t0 = time.monotonic()
    r22 = await om22.shutdown_apps([SAFARI_BID])
    assert r22.status == OP_TIMEOUT and time.monotonic() - t0 < 1.0
    results["T22"] = "PASS"

    # T23: Multi-Mac independence
    hs_m1 = HostControlState(host_id="m1", control_state=CONTROL_UNCERTAIN)
    hs_m2 = HostControlState(host_id="m2", control_state=CONTROL_READY)
    om_m1 = OperationManager(ScriptedSSH(), host_state=hs_m1, state_store=HostStateStore(hass, "m1"))
    om_m2 = OperationManager(ScriptedSSH(), host_state=hs_m2, state_store=HostStateStore(hass, "m2"))
    try:
        await om_m1.shutdown_apps([SAFARI_BID])
        raise AssertionError("Expected UncertainStateError for Mac1")
    except UncertainStateError:
        pass
    r_m2 = await om_m2.shutdown_apps([SAFARI_BID])
    assert r_m2.status == "success"
    results["T23"] = "PASS"

    # T24: Full successful scenario (Parallels -> 10s check -> Safari -> KYA)
    s24 = ScriptedSSH(vm_status="running", parallels_running=True)
    om24 = OperationManager(s24, prlctl_path="/usr/local/bin/prlctl", total_timeout=30.0, host_state=HostControlState(host_id="t24"), state_store=HostStateStore(hass, "t24"))
    r24 = await om24.shutdown_apps([KEEPING_YOU_AWAKE_BUNDLE_ID, SAFARI_BID, PARALLELS_BUNDLE_ID])
    assert r24.status == "success"
    assert s24.mutating_calls == ["suspend", "quit_parallels", "quit_safari", "quit_kya"]
    results["T24"] = "PASS"

    # T25 & T26: Suspend error & Parallels error block Safari & KYA
    s25 = ScriptedSSH(vm_status="running", fail_suspend=MacControlError("suspend err"))
    om25 = OperationManager(s25, prlctl_path="/usr/local/bin/prlctl", host_state=HostControlState(host_id="t25"), state_store=HostStateStore(hass, "t25"))
    r25 = await om25.shutdown_apps([PARALLELS_BUNDLE_ID, SAFARI_BID, KEEPING_YOU_AWAKE_BUNDLE_ID])
    assert r25.status != "success" and "quit_safari" not in s25.mutating_calls and "quit_kya" not in s25.mutating_calls
    results["T25"] = "PASS"

    s26 = ScriptedSSH(vm_status="suspended", parallels_running=True, parallels_reopen=True)
    om26 = OperationManager(s26, prlctl_path="/usr/local/bin/prlctl", app_quit_timeout=0.1, total_timeout=25.0, host_state=HostControlState(host_id="t26"), state_store=HostStateStore(hass, "t26"))
    r26 = await om26.shutdown_apps([PARALLELS_BUNDLE_ID, SAFARI_BID, KEEPING_YOU_AWAKE_BUNDLE_ID])
    assert r26.status != "success" and "quit_kya" not in s26.mutating_calls
    results["T26"] = "PASS"

    return results


if __name__ == "__main__":
    res = asyncio.run(run_checks())
    print(json.dumps(res, indent=2))
    assert len(res) == 26 and all(v == "PASS" for v in res.values())
    print("ALL_26_M1_4_CHECKS_PASSED")
