"""iced-t3 reconciler: applies a compiled v1 manifest to writable T3 profile files."""

from __future__ import annotations

from reconciler.errors import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_LOCK,
    EXIT_OK,
    EXIT_RECOVERY,
    EXIT_SECURITY,
    EXIT_USAGE,
    EXIT_VALIDATION,
    ConflictError,
    LockError,
    PathSafetyError,
    ReconcileError,
    RecoveryError,
    UsageError,
    ValidationError,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "EXIT_OK",
    "EXIT_ERROR",
    "EXIT_USAGE",
    "EXIT_LOCK",
    "EXIT_RECOVERY",
    "EXIT_CONFLICT",
    "EXIT_SECURITY",
    "EXIT_VALIDATION",
    "ReconcileError",
    "UsageError",
    "ValidationError",
    "PathSafetyError",
    "LockError",
    "RecoveryError",
    "ConflictError",
]
