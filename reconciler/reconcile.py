"""Plan changes once from a locked snapshot. Diff uses the same planner without writes."""

from __future__ import annotations

import os
import sys
from collections import Counter
from collections.abc import Hashable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .canonical import (
    ABSENT,
    ABSENT_JSON,
    canonical_json,
    canonical_keybinding_identity,
    canonical_shortcut,
    forms_include_absent,
    json_equal,
    matches_expected_forms,
    normalize_sha256,
    normalize_when,
    parse_json_strict,
    serialize_json,
    sha256_bytes,
)
from .commit import (
    CrashHook,
    StagedRemoval,
    StagedReplacement,
    cleanup_orphaned_staging,
    commit_two_phase,
    has_pending_journal,
    recover_pending_commit,
)
from .errors import ConflictError, UsageError, ValidationError
from .fs import (
    list_dir_names_relative,
    open_state_dir,
    read_external_regular_file,
    read_file_relative,
    stat_regular_relative,
)
from .ledger import (
    completed_migrations,
    created_parents,
    empty_ledger,
    ledger_snapshot,
    legacy_markers,
    merge_targets,
    path_identity,
    unit_key,
)
from .locking import ProfileLock, ServerOwnerDbGuard
from .validation import (
    MAX_KEYBINDINGS,
    MAX_THEMES_TOTAL_BYTES,
    resolve_theme_target,
    validate_compiled_manifest,
    validate_ledger,
    validate_relative_path,
    validate_theme_bytes,
)

APPLIED = "applied"
PRESERVED_USER_EDIT = "preserved-user-edit"
RETIRED = "retired"
MIGRATED = "migrated"
UNCHANGED = "unchanged"
ACTIONS = (APPLIED, PRESERVED_USER_EDIT, RETIRED, MIGRATED, UNCHANGED)
MEMBER_STRATEGIES = ("setMembers", "keybindingRules")


@dataclass(frozen=True)
class ReconcileEvent:
    kind: str
    id: str
    target: str
    relative_path: str
    path: list[str]
    mode: str | None
    strategy: str
    action: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "target": self.target,
            "relativePath": self.relative_path,
            "path": self.path,
            "mode": self.mode,
            "strategy": self.strategy,
            "action": self.action,
        }


@dataclass(frozen=True)
class ReconcileResult:
    events: list[ReconcileEvent]
    summary: dict[str, int]
    has_changes: bool
    pending_recovery: bool
    recovered: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "events": [event.to_dict() for event in self.events],
            "summary": self.summary,
            "hasChanges": self.has_changes,
            "pendingRecovery": self.pending_recovery,
            "recovered": self.recovered,
        }


def _result(
    events: list[ReconcileEvent],
    changes: bool,
    *,
    pending: bool = False,
    recovered: bool = False,
) -> ReconcileResult:
    counts = Counter(event.action for event in events)
    return ReconcileResult(
        events, {a: counts[a] for a in ACTIONS}, changes, pending, recovered
    )


def _sha(data: bytes | None) -> str | None:
    return None if data is None else sha256_bytes(data)


def _null_defaults(manifest: dict, target: str) -> frozenset[str]:
    """Settings whose runtime default is ``null``, such as a nullable record.

    Only server settings carry runtime defaults (``t3 policy settings``).
    """
    if target != "serverSettings":
        return frozenset()
    return frozenset(
        name
        for name, entry in manifest["defaults"].items()
        if entry.get("hasDefault") is True and entry["value"] is None
    )


def _get(
    root: Any,
    path: list[str] | tuple[str, ...],
    nullable: frozenset[str] = frozenset(),
) -> Any:
    """A ``null`` ancestor in ``nullable`` holds its runtime default, which has
    no children; any other non-object ancestor is a conflict."""
    for depth, segment in enumerate(path):
        if root is ABSENT:
            break
        if root is None and ".".join(path[:depth]) in nullable:
            return ABSENT
        if not isinstance(root, dict):
            raise ConflictError("a managed path has a non-object ancestor")
        root = root.get(segment, ABSENT)
    return root


