"""Versioned ownership history. Only declarations, never observed values, go here."""

from __future__ import annotations

from itertools import pairwise
from typing import Any
from unicodedata import normalize

from .canonical import canonical_json, parse_json_strict
from .errors import ConflictError
from .fs import read_file_relative
from .validation import validate_ledger

LEDGER_FILENAME = ".iced-t3-ledger.json"
LEDGER_MODE = 0o600


def unit_key(target: str, path: list[str]) -> str:
    return canonical_json([target, path])


def empty_ledger(runtime_version: str) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "runtimeVersion": runtime_version,
        "targets": {},
        "themeTarget": None,
        "units": {},
        "seededUnits": {},
        "legacySeeded": [],
        "themes": {},
        "completedMigrations": [],
        "createdParents": {},
    }


def ledger_snapshot(state_dir_fd: int) -> tuple[dict[str, Any] | None, bytes | None]:
    """Keep the original bytes for the commit fingerprint, without a second read."""
    data = read_file_relative(state_dir_fd, LEDGER_FILENAME)
    if data is None:
        return None, None
    return validate_ledger(parse_json_strict(data, LEDGER_FILENAME)), data


def load_ledger(state_dir_fd: int) -> dict[str, Any] | None:
    return ledger_snapshot(state_dir_fd)[0]


def completed_migrations(ledger: dict) -> set[tuple[str, int]]:
    return {(m["id"], m["version"]) for m in ledger["completedMigrations"]}


def legacy_markers(ledger: dict) -> set[tuple[str, tuple[str, ...]]]:
    return {(target, tuple(path)) for target, path in ledger["legacySeeded"]}


def created_parents(ledger: dict, target: str) -> set[tuple[str, ...]]:
    return {tuple(path) for path in ledger["createdParents"].get(target, [])}


def path_identity(relative_path: str) -> tuple[str, ...]:
    """Also reject aliases on case-insensitive, normalization-insensitive volumes."""
    return tuple(normalize("NFD", part.casefold()) for part in relative_path.split("/"))


def check_distinct_paths(paths: list[str]) -> None:
    ordered = sorted(map(path_identity, paths))
    for parent, child in pairwise(ordered):
        if child[: len(parent)] == parent:
            raise ConflictError("overlapping profile paths")


def merge_targets(previous: dict, manifest: dict, reserved: list[str]) -> dict:
    """Return descriptors to persist. The caller still retires via the old map.

    A move is a retirement at the old location and a fresh declaration at the
    new one. Never let a retirement act on a different target's current file.
    """
    current = manifest["targets"]
    paths = [spec["relativePath"] for spec in current.values()]
    paths.extend(reserved)
    paths.extend(
        {
            m["params"]["legacyRelativePath"]
            for m in manifest["migrations"]
            if m["kind"] == "importLegacySeedLedger"
        }
    )
    merged = dict(current)
    historical = {u["target"] for u in previous["seededUnits"].values()}
    historical.update(t for t, _ in previous["legacySeeded"])
    old_targets = dict(previous["targets"])
    theme = previous["themeTarget"]
    if theme and any(
        entry["mode"] != "seedOnce" for entry in previous["themes"].values()
    ):
        old_theme = old_targets.setdefault(
            theme["targetId"], {**theme, "format": "theme-files"}
        )
        if (
            old_theme["format"] != "theme-files"
            or old_theme["relativePath"] != theme["relativePath"]
        ):
            raise ConflictError("inconsistent historical theme target")
    for target, old in old_targets.items():
        new = current.get(target)
        if new and new["relativePath"] == old["relativePath"]:
            if old["format"] != new["format"]:
                raise ConflictError("target format changed in place")
        else:
            paths.append(old["relativePath"])
            if not new and target in historical:
                merged[target] = old
    check_distinct_paths(paths)
    return merged
