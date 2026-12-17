"""Publish a durable transaction description, then roll it forward under the lock."""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .canonical import parse_json_strict, serialize_json, sha256_bytes
from .errors import PathSafetyError, ReconcileError, RecoveryError
from .fs import (
    fsync_dir_relative,
    list_dir_names_relative,
    read_file_relative,
    replace_relative,
    stat_regular_relative,
    unlink_relative,
    write_staged_file,
)
from .ledger import LEDGER_FILENAME, LEDGER_MODE, check_distinct_paths
from .validation import validate_ledger, validate_octal_mode, validate_relative_path

JOURNAL_FILENAME = ".iced-t3-commit.json"
JOURNAL_MODE = 0o600
STAGE_PREFIX = ".iced-t3-stage."
COMMIT_STAGE_PREFIX = ".iced-t3-commit."

CrashHook = Callable[[str], None]
Entry = dict[str, Any]


@dataclass(frozen=True)
class StagedReplacement:
    role: str
    relative_path: str
    data: bytes = field(repr=False)
    mode: int
    dir_mode: int
    before_exists: bool
    before_sha256: str | None


@dataclass(frozen=True)
class StagedRemoval:
    role: str
    relative_path: str
    before_exists: bool
    before_sha256: str | None
    phase: str


def has_pending_journal(state_dir_fd: int) -> bool:
    return stat_regular_relative(state_dir_fd, JOURNAL_FILENAME)[0]


def _require(condition: bool) -> None:
    if not condition:
        raise RecoveryError("invalid commit journal")


def _digest(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _validate_journal(journal: Any, reserved: tuple[str, ...] = ()) -> None:
    _require(
        isinstance(journal, dict)
        and set(journal)
        == {
            "schemaVersion",
            "commitId",
            "replacements",
            "removals",
            "ledger",
        }
    )
    _require(type(journal["schemaVersion"]) is int and journal["schemaVersion"] == 1)
    token = journal["commitId"]
    _require(
        isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token) is not None
    )
    _require(
        isinstance(journal["replacements"], list)
        and isinstance(journal["removals"], list)
    )
    paths = [*reserved, JOURNAL_FILENAME]
    prefix = f"{STAGE_PREFIX}{token}."

    def validate_entry(item: Entry, kind: str) -> None:
        fields = {"role", "relativePath", "beforeExists", "beforeSha256"}
        if kind == "removal":
            fields.add("phase")
        else:
            fields.update(("stagedRelativePath", "afterSha256", "permissions"))
        _require(isinstance(item, dict) and set(item) == fields)
        _require(type(item["beforeExists"]) is bool)
        _require(
            _digest(item["beforeSha256"])
            if item["beforeExists"]
            else item["beforeSha256"] is None
        )
        dest = validate_relative_path(
            item["relativePath"], "commit destination", allow_reserved=kind == "ledger"
        )
        paths.append(item["relativePath"])
        if kind == "removal":
            _require(
                (item["role"], item["phase"])
                in (
                    ("theme", "beforeLedger"),
                    ("legacy", "afterLedger"),
                )
            )
            return
        if kind == "ledger":
            _require(
                item["role"] == "ledger" and item["relativePath"] == LEDGER_FILENAME
            )
            _require(item["permissions"] == "0600")
        else:
            _require(item["role"] in ("target", "theme"))
        _require(_digest(item["afterSha256"]))
        validate_octal_mode(item["permissions"], "commit permissions")
        stage = validate_relative_path(
            item["stagedRelativePath"], "commit stage", allow_reserved=True
        )
        _require(
            stage[:-1] == dest[:-1]
            and stage[-1].startswith(prefix)
            and len(stage[-1]) > len(prefix)
        )
        paths.append(item["stagedRelativePath"])

    for entry in journal["replacements"]:
        validate_entry(entry, "replacement")
    for entry in journal["removals"]:
        validate_entry(entry, "removal")
    validate_entry(journal["ledger"], "ledger")
    check_distinct_paths(paths)


