"""``iced-t3 settings``: T3 server settings, built-in defaults, and Nix ownership."""

from __future__ import annotations

import fnmatch
import json
from typing import Any, TextIO

SERVER_TARGET = "serverSettings"
OWNERSHIPS = ("enforce", "default", "seedOnce", "mixed", "unmanaged")


class OwnershipIndex:
    """Operations of one target, indexed by ``tuple(path)``.

    A setting is owned by an operation whose unit path equals it, is an
    ancestor of it (an atomic ``textGenerationModelSelection`` owns
    ``textGenerationModelSelection.instanceId``), or is a descendant of it
    (``providerInstances.codex`` touches ``providerInstances``). A ``leaves``
    operation owns only its expanded ``leafUnits``, never its whole object.
    """

    def __init__(self, operations: list[dict], target: str = SERVER_TARGET) -> None:
        self._covering: dict[tuple[str, ...], list[dict]] = {}
        self._below: dict[tuple[str, ...], list[dict]] = {}
        for op in operations:
            if op["target"] != target:
                continue
            paths = [tuple(op["path"])]
            covering = [tuple(op["path"])]
            if op["strategy"] == "leaves":
                covering = [tuple(unit["path"]) for unit in op["leafUnits"]]
                paths += covering
            for path in covering:
                self._covering.setdefault(path, []).append(op)
            for path in paths:
                for depth in range(len(path)):
                    self._below.setdefault(path[:depth], []).append(op)

    def operations_for(self, path: tuple[str, ...]) -> list[dict]:
        found: dict[str, dict] = {}
        for depth in range(1, len(path) + 1):
            for op in self._covering.get(path[:depth], ()):
                found[op["id"]] = op
        for op in self._below.get(path, ()):
            found[op["id"]] = op
        return [found[key] for key in sorted(found)]


def ownership_of(ops: list[dict]) -> tuple[str, list[str]]:
    modes = sorted({op["mode"] for op in ops})
    if not modes:
        return "unmanaged", modes
    return (modes[0] if len(modes) == 1 else "mixed"), modes


def matches_filter(name: str, pattern: str | None) -> bool:
    if not pattern:
        return True
    lowered, needle = name.lower(), pattern.lower()
    if any(char in pattern for char in "*?["):
        return fnmatch.fnmatchcase(lowered, needle)
    return needle in lowered


def describe_settings(
    defaults: dict[str, Any], operations: list[dict], pattern: str | None
) -> list[dict[str, Any]]:
    index = OwnershipIndex(operations)
    result = []
    for name in sorted(defaults):
        if not matches_filter(name, pattern):
            continue
        entry = defaults[name]
        ops = index.operations_for(tuple(name.split(".")))
        ownership, modes = ownership_of(ops)
        item: dict[str, Any] = {"name": name, "hasDefault": entry["hasDefault"] is True}
        if item["hasDefault"]:
            item["default"] = entry["value"]
        item.update(
            ownership=ownership,
            modes=modes,
            operationIds=[op["id"] for op in ops],
            sources=sorted({op["source"] for op in ops if op.get("source")}),
        )
        result.append(item)
    return result


def _display(text: str) -> str:
    return text if text.isprintable() else json.dumps(text, ensure_ascii=True)


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def run_settings(
    *,
    defaults: dict[str, Any],
    runtime_version: str,
    manifest: dict | None,
    pattern: str | None,
    as_json: bool,
    out: TextIO,
) -> int:
    operations = manifest["operations"] if manifest is not None else []
    rows = describe_settings(defaults, operations, pattern)
    if as_json:
        document = {
            "runtimeVersion": runtime_version,
            "settingCount": len(defaults),
            "matchedCount": len(rows),
            "settings": rows,
        }
        out.write(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return 0

    counts = {name: 0 for name in OWNERSHIPS}
    for row in rows:
        counts[row["ownership"]] += 1
    summary = ", ".join(f"{name} {counts[name]}" for name in OWNERSHIPS if counts[name])
    header = f"T3 {_display(runtime_version)}: {len(rows)} of {len(defaults)} settings shown"
    if summary:
        header += f" ({summary})"
    if manifest is None:
        header += "; no compiled manifest, so ownership is unknown"
    out.write(header + "\n")
    if not rows:
        out.write("No settings match the filter.\n")
        return 0
    table = [
        (
            _display(row["name"]),
            row["ownership"],
            _compact(row["default"]) if row["hasDefault"] else "(no default)",
        )
        for row in rows
    ]
    name_width = max(len("SETTING"), *(len(name) for name, _, _ in table))
    owner_width = max(len("OWNERSHIP"), *(len(owner) for _, owner, _ in table))
    out.write(f"{'SETTING':<{name_width}}  {'OWNERSHIP':<{owner_width}}  DEFAULT\n")
    for name, owner, default in table:
        out.write(f"{name:<{name_width}}  {owner:<{owner_width}}  {default}\n")
    return 0
