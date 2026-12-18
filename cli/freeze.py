"""``iced-t3 freeze``: capture live T3 edits as scrubbed Nix declarations.

Pipeline, per target:

1. Read the live file with ``O_NOFOLLOW`` + ``S_ISREG`` (``reconciler.fs``).
2. Scrub secrets, runtime auth state, bookkeeping, and per-project overrides
   (``cli.scrub``), remembering every dropped location.
3. Decompose the scrubbed document against the compiled manifest's operations,
   indexed by ``(target, tuple(path))``. Below a managed path the walk follows
   the manifest's own granularity (operation, leaf unit, set member, rule);
   elsewhere it follows T3's (record entry, dotted default, whole setting), so
   no emitted unit ever overlaps a declared one.
4. Classify each unit with the reconciler's read-only ``diff_manifest`` events:
   ``preserved-user-edit`` is a diverged declaration, ``unchanged`` is managed,
   and a unit without an operation is unmanaged unless it equals T3's built-in
   default.
5. Verify every candidate again with every secret guard, then render Nix or JSON.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reconciler.canonical import (
    ABSENT,
    canonical_json,
    canonical_keybinding_identity,
    expand_leaves,
    json_equal,
    parse_json_strict,
)
from reconciler.errors import ValidationError
from reconciler.fs import open_state_dir, read_file_relative
from reconciler.reconcile import (
    APPLIED,
    PRESERVED_USER_EDIT,
    UNCHANGED,
    _unwrap_client_settings,
    diff_manifest,
)
from reconciler.validation import MAX_KEYBINDINGS

from . import CliError
from .nix_format import Assignment, Comment, ListAssignment, nix_attr_name, render_document
from .scrub import INCOMPLETE, Scrubber, t3_oracle

SERVER = "serverSettings"
DESKTOP = "desktopSettings"
CLIENT = "clientSettings"
KEYBINDINGS = "keybindings"
TARGET_CHOICES = {
    "server": SERVER,
    "desktop": DESKTOP,
    "client": CLIENT,
    "keybindings": KEYBINDINGS,
}
TARGET_ORDER = (SERVER, DESKTOP, CLIENT, KEYBINDINGS)
STANDARD_TARGETS = {
    SERVER: ("settings.json", "json-object"),
    DESKTOP: ("desktop-settings.json", "json-object"),
    CLIENT: ("client-settings.json", "json-object"),
    KEYBINDINGS: ("keybindings.json", "json-array"),
}
NIX_SECTION = {SERVER: "settings", DESKTOP: "desktopSettings", CLIENT: "clientSettings"}
# T3 settings keyed by user-chosen entry IDs; each entry is frozen whole.
RECORD_ROOTS = frozenset(
    {
        "providerInstances",
        "mcpServers",
        "providerModelPreferences",
        "sourceControlHosts",
        "textGenerators",
        "usageLimitSources",
    }
)

UNMANAGED = "unmanaged"
DIVERGED = "diverged"
MANAGED = "managed"
STATUSES = (UNMANAGED, DIVERGED, MANAGED)

# Unit kinds.
VALUE = "value"  # one JSON value replacing whatever is at the path
LEAF = "leaf"  # one leaf inside an existing `leaves` declaration
MEMBERS = "members"  # array members of an existing `setMembers` declaration
RULES = "rules"  # keybinding rules
REMOVED = "removed"  # a declared value the user deleted; nothing to emit
REMOVED_MEMBERS = "removedMembers"  # declared members or rules the user deleted


@dataclass
class Unit:
    target: str
    path: tuple[str, ...]
    status: str
    kind: str
    value: Any = None
    op: dict | None = None
    group: tuple[str, ...] | None = None
    scrubbed: bool = False
    missing_provider: str | None = None
    invalid_selection: bool = False

    def to_json(self) -> dict[str, Any]:
        item: dict[str, Any] = {"target": self.target, "path": list(self.path), "kind": self.kind}
        if self.kind == REMOVED_MEMBERS:
            item["removedCount"] = self.value
        elif self.kind != REMOVED:
            item["value"] = self.value
        if self.op is not None:
            item["operationId"] = self.op["id"]
            item["operationMode"] = self.op["mode"]
            if self.op.get("source"):
                item["source"] = self.op["source"]
        if self.group is not None:
            item["group"] = list(self.group)
        if self.missing_provider is not None:
            item["missingProvider"] = self.missing_provider
        if self.invalid_selection:
            item["invalidSelection"] = True
        item["scrubbed"] = self.scrubbed
        return item


@dataclass
class FreezeResult:
    state_dir: str
    runtime_version: str | None
    targets: list[str]
    mode: str
    include_managed: bool
    units: list[Unit] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    pending_apply: int = 0
    keybindings_op: dict | None = None

    def by_status(self, status: str) -> list[Unit]:
        return [unit for unit in self.units if unit.status == status]


# -- Defaults -------------------------------------------------------------------


class Defaults:
    """Built-in server defaults keyed by dotted T3 setting name."""

    def __init__(self, defaults: dict[str, Any] | None) -> None:
        self.entries = defaults or {}
        self.parents = set()
        for name in self.entries:
            parts = name.split(".")
            self.parents.update(".".join(parts[:depth]) for depth in range(1, len(parts)))

    @staticmethod
    def name(path: tuple[str, ...]) -> str | None:
        # A segment with a dot (an entry ID such as "github.com") has no
        # unambiguous dotted setting name.
        return None if any("." in part for part in path) else ".".join(path)

    def has_children(self, path: tuple[str, ...]) -> bool:
        name = self.name(path)
        return name is not None and name in self.parents

    def lookup(self, path: tuple[str, ...]) -> tuple[bool, Any]:
        """``(found, value)``; composite objects are rebuilt from dotted children
        only when every child has a default and no child is ambiguous."""
        name = self.name(path)
        if name is None:
            return False, None
        entry = self.entries.get(name)
        if entry is not None:
            return (True, entry["value"]) if entry["hasDefault"] else (False, None)
        prefix = name + "."
        children = {
            key[len(prefix) :]: e for key, e in self.entries.items() if key.startswith(prefix)
        }
        if not children:
            return False, None
        composite: dict[str, Any] = {}
        for rest, entry in sorted(children.items()):
            parts = rest.split(".")
            if not entry["hasDefault"] or any(
                prefix + ".".join(parts[:depth]) in self.entries for depth in range(1, len(parts))
            ):
                return False, None
            node = composite
            for part in parts[:-1]:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    return False, None
            node[parts[-1]] = entry["value"]
        return True, composite

    def is_default(self, path: tuple[str, ...], value: Any) -> bool:
        found, default = self.lookup(path)
        return found and json_equal(value, default)


# -- Helpers ----------------------------------------------------------------------


def _get(root: Any, path: tuple[str, ...]) -> Any:
    for segment in path:
        if not isinstance(root, dict):
            return ABSENT
        root = root.get(segment, ABSENT)
    return root


def _is_prefix(prefix: tuple[str, ...], path: tuple[str, ...]) -> bool:
    return len(prefix) <= len(path) and path[: len(prefix)] == prefix


def _valid_path(path: tuple[str, ...]) -> bool:
    return all(isinstance(part, str) and part.strip() for part in path)


class _TargetOps:
    """Manifest operations of one target, indexed by ``tuple(path)``."""

    def __init__(self, operations: list[dict], target: str) -> None:
        self.exact: dict[tuple[str, ...], dict] = {}
        self.leaves: dict[tuple[str, ...], dict] = {}
        self.members: dict[tuple[str, ...], dict] = {}
        self.rules: list[dict] = []
        self.children: dict[tuple[str, ...], set[str]] = {}
        for op in operations:
            if op["target"] != target:
                continue
            path = tuple(op["path"])
            strategy = op["strategy"]
            owned = [path]
            if strategy == "keybindingRules":
                self.rules.append(op)
                continue
            if strategy == "leaves":
                self.leaves[path] = op
                owned += [tuple(unit["path"]) for unit in op["leafUnits"]]
            elif strategy == "setMembers":
                self.members[path] = op
            else:
                self.exact[path] = op
            for item in owned:
                for depth in range(len(item)):
                    self.children.setdefault(item[:depth], set()).add(item[depth])


# -- Object targets -----------------------------------------------------------------


class _ObjectFreezer:
    def __init__(
        self,
        target: str,
        root: dict,
        ops: _TargetOps,
        events: dict[tuple[str, tuple[str, ...]], str],
        defaults: Defaults,
        scrubber: Scrubber,
        result: FreezeResult,
        record_roots: frozenset[str],
    ) -> None:
        self.target = target
        self.root = root
        self.ops = ops
        self.events = events
        self.defaults = defaults if target == SERVER else Defaults(None)
        self.scrubber = scrubber
        self.result = result
        self.record_roots = record_roots if target == SERVER else frozenset()
        dropped = [path for t, path in scrubber.dropped if t == target]
        self.dropped = set(dropped)
        self.dropped_ancestors = {path[:depth] for path in dropped for depth in range(len(path))}

    # Dropped-location bookkeeping.
    def _dropped(self, path: tuple[str, ...]) -> bool:
        return any(path[:depth] in self.dropped for depth in range(1, len(path) + 1))

    def _scrubbed(self, path: tuple[str, ...]) -> bool:
        return path in self.dropped_ancestors

    def _add(self, unit: Unit) -> None:
        unit.scrubbed = self._scrubbed(unit.path)
        self.result.units.append(unit)

    def run(self) -> None:
        for key in sorted(set(self.root) | self.ops.children.get((), set())):
            self._walk((key,), self.root.get(key, ABSENT))

    def _walk(self, path: tuple[str, ...], live: Any) -> None:
        if self._dropped(path):
            return
        if path in self.ops.leaves:
            self._leaves(self.ops.leaves[path], path, live)
        elif path in self.ops.members:
            self._members(self.ops.members[path], path, live)
        elif path in self.ops.exact:
            self._managed(self.ops.exact[path], path, live, kind=VALUE)
        elif path in self.ops.children:
            keys = set(live) if isinstance(live, dict) else set()
            for key in sorted(keys | self.ops.children[path]):
                self._walk(
                    (*path, key), live.get(key, ABSENT) if isinstance(live, dict) else ABSENT
                )
        elif live is not ABSENT:
            for unit_path, value in self._natural_units(path, live):
                self._unmanaged(unit_path, value, kind=VALUE)

    def _natural_units(self, path: tuple[str, ...], value: Any):
        """Split unmanaged territory at T3's own boundaries."""
        if path[-1].endswith("ModelSelection"):
            yield path, value  # always atomic
            return
        if len(path) == 1 and path[0] in self.record_roots and isinstance(value, dict) and value:
            for key in sorted(value):
                yield (*path, key), value[key]
            return
        name = self.defaults.name(path)
        if (
            name is not None
            and name not in self.defaults.entries
            and self.defaults.has_children(path)
        ):
            if isinstance(value, dict):
                for key in sorted(value):
                    yield from self._natural_units((*path, key), value[key])
                return
        yield path, value

    def _unmanaged(
        self,
        path: tuple[str, ...],
        value: Any,
        *,
        kind: str,
        group: tuple[str, ...] | None = None,
        op: dict | None = None,
    ) -> None:
        if self._dropped(path) or self.defaults.is_default(path, value):
            return
        if not _valid_path(path):
            # No declaration can name a blank segment.
            self.scrubber.count("unsupported-path")
            return
        self._add(Unit(self.target, path, UNMANAGED, kind, value, op=op, group=group))

    def _managed(
        self,
        op: dict,
        path: tuple[str, ...],
        live: Any,
        *,
        kind: str,
        group: tuple[str, ...] | None = None,
    ) -> None:
        action = self.events.get((self.target, path))
        if action == PRESERVED_USER_EDIT:
            value, unit_kind = live, kind
            if live is ABSENT:
                # A sparse-save reset: T3 dropped the key, so the live state is
                # the built-in default (when the runtime has one).
                found, default = self.defaults.lookup(path)
                value, unit_kind = (default, kind) if found else (None, REMOVED)
            self._add(Unit(self.target, path, DIVERGED, unit_kind, value, op, group))
        elif action == UNCHANGED:
            if (
                self.result.include_managed
                and live is not ABSENT
                and not self.defaults.is_default(path, live)
            ):
                self._add(Unit(self.target, path, MANAGED, kind, live, op, group))
        elif action == APPLIED:
            self.result.pending_apply += 1

    def _leaves(self, op: dict, path: tuple[str, ...], live: Any) -> None:
        declared = sorted(tuple(unit["path"]) for unit in op["leafUnits"])
        for leaf in declared:
            if not self._dropped(leaf):
                self._managed(op, leaf, _get(self.root, leaf), kind=LEAF, group=path)
        if not isinstance(live, dict):
            return
        try:
            flat = expand_leaves(list(path), live)
        except ValidationError:
            self.scrubber.count("unsupported-path")
            return
        for leaf_path, value in flat:
            leaf = tuple(leaf_path)
            if any(_is_prefix(d, leaf) for d in declared):
                continue  # the declared leaf, or below one, is reported above
            if value == {} and any(_is_prefix(leaf, d) for d in declared):
                continue  # an empty parent of a declared leaf carries nothing
            self._unmanaged(leaf, value, kind=LEAF, group=path, op=op)

    def _members(self, op: dict, path: tuple[str, ...], live: Any) -> None:
        declared = {canonical_json(member) for member in op["value"]}
        current = live if isinstance(live, list) else []
        seen: set[str] = set()
        extra, present = [], []
        for member in current:
            token = canonical_json(member)
            if token in seen:
                continue
            seen.add(token)
            (present if token in declared else extra).append(member)
        if extra:
            self._add(Unit(self.target, path, UNMANAGED, MEMBERS, extra, op, path))
        if present and self.result.include_managed:
            self._add(Unit(self.target, path, MANAGED, MEMBERS, present, op, path))
        if self.events.get((self.target, path)) == PRESERVED_USER_EDIT:
            missing = len(declared - seen)
            if missing:
                self._add(Unit(self.target, path, DIVERGED, REMOVED_MEMBERS, missing, op, path))


