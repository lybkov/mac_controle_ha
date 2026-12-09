from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field

from .const import APP_STATE_UNKNOWN, CONTROL_READY, OP_IDLE
from .exceptions import ValidationError

BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
UUID_RE = re.compile(r"^\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\}?$")
HOST_RE = re.compile(r"^[A-Za-z0-9._:-]+$")

SAFE_VM_STATES = frozenset({"suspended", "stopped"})
TRANSITIONAL_VM_STATES = frozenset({"suspending", "stopping", "starting", "pausing", "resuming"})
ACTIONABLE_VM_STATES = frozenset({"running"})
PAUSED_VM_STATES = frozenset({"paused"})
VALID_VM_STATES = SAFE_VM_STATES | TRANSITIONAL_VM_STATES | ACTIONABLE_VM_STATES | PAUSED_VM_STATES


def validate_vm_state(state: object) -> str:
    if not isinstance(state, str) or not state.strip():
        raise ValidationError(f"Invalid VM state type/value: {state!r}")
    norm = state.strip().lower()
    if norm not in VALID_VM_STATES:
        raise ValidationError(f"Unknown VM state: {state!r}")
    return norm


def validate_bundle_id(bundle_id: str) -> str:
    if not isinstance(bundle_id, str) or not BUNDLE_ID_RE.match(bundle_id):
        raise ValidationError(f"Invalid bundle_id: {bundle_id!r}")
    return bundle_id


def validate_uuid(uuid: str) -> str:
    if not isinstance(uuid, str) or not UUID_RE.match(uuid):
        raise ValidationError(f"Invalid VM UUID: {uuid!r}")
    return uuid


def validate_host(host: str) -> str:
    if not isinstance(host, str) or not host or not HOST_RE.match(host):
        raise ValidationError("Invalid host")
    return host


@dataclass(slots=True)
class AppInfo:
    name: str
    bundle_id: str
    path: str
    running: bool
    handler: str = "standard"
    close_last: bool = False
    installed: bool = True


@dataclass(slots=True)
class VMInfo:
    uuid: str
    name: str
    status: str


@dataclass(slots=True)
class HostCapabilities:
    username: str
    arch: str
    osascript_available: bool
    prlctl_path: str | None


@dataclass(slots=True)
class OperationResult:
    status: str = OP_IDLE
    timestamp: str | None = None
    duration_sec: float = 0.0
    closed_apps: list[str] = field(default_factory=list)
    suspended_vms: list[str] = field(default_factory=list)
    failed_app: str | None = None
    error: str | None = None


@dataclass(slots=True)
class CoordinatorData:
    available: bool
    apps: dict[str, AppInfo] = field(default_factory=dict)
    app_states: dict[str, str] = field(default_factory=dict)
    vms: list[VMInfo] = field(default_factory=list)
    vms_available: bool = False
    vms_updated_at: str | None = None
    operation_running: bool = False
    last_operation: OperationResult = field(default_factory=OperationResult)

    def get_app_state(self, bundle_id: str) -> str:
        return self.app_states.get(bundle_id, APP_STATE_UNKNOWN)


@dataclass(slots=True)
class HostControlState:
    host_id: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    control_state: str = CONTROL_READY
    operation_id: str | None = None
    operation: str | None = None
    last_command_type: str | None = None
    reason: str | None = None
    updated_at: str | None = None
    seq: int = 0

    @property
    def uncertain(self) -> bool:
        return self.control_state in ("uncertain", "recovering")
