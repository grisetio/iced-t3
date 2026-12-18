"""``iced-t3``: inspect, freeze, diff, and adopt T3 profiles managed by iced-t3.

Global options (``--state-dir``, ``--manifest``, ``--introspection``,
``--reconciler``) may appear before or after the subcommand and override the
``ICED_T3_*`` variables exported by the Home Manager wrapper.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reconciler.canonical import parse_json_strict
from reconciler.errors import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    ConflictError,
    LockError,
    PathSafetyError,
    ReconcileError,
    RecoveryError,
    UsageError,
    ValidationError,
)
from reconciler.fs import read_external_regular_file
from reconciler.validation import validate_compiled_manifest

from . import CliError
from .freeze import TARGET_CHOICES, TARGET_ORDER, freeze, render_json, render_nix, summary_line
from .nix_format import NixFormatError
from .scrub import t3_oracle
from .settings import run_settings

PROG = "iced-t3"
GLOBAL_OPTIONS = {
    "--state-dir": "state_dir",
    "--manifest": "manifest",
    "--introspection": "introspection",
    "--reconciler": "reconciler",
}
ENVIRONMENT = {
    "state_dir": "ICED_T3_STATE_DIR",
    "manifest": "ICED_T3_MANIFEST",
    "introspection": "ICED_T3_INTROSPECTION",
    "reconciler": "ICED_T3_RECONCILER",
}
DELEGATED = ("diff", "adopt")
MAX_INPUT_BYTES = 64 * 1024 * 1024

HELP = f"""usage: {PROG} [global options] <command> [options]

commands:
  settings [FILTER] [--json]
      List T3 server settings, built-in defaults, and their Nix ownership.
  freeze [--target server|desktop|client|keybindings|all]
         [--mode default|enforce] [--format nix|json] [--include-managed]
      Capture live T3 edits as scrubbed Nix declarations.
  diff [--json]
      Show what the next activation would change (runs the reconciler).
  adopt (--operation-id ID ... | --all) [--verbose]
      Overwrite diverged default declarations with the Nix value.

global options (before or after the command):
  --state-dir DIR        T3 profile directory (ICED_T3_STATE_DIR)
  --manifest FILE        compiled manifest (ICED_T3_MANIFEST)
  --introspection FILE   runtime introspection (ICED_T3_INTROSPECTION; ignored
                         when --manifest is given without --introspection)
  --reconciler PATH      t3-reconcile executable (ICED_T3_RECONCILER)
