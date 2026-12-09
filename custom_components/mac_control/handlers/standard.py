from __future__ import annotations

import asyncio
import json
import re
import shlex
import time

from ..const import (
    CLOSE_LAST_BUNDLE_IDS,
    LSAPPINFO_PATH,
    OSASCRIPT_PATH,
    PARALLELS_BUNDLE_ID,
    PGREP_PATH,
)
from ..exceptions import MacControlError, OperationTimeoutError, SSHCommandError, ValidationError
from ..models import validate_bundle_id
from . import BaseAppHandler, HandlerContext, HandlerResult


LSAPPINFO_ASN_RE = re.compile(r"^ASN:0x[0-9a-fA-F]+-0x[0-9a-fA-F]+-")


def remaining_time(deadline: float) -> float:
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise OperationTimeoutError("Total shutdown timeout exceeded")
    return rem


async def is_app_running(ctx: HandlerContext, bundle_id: str) -> bool:
    """Check if app is running via NSWorkspace and lsappinfo without launching it."""
    bid = validate_bundle_id(bundle_id)
    jxa = (
        'ObjC.import("AppKit");'
        f"const bid = {json.dumps(bid)};"
        "const apps = ObjC.unwrap($.NSWorkspace.sharedWorkspace.runningApplications);"
        "let found = false;"
        "for (let i = 0; i < apps.length; i++) {"
        "  const a = apps[i];"
        "  if (ObjC.unwrap(a.bundleIdentifier) === bid && !Boolean(a.terminated)) { found = true; break; }"
        "}"
        "JSON.stringify({running: found});"
    )
    ws_res = await ctx.ssh.run(
        f"{OSASCRIPT_PATH} -l JavaScript -",
        timeout=min(remaining_time(ctx.deadline), ctx.command_timeout),
        stdin_data=jxa,
    )
    try:
        data = json.loads(ws_res.stdout)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid NSWorkspace response for {bid}") from exc
    if not isinstance(data, dict) or type(data.get("running")) is not bool:
        raise ValidationError(f"Malformed NSWorkspace response for {bid}")
    if data["running"]:
        return True

    ls_res = await ctx.ssh.run(
        f"{LSAPPINFO_PATH} find bundleID={shlex.quote(bid)}",
        timeout=min(remaining_time(ctx.deadline), ctx.command_timeout),
        check=False,
    )
    if ls_res.exit_status != 0 or ls_res.stderr.strip():
        raise SSHCommandError(
            f"lsappinfo failed for {bid} with exit {ls_res.exit_status}",
            exit_status=ls_res.exit_status,
            stderr=ls_res.stderr.strip(),
        )
    ls_out = ls_res.stdout.strip()
    if ls_out:
        if LSAPPINFO_ASN_RE.match(ls_out):
            return True
        raise SSHCommandError(
            f"Unexpected lsappinfo output for {bid}: {ls_out}",
            exit_status=ls_res.exit_status,
        )

    if bid == PARALLELS_BUNDLE_ID:
        pg_res = await ctx.ssh.run(
            f"{PGREP_PATH} -f 'Parallels Desktop.app/Contents/MacOS/prl_client_app'",
            timeout=min(remaining_time(ctx.deadline), ctx.command_timeout),
            check=False,
        )
        if pg_res.exit_status == 0 and pg_res.stdout.strip():
            return True
        if pg_res.exit_status not in (0, 1):
            raise SSHCommandError(
                f"pgrep failed for {bid} with exit {pg_res.exit_status}",
                exit_status=pg_res.exit_status,
                stderr=pg_res.stderr.strip(),
            )

    return False


