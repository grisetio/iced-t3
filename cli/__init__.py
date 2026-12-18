"""Unified ``iced-t3`` command line: settings, freeze, diff, and adopt.

Setting names and record roots known to this package describe T3's data for
display and scrubbing only. The reconciler stays manifest-driven.
"""

from __future__ import annotations

from reconciler.errors import EXIT_ERROR, ReconcileError


class CliError(ReconcileError):
    """A user-facing failure. Messages name files and locations, never values."""

    exit_code = EXIT_ERROR