def _journal(
    token: str, writes: list[StagedReplacement], removals: list[StagedRemoval]
) -> dict:
    def before(change: StagedReplacement | StagedRemoval) -> Entry:
        return {
            "role": change.role,
            "relativePath": change.relative_path,
            "beforeExists": change.before_exists,
            "beforeSha256": change.before_sha256,
        }

    entries = []
    for index, write in enumerate(writes):
        directory = write.relative_path.rpartition("/")[0]
        name = f"{STAGE_PREFIX}{token}.{index}"
        entries.append(
            {
                **before(write),
                "stagedRelativePath": f"{directory}/{name}" if directory else name,
                "afterSha256": sha256_bytes(write.data),
                "permissions": f"{write.mode:04o}",
            }
        )
    return {
        "schemaVersion": 1,
        "commitId": token,
        "replacements": entries[:-1],
        "removals": [{**before(r), "phase": r.phase} for r in removals],
        "ledger": entries[-1],
    }


def _preflight(
    fd: int, journal: dict, *, recovery: bool
) -> tuple[list[Entry], list[Entry], Entry | None]:
    """Make every decision before the first rename. Never replay over a third state."""

    def pending(entry: Entry) -> bool:
        path = entry["relativePath"]
        current = stat_regular_relative(fd, path)[:2]
        removing = "phase" in entry
        after = (False, None) if removing else (True, entry["afterSha256"])
        if recovery and current == after:
            if entry["role"] == "ledger":
                # Post-ledger removals can destroy the last copy of an import.
                # A matching hash is not sufficient if the journal itself is bad.
                data = read_file_relative(fd, path)
                if data is None or sha256_bytes(data) != entry["afterSha256"]:
                    raise RecoveryError("concurrent ledger edit")
                validate_ledger(parse_json_strict(data, path))
            return False
        if current != (entry["beforeExists"], entry["beforeSha256"]):
            raise RecoveryError(f"concurrent edit at {path}")
        if removing:
            return entry["beforeExists"]
        stage = entry["stagedRelativePath"]
        if entry["role"] == "ledger":
            data = read_file_relative(fd, stage)
            if data is None or sha256_bytes(data) != entry["afterSha256"]:
                raise RecoveryError("missing or damaged staged ledger")
            validate_ledger(parse_json_strict(data, "staged ledger"))
        elif stat_regular_relative(fd, stage)[:2] != after:
            raise RecoveryError(f"missing or damaged stage for {path}")
        return True

    ledger = journal["ledger"]
    ledger_before = (ledger["beforeExists"], ledger["beforeSha256"])
    ledger_after = (True, ledger["afterSha256"])
    if recovery and ledger_before != ledger_after:
        ledger_path = ledger["relativePath"]
        if stat_regular_relative(fd, ledger_path)[:2] == ledger_after:
            # The ledger is published only after all replacements and beforeLedger
            # removals finish, so a committed new ledger means post-commit target
            # edits are normal activity rather than a torn-commit conflict.
            data = read_file_relative(fd, ledger_path)
            if data is None or sha256_bytes(data) != ledger["afterSha256"]:
                raise RecoveryError("concurrent ledger edit")
            validate_ledger(parse_json_strict(data, ledger_path))
            removals = [
                item
                for item in journal["removals"]
                if item["phase"] == "afterLedger" and pending(item)
            ]
            return [], removals, None

    writes = [item for item in journal["replacements"] if pending(item)]
    removals = [item for item in journal["removals"] if pending(item)]
    return writes, removals, ledger if pending(ledger) else None


def _finish(
    fd: int,
    writes: list[Entry],
    removals: list[Entry],
    ledger: Entry | None,
    *,
    recovery: bool,
    crash_hook: CrashHook | None,
) -> None:
    def checkpoint(name: str) -> None:
        if crash_hook:
            crash_hook(name)

    def publish(entry: Entry) -> None:
        replace_relative(
            fd,
            entry["stagedRelativePath"],
            entry["relativePath"],
            mode=int(entry["permissions"], 8),
        )

    def remove(phase: str, hook: str) -> None:
        for entry in removals:
            if entry["phase"] == phase:
                unlink_relative(fd, entry["relativePath"])
                if not recovery:
                    checkpoint(f"{hook}:{entry['relativePath']}")

    for entry in writes:
        publish(entry)
        prefix = "recovery_after_replace" if recovery else "after_replace"
        checkpoint(f"{prefix}:{entry['relativePath']}")
    remove("beforeLedger", "after_remove")
    if not recovery:
        checkpoint("after_targets_before_ledger")
    if ledger is not None:
        publish(ledger)
        fsync_dir_relative(fd, ())
        checkpoint(
            "recovery_after_ledger"
            if recovery
            else "after_ledger_before_journal_unlink"
        )
    remove("afterLedger", "after_post_ledger_remove")
    unlink_relative(fd, JOURNAL_FILENAME)
    fsync_dir_relative(fd, ())