"""


@dataclass(frozen=True)
class Config:
    state_dir: Path | None
    manifest: Path | None
    introspection: Path | None
    reconciler: str | None


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(f"invalid arguments; see {self.prog} --help")


def split_global_options(argv: list[str]) -> tuple[dict[str, str], list[str]]:
    """Pull global options out of ``argv`` wherever they appear."""
    found: dict[str, str] = {}
    rest: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--":
            rest.extend(argv[index:])
            break
        name, equals, value = arg.partition("=")
        if name not in GLOBAL_OPTIONS:
            rest.append(arg)
            index += 1
            continue
        if not equals:
            if index + 1 >= len(argv):
                raise UsageError(f"{name} requires a value")
            index += 1
            value = argv[index]
        key = GLOBAL_OPTIONS[name]
        if key in found:
            raise UsageError(f"{name} was given more than once")
        if not value:
            raise UsageError(f"{name} requires a non-empty value")
        found[key] = value
        index += 1
    return found, rest


def resolve_config(options: Mapping[str, str], environ: Mapping[str, str]) -> Config:
    def pick(key: str) -> str | None:
        return options.get(key) or environ.get(ENVIRONMENT[key]) or None

    if "introspection" in options:
        introspection = options["introspection"]
    elif "manifest" in options:
        # An explicit manifest must not be checked against the wrapper's
        # introspection, which belongs to the wrapper's own manifest.
        introspection = None
    else:
        introspection = environ.get(ENVIRONMENT["introspection"]) or None
    state_dir, manifest = pick("state_dir"), pick("manifest")
    return Config(
        state_dir=Path(state_dir) if state_dir else None,
        manifest=Path(manifest) if manifest else None,
        introspection=Path(introspection) if introspection else None,
        reconciler=pick("reconciler"),
    )


# -- Inputs ---------------------------------------------------------------------------


def load_manifest(path: Path) -> dict[str, Any]:
    try:
        data = read_external_regular_file(path, max_bytes=MAX_INPUT_BYTES)
        return validate_compiled_manifest(parse_json_strict(data, "compiled manifest"))
    except (ValidationError, PathSafetyError):
        raise CliError(f"cannot read a valid compiled manifest from {path}") from None


def load_introspection(path: Path) -> dict[str, Any]:
    try:
        data = read_external_regular_file(path, max_bytes=MAX_INPUT_BYTES)
        info = parse_json_strict(data, "introspection")
        t3_oracle.fields(
            info, "introspection", ["schemaVersion", "runtimeVersion", "settingCount", "defaults"]
        )
        t3_oracle.require(
            type(info["schemaVersion"]) is int
            and info["schemaVersion"] == 1
            and t3_oracle.nonempty(info["runtimeVersion"]),
            "invalid introspection version",
        )
        t3_oracle.validate_defaults(info["defaults"])
        t3_oracle.require(
            type(info["settingCount"]) is int and info["settingCount"] == len(info["defaults"]) > 0,
            "invalid introspection settingCount",
        )
    except (ValidationError, PathSafetyError, t3_oracle.OracleError):
        raise CliError(f"cannot read a valid runtime introspection from {path}") from None
    return info


@dataclass(frozen=True)
class Inputs:
    manifest: dict[str, Any] | None
    defaults: dict[str, Any] | None
    runtime_version: str | None


def load_inputs(config: Config) -> Inputs:
    manifest = load_manifest(config.manifest) if config.manifest else None
    info = load_introspection(config.introspection) if config.introspection else None
    if manifest is not None and info is not None:
        if manifest["runtimeVersion"] != info["runtimeVersion"]:
            raise CliError(
                "runtime version mismatch: the introspection describes T3 "
                f"{json.dumps(info['runtimeVersion'])} but the manifest was compiled for T3 "
                f"{json.dumps(manifest['runtimeVersion'])}; pass matching --introspection and "
                "--manifest files"
            )
    if info is not None:
        return Inputs(manifest, info["defaults"], info["runtimeVersion"])
    if manifest is not None:
        return Inputs(manifest, manifest["defaults"], manifest["runtimeVersion"])
    return Inputs(None, None, None)


# -- Commands -------------------------------------------------------------------------


def _settings(args: list[str], config: Config) -> int:
    parser = _Parser(prog=f"{PROG} settings", allow_abbrev=False)
    parser.add_argument("filter", nargs="?", help="case-insensitive substring or glob")
    parser.add_argument("--json", action="store_true", help="print JSON")
    ns = parser.parse_args(args)
    inputs = load_inputs(config)
    if inputs.defaults is None:
        raise CliError("settings needs --introspection or --manifest (or the ICED_T3_* wrapper)")
    return run_settings(
        defaults=inputs.defaults,
        runtime_version=inputs.runtime_version or "unknown",
        manifest=inputs.manifest,
        pattern=ns.filter,
        as_json=ns.json,
        out=sys.stdout,
    )


def _freeze(args: list[str], config: Config) -> int:
    parser = _Parser(prog=f"{PROG} freeze", allow_abbrev=False)
    parser.add_argument("--target", choices=[*TARGET_CHOICES, "all"], default="all")
    parser.add_argument("--mode", choices=["default", "enforce"], default="default")
    parser.add_argument("--format", choices=["nix", "json"], default="nix")
    parser.add_argument("--include-managed", action="store_true")
    ns = parser.parse_args(args)
    if config.state_dir is None:
        raise CliError("freeze needs --state-dir (or ICED_T3_STATE_DIR)")
    inputs = load_inputs(config)
    targets = list(TARGET_ORDER) if ns.target == "all" else [TARGET_CHOICES[ns.target]]
    if "serverSettings" in targets and inputs.defaults is None:
        raise CliError(
            "freezing server settings needs built-in defaults; pass --manifest or --introspection"
        )
    result = freeze(
        state_dir=config.state_dir,
        manifest=inputs.manifest,
        manifest_path=config.manifest,
        defaults=inputs.defaults,
        runtime_version=inputs.runtime_version,
        targets=targets,
        mode=ns.mode,
        include_managed=ns.include_managed,
    )
    text = render_json(result) if ns.format == "json" else render_nix(result)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise CliError("a live value is not valid Unicode text") from None
    sys.stdout.write(text)
    sys.stdout.flush()
    print(summary_line(result), file=sys.stderr)
    return EXIT_OK


def _delegate(command: str, args: list[str], config: Config) -> int:
    if config.state_dir is None or config.manifest is None:
        raise CliError(
            f"{command} needs --state-dir and --manifest (or ICED_T3_STATE_DIR and ICED_T3_MANIFEST)"
        )
    argv = [
        command,
        "--state-dir",
        str(config.state_dir),
        "--manifest",
        str(config.manifest),
        *args,
    ]
    if config.reconciler is None:
        from reconciler.cli import main as reconcile_main

        return reconcile_main(argv)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        process = subprocess.run([config.reconciler, *argv], check=False)
    except OSError:
        raise CliError("cannot run the configured reconciler") from None
    code = process.returncode
    return 128 - code if code < 0 else code


def _dispatch(argv: list[str], environ: Mapping[str, str]) -> int:
    options, rest = split_global_options(argv)
    if not rest:
        sys.stderr.write(HELP)
        return EXIT_USAGE
    if rest[0] in ("-h", "--help", "help"):
        sys.stdout.write(HELP)
        return EXIT_OK
    command, args = rest[0], rest[1:]
    config = resolve_config(options, environ)
    if command in DELEGATED:
        return _delegate(command, args, config)
    if command == "settings":
        return _settings(args, config)
    if command == "freeze":
        return _freeze(args, config)
    raise UsageError(f"unknown command; see {PROG} --help")


def _message(error: ReconcileError) -> str:
    if isinstance(error, (CliError, UsageError, ConflictError)):
        return str(error)
    if isinstance(error, PathSafetyError):
        return f"unsafe profile path or non-regular file ({error})"
    if isinstance(error, ValidationError):
        return "invalid manifest, ledger, or profile data"
    if isinstance(error, RecoveryError):
        return "cannot safely read the profile; check for concurrent edits or damaged staging"
    if isinstance(error, LockError):
        return "cannot lock profile or server owner database"
    return "operation failed"


def main(argv: list[str] | None = None) -> int:
    try:
        return _dispatch(sys.argv[1:] if argv is None else list(argv), os.environ)
    except SystemExit as exit_:  # argparse --help
        code = exit_.code
        return code if isinstance(code, int) else (EXIT_OK if code is None else EXIT_ERROR)
    except ReconcileError as error:
        print(f"{PROG}: {_message(error)}", file=sys.stderr)
        return error.exit_code
    except NixFormatError as error:
        print(f"{PROG}: cannot render Nix: {error}; use --format json", file=sys.stderr)
        return EXIT_ERROR
    except Exception:  # noqa: BLE001 - never emit a traceback containing profile data
        print(f"{PROG}: operation failed", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
