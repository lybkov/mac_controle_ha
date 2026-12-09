from __future__ import annotations


class MacControlError(Exception):
    """Base exception for Mac Control."""


class SSHAuthError(MacControlError):
    """SSH authentication failed."""


class SSHHostKeyError(MacControlError):
    """SSH host key verification failed or key changed."""


class SSHNetworkError(MacControlError):
    """SSH network or connection error."""


class SSHTimeoutError(MacControlError):
    """SSH operation timed out."""


class SSHCommandError(MacControlError):
    """Remote command returned non-zero exit status."""

    def __init__(self, message: str, exit_status: int | None = None, stderr: str = "") -> None:
        super().__init__(message)
        self.exit_status = exit_status
        self.stderr = stderr


class ValidationError(MacControlError):
    """Invalid input, JSON, or schema."""


class ParallelsError(MacControlError):
    """Parallels Desktop VM handling error."""


class OperationTimeoutError(MacControlError):
    """Total shutdown operation timeout exceeded."""


class ConcurrentOperationError(MacControlError):
    """Another shutdown operation is already running for this host."""


class UncertainStateError(MacControlError):
    """Host state is uncertain after a cancelled or interrupted operation."""