def recover_pending_commit(
    state_dir_fd: int,
    *,
    crash_hook: CrashHook | None = None,
    reserved_relative_paths: tuple[str, ...] = (),
) -> bool:
    data = read_file_relative(state_dir_fd, JOURNAL_FILENAME)
    if data is None:
        return False
    try:
        journal = parse_json_strict(data, JOURNAL_FILENAME)
        _validate_journal(journal, reserved_relative_paths)
        pending = _preflight(state_dir_fd, journal, recovery=True)
    except RecoveryError:
        raise
    except (ReconcileError, OSError, TypeError, ValueError, RecursionError) as exc:
        raise RecoveryError("cannot validate pending commit") from exc
    _finish(state_dir_fd, *pending, recovery=True, crash_hook=crash_hook)
    # A before and after fingerprint may coincide. The stage in that case was
    # not consumed. Only remove paths validated against this transaction's ID.
    for item in [*journal["replacements"], journal["ledger"]]:
        unlink_relative(state_dir_fd, item["stagedRelativePath"], missing_ok=True)
    return True


def cleanup_orphaned_staging(
    state_dir_fd: int, directories: set[tuple[str, ...]]
) -> None:
    if has_pending_journal(state_dir_fd):
        return
    for directory in sorted(directories):
        for name in list_dir_names_relative(state_dir_fd, directory):
            if name == JOURNAL_FILENAME or not name.startswith(
                (STAGE_PREFIX, COMMIT_STAGE_PREFIX)
            ):
                continue
            path = "/".join((*directory, name))
            try:
                # The filesystem layer rejects non-regular entries without following them.
                unlink_relative(state_dir_fd, path, missing_ok=True)
            except PathSafetyError:
                continue


def commit_two_phase(
    state_dir_fd: int,
    replacements: list[StagedReplacement],
    removals: list[StagedRemoval],
    ledger_bytes: bytes,
    ledger_before_exists: bool,
    ledger_before_sha256: str | None,
    *,
    crash_hook: CrashHook | None = None,
) -> None:
    if has_pending_journal(state_dir_fd):
        raise RecoveryError("pending journal must be recovered first")
    token = secrets.token_hex(16)
    ledger = StagedReplacement(
        "ledger",
        LEDGER_FILENAME,
        ledger_bytes,
        LEDGER_MODE,
        0o700,
        ledger_before_exists,
        ledger_before_sha256,
    )
    writes = [*replacements, ledger]
    journal = _journal(token, writes, removals)
    _validate_journal(journal)
    stages = []
    temp = f"{COMMIT_STAGE_PREFIX}{token}.tmp"
    try:
        for write, entry in zip(writes, [*journal["replacements"], journal["ledger"]]):
            path = entry["stagedRelativePath"]
            write_staged_file(
                state_dir_fd, path, write.data, write.mode, dir_mode=write.dir_mode
            )
            stages.append(path)
        if crash_hook:
            crash_hook("after_stage_files")
        write_staged_file(state_dir_fd, temp, serialize_json(journal), JOURNAL_MODE)
        stages.append(temp)
        pending = _preflight(state_dir_fd, journal, recovery=False)
        if has_pending_journal(state_dir_fd):
            raise RecoveryError("concurrent journal publication")
    except (OSError, ReconcileError):
        for path in stages:
            unlink_relative(state_dir_fd, path, missing_ok=True)
        raise
    # From the first attempt at publishing, even an fsync failure may mean
    # the journal is visible. Its stages belong to recovery, not to cleanup.
    replace_relative(state_dir_fd, temp, JOURNAL_FILENAME, mode=JOURNAL_MODE)
    fsync_dir_relative(state_dir_fd, ())
    if crash_hook:
        crash_hook("after_journal_write")
    _finish(state_dir_fd, *pending, recovery=False, crash_hook=crash_hook)