# -- Keybindings ------------------------------------------------------------------


def _rule_identity(rule: Any) -> Any:
    if not isinstance(rule, dict) or set(rule) - {"key", "command", "when"}:
        return None
    if not all(isinstance(rule.get(k), str) and rule[k].strip() for k in ("key", "command")):
        return None
    if "when" in rule and not (isinstance(rule["when"], str) and rule["when"].strip()):
        return None
    try:
        return canonical_keybinding_identity(rule)
    except ValidationError:
        return None


def _freeze_keybindings(
    rules: list,
    ops: _TargetOps,
    events: dict[tuple[str, tuple[str, ...]], str],
    scrubber: Scrubber,
    result: FreezeResult,
) -> None:
    declared: dict[Any, dict] = {}
    for op in ops.rules:
        for rule in op["value"]:
            declared.setdefault(_rule_identity(rule), op)
    seen: set[Any] = set()
    unmanaged, managed = [], []
    for rule in rules:
        identity = _rule_identity(rule)
        if identity is None:
            scrubber.count("unsupported-keybinding")
            continue
        if identity in seen:
            continue
        seen.add(identity)
        (managed if identity in declared else unmanaged).append(rule)
    # Unmanaged identities are disjoint from declared ones, so this is the size
    # of the merged rule set after the frozen rules join the declaration.
    if len(unmanaged) + len(declared) > MAX_KEYBINDINGS or len(seen) > MAX_KEYBINDINGS:
        raise CliError(
            f"keybindings: frozen and declared rules would exceed the {MAX_KEYBINDINGS}-rule limit"
        )
    if unmanaged:
        result.units.append(Unit(KEYBINDINGS, (), UNMANAGED, RULES, unmanaged))
    if managed and result.include_managed:
        result.units.append(Unit(KEYBINDINGS, (), MANAGED, RULES, managed))
    for op in ops.rules:
        if events.get((KEYBINDINGS, ())) != PRESERVED_USER_EDIT:
            continue
        missing = sum(1 for rule in op["value"] if _rule_identity(rule) not in seen)
        if missing:
            result.units.append(Unit(KEYBINDINGS, (), DIVERGED, REMOVED_MEMBERS, missing, op))


