from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    APP_STATE_UNKNOWN,
    DOMAIN,
    OP_RUNNING,
    OP_UNKNOWN,
)
from .discovery import AppDiscovery
from .exceptions import (
    ConcurrentOperationError,
    MacControlError,
    SSHAuthError,
    SSHHostKeyError,
    SSHNetworkError,
    SSHTimeoutError,
    UncertainStateError,
)
from .handlers.parallels import fetch_vms
from .models import CoordinatorData, OperationResult, VMInfo
from .operation_manager import OperationManager
from .ssh_client import MacSSHClient

_LOGGER = logging.getLogger(__name__)


class MacControlCoordinator(DataUpdateCoordinator[CoordinatorData]):
    """Polls Mac app and VM states in a single SSH cycle and runs shutdowns."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        name: str,
        ssh: MacSSHClient,
        discovery: AppDiscovery,
        operation_manager: OperationManager,
        selected_apps: list[str],
        prlctl_path: str | None,
        scan_interval: int,
        command_timeout: float,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{name}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.entry = entry
        self.ssh = ssh
        self.discovery = discovery
        self.operation_manager = operation_manager
        self.selected_apps = list(selected_apps)
        self.prlctl_path = prlctl_path
        self.command_timeout = command_timeout
        self._last_operation = OperationResult()

    async def _async_update_data(self) -> CoordinatorData:
        prev_apps = self.data.apps if self.data else {}
        try:
            app_states = await self.discovery.get_app_states(
                self.ssh, self.selected_apps, timeout=self.command_timeout
            )
            vms: list[VMInfo] = []
            vms_available = True
            vms_updated_at: str | None = None
            if self.prlctl_path:
                try:
                    vms = await fetch_vms(self.ssh, self.prlctl_path, timeout=self.command_timeout)
                    vms_updated_at = datetime.now(timezone.utc).isoformat()
                except MacControlError as vm_err:
                    _LOGGER.warning("Failed to fetch VMs for '%s': %s", self.name, vm_err)
                    vms = []
                    vms_available = False

            return CoordinatorData(
                available=True,
                apps=prev_apps,
                app_states=app_states,
                vms=vms,
                vms_available=vms_available,
                vms_updated_at=vms_updated_at,
                operation_running=self.operation_manager.is_running,
                last_operation=self._last_operation,
            )
        except (SSHNetworkError, SSHAuthError, SSHHostKeyError, SSHTimeoutError) as err:
            _LOGGER.warning("Mac '%s' unavailable during poll: %s", self.name, err)
            return CoordinatorData(
                available=False,
                apps=prev_apps,
                app_states={bid: APP_STATE_UNKNOWN for bid in self.selected_apps},
                vms=[],
                vms_available=False,
                vms_updated_at=None,
                operation_running=self.operation_manager.is_running,
                last_operation=self._last_operation,
            )
        except MacControlError as err:
            _LOGGER.error("Error polling Mac '%s': %s", self.name, err)
            return CoordinatorData(
                available=True,
                apps=prev_apps,
                app_states={bid: APP_STATE_UNKNOWN for bid in self.selected_apps},
                vms=[],
                vms_available=False,
                vms_updated_at=None,
                operation_running=self.operation_manager.is_running,
                last_operation=self._last_operation,
            )

    async def async_shutdown_apps(self, bundle_ids: list[str]) -> OperationResult:
        if self.operation_manager.is_running:
            raise ConcurrentOperationError("Shutdown operation already in progress")
        if self.operation_manager.host_state.uncertain:
            raise UncertainStateError(
                self.operation_manager.host_state.reason or "Host state is uncertain"
            )

        if self.data is not None:
            self.async_set_updated_data(
                CoordinatorData(
                    available=self.data.available,
                    apps=self.data.apps,
                    app_states=self.data.app_states,
                    vms=self.data.vms,
                    vms_available=self.data.vms_available,
                    vms_updated_at=self.data.vms_updated_at,
                    operation_running=True,
                    last_operation=OperationResult(status=OP_RUNNING),
                )
            )
        try:
            result = await self.operation_manager.shutdown_apps(bundle_ids)
            self._last_operation = result
            return result
        except asyncio.CancelledError:
            self._last_operation = OperationResult(
                status=OP_UNKNOWN,
                timestamp=datetime.now(timezone.utc).isoformat(),
                error="Operation cancelled; recovery required",
            )
            raise
        finally:
            if not self.operation_manager.is_running and self.data is not None:
                self.async_set_updated_data(
                    CoordinatorData(
                        available=self.data.available,
                        apps=self.data.apps,
                        app_states=self.data.app_states,
                        vms=self.data.vms,
                        vms_available=self.data.vms_available,
                        vms_updated_at=self.data.vms_updated_at,
                        operation_running=False,
                        last_operation=self._last_operation,
                    )
                )
            await self.async_request_refresh()

    async def async_recover_control(self, manual_confirmed: bool = False) -> tuple[bool, str | None]:
        issue_id = f"uncertain_{self.entry.entry_id}"
        if not manual_confirmed:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="uncertain_control_state",
                translation_placeholders={"name": self.name},
                data={"entry_id": self.entry.entry_id},
            )
            return False, "manual_confirmation_required"

        ok, reason = await self.operation_manager.recover_control(
            self.discovery, self.selected_apps, manual_confirmed=True
        )
        if ok:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        await self.async_request_refresh()
        return ok, reason