def _unwrap_client_settings(doc: dict) -> dict:
    wrapped = doc["settings"]
    if not isinstance(wrapped, dict):
        raise ConflictError("clientSettings: malformed legacy settings wrapper")
    flat = {key: value for key, value in doc.items() if key != "settings"}
    if any(not json_equal(wrapped[k], flat[k]) for k in wrapped.keys() & flat.keys()):
        raise ConflictError("clientSettings: ambiguous wrapped/flat collision")
    return {**flat, **wrapped}


@dataclass
class _Document:
    spec: dict
    original: bytes | None
    root: Any
    parents: set[tuple[str, ...]]
    modified: bool = False
    nullable: frozenset[str] = frozenset()

    @property
    def relative_path(self) -> str:
        return self.spec["relativePath"]

    @classmethod
    def read(
        cls,
        fd: int | None,
        spec: dict,
        parents: set[tuple[str, ...]],
        *,
        unwrap: bool,
        nullable: frozenset[str] = frozenset(),
    ) -> _Document:
        path = spec["relativePath"]
        data = read_file_relative(fd, path) if fd is not None else None
        obj = spec["format"] == "json-object"
        if data is None:
            return cls(spec, None, {} if obj else ABSENT, set(), nullable=nullable)
        root = parse_json_strict(data, path)
        if not isinstance(root, dict if obj else list):
            raise ConflictError(f"{path}: unexpected JSON root type")
        if obj and unwrap and "settings" in root:
            return cls(
                spec, data, _unwrap_client_settings(root), parents, True, nullable
            )
        return cls(spec, data, root, parents, nullable=nullable)

    def get(self, path: list[str] | tuple[str, ...]) -> Any:
        return _get(self.root, path, self.nullable)

    def put(self, path: list[str], value: Any, *, leaves: bool = False) -> None:
        if not path:
            if not isinstance(value, list):
                raise ConflictError("a json-array target requires an array")
            self.root = value
        else:
            parent = self.root
            for index, key in enumerate(path[:-1], 1):
                existing = parent.get(key, ABSENT)
                if existing is ABSENT or (
                    existing is None and ".".join(path[:index]) in self.nullable
                ):
                    parent[key] = {}
                    if leaves:
                        self.parents.add(tuple(path[:index]))
                parent = parent[key]
                if not isinstance(parent, dict):
                    raise ConflictError("a managed path has a non-object ancestor")
            parent[path[-1]] = value
        self.modified = True

    def delete(self, path: list[str], *, prune: bool = False) -> None:
        if self.get(path) is not ABSENT:
            del self.get(path[:-1])[path[-1]]
            self.modified = True
        if prune:
            for depth in range(len(path) - 1, 0, -1):
                parent = tuple(path[:depth])
                if parent not in self.parents:
                    continue
                value = self.get(parent)
                if value is not ABSENT:
                    if value != {}:
                        break
                    del self.get(parent[:-1])[parent[-1]]
                    self.modified = True
                self.parents.discard(parent)

    def replacement(self) -> StagedReplacement:
        return StagedReplacement(
            "target",
            self.relative_path,
            serialize_json(self.root),
            int(self.spec["permissions"], 8),
            int(self.spec.get("dirPermissions", "0755"), 8),
            self.original is not None,
            _sha(self.original),
        )


def _legacy_keys(data: Any, paths: list[list[str]]) -> Iterator[tuple[str, ...]]:
    """Extract keys only. Values in a historical seed map are untrusted live data."""
    fields = ("keys", "seeded", "seededKeys", "entries")
    if (
        isinstance(data, dict)
        and data.keys() <= {"version", "schemaVersion", *fields}
        and any(k in data for k in fields)
    ):
        sources = [data[k] for k in fields if k in data]
    else:
        sources = [data]
    declared = {tuple(p) for p in paths}
    joined: dict[str, list[tuple[str, ...]]] = {}
    for path in declared:
        joined.setdefault(".".join(path), []).append(path)
    for source in sources:
        if not isinstance(source, (dict, list)):
            raise ValidationError("invalid legacy seed ledger")
        for key in source:
            if isinstance(key, str):
                if (key,) in declared:
                    yield (key,)
                    continue
                if key in joined:
                    matches = joined[key]
                    if len(matches) > 1:
                        raise ConflictError("ambiguous dotted legacy seed key")
                    yield matches[0]
                    continue
                key = key.split(".")
            if not isinstance(key, list) or not all(
                isinstance(k, str) and k for k in key
            ):
                raise ValidationError("invalid legacy seed path")
            yield tuple(key)