# -- Entry point ----------------------------------------------------------------------


def _target_spec(manifest: dict | None, target: str) -> tuple[str, str]:
    if manifest is not None and target in manifest["targets"]:
        spec = manifest["targets"][target]
        return spec["relativePath"], spec["format"]
    return STANDARD_TARGETS[target]


def _read_document(fd: int | None, rel_path: str, fmt: str) -> Any:
    data = read_file_relative(fd, rel_path) if fd is not None else None
    if data is None:
        return {} if fmt == "json-object" else []
    try:
        root = parse_json_strict(data, rel_path)
    except ValidationError as error:
        raise CliError(str(error)) from None
    if not isinstance(root, dict if fmt == "json-object" else list):
        raise CliError(f"{rel_path}: unexpected JSON root type")
    return root


def freeze(
    *,
    state_dir: Path,
    manifest: dict | None,
    manifest_path: Path | None,
    defaults: dict[str, Any] | None,
    runtime_version: str | None,
    targets: list[str],
    mode: str,
    include_managed: bool,
) -> FreezeResult:
    result = FreezeResult(str(state_dir), runtime_version, targets, mode, include_managed)
    operations = manifest["operations"] if manifest is not None else []
    for op in operations:
        if op["target"] == KEYBINDINGS:
            result.keybindings_op = op
            break
    scrubber = Scrubber()
    fd = open_state_dir(state_dir, create=False)
    try:
        events: dict[tuple[str, tuple[str, ...]], str] = {}
        if manifest is not None and fd is not None:
            diff = diff_manifest(state_dir, manifest_path)
            if diff.pending_recovery:
                raise CliError(
                    "the profile has a pending reconciler commit; run the reconciler "
                    "(home-manager activation or t3-reconcile apply) to recover it, then freeze again"
                )
            declared = {op["id"] for op in operations}
            for event in diff.events:
                if event.kind == "unit" and event.id in declared:
                    events[(event.target, tuple(event.path))] = event.action
        record_roots = RECORD_ROOTS | {
            op["path"][0]
            for op in operations
            if op["target"] == SERVER and op["strategy"] == "recordEntry"
        }
        unwrap = not any(
            op["target"] == CLIENT and op["path"][:1] == ["settings"] for op in operations
        )
        for target in targets:
            rel_path, fmt = _target_spec(manifest, target)
            root = _read_document(fd, rel_path, fmt)
            if target == CLIENT and unwrap and isinstance(root, dict) and "settings" in root:
                root = _unwrap_client_settings(root)
            root = scrubber.scrub_document(target, root)
            ops = _TargetOps(operations, target)
            if fmt == "json-array":
                if target == KEYBINDINGS:
                    _freeze_keybindings(root, ops, events, scrubber, result)
                continue
            _ObjectFreezer(
                target, root, ops, events, Defaults(defaults), scrubber, result, record_roots
            ).run()
    finally:
        if fd is not None:
            os.close(fd)

    # Defense in depth, and drop units that enforce would turn destructive.
    kept = []
    for unit in result.units:
        if unit.kind in (REMOVED, REMOVED_MEMBERS):
            kept.append(unit)
            continue
        if not _verified(scrubber, unit):
            scrubber.count("credentials")
            continue
        effective_mode = unit.op["mode"] if unit.kind == LEAF and unit.op is not None else mode
        if unit.scrubbed and effective_mode == "enforce" and unit.kind in (VALUE, LEAF):
            # Enforce replaces the whole value and would delete the live
            # secrets that scrubbing withheld from this output.
            scrubber.count(INCOMPLETE)
            continue
        kept.append(unit)
    _mark_missing_providers(operations, kept)
    result.units = kept
    result.skipped = scrubber.skipped
    return result