async def quit_app_gracefully(ctx: HandlerContext, bundle_id: str) -> HandlerResult:
    """Quit a running app via AppleScript with NSRunningApplication.terminate() fallback."""
    bid = validate_bundle_id(bundle_id)
    if not await is_app_running(ctx, bid):
        return HandlerResult(bundle_id=bid, closed=True, already_stopped=True)

    await ctx.on_mutating_command(f"quit_app:{bid}")
    script = f'if application id "{bid}" is running then tell application id "{bid}" to quit\n'
    await ctx.ssh.run(
        f"{OSASCRIPT_PATH} -",
        timeout=min(remaining_time(ctx.deadline), ctx.command_timeout),
        stdin_data=script,
    )

    poll_end = min(ctx.deadline, time.monotonic() + ctx.app_quit_timeout)
    while time.monotonic() < poll_end:
        if not await is_app_running(ctx, bid):
            return HandlerResult(bundle_id=bid, closed=True)
        await asyncio.sleep(min(0.5, max(0.05, remaining_time(ctx.deadline))))

    jxa_term = (
        'ObjC.import("AppKit");'
        f"const bid = {json.dumps(bid)};"
        "const apps = ObjC.unwrap($.NSWorkspace.sharedWorkspace.runningApplications);"
        "let matched = 0; let accepted = 0;"
        "for (let i = 0; i < apps.length; i++) {"
        "  const a = apps[i];"
        "  if (ObjC.unwrap(a.bundleIdentifier) === bid && !Boolean(a.terminated)) {"
        "    matched++;"
        "    if (Boolean(a.terminate)) accepted++;"
        "  }"
        "}"
        "JSON.stringify({matched: matched, accepted: accepted});"
    )
    term_res = await ctx.ssh.run(
        f"{OSASCRIPT_PATH} -l JavaScript -",
        timeout=min(remaining_time(ctx.deadline), ctx.command_timeout),
        stdin_data=jxa_term,
    )
    try:
        term_data = json.loads(term_res.stdout)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid terminate() response for {bid}") from exc
    if not isinstance(term_data, dict):
        raise ValidationError(f"Malformed terminate() response for {bid}")
    matched = term_data.get("matched")
    accepted = term_data.get("accepted")
    if type(matched) is not int or type(accepted) is not int or matched < 0 or accepted < 0 or accepted > matched:
        raise ValidationError(f"Invalid terminate() counters for {bid}: {term_data}")
    if matched > 0 and accepted == 0:
        raise SSHCommandError(f"NSRunningApplication.terminate() rejected for {bid}")
    if matched == 0 and await is_app_running(ctx, bid):
        raise SSHCommandError(f"NSRunningApplication.terminate() matched 0 processes while {bid} is still running")

    poll_end2 = min(ctx.deadline, time.monotonic() + min(ctx.app_quit_timeout, 15.0))
    while time.monotonic() < poll_end2:
        if not await is_app_running(ctx, bid):
            return HandlerResult(bundle_id=bid, closed=True)
        await asyncio.sleep(min(0.5, max(0.05, remaining_time(ctx.deadline))))

    raise MacControlError(f"Application {bid} did not close (possible unsaved document dialog or timeout)")


class StandardAppHandler(BaseAppHandler):
    """Default handler for regular macOS GUI applications."""

    priority = 20

    def matches(self, bundle_id: str) -> bool:
        return bundle_id != PARALLELS_BUNDLE_ID and bundle_id not in CLOSE_LAST_BUNDLE_IDS

    async def shutdown(self, ctx: HandlerContext, bundle_id: str) -> HandlerResult:
        return await quit_app_gracefully(ctx, bundle_id)


class SleepInhibitorHandler(BaseAppHandler):
    """Closes sleep-preventing apps (KeepingYouAwake, Amphetamine) last."""

    priority = 30

    def __init__(self, bundle_ids: frozenset[str] = CLOSE_LAST_BUNDLE_IDS) -> None:
        self._bundle_ids = bundle_ids

    def matches(self, bundle_id: str) -> bool:
        return bundle_id in self._bundle_ids

    async def shutdown(self, ctx: HandlerContext, bundle_id: str) -> HandlerResult:
        return await quit_app_gracefully(ctx, bundle_id)
