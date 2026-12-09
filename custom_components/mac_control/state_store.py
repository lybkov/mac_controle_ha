from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import CONTROL_READY, CONTROL_UNCERTAIN, DOMAIN, VALID_CONTROL_STATES
from .models import HostControlState

STORAGE_VERSION = 1


class HostStateStore:
    """Persists host control state with deadline support and stale-write protection."""

    def __init__(self, hass: HomeAssistant, host_id: str) -> None:
        self._host_id = host_id
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}_{host_id}")
        self._latest_seq = 0
        self._write_lock = asyncio.Lock()

    async def async_load_into(self, host_state: HostControlState) -> None:
        host_state.host_id = self._host_id
        try:
            raw = await self._store.async_load()
        except Exception as exc:
            host_state.control_state = CONTROL_UNCERTAIN
            host_state.reason = f"corrupted_storage: {exc}"
            host_state.updated_at = datetime.now(timezone.utc).isoformat()
            return

        if raw is None:
            host_state.control_state = CONTROL_READY
            host_state.reason = None
            return

        if not isinstance(raw, dict):
            host_state.control_state = CONTROL_UNCERTAIN
            host_state.reason = "corrupted_storage: invalid format"
            host_state.updated_at = datetime.now(timezone.utc).isoformat()
            return

        state = raw.get("state")
        if not isinstance(state, str) or state not in VALID_CONTROL_STATES:
            host_state.control_state = CONTROL_UNCERTAIN
            host_state.reason = "corrupted_storage: invalid state"
            host_state.updated_at = datetime.now(timezone.utc).isoformat()
            return

        host_state.operation_id = raw.get("operation_id") if isinstance(raw.get("operation_id"), str) else None
        host_state.operation = raw.get("operation") if isinstance(raw.get("operation"), str) else None
        host_state.last_command_type = raw.get("last_command_type") if isinstance(raw.get("last_command_type"), str) else None
        host_state.updated_at = raw.get("updated_at") if isinstance(raw.get("updated_at"), str) else None
        loaded_seq = raw.get("seq")
        if type(loaded_seq) is int and loaded_seq >= 0:
            host_state.seq = loaded_seq
            self._latest_seq = max(self._latest_seq, loaded_seq)

        if state == CONTROL_READY:
            host_state.control_state = CONTROL_READY
            host_state.reason = None
        else:
            host_state.control_state = CONTROL_UNCERTAIN
            raw_reason = raw.get("reason")
            host_state.reason = raw_reason if isinstance(raw_reason, str) and raw_reason else f"interrupted_{state}"

    async def async_save(self, host_state: HostControlState, timeout: float | None = None) -> None:
        host_state.seq += 1
        write_seq = host_state.seq
        self._latest_seq = write_seq
        payload = {
            "host_id": self._host_id,
            "operation_id": host_state.operation_id,
            "state": host_state.control_state,
            "operation": host_state.operation,
            "last_command_type": host_state.last_command_type,
            "reason": host_state.reason,
            "updated_at": host_state.updated_at,
            "seq": write_seq,
        }
        if timeout is not None:
            async with asyncio.timeout(timeout):
                await self._save_if_current(payload, write_seq)
        else:
            await self._save_if_current(payload, write_seq)

    async def _save_if_current(self, payload: dict[str, Any], write_seq: int) -> None:
        if write_seq < self._latest_seq:
            return
        async with self._write_lock:
            if write_seq < self._latest_seq:
                return
            await self._store.async_save(payload)

    def build_ready_snapshot(self, host_state: HostControlState) -> HostControlState:
        return HostControlState(
            host_id=self._host_id,
            lock=host_state.lock,
            control_state=CONTROL_READY,
            operation_id=None,
            operation=None,
            last_command_type=None,
            reason=None,
            updated_at=datetime.now(timezone.utc).isoformat(),
            seq=host_state.seq,
        )

    async def async_remove(self) -> None:
        await self._store.async_remove()
