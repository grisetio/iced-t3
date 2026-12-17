"""Command line interface. Never echo user data, parser input or child arguments."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import TextIO

from .errors import (
    EXIT_ERROR,
    EXIT_OK,
    ConflictError,
    LockError,
    PathSafetyError,
    ReconcileError,
    RecoveryError,
    UsageError,
    ValidationError,
)
from .reconcile import (
    UNCHANGED,
    ReconcileResult,
    adopt_manifest,
    apply_manifest,
    diff_manifest,
)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default diagnostic includes unrecognized arguments verbatim.
        raise UsageError(f"invalid arguments; see {self.prog} --help")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="t3-reconcile", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("apply", "diff", "adopt", "exec"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--state-dir", required=True, type=Path)
        cmd.add_argument("--manifest", required=True, type=Path)
        if name == "diff":
            cmd.add_argument("--json", action="store_true")
        else:
            cmd.add_argument("--server-owner-db", type=Path)
            cmd.add_argument("--verbose", action="store_true")
        if name == "adopt":
            selection = cmd.add_mutually_exclusive_group(required=True)
            selection.add_argument("--operation-id", action="append")
            selection.add_argument("--all", action="store_true")
        if name == "exec":
            cmd.epilog = (
                "Append -- <command> [args ...] to run the command after applying."
            )
    return parser


def _report(result: ReconcileResult, *, verbose: bool, stream: TextIO) -> None:
    if result.pending_recovery:
        print("Pending recovery: run apply before comparing this profile.", file=stream)
        return
    if result.recovered:
        print("Recovered pending commit.", file=stream)
    for event in result.events:
        if verbose or event.action != UNCHANGED:
            print(
                event.action,
                event.kind,
                json.dumps(event.id),
                json.dumps(event.relative_path),
                json.dumps(event.path),
                file=stream,
            )
    print(
        " ".join(f"{key}={value}" for key, value in result.summary.items()), file=stream
    )


def _dispatch(argv: list[str]) -> int:
    child = []
    if argv[:1] == ["exec"] and "--" in argv:
        boundary = argv.index("--")
        argv, child = argv[:boundary], argv[boundary + 1 :]
    args = _parser().parse_args(argv)
    if args.command == "exec" and (not child or not child[0]):
        raise UsageError("exec requires -- <command> [args ...]")

    if args.command == "diff":
        result = diff_manifest(args.state_dir, args.manifest)
        if args.json:
            print(json.dumps(result.to_dict(), sort_keys=True))
        else:
            _report(result, verbose=True, stream=sys.stdout)
    else:
        if args.command == "adopt":
            result = adopt_manifest(
                args.state_dir,
                args.manifest,
                operation_ids=args.operation_id,
                adopt_all=args.all,
                server_owner_db=args.server_owner_db,
                verbose=args.verbose,
            )
        else:
            result = apply_manifest(
                args.state_dir,
                args.manifest,
                server_owner_db=args.server_owner_db,
                verbose=args.verbose,
            )
        if args.command == "exec":
            if args.verbose:
                _report(result, verbose=True, stream=sys.stderr)
                sys.stderr.flush()
            # Both guards and all profile descriptors have already been released.
            os.execvp(child[0], child)
        else:
            _report(result, verbose=args.verbose, stream=sys.stdout)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    try:
        return _dispatch(sys.argv[1:] if argv is None else argv)
    except ReconcileError as exc:
        # Invalid documents may contain arbitrary keys, including in validator
        # diagnostics. Do not expose them or raw OS exceptions to logs.
        if isinstance(exc, ValidationError):
            message = "invalid manifest, ledger, or profile data"
        elif isinstance(exc, PathSafetyError):
            message = "unsafe profile path or non-regular file"
        elif isinstance(exc, RecoveryError):
            message = "cannot safely commit or recover; check for concurrent edits or damaged staging"
        elif isinstance(exc, LockError):
            message = "cannot lock profile or server owner database"
        elif isinstance(exc, (ConflictError, UsageError)):
            message = str(exc)
        else:
            message = "operation failed"
        print(f"t3-reconcile: {message}", file=sys.stderr)
        return exc.exit_code
    except Exception:  # noqa: BLE001 - never emit a traceback containing profile data
        print("t3-reconcile: operation failed", file=sys.stderr)
        return EXIT_ERROR