def _scalar_action(
    record: dict,
    value: Any,
    disk: Any,
    previous: dict | None,
    force: bool,
) -> str:
    """A reset takes precedence over a match with the new runtime's sparse form."""
    if force:
        return UNCHANGED if disk is not ABSENT and json_equal(disk, value) else APPLIED
    forms = record["expectedPersistedForms"]
    if previous is None:
        if matches_expected_forms(disk, forms):
            return UNCHANGED
        return APPLIED if disk is ABSENT else PRESERVED_USER_EDIT
    old = previous["expectedPersistedForms"]
    if disk is ABSENT and not forms_include_absent(old):
        record["expectedPersistedForms"] = old
        return PRESERVED_USER_EDIT
    if matches_expected_forms(disk, forms):
        return UNCHANGED
    if matches_expected_forms(disk, old):
        return APPLIED
    record["expectedPersistedForms"] = old
    return PRESERVED_USER_EDIT


def _identity(member: Any, rules: bool) -> Hashable:
    if not rules:
        return canonical_json(member)
    # Unknown user rules stay in the array, but cannot own a declared identity.
    if not isinstance(member, dict) or not all(
        isinstance(member.get(k), str) for k in ("key", "command")
    ):
        return None
    if "when" in member and not isinstance(member["when"], str):
        return None
    try:
        return canonical_keybinding_identity(member)
    except ValidationError:
        return None


def _canonical_rule(rule: dict) -> dict:
    result = {
        "command": rule["command"].strip(),
        "key": canonical_shortcut(rule["key"]),
    }
    if "when" in rule:
        result["when"] = normalize_when(rule["when"])
    # A bare space chord cannot be round-tripped through a whitespace-delimited
    # shortcut string. Preserve its named spelling in persisted identities.
    if not result["key"].strip() or _identity(result, True) != _identity(rule, True):
        result["key"] = rule["key"]
    return result


def _without_owned(disk: list, owned: set[Hashable], rules: bool) -> list:
    return [member for member in disk if _identity(member, rules) not in owned]


def _check_rule_limit(strategy: str, root: Any) -> None:
    if (
        strategy == "keybindingRules"
        and root is not ABSENT
        and len(root) > MAX_KEYBINDINGS
    ):
        raise ConflictError("merged keybindings exceed the entry limit")


def _merge_members(
    record: dict,
    value: list,
    disk: Any,
    previous: dict | None,
    force: bool,
) -> tuple[str, list]:
    """Merge by identity, but keep the user's original bytes out of both ledger lists."""
    if disk is not ABSENT and not isinstance(disk, list):
        raise ConflictError("expected an array for a member operation")
    rules = record["strategy"] == "keybindingRules"
    current = [] if disk is ABSENT else disk
    old = previous or {}
    present = {_identity(m, rules) for m in current}
    owned = {_identity(m, rules) for m in old.get("ownedMembers", [])}
    declared = {_identity(m, rules) for m in old.get("declaredMembers", [])}
    wanted = {_identity(m, rules): m for m in value}
    removed = owned - wanted.keys()
    merged = _without_owned(current, removed, rules)
    # Relinquish deleted members, even when they are later re-added by the user.
    owned.intersection_update(present, wanted)
    sparse = disk is ABSENT and not force
    reset = (
        sparse
        and previous is not None
        and not forms_include_absent(old["expectedPersistedForms"])
    )
    omitted = sparse and forms_include_absent(record["expectedPersistedForms"])
    if reset:
        record["expectedPersistedForms"] = old["expectedPersistedForms"]
    skipped = reset
    for identity, member in wanted.items():
        if identity in present:
            continue
        if omitted:
            continue
        if reset or (not force and disk is not ABSENT and identity in declared):
            skipped = True
            continue
        merged.append(member)
        owned.add(identity)
    record["ownedMembers"] = [
        m for m in record["declaredMembers"] if _identity(m, rules) in owned
    ]
    create = disk is ABSENT and not reset and not omitted
    if create or not json_equal(current, merged):
        return APPLIED, merged
    return (PRESERVED_USER_EDIT if skipped else UNCHANGED), merged


