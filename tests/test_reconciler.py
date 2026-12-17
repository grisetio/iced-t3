"""Zero-dependency reconciliation suite for the iced-t3 reconciler.

Covers the sparse-save three-way transition table (manifest/README.md section 4),
modes, strategies, keybinding identity, themes, migrations, legacy client
settings, target lifecycle, and seeded multi-step state-machine properties.

Every test drives the public ``apply_manifest`` / ``diff_manifest`` entry points
against a throwaway profile directory, then inspects the files on disk and the
committed ledger.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import random
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from reconciler.canonical import (  # noqa: E402
    ABSENT,
    ABSENT_JSON,
    ABSENT_KEY,
    canonical_json,
    canonical_keybinding_identity,
    canonical_shortcut,
    canonical_shortcut_chords,
    expand_leaves,
    forms_include_absent,
    is_absent_sentinel_json,
    json_equal,
    matches_expected_forms,
    normalize_sha256,
    normalize_when,
)
from reconciler.errors import ConflictError, UsageError, ValidationError  # noqa: E402
from reconciler.ledger import LEDGER_FILENAME, unit_key  # noqa: E402
from reconciler.reconcile import (  # noqa: E402
    APPLIED,
    MIGRATED,
    PRESERVED_USER_EDIT,
    RETIRED,
    UNCHANGED,
    adopt_manifest,
    apply_manifest,
    diff_manifest,
)
from reconciler.validation import (  # noqa: E402
    MAX_KEYBINDINGS,
    MAX_THEMES,
    RESERVED_THEMES,
    validate_compiled_manifest,
    validate_ledger,
)

RUNTIME = "0.1.16"
SERVER = "serverSettings"
CLIENT = "clientSettings"
KEYS = "keybindings"
THEMES = "themes"
TARGETS: dict[str, dict[str, str]] = {
    SERVER: {"relativePath": "settings.json", "format": "json-object", "permissions": "0600"},
    "desktopSettings": {
        "relativePath": "desktop-settings.json",
        "format": "json-object",
        "permissions": "0600",
    },
    CLIENT: {
        "relativePath": "client-settings.json",
        "format": "json-object",
        "permissions": "0600",
    },
    KEYS: {"relativePath": "keybindings.json", "format": "json-array", "permissions": "0644"},
    THEMES: {
        "relativePath": "themes",
        "format": "theme-files",
        "permissions": "0644",
        "dirPermissions": "0755",
    },
}
REL = {target: spec["relativePath"] for target, spec in TARGETS.items()}
LEGACY = ".nix-defaults-seeded.json"
DEFAULT_RETIRE = {
    "atomic": "removeKey",
    "leaves": "removeKey",
    "recordEntry": "removeEntryIfOwned",
    "setMembers": "removeOwnedMembers",
    "keybindingRules": "removeOwnedMembers",
}
NO_DEFAULT: Any = object()


# ---------------------------------------------------------------------------
# Manifest builders


def forms(value: Any, default: Any = NO_DEFAULT) -> list[Any]:
    """Mimic ``t3-oracle compile``: the value, plus the sentinel if it is the default."""
    result = [copy.deepcopy(value)]
    if default is not NO_DEFAULT and json_equal(value, default):
        result.append(dict(ABSENT_JSON))
    return result


def op(
    op_id: str,
    path: list[str],
    value: Any,
    *,
    target: str = SERVER,
    mode: str = "default",
    strategy: str = "atomic",
    retire: str | None = None,
    default: Any = NO_DEFAULT,
    expected: list[Any] | None = None,
) -> dict[str, Any]:
    if retire is None:
        retire = "none" if mode == "seedOnce" else DEFAULT_RETIRE[strategy]
    return {
        "id": op_id,
        "target": target,
        "path": list(path),
        "mode": mode,
        "strategy": strategy,
        "value": copy.deepcopy(value),
        "expectedPersistedForms": expected if expected is not None else forms(value, default),
        "retire": retire,
    }


def leaves_op(
    op_id: str,
    path: list[str],
    value: dict[str, Any],
    *,
    defaults: dict[tuple[str, ...], Any] | None = None,
    target: str = SERVER,
    mode: str = "default",
    retire: str | None = None,
) -> dict[str, Any]:
    defaults = defaults or {}
    result = op(op_id, path, value, target=target, mode=mode, strategy="leaves", retire=retire)
    result["leafUnits"] = [
        {
            "path": leaf_path,
            "value": leaf_value,
            "expectedPersistedForms": forms(
                leaf_value, defaults.get(tuple(leaf_path), NO_DEFAULT)
            ),
        }
        for leaf_path, leaf_value in expand_leaves(list(path), value)
    ]
    return result


def keys_op(
    op_id: str, rules: list[dict[str, str]], *, mode: str = "default", retire: str | None = None
) -> dict[str, Any]:
    return op(op_id, [], rules, target=KEYS, mode=mode, strategy="keybindingRules", retire=retire)


def migration(mig_id: str, kind: str, params: dict, *, version: int = 1, target: str = SERVER):
    return {"id": mig_id, "version": version, "kind": kind, "target": target, "params": params}


def manifest(
    *ops: dict[str, Any],
    targets: list[str] | dict[str, dict] | None = None,
    themes: dict[str, dict] | None = None,
    migrations: list[dict] | None = None,
    runtime: str = RUNTIME,
) -> dict[str, Any]:
    themes = themes or {}
    migrations = migrations or []
    if isinstance(targets, dict):
        target_specs = copy.deepcopy(targets)
    else:
        names = list(targets or [])
        for item in [*ops, *migrations]:
            if item["target"] not in names:
                names.append(item["target"])
        if themes and THEMES not in names:
            names.append(THEMES)
        if not names:
            names.append(SERVER)
        target_specs = {name: copy.deepcopy(TARGETS[name]) for name in names}
    return {
        "schemaVersion": 1,
        "runtimeVersion": runtime,
        "targets": target_specs,
        "operations": [copy.deepcopy(o) for o in ops],
        "themes": copy.deepcopy(themes),
        "migrations": copy.deepcopy(migrations),
        "defaults": {},
    }


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Profile harness


class Profile:
    """A throwaway stateDir with helpers to edit files the way T3 or a user would."""

    def __init__(self, testcase: unittest.TestCase):
        tmp = tempfile.TemporaryDirectory(prefix="iced-t3-test-")
        testcase.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.sources = self.root / "sources"
        self.sources.mkdir()
        self.manifest_path = self.root / "manifest.json"
        self.counter = 0

    # Running ---------------------------------------------------------------

    def _write_manifest(self, data: dict) -> Path:
        self.manifest_path.write_text(json.dumps(data))
        return self.manifest_path

    def apply(self, data: dict, **kwargs: Any):
        return apply_manifest(self.state, self._write_manifest(data), **kwargs)

    def diff(self, data: dict):
        return diff_manifest(self.state, self._write_manifest(data))

    # Files -----------------------------------------------------------------

    def path(self, rel: str) -> Path:
        return self.state / rel

    def exists(self, rel: str) -> bool:
        return self.path(rel).exists()

    def raw(self, rel: str) -> bytes | None:
        path = self.path(rel)
        return path.read_bytes() if path.exists() else None

    def read(self, rel: str = "settings.json") -> Any:
        data = self.raw(rel)
        return None if data is None else json.loads(data)

    def write(self, rel: str, value: Any) -> None:
        self.state.mkdir(mode=0o700, exist_ok=True)
        path = self.path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def get(self, rel: str, *path: str) -> Any:
        node = self.read(rel)
        if node is None:
            return ABSENT
        for segment in path:
            if not isinstance(node, dict) or segment not in node:
                return ABSENT
            node = node[segment]
        return node

    def set(self, rel: str, path: list[str], value: Any) -> None:
        doc = self.read(rel) or {}
        node = doc
        for segment in path[:-1]:
            node = node.setdefault(segment, {})
        node[path[-1]] = value
        self.write(rel, doc)

    def delete(self, rel: str, path: list[str]) -> None:
        doc = self.read(rel)
        node = doc
        for segment in path[:-1]:
            node = node[segment]
        del node[path[-1]]
        self.write(rel, doc)

    # Ledger ----------------------------------------------------------------

    def ledger(self) -> dict | None:
        data = self.raw(LEDGER_FILENAME)
        if data is None:
            return None
        return validate_ledger(json.loads(data))

    def unit(self, target: str, path: list[str]) -> dict | None:
        ledger = self.ledger()
        return None if ledger is None else ledger["units"].get(unit_key(target, path))

    def seeded(self, target: str, path: list[str]) -> dict | None:
        ledger = self.ledger()
        return None if ledger is None else ledger.get("seededUnits", {}).get(unit_key(target, path))

    # Themes ----------------------------------------------------------------

    def theme_source(self, content: dict | bytes, name: str | None = None) -> tuple[str, str]:
        self.counter += 1
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        path = self.sources / (name or f"theme-{self.counter}.json")
        path.write_bytes(data)
        return str(path), sha(data)


def action(result, op_id: str, path: list[str] | None = None, kind: str = "unit") -> str:
    found = [
        e.action
        for e in result.events
        if e.kind == kind and e.id == op_id and (path is None or e.path == path)
    ]
    if len(found) != 1:
        raise AssertionError(f"expected one {kind} event for {op_id} {path}, got {found}")
    return found[0]


class ReconcilerTestCase(unittest.TestCase):
    maxDiff = None

    def profile(self) -> Profile:
        return Profile(self)

    def assertJSON(self, actual: Any, expected: Any, msg: str | None = None) -> None:
        """JSON identity: ``True`` and ``1`` differ, absence differs from ``null``."""
        if actual is ABSENT or expected is ABSENT:
            self.assertIs(actual, expected, msg)
            return
        self.assertEqual(canonical_json(actual), canonical_json(expected), msg)

    def assertForms(self, prof: Profile, path: list[str], expected: list[Any], target: str = SERVER):
        record = prof.unit(target, path)
        self.assertIsNotNone(record, f"no ledger unit for {path}")
        self.assertJSON(record["expectedPersistedForms"], expected)

    def assertIdempotent(self, prof: Profile, data: dict) -> None:
        before = {p.name: p.read_bytes() for p in prof.state.rglob("*") if p.is_file()}
        result = prof.apply(data)
        after = {p.name: p.read_bytes() for p in prof.state.rglob("*") if p.is_file()}
        self.assertFalse(result.has_changes, "re-applying the same manifest reported changes")
        self.assertEqual(before.keys() - {".iced-t3.lock"}, after.keys() - {".iced-t3.lock"})
        for name in before:
            if name != ".iced-t3.lock":
                self.assertEqual(before[name], after[name], f"{name} changed on re-apply")


# ---------------------------------------------------------------------------
# 0. Canonical helpers and keybinding identity


class CanonicalJsonTests(ReconcilerTestCase):
    def test_absent_is_singleton_and_distinct_from_null(self):
        self.assertIs(copy.deepcopy(ABSENT), ABSENT)
        self.assertIs(copy.copy(ABSENT), ABSENT)
        self.assertFalse(json_equal(ABSENT, None))
        self.assertTrue(json_equal(ABSENT, ABSENT))

    def test_json_equal_distinguishes_bool_from_int(self):
        for a, b in [(True, 1), (False, 0), (1, True), (0, False), (None, {}), ({}, []), ("1", 1)]:
            with self.subTest(a=a, b=b):
                self.assertFalse(json_equal(a, b))

    def test_json_equal_ignores_object_key_order(self):
        self.assertTrue(json_equal({"a": 1, "b": [1, {"c": 2, "d": 3}]}, {"b": [1, {"d": 3, "c": 2}], "a": 1}))

    def test_json_equal_respects_array_order(self):
        self.assertFalse(json_equal([1, 2], [2, 1]))

    def test_absent_matches_only_sentinel_form(self):
        self.assertTrue(matches_expected_forms(ABSENT, [1, dict(ABSENT_JSON)]))
        self.assertFalse(matches_expected_forms(ABSENT, [1, None, {}, []]))

    def test_literal_sentinel_on_disk_never_matches_sentinel_form(self):
        self.assertFalse(matches_expected_forms({ABSENT_KEY: True}, [dict(ABSENT_JSON)]))
        self.assertFalse(matches_expected_forms({ABSENT_KEY: True}, [30000, dict(ABSENT_JSON)]))

    def test_sentinel_detection_is_exact(self):
        self.assertTrue(is_absent_sentinel_json({ABSENT_KEY: True}))
        for value in [{ABSENT_KEY: 1}, {ABSENT_KEY: False}, {ABSENT_KEY: True, "x": 1}, [ABSENT_JSON], None]:
            with self.subTest(value=value):
                self.assertFalse(is_absent_sentinel_json(value))

    def test_forms_include_absent(self):
        self.assertTrue(forms_include_absent([None, dict(ABSENT_JSON)]))
        self.assertFalse(forms_include_absent([None, {}]))

    def test_normalize_sha256_accepts_prefixed_and_bare(self):
        digest = "ab" * 32
        self.assertEqual(normalize_sha256(digest), f"sha256:{digest}")
        self.assertEqual(normalize_sha256(f"sha256:{digest}"), f"sha256:{digest}")
        for bad in ["AB" * 32, "ab" * 31, f"sha1:{digest}", "", f"sha256:{digest}0"]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                normalize_sha256(bad)

    def test_expand_leaves_treats_empty_objects_and_arrays_as_leaves(self):
        leaves = expand_leaves(["root"], {"b": {}, "a": {"x": [1], "y": {"z": None}}})
        self.assertEqual(
            leaves,
            [(["root", "a", "x"], [1]), (["root", "a", "y", "z"], None), (["root", "b"], {})],
        )


class KeybindingNormalizationTests(ReconcilerTestCase):
    def test_esc_alias(self):
        self.assertEqual(canonical_shortcut("esc"), "escape")

    def test_space_alias_equals_literal_space(self):
        self.assertEqual(canonical_shortcut_chords("space"), (" ",))
        self.assertEqual(canonical_shortcut_chords(" "), (" ",))

    def test_mod_plus_literal_space_equals_mod_space(self):
        self.assertEqual(canonical_shortcut_chords("mod+ "), ("mod+ ",))
        self.assertEqual(canonical_shortcut_chords("mod+space"), ("mod+ ",))
        self.assertEqual(canonical_shortcut_chords("MOD+Space"), ("mod+ ",))

    def test_modifier_aliases(self):
        cases = {
            "cmd+k": "meta+k",
            "command+k": "meta+k",
            "super+k": "meta+k",
            "control+k": "ctrl+k",
            "opt+k": "alt+k",
            "option+k": "alt+k",
            "Ctrl+K": "ctrl+k",
        }
        for raw, canonical in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(canonical_shortcut(raw), canonical)

    def test_canonical_modifier_order(self):
        self.assertEqual(canonical_shortcut("meta+shift+alt+ctrl+mod+x"), "mod+ctrl+alt+shift+meta+x")
        self.assertEqual(canonical_shortcut("shift+mod+p"), "mod+shift+p")

    def test_duplicate_modifier_aliases_collapse(self):
        self.assertEqual(canonical_shortcut("cmd+meta+super+k"), "meta+k")

    def test_plus_key(self):
        self.assertEqual(canonical_shortcut_chords("mod++"), ("mod++",))
        self.assertEqual(canonical_shortcut_chords("+"), ("+",))
        self.assertEqual(canonical_shortcut_chords("shift+ctrl++"), ("ctrl+shift++",))

    def test_multi_chord_equivalence(self):
        self.assertEqual(
            canonical_shortcut_chords("ctrl+k shift+mod+esc"),
            canonical_shortcut_chords("CONTROL+k MOD+SHIFT+escape"),
        )
        self.assertEqual(canonical_shortcut("ctrl+k shift+mod+esc"), "ctrl+k mod+shift+escape")

    def test_multi_chord_order_is_significant(self):
        self.assertNotEqual(
            canonical_shortcut_chords("ctrl+k ctrl+shift+c"),
            canonical_shortcut_chords("ctrl+shift+k ctrl+c"),
        )

    def test_extra_whitespace_between_chords(self):
        self.assertEqual(canonical_shortcut_chords("  ctrl+k    ctrl+c "), ("ctrl+k", "ctrl+c"))

    def test_when_whitespace_collapses(self):
        self.assertEqual(normalize_when("  editorFocus \n &&   !terminalFocus "), "editorFocus && !terminalFocus")
        self.assertIsNone(normalize_when(None))

    def test_identity_absent_when_differs_from_present_when(self):
        a = canonical_keybinding_identity({"key": "mod+k", "command": "x"})
        b = canonical_keybinding_identity({"key": "mod+k", "command": "x", "when": "editorFocus"})
        self.assertNotEqual(a, b)

    def test_identity_equal_across_spellings(self):
        a = canonical_keybinding_identity({"key": "cmd+shift+P", "command": " palette ", "when": "a  &&  b"})
        b = canonical_keybinding_identity({"key": "Shift+Meta+p", "command": "palette", "when": " a && b"})
        self.assertEqual(a, b)

    def test_empty_tokens_rejected(self):
        for bad in ["", "ctrl+", "ctrl++k+", "+ctrl"]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                canonical_shortcut_chords(bad)


# ---------------------------------------------------------------------------
# 1. Sparse-save three-way transition table (README section 4)

# Each kind: built-in default, a managed non-default value ``a``, a second
# declared value ``b`` (different from ``a``), and a user value that matches
# neither declaration. Bool kinds use ints as user values: True != 1.
KINDS: dict[str, dict[str, Any]] = {
    "int": {"default": 30000, "a": 60000, "b": 45000, "user": 12345},
    "boolFalseDefault": {"default": False, "a": True, "b": False, "user": 1},
    "boolTrueDefault": {"default": True, "a": False, "b": True, "user": 0},
    "string": {"default": "", "a": "feature/", "b": "agent/", "user": "mine/"},
    "null": {"default": "auto", "a": None, "b": "fast", "user": "slow"},
    "emptyObject": {"default": None, "a": {}, "b": {"codex": {"model": "x"}}, "user": {"u": 1}},
    "emptyArray": {"default": ["x"], "a": [], "b": ["y"], "user": ["z"]},
    "composite": {
        "default": None,
        "a": {"instanceId": "codex", "model": "gpt-6-luna", "options": [{"id": "effort", "value": "high"}]},
        "b": {"instanceId": "claudeAgent", "model": "claude-opus"},
        "user": {"instanceId": "codex", "model": "gpt-6-luna", "options": [{"id": "effort", "value": "low"}]},
    },
}
KEY = ["setting"]


def scalar_manifest(value: Any, default: Any, mode: str = "default", **kwargs: Any) -> dict:
    return manifest(op("s", KEY, value, mode=mode, default=default, **kwargs))


class TransitionTableTests(ReconcilerTestCase):
    def run_kinds(self, body):
        for name, kind in KINDS.items():
            with self.subTest(kind=name):
                body(self.profile(), kind)

    def test_case1_first_activation_absent_writes_value(self):
        def body(prof, k):
            result = prof.apply(scalar_manifest(k["a"], k["default"]))
            self.assertEqual(action(result, "s"), APPLIED)
            self.assertJSON(prof.get("settings.json", *KEY), k["a"])
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))

        self.run_kinds(body)

    def test_case1_first_activation_absent_leaves_default_omitted(self):
        def body(prof, k):
            result = prof.apply(scalar_manifest(k["default"], k["default"]))
            self.assertEqual(action(result, "s"), UNCHANGED)
            self.assertIs(prof.get("settings.json", *KEY), ABSENT)
            self.assertForms(prof, KEY, [k["default"], ABSENT_JSON])

        self.run_kinds(body)

    def test_case2_first_activation_matching_value_untouched(self):
        def body(prof, k):
            prof.write("settings.json", {"setting": k["a"], "other": 1})
            before = prof.raw("settings.json")
            result = prof.apply(scalar_manifest(k["a"], k["default"]))
            self.assertEqual(action(result, "s"), UNCHANGED)
            self.assertEqual(prof.raw("settings.json"), before)
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))

        self.run_kinds(body)

    def test_case3_first_activation_user_value_preserved(self):
        def body(prof, k):
            prof.write("settings.json", {"setting": k["user"]})
            result = prof.apply(scalar_manifest(k["a"], k["default"]))
            self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
            self.assertJSON(prof.get("settings.json", *KEY), k["user"])
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))

        self.run_kinds(body)

    def test_case4_unchanged_disk_converges_to_new_value(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["a"], k["default"]))
            result = prof.apply(scalar_manifest(k["b"], k["default"]))
            self.assertEqual(action(result, "s"), APPLIED)
            self.assertJSON(prof.get("settings.json", *KEY), k["b"])
            self.assertForms(prof, KEY, forms(k["b"], k["default"]))

        self.run_kinds(body)

    def test_case4_unchanged_declaration_is_unchanged(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["a"], k["default"]))
            result = prof.apply(scalar_manifest(k["a"], k["default"]))
            self.assertEqual(action(result, "s"), UNCHANGED)
            self.assertFalse(result.has_changes)

        self.run_kinds(body)

    def test_case5_user_edit_preserved_and_prev_forms_kept(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["a"], k["default"]))
            prof.set("settings.json", KEY, k["user"])
            result = prof.apply(scalar_manifest(k["b"], k["default"]))
            self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
            self.assertJSON(prof.get("settings.json", *KEY), k["user"])
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))

        self.run_kinds(body)

    def test_case6_user_reset_is_not_resurrected(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["a"], k["default"]))
            prof.delete("settings.json", KEY)
            result = prof.apply(scalar_manifest(k["a"], k["default"]))
            self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
            self.assertIs(prof.get("settings.json", *KEY), ABSENT)
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))

        self.run_kinds(body)

    def test_case6_precedes_case8_when_new_declaration_is_default(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["a"], k["default"]))
            prof.delete("settings.json", KEY)
            result = prof.apply(scalar_manifest(k["default"], k["default"]))
            self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
            self.assertIs(prof.get("settings.json", *KEY), ABSENT)
            # Ownership stays with the old forms so later declarations keep honoring the reset.
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))
            result = prof.apply(scalar_manifest(k["b"], k["default"]))
            self.assertIs(prof.get("settings.json", *KEY), ABSENT)

        self.run_kinds(body)

    def test_case7_absent_default_upgrades_to_new_value(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["default"], k["default"]))
            self.assertIs(prof.get("settings.json", *KEY), ABSENT)
            result = prof.apply(scalar_manifest(k["a"], k["default"]))
            self.assertEqual(action(result, "s"), APPLIED)
            self.assertJSON(prof.get("settings.json", *KEY), k["a"])
            self.assertForms(prof, KEY, forms(k["a"], k["default"]))

        self.run_kinds(body)

    def test_case8_user_manually_matched_new_value(self):
        def body(prof, k):
            prof.apply(scalar_manifest(k["a"], k["default"]))
            prof.set("settings.json", KEY, k["b"])
            before = prof.raw("settings.json")
            result = prof.apply(scalar_manifest(k["b"], k["default"]))
            self.assertEqual(action(result, "s"), UNCHANGED)
            self.assertEqual(prof.raw("settings.json"), before)
            self.assertForms(prof, KEY, forms(k["b"], k["default"]))

        self.run_kinds(body)

    def test_every_case_is_idempotent(self):
        def body(prof, k):
            data = scalar_manifest(k["a"], k["default"])
            prof.apply(data)
            self.assertIdempotent(prof, data)
            prof.set("settings.json", KEY, k["user"])
            prof.apply(scalar_manifest(k["b"], k["default"]))
            self.assertIdempotent(prof, scalar_manifest(k["b"], k["default"]))

        self.run_kinds(body)


class TransitionEdgeTests(ReconcilerTestCase):
    def test_case6_documented_example_60000_reset_then_default_30000(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.delete("settings.json", KEY)
        result = prof.apply(scalar_manifest(30000, 30000))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertNotIn("setting", prof.read())
        self.assertForms(prof, KEY, [60000])

    def test_case7_documented_example_30000_to_45000(self):
        prof = self.profile()
        prof.apply(scalar_manifest(30000, 30000))
        self.assertForms(prof, KEY, [30000, ABSENT_JSON])
        result = prof.apply(scalar_manifest(45000, 30000))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 45000)
        self.assertForms(prof, KEY, [45000])

    def test_case7_runtime_default_change_writes_old_value_explicitly(self):
        # Runtime upgrade moves the built-in default to 45000; 30000 now needs writing.
        prof = self.profile()
        prof.apply(scalar_manifest(30000, 30000))
        result = prof.apply(manifest(op("s", KEY, 30000, default=45000), runtime="0.1.17"))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 30000)
        self.assertEqual(prof.ledger()["runtimeVersion"], "0.1.17")

    def test_case7_runtime_default_change_to_declared_value_stays_omitted(self):
        prof = self.profile()
        prof.apply(scalar_manifest(30000, 30000))
        result = prof.apply(manifest(op("s", KEY, 45000, default=45000), runtime="0.1.17"))
        self.assertEqual(action(result, "s"), UNCHANGED)
        self.assertIs(prof.get("settings.json", *KEY), ABSENT)

    def test_case5_then_user_matches_new_value_takes_case8_and_tracks_new_forms(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.set("settings.json", KEY, 99)
        prof.apply(scalar_manifest(45000, 30000))
        self.assertForms(prof, KEY, [60000])
        prof.set("settings.json", KEY, 45000)
        prof.apply(scalar_manifest(45000, 30000))
        self.assertForms(prof, KEY, [45000])
        result = prof.apply(scalar_manifest(50000, 30000))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 50000)

    def test_case5_repeated_runs_keep_preserving(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.set("settings.json", KEY, 99)
        for value in (45000, 50000, 60000 + 1):
            with self.subTest(value=value):
                result = prof.apply(scalar_manifest(value, 30000))
                self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
                self.assertEqual(prof.get("settings.json", *KEY), 99)

    def test_case6_reset_survives_several_declaration_changes(self):
        prof = self.profile()
        prof.apply(scalar_manifest("feature/", ""))
        prof.delete("settings.json", KEY)
        for value in ("agent/", "", "x/", "feature/"):
            with self.subTest(value=value):
                prof.apply(scalar_manifest(value, ""))
                self.assertIs(prof.get("settings.json", *KEY), ABSENT)

    def test_literal_sentinel_on_disk_is_user_data_on_first_activation(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": {ABSENT_KEY: True}})
        result = prof.apply(scalar_manifest(30000, 30000))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), {ABSENT_KEY: True})

    def test_literal_sentinel_on_disk_does_not_match_absent_prev_forms(self):
        prof = self.profile()
        prof.apply(scalar_manifest(30000, 30000))
        prof.set("settings.json", KEY, {ABSENT_KEY: True})
        result = prof.apply(scalar_manifest(45000, 30000))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), {ABSENT_KEY: True})

    def test_literal_sentinel_on_disk_is_not_retired_as_absent(self):
        prof = self.profile()
        prof.apply(scalar_manifest(30000, 30000))
        prof.set("settings.json", KEY, {ABSENT_KEY: True})
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), {ABSENT_KEY: True})

    def test_sentinel_inside_value_is_rejected(self):
        prof = self.profile()
        for value in [{ABSENT_KEY: True}, [{ABSENT_KEY: True}], {"a": {ABSENT_KEY: True}}]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                prof.apply(manifest(op("s", KEY, value, expected=[value])))
        self.assertFalse(prof.exists("settings.json"))

    def test_sparse_composite_form_matches_on_first_activation(self):
        value = {"enabled": False, "limit": 5}
        expected = [value, {"limit": 5}]
        prof = self.profile()
        prof.write("settings.json", {"setting": {"limit": 5}})
        result = prof.apply(manifest(op("s", KEY, value, expected=expected)))
        self.assertEqual(action(result, "s"), UNCHANGED)
        self.assertEqual(prof.get("settings.json", *KEY), {"limit": 5})

    def test_sparse_composite_form_counts_as_unchanged_for_upgrade(self):
        value = {"enabled": False, "limit": 5}
        prof = self.profile()
        prof.apply(manifest(op("s", KEY, value, expected=[value, {"limit": 5}])))
        prof.set("settings.json", KEY, {"limit": 5})  # T3 re-saved sparsely
        new = {"enabled": True, "limit": 10}
        result = prof.apply(manifest(op("s", KEY, new, expected=[new])))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), new)

    def test_sparse_composite_with_extra_user_field_preserved(self):
        value = {"enabled": False, "limit": 5}
        prof = self.profile()
        prof.apply(manifest(op("s", KEY, value, expected=[value, {"limit": 5}])))
        prof.set("settings.json", KEY, {"limit": 5, "extra": True})
        new = {"enabled": True, "limit": 10}
        result = prof.apply(manifest(op("s", KEY, new, expected=[new])))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), {"limit": 5, "extra": True})

    def test_numeric_type_identity_true_is_not_one(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": 1})
        result = prof.apply(scalar_manifest(True, False))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertIs(type(prof.get("settings.json", *KEY)), int)

    def test_numeric_type_identity_zero_is_not_false(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": False})
        result = prof.apply(scalar_manifest(0, 0))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertIs(prof.get("settings.json", *KEY), False)

    def test_unrelated_keys_survive_writes(self):
        prof = self.profile()
        prof.write("settings.json", {"userKey": {"nested": [1, 2]}, "other": None})
        prof.apply(scalar_manifest(60000, 30000))
        self.assertEqual(prof.read(), {"userKey": {"nested": [1, 2]}, "other": None, "setting": 60000})


class NullableAndOmittedTests(ReconcilerTestCase):
    PMP = ["providerModelPreferences"]

    def pmp(self, value: Any) -> dict:
        return manifest(op("pmp", self.PMP, value, default=None))

    def test_null_declaration_forms_include_absent(self):
        prof = self.profile()
        prof.apply(self.pmp(None))
        self.assertForms(prof, self.PMP, [None, ABSENT_JSON])

    def test_empty_object_declaration_forms_exclude_absent(self):
        prof = self.profile()
        prof.apply(self.pmp({}))
        self.assertForms(prof, self.PMP, [{}])

    def test_null_declaration_leaves_absent_key_absent(self):
        prof = self.profile()
        result = prof.apply(self.pmp(None))
        self.assertEqual(action(result, "pmp"), UNCHANGED)
        self.assertIs(prof.get("settings.json", *self.PMP), ABSENT)

    def test_null_declaration_accepts_explicit_null(self):
        prof = self.profile()
        prof.write("settings.json", {"providerModelPreferences": None})
        result = prof.apply(self.pmp(None))
        self.assertEqual(action(result, "pmp"), UNCHANGED)
        self.assertIsNone(prof.get("settings.json", *self.PMP))

    def test_null_declaration_preserves_user_empty_object(self):
        prof = self.profile()
        prof.write("settings.json", {"providerModelPreferences": {}})
        result = prof.apply(self.pmp(None))
        self.assertEqual(action(result, "pmp"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *self.PMP), {})

    def test_empty_object_declaration_writes_on_absent(self):
        prof = self.profile()
        result = prof.apply(self.pmp({}))
        self.assertEqual(action(result, "pmp"), APPLIED)
        self.assertEqual(prof.get("settings.json", *self.PMP), {})

    def test_empty_object_declaration_preserves_user_null(self):
        prof = self.profile()
        prof.write("settings.json", {"providerModelPreferences": None})
        result = prof.apply(self.pmp({}))
        self.assertEqual(action(result, "pmp"), PRESERVED_USER_EDIT)
        self.assertIsNone(prof.get("settings.json", *self.PMP))

    def test_null_to_empty_object_upgrade_from_absent(self):
        prof = self.profile()
        prof.apply(self.pmp(None))
        result = prof.apply(self.pmp({}))
        self.assertEqual(action(result, "pmp"), APPLIED)
        self.assertEqual(prof.get("settings.json", *self.PMP), {})

    def test_empty_object_reset_to_absent_not_resurrected(self):
        prof = self.profile()
        prof.apply(self.pmp({}))
        prof.delete("settings.json", self.PMP)
        result = prof.apply(self.pmp({}))
        self.assertEqual(action(result, "pmp"), PRESERVED_USER_EDIT)
        self.assertIs(prof.get("settings.json", *self.PMP), ABSENT)

    def test_literal_sentinel_object_is_not_absent_for_null_declaration(self):
        prof = self.profile()
        prof.write("settings.json", {"providerModelPreferences": {ABSENT_KEY: True}})
        result = prof.apply(self.pmp(None))
        self.assertEqual(action(result, "pmp"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *self.PMP), {ABSENT_KEY: True})

    TEM = ["defaultThreadEnvMode"]

    def test_thread_env_mode_worktree_written(self):
        prof = self.profile()
        result = prof.apply(manifest(op("tem", self.TEM, "worktree")))
        self.assertEqual(action(result, "tem"), APPLIED)
        self.assertEqual(prof.get("settings.json", *self.TEM), "worktree")

    def test_thread_env_mode_removed_from_manifest_is_deleted_not_nulled(self):
        prof = self.profile()
        prof.apply(manifest(op("tem", self.TEM, "worktree", retire="removeKey")))
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "tem"), RETIRED)
        self.assertNotIn("defaultThreadEnvMode", prof.read())

    def test_thread_env_mode_null_first_activation_left_omitted(self):
        prof = self.profile()
        result = prof.apply(manifest(op("tem", self.TEM, None, expected=[None, ABSENT_JSON])))
        self.assertEqual(action(result, "tem"), UNCHANGED)
        self.assertIs(prof.get("settings.json", *self.TEM), ABSENT)

    def test_thread_env_mode_switch_to_null_from_unchanged_worktree(self):
        prof = self.profile()
        prof.apply(manifest(op("tem", self.TEM, "worktree")))
        prof.apply(manifest(op("tem", self.TEM, None, expected=[None, ABSENT_JSON])))
        # The ledger now expects null-or-absent, so retiring deletes nothing that is not managed.
        self.assertForms(prof, self.TEM, [None, ABSENT_JSON])


class ProviderModelPreferenceEntryTests(ReconcilerTestCase):
    """Per-instance entries in a record whose runtime default is ``null``."""

    PMP = "providerModelPreferences"
    NULL_DEFAULT = {PMP: {"hasDefault": True, "value": None}}
    CODEX = {"hiddenModels": ["gpt-old"], "modelOrder": ["gpt-6-luna"]}
    WORK = {"hiddenModels": [], "modelOrder": ["opus"]}
    USER = {"hiddenModels": ["user-hidden"], "modelOrder": []}

    def entry(self, name: str, value: dict, **kwargs: Any) -> dict:
        return op(name, [self.PMP, name], value, strategy="recordEntry", **kwargs)

    def prefs(self, *ops: dict, defaults: dict | None = None, **kwargs: Any) -> dict:
        data = manifest(*ops, targets=[SERVER], **kwargs)
        data["defaults"] = self.NULL_DEFAULT if defaults is None else defaults
        return data

    def test_entry_preserves_sibling_user_entries(self):
        prof = self.profile()
        prof.write("settings.json", {self.PMP: {"claudeWork": self.USER}, "keep": 1})
        result = prof.apply(self.prefs(self.entry("codex", self.CODEX)))
        self.assertEqual(action(result, "codex"), APPLIED)
        self.assertEqual(
            prof.read(), {self.PMP: {"claudeWork": self.USER, "codex": self.CODEX}, "keep": 1}
        )
        self.assertIdempotent(prof, self.prefs(self.entry("codex", self.CODEX)))

    def test_entry_promotes_null_record(self):
        for mode in ("default", "enforce", "seedOnce"):
            with self.subTest(mode=mode):
                prof = self.profile()
                prof.write("settings.json", {self.PMP: None, "keep": 1})
                result = prof.apply(self.prefs(self.entry("codex", self.CODEX, mode=mode)))
                self.assertEqual(action(result, "codex"), APPLIED)
                self.assertEqual(prof.read(), {self.PMP: {"codex": self.CODEX}, "keep": 1})

    def test_entry_creates_absent_record(self):
        prof = self.profile()
        prof.apply(self.prefs(self.entry("codex", self.CODEX), self.entry("work", self.WORK)))
        self.assertEqual(prof.read(), {self.PMP: {"codex": self.CODEX, "work": self.WORK}})

    def test_retire_removes_only_the_owned_entry(self):
        prof = self.profile()
        prof.write("settings.json", {self.PMP: None})
        prof.apply(self.prefs(self.entry("codex", self.CODEX), self.entry("work", self.WORK)))
        prof.set("settings.json", [self.PMP, "claudeWork"], self.USER)
        result = prof.apply(self.prefs(self.entry("work", self.WORK)))
        self.assertEqual(action(result, "codex"), RETIRED)
        self.assertEqual(prof.read(), {self.PMP: {"claudeWork": self.USER, "work": self.WORK}})
        result = prof.apply(self.prefs())
        self.assertEqual(action(result, "work"), RETIRED)
        self.assertEqual(prof.read(), {self.PMP: {"claudeWork": self.USER}})

    def test_retire_after_user_reset_to_null(self):
        for mode, expected in (("default", PRESERVED_USER_EDIT), ("enforce", RETIRED)):
            with self.subTest(mode=mode):
                prof = self.profile()
                prof.apply(self.prefs(self.entry("codex", self.CODEX, mode=mode)))
                prof.write("settings.json", {self.PMP: None})
                result = prof.apply(self.prefs())
                self.assertEqual(action(result, "codex"), expected)
                self.assertEqual(prof.read(), {self.PMP: None})

    def test_default_mode_respects_user_reset_to_null(self):
        prof = self.profile()
        prof.apply(self.prefs(self.entry("codex", self.CODEX)))
        prof.write("settings.json", {self.PMP: None})
        result = prof.apply(self.prefs(self.entry("codex", self.CODEX)))
        self.assertEqual(action(result, "codex"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.read(), {self.PMP: None})

    def test_remove_record_entry_migration_on_null_record(self):
        migrate = [migration("drop", "removeRecordEntry", {"path": [self.PMP, "codex"]})]
        prof = self.profile()
        prof.write("settings.json", {self.PMP: None})
        result = prof.apply(self.prefs(migrations=migrate))
        self.assertEqual(action(result, "drop", kind="migration"), UNCHANGED)
        self.assertEqual(prof.read(), {self.PMP: None})

        prof = self.profile()
        prof.write("settings.json", {self.PMP: {"codex": self.CODEX, "claudeWork": self.USER}})
        result = prof.apply(self.prefs(migrations=migrate))
        self.assertEqual(action(result, "drop", kind="migration"), MIGRATED)
        self.assertEqual(prof.read(), {self.PMP: {"claudeWork": self.USER}})

    def test_whole_object_null_and_empty_still_work(self):
        for value, disk in ((None, None), ({}, {})):
            with self.subTest(value=value):
                prof = self.profile()
                prof.write("settings.json", {self.PMP: disk})
                result = prof.apply(self.prefs(op("pmp", [self.PMP], value, default=None)))
                self.assertEqual(action(result, "pmp"), UNCHANGED)
                self.assertEqual(prof.read(), {self.PMP: disk})

    def test_whole_object_owner_hands_over_to_entries(self):
        prof = self.profile()
        prof.apply(self.prefs(op("pmp", [self.PMP], {"codex": self.CODEX}, default=None)))
        prof.set("settings.json", [self.PMP, "claudeWork"], self.USER)
        result = prof.apply(self.prefs(self.entry("codex", self.CODEX)))
        self.assertEqual(action(result, "codex"), UNCHANGED)
        self.assertEqual(prof.read(), {self.PMP: {"claudeWork": self.USER, "codex": self.CODEX}})
        self.assertIsNone(prof.unit(SERVER, [self.PMP]))

    def test_whole_object_upgrade_preserves_clear_and_applies_untouched_change(self):
        updated = {"hiddenModels": ["gpt-newer"], "modelOrder": ["gpt-6-luna"]}
        for mode in ("default", "seedOnce"):
            with self.subTest(cleared_mode=mode):
                prof = self.profile()
                prof.apply(self.prefs(op("pmp", [self.PMP], {"codex": self.CODEX}, mode=mode, default=None)))
                prof.write("settings.json", {self.PMP: {}})
                result = prof.apply(self.prefs(self.entry("codex", self.CODEX, mode=mode)))
                self.assertEqual(action(result, "codex"), PRESERVED_USER_EDIT)
                self.assertEqual(prof.read(), {self.PMP: {}})

        prof = self.profile()
        prof.apply(self.prefs(op("pmp", [self.PMP], {"codex": self.CODEX}, default=None)))
        result = prof.apply(self.prefs(self.entry("codex", updated)))
        self.assertEqual(action(result, "codex"), APPLIED)
        self.assertEqual(prof.read(), {self.PMP: {"codex": updated}})

        prof = self.profile()
        prof.apply(self.prefs(op("pmp", [self.PMP], {"codex": self.CODEX}, default=None)))
        prof.set("settings.json", [self.PMP, "work"], self.USER)
        result = prof.apply(self.prefs(self.entry("codex", self.CODEX), self.entry("work", self.WORK)))
        self.assertEqual(action(result, "work"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", self.PMP, "work"), self.USER)
        prof.delete("settings.json", [self.PMP, "work"])
        result = prof.apply(self.prefs(self.entry("codex", self.CODEX), self.entry("work", self.WORK)))
        self.assertEqual(action(result, "work"), PRESERVED_USER_EDIT)
        self.assertIs(prof.get("settings.json", self.PMP, "work"), ABSENT)

    def test_null_ancestor_without_a_null_default_conflicts(self):
        for defaults in ({}, {self.PMP: {"hasDefault": True, "value": {}}}, {self.PMP: {"hasDefault": False}}):
            with self.subTest(defaults=defaults):
                prof = self.profile()
                prof.write("settings.json", {self.PMP: None})
                before = prof.raw("settings.json")
                with self.assertRaises(ConflictError):
                    prof.apply(self.prefs(self.entry("codex", self.CODEX), defaults=defaults))
                self.assertEqual(prof.raw("settings.json"), before)

    def test_null_defaults_only_apply_to_server_settings(self):
        prof = self.profile()
        prof.write("client-settings.json", {self.PMP: None})
        data = self.prefs(self.entry("codex", self.CODEX, target=CLIENT))
        data["targets"] = {CLIENT: TARGETS[CLIENT]}
        with self.assertRaises(ConflictError):
            prof.apply(data)

    def test_leaves_under_promoted_null_prune_back_to_absent(self):
        prof = self.profile()
        prof.write("settings.json", {"nullableRecord": None, "keep": 1})
        defaults = {"nullableRecord": {"hasDefault": True, "value": None}}
        prof.apply(self.prefs(leaves_op("lv", ["nullableRecord", "a"], {"b": 1}), defaults=defaults))
        self.assertEqual(prof.read(), {"nullableRecord": {"a": {"b": 1}}, "keep": 1})
        result = prof.apply(self.prefs(defaults=defaults))
        self.assertEqual(action(result, "lv"), RETIRED)
        self.assertEqual(prof.read(), {"keep": 1})

    def test_scalar_ancestor_still_conflicts(self):
        prof = self.profile()
        prof.write("settings.json", {self.PMP: "broken"})
        with self.assertRaises(ConflictError):
            prof.apply(self.prefs(self.entry("codex", self.CODEX)))


# ---------------------------------------------------------------------------
# 2. Modes


class EnforceModeTests(ReconcilerTestCase):
    def test_enforce_overwrites_user_value(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": 5})
        result = prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 60000)

    def test_enforce_never_omits_default_value(self):
        prof = self.profile()
        result = prof.apply(scalar_manifest(30000, 30000, mode="enforce"))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 30000)

    def test_enforce_rewrites_after_user_reset(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        prof.delete("settings.json", KEY)
        result = prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 60000)

    def test_enforce_unchanged_when_disk_matches(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        result = prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        self.assertEqual(action(result, "s"), UNCHANGED)
        self.assertFalse(result.has_changes)

    def test_enforce_bool_overwrites_int_lookalike(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": 1})
        prof.apply(scalar_manifest(True, False, mode="enforce"))
        self.assertIs(prof.get("settings.json", *KEY), True)

    def test_enforce_retire_removes_user_modified_value(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        prof.set("settings.json", KEY, 7)
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "s"), RETIRED)
        self.assertNotIn("setting", prof.read())
        self.assertIsNone(prof.unit(SERVER, KEY))

    def test_enforce_retire_none_keeps_value(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000, mode="enforce", retire="none"))
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "s"), UNCHANGED)
        self.assertEqual(prof.get("settings.json", *KEY), 60000)
        self.assertIsNone(prof.unit(SERVER, KEY))


class DefaultModeRetirementTests(ReconcilerTestCase):
    def test_default_retire_removes_unchanged_value(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "s"), RETIRED)
        self.assertNotIn("setting", prof.read())

    def test_default_retire_preserves_user_edit_and_releases_ownership(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.set("settings.json", KEY, 7)
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), 7)
        self.assertIsNone(prof.unit(SERVER, KEY))

    def test_default_retire_after_user_reset_keeps_absent(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.delete("settings.json", KEY)
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertIs(prof.get("settings.json", *KEY), ABSENT)

    def test_default_retire_of_omitted_default_is_noop(self):
        prof = self.profile()
        prof.apply(scalar_manifest(30000, 30000))
        before = prof.raw("settings.json")
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.raw("settings.json"), before)

    def test_readding_after_preserved_retirement_is_first_activation(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.set("settings.json", KEY, 7)
        prof.apply(manifest(targets=[SERVER]))
        result = prof.apply(scalar_manifest(60000, 30000))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), 7)


class SeedOnceTests(ReconcilerTestCase):
    def seed(self, value: Any = "seeded") -> dict:
        return manifest(op("s", KEY, value, mode="seedOnce"))

    def test_seed_writes_when_unseeded_and_absent(self):
        prof = self.profile()
        result = prof.apply(self.seed())
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), "seeded")
        self.assertIsNotNone(prof.seeded(SERVER, KEY))
        self.assertIsNone(prof.unit(SERVER, KEY))

    def test_seed_never_overwrites_pre_existing_value(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": "mine"})
        result = prof.apply(self.seed())
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), "mine")

    def test_seed_never_overwrites_after_user_edit(self):
        prof = self.profile()
        prof.apply(self.seed())
        prof.set("settings.json", KEY, "mine")
        result = prof.apply(self.seed("changed"))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), "mine")

    def test_seed_never_rewrites_after_user_delete(self):
        prof = self.profile()
        prof.apply(self.seed())
        prof.delete("settings.json", KEY)
        prof.apply(self.seed())
        self.assertIs(prof.get("settings.json", *KEY), ABSENT)

    def test_seed_changed_declaration_does_not_overwrite_seeded_value(self):
        prof = self.profile()
        prof.apply(self.seed())
        prof.apply(self.seed("v2"))
        self.assertEqual(prof.get("settings.json", *KEY), "seeded")

    def test_seed_not_retired_when_removed(self):
        prof = self.profile()
        prof.apply(self.seed())
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual([e for e in result.events if e.id == "s"], [])
        self.assertEqual(prof.get("settings.json", *KEY), "seeded")
        self.assertIsNotNone(prof.seeded(SERVER, KEY))

    def test_seed_survives_removal_and_readdition(self):
        prof = self.profile()
        prof.apply(self.seed())
        prof.set("settings.json", KEY, "mine")
        prof.apply(manifest(targets=[SERVER]))
        prof.apply(manifest(targets=[SERVER]))
        result = prof.apply(self.seed("other"))
        self.assertEqual(action(result, "s"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *KEY), "mine")

    def test_seed_survives_removal_delete_and_readdition(self):
        prof = self.profile()
        prof.apply(self.seed())
        prof.apply(manifest(targets=[SERVER]))
        prof.delete("settings.json", KEY)
        prof.apply(self.seed())
        self.assertIs(prof.get("settings.json", *KEY), ABSENT)

    def test_seed_default_value_is_written_once(self):
        prof = self.profile()
        result = prof.apply(manifest(op("s", KEY, 30000, mode="seedOnce", default=30000)))
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 30000)

    def test_seed_requires_retire_none(self):
        prof = self.profile()
        with self.assertRaises(ValidationError):
            prof.apply(manifest(op("s", KEY, 1, mode="seedOnce", retire="removeKey")))

    def test_seed_is_idempotent(self):
        prof = self.profile()
        prof.apply(self.seed())
        self.assertIdempotent(prof, self.seed())


# ---------------------------------------------------------------------------
# 3. Atomic ModelSelection


class ModelSelectionTests(ReconcilerTestCase):
    A = {
        "instanceId": "codex",
        "model": "gpt-6-luna",
        "options": [{"id": "reasoningEffort", "value": "high"}, {"id": "fast", "value": True}],
    }
    B = {"instanceId": "claudeAgent", "model": "claude-opus-5"}
    C = {"instanceId": "claudeAgent", "model": "claude-sonnet-5", "options": [{"id": "thinking", "value": 2048}]}
    NAMES = ["defaultModelSelection", "textGenerationModelSelection", "reviewGuideModelSelection"]

    def sel(self, name: str, value: Any, mode: str = "default") -> dict:
        return manifest(op(name, [name], value, mode=mode, default=None))

    def test_switch_with_options_to_without_options_leaves_no_stale_options(self):
        for name in self.NAMES:
            with self.subTest(name=name):
                prof = self.profile()
                prof.apply(self.sel(name, self.A))
                result = prof.apply(self.sel(name, self.B))
                self.assertEqual(action(result, name), APPLIED)
                self.assertEqual(prof.get("settings.json", name), self.B)

    def test_switch_between_different_option_sets(self):
        prof = self.profile()
        prof.apply(self.sel("defaultModelSelection", self.A))
        prof.apply(self.sel("defaultModelSelection", self.C))
        self.assertEqual(prof.get("settings.json", "defaultModelSelection"), self.C)

    def test_switch_without_options_to_with_options(self):
        prof = self.profile()
        prof.apply(self.sel("defaultModelSelection", self.B))
        prof.apply(self.sel("defaultModelSelection", self.A))
        self.assertEqual(prof.get("settings.json", "defaultModelSelection"), self.A)

    def test_enforce_replaces_user_partial_edit_atomically(self):
        prof = self.profile()
        prof.apply(self.sel("defaultModelSelection", self.A, mode="enforce"))
        prof.set("settings.json", ["defaultModelSelection"], {**self.A, "extra": 1, "model": "other"})
        prof.apply(self.sel("defaultModelSelection", self.B, mode="enforce"))
        self.assertEqual(prof.get("settings.json", "defaultModelSelection"), self.B)

    def test_default_preserves_user_selection_whole(self):
        prof = self.profile()
        prof.apply(self.sel("defaultModelSelection", self.A))
        user = {**self.A, "options": [{"id": "reasoningEffort", "value": "low"}]}
        prof.set("settings.json", ["defaultModelSelection"], user)
        result = prof.apply(self.sel("defaultModelSelection", self.B))
        self.assertEqual(action(result, "defaultModelSelection"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", "defaultModelSelection"), user)

    def test_switch_to_null_selection(self):
        prof = self.profile()
        prof.apply(self.sel("defaultModelSelection", self.A))
        result = prof.apply(self.sel("defaultModelSelection", None))
        self.assertEqual(action(result, "defaultModelSelection"), APPLIED)
        self.assertIsNone(prof.get("settings.json", "defaultModelSelection"))


# ---------------------------------------------------------------------------
# 4. Leaves


STORAGE = ["storageCleanup"]
STORAGE_DEFAULTS = {
    ("storageCleanup", "logsAfterDays"): None,
    ("storageCleanup", "worktreeOnMerge"): False,
}
LOGS = ["storageCleanup", "logsAfterDays"]
MERGE = ["storageCleanup", "worktreeOnMerge"]


def storage(value: dict, mode: str = "default", **kwargs: Any) -> dict:
    return manifest(leaves_op("sc", STORAGE, value, defaults=STORAGE_DEFAULTS, mode=mode), **kwargs)


class LeavesTests(ReconcilerTestCase):
    def test_leaf_units_reconciled_independently_on_first_activation(self):
        prof = self.profile()
        result = prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": False}))
        self.assertEqual(action(result, "sc", LOGS), APPLIED)
        self.assertEqual(action(result, "sc", MERGE), UNCHANGED)
        self.assertEqual(prof.get("settings.json", *STORAGE), {"logsAfterDays": 14})
        self.assertForms(prof, LOGS, [14])
        self.assertForms(prof, MERGE, [False, ABSENT_JSON])

    def test_editing_leaf_a_marks_only_leaf_a_diverged(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": False}))
        prof.set("settings.json", LOGS, 30)
        result = prof.apply(storage({"logsAfterDays": 7, "worktreeOnMerge": True}))
        self.assertEqual(action(result, "sc", LOGS), PRESERVED_USER_EDIT)
        self.assertEqual(action(result, "sc", MERGE), APPLIED)
        self.assertEqual(prof.get("settings.json", *STORAGE), {"logsAfterDays": 30, "worktreeOnMerge": True})

    def test_partial_retirement_retires_only_removed_leaf(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        result = prof.apply(storage({"logsAfterDays": 14}))
        self.assertEqual(action(result, "sc", MERGE), RETIRED)
        self.assertEqual(action(result, "sc", LOGS), UNCHANGED)
        self.assertEqual(prof.get("settings.json", *STORAGE), {"logsAfterDays": 14})
        self.assertIsNone(prof.unit(SERVER, MERGE))

    def test_partial_retirement_preserves_user_edited_leaf(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        prof.set("settings.json", MERGE, "user")
        result = prof.apply(storage({"logsAfterDays": 14}))
        self.assertEqual(action(result, "sc", MERGE), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *MERGE), "user")

    def test_retiring_all_leaves_cleans_created_parent(self):
        prof = self.profile()
        prof.write("settings.json", {"keep": 1})
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        self.assertEqual(prof.ledger()["createdParents"], {SERVER: [STORAGE]})
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read(), {"keep": 1})
        self.assertEqual(prof.ledger()["createdParents"], {})

    def test_retiring_all_leaves_keeps_parent_with_user_sibling(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        prof.set("settings.json", ["storageCleanup", "browserArtifactsAfterDays"], 3)
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.get("settings.json", *STORAGE), {"browserArtifactsAfterDays": 3})

    def test_multi_step_retirement_cleans_parent_at_last_leaf(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        prof.apply(storage({"worktreeOnMerge": True}))
        self.assertEqual(prof.get("settings.json", *STORAGE), {"worktreeOnMerge": True})
        self.assertEqual(prof.ledger()["createdParents"], {SERVER: [STORAGE]})
        prof.apply(manifest(targets=[SERVER]))
        self.assertNotIn("storageCleanup", prof.read())

    def test_pre_existing_empty_parent_is_not_deleted(self):
        prof = self.profile()
        prof.write("settings.json", {"storageCleanup": {}})
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        self.assertEqual(prof.ledger()["createdParents"], {})
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read(), {"storageCleanup": {}})

    def test_non_dict_ancestor_raises_conflict_and_leaves_disk(self):
        for scalar in [5, "x", None, [], True]:
            with self.subTest(scalar=scalar):
                prof = self.profile()
                prof.write("settings.json", {"storageCleanup": scalar})
                before = prof.raw("settings.json")
                with self.assertRaises(ConflictError):
                    prof.apply(storage({"logsAfterDays": 14}))
                self.assertEqual(prof.raw("settings.json"), before)
                self.assertIsNone(prof.ledger())

    def test_user_reset_of_leaf_not_resurrected(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        prof.delete("settings.json", LOGS)
        result = prof.apply(storage({"logsAfterDays": 21, "worktreeOnMerge": True}))
        self.assertEqual(action(result, "sc", LOGS), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *STORAGE), {"worktreeOnMerge": True})

    def test_user_deleting_whole_parent_is_reset_for_each_leaf(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        prof.delete("settings.json", STORAGE)
        result = prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        self.assertEqual(action(result, "sc", LOGS), PRESERVED_USER_EDIT)
        self.assertEqual(action(result, "sc", MERGE), PRESERVED_USER_EDIT)
        self.assertNotIn("storageCleanup", prof.read())

    def test_enforce_leaves_retire_removes_edited_leaf(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}, mode="enforce"))
        prof.set("settings.json", LOGS, 99)
        prof.apply(manifest(targets=[SERVER]))
        self.assertNotIn("storageCleanup", prof.read())

    def test_leaves_idempotent(self):
        prof = self.profile()
        data = storage({"logsAfterDays": 14, "worktreeOnMerge": True})
        prof.apply(data)
        self.assertIdempotent(prof, data)

    def test_leaf_value_can_be_empty_object_or_array(self):
        prof = self.profile()
        prof.apply(manifest(leaves_op("g", ["group"], {"obj": {}, "arr": []})))
        self.assertEqual(prof.read(), {"group": {"obj": {}, "arr": []}})


CLAUDE = ["providerInstances", "claudeAgent"]
CLAUDE_VALUE = {"driver": "claudeAgent", "enabled": True, "config": {"binaryPath": "/opt/claude"}}


def claude(value: dict = CLAUDE_VALUE, mode: str = "default") -> dict:
    return manifest(leaves_op("claude", CLAUDE, value, mode=mode))


class NestedLeavesTests(ReconcilerTestCase):
    def test_nested_leaves_create_both_parents(self):
        prof = self.profile()
        prof.apply(claude())
        self.assertEqual(prof.get("settings.json", *CLAUDE), CLAUDE_VALUE)
        self.assertEqual(
            prof.ledger()["createdParents"][SERVER],
            [["providerInstances"], CLAUDE, [*CLAUDE, "config"]],
        )

    def test_nested_leaf_edit_isolated(self):
        prof = self.profile()
        prof.apply(claude())
        prof.set("settings.json", [*CLAUDE, "config", "binaryPath"], "/usr/bin/claude")
        result = prof.apply(claude({**CLAUDE_VALUE, "enabled": False, "config": {"binaryPath": "/new"}}))
        self.assertEqual(action(result, "claude", [*CLAUDE, "enabled"]), APPLIED)
        self.assertEqual(action(result, "claude", [*CLAUDE, "config", "binaryPath"]), PRESERVED_USER_EDIT)
        self.assertEqual(
            prof.get("settings.json", *CLAUDE),
            {"driver": "claudeAgent", "enabled": False, "config": {"binaryPath": "/usr/bin/claude"}},
        )

    def test_nested_partial_retirement_prunes_only_empty_created_parent(self):
        prof = self.profile()
        prof.apply(claude())
        prof.apply(claude({"driver": "claudeAgent", "enabled": True}))
        self.assertEqual(prof.get("settings.json", *CLAUDE), {"driver": "claudeAgent", "enabled": True})

    def test_nested_full_retirement_prunes_all_created_parents(self):
        prof = self.profile()
        prof.write("settings.json", {"other": 1})
        prof.apply(claude())
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read(), {"other": 1})

    def test_nested_retirement_keeps_user_record_sibling(self):
        prof = self.profile()
        prof.write("settings.json", {"providerInstances": {"custom": {"driver": "codex"}}})
        prof.apply(claude())
        self.assertEqual(prof.ledger()["createdParents"][SERVER], [CLAUDE, [*CLAUDE, "config"]])
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read(), {"providerInstances": {"custom": {"driver": "codex"}}})

    def test_nested_retirement_keeps_user_added_leaf(self):
        prof = self.profile()
        prof.apply(claude())
        prof.set("settings.json", [*CLAUDE, "userKey"], "x")
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read(), {"providerInstances": {"claudeAgent": {"userKey": "x"}}})

    def test_nested_scalar_ancestor_conflict(self):
        prof = self.profile()
        prof.write("settings.json", {"providerInstances": {"claudeAgent": "broken"}})
        with self.assertRaises(ConflictError):
            prof.apply(claude())
        self.assertEqual(prof.read(), {"providerInstances": {"claudeAgent": "broken"}})


# ---------------------------------------------------------------------------
# 5. recordEntry


GITHUB_MCP = {"command": "github-mcp", "args": ["--stdio"]}


def mcp(value: dict = GITHUB_MCP, mode: str = "default", retire: str | None = None) -> dict:
    return manifest(
        op("mcp.github", ["mcpServers", "github"], value, mode=mode, strategy="recordEntry", retire=retire)
    )


class RecordEntryTests(ReconcilerTestCase):
    def test_record_entry_written_beside_user_entries(self):
        prof = self.profile()
        prof.write("settings.json", {"mcpServers": {"local": {"command": "mine"}}})
        prof.apply(mcp())
        self.assertEqual(prof.read()["mcpServers"], {"local": {"command": "mine"}, "github": GITHUB_MCP})

    def test_record_entry_update_preserves_siblings(self):
        prof = self.profile()
        prof.write("settings.json", {"mcpServers": {"local": {"command": "mine"}}})
        prof.apply(mcp())
        new = {"command": "github-mcp-v2"}
        result = prof.apply(mcp(new))
        self.assertEqual(action(result, "mcp.github"), APPLIED)
        self.assertEqual(prof.read()["mcpServers"], {"local": {"command": "mine"}, "github": new})

    def test_record_entry_replaces_whole_entry(self):
        prof = self.profile()
        prof.apply(mcp())
        prof.apply(mcp({"url": "https://example.invalid"}))
        self.assertEqual(prof.get("settings.json", "mcpServers", "github"), {"url": "https://example.invalid"})

    def test_dotted_record_key_is_single_segment(self):
        prof = self.profile()
        prof.write("settings.json", {"sourceControlHosts": {"gitlab.com": {"kind": "gitlab"}}})
        value = {"kind": "github", "apiUrl": "https://api.github.com"}
        prof.apply(manifest(op("gh", ["sourceControlHosts", "github.com"], value, strategy="recordEntry")))
        self.assertEqual(
            prof.read()["sourceControlHosts"],
            {"gitlab.com": {"kind": "gitlab"}, "github.com": value},
        )
        self.assertNotIn("github", prof.read()["sourceControlHosts"])
        self.assertIsNotNone(prof.unit(SERVER, ["sourceControlHosts", "github.com"]))

    def test_remove_entry_if_owned_deletes_unchanged_in_default(self):
        prof = self.profile()
        prof.write("settings.json", {"mcpServers": {"local": {"command": "mine"}}})
        prof.apply(mcp())
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "mcp.github"), RETIRED)
        self.assertEqual(prof.read()["mcpServers"], {"local": {"command": "mine"}})

    def test_remove_entry_if_owned_preserves_modified_in_default(self):
        prof = self.profile()
        prof.apply(mcp())
        prof.set("settings.json", ["mcpServers", "github", "args"], ["--http"])
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "mcp.github"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", "mcpServers", "github", "args"), ["--http"])

    def test_remove_entry_if_owned_unconditional_in_enforce(self):
        prof = self.profile()
        prof.write("settings.json", {"mcpServers": {"local": {"command": "mine"}}})
        prof.apply(mcp(mode="enforce"))
        prof.set("settings.json", ["mcpServers", "github", "args"], ["--http"])
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "mcp.github"), RETIRED)
        self.assertEqual(prof.read()["mcpServers"], {"local": {"command": "mine"}})

    def test_record_entry_retire_remove_key(self):
        prof = self.profile()
        prof.apply(mcp(retire="removeKey"))
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read()["mcpServers"], {})

    def test_record_entry_user_edit_preserved_while_declared(self):
        prof = self.profile()
        prof.apply(mcp())
        prof.set("settings.json", ["mcpServers", "github"], {"command": "user"})
        result = prof.apply(mcp({"command": "github-mcp-v3"}))
        self.assertEqual(action(result, "mcp.github"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", "mcpServers", "github"), {"command": "user"})

    def test_provider_instances_record_preserves_custom_entry(self):
        prof = self.profile()
        prof.write("settings.json", {"providerInstances": {"custom": {"driver": "pi", "enabled": True}}})
        value = {"driver": "codex", "enabled": True}
        prof.apply(manifest(op("codex", ["providerInstances", "codex"], value, strategy="recordEntry")))
        self.assertEqual(
            prof.read()["providerInstances"],
            {"custom": {"driver": "pi", "enabled": True}, "codex": value},
        )
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.read()["providerInstances"], {"custom": {"driver": "pi", "enabled": True}})

    def test_record_entry_requires_two_segment_path(self):
        with self.assertRaises(ValidationError):
            self.profile().apply(manifest(op("bad", ["mcpServers"], {}, strategy="recordEntry")))


# ---------------------------------------------------------------------------
# 6. setMembers


SKILLS = ["disabledSkills"]


def skills(members: list, mode: str = "default", retire: str | None = None, default: Any = NO_DEFAULT) -> dict:
    return manifest(op("skills", SKILLS, members, mode=mode, strategy="setMembers", retire=retire, default=default))


class SetMembersTests(ReconcilerTestCase):
    def owned(self, prof: Profile) -> list:
        return prof.unit(SERVER, SKILLS)["ownedMembers"]

    def test_creates_array_and_owns_members(self):
        prof = self.profile()
        result = prof.apply(skills(["a", "b"]))
        self.assertEqual(action(result, "skills"), APPLIED)
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a", "b"])
        self.assertEqual(self.owned(prof), ["a", "b"])
        self.assertEqual(prof.unit(SERVER, SKILLS)["declaredMembers"], ["a", "b"])

    def test_never_claims_pre_existing_member(self):
        prof = self.profile()
        prof.write("settings.json", {"disabledSkills": ["a", "user"]})
        prof.apply(skills(["a", "b"]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a", "user", "b"])
        self.assertEqual(self.owned(prof), ["b"])

    def test_pre_existing_member_survives_removal_from_manifest(self):
        prof = self.profile()
        prof.write("settings.json", {"disabledSkills": ["a"]})
        prof.apply(skills(["a", "b"]))
        prof.apply(skills(["c"]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a", "c"])

    def test_removed_member_deleted_only_if_owned(self):
        prof = self.profile()
        prof.apply(skills(["a", "b"]))
        prof.apply(skills(["a"]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a"])
        self.assertEqual(self.owned(prof), ["a"])

    def test_user_deleted_member_not_resurrected(self):
        prof = self.profile()
        prof.apply(skills(["a", "b"]))
        prof.set("settings.json", SKILLS, ["b"])
        result = prof.apply(skills(["a", "b"]))
        self.assertEqual(action(result, "skills"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *SKILLS), ["b"])
        self.assertEqual(self.owned(prof), ["b"])

    def test_relinquished_member_readded_by_user_is_not_retired(self):
        prof = self.profile()
        prof.apply(skills(["a", "b"]))
        prof.set("settings.json", SKILLS, ["b"])
        prof.apply(skills(["a", "b"]))
        prof.set("settings.json", SKILLS, ["b", "a"])
        prof.apply(skills(["a", "b"]))
        self.assertEqual(self.owned(prof), ["b"])
        prof.apply(skills(["b"]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["b", "a"])
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a"])

    def test_newly_declared_member_added_beside_user_members(self):
        prof = self.profile()
        prof.apply(skills(["a"]))
        prof.set("settings.json", SKILLS, ["a", "user"])
        prof.apply(skills(["a", "b"]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a", "user", "b"])
        self.assertEqual(self.owned(prof), ["a", "b"])

    def test_retire_remove_owned_members_keeps_user_members(self):
        prof = self.profile()
        prof.write("settings.json", {"disabledSkills": ["user"]})
        prof.apply(skills(["a", "b"]))
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "skills"), RETIRED)
        self.assertEqual(prof.get("settings.json", *SKILLS), ["user"])

    def test_retire_remove_owned_members_leaves_empty_array(self):
        prof = self.profile()
        prof.apply(skills(["a"]))
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.get("settings.json", *SKILLS), [])

    def test_retire_remove_key_default_unchanged_deletes(self):
        prof = self.profile()
        prof.apply(skills(["a"], retire="removeKey"))
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "skills"), RETIRED)
        self.assertIs(prof.get("settings.json", *SKILLS), ABSENT)

    def test_retire_remove_key_default_changed_preserves(self):
        prof = self.profile()
        prof.apply(skills(["a"], retire="removeKey"))
        prof.set("settings.json", SKILLS, ["a", "user"])
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "skills"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a", "user"])

    def test_retire_remove_key_enforce_unconditional(self):
        prof = self.profile()
        prof.apply(skills(["a"], mode="enforce", retire="removeKey"))
        prof.set("settings.json", SKILLS, ["a", "user"])
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "skills"), RETIRED)
        self.assertIs(prof.get("settings.json", *SKILLS), ABSENT)

    def test_retire_none_keeps_members(self):
        prof = self.profile()
        prof.apply(skills(["a"], retire="none"))
        prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["a"])

    def test_enforce_readds_user_deleted_member(self):
        prof = self.profile()
        prof.apply(skills(["a", "b"], mode="enforce"))
        prof.set("settings.json", SKILLS, ["b", "user"])
        prof.apply(skills(["a", "b"], mode="enforce"))
        self.assertEqual(prof.get("settings.json", *SKILLS), ["b", "user", "a"])

    def test_user_reset_of_whole_array_respected(self):
        prof = self.profile()
        prof.apply(skills(["a"], default=[]))
        prof.delete("settings.json", SKILLS)
        result = prof.apply(skills(["a", "b"], default=[]))
        self.assertEqual(action(result, "skills"), PRESERVED_USER_EDIT)
        self.assertIs(prof.get("settings.json", *SKILLS), ABSENT)

    def test_empty_default_array_left_omitted(self):
        prof = self.profile()
        result = prof.apply(skills([], default=[]))
        self.assertEqual(action(result, "skills"), UNCHANGED)
        self.assertIs(prof.get("settings.json", *SKILLS), ABSENT)

    def test_canonical_identity_true_is_not_one(self):
        prof = self.profile()
        prof.write("settings.json", {"hiddenModels": [1]})
        prof.apply(manifest(op("hm", ["hiddenModels"], [True], strategy="setMembers")))
        self.assertJSON(prof.get("settings.json", "hiddenModels"), [1, True])
        self.assertJSON(prof.unit(SERVER, ["hiddenModels"])["ownedMembers"], [True])

    def test_canonical_identity_objects_ignore_key_order(self):
        prof = self.profile()
        prof.write("settings.json", {"hiddenModels": [{"model": "m", "provider": "p"}]})
        prof.apply(manifest(op("hm", ["hiddenModels"], [{"provider": "p", "model": "m"}], strategy="setMembers")))
        self.assertEqual(prof.get("settings.json", "hiddenModels"), [{"model": "m", "provider": "p"}])
        self.assertEqual(prof.unit(SERVER, ["hiddenModels"])["ownedMembers"], [])

    def test_non_array_disk_value_conflicts(self):
        prof = self.profile()
        prof.write("settings.json", {"disabledSkills": "a"})
        with self.assertRaises(ConflictError):
            prof.apply(skills(["a"]))
        self.assertEqual(prof.read(), {"disabledSkills": "a"})

    def test_retire_owned_members_on_non_array_preserves(self):
        prof = self.profile()
        prof.apply(skills(["a"]))
        prof.set("settings.json", SKILLS, "scalar")
        result = prof.apply(manifest(targets=[SERVER]))
        self.assertEqual(action(result, "skills"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.get("settings.json", *SKILLS), "scalar")

    def test_duplicate_members_in_manifest_rejected(self):
        with self.assertRaises(ValidationError):
            self.profile().apply(skills(["a", "a"]))

    def test_set_members_idempotent(self):
        prof = self.profile()
        prof.write("settings.json", {"disabledSkills": ["user"]})
        prof.apply(skills(["a"]))
        self.assertIdempotent(prof, skills(["a"]))


# ---------------------------------------------------------------------------
# 7. keybindingRules


def rule(key: str, command: str, when: str | None = None) -> dict:
    result = {"key": key, "command": command}
    if when is not None:
        result["when"] = when
    return result


class KeybindingRulesTests(ReconcilerTestCase):
    KB = "keybindings.json"

    def owned(self, prof: Profile) -> list:
        return prof.unit(KEYS, [])["ownedMembers"]

    def test_creates_keybindings_file(self):
        prof = self.profile()
        result = prof.apply(manifest(keys_op("kb", [rule("mod+k", "palette")])))
        self.assertEqual(action(result, "kb"), APPLIED)
        self.assertEqual(prof.read(self.KB), [rule("mod+k", "palette")])
        self.assertEqual(stat.S_IMODE(prof.path(self.KB).stat().st_mode), 0o644)

    def test_dedup_across_repeated_runs(self):
        prof = self.profile()
        data = manifest(keys_op("kb", [rule("mod+k", "palette")]))
        prof.apply(data)
        prof.apply(data)
        self.assertEqual(prof.read(self.KB), [rule("mod+k", "palette")])
        self.assertIdempotent(prof, data)

    def test_dedup_against_equivalent_spelling_in_later_manifest(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("ctrl+shift+k", "x", "a && b")])))
        result = prof.apply(manifest(keys_op("kb", [rule("SHIFT+CONTROL+K", " x ", "  a   &&  b ")])))
        self.assertEqual(action(result, "kb"), UNCHANGED)
        self.assertEqual(len(prof.read(self.KB)), 1)

    def test_never_claims_pre_existing_user_binding(self):
        prof = self.profile()
        prof.write(self.KB, [rule("CMD+K", "palette")])
        prof.apply(manifest(keys_op("kb", [rule("meta+k", "palette")])))
        self.assertEqual(prof.read(self.KB), [rule("CMD+K", "palette")])
        self.assertEqual(self.owned(prof), [])
        prof.apply(manifest(targets=[KEYS]))
        self.assertEqual(prof.read(self.KB), [rule("CMD+K", "palette")])

    def test_preserves_unknown_user_entries_and_order(self):
        prof = self.profile()
        user = [
            rule("ctrl+b", "b"),
            {"weird": 1},
            "a string",
            {"key": "ctrl+c", "command": "c", "when": "x", "extra": True},
            {"key": 5, "command": "bad"},
            rule("ctrl+a", "a"),
        ]
        prof.write(self.KB, user)
        prof.apply(manifest(keys_op("kb", [rule("mod+z", "z"), rule("mod+y", "y")])))
        self.assertEqual(prof.read(self.KB), [*user, rule("mod+z", "z"), rule("mod+y", "y")])
        prof.apply(manifest(targets=[KEYS]))
        self.assertEqual(prof.read(self.KB), user)

    def test_when_presence_is_part_of_identity(self):
        prof = self.profile()
        prof.write(self.KB, [rule("mod+k", "palette")])
        prof.apply(manifest(keys_op("kb", [rule("mod+k", "palette", "editorFocus")])))
        self.assertEqual(
            prof.read(self.KB), [rule("mod+k", "palette"), rule("mod+k", "palette", "editorFocus")]
        )

    def test_multi_chord_order_creates_distinct_rules(self):
        prof = self.profile()
        prof.write(self.KB, [rule("ctrl+k ctrl+shift+c", "cmd")])
        prof.apply(manifest(keys_op("kb", [rule("ctrl+shift+k ctrl+c", "cmd")])))
        self.assertEqual(len(prof.read(self.KB)), 2)

    def test_multi_chord_equivalent_spelling_deduped(self):
        prof = self.profile()
        prof.write(self.KB, [rule("ctrl+k shift+mod+esc", "cmd")])
        prof.apply(manifest(keys_op("kb", [rule("CONTROL+k MOD+SHIFT+escape", "cmd")])))
        self.assertEqual(prof.read(self.KB), [rule("ctrl+k shift+mod+esc", "cmd")])

    def test_space_spellings_share_identity(self):
        prof = self.profile()
        prof.write(self.KB, [rule("mod+ ", "voice")])
        prof.apply(manifest(keys_op("kb", [rule("mod+space", "voice")])))
        self.assertEqual(prof.read(self.KB), [rule("mod+ ", "voice")])

    def test_bare_space_rule_round_trips_through_ledger(self):
        prof = self.profile()
        data = manifest(keys_op("kb", [rule("space", "toggle")]))
        prof.apply(data)
        self.assertEqual(prof.read(self.KB), [rule("space", "toggle")])
        self.assertEqual(prof.unit(KEYS, [])["declaredMembers"], [rule("space", "toggle")])
        self.assertIdempotent(prof, data)
        prof.apply(manifest(targets=[KEYS]))
        self.assertEqual(prof.read(self.KB), [])

    def test_plus_key_rule(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("mod++", "zoomIn"), rule("+", "plus")])))
        prof.apply(manifest(keys_op("kb", [rule("MOD++", "zoomIn"), rule("+", "plus")])))
        self.assertEqual(prof.read(self.KB), [rule("mod++", "zoomIn"), rule("+", "plus")])

    def test_declared_members_stored_canonically(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("Shift+Cmd+P", " palette ", " a   b ")])))
        self.assertEqual(prof.unit(KEYS, [])["declaredMembers"], [rule("shift+meta+p", "palette", "a b")])

    def test_remove_owned_members_removes_only_owned(self):
        prof = self.profile()
        prof.write(self.KB, [rule("ctrl+u", "user")])
        prof.apply(manifest(keys_op("kb", [rule("mod+k", "a"), rule("mod+j", "b")])))
        prof.apply(manifest(keys_op("kb", [rule("mod+j", "b")])))
        self.assertEqual(prof.read(self.KB), [rule("ctrl+u", "user"), rule("mod+j", "b")])
        prof.apply(manifest(targets=[KEYS]))
        self.assertEqual(prof.read(self.KB), [rule("ctrl+u", "user")])

    def test_retirement_matches_user_respelled_owned_rule(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("mod+k", "a")])))
        prof.write(self.KB, [rule("MOD+K", "a")])
        prof.apply(manifest(targets=[KEYS]))
        self.assertEqual(prof.read(self.KB), [])

    def test_user_deleted_managed_rule_not_resurrected(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("mod+k", "a"), rule("mod+j", "b")])))
        prof.write(self.KB, [rule("mod+j", "b")])
        result = prof.apply(manifest(keys_op("kb", [rule("mod+k", "a"), rule("mod+j", "b")])))
        self.assertEqual(action(result, "kb"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.read(self.KB), [rule("mod+j", "b")])

    def test_cap_refusal_before_modifying_disk(self):
        prof = self.profile()
        user = [rule(f"ctrl+alt+{i}", f"user.{i}") for i in range(MAX_KEYBINDINGS - 1)]
        prof.write(self.KB, user)
        before = prof.raw(self.KB)
        with self.assertRaises(ConflictError):
            prof.apply(manifest(keys_op("kb", [rule("mod+1", "a"), rule("mod+2", "b")])))
        self.assertEqual(prof.raw(self.KB), before)
        self.assertIsNone(prof.ledger())

    def test_cap_exactly_256_allowed(self):
        prof = self.profile()
        user = [rule(f"ctrl+alt+{i}", f"user.{i}") for i in range(MAX_KEYBINDINGS - 1)]
        prof.write(self.KB, user)
        prof.apply(manifest(keys_op("kb", [rule("mod+1", "a")])))
        self.assertEqual(len(prof.read(self.KB)), MAX_KEYBINDINGS)

    def test_cap_counts_existing_owned_rules_once(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("mod+1", "a")])))
        doc = prof.read(self.KB) + [rule(f"ctrl+alt+{i}", f"u.{i}") for i in range(MAX_KEYBINDINGS - 1)]
        prof.write(self.KB, doc)
        prof.apply(manifest(keys_op("kb", [rule("mod+1", "a")])))
        self.assertEqual(len(prof.read(self.KB)), MAX_KEYBINDINGS)

    def test_manifest_over_256_rules_rejected(self):
        rules = [rule(f"ctrl+{i}", f"c.{i}") for i in range(MAX_KEYBINDINGS + 1)]
        with self.assertRaises(ValidationError):
            self.profile().apply(manifest(keys_op("kb", rules)))

    def test_duplicate_canonical_rules_rejected(self):
        with self.assertRaises(ValidationError):
            self.profile().apply(manifest(keys_op("kb", [rule("cmd+k", "a"), rule("meta+k", "a")])))

    def test_enforce_readds_user_deleted_rule(self):
        prof = self.profile()
        data = manifest(keys_op("kb", [rule("mod+k", "a")], mode="enforce"))
        prof.apply(data)
        prof.write(self.KB, [rule("ctrl+u", "user")])
        prof.apply(data)
        self.assertEqual(prof.read(self.KB), [rule("ctrl+u", "user"), rule("mod+k", "a")])

    def test_seed_once_rules_seeded_once(self):
        prof = self.profile()
        prof.apply(manifest(keys_op("kb", [rule("mod+k", "a")], mode="seedOnce")))
        prof.write(self.KB, [])
        prof.apply(manifest(keys_op("kb", [rule("mod+k", "a"), rule("mod+j", "b")], mode="seedOnce")))
        self.assertEqual(prof.read(self.KB), [])

    def test_atomic_json_array_replaces_whole_file(self):
        prof = self.profile()
        prof.write(self.KB, [rule("ctrl+u", "user")])
        rules = [rule("mod+k", "a")]
        prof.apply(manifest(op("kb", [], rules, target=KEYS, mode="enforce", retire="none")))
        self.assertEqual(prof.read(self.KB), rules)

    def test_atomic_json_array_requires_retire_none(self):
        with self.assertRaises(ValidationError):
            self.profile().apply(manifest(op("kb", [], [], target=KEYS, retire="removeKey")))

    def test_non_array_keybindings_file_conflicts(self):
        prof = self.profile()
        prof.write(self.KB, {"not": "array"})
        with self.assertRaises(ConflictError):
            prof.apply(manifest(keys_op("kb", [rule("mod+k", "a")])))


# ---------------------------------------------------------------------------
# 8. Themes


def theme_spec(source: str, digest: str, mode: str | None = None, retire: str | None = None) -> dict:
    spec = {"sourcePath": source, "contentHash": digest}
    if mode is not None:
        spec["mode"] = mode
    if retire is not None:
        spec["retire"] = retire
    return spec


class ThemeTests(ReconcilerTestCase):
    V1 = {"name": "Nord", "colors": {"bg": "#2e3440"}}
    V2 = {"name": "Nord", "colors": {"bg": "#3b4252"}}

    def themed(self, prof: Profile, content: dict, mode: str | None = None, retire: str | None = None,
               name: str = "nord-frost", prefixed: bool = True) -> dict:
        source, digest = prof.theme_source(content)
        return manifest(
            themes={name: theme_spec(source, f"sha256:{digest}" if prefixed else digest, mode, retire)},
            targets=[SERVER, THEMES],
        )

    def theme_path(self, prof: Profile, name: str = "nord-frost") -> Path:
        return prof.path(f"themes/{name}.json")

    def test_theme_copied_as_regular_file(self):
        prof = self.profile()
        result = prof.apply(self.themed(prof, self.V1))
        self.assertEqual(action(result, "nord-frost", kind="theme"), APPLIED)
        path = self.theme_path(prof)
        self.assertFalse(path.is_symlink())
        mode = os.lstat(path).st_mode
        self.assertTrue(stat.S_ISREG(mode))
        self.assertEqual(stat.S_IMODE(mode), 0o644)
        self.assertEqual(json.loads(path.read_bytes()), self.V1)

    def test_bare_hex_hash_accepted(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, prefixed=False))
        self.assertTrue(self.theme_path(prof).exists())
        self.assertTrue(prof.ledger()["themes"]["nord-frost"]["contentHash"].startswith("sha256:"))

    def test_hash_mismatch_rejected(self):
        prof = self.profile()
        source, _ = prof.theme_source(self.V1)
        data = manifest(themes={"nord-frost": theme_spec(source, "sha256:" + "0" * 64)}, targets=[SERVER, THEMES])
        with self.assertRaises(ValidationError):
            prof.apply(data)
        self.assertFalse(self.theme_path(prof).exists())

    def test_non_object_theme_rejected(self):
        prof = self.profile()
        source, digest = prof.theme_source(b"[1, 2]")
        with self.assertRaises(ValidationError):
            prof.apply(manifest(themes={"t": theme_spec(source, digest)}, targets=[SERVER, THEMES]))

    def test_enforce_overwrites_drifted_theme(self):
        prof = self.profile()
        data = self.themed(prof, self.V1)
        prof.apply(data)
        self.theme_path(prof).write_text('{"user": true}')
        result = prof.apply(data)
        self.assertEqual(action(result, "nord-frost", kind="theme"), APPLIED)
        self.assertEqual(json.loads(self.theme_path(prof).read_bytes()), self.V1)

    def test_enforce_recreates_deleted_theme(self):
        prof = self.profile()
        data = self.themed(prof, self.V1)
        prof.apply(data)
        self.theme_path(prof).unlink()
        prof.apply(data)
        self.assertTrue(self.theme_path(prof).exists())

    def test_default_updates_unchanged_theme(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="default"))
        result = prof.apply(self.themed(prof, self.V2, mode="default"))
        self.assertEqual(action(result, "nord-frost", kind="theme"), APPLIED)
        self.assertEqual(json.loads(self.theme_path(prof).read_bytes()), self.V2)

    def test_default_preserves_user_edited_theme(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="default"))
        self.theme_path(prof).write_text('{"user": true}')
        result = prof.apply(self.themed(prof, self.V2, mode="default"))
        self.assertEqual(action(result, "nord-frost", kind="theme"), PRESERVED_USER_EDIT)
        self.assertEqual(json.loads(self.theme_path(prof).read_bytes()), {"user": True})
        v1_hash = sha(json.dumps(self.V1).encode())
        self.assertEqual(prof.ledger()["themes"]["nord-frost"]["contentHash"], f"sha256:{v1_hash}")

    def test_default_preserves_user_deleted_theme(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="default"))
        self.theme_path(prof).unlink()
        result = prof.apply(self.themed(prof, self.V2, mode="default"))
        self.assertEqual(action(result, "nord-frost", kind="theme"), PRESERVED_USER_EDIT)
        self.assertFalse(self.theme_path(prof).exists())

    def test_default_preserves_pre_existing_user_file(self):
        prof = self.profile()
        prof.write("themes/nord-frost.json", {"mine": 1})
        result = prof.apply(self.themed(prof, self.V1, mode="default"))
        self.assertEqual(action(result, "nord-frost", kind="theme"), PRESERVED_USER_EDIT)
        self.assertEqual(json.loads(self.theme_path(prof).read_bytes()), {"mine": 1})

    def test_seed_once_seeds_once(self):
        prof = self.profile()
        result = prof.apply(self.themed(prof, self.V1, mode="seedOnce"))
        self.assertEqual(action(result, "nord-frost", kind="theme"), APPLIED)
        self.assertTrue(prof.ledger()["themes"]["nord-frost"]["seeded"])
        result = prof.apply(self.themed(prof, self.V2, mode="seedOnce"))
        self.assertEqual(action(result, "nord-frost", kind="theme"), PRESERVED_USER_EDIT)
        self.assertEqual(json.loads(self.theme_path(prof).read_bytes()), self.V1)

    def test_seed_once_not_reseeded_after_delete(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="seedOnce"))
        self.theme_path(prof).unlink()
        prof.apply(self.themed(prof, self.V1, mode="seedOnce"))
        self.assertFalse(self.theme_path(prof).exists())

    def test_seed_once_never_retired_and_not_reseeded_on_readd(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="seedOnce"))
        prof.apply(manifest(targets=[SERVER, THEMES]))
        self.assertTrue(self.theme_path(prof).exists())
        self.assertIn("nord-frost", prof.ledger()["themes"])
        self.theme_path(prof).write_text('{"user": 1}')
        prof.apply(self.themed(prof, self.V2, mode="seedOnce"))
        self.assertEqual(json.loads(self.theme_path(prof).read_bytes()), {"user": 1})

    def test_seed_once_never_retired_even_without_theme_target(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="seedOnce"))
        prof.apply(manifest(targets=[SERVER]))
        self.assertTrue(self.theme_path(prof).exists())

    def test_seed_once_with_remove_file_rejected(self):
        prof = self.profile()
        with self.assertRaises(ValidationError):
            prof.apply(self.themed(prof, self.V1, mode="seedOnce", retire="removeFile"))

    def test_remove_file_default_unchanged_removed(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="default"))
        result = prof.apply(manifest(targets=[SERVER, THEMES]))
        self.assertEqual(action(result, "nord-frost", kind="theme"), RETIRED)
        self.assertFalse(self.theme_path(prof).exists())
        self.assertNotIn("nord-frost", prof.ledger()["themes"])

    def test_remove_file_default_edited_preserved(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="default"))
        self.theme_path(prof).write_text('{"user": 1}')
        result = prof.apply(manifest(targets=[SERVER, THEMES]))
        self.assertEqual(action(result, "nord-frost", kind="theme"), PRESERVED_USER_EDIT)
        self.assertTrue(self.theme_path(prof).exists())

    def test_remove_file_enforce_unconditional(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1))
        self.theme_path(prof).write_text('{"user": 1}')
        result = prof.apply(manifest(targets=[SERVER, THEMES]))
        self.assertEqual(action(result, "nord-frost", kind="theme"), RETIRED)
        self.assertFalse(self.theme_path(prof).exists())

    def test_remove_file_after_theme_target_removed(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1))
        prof.apply(manifest(targets=[SERVER]))
        self.assertFalse(self.theme_path(prof).exists())

    def test_retire_none_keeps_file(self):
        prof = self.profile()
        prof.apply(self.themed(prof, self.V1, mode="default", retire="none"))
        result = prof.apply(manifest(targets=[SERVER, THEMES]))
        self.assertEqual(action(result, "nord-frost", kind="theme"), UNCHANGED)
        self.assertTrue(self.theme_path(prof).exists())

    def test_user_theme_files_untouched(self):
        prof = self.profile()
        prof.write("themes/mine.json", {"mine": 1})
        prof.apply(self.themed(prof, self.V1))
        prof.apply(manifest(targets=[SERVER, THEMES]))
        self.assertEqual(json.loads(prof.path("themes/mine.json").read_bytes()), {"mine": 1})

    def test_reserved_theme_ids_rejected(self):
        prof = self.profile()
        source, digest = prof.theme_source(self.V1)
        for name in sorted(RESERVED_THEMES):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                prof.apply(manifest(themes={name: theme_spec(source, digest)}, targets=[SERVER, THEMES]))
        self.assertEqual(len(RESERVED_THEMES), 14)

    def test_more_than_32_themes_rejected(self):
        prof = self.profile()
        source, digest = prof.theme_source(self.V1)
        themes = {f"theme-{i}": theme_spec(source, digest) for i in range(MAX_THEMES + 1)}
        with self.assertRaises(ValidationError):
            prof.apply(manifest(themes=themes, targets=[SERVER, THEMES]))
        self.assertFalse(prof.path("themes").exists())

    def test_exactly_32_themes_allowed(self):
        prof = self.profile()
        source, digest = prof.theme_source(self.V1)
        themes = {f"theme-{i}": theme_spec(source, digest) for i in range(MAX_THEMES)}
        prof.apply(manifest(themes=themes, targets=[SERVER, THEMES]))
        self.assertEqual(len(list(prof.path("themes").iterdir())), MAX_THEMES)

    def test_total_bytes_over_2mib_rejected(self):
        prof = self.profile()
        big = json.dumps({"pad": "x" * (1024 * 1024 + 10)}).encode()
        source, digest = prof.theme_source(big)
        themes = {"big-a": theme_spec(source, digest), "big-b": theme_spec(source, digest)}
        with self.assertRaises(ValidationError):
            prof.apply(manifest(themes=themes, targets=[SERVER, THEMES]))
        self.assertFalse(prof.path("themes/big-a.json").exists())

    def test_single_theme_over_2mib_rejected(self):
        prof = self.profile()
        big = json.dumps({"pad": "x" * (2 * 1024 * 1024)}).encode()
        source, digest = prof.theme_source(big)
        with self.assertRaises(ValidationError):
            prof.apply(manifest(themes={"big": theme_spec(source, digest)}, targets=[SERVER, THEMES]))

    def test_symlink_source_followed_but_copied_as_regular_file(self):
        prof = self.profile()
        source, digest = prof.theme_source(self.V1)
        link = prof.sources / "link.json"
        link.symlink_to(source)
        prof.apply(manifest(themes={"nord-frost": theme_spec(str(link), digest)}, targets=[SERVER, THEMES]))
        self.assertFalse(self.theme_path(prof).is_symlink())
        self.assertTrue(stat.S_ISREG(os.lstat(self.theme_path(prof)).st_mode))

    def test_theme_idempotent(self):
        prof = self.profile()
        data = self.themed(prof, self.V1, mode="default")
        prof.apply(data)
        self.assertIdempotent(prof, data)


# ---------------------------------------------------------------------------
# 9. Migrations


AGFI = ["automaticGitFetchInterval"]


def legacy_manifest(*ops: dict, delete: bool = False, version: int = 1) -> dict:
    params: dict[str, Any] = {"legacyRelativePath": LEGACY}
    if delete:
        params["deleteAfterImport"] = True
    return manifest(*ops, migrations=[migration("import-legacy", "importLegacySeedLedger", params, version=version)])


class LegacyImportTests(ReconcilerTestCase):
    OPS = (
        op("agfi", AGFI, 60000, default=30000),
        leaves_op("sc", STORAGE, {"logsAfterDays": 14}, defaults=STORAGE_DEFAULTS),
        op("gh", ["sourceControlHosts", "github.com"], {"kind": "github"}, strategy="recordEntry"),
        op("prefix", ["branchNamePrefix"], "agent", mode="seedOnce"),
    )

    def run_with_legacy(self, legacy: Any, disk: dict, **kwargs: Any) -> tuple[Profile, Any]:
        prof = self.profile()
        prof.write(LEGACY, legacy)
        prof.write("settings.json", disk)
        return prof, prof.apply(legacy_manifest(*self.OPS, **kwargs))

    def test_control_without_legacy_file_writes_everything(self):
        prof = self.profile()
        prof.write("settings.json", {})
        result = prof.apply(legacy_manifest(*self.OPS))
        self.assertEqual(action(result, "import-legacy", kind="migration"), UNCHANGED)
        self.assertEqual(
            prof.read(),
            {
                "automaticGitFetchInterval": 60000,
                "storageCleanup": {"logsAfterDays": 14},
                "sourceControlHosts": {"github.com": {"kind": "github"}},
                "branchNamePrefix": "agent",
            },
        )
        self.assertIn({"id": "import-legacy", "version": 1}, prof.ledger()["completedMigrations"])

    def test_list_format_preserves_user_reset(self):
        prof, result = self.run_with_legacy(["automaticGitFetchInterval", "storageCleanup.logsAfterDays"], {})
        self.assertEqual(action(result, "import-legacy", kind="migration"), MIGRATED)
        self.assertEqual(action(result, "agfi"), PRESERVED_USER_EDIT)
        self.assertEqual(action(result, "sc", LOGS), PRESERVED_USER_EDIT)
        self.assertNotIn("automaticGitFetchInterval", prof.read())
        self.assertNotIn("storageCleanup", prof.read())

    def test_list_format_preserves_user_edit(self):
        prof, _ = self.run_with_legacy(["automaticGitFetchInterval"], {"automaticGitFetchInterval": 99})
        self.assertEqual(prof.get("settings.json", *AGFI), 99)

    def test_path_list_format_with_dotted_record_key(self):
        prof, result = self.run_with_legacy([["sourceControlHosts", "github.com"]], {})
        self.assertEqual(action(result, "gh"), PRESERVED_USER_EDIT)
        self.assertNotIn("sourceControlHosts", prof.read())
        self.assertIn([SERVER, ["sourceControlHosts", "github.com"]], prof.ledger()["legacySeeded"])

    def test_dotted_string_resolves_to_declared_dotted_record_key(self):
        prof, result = self.run_with_legacy(["sourceControlHosts.github.com"], {})
        self.assertEqual(action(result, "gh"), PRESERVED_USER_EDIT)
        self.assertNotIn("sourceControlHosts", prof.read())

    def test_dict_format_imports_keys_not_values(self):
        prof, _ = self.run_with_legacy({"automaticGitFetchInterval": 987654321, "branchNamePrefix": "zz-secret-zz"}, {})
        ledger_bytes = prof.raw(LEDGER_FILENAME)
        self.assertNotIn(b"987654321", ledger_bytes)
        self.assertNotIn(b"zz-secret-zz", ledger_bytes)
        self.assertNotIn("automaticGitFetchInterval", prof.read())
        self.assertNotIn("branchNamePrefix", prof.read())

    def test_wrapper_format(self):
        for field in ("keys", "seeded", "seededKeys", "entries"):
            with self.subTest(field=field):
                prof, _ = self.run_with_legacy({"version": 1, field: ["automaticGitFetchInterval"]}, {})
                self.assertNotIn("automaticGitFetchInterval", prof.read())
                self.assertEqual(prof.read()["storageCleanup"], {"logsAfterDays": 14})

    def test_seed_once_after_import_not_written(self):
        prof, result = self.run_with_legacy(["branchNamePrefix"], {})
        self.assertNotIn("branchNamePrefix", prof.read())
        self.assertIsNotNone(prof.seeded(SERVER, ["branchNamePrefix"]))
        prof.apply(legacy_manifest(*self.OPS))
        self.assertNotIn("branchNamePrefix", prof.read())

    def test_seed_once_after_import_preserves_user_edit(self):
        prof, _ = self.run_with_legacy(["branchNamePrefix"], {"branchNamePrefix": "mine"})
        self.assertEqual(prof.get("settings.json", "branchNamePrefix"), "mine")

    def test_default_import_reset_preserved_on_later_runs(self):
        prof, _ = self.run_with_legacy(["automaticGitFetchInterval"], {})
        for value in (60000, 45000):
            prof.apply(legacy_manifest(op("agfi", AGFI, value, default=30000)))
            self.assertNotIn("automaticGitFetchInterval", prof.read())
        self.assertIn([SERVER, AGFI], prof.ledger()["legacySeeded"])

    def test_default_import_matching_value_takes_ownership(self):
        prof, result = self.run_with_legacy(["automaticGitFetchInterval"], {"automaticGitFetchInterval": 60000})
        self.assertEqual(action(result, "agfi"), UNCHANGED)
        self.assertIsNotNone(prof.unit(SERVER, AGFI))
        self.assertNotIn([SERVER, AGFI], prof.ledger()["legacySeeded"])
        result = prof.apply(legacy_manifest(op("agfi", AGFI, 45000, default=30000)))
        self.assertEqual(action(result, "agfi"), APPLIED)
        self.assertEqual(prof.get("settings.json", *AGFI), 45000)

    def test_unknown_legacy_keys_ignored_for_writes(self):
        prof, _ = self.run_with_legacy(["somethingElse", "a.b.c"], {})
        self.assertEqual(prof.get("settings.json", *AGFI), 60000)

    def test_delete_after_import_removes_legacy_file(self):
        prof, _ = self.run_with_legacy(["automaticGitFetchInterval"], {}, delete=True)
        self.assertFalse(prof.exists(LEGACY))

    def test_without_delete_after_import_keeps_legacy_file(self):
        prof, _ = self.run_with_legacy(["automaticGitFetchInterval"], {})
        self.assertTrue(prof.exists(LEGACY))

    def test_delete_after_import_happens_after_ledger_commit(self):
        prof = self.profile()
        prof.write(LEGACY, ["automaticGitFetchInterval"])
        prof.write("settings.json", {})
        seen: list[tuple[str, bool, bool]] = []

        def hook(name: str) -> None:
            ledger = prof.raw(LEDGER_FILENAME)
            committed = ledger is not None and b"import-legacy" in ledger
            seen.append((name, prof.exists(LEGACY), committed))

        prof.apply(legacy_manifest(*self.OPS, delete=True), crash_hook=hook)
        for name, legacy_exists, committed in seen:
            if not committed:
                self.assertTrue(legacy_exists, f"legacy removed before ledger commit at {name}")
        self.assertIn(("after_ledger_before_journal_unlink", True, True), seen)
        self.assertFalse(prof.exists(LEGACY))

    def test_missing_legacy_file_succeeds(self):
        prof = self.profile()
        result = prof.apply(legacy_manifest(*self.OPS, delete=True))
        self.assertEqual(action(result, "import-legacy", kind="migration"), UNCHANGED)
        self.assertEqual(prof.get("settings.json", *AGFI), 60000)

    def test_import_runs_once_by_id_and_version(self):
        prof, _ = self.run_with_legacy(["automaticGitFetchInterval"], {})
        result = prof.apply(legacy_manifest(*self.OPS))
        self.assertEqual([e for e in result.events if e.kind == "migration"], [])

    def test_invalid_legacy_payload_rejected(self):
        for legacy in ["string", 5, [1], [[""]]]:
            with self.subTest(legacy=legacy):
                prof = self.profile()
                prof.write(LEGACY, legacy)
                with self.assertRaises(ValidationError):
                    prof.apply(legacy_manifest(*self.OPS))
                self.assertIsNone(prof.ledger())

    def test_ambiguous_dotted_key_conflicts(self):
        # ["a.b", "c"] and ["a", "b.c"] both join to "a.b.c".
        prof = self.profile()
        prof.write(LEGACY, ["a.b.c"])
        data = legacy_manifest(op("left", ["a.b", "c"], 1), op("right", ["a", "b.c"], 2))
        with self.assertRaises(ConflictError):
            prof.apply(data)
        self.assertIsNone(prof.ledger())

    def test_exact_single_segment_key_wins_over_dotted_split(self):
        prof = self.profile()
        prof.write(LEGACY, ["a.b"])
        prof.apply(legacy_manifest(op("dotted", ["a.b"], 1), op("nested", ["a", "b"], 2)))
        self.assertEqual(prof.read(), {"a": {"b": 2}})
        self.assertEqual(prof.ledger()["legacySeeded"], [[SERVER, ["a.b"]]])


class RemoveMigrationTests(ReconcilerTestCase):
    def rm(self, path: list[str], kind: str = "removeKey", version: int = 1, **params: Any) -> dict:
        return manifest(
            migrations=[migration("cleanup", kind, {"path": path, **params}, version=version)],
            targets=[SERVER],
        )

    def test_remove_key(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": 1, "keep": 2})
        result = prof.apply(self.rm(["legacy"]))
        self.assertEqual(action(result, "cleanup", kind="migration"), MIGRATED)
        self.assertEqual(prof.read(), {"keep": 2})

    def test_remove_key_absent_is_unchanged_but_completed(self):
        prof = self.profile()
        prof.write("settings.json", {"keep": 2})
        result = prof.apply(self.rm(["legacy"]))
        self.assertEqual(action(result, "cleanup", kind="migration"), UNCHANGED)
        self.assertIn({"id": "cleanup", "version": 1}, prof.ledger()["completedMigrations"])

    def test_remove_key_only_if_value_equals_match(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": {"a": [1, True]}})
        prof.apply(self.rm(["legacy"], onlyIfValueEquals={"a": [1, True]}))
        self.assertEqual(prof.read(), {})

    def test_remove_key_only_if_value_equals_mismatch(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": {"a": [1, 1]}})
        result = prof.apply(self.rm(["legacy"], onlyIfValueEquals={"a": [1, True]}))
        self.assertEqual(action(result, "cleanup", kind="migration"), UNCHANGED)
        self.assertEqual(prof.read(), {"legacy": {"a": [1, 1]}})

    def test_remove_key_only_if_value_equals_null_vs_absent(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": None})
        prof.apply(self.rm(["legacy"], onlyIfValueEquals=None))
        self.assertEqual(prof.read(), {})

    def test_remove_nested_key(self):
        prof = self.profile()
        prof.write("settings.json", {"a": {"b": 1, "c": 2}})
        prof.apply(self.rm(["a", "b"]))
        self.assertEqual(prof.read(), {"a": {"c": 2}})

    def test_remove_record_entry(self):
        prof = self.profile()
        prof.write("settings.json", {"sourceControlHosts": {"github.com": {"k": 1}, "gitlab.com": {"k": 2}}})
        prof.apply(self.rm(["sourceControlHosts", "github.com"], kind="removeRecordEntry"))
        self.assertEqual(prof.read(), {"sourceControlHosts": {"gitlab.com": {"k": 2}}})

    def test_remove_record_entry_only_if_value_equals(self):
        prof = self.profile()
        prof.write("settings.json", {"mcpServers": {"old": {"command": "x"}}})
        prof.apply(self.rm(["mcpServers", "old"], kind="removeRecordEntry", onlyIfValueEquals={"command": "y"}))
        self.assertEqual(prof.read(), {"mcpServers": {"old": {"command": "x"}}})
        prof.apply(self.rm(["mcpServers", "old"], kind="removeRecordEntry", version=2, onlyIfValueEquals={"command": "x"}))
        self.assertEqual(prof.read(), {"mcpServers": {}})

    def test_remove_record_entry_requires_two_segments(self):
        with self.assertRaises(ValidationError):
            self.profile().apply(self.rm(["mcpServers"], kind="removeRecordEntry"))

    def test_runs_once_by_id_and_version(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": 1})
        prof.apply(self.rm(["legacy"]))
        prof.set("settings.json", ["legacy"], 1)
        result = prof.apply(self.rm(["legacy"]))
        self.assertEqual(prof.read(), {"legacy": 1})
        self.assertFalse(result.has_changes)

    def test_version_bump_runs_again(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": 1})
        prof.apply(self.rm(["legacy"]))
        prof.set("settings.json", ["legacy"], 1)
        result = prof.apply(self.rm(["legacy"], version=2))
        self.assertEqual(action(result, "cleanup", kind="migration"), MIGRATED)
        self.assertEqual(prof.read(), {})
        self.assertEqual(
            prof.ledger()["completedMigrations"],
            [{"id": "cleanup", "version": 1}, {"id": "cleanup", "version": 2}],
        )

    def test_mismatch_still_completes_and_never_reruns(self):
        prof = self.profile()
        prof.write("settings.json", {"legacy": 2})
        prof.apply(self.rm(["legacy"], onlyIfValueEquals=1))
        prof.set("settings.json", ["legacy"], 1)
        prof.apply(self.rm(["legacy"], onlyIfValueEquals=1))
        self.assertEqual(prof.read(), {"legacy": 1})

    def test_migration_runs_before_operations(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": "stale"})
        data = manifest(
            op("s", KEY, "fresh"),
            migrations=[migration("drop", "removeKey", {"path": KEY})],
        )
        result = prof.apply(data)
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), "fresh")

    def test_remove_key_through_scalar_ancestor_conflicts(self):
        prof = self.profile()
        prof.write("settings.json", {"a": 5})
        with self.assertRaises(ConflictError):
            prof.apply(self.rm(["a", "b"]))


# ---------------------------------------------------------------------------
# 10. Legacy wrapped client-settings.json


class ClientSettingsTests(ReconcilerTestCase):
    CS = "client-settings.json"

    def client(self, *ops: dict) -> dict:
        return manifest(*ops, targets=[CLIENT])

    def sidebar(self) -> dict:
        return op("sidebar", ["sidebarWidth"], 320, target=CLIENT)

    def test_wrapped_unwraps_to_flat_preserving_user_pref(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"timestampFormat": "12-hour", "userPref": True}})
        prof.apply(self.client(self.sidebar()))
        self.assertEqual(prof.read(self.CS), {"timestampFormat": "12-hour", "userPref": True, "sidebarWidth": 320})

    def test_wrapped_unwraps_without_any_change_to_declared_keys(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"sidebarWidth": 320}})
        result = prof.apply(self.client(self.sidebar()))
        self.assertTrue(result.has_changes)
        self.assertEqual(action(result, "sidebar"), UNCHANGED)
        self.assertEqual(prof.read(self.CS), {"sidebarWidth": 320})

    def test_wrapped_value_counts_as_disk_value_for_three_way(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"timestampFormat": "12-hour"}})
        result = prof.apply(self.client(op("ts", ["timestampFormat"], "24-hour", target=CLIENT)))
        self.assertEqual(action(result, "ts"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.read(self.CS), {"timestampFormat": "12-hour"})

    def test_unrelated_top_level_fields_preserved(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"userPref": True}, "version": 3, "meta": {"x": 1}})
        prof.apply(self.client(self.sidebar()))
        self.assertEqual(
            prof.read(self.CS), {"userPref": True, "version": 3, "meta": {"x": 1}, "sidebarWidth": 320}
        )

    def test_identical_collision_succeeds(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"theme": {"a": 1}}, "theme": {"a": 1}})
        prof.apply(self.client(self.sidebar()))
        self.assertEqual(prof.read(self.CS), {"theme": {"a": 1}, "sidebarWidth": 320})

    def test_conflicting_collision_raises(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"theme": "dark"}, "theme": "light"})
        before = prof.raw(self.CS)
        with self.assertRaises(ConflictError):
            prof.apply(self.client(self.sidebar()))
        self.assertEqual(prof.raw(self.CS), before)

    def test_bool_int_collision_conflicts(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"flag": True}, "flag": 1})
        with self.assertRaises(ConflictError):
            prof.apply(self.client(self.sidebar()))

    def test_non_dict_settings_raises(self):
        for wrapped in ["x", 1, None, [], True]:
            with self.subTest(wrapped=wrapped):
                prof = self.profile()
                prof.write(self.CS, {"settings": wrapped})
                with self.assertRaises(ConflictError):
                    prof.apply(self.client(self.sidebar()))

    def test_settings_path_operation_disables_unwrap(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"userPref": True}})
        prof.apply(self.client(op("nested", ["settings", "x"], 1, target=CLIENT)))
        self.assertEqual(prof.read(self.CS), {"settings": {"userPref": True, "x": 1}})

    def test_wrapper_only_unwrapped_for_client_target(self):
        prof = self.profile()
        prof.write("settings.json", {"settings": {"userPref": True}})
        prof.apply(manifest(op("s", KEY, 1)))
        self.assertEqual(prof.read(), {"settings": {"userPref": True}, "setting": 1})

    def test_unwrap_is_idempotent(self):
        prof = self.profile()
        prof.write(self.CS, {"settings": {"userPref": True}})
        data = self.client(self.sidebar())
        prof.apply(data)
        self.assertIdempotent(prof, data)


# ---------------------------------------------------------------------------
# 11. Target lifecycle and ownership transitions


class TargetLifecycleTests(ReconcilerTestCase):
    def test_removed_target_retires_units_through_historical_descriptor(self):
        prof = self.profile()
        prof.write("client-settings.json", {"user": 1})
        prof.apply(manifest(op("c", ["sidebarWidth"], 320, target=CLIENT), op("s", KEY, 1)))
        self.assertIn(CLIENT, prof.ledger()["targets"])
        result = prof.apply(manifest(op("s", KEY, 1)))
        self.assertEqual(action(result, "c"), RETIRED)
        self.assertEqual(prof.read("client-settings.json"), {"user": 1})
        self.assertNotIn(CLIENT, prof.ledger()["targets"])

    def test_removed_target_preserves_user_edit(self):
        prof = self.profile()
        prof.apply(manifest(op("c", ["sidebarWidth"], 320, target=CLIENT), op("s", KEY, 1)))
        prof.set("client-settings.json", ["sidebarWidth"], 400)
        result = prof.apply(manifest(op("s", KEY, 1)))
        self.assertEqual(action(result, "c"), PRESERVED_USER_EDIT)
        self.assertEqual(prof.read("client-settings.json"), {"sidebarWidth": 400})

    def test_removed_target_keeps_descriptor_for_seeded_units(self):
        prof = self.profile()
        prof.apply(manifest(op("c", ["x"], 1, target=CLIENT, mode="seedOnce"), op("s", KEY, 1)))
        prof.apply(manifest(op("s", KEY, 1)))
        ledger = prof.ledger()
        self.assertIn(CLIENT, ledger["targets"])
        self.assertIsNotNone(prof.seeded(CLIENT, ["x"]))
        self.assertEqual(prof.read("client-settings.json"), {"x": 1})

    def test_moved_target_retires_old_location_first(self):
        prof = self.profile()
        prof.write("settings.json", {"user": 1})
        prof.apply(manifest(op("s", KEY, "v")))
        moved = {SERVER: {**TARGETS[SERVER], "relativePath": "settings-v2.json"}}
        result = prof.apply(manifest(op("s", KEY, "v"), targets=moved))
        events = [(e.relative_path, e.action) for e in result.events if e.id == "s"]
        self.assertEqual(events, [("settings.json", RETIRED), ("settings-v2.json", APPLIED)])
        self.assertEqual(prof.read("settings.json"), {"user": 1})
        self.assertEqual(prof.read("settings-v2.json"), {"setting": "v"})
        self.assertEqual(prof.ledger()["targets"][SERVER]["relativePath"], "settings-v2.json")

    def test_moved_target_preserves_user_edit_at_old_location(self):
        prof = self.profile()
        prof.apply(manifest(op("s", KEY, "v")))
        prof.set("settings.json", KEY, "user")
        moved = {SERVER: {**TARGETS[SERVER], "relativePath": "settings-v2.json"}}
        prof.apply(manifest(op("s", KEY, "v"), targets=moved))
        self.assertEqual(prof.read("settings.json"), {"setting": "user"})
        self.assertEqual(prof.read("settings-v2.json"), {"setting": "v"})

    def test_moved_target_into_subdirectory(self):
        prof = self.profile()
        prof.apply(manifest(op("s", KEY, "v")))
        moved = {SERVER: {**TARGETS[SERVER], "relativePath": "profile/settings.json"}}
        prof.apply(manifest(op("s", KEY, "v"), targets=moved))
        self.assertEqual(prof.read("profile/settings.json"), {"setting": "v"})
        self.assertEqual(prof.read("settings.json"), {})

    def test_moved_target_is_idempotent(self):
        prof = self.profile()
        prof.apply(manifest(op("s", KEY, "v")))
        moved = manifest(op("s", KEY, "v"), targets={SERVER: {**TARGETS[SERVER], "relativePath": "s2.json"}})
        prof.apply(moved)
        self.assertIdempotent(prof, moved)

    def test_leaves_to_atomic_handoff_does_not_clobber(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        atomic = manifest(op("sc", STORAGE, {"logsAfterDays": 14, "worktreeOnMerge": True}))
        result = prof.apply(atomic)
        self.assertEqual([e.action for e in result.events if e.action == RETIRED], [])
        self.assertEqual(prof.get("settings.json", *STORAGE), {"logsAfterDays": 14, "worktreeOnMerge": True})
        self.assertIsNone(prof.unit(SERVER, LOGS))
        self.assertIsNotNone(prof.unit(SERVER, STORAGE))

    def test_leaves_to_atomic_handoff_then_change_applies(self):
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        prof.apply(manifest(op("sc", STORAGE, {"logsAfterDays": 14, "worktreeOnMerge": True})))
        prof.apply(manifest(op("sc", STORAGE, {"logsAfterDays": 7})))
        self.assertEqual(prof.get("settings.json", *STORAGE), {"logsAfterDays": 7})

    def test_atomic_to_leaves_handoff_does_not_clobber(self):
        prof = self.profile()
        prof.apply(manifest(op("sc", STORAGE, {"logsAfterDays": 14, "worktreeOnMerge": True})))
        result = prof.apply(storage({"logsAfterDays": 14}))
        self.assertEqual([e.action for e in result.events if e.action == RETIRED], [])
        self.assertEqual(prof.get("settings.json", *STORAGE), {"logsAfterDays": 14, "worktreeOnMerge": True})
        self.assertIsNone(prof.unit(SERVER, STORAGE))
        self.assertIsNotNone(prof.unit(SERVER, LOGS))

    def test_atomic_child_under_new_leaves_root_is_retired(self):
        # Replacing an atomic child with a leaves operation that omits that sibling
        # retires the removed sibling instead of leaving it orphaned on disk.
        prof = self.profile()
        prof.apply(manifest(op("logs", LOGS, 14)))
        result = prof.apply(storage({"worktreeOnMerge": True}))
        self.assertEqual(action(result, "logs", LOGS), RETIRED)
        self.assertEqual(prof.get("settings.json", *STORAGE), {"worktreeOnMerge": True})
        self.assertIsNone(prof.unit(SERVER, LOGS))

    def test_record_entry_under_new_leaves_root_is_retired_when_omitted(self):
        prof = self.profile()
        prof.apply(
            manifest(
                op(
                    "claude",
                    ["providerInstances", "claude"],
                    {"driver": "claudeAgent", "enabled": True},
                    mode="enforce",
                    strategy="recordEntry",
                    retire="removeEntryIfOwned",
                )
            )
        )
        result = prof.apply(
            manifest(
                leaves_op(
                    "providers",
                    ["providerInstances"],
                    {"codex": {"driver": "codex", "enabled": True}},
                    mode="enforce",
                )
            )
        )
        self.assertEqual(action(result, "claude", ["providerInstances", "claude"]), RETIRED)
        self.assertEqual(
            prof.get("settings.json", "providerInstances"),
            {"codex": {"driver": "codex", "enabled": True}},
        )

    def test_atomic_null_to_leaves_retires_null_and_applies(self):
        prof = self.profile()
        prof.apply(manifest(op("wc", ["worktreeCleanup"], None, mode="enforce")))
        self.assertIsNone(prof.get("settings.json", "worktreeCleanup"))
        result = prof.apply(
            manifest(leaves_op("wc", ["worktreeCleanup"], {"enabled": True}, mode="default"))
        )
        self.assertEqual(action(result, "wc", ["worktreeCleanup"]), RETIRED)
        self.assertEqual(prof.get("settings.json", "worktreeCleanup"), {"enabled": True})

    def test_atomic_user_edited_scalar_to_leaves_conflicts(self):
        prof = self.profile()
        prof.apply(manifest(op("wc", ["worktreeCleanup"], None, mode="default")))
        prof.set("settings.json", ["worktreeCleanup"], "user-scalar")
        with self.assertRaises(ConflictError):
            prof.apply(
                manifest(leaves_op("wc", ["worktreeCleanup"], {"enabled": True}, mode="default"))
            )
        self.assertEqual(prof.get("settings.json", "worktreeCleanup"), "user-scalar")

    def test_leaf_removed_between_leaves_declarations_is_retired(self):
        # Contrast: between two leaves declarations, only expanded paths stay owned.
        prof = self.profile()
        prof.apply(storage({"logsAfterDays": 14, "worktreeOnMerge": True}))
        result = prof.apply(storage({"worktreeOnMerge": True}))
        self.assertEqual(action(result, "sc", LOGS), RETIRED)

    def test_atomic_parent_to_atomic_child_does_not_retire_child(self):
        prof = self.profile()
        prof.apply(manifest(op("p", ["parent"], {"child": 1})))
        prof.apply(manifest(op("c", ["parent", "child"], 1)))
        self.assertEqual(prof.read(), {"parent": {"child": 1}})

    def test_operation_renamed_on_same_path_keeps_state(self):
        prof = self.profile()
        prof.apply(manifest(op("old-id", KEY, 60000, default=30000)))
        prof.delete("settings.json", KEY)
        result = prof.apply(manifest(op("new-id", KEY, 60000, default=30000)))
        self.assertEqual(action(result, "new-id"), PRESERVED_USER_EDIT)
        self.assertIs(prof.get("settings.json", *KEY), ABSENT)

    def test_mode_change_default_to_enforce_converges(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.set("settings.json", KEY, 7)
        prof.apply(scalar_manifest(60000, 30000, mode="enforce"))
        self.assertEqual(prof.get("settings.json", *KEY), 60000)

    def test_ledger_units_keyed_by_json_tuple(self):
        prof = self.profile()
        prof.apply(manifest(op("a", ["a/b"], 1), op("b", ["a.b"], 2), op("c", ["a", "b"], 3)))
        units = prof.ledger()["units"]
        self.assertIn('["serverSettings",["a/b"]]', units)
        self.assertIn('["serverSettings",["a.b"]]', units)
        self.assertIn('["serverSettings",["a","b"]]', units)

    def test_diff_does_not_write(self):
        prof = self.profile()
        prof.write("settings.json", {"user": 1})
        result = prof.diff(scalar_manifest(60000, 30000))
        self.assertTrue(result.has_changes)
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.read(), {"user": 1})
        self.assertIsNone(prof.ledger())

    def test_diff_reports_no_changes_after_apply(self):
        prof = self.profile()
        data = scalar_manifest(60000, 30000)
        prof.apply(data)
        self.assertFalse(prof.diff(data).has_changes)

    def test_diff_on_missing_state_dir(self):
        prof = self.profile()
        result = prof.diff(scalar_manifest(60000, 30000))
        self.assertTrue(result.has_changes)
        self.assertFalse(prof.state.exists())

    def test_summary_counts_actions(self):
        prof = self.profile()
        prof.write("settings.json", {"b": "user"})
        result = prof.apply(manifest(op("a", ["a"], 1), op("b", ["b"], 2), op("c", ["c"], 3, default=3)))
        self.assertEqual(result.summary[APPLIED], 1)
        self.assertEqual(result.summary[PRESERVED_USER_EDIT], 1)
        self.assertEqual(result.summary[UNCHANGED], 1)

    def test_ledger_never_records_user_values(self):
        prof = self.profile()
        prof.write("settings.json", {"setting": "zz-user-secret-zz"})
        prof.apply(scalar_manifest("declared", ""))
        self.assertNotIn(b"zz-user-secret-zz", prof.raw(LEDGER_FILENAME))

    def test_settings_file_permissions(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        self.assertEqual(stat.S_IMODE(prof.path("settings.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(prof.path(LEDGER_FILENAME).stat().st_mode), 0o600)

    def test_example_compiled_manifests_validate(self):
        for name in ("minimal-compiled.json", "full-compiled.json"):
            with self.subTest(name=name):
                data = json.loads((REPO_ROOT / "manifest" / "examples" / name).read_text())
                validate_compiled_manifest(data)

    def test_minimal_example_manifest_applies(self):
        prof = self.profile()
        data = json.loads((REPO_ROOT / "manifest" / "examples" / "minimal-compiled.json").read_text())
        prof.apply(data)
        self.assertEqual(prof.read(), {"branchNamePrefix": "t3"})
        self.assertIdempotent(prof, data)

    def test_full_example_manifest_applies_idempotently(self):
        prof = self.profile()
        data = json.loads((REPO_ROOT / "manifest" / "examples" / "full-compiled.json").read_text())
        prof.apply(data)
        self.assertIsNotNone(prof.ledger())
        self.assertIdempotent(prof, data)


class AdoptTests(ReconcilerTestCase):
    def adopt(self, prof: Profile, data: dict, **kwargs: Any):
        prof._write_manifest(data)
        return adopt_manifest(prof.state, prof.manifest_path, **kwargs)

    def test_adopt_operation_overwrites_user_edit(self):
        prof = self.profile()
        prof.apply(scalar_manifest(60000, 30000))
        prof.set("settings.json", KEY, 7)
        result = self.adopt(prof, scalar_manifest(60000, 30000), operation_ids=["s"])
        self.assertEqual(action(result, "s"), APPLIED)
        self.assertEqual(prof.get("settings.json", *KEY), 60000)
        self.assertEqual(action(prof.apply(scalar_manifest(60000, 30000)), "s"), UNCHANGED)

    def test_adopt_all_only_touches_default_operations(self):
        prof = self.profile()
        prof.write("settings.json", {"a": "user", "b": "user"})
        data = manifest(op("a", ["a"], 1), op("b", ["b"], 2, mode="seedOnce"))
        self.adopt(prof, data, adopt_all=True)
        self.assertEqual(prof.read(), {"a": 1, "b": "user"})

    def test_adopt_seed_once_rejected(self):
        prof = self.profile()
        with self.assertRaises(ValidationError):
            self.adopt(prof, manifest(op("b", ["b"], 2, mode="seedOnce")), operation_ids=["b"])

    def test_adopt_unknown_operation_rejected(self):
        with self.assertRaises(ValidationError):
            self.adopt(self.profile(), scalar_manifest(1, 0), operation_ids=["missing"])

    def test_adopt_requires_exactly_one_selector(self):
        prof = self.profile()
        for kwargs in ({}, {"operation_ids": ["s"], "adopt_all": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(UsageError):
                self.adopt(prof, scalar_manifest(1, 0), **kwargs)

    def test_adopt_theme_overwrites_user_edit(self):
        prof = self.profile()
        source, digest = prof.theme_source({"v": 1})
        data = manifest(themes={"mine": theme_spec(source, digest, "default")}, targets=[SERVER, THEMES])
        prof.apply(data)
        prof.path("themes/mine.json").write_text('{"user": 1}')
        self.adopt(prof, data, operation_ids=["theme:mine"])
        self.assertEqual(json.loads(prof.path("themes/mine.json").read_bytes()), {"v": 1})


# ---------------------------------------------------------------------------
# 12. Deterministic seeded multi-step state machine


USER_PREFIX = "user-"


class StateMachine:
    """A random walk over manifest updates, user edits, resets, and retirements.

    Each key keeps one mode for the whole walk. User values are unique strings
    that never match a declaration, so any change to them is a clobber.
    """

    ATOMIC_KEYS = ["k0", "k1", "k2", "k3"]
    LEAVES = ["x", "y"]
    MEMBERS = ["m0", "m1", "m2", "m3"]

    def __init__(self, testcase: ReconcilerTestCase, seed: int):
        self.t = testcase
        self.rng = random.Random(seed)
        self.prof = testcase.profile()
        self.counter = 0
        self.modes = {k: self.rng.choice(["default", "default", "seedOnce", "enforce"]) for k in self.ATOMIC_KEYS}
        self.leaves_mode = self.rng.choice(["default", "default", "enforce", "seedOnce"])
        self.members_mode = self.rng.choice(["default", "enforce"])
        self.defaults = {k: f"d-{k}" for k in self.ATOMIC_KEYS}
        self.current: dict | None = None
        self.declared: dict[tuple[str, ...], Any] = {}
        self.resets: set[tuple[str, ...]] = set()
        self.log: list[str] = []

    # Paths tracked as independent scalar units with their mode.
    def scalar_paths(self) -> dict[tuple[str, ...], str]:
        paths = {(k,): m for k, m in self.modes.items()}
        paths.update({("group", leaf): self.leaves_mode for leaf in self.LEAVES})
        return paths

    def new_manifest(self) -> dict:
        ops = []
        declared: dict[tuple[str, ...], Any] = {}
        for key in self.ATOMIC_KEYS:
            if self.rng.random() < 0.75:
                value = self.rng.choice([self.defaults[key], f"{key}-a", f"{key}-b", f"{key}-c"])
                ops.append(op(key, [key], value, mode=self.modes[key], default=self.defaults[key]))
                declared[(key,)] = value
        group = {leaf: self.rng.choice([f"{leaf}-1", f"{leaf}-2"]) for leaf in self.LEAVES if self.rng.random() < 0.7}
        if group:
            ops.append(leaves_op("group", ["group"], group, mode=self.leaves_mode))
            declared.update({("group", leaf): v for leaf, v in group.items()})
        if self.rng.random() < 0.8:
            members = sorted(self.rng.sample(self.MEMBERS, self.rng.randint(0, len(self.MEMBERS))))
            ops.append(op("members", ["members"], members, mode=self.members_mode, strategy="setMembers"))
        self.declared = declared
        self.resets = {p for p in self.resets if p in declared}
        return manifest(*ops, targets=[SERVER])

    def disk(self) -> dict:
        return self.prof.read() or {}

    def value(self, doc: dict, path: tuple[str, ...]) -> Any:
        node: Any = doc
        for segment in path:
            if not isinstance(node, dict) or segment not in node:
                return ABSENT
            node = node[segment]
        return node

    def user_edit(self) -> None:
        path = self.rng.choice(list(self.scalar_paths()))
        self.counter += 1
        doc = self.disk()
        node = doc
        for segment in path[:-1]:
            node = node.setdefault(segment, {})
        node[path[-1]] = f"{USER_PREFIX}{self.counter}"
        self.prof.write("settings.json", doc)
        self.resets.discard(path)
        self.log.append(f"edit {path}")

    def user_reset(self) -> None:
        doc = self.disk()
        present = [p for p in self.scalar_paths() if self.value(doc, p) is not ABSENT]
        if not present:
            return
        path = self.rng.choice(present)
        node = doc
        for segment in path[:-1]:
            node = node[segment]
        del node[path[-1]]
        self.prof.write("settings.json", doc)
        record = self.prof.unit(SERVER, list(path))
        if (
            path in self.declared
            and self.scalar_paths()[path] == "default"
            and record is not None
            and not forms_include_absent(record["expectedPersistedForms"])
        ):
            self.resets.add(path)
        self.log.append(f"reset {path}")

    def member_add(self) -> None:
        doc = self.disk()
        members = doc.get("members")
        if not isinstance(members, list):
            members = []
        self.counter += 1
        members.append(f"{USER_PREFIX}m{self.counter}")
        doc["members"] = members
        self.prof.write("settings.json", doc)
        self.log.append("member-add")

    def member_delete(self) -> None:
        doc = self.disk()
        members = doc.get("members")
        if not isinstance(members, list) or not members:
            return
        members.pop(self.rng.randrange(len(members)))
        self.prof.write("settings.json", doc)
        self.log.append("member-del")

    def apply_and_check(self) -> None:
        t, prof = self.t, self.prof
        before = self.disk()
        ledger_before = prof.ledger() or {"seededUnits": {}}
        prof.apply(self.current)
        after = self.disk()
        ledger = prof.ledger()
        where = " / ".join(self.log)
        validate_ledger(ledger)
        for path, mode in self.scalar_paths().items():
            old, new = self.value(before, path), self.value(after, path)
            if mode in ("default", "seedOnce") and isinstance(old, str) and old.startswith(USER_PREFIX):
                t.assertEqual(new, old, f"user edit clobbered at {path}: {where}")
            seeded = unit_key(SERVER, list(path)) in ledger_before.get("seededUnits", {})
            if mode == "seedOnce" and seeded:
                t.assertJSON(new, old, f"seedOnce rewrote {path}: {where}")
            if mode == "enforce" and path in self.declared:
                t.assertEqual(new, self.declared[path], f"enforce did not converge {path}: {where}")
            if path in self.resets:
                t.assertIs(new, ABSENT, f"user reset resurrected at {path}: {where}")
        old_members = before.get("members") if isinstance(before.get("members"), list) else []
        new_members = after.get("members") if isinstance(after.get("members"), list) else []
        for member in old_members:
            if isinstance(member, str) and member.startswith(USER_PREFIX):
                t.assertIn(member, new_members, f"user member removed: {where}")
        t.assertEqual(len(new_members), len({canonical_json(m) for m in new_members}), f"duplicate members: {where}")
        for record in ledger["units"].values():
            if "ownedMembers" in record:
                declared = {canonical_json(m) for m in record["declaredMembers"]}
                t.assertLessEqual({canonical_json(m) for m in record["ownedMembers"]}, declared)
        t.assertIdempotent(prof, self.current)

    def run(self, steps: int) -> None:
        self.current = self.new_manifest()
        self.log.append("manifest")
        self.apply_and_check()
        actions = [self.new_manifest_step, self.user_edit, self.user_reset, self.member_add, self.member_delete]
        weights = [3, 3, 3, 1, 1]
        for _ in range(steps):
            self.rng.choices(actions, weights)[0]()
            self.apply_and_check()

    def new_manifest_step(self) -> None:
        self.current = self.new_manifest()
        self.log.append("manifest")


class StateMachinePropertyTests(ReconcilerTestCase):
    """Generated below: one deterministic random walk per seed."""


def _make_state_machine_test(seed: int):
    def test(self: StateMachinePropertyTests) -> None:
        StateMachine(self, seed).run(steps=12)

    test.__doc__ = f"Seeded random walk #{seed}: idempotence, no clobbers, valid ledger."
    return test


for _seed in range(60):
    setattr(StateMachinePropertyTests, f"test_random_walk_seed_{_seed:02d}", _make_state_machine_test(_seed))
del _seed


if __name__ == "__main__":
    unittest.main()