def _collect_records(
    operations: list[dict], units: list[Unit], root_key: str
) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}

    def apply(path: list[str] | tuple[str, ...], value: Any) -> None:
        if not path or path[0] != root_key:
            return
        if len(path) == 1 and isinstance(value, dict):
            for key, entry in value.items():
                if isinstance(entry, dict):
                    records[key] = dict(entry)
        elif len(path) == 2 and isinstance(value, dict):
            records[path[1]] = dict(value)
        elif len(path) > 2:
            node = records.setdefault(path[1], {})
            for seg in path[2:-1]:
                child = node.get(seg)
                if not isinstance(child, dict):
                    child = {}
                    node[seg] = child
                node = child
            node[path[-1]] = value

    for op in operations:
        if op["target"] == SERVER:
            apply(op["path"], op["value"])
    for unit in units:
        if unit.target == SERVER and unit.kind in (VALUE, LEAF):
            apply(unit.path, unit.value)
    return records


def _mark_missing_providers(operations: list[dict], units: list[Unit]) -> None:
    providers = _collect_records(operations, units, "providerInstances")
    generators = _collect_records(operations, units, "textGenerators")
    for unit in units:
        if (
            unit.target != SERVER
            or unit.kind != VALUE
            or not unit.path
            or not unit.path[-1].endswith("ModelSelection")
            or unit.value is None
        ):
            continue
        candidate = {
            "id": f"freeze.{'.'.join(unit.path)}",
            "target": SERVER,
            "path": list(unit.path),
            "strategy": "atomic",
            "value": unit.value,
        }
        try:
            t3_oracle.validate_selections(candidate, providers, generators)
        except t3_oracle.OracleError as error:
            instance_id = unit.value.get("instanceId") if isinstance(unit.value, dict) else None
            if (
                isinstance(instance_id, str)
                and instance_id.strip()
                and f"undeclared instanceId {instance_id}" in str(error)
            ):
                unit.missing_provider = instance_id
            else:
                unit.invalid_selection = True


