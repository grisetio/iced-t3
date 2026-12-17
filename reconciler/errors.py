"""Exception hierarchy and process exit codes for the iced-t3 reconciler.

Error messages must never include live setting values or credentials; they name
locations (target, path segments, file names) only.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_LOCK = 3
EXIT_RECOVERY = 4
EXIT_CONFLICT = 5
EXIT_SECURITY = 6
EXIT_VALIDATION = 7


class ReconcileError(Exception):
    """Base class for every reconciler failure with a defined exit code."""

    exit_code: int = EXIT_ERROR


class UsageError(ReconcileError):
    exit_code: int = EXIT_USAGE


class ValidationError(ReconcileError):
    exit_code: int = EXIT_VALIDATION


class PathSafetyError(ReconcileError):
    exit_code: int = EXIT_SECURITY


class LockError(ReconcileError):
    exit_code: int = EXIT_LOCK


class RecoveryError(ReconcileError):
    exit_code: int = EXIT_RECOVERY


class ConflictError(ReconcileError):
    exit_code: int = EXIT_CONFLICT