def _retire(doc: _Document, unit: dict) -> str:
    path, retire = unit["path"], unit["retire"]
    if retire == "none":
        return UNCHANGED
    disk = doc.get(path)
    if retire == "removeOwnedMembers":
        if disk is ABSENT:
            return UNCHANGED
        if not isinstance(disk, list):
            return PRESERVED_USER_EDIT
        rules = unit["strategy"] == "keybindingRules"
        owned = {_identity(m, rules) for m in unit.get("ownedMembers", [])}
        remaining = _without_owned(disk, owned, rules)
        if len(remaining) == len(disk):
            return UNCHANGED
        _check_rule_limit(unit["strategy"], remaining)
        doc.put(path, remaining)
    else:
        if unit["mode"] == "default" and not matches_expected_forms(
            disk, unit["expectedPersistedForms"]
        ):
            if disk is ABSENT and unit["strategy"] == "leaves":
                doc.delete(path, prune=True)
            return PRESERVED_USER_EDIT
        doc.delete(path, prune=unit["strategy"] == "leaves")
    return RETIRED


def _units(manifest: dict) -> Iterator[tuple[dict, dict]]:
    for op in manifest["operations"]:
        for unit in op.get("leafUnits", [op]):
            yield op, unit


@dataclass(frozen=True)
class _Selection:
    operations: set[str]
    themes: set[str]


def _select(manifest: dict, requested: list[str] | None, adopt_all: bool) -> _Selection:
    operations = {op["id"]: op["mode"] for op in manifest["operations"]}
    themes = {k: v.get("mode", "enforce") for k, v in manifest["themes"].items()}
    if adopt_all:
        return _Selection(
            {k for k, mode in operations.items() if mode == "default"},
            {k for k, mode in themes.items() if mode == "default"},
        )
    selected = _Selection(set(), set())
    for name in requested or []:
        if name in operations:
            mode = operations[name]
            selected.operations.add(name)
        else:
            theme = (
                name.removeprefix("theme:")
                if name.startswith("theme:")
                else name.removeprefix("themes.")
            )
            if theme not in themes:
                raise ValidationError("unknown operation or theme ID")
            mode = themes[theme]
            selected.themes.add(theme)
        if mode == "seedOnce":
            raise ValidationError("cannot adopt a seedOnce declaration")
    return selected