def _verified(scrubber: Scrubber, unit: Unit) -> bool:
    if unit.kind == RULES or unit.kind == MEMBERS:
        return all(
            scrubber.verify(unit.target, (*unit.path, str(index)), item)
            for index, item in enumerate(unit.value)
        )
    return scrubber.verify(unit.target, unit.path, unit.value)


# -- Rendering ------------------------------------------------------------------------

STATUS_TITLES = {
    UNMANAGED: "Unmanaged: present in T3 but not declared in Nix",
    DIVERGED: "Diverged from declared default: T3 edits the declaration no longer matches; replace the declaration",
    MANAGED: "Managed and unchanged (--include-managed): repeats existing declarations",
}


def _sort_key(unit: Unit) -> tuple:
    return (TARGET_ORDER.index(unit.target), unit.path)


def _expressible(path: tuple[str, ...]) -> bool:
    """True when a dotted settings key splits back into exactly ``path``."""
    return bool(path) and all(part and "." not in part for part in path)


def _origin(unit: Unit) -> str:
    if unit.op is None:
        return ""
    return unit.op.get("source") or unit.op["id"]


def _extra_operation(unit: Unit, mode: str) -> dict[str, Any]:
    is_record_entry = (
        unit.target == SERVER
        and len(unit.path) == 2
        and unit.path[0] in RECORD_ROOTS
        and isinstance(unit.value, dict)
    )
    return {
        "id": f"freeze.{unit.target}.{json.dumps(list(unit.path), ensure_ascii=False, separators=(',', ':'))}",
        "target": unit.target,
        "path": list(unit.path),
        "mode": mode,
        "strategy": "recordEntry" if is_record_entry else "atomic",
        "value": unit.value,
        "retire": "removeEntryIfOwned" if is_record_entry else "removeKey",
    }


