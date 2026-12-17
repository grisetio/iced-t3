"""Fail-closed validators for the compiled v1 manifest and the reconciler ledger.

Only v1 contract constants live here (reserved theme IDs, size caps, reserved
internal file names). No T3 setting or target names are hardcoded. Error
messages name locations only and never echo values.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from reconciler.canonical import (
    canonical_json,
    canonical_keybinding_identity,
    expand_leaves,
    is_absent_sentinel_json,
    normalize_sha256,
    parse_json_strict,
    sha256_bytes,
)
from reconciler.errors import ValidationError

RESERVED_INTERNAL_NAMES: frozenset[str] = frozenset(
    {".iced-t3.lock", ".iced-t3-ledger.json", ".iced-t3-commit.json"}
)
RESERVED_INTERNAL_PREFIXES: tuple[str, ...] = (".iced-t3-stage.", ".iced-t3-commit.")
RESERVED_THEMES: frozenset[str] = frozenset(
    {
        "system",
        "light",
        "dark",
        "t3-code",
        "t3-chat",
        "grove",
        "ocean",
        "ember",
        "iris",
        "t3-chat-dark",
        "t3-grove",
        "t3-ocean",
        "t3-ember",
        "t3-iris",
    }
)
MAX_KEYBINDINGS = 256
MAX_THEMES = 32
MAX_THEMES_TOTAL_BYTES = 2 * 1024 * 1024
VALID_MODES = frozenset({"enforce", "default", "seedOnce"})
VALID_FORMATS = frozenset({"json-object", "json-array", "theme-files"})
STRATEGY_RETIRE: dict[str, tuple[str, ...]] = {
    "atomic": ("none", "removeKey"),
    "leaves": ("none", "removeKey"),
    "recordEntry": ("none", "removeEntryIfOwned", "removeKey"),
    "setMembers": ("none", "removeOwnedMembers", "removeKey"),
    "keybindingRules": ("none", "removeOwnedMembers"),
}
THEME_RETIRE = ("none", "removeFile")
MIGRATION_KINDS = frozenset({"importLegacySeedLedger", "removeKey", "removeRecordEntry"})

_TARGET_ID_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}")
_THEME_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_OCTAL_RE = re.compile(r"0[0-7]{3}")
_UNSAFE_PATH_CHARS_RE = re.compile(r"[\\\x00-\x1f]")


# ---------------------------------------------------------------------------
# Small helpers


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ValidationError(message)


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _fields(
    value: Any, where: str, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> dict[str, Any]:
    _require(isinstance(value, dict), f"{where}: expected an object")
    keys = set(value)
    missing = set(required) - keys
    extra = keys - set(required) - set(optional)
    _require(not missing, f"{where}: missing field(s) {', '.join(sorted(missing))}")
    _require(not extra, f"{where}: unknown field(s) {', '.join(sorted(map(str, extra)))}")
    return value


def _is_int(value: Any) -> bool:
    return type(value) is int


def _check_json_value(value: Any, where: str, depth: int = 0) -> None:
    """Reject anything that is not a plain, finite JSON value."""
    _require(depth <= 512, f"{where}: value nested too deeply")
    if value is None or isinstance(value, (bool, str, int)):
        return
    if isinstance(value, float):
        _require(math.isfinite(value), f"{where}: non-finite number")
        return
    if isinstance(value, list):
        for item in value:
            _check_json_value(item, where, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _require(isinstance(key, str), f"{where}: non-string object key")
            _check_json_value(item, where, depth + 1)
        return
    raise ValidationError(f"{where}: not a JSON value")


def _contains_absent_sentinel(value: Any) -> bool:
    if isinstance(value, dict):
        return is_absent_sentinel_json(value) or any(
            _contains_absent_sentinel(child) for child in value.values()
        )
    if isinstance(value, list):
        return any(_contains_absent_sentinel(child) for child in value)
    return False


def _segments(path: Any, where: str, minimum: int) -> tuple[str, ...]:
    _require(
        isinstance(path, list)
        and len(path) >= minimum
        and all(_nonempty(segment) for segment in path),
        f"{where}: path requires at least {minimum} non-empty string segment(s)",
    )
    return tuple(path)


def _is_prefix(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    return len(a) <= len(b) and b[: len(a)] == a


def _folded(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(part.casefold() for part in parts)


def _paths_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """Case-insensitive equality or ancestor/descendant relation."""
    fa, fb = _folded(a), _folded(b)
    return _is_prefix(fa, fb) or _is_prefix(fb, fa)


# ---------------------------------------------------------------------------
# Paths and permissions


def is_reserved_internal_segment(segment: str) -> bool:
    folded = segment.casefold()
    return folded in RESERVED_INTERNAL_NAMES or folded.startswith(
        RESERVED_INTERNAL_PREFIXES
    )


def validate_relative_path(
    value: str, where: str, *, allow_reserved: bool = False
) -> tuple[str, ...]:
    """Validate a ``relativePath`` under stateDir and return its segments.

    Mirrors the schema ``relativePath`` pattern: no leading, trailing, or doubled
    ``/``, no ``\\``, no ``.``/``..`` segments, no ASCII control characters.
    """
    _require(
        isinstance(value, str)
        and value != ""
        and _UNSAFE_PATH_CHARS_RE.search(value) is None,
        f"{where}: unsafe relative path",
    )
    segments = tuple(value.split("/"))
    _require(
        all(segment not in ("", ".", "..") for segment in segments),
        f"{where}: unsafe relative path",
    )
    if not allow_reserved:
        _require(
            not any(is_reserved_internal_segment(segment) for segment in segments),
            f"{where}: relative path collides with a reserved iced-t3 internal file",
        )
    return segments


def validate_octal_mode(value: str, where: str) -> int:
    _require(
        isinstance(value, str) and _OCTAL_RE.fullmatch(value) is not None,
        f"{where}: invalid octal permissions (expected 0NNN)",
    )
    return int(value, 8)


def _reserved_path_segments(
    reserved_relative_paths: set[str] | None,
) -> list[tuple[str, ...]]:
    return [
        validate_relative_path(path, "reserved path", allow_reserved=True)
        for path in sorted(reserved_relative_paths or ())
    ]


# ---------------------------------------------------------------------------
# Targets


def _validate_target_spec(target_id: Any, spec: Any, where: str) -> tuple[str, ...]:
    _require(
        isinstance(target_id, str) and _TARGET_ID_RE.fullmatch(target_id) is not None,
        f"{where}: invalid target ID",
    )
    _fields(spec, where, ("relativePath", "format", "permissions"), ("dirPermissions",))
    _require(
        isinstance(spec["format"], str) and spec["format"] in VALID_FORMATS,
        f"{where}: invalid format",
    )
    validate_octal_mode(spec["permissions"], f"{where}.permissions")
    if "dirPermissions" in spec:
        validate_octal_mode(spec["dirPermissions"], f"{where}.dirPermissions")
    return validate_relative_path(spec["relativePath"], f"{where}.relativePath")


def _validate_targets(
    targets: Any, where: str, reserved: list[tuple[str, ...]], *, allow_empty: bool
) -> dict[str, tuple[str, ...]]:
    _require(
        isinstance(targets, dict) and (allow_empty or targets),
        f"{where} must be a non-empty object",
    )
    paths: dict[str, tuple[str, ...]] = {}
    for target_id, spec in targets.items():
        twhere = f"{where}.{target_id}"
        segments = _validate_target_spec(target_id, spec, twhere)
        for other, other_segments in paths.items():
            _require(
                not _paths_overlap(segments, other_segments),
                f"{twhere}: relativePath collides with {where}.{other}",
            )
        for reserved_segments in reserved:
            _require(
                not _paths_overlap(segments, reserved_segments),
                f"{twhere}: relativePath collides with a reserved path",
            )
        paths[target_id] = segments
    return paths


def resolve_theme_target(manifest: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    found = [
        (target_id, spec)
        for target_id, spec in manifest.get("targets", {}).items()
        if isinstance(spec, dict) and spec.get("format") == "theme-files"
    ]
    _require(len(found) <= 1, "targets: more than one theme-files target")
    return found[0] if found else None


# ---------------------------------------------------------------------------
# Operations


def _validate_keybinding_rules(value: Any, where: str) -> None:
    _require(
        isinstance(value, list) and len(value) <= MAX_KEYBINDINGS,
        f"{where}: expected an array of at most {MAX_KEYBINDINGS} keybinding rules",
    )
    seen: set[tuple[str, tuple[str, ...], str | None]] = set()
    for index, rule in enumerate(value):
        rwhere = f"{where} rule {index}"
        _fields(rule, rwhere, ("key", "command"), ("when",))
        # A canonical key may be the literal space key " ", so the key only
        # needs to be non-empty and parseable; command and when need content.
        _require(
            isinstance(rule["key"], str)
            and rule["key"] != ""
            and _nonempty(rule["command"])
            and ("when" not in rule or _nonempty(rule["when"])),
            f"{rwhere}: expected non-empty strings",
        )
        identity = canonical_keybinding_identity(rule)
        _require(identity not in seen, f"{rwhere}: duplicate keybinding rule")
        seen.add(identity)


def _validate_forms(forms: Any, value: Any, where: str) -> None:
    _require(
        isinstance(forms, list) and forms,
        f"{where}: expectedPersistedForms must be a non-empty array",
    )
    _check_json_value(forms, f"{where}.expectedPersistedForms")
    canonical_value = canonical_json(value)
    _require(
        any(
            not is_absent_sentinel_json(form) and canonical_json(form) == canonical_value
            for form in forms
        ),
        f"{where}: expectedPersistedForms must include the declared value",
    )


def _validate_operation(
    op: Any, index: int, targets: dict[str, Any]
) -> tuple[str, list[tuple[str, ...]]]:
    where = f"operations[{index}]"
    _fields(
        op,
        where,
        ("id", "target", "path", "mode", "strategy", "value", "expectedPersistedForms", "retire"),
        ("leafUnits", "source", "allowExternalInstance"),
    )
    _require(_nonempty(op["id"]), f"{where}: invalid operation id")
    target = op["target"]
    _require(
        isinstance(target, str)
        and target in targets
        and targets[target]["format"] != "theme-files",
        f"{where}: unknown target or theme-files target",
    )
    is_array = targets[target]["format"] == "json-array"
    strategy, mode, retire, value = op["strategy"], op["mode"], op["retire"], op["value"]
    path = _segments(op["path"], where, 0 if is_array else 1)
    where = f"{where} ({op['id']})"
    _require(not is_array or path == (), f"{where}: json-array requires path []")
    _require(
        "source" not in op or _nonempty(op["source"]),
        f"{where}: source must be a non-empty string",
    )
    _require(
        isinstance(op.get("allowExternalInstance", False), bool),
        f"{where}: allowExternalInstance must be boolean",
    )
    _require(isinstance(mode, str) and mode in VALID_MODES, f"{where}: invalid mode")
    _require(
        isinstance(strategy, str) and strategy in STRATEGY_RETIRE,
        f"{where}: invalid strategy",
    )
    _require(
        isinstance(retire, str) and retire in STRATEGY_RETIRE[strategy],
        f"{where}: retire is incompatible with strategy",
    )
    _require(mode != "seedOnce" or retire == "none", f"{where}: seedOnce requires retire=none")
    _check_json_value(value, f"{where}.value")
    _require(
        not _contains_absent_sentinel(value),
        f"{where}: reserved absence sentinel inside value",
    )

    if is_array:
        _require(
            strategy in ("atomic", "keybindingRules"),
            f"{where}: invalid strategy for json-array target",
        )
        _require(
            strategy != "atomic" or retire == "none",
            f"{where}: atomic json-array requires retire=none",
        )
    else:
        _require(
            strategy != "keybindingRules",
            f"{where}: keybindingRules requires a json-array target",
        )
    if strategy == "keybindingRules":
        _validate_keybinding_rules(value, where)
    elif strategy == "recordEntry":
        _require(
            len(path) >= 2 and isinstance(value, dict),
            f"{where}: recordEntry requires a record path and an object value",
        )
    elif strategy == "leaves":
        _require(
            isinstance(value, dict) and value,
            f"{where}: leaves requires a non-empty object value",
        )
    elif strategy == "setMembers":
        _require(isinstance(value, list), f"{where}: setMembers requires an array value")
        _require(
            len({canonical_json(item) for item in value}) == len(value),
            f"{where}: duplicate set member",
        )

    _validate_forms(op["expectedPersistedForms"], value, where)

    owned = [path]
    if strategy == "leaves":
        _require("leafUnits" in op, f"{where}: leaves requires leafUnits")
        units = op["leafUnits"]
        _require(
            isinstance(units, list) and units,
            f"{where}: leafUnits must be a non-empty array",
        )
        expected = {
            (tuple(leaf_path), canonical_json(leaf_value))
            for leaf_path, leaf_value in expand_leaves(list(path), value)
        }
        actual: set[tuple[tuple[str, ...], str]] = set()
        for uindex, unit in enumerate(units):
            uwhere = f"{where} leafUnits[{uindex}]"
            _fields(unit, uwhere, ("path", "value", "expectedPersistedForms"))
            leaf_path = _segments(unit["path"], uwhere, 1)
            _check_json_value(unit["value"], f"{uwhere}.value")
            _require(
                not _contains_absent_sentinel(unit["value"]),
                f"{uwhere}: reserved absence sentinel inside value",
            )
            _validate_forms(unit["expectedPersistedForms"], unit["value"], uwhere)
            key = (leaf_path, canonical_json(unit["value"]))
            _require(key not in actual, f"{uwhere}: duplicate leaf unit")
            actual.add(key)
            owned.append(leaf_path)
        _require(
            actual == expected,
            f"{where}: leafUnits do not match the expanded leaves of value",
        )
    else:
        _require("leafUnits" not in op, f"{where}: leafUnits is only valid for leaves")
    return target, owned


def _validate_operations(operations: Any, targets: dict[str, Any]) -> None:
    _require(isinstance(operations, list), "operations must be an array")
    ids: set[str] = set()
    owned: list[tuple[str, tuple[str, ...], str]] = []
    for index, op in enumerate(operations):
        target, paths = _validate_operation(op, index, targets)
        _require(op["id"] not in ids, f"operations[{index}]: duplicate operation id")
        ids.add(op["id"])
        owned.extend((target, path, op["id"]) for path in paths)

    # Shorter paths first, so every potential ancestor owner is already indexed.
    owners: dict[tuple[str, tuple[str, ...]], str] = {}
    for target, path, op_id in sorted(owned, key=lambda item: len(item[1])):
        for length in range(len(path) + 1):
            other = owners.get((target, path[:length]))
            _require(
                other is None or other == op_id,
                f"overlapping paths: operation {other} conflicts with operation {op_id}",
            )
        owners[(target, path)] = op_id


# ---------------------------------------------------------------------------
# Themes, migrations, defaults


def effective_theme_mode(spec: dict[str, Any]) -> str:
    return spec.get("mode", "enforce")


def effective_theme_retire(spec: dict[str, Any]) -> str:
    default = "none" if effective_theme_mode(spec) == "seedOnce" else "removeFile"
    return spec.get("retire", default)


def _validate_theme_entry(theme_id: Any, where: str) -> None:
    _require(
        isinstance(theme_id, str) and _THEME_ID_RE.fullmatch(theme_id) is not None,
        f"{where}: invalid theme ID",
    )
    _require(theme_id not in RESERVED_THEMES, f"{where}: reserved built-in theme ID")


def _validate_themes(themes: Any, theme_target: tuple[str, dict[str, Any]] | None) -> None:
    _require(
        isinstance(themes, dict) and len(themes) <= MAX_THEMES,
        f"themes must be an object with at most {MAX_THEMES} entries",
    )
    _require(not themes or theme_target is not None, "themes require a theme-files target")
    for theme_id, spec in themes.items():
        where = f"themes.{theme_id}"
        _validate_theme_entry(theme_id, where)
        _fields(spec, where, ("sourcePath", "contentHash"), ("mode", "retire"))
        source = spec["sourcePath"]
        _require(
            isinstance(source, str)
            and source.startswith("/")
            and len(source) >= 2
            and "\x00" not in source,
            f"{where}: sourcePath must be an absolute path",
        )
        try:
            normalize_sha256(spec["contentHash"])
        except ValidationError:
            raise ValidationError(f"{where}: invalid contentHash") from None
        mode = spec.get("mode", "enforce")
        _require(isinstance(mode, str) and mode in VALID_MODES, f"{where}: invalid mode")
        retire = effective_theme_retire(spec)
        _require(isinstance(retire, str) and retire in THEME_RETIRE, f"{where}: invalid retire")
        _require(
            mode != "seedOnce" or retire == "none",
            f"{where}: seedOnce requires retire=none",
        )


def _validate_migrations(
    migrations: Any,
    targets: dict[str, Any],
    target_paths: dict[str, tuple[str, ...]],
    reserved: list[tuple[str, ...]],
) -> None:
    _require(isinstance(migrations, list), "migrations must be an array")
    seen: set[tuple[str, int]] = set()
    for index, migration in enumerate(migrations):
        where = f"migrations[{index}]"
        _fields(migration, where, ("id", "version", "kind", "target", "params"))
        mid, version = migration["id"], migration["version"]
        _require(
            _nonempty(mid) and _is_int(version) and version >= 1,
            f"{where}: invalid id/version",
        )
        _require((mid, version) not in seen, f"{where}: duplicate migration id/version")
        seen.add((mid, version))
        kind, target, params = migration["kind"], migration["target"], migration["params"]
        _require(isinstance(kind, str) and kind in MIGRATION_KINDS, f"{where}: unknown kind")
        _require(
            isinstance(target, str)
            and target in targets
            and targets[target]["format"] != "theme-files",
            f"{where}: unknown target or theme-files target",
        )
        if kind == "importLegacySeedLedger":
            _fields(params, f"{where}.params", ("legacyRelativePath",), ("deleteAfterImport",))
            legacy = validate_relative_path(
                params["legacyRelativePath"], f"{where}.params.legacyRelativePath"
            )
            for other, other_segments in target_paths.items():
                _require(
                    not _paths_overlap(legacy, other_segments),
                    f"{where}: legacyRelativePath collides with targets.{other}",
                )
            for reserved_segments in reserved:
                _require(
                    not _paths_overlap(legacy, reserved_segments),
                    f"{where}: legacyRelativePath collides with a reserved path",
                )
            _require(
                isinstance(params.get("deleteAfterImport", False), bool),
                f"{where}: deleteAfterImport must be boolean",
            )
        else:
            _require(
                targets[target]["format"] == "json-object",
                f"{where}: {kind} requires a json-object target",
            )
            _fields(params, f"{where}.params", ("path",), ("onlyIfValueEquals",))
            _segments(params["path"], where, 2 if kind == "removeRecordEntry" else 1)
            if "onlyIfValueEquals" in params:
                _check_json_value(params["onlyIfValueEquals"], f"{where}.onlyIfValueEquals")


def _validate_defaults(defaults: Any) -> None:
    _require(isinstance(defaults, dict), "defaults must be an object")
    for name, entry in defaults.items():
        where = f"defaults.{name}"
        _require(isinstance(name, str) and name != "", "defaults: empty setting name")
        _require(isinstance(entry, dict), f"{where}: expected an object")
        if entry.get("hasDefault") is True:
            _fields(entry, where, ("hasDefault", "value"))
            _check_json_value(entry["value"], f"{where}.value")
        else:
            _require(entry.get("hasDefault") is False, f"{where}: invalid hasDefault")
            _fields(entry, where, ("hasDefault",))


# ---------------------------------------------------------------------------
# Compiled manifest


def validate_compiled_manifest(
    manifest: Any, *, reserved_relative_paths: set[str] | None = None
) -> dict[str, Any]:
    """Validate a compiled v1 manifest strictly and return it unchanged.

    Theme ``mode``/``retire`` defaults are not filled in; use
    ``effective_theme_mode`` and ``effective_theme_retire``.
    """
    _fields(
        manifest,
        "manifest",
        (
            "schemaVersion",
            "runtimeVersion",
            "targets",
            "operations",
            "themes",
            "migrations",
            "defaults",
        ),
    )
    _require(
        _is_int(manifest["schemaVersion"]) and manifest["schemaVersion"] == 1,
        "manifest: unsupported schemaVersion (expected 1)",
    )
    _require(_nonempty(manifest["runtimeVersion"]), "manifest: invalid runtimeVersion")
    reserved = _reserved_path_segments(reserved_relative_paths)
    targets = manifest["targets"]
    target_paths = _validate_targets(targets, "targets", reserved, allow_empty=False)
    theme_target = resolve_theme_target(manifest)
    _validate_operations(manifest["operations"], targets)
    _validate_themes(manifest["themes"], theme_target)
    _validate_migrations(manifest["migrations"], targets, target_paths, reserved)
    _validate_defaults(manifest["defaults"])
    return manifest


def validate_theme_bytes(theme_id: str, data: bytes, expected_hash: str) -> str:
    where = f"themes.{theme_id}"
    try:
        normalized = normalize_sha256(expected_hash)
    except ValidationError:
        raise ValidationError(f"{where}: invalid contentHash") from None
    _require(
        sha256_bytes(data) == normalized.removeprefix("sha256:"),
        f"{where}: SHA-256 hash mismatch",
    )
    document = parse_json_strict(data, where)
    _require(isinstance(document, dict), f"{where}: theme file must be a JSON object")
    return normalized


# ---------------------------------------------------------------------------
# Ledger
#
# Ledger document (``.iced-t3-ledger.json``), all keys exact:
#   schemaVersion: 1
#   runtimeVersion: non-empty string
#   units: {unitKey: unit}
#     unit = {target, path, operationId, mode, strategy, retire,
#             expectedPersistedForms, ownedMembers?, declaredMembers?}
#     member lists only for setMembers / keybindingRules units, and
#     ownedMembers must be a subset of declaredMembers when both exist.
#   themes: {themeId: {contentHash, mode, retire, seeded?}}
#   completedMigrations: [{id, version}]
#   targets?: {targetId: targetSpec}         (historical descriptors)
#   themeTarget?: {targetId, relativePath, permissions, dirPermissions} | null
#   seededUnits?: {unitKey: unit with only target and path required}
#   legacySeeded?: [[targetId, [segment, ...]], ...]
#   createdParents?: {targetId: [[segment, ...], ...]}

LEDGER_REQUIRED = ("schemaVersion", "runtimeVersion", "units", "themes", "completedMigrations")
LEDGER_OPTIONAL = ("targets", "themeTarget", "seededUnits", "legacySeeded", "createdParents")
UNIT_REQUIRED = (
    "target",
    "path",
    "operationId",
    "mode",
    "strategy",
    "retire",
    "expectedPersistedForms",
)
UNIT_OPTIONAL = ("ownedMembers", "declaredMembers")
SEEDED_UNIT_REQUIRED = ("target", "path")
SEEDED_UNIT_OPTIONAL = tuple(
    name for name in UNIT_REQUIRED + UNIT_OPTIONAL if name not in SEEDED_UNIT_REQUIRED
)


def _member_identities(members: Any, strategy: str, where: str) -> set[Any]:
    _require(
        strategy in ("setMembers", "keybindingRules"),
        f"{where}: member lists are only valid for setMembers or keybindingRules",
    )
    _require(isinstance(members, list), f"{where}: member list must be an array")
    _check_json_value(members, where)
    if strategy == "keybindingRules":
        _validate_keybinding_rules(members, where)
        return {canonical_keybinding_identity(rule) for rule in members}
    identities = {canonical_json(item) for item in members}
    _require(len(identities) == len(members), f"{where}: duplicate member")
    return identities


def _validate_ledger_unit(unit: Any, where: str, *, seeded: bool) -> tuple[str, tuple[str, ...]]:
    if seeded:
        _fields(unit, where, SEEDED_UNIT_REQUIRED, SEEDED_UNIT_OPTIONAL)
    else:
        _fields(unit, where, UNIT_REQUIRED, UNIT_OPTIONAL)
    target = unit["target"]
    _require(
        isinstance(target, str) and _TARGET_ID_RE.fullmatch(target) is not None,
        f"{where}: invalid target",
    )
    path = _segments(unit["path"], where, 0)
    if "operationId" in unit:
        _require(_nonempty(unit["operationId"]), f"{where}: invalid operationId")
    mode = unit.get("mode")
    if "mode" in unit:
        _require(isinstance(mode, str) and mode in VALID_MODES, f"{where}: invalid mode")
    strategy = unit.get("strategy")
    if "strategy" in unit:
        _require(
            isinstance(strategy, str) and strategy in STRATEGY_RETIRE,
            f"{where}: invalid strategy",
        )
        _require(
            strategy == "keybindingRules" or strategy == "atomic" or path != (),
            f"{where}: empty path requires an array strategy",
        )
        _require(strategy != "recordEntry" or len(path) >= 2, f"{where}: invalid record path")
    if "retire" in unit:
        _require(
            strategy is not None
            and isinstance(unit["retire"], str)
            and unit["retire"] in STRATEGY_RETIRE[strategy],
            f"{where}: retire is incompatible with strategy",
        )
        _require(
            mode != "seedOnce" or unit["retire"] == "none",
            f"{where}: seedOnce requires retire=none",
        )
    if "expectedPersistedForms" in unit:
        forms = unit["expectedPersistedForms"]
        _require(
            isinstance(forms, list) and forms,
            f"{where}: expectedPersistedForms must be a non-empty array",
        )
        _check_json_value(forms, f"{where}.expectedPersistedForms")
    lists = {}
    for name in ("ownedMembers", "declaredMembers"):
        if name in unit:
            _require(strategy is not None, f"{where}: {name} requires a strategy")
            lists[name] = _member_identities(unit[name], strategy, f"{where}.{name}")
    if len(lists) == 2:
        _require(
            lists["ownedMembers"] <= lists["declaredMembers"],
            f"{where}: ownedMembers must be a subset of declaredMembers",
        )
    return target, path


def _validate_ledger_units(units: Any, where: str, *, seeded: bool) -> list[str]:
    _require(isinstance(units, dict), f"{where} must be an object")
    seen: set[tuple[str, tuple[str, ...]]] = set()
    targets_used: list[str] = []
    for key, unit in units.items():
        uwhere = f"{where}[{json.dumps(key)}]"
        _require(isinstance(key, str), f"{where}: invalid unit key")
        identity = _validate_ledger_unit(unit, uwhere, seeded=seeded)
        _require(
            key == canonical_json([identity[0], list(identity[1])]),
            f"{uwhere}: unit key does not match its target and path",
        )
        _require(identity not in seen, f"{uwhere}: duplicate target/path unit")
        seen.add(identity)
        targets_used.append(identity[0])
    return targets_used


def _validate_legacy_seeded(value: Any) -> None:
    where = "ledger.legacySeeded"
    _require(isinstance(value, list), f"{where} must be an array")
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for index, item in enumerate(value):
        iwhere = f"{where}[{index}]"
        _require(
            isinstance(item, list) and len(item) == 2,
            f"{iwhere}: expected a [targetId, path] pair",
        )
        target, path = item
        _require(
            isinstance(target, str) and _TARGET_ID_RE.fullmatch(target) is not None,
            f"{iwhere}: invalid target",
        )
        marker = (target, _segments(path, iwhere, 0))
        _require(marker not in seen, f"{iwhere}: duplicate legacy marker")
        seen.add(marker)


def validate_ledger(data: Any) -> dict[str, Any]:
    """Fail closed on any unknown version, unknown key, or malformed entry."""
    _fields(data, "ledger", LEDGER_REQUIRED, LEDGER_OPTIONAL)
    _require(
        _is_int(data["schemaVersion"]) and data["schemaVersion"] == 1,
        "ledger: unsupported schemaVersion (expected 1)",
    )
    _require(_nonempty(data["runtimeVersion"]), "ledger: invalid runtimeVersion")

    if "targets" in data:
        _validate_targets(data["targets"], "ledger.targets", [], allow_empty=True)

    theme_target = data.get("themeTarget")
    if theme_target is not None:
        where = "ledger.themeTarget"
        _fields(theme_target, where, ("targetId", "relativePath", "permissions", "dirPermissions"))
        _validate_target_spec(
            theme_target["targetId"],
            {
                "relativePath": theme_target["relativePath"],
                "format": "theme-files",
                "permissions": theme_target["permissions"],
                "dirPermissions": theme_target["dirPermissions"],
            },
            where,
        )

    used = _validate_ledger_units(data["units"], "ledger.units", seeded=False)
    if "seededUnits" in data:
        used += _validate_ledger_units(data["seededUnits"], "ledger.seededUnits", seeded=True)
    known_targets = data.get("targets", {})
    _require(
        all(target in known_targets for target in used),
        "ledger: unit references a target missing from ledger.targets",
    )

    themes = data["themes"]
    _require(isinstance(themes, dict), "ledger.themes must be an object")
    _require(
        not themes or theme_target is not None,
        "ledger.themes requires ledger.themeTarget",
    )
    for theme_id, entry in themes.items():
        where = f"ledger.themes.{theme_id}"
        _validate_theme_entry(theme_id, where)
        _fields(entry, where, ("contentHash", "mode", "retire"), ("seeded",))
        try:
            normalize_sha256(entry["contentHash"])
        except ValidationError:
            raise ValidationError(f"{where}: invalid contentHash") from None
        _require(
            isinstance(entry["mode"], str) and entry["mode"] in VALID_MODES,
            f"{where}: invalid mode",
        )
        _require(
            isinstance(entry["retire"], str) and entry["retire"] in THEME_RETIRE,
            f"{where}: invalid retire",
        )
        _require(
            entry["mode"] != "seedOnce" or entry["retire"] == "none",
            f"{where}: seedOnce requires retire=none",
        )
        _require(
            isinstance(entry.get("seeded", True), bool),
            f"{where}: seeded must be boolean",
        )

    completed = data["completedMigrations"]
    _require(isinstance(completed, list), "ledger.completedMigrations must be an array")
    seen: set[tuple[str, int]] = set()
    for index, entry in enumerate(completed):
        where = f"ledger.completedMigrations[{index}]"
        _fields(entry, where, ("id", "version"))
        key = (entry["id"], entry["version"])
        _require(
            _nonempty(key[0]) and _is_int(key[1]) and key[1] >= 1,
            f"{where}: invalid id/version",
        )
        _require(key not in seen, f"{where}: duplicate migration id/version")
        seen.add(key)

    if "legacySeeded" in data:
        _validate_legacy_seeded(data["legacySeeded"])

    if "createdParents" in data:
        created = data["createdParents"]
        _require(isinstance(created, dict), "ledger.createdParents must be an object")
        for key, prefixes in created.items():
            where = f"ledger.createdParents[{json.dumps(key)}]"
            _require(
                isinstance(key, str) and _TARGET_ID_RE.fullmatch(key) is not None,
                "ledger.createdParents: invalid target key",
            )
            _require(isinstance(prefixes, list), f"{where} must be an array")
            # Setting-object paths inside the target document, not file paths.
            unique = {_segments(prefix, where, 1) for prefix in prefixes}
            _require(len(unique) == len(prefixes), f"{where}: duplicate parent path")
    return data