class _Plan:
    def __init__(
        self,
        fd: int | None,
        manifest: dict,
        selection: _Selection,
        reserved: list[str],
    ):
        self.fd = fd
        self.manifest = manifest
        self.selection = selection
        previous, self.before = ledger_snapshot(fd) if fd is not None else (None, None)
        self.previous = empty_ledger(manifest["runtimeVersion"])
        if previous is not None:
            self.previous.update(previous)
        self.ledger = empty_ledger(manifest["runtimeVersion"])
        self.ledger["targets"] = merge_targets(self.previous, manifest, reserved)
        self.ledger["seededUnits"] = dict(self.previous["seededUnits"])
        self.ledger["completedMigrations"] = list(self.previous["completedMigrations"])
        self.legacy = legacy_markers(self.previous)
        self.events: list[ReconcileEvent] = []
        self.replacements: list[StagedReplacement] = []
        self.removals: list[StagedRemoval] = []
        self.directories: set[tuple[str, ...]] = {()}
        self.current: dict[str, _Document] = {}
        self.historical: dict[str, _Document] = {}
        self._load_documents()
        self._migrate()
        self._retire_units()
        for op, unit in _units(manifest):
            self._apply_unit(op, unit)
        self._finalize_documents()
        self._themes()
        self.ledger["legacySeeded"] = [[t, list(p)] for t, p in sorted(self.legacy)]
        validate_ledger(self.ledger)
        self.changed = bool(
            self.replacements or self.removals or not json_equal(previous, self.ledger)
        )

    def _load_documents(self) -> None:
        unwrap = not any(
            op["target"] == "clientSettings" and op["path"][:1] == ["settings"]
            for op in self.manifest["operations"]
        )
        for target, spec in self.manifest["targets"].items():
            parts = tuple(spec["relativePath"].split("/"))
            if spec["format"] == "theme-files":
                self.directories.add(parts)
                if self.fd is not None:
                    list_dir_names_relative(self.fd, parts)
                continue
            self.directories.add(parts[:-1])
            old = self.previous["targets"].get(target)
            same = old and old["relativePath"] == spec["relativePath"]
            self.current[target] = _Document.read(
                self.fd,
                spec,
                created_parents(self.previous, target) if same else set(),
                unwrap=target == "clientSettings" and unwrap,
                nullable=_null_defaults(self.manifest, target),
            )
            if same:
                self.historical[target] = self.current[target]
        for target in sorted({u["target"] for u in self.previous["units"].values()}):
            if target not in self.historical:
                old = self.previous["targets"][target]
                self.directories.add(tuple(old["relativePath"].split("/")[:-1]))
                self.historical[target] = _Document.read(
                    self.fd,
                    old,
                    created_parents(self.previous, target),
                    unwrap=target == "clientSettings" and unwrap,
                    nullable=_null_defaults(self.manifest, target),
                )

    def _finalize_documents(self) -> None:
        # Keep a parent marker only while a managed leaf can still retire it.
        parents: dict[str, set[tuple[str, ...]]] = {}
        for record in self.ledger["units"].values():
            if record["strategy"] != "leaves":
                continue
            target, path = record["target"], record["path"]
            for depth in range(1, len(path)):
                parent = tuple(path[:depth])
                doc = self.current[target]
                if parent in doc.parents and isinstance(doc.get(parent), dict):
                    parents.setdefault(target, set()).add(parent)
        self.ledger["createdParents"] = {
            target: [list(p) for p in sorted(paths)]
            for target, paths in parents.items()
        }
        docs = {
            doc.relative_path: doc
            for doc in (*self.historical.values(), *self.current.values())
        }
        for doc in docs.values():
            if doc.modified:
                self.replacements.append(doc.replacement())

    def _migrate(self) -> None:
        complete = completed_migrations(self.previous)
        imports: dict[str, bytes | None] = {}
        removals: dict[str, StagedRemoval] = {}
        for migration in self.manifest["migrations"]:
            name, version = migration["id"], migration["version"]
            if (name, version) in complete:
                continue
            target, kind, params = (
                migration["target"],
                migration["kind"],
                migration["params"],
            )
            doc = self.current[target]
            path = params.get("path", [])
            action = UNCHANGED
            if kind == "importLegacySeedLedger":
                rel = params["legacyRelativePath"]
                if rel not in imports:
                    imports[rel] = (
                        read_file_relative(self.fd, rel)
                        if self.fd is not None
                        else None
                    )
                data = imports[rel]
                if data is not None:
                    paths = [
                        op["path"]
                        for op in self.manifest["operations"]
                        if op["target"] == target
                    ]
                    paths += [
                        leaf["path"]
                        for op, leaf in _units(self.manifest)
                        if op["target"] == target and op["strategy"] == "leaves"
                    ]
                    for key in _legacy_keys(parse_json_strict(data, rel), paths):
                        self.legacy.add((target, key))
                    if params.get("deleteAfterImport", False):
                        removals[rel] = StagedRemoval(
                            "legacy", rel, True, sha256_bytes(data), "afterLedger"
                        )
                    action = MIGRATED
            else:
                disk = doc.get(path)
                if disk is not ABSENT and (
                    "onlyIfValueEquals" not in params
                    or json_equal(disk, params["onlyIfValueEquals"])
                ):
                    doc.delete(path)
                    action = MIGRATED
            self.ledger["completedMigrations"].append({"id": name, "version": version})
            complete.add((name, version))
            self.events.append(
                ReconcileEvent(
                    "migration",
                    name,
                    target,
                    doc.relative_path,
                    path,
                    None,
                    kind,
                    action,
                )
            )

        self.removals.extend(removals.values())

    def _retire_units(self) -> None:
        active: set[tuple[str, ...]] = set()
        ancestors: set[tuple[str, ...]] = set()
        for op, unit in _units(self.manifest):
            key = (op["target"], *unit["path"])
            active.add(key)
            ancestors.update(key[:depth] for depth in range(1, len(key)))
        for old in self.previous["units"].values():
            target = old["target"]
            doc = self.historical[target]
            key = (target, *old["path"])
            if doc is self.current.get(target):
                if any(key[:depth] in active for depth in range(len(key), 0, -1)):
                    continue
                if key in ancestors:
                    current = doc.get(old["path"])
                    if current is ABSENT or isinstance(current, dict):
                        continue
            action = _retire(doc, old)
            self.events.append(
                ReconcileEvent(
                    "unit",
                    old["operationId"],
                    target,
                    doc.relative_path,
                    old["path"],
                    old["mode"],
                    old["strategy"],
                    action,
                )
            )

    def _project_ancestor_forms(
        self, doc: _Document, ancestor_path: list[str], ancestor_forms: list[Any], rest: list[str]
    ) -> list[Any]:
        forms: list[Any] = []
        seen: set[str] = set()
        for form in ancestor_forms:
            if json_equal(form, ABSENT_JSON):
                projected: Any = ABSENT_JSON
            else:
                node: Any = form
                for index, segment in enumerate(rest):
                    if node is None and ".".join([*ancestor_path, *rest[:index]]) in doc.nullable:
                        node = ABSENT
                        break
                    if not isinstance(node, dict) or segment not in node:
                        node = ABSENT
                        break
                    node = node[segment]
                projected = ABSENT_JSON if node is ABSENT else node
            token = canonical_json(projected)
            if token not in seen:
                seen.add(token)
                forms.append(projected)
        return forms

    def _inherited_previous(self, target: str, path: list[str]) -> dict | None:
        doc = self.current[target]
        if self.historical.get(target) is not doc:
            return None
        for depth in range(len(path) - 1, 0, -1):
            ancestor_path = path[:depth]
            ancestor = self.previous["units"].get(unit_key(target, ancestor_path))
            if ancestor is None:
                continue
            forms = self._project_ancestor_forms(
                doc, ancestor_path, ancestor["expectedPersistedForms"], path[depth:]
            )
            if any(not json_equal(form, ABSENT_JSON) for form in forms):
                return {**ancestor, "path": path, "expectedPersistedForms": forms}
        return None

    def _ancestor_seeded(self, target: str, path: list[str]) -> bool:
        doc = self.current[target]
        if self.historical.get(target) is not doc:
            return False
        for depth in range(len(path) - 1, 0, -1):
            ancestor_path = path[:depth]
            if (target, tuple(ancestor_path)) in self.legacy:
                return True
            ancestor = self.previous["seededUnits"].get(unit_key(target, ancestor_path))
            if ancestor is None:
                continue
            forms = self._project_ancestor_forms(
                doc, ancestor_path, ancestor["expectedPersistedForms"], path[depth:]
            )
            if any(not json_equal(form, ABSENT_JSON) for form in forms):
                return True
        return False

    def _apply_unit(self, op: dict, unit: dict) -> None:
        target, path = op["target"], unit["path"]
        mode, strategy = op["mode"], op["strategy"]
        doc = self.current[target]
        key = unit_key(target, path)
        previous = (
            self.previous["units"].get(key)
            if self.historical.get(target) is doc
            else None
        )
        if previous is None:
            previous = self._inherited_previous(target, path)
        disk = doc.get(path)
        forms, value = unit["expectedPersistedForms"], unit["value"]
        record = {
            "target": target,
            "path": path,
            "operationId": op["id"],
            "mode": mode,
            "strategy": strategy,
            "retire": op["retire"],
            "expectedPersistedForms": forms,
        }
        if strategy in MEMBER_STRATEGIES:
            record["declaredMembers"] = (
                [_canonical_rule(m) for m in value]
                if strategy == "keybindingRules"
                else value
            )
            record["ownedMembers"] = []
        marker = (target, tuple(path))
        legacy = marker in self.legacy
        force = mode == "enforce" or op["id"] in self.selection.operations
        seeded = self.ledger["seededUnits"]
        inherited_non_absent = previous is not None and any(
            not json_equal(form, ABSENT_JSON) for form in previous["expectedPersistedForms"]
        )
        already_seeded = (
            key in seeded
            or legacy
            or key in self.previous["units"]
            or inherited_non_absent
            or self._ancestor_seeded(target, path)
        )
        if mode == "seedOnce" and already_seeded:
            action = (
                UNCHANGED
                if matches_expected_forms(disk, forms)
                else PRESERVED_USER_EDIT
            )
            seeded.setdefault(key, record)
        elif mode == "default" and not force and previous is None and legacy:
            if disk is not ABSENT and matches_expected_forms(disk, forms):
                self.ledger["units"][key] = record
                self.legacy.remove(marker)
                action = UNCHANGED
            else:
                action = PRESERVED_USER_EDIT
        else:
            if strategy in MEMBER_STRATEGIES:
                action, value = _merge_members(
                    record, value, disk, previous, force or mode == "seedOnce"
                )
            elif mode == "seedOnce" and disk is ABSENT:
                action = APPLIED
            else:
                action = _scalar_action(record, value, disk, previous, force)
            if action == APPLIED:
                doc.put(path, value, leaves=strategy == "leaves")
            if mode == "seedOnce":
                seeded[key] = record
            else:
                self.ledger["units"][key] = record
                self.legacy.discard(marker)
        _check_rule_limit(strategy, doc.root)
        self.events.append(
            ReconcileEvent(
                "unit",
                op["id"],
                target,
                doc.relative_path,
                path,
                mode,
                strategy,
                action,
            )
        )

    def _themes(self) -> None:
        resolved = resolve_theme_target(self.manifest)
        old = self.previous["themeTarget"]
        current = None
        if resolved:
            target, spec = resolved
            current = {
                "targetId": target,
                "relativePath": spec["relativePath"],
                "permissions": spec["permissions"],
                "dirPermissions": spec.get("dirPermissions", "0755"),
            }
        self.ledger["themeTarget"] = current
        same = old and current and old["relativePath"] == current["relativePath"]
        for name, previous in self.previous["themes"].items():
            if same and name in self.manifest["themes"]:
                continue
            if previous["mode"] == "seedOnce":
                self.ledger["themes"][name] = previous
                if not current:
                    self.ledger["themeTarget"] = old
            else:
                self._retire_theme(name, old, previous)
        remaining = MAX_THEMES_TOTAL_BYTES
        for name, theme in self.manifest["themes"].items():
            data = read_external_regular_file(
                Path(theme["sourcePath"]), max_bytes=remaining
            )
            remaining -= len(data)
            if remaining < 0:
                raise ValidationError("themes exceed the total byte limit")
            digest = validate_theme_bytes(name, data, theme["contentHash"])
            previous = self.previous["themes"].get(name)
            if not same and previous and previous["mode"] != "seedOnce":
                previous = None
            self._apply_theme(
                name, current, theme, previous, data, normalize_sha256(digest)
            )

    def _theme_state(self, target: dict, name: str) -> tuple[str, str | None]:
        directory = target["relativePath"]
        self.directories.add(tuple(directory.split("/")))
        path = f"{directory}/{name}.json"
        digest = (
            stat_regular_relative(self.fd, path)[1] if self.fd is not None else None
        )
        return path, digest

    def _retire_theme(self, name: str, target: dict, old: dict) -> None:
        path, digest = self._theme_state(target, name)
        action = UNCHANGED
        if old["retire"] == "removeFile" and digest is not None:
            if old["mode"] == "enforce" or normalize_sha256(digest) == normalize_sha256(
                old["contentHash"]
            ):
                self.removals.append(
                    StagedRemoval("theme", path, True, digest, "beforeLedger")
                )
                action = RETIRED
            else:
                action = PRESERVED_USER_EDIT
        self.events.append(
            ReconcileEvent(
                "theme",
                name,
                target["targetId"],
                path,
                [],
                old["mode"],
                "theme-files",
                action,
            )
        )

    def _apply_theme(
        self,
        name: str,
        target: dict,
        theme: dict,
        old: dict | None,
        data: bytes,
        digest: str,
    ) -> None:
        path, before = self._theme_state(target, name)
        disk = normalize_sha256(before) if before else None
        prior = normalize_sha256(old["contentHash"]) if old else None
        mode = theme.get("mode", "enforce")
        retire = theme.get("retire", "none" if mode == "seedOnce" else "removeFile")
        record = {"contentHash": digest, "mode": mode, "retire": retire}
        force = mode == "enforce" or name in self.selection.themes
        if mode == "seedOnce":
            record["seeded"] = True
        if disk == digest:
            action = UNCHANGED
        elif (
            force
            or (old is None and disk is None)
            or (mode == "default" and disk == prior)
        ):
            self.replacements.append(
                StagedReplacement(
                    "theme",
                    path,
                    data,
                    int(target["permissions"], 8),
                    int(target["dirPermissions"], 8),
                    before is not None,
                    before,
                )
            )
            action = APPLIED
        else:
            if prior is not None:
                record["contentHash"] = prior
            action = PRESERVED_USER_EDIT
        self.ledger["themes"][name] = record
        self.events.append(
            ReconcileEvent(
                "theme",
                name,
                target["targetId"],
                path,
                [],
                mode,
                "theme-files",
                action,
            )
        )

    def commit(self, fd: int, crash_hook: CrashHook | None) -> None:
        cleanup_orphaned_staging(fd, self.directories)
        if self.changed:
            commit_two_phase(
                fd,
                self.replacements,
                self.removals,
                serialize_json(self.ledger),
                self.before is not None,
                _sha(self.before),
                crash_hook=crash_hook,
            )


