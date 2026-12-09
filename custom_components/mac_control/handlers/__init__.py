from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from ..ssh_client import MacSSHClient


async def _noop_mutating(_cmd_type: str) -> None:
    return None


@dataclass(slots=True)
class HandlerContext:
    ssh: MacSSHClient
    deadline: float
    command_timeout: float
    app_quit_timeout: float
    parallels_recheck_delay: float
    prlctl_path: str | None = None
    on_mutating_command: Callable[[str], Awaitable[None]] = _noop_mutating


@dataclass(slots=True)
class HandlerResult:
    bundle_id: str
    closed: bool
    already_stopped: bool = False
    suspended_vms: list[str] = field(default_factory=list)


class BaseAppHandler(ABC):
    """Extensible base class for macOS app shutdown handlers."""

    priority: int = 20

    @abstractmethod
    def matches(self, bundle_id: str) -> bool:
        """Return True if this handler owns the given bundle_id."""

    @abstractmethod
    async def shutdown(self, ctx: HandlerContext, bundle_id: str) -> HandlerResult:
        """Safely shut down the application within ctx.deadline."""


class AppHandlerRegistry:
    """Priority-ordered registry of app handlers."""

    def __init__(self, handlers: list[BaseAppHandler] | None = None) -> None:
        self._handlers: list[BaseAppHandler] = list(handlers or [])

    def register(self, handler: BaseAppHandler) -> None:
        self._handlers.append(handler)
        self._handlers.sort(key=lambda h: h.priority)

    def resolve(self, bundle_id: str) -> BaseAppHandler:
        for handler in sorted(self._handlers, key=lambda h: h.priority):
            if handler.matches(bundle_id):
                return handler
        raise LookupError(f"No handler registered for {bundle_id}")