def render_nix(result: FreezeResult) -> str:
    mode = result.mode
    header = [
        f"Frozen from {result.state_dir} by iced-t3 freeze"
        + (f" (T3 {result.runtime_version})" if result.runtime_version else ""),
        f"Targets: {', '.join(result.targets)}; mode: {mode}"
        + ("; includes managed values" if result.include_managed else ""),
    ]
    if result.skipped:
        header.append(
            "Skipped (never emitted): "
            + ", ".join(f"{name}={count}" for name, count in sorted(result.skipped.items()))
        )
    if result.pending_apply:
        header.append(
            f"{result.pending_apply} declared value(s) are not applied yet; run activation first to compare them"
        )
    body: list[Any] = []
    extra_ops = ListAssignment(("programs", "t3", "extraOperations"))
    kb_op = result.keybindings_op
    kb_typed = kb_op is None or (
        kb_op.get("source") in ("programs.t3.keybindings.default", "programs.t3.keybindings.enforce")
        and kb_op.get("mode") in ("default", "enforce")
    )
    kb_mode = kb_op["mode"] if (kb_op is not None and kb_typed) else mode
    keybindings = ListAssignment(("programs", "t3", "keybindings", kb_mode))
    member_lists: dict[tuple[str, tuple[str, ...]], ListAssignment] = {}
    notes: list[str] = []

    for status in STATUSES:
        units = sorted(result.by_status(status), key=_sort_key)
        if not units:
            continue
        title = STATUS_TITLES[status]
        lines: list[Assignment] = []
        leaf_note = True
        ops_title = [title]
        for unit in units:
            comments = []
            if status == DIVERGED and _origin(unit):
                comments.append(f"declared at {_origin(unit)}")
            if unit.scrubbed:
                comments.append("secret or runtime fields omitted; supply them at runtime")
            if unit.kind == RULES:
                if not kb_typed and kb_op is not None:
                    owner = kb_op.get("source") or kb_op["id"]
                    notes.append(
                        f"keybindings: {len(unit.value)} rule(s) must be merged into "
                        f"{owner} by hand (see --format json)"
                    )
                    continue
                kb_comments = [title]
                if kb_op is not None and kb_mode != mode:
                    kb_comments.append(
                        f"uses existing keybindings.{kb_mode} mode "
                        "(Home Manager allows only one of enforce or default)"
                    )
                keybindings.add(kb_comments, [_rule(rule) for rule in unit.value])
            elif unit.kind == REMOVED:
                notes.append(
                    f"{unit.target} {json.dumps(list(unit.path))} was removed in T3; drop {_origin(unit)}"
                )
            elif unit.kind == REMOVED_MEMBERS:
                where = json.dumps(list(unit.path)) if unit.path else "rules"
                notes.append(
                    f"{unit.target} {where}: {unit.value} declared member(s) were removed in T3; drop them from {_origin(unit)}"
                )
            elif unit.kind == MEMBERS:
                section = NIX_SECTION[unit.target]
                if not _expressible(unit.group):
                    notes.append(
                        f"{unit.target} {json.dumps(list(unit.path))}: add members to {_origin(unit)} by hand (see --format json)"
                    )
                    continue
                key = (unit.target, unit.group)
                if key not in member_lists:
                    member_lists[key] = ListAssignment(
                        ("programs", "t3", section, "setMembers", ".".join(unit.group), "value")
                    )
                member_lists[key].add([title, *comments], unit.value)
            elif unit.kind == LEAF:
                section = NIX_SECTION[unit.target]
                source = unit.op.get("source") if unit.op is not None else None
                is_settings_leaves = isinstance(source, str) and source.startswith(
                    f"programs.t3.{section}.leaves."
                )
                if not _expressible(unit.group) or not is_settings_leaves:
                    notes.append(
                        f"{unit.target} {json.dumps(list(unit.path))}: merge into {_origin(unit) or 'its leaves declaration'} by hand (see --format json)"
                    )
                    continue
                rest = unit.path[len(unit.group) :]
                path = ("programs", "t3", section, "leaves", ".".join(unit.group), "value", *rest)
                if leaf_note:
                    comments.insert(
                        0, "leaves values join the existing leaves declaration and keep its mode"
                    )
                    leaf_note = False
                lines.append(Assignment(path, unit.value, comments))
            elif unit.missing_provider is not None:
                notes.append(
                    f"{unit.target} {json.dumps(list(unit.path))}: references undeclared "
                    f"provider instance {json.dumps(unit.missing_provider)}; declare "
                    f"programs.t3.providers.{nix_attr_name(unit.missing_provider)} first, or "
                    "configure via programs.t3.roles.* with allowExternalInstance = true (see --format json)"
                )
            elif unit.invalid_selection:
                notes.append(
                    f"{unit.target} {json.dumps(list(unit.path))}: ModelSelection failed "
                    "validation (disabled provider/textGenerator or invalid selection); fix or "
                    "enable the referenced instance before declaring it (see --format json)"
                )
            elif unit.target == SERVER and len(unit.path) >= 2 and unit.path[0] == "providerModelPreferences":
                if len(unit.path) == 2:
                    comments.append(
                        "per-instance preferences require recordEntry "
                        f"(or set programs.t3.providers.{nix_attr_name(unit.path[1])}.{{hiddenModels,modelOrder}})"
                    )
                extra_ops.add([*ops_title, *comments], [_extra_operation(unit, mode)])
                ops_title = []
            elif _expressible(unit.path):
                path = ("programs", "t3", NIX_SECTION[unit.target], mode, ".".join(unit.path))
                lines.append(Assignment(path, unit.value, comments))
            else:
                # Dotted segments (entry IDs such as "github.com") cannot
                # round-trip through a dotted settings key.
                extra_ops.add([*ops_title, *comments], [_extra_operation(unit, mode)])
                ops_title = []
        if lines:
            lines[0].comments.insert(0, title)
            body.extend(lines)
    if notes:
        body.append(Comment(["Needs manual edits:", *notes]))
    body.extend(
        member_lists[key]
        for key in sorted(member_lists, key=lambda k: (TARGET_ORDER.index(k[0]), k[1]))
    )
    body.append(extra_ops)
    body.append(keybindings)
    return render_document(header, body)


def _rule(rule: dict) -> dict:
    return {key: rule[key] for key in ("command", "key", "when") if key in rule}


def render_json(result: FreezeResult) -> str:
    document = {
        "stateDir": result.state_dir,
        "runtimeVersion": result.runtime_version,
        "targets": result.targets,
        "mode": result.mode,
        "includeManaged": result.include_managed,
        "pendingApply": result.pending_apply,
        "skipped": dict(sorted(result.skipped.items())),
    }
    for status in STATUSES:
        document[status] = [
            unit.to_json() for unit in sorted(result.by_status(status), key=_sort_key)
        ]
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def summary_line(result: FreezeResult) -> str:
    counts = ", ".join(f"{len(result.by_status(s))} {s}" for s in STATUSES)
    line = f"iced-t3 freeze: {counts}"
    if result.skipped:
        line += "; skipped " + ", ".join(
            f"{name}={count}" for name, count in sorted(result.skipped.items())
        )
        line += " (values withheld)"
    return line