def _reserved_paths(state_dir: Path, db: Path | None) -> list[str]:
    if db is None:
        return []
    root = state_dir.resolve()
    database = db.parent.resolve() / db.name
    depth = len(root.parts)
    if path_identity(str(root)) != path_identity(str(Path(*database.parts[:depth]))):
        return []
    relative = "/".join(database.parts[depth:])
    validate_relative_path(relative, "server owner database")
    return [relative]


def _run(
    state_dir: Path,
    manifest_path: Path,
    *,
    server_owner_db: Path | None,
    read_only: bool = False,
    db_lock_timeout: float = 5.0,
    operation_ids: list[str] | None = None,
    adopt_all: bool = False,
    crash_hook: CrashHook | None = None,
) -> ReconcileResult:
    reserved = _reserved_paths(
        Path(state_dir), Path(server_owner_db) if server_owner_db else None
    )
    data = read_external_regular_file(Path(manifest_path), max_bytes=sys.maxsize)
    manifest = validate_compiled_manifest(
        parse_json_strict(data, "compiled manifest"),
        reserved_relative_paths=set(reserved),
    )
    selection = _select(manifest, operation_ids, adopt_all)
    with ExitStack() as stack:
        fd = open_state_dir(Path(state_dir), create=not read_only)
        if fd is not None:
            stack.callback(os.close, fd)
        if read_only:
            # Partial targets and the old ledger are not a coherent snapshot.
            if fd is not None and has_pending_journal(fd):
                return _result([], True, pending=True)
            plan = _Plan(fd, manifest, selection, reserved)
            return _result(plan.events, plan.changed)

        assert fd is not None
        stack.enter_context(ProfileLock(fd))
        if server_owner_db is not None:
            stack.enter_context(
                ServerOwnerDbGuard(server_owner_db, timeout=db_lock_timeout)
            )
        recovered = recover_pending_commit(
            fd,
            crash_hook=crash_hook,
            reserved_relative_paths=tuple(reserved),
        )
        plan = _Plan(fd, manifest, selection, reserved)
        plan.commit(fd, crash_hook)
        return _result(plan.events, plan.changed, recovered=recovered)


