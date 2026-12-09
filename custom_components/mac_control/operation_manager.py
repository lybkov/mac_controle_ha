from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
import uuid

from .const import (
    APP_STATE_UNKNOWN,
    CONTROL_READY,
    CONTROL_RECOVERING,
    CONTROL_RUNNING,
    CONTROL_UNCERTAIN,
    MIN_PARALLELS_RECHECK_DELAY,
    OP_FAILED,
    OP_PARTIAL_SUCCESS,
    OP_SUCCESS,
    OP_TIMEOUT,
    OP_UNAVAILABLE,
)
from .discovery import AppDiscovery
from .exceptions import (
    ConcurrentOperationError,
    MacControlError,
    OperationTimeoutError,
    SSHAuthError,
    SSHHostKeyError,
    SSHNetworkError,
    SSHTimeoutError,
    UncertainStateError,
)
from .handlers import AppHandlerRegistry, HandlerContext
from .handlers.parallels import ParallelsHandler, fetch_vms
from .handlers.standard import SleepInhibitorHandler, StandardAppHandler
from .models import HostControlState, OperationResult, TRANSITIONAL_VM_STATES
from .ssh_client import MacSSHClient
from .state_store import HostStateStore


class OperationManager:
    """Coordinates priority-ordered app shutdown with persistent host-level state."""

    def __init__(
        self,
        ssh: MacSSHClient,
        prlctl_path: str | None = None,
        command_timeout: float = 15.0,
        app_quit_timeout: float = 30.0,
        total_timeout: float = 300.0,
        parallels_recheck_delay: float = 10.0,
        registry: AppHandlerRegistry | None = None,
        host_state: HostControlState | None = None,
        state_store: HostStateStore | None = None,
    ) -> None:
        self._ssh = ssh
        self._prlctl_path = prlctl_path
        self._command_timeout = command_timeout
        self._app_quit_timeout = app_quit_timeout
        self._total_timeout = total_timeout
        self._parallels_recheck_delay = max(float(MIN_PARALLELS_RECHECK_DELAY), float(parallels_recheck_delay))
        self._host_state = host_state or HostControlState()
        self._state_store = state_store
        if registry is not None:
            self._registry = registry
        else:
            self._registry = AppHandlerRegistry(
                [
                    ParallelsHandler(),
                    StandardAppHandler(),
                    SleepInhibitorHandler(),
                ]
            )

    @property
    def is_running(self) -> bool:
        return self._host_state.lock.locked()

    @property
    def host_state(self) -> HostControlState:
        return self._host_state

    async def _save_state(self, deadline: float) -> None:
        if self._state_store is None:
            return
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise OperationTimeoutError("Total operation timeout exceeded before saving state")
        await self._state_store.async_save(self._host_state, timeout=rem)

    async def _save_state_bounded(self, deadline: float) -> None:
        if self._state_store is None:
            return
        rem = deadline - time.monotonic()
        if rem <= 0:
            return
        try:
            await self._state_store.async_save(self._host_state, timeout=rem)
        except Exception:
            pass

    def _commit_ready_fields(self) -> None:
        self._host_state.control_state = CONTROL_READY
        self._host_state.operation_id = None
        self._host_state.operation = None
        self._host_state.last_command_type = None
        self._host_state.reason = None
        self._host_state.updated_at = datetime.now(timezone.utc).isoformat()

    def _set_uncertain(self, reason: str) -> None:
        self._host_state.control_state = CONTROL_UNCERTAIN
        self._host_state.reason = reason
        self._host_state.updated_at = datetime.now(timezone.utc).isoformat()

    async def _transition_to_ready(self, deadline: float) -> tuple[bool, Exception | None]:
        """Persist ready state first; only unlock in memory if persistence succeeds."""
        if self._state_store is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                err = OperationTimeoutError("Total operation timeout exceeded before saving ready state")
                self._set_uncertain(str(err))
                return False, err
            snapshot = self._state_store.build_ready_snapshot(self._host_state)
            try:
                await self._state_store.async_save(snapshot, timeout=rem)
                self._host_state.seq = snapshot.seq
            except (TimeoutError, asyncio.TimeoutError, Exception) as exc:
                self._set_uncertain(f"state_save_failed: {exc}")
                await self._save_state_bounded(deadline)
                return False, exc
        self._commit_ready_fields()
        return True, None

    async def _finalize_exception(self, mutating_sent: bool, reason: str, deadline: float) -> None:
        if mutating_sent:
            self._set_uncertain(reason)
            await self._save_state_bounded(deadline)
            return
        await self._transition_to_ready(deadline)

    async def _acquire_lock(self, deadline: float) -> None:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise OperationTimeoutError("Total operation timeout exceeded waiting for lock")
        try:
            async with asyncio.timeout(rem):
                await self._host_state.lock.acquire()
        except (TimeoutError, asyncio.TimeoutError) as exc:
            raise ConcurrentOperationError("Shutdown operation already in progress") from exc

    async def shutdown_apps(self, bundle_ids: list[str]) -> OperationResult:
        if self._host_state.lock.locked():
            raise ConcurrentOperationError("Shutdown operation already in progress")
        if self._host_state.control_state != CONTROL_READY:
            raise UncertainStateError(
                self._host_state.reason or "Host control is blocked; run recovery before retrying"
            )

        started = time.monotonic()
        deadline = started + self._total_timeout
        await self._acquire_lock(deadline)

        try:
            if self._host_state.control_state != CONTROL_READY:
                raise UncertainStateError(
                    self._host_state.reason or "Host control is blocked; run recovery before retrying"
                )

            closed_apps: list[str] = []
            suspended_vms: list[str] = []
            current_app: str | None = None
            mutating_sent = False

            ordered = sorted(
                dict.fromkeys(bundle_ids),
                key=lambda bid: self._registry.resolve(bid).priority,
            )

            self._host_state.control_state = CONTROL_RUNNING
            self._host_state.operation_id = uuid.uuid4().hex
            self._host_state.operation = (
                "close_selected_apps" if len(ordered) > 1 else (f"quit:{ordered[0]}" if ordered else "noop")
            )
            self._host_state.last_command_type = "pending"
            self._host_state.reason = None
            self._host_state.updated_at = datetime.now(timezone.utc).isoformat()

            try:
                await self._save_state(deadline)
            except asyncio.CancelledError:
                self._set_uncertain("initial_save_cancelled")
                await asyncio.shield(self._save_state_bounded(deadline))
                raise
            except (TimeoutError, asyncio.TimeoutError, Exception) as exc:
                self._set_uncertain(f"state_save_failed: {exc}")
                await self._save_state_bounded(deadline)
                raise MacControlError(f"Failed to persist operation state: {exc}") from exc

            async def _on_mutating(cmd_type: str) -> None:
                nonlocal mutating_sent
                self._host_state.last_command_type = cmd_type
                self._host_state.updated_at = datetime.now(timezone.utc).isoformat()
                try:
                    await self._save_state(deadline)
                except (OperationTimeoutError, TimeoutError, asyncio.TimeoutError):
                    raise
                except Exception as exc:
                    raise MacControlError(f"Failed to persist command state: {exc}") from exc
                mutating_sent = True

            ctx = HandlerContext(
                ssh=self._ssh,
                deadline=deadline,
                command_timeout=self._command_timeout,
                app_quit_timeout=self._app_quit_timeout,
                parallels_recheck_delay=self._parallels_recheck_delay,
                prlctl_path=self._prlctl_path,
                on_mutating_command=_on_mutating,
            )

            try:
                for bid in ordered:
                    current_app = bid
                    handler = self._registry.resolve(bid)
                    res = await handler.shutdown(ctx, bid)
                    closed_apps.append(bid)
                    for vm_name in res.suspended_vms:
                        if vm_name not in suspended_vms:
                            suspended_vms.append(vm_name)

                ok, save_err = await self._transition_to_ready(deadline)
                if not ok:
                    return OperationResult(
                        status=OP_TIMEOUT if isinstance(save_err, (TimeoutError, asyncio.TimeoutError, OperationTimeoutError)) else OP_FAILED,
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        duration_sec=round(time.monotonic() - started, 2),
                        closed_apps=closed_apps,
                        suspended_vms=suspended_vms,
                        error=str(save_err),
                    )

                return OperationResult(
                    status=OP_SUCCESS,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_sec=round(time.monotonic() - started, 2),
                    closed_apps=closed_apps,
                    suspended_vms=suspended_vms,
                )
            except asyncio.CancelledError:
                await asyncio.shield(self._finalize_exception(mutating_sent, "operation_cancelled", deadline))
                raise
            except (OperationTimeoutError, SSHTimeoutError, TimeoutError) as exc:
                await self._finalize_exception(mutating_sent, str(exc), deadline)
                return OperationResult(
                    status=OP_TIMEOUT,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_sec=round(time.monotonic() - started, 2),
                    closed_apps=closed_apps,
                    suspended_vms=suspended_vms,
                    failed_app=current_app,
                    error=str(exc),
                )
            except (SSHNetworkError, SSHAuthError, SSHHostKeyError) as exc:
                await self._finalize_exception(mutating_sent, str(exc), deadline)
                return OperationResult(
                    status=OP_UNAVAILABLE,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_sec=round(time.monotonic() - started, 2),
                    closed_apps=closed_apps,
                    suspended_vms=suspended_vms,
                    failed_app=current_app,
                    error=str(exc),
                )
            except MacControlError as exc:
                await self._finalize_exception(mutating_sent, str(exc), deadline)
                status = OP_PARTIAL_SUCCESS if closed_apps else OP_FAILED
                return OperationResult(
                    status=status,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_sec=round(time.monotonic() - started, 2),
                    closed_apps=closed_apps,
                    suspended_vms=suspended_vms,
                    failed_app=current_app,
                    error=str(exc),
                )
            except Exception as exc:
                await self._finalize_exception(mutating_sent, f"unexpected_error: {exc}", deadline)
                return OperationResult(
                    status=OP_FAILED,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_sec=round(time.monotonic() - started, 2),
                    closed_apps=closed_apps,
                    suspended_vms=suspended_vms,
                    failed_app=current_app,
                    error=str(exc),
                )
        finally:
            self._host_state.lock.release()

    async def recover_control(
        self,
        discovery: AppDiscovery,
        selected_apps: list[str],
        manual_confirmed: bool = False,
    ) -> tuple[bool, str | None]:
        if not manual_confirmed:
            return False, "manual_confirmation_required"
        if self._host_state.lock.locked():
            raise ConcurrentOperationError("Another operation is already in progress")

        deadline = time.monotonic() + self._total_timeout
        await self._acquire_lock(deadline)

        prev_reason = self._host_state.reason
        prev_cmd = self._host_state.last_command_type
        try:
            self._host_state.control_state = CONTROL_RECOVERING
            self._host_state.updated_at = datetime.now(timezone.utc).isoformat()

            rem_apps = deadline - time.monotonic()
            if rem_apps <= 0:
                raise OperationTimeoutError("Recovery timeout exceeded")
            app_states = await discovery.get_app_states(
                self._ssh, selected_apps, timeout=min(rem_apps, self._command_timeout)
            )
            if any(st == APP_STATE_UNKNOWN for st in app_states.values()):
                raise MacControlError("Some application states are unknown")

            parallels_required = bool(self._prlctl_path) or (
                isinstance(prev_cmd, str) and ("suspend" in prev_cmd or "parallels" in prev_cmd)
            )
            if parallels_required:
                if not self._prlctl_path:
                    raise MacControlError("prlctl is unavailable for Parallels recovery")
                rem_vms = deadline - time.monotonic()
                if rem_vms <= 0:
                    raise OperationTimeoutError("Recovery timeout exceeded")
                vms = await fetch_vms(
                    self._ssh, self._prlctl_path, timeout=min(rem_vms, self._command_timeout)
                )
                if any(vm.status in TRANSITIONAL_VM_STATES for vm in vms):
                    raise MacControlError("Virtual machines are still in transitional state")

            ok, save_err = await self._transition_to_ready(deadline)
            if not ok:
                return False, str(save_err)
            return True, None
        except asyncio.CancelledError:
            self._set_uncertain(prev_reason or "recovery_cancelled")
            await asyncio.shield(self._save_state_bounded(deadline))
            raise
        except Exception as exc:
            self._set_uncertain(prev_reason or str(exc))
            await self._save_state_bounded(deadline)
            return False, str(exc)
        finally:
            self._host_state.lock.release()
