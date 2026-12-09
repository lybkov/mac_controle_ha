from __future__ import annotations

import asyncio
import json
import re
import shlex

from ..const import MIN_PARALLELS_RECHECK_DELAY, PARALLELS_BUNDLE_ID
from ..exceptions import OperationTimeoutError, ParallelsError, ValidationError
from ..models import (
    SAFE_VM_STATES,
    TRANSITIONAL_VM_STATES,
    VMInfo,
    validate_uuid,
    validate_vm_state,
)
from ..ssh_client import MacSSHClient
from . import BaseAppHandler, HandlerContext, HandlerResult
from .standard import is_app_running, quit_app_gracefully, remaining_time

PRLCTL_STATUS_RE = re.compile(
    r"^VM\s+\{?([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\}?\s+exist\s+([a-zA-Z]+)$"
)


def parse_vm_list_json(raw_stdout: str) -> list[VMInfo]:
    try:
        data = json.loads(raw_stdout)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid prlctl JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ValidationError("prlctl list output is not a JSON array")

    vms: list[VMInfo] = []
    for item in data:
        if not isinstance(item, dict):
            raise ValidationError("VM entry is not a JSON object")
        uuid = item.get("uuid")
        status = item.get("status")
        name = item.get("name")
        if not all(isinstance(v, str) and v for v in (uuid, name)):
            raise ValidationError(f"Missing required VM fields: {item}")
        validate_uuid(uuid)
        valid_status = validate_vm_state(status)
        vms.append(VMInfo(uuid=uuid, name=name, status=valid_status))
    return vms


def parse_vm_status_output(raw_stdout: str, uuid: str) -> str:
    out = raw_stdout.strip()
    m = PRLCTL_STATUS_RE.match(out)
    if not m:
        raise ParallelsError(f"Unexpected prlctl status output for {uuid}: {out!r}")
    returned_uuid = m.group(1).lower()
    expected_uuid = uuid.strip("{}").lower()
    if returned_uuid != expected_uuid:
        raise ParallelsError(f"Mismatched UUID in prlctl status for {uuid}: {out!r}")
    try:
        return validate_vm_state(m.group(2))
    except ValidationError as exc:
        raise ParallelsError(f"Invalid prlctl status state for {uuid}: {out!r}") from exc


async def fetch_vms(ssh: MacSSHClient, prlctl_path: str, timeout: float) -> list[VMInfo]:
    res = await ssh.run(f"{shlex.quote(prlctl_path)} list -a -j", timeout=timeout)
    return parse_vm_list_json(res.stdout)


class ParallelsHandler(BaseAppHandler):
    """Safely suspends all running Parallels VMs and verifies closure."""

    priority = 10

    def matches(self, bundle_id: str) -> bool:
        return bundle_id == PARALLELS_BUNDLE_ID

    async def shutdown(self, ctx: HandlerContext, bundle_id: str) -> HandlerResult:
        if not ctx.prlctl_path:
            raise ParallelsError("prlctl CLI path is not configured or unavailable")
        prlctl = shlex.quote(ctx.prlctl_path)

        suspended_names: list[str] = []
        clean_passes = 0

        while True:
            vms = await fetch_vms(ctx.ssh, ctx.prlctl_path, min(remaining_time(ctx.deadline), ctx.command_timeout))
            if not vms:
                if clean_passes >= 1:
                    break
                clean_passes += 1
                continue

            pending = False
            for vm in vms:
                if vm.status in SAFE_VM_STATES:
                    continue
                clean_passes = 0
                if vm.status == "running":
                    pending = True
                    await ctx.on_mutating_command("suspend_vm")
                    await ctx.ssh.run(
                        f"{prlctl} suspend {shlex.quote(vm.uuid)}",
                        timeout=remaining_time(ctx.deadline),
                    )
                    await self._wait_until_state(ctx, vm.uuid, SAFE_VM_STATES)
                    if vm.name not in suspended_names:
                        suspended_names.append(vm.name)
                elif vm.status in TRANSITIONAL_VM_STATES:
                    pending = True
                    await self._wait_until_state(ctx, vm.uuid, SAFE_VM_STATES)
                    if vm.name not in suspended_names:
                        suspended_names.append(vm.name)
                else:
                    raise ParallelsError(f"Unsupported VM state '{vm.status}' for {vm.name} ({vm.uuid})")

            if not pending:
                if clean_passes >= 1:
                    break
                clean_passes += 1

        await ctx.on_mutating_command("quit_parallels")
        quit_res = await quit_app_gracefully(ctx, PARALLELS_BUNDLE_ID)

        recheck_delay = max(float(MIN_PARALLELS_RECHECK_DELAY), float(ctx.parallels_recheck_delay))
        if remaining_time(ctx.deadline) <= recheck_delay:
            raise OperationTimeoutError("Insufficient remaining time for mandatory Parallels re-check")
        await asyncio.sleep(recheck_delay)

        if await is_app_running(ctx, PARALLELS_BUNDLE_ID):
            raise ParallelsError("Parallels Desktop is running after 10s re-check")

        vms_after = await fetch_vms(ctx.ssh, ctx.prlctl_path, min(remaining_time(ctx.deadline), ctx.command_timeout))
        unsafe = [f"{v.name} ({v.status})" for v in vms_after if v.status not in SAFE_VM_STATES]
        if unsafe:
            raise ParallelsError(f"VMs not in safe state after Parallels quit: {', '.join(unsafe)}")

        return HandlerResult(
            bundle_id=PARALLELS_BUNDLE_ID,
            closed=True,
            already_stopped=quit_res.already_stopped,
            suspended_vms=suspended_names,
        )

    async def _wait_until_state(self, ctx: HandlerContext, uuid: str, targets: frozenset[str]) -> str:
        prlctl = shlex.quote(ctx.prlctl_path or "")
        while True:
            st_res = await ctx.ssh.run(
                f"{prlctl} status {shlex.quote(uuid)}",
                timeout=min(remaining_time(ctx.deadline), ctx.command_timeout),
            )
            cur = parse_vm_status_output(st_res.stdout, uuid)
            if cur in targets:
                return cur
            if cur not in TRANSITIONAL_VM_STATES and cur != "running":
                raise ParallelsError(f"Unexpected VM state '{cur}' while waiting for {uuid}")
            await asyncio.sleep(min(1.5, max(0.1, remaining_time(ctx.deadline))))