def apply_manifest(
    state_dir: Path,
    manifest_path: Path,
    *,
    server_owner_db: Path | None = None,
    db_lock_timeout: float = 5.0,
    verbose: bool = False,
    crash_hook: CrashHook | None = None,
) -> ReconcileResult:
    return _run(
        state_dir,
        manifest_path,
        server_owner_db=server_owner_db,
        db_lock_timeout=db_lock_timeout,
        crash_hook=crash_hook,
    )


def diff_manifest(
    state_dir: Path,
    manifest_path: Path,
    *,
    server_owner_db: Path | None = None,
) -> ReconcileResult:
    return _run(
        state_dir, manifest_path, server_owner_db=server_owner_db, read_only=True
    )


def adopt_manifest(
    state_dir: Path,
    manifest_path: Path,
    *,
    operation_ids: list[str] | None = None,
    adopt_all: bool = False,
    server_owner_db: Path | None = None,
    db_lock_timeout: float = 5.0,
    verbose: bool = False,
    crash_hook: CrashHook | None = None,
) -> ReconcileResult:
    if adopt_all == bool(operation_ids):
        raise UsageError(
            "adopt requires either --all or one or more --operation-id options"
        )
    return _run(
        state_dir,
        manifest_path,
        operation_ids=operation_ids,
        adopt_all=adopt_all,
        server_owner_db=server_owner_db,
        db_lock_timeout=db_lock_timeout,
        crash_hook=crash_hook,
    )
