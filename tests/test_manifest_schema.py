"""Zero-dependency unittest suite for the iced-t3 v1 manifest JSON Schema and examples."""

from __future__ import annotations

import copy
import json
import pathlib
import re
import unittest
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "manifest" / "schema.json"
MINIMAL_RAW_PATH = REPO_ROOT / "manifest" / "examples" / "minimal-raw.json"
FULL_RAW_PATH = REPO_ROOT / "manifest" / "examples" / "full-raw.json"

RESERVED_THEME_IDS = frozenset(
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

METADATA_KEYWORDS = frozenset(
    {"$schema", "$id", "$defs", "$comment", "title", "description", "default", "examples"}
)
SUPPORTED_KEYWORDS = frozenset(
    {
        "$ref",
        "type",
        "const",
        "enum",
        "minLength",
        "maxLength",
        "pattern",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "items",
        "uniqueItems",
        "required",
        "minProperties",
        "maxProperties",
        "properties",
        "patternProperties",
        "additionalProperties",
        "propertyNames",
        "allOf",
        "anyOf",
        "oneOf",
        "not",
        "if",
        "then",
        "else",
    }
)


def _json_equal(a: Any, b: Any) -> bool:
    """JSON Schema equality where booleans never equal integers (True != 1)."""
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def _matches_type(instance: Any, expected: str) -> bool:
    if expected == "null":
        return instance is None
    if expected == "boolean":
        return isinstance(instance, bool)
    if expected == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if expected == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    if expected == "string":
        return isinstance(instance, str)
    if expected == "array":
        return isinstance(instance, list)
    if expected == "object":
        return isinstance(instance, dict)
    raise ValueError(f"Unsupported JSON Schema type: {expected!r}")


class Draft202012Validator:
    """Minimal Draft 2020-12 validator covering every keyword in manifest/schema.json."""

    def __init__(self, root_schema: dict[str, Any]) -> None:
        self.root_schema = root_schema
        self._regex_cache: dict[str, re.Pattern[str]] = {}

    def _compile_regex(self, pattern: str) -> re.Pattern[str]:
        compiled = self._regex_cache.get(pattern)
        if compiled is None:
            compiled = re.compile(pattern)
            self._regex_cache[pattern] = compiled
        return compiled

    def resolve_ref(self, ref: str) -> Any:
        if not ref.startswith("#/"):
            raise ValueError(f"Only local JSON pointer $ref is supported, got {ref!r}")
        node: Any = self.root_schema
        for raw_token in ref[2:].split("/"):
            token = raw_token.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, dict) or token not in node:
                raise KeyError(f"Unresolved $ref {ref!r} at token {token!r}")
            node = node[token]
        return node

    def validate(self, instance: Any, schema: Any | None = None, path: str = "$") -> list[str]:
        if schema is None:
            schema = self.root_schema
        if isinstance(schema, bool):
            return [] if schema else [f"{path}: rejected by false schema"]

        errors: list[str] = []

        if "$ref" in schema:
            target = self.resolve_ref(schema["$ref"])
            errors.extend(self.validate(instance, target, path))

        if "type" in schema:
            expected_types = schema["type"]
            if isinstance(expected_types, str):
                expected_types = [expected_types]
            if not any(_matches_type(instance, t) for t in expected_types):
                errors.append(f"{path}: expected type {expected_types}, got {type(instance).__name__}")

        if "const" in schema and not _json_equal(instance, schema["const"]):
            errors.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")

        if "enum" in schema and not any(_json_equal(instance, item) for item in schema["enum"]):
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

        if isinstance(instance, str):
            if "minLength" in schema and len(instance) < schema["minLength"]:
                errors.append(f"{path}: string length {len(instance)} < minLength {schema['minLength']}")
            if "maxLength" in schema and len(instance) > schema["maxLength"]:
                errors.append(f"{path}: string length {len(instance)} > maxLength {schema['maxLength']}")
            if "pattern" in schema and self._compile_regex(schema["pattern"]).search(instance) is None:
                errors.append(f"{path}: string {instance!r} does not match pattern {schema['pattern']!r}")

        if isinstance(instance, (int, float)) and not isinstance(instance, bool):
            if "minimum" in schema and instance < schema["minimum"]:
                errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
            if "maximum" in schema and instance > schema["maximum"]:
                errors.append(f"{path}: {instance} > maximum {schema['maximum']}")

        if isinstance(instance, list):
            if "minItems" in schema and len(instance) < schema["minItems"]:
                errors.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
            if "maxItems" in schema and len(instance) > schema["maxItems"]:
                errors.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
            if schema.get("uniqueItems"):
                for i in range(len(instance)):
                    for j in range(i + 1, len(instance)):
                        if _json_equal(instance[i], instance[j]):
                            errors.append(f"{path}: duplicate array items at indices {i} and {j}")
                            break
            if "items" in schema:
                item_schema = schema["items"]
                for idx, item in enumerate(instance):
                    errors.extend(self.validate(item, item_schema, f"{path}[{idx}]"))

        if isinstance(instance, dict):
            if "minProperties" in schema and len(instance) < schema["minProperties"]:
                errors.append(f"{path}: object has {len(instance)} properties < minProperties {schema['minProperties']}")
            if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
                errors.append(f"{path}: object has {len(instance)} properties > maxProperties {schema['maxProperties']}")
            for req in schema.get("required", ()):
                if req not in instance:
                    errors.append(f"{path}: missing required property {req!r}")
            if "propertyNames" in schema:
                for key in instance:
                    errors.extend(self.validate(key, schema["propertyNames"], f"{path}.<key:{key}>"))

            props = schema.get("properties", {})
            pattern_props = schema.get("patternProperties", {})
            additional = schema.get("additionalProperties", True)

            for key, val in instance.items():
                matched = False
                if key in props:
                    matched = True
                    errors.extend(self.validate(val, props[key], f"{path}.{key}"))
                for pat, pat_schema in pattern_props.items():
                    if self._compile_regex(pat).search(key) is not None:
                        matched = True
                        errors.extend(self.validate(val, pat_schema, f"{path}.{key}"))
                if not matched:
                    if additional is False:
                        errors.append(f"{path}: unexpected additional property {key!r}")
                    elif isinstance(additional, dict):
                        errors.extend(self.validate(val, additional, f"{path}.{key}"))

        if "allOf" in schema:
            for idx, subschema in enumerate(schema["allOf"]):
                errors.extend(self.validate(instance, subschema, f"{path}<allOf[{idx}]>"))

        if "anyOf" in schema:
            if not any(len(self.validate(instance, sub, path)) == 0 for sub in schema["anyOf"]):
                errors.append(f"{path}: did not satisfy anyOf")

        if "oneOf" in schema:
            matches = sum(1 for sub in schema["oneOf"] if len(self.validate(instance, sub, path)) == 0)
            if matches != 1:
                errors.append(f"{path}: expected exactly 1 oneOf match, got {matches}")

        if "not" in schema:
            if len(self.validate(instance, schema["not"], path)) == 0:
                errors.append(f"{path}: matched forbidden 'not' schema")

        if "if" in schema:
            cond_ok = len(self.validate(instance, schema["if"], path)) == 0
            if cond_ok and "then" in schema:
                errors.extend(self.validate(instance, schema["then"], path))
            elif not cond_ok and "else" in schema:
                errors.extend(self.validate(instance, schema["else"], path))

        return errors


def _make_compiled_manifest() -> dict[str, Any]:
    """Return a valid baseline compiled manifest for positive and mutation tests."""
    return {
        "schemaVersion": 1,
        "runtimeVersion": "0.1.16",
        "targets": {
            "serverSettings": {
                "relativePath": "settings.json",
                "format": "json-object",
                "permissions": "0600",
            },
            "keybindings": {
                "relativePath": "keybindings.json",
                "format": "json-array",
                "permissions": "0644",
            },
            "themes": {
                "relativePath": "themes",
                "format": "theme-files",
                "permissions": "0644",
                "dirPermissions": "0755",
            },
        },
        "operations": [
            {
                "id": "server.automaticGitFetchInterval",
                "target": "serverSettings",
                "path": ["automaticGitFetchInterval"],
                "mode": "default",
                "strategy": "atomic",
                "value": 30000,
                "expectedPersistedForms": [30000, {"__iced_t3_absent__": True}],
                "retire": "removeKey",
                "source": "programs.t3.settings.automaticGitFetchInterval",
            },
            {
                "id": "server.storageCleanup",
                "target": "serverSettings",
                "path": ["storageCleanup"],
                "mode": "default",
                "strategy": "leaves",
                "value": {"logsAfterDays": 14, "worktreeOnMerge": False},
                "expectedPersistedForms": [{"logsAfterDays": 14, "worktreeOnMerge": False}],
                "leafUnits": [
                    {
                        "path": ["storageCleanup", "logsAfterDays"],
                        "value": 14,
                        "expectedPersistedForms": [14],
                    },
                    {
                        "path": ["storageCleanup", "worktreeOnMerge"],
                        "value": False,
                        "expectedPersistedForms": [False, {"__iced_t3_absent__": True}],
                    },
                ],
                "retire": "removeKey",
                "source": "programs.t3.settings.storageCleanup",
            },
            {
                "id": "keybindings.defaults",
                "target": "keybindings",
                "path": [],
                "mode": "default",
                "strategy": "keybindingRules",
                "value": [
                    {
                        "key": "mod+k",
                        "command": "commandPalette.toggle",
                        "when": "!terminalFocus",
                    }
                ],
                "expectedPersistedForms": [
                    [
                        {
                            "key": "mod+k",
                            "command": "commandPalette.toggle",
                            "when": "!terminalFocus",
                        }
                    ]
                ],
                "retire": "removeOwnedMembers",
            },
        ],
        "themes": {
            "nord-frost": {
                "sourcePath": "/nix/store/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-nord-frost.json",
                "contentHash": "sha256:" + "a" * 64,
                "mode": "default",
                "retire": "removeFile",
            },
            "solarized-warm": {
                "sourcePath": "/nix/store/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-solarized-warm.json",
                "contentHash": "0123456789abcdef" * 4,
            },
        },
        "migrations": [
            {
                "id": "import-legacy-nix-defaults",
                "version": 1,
                "target": "serverSettings",
                "kind": "importLegacySeedLedger",
                "params": {
                    "legacyRelativePath": ".nix-defaults-seeded.json",
                    "deleteAfterImport": False,
                },
            },
            {
                "id": "drop-old-key",
                "version": 1,
                "target": "serverSettings",
                "kind": "removeKey",
                "params": {
                    "path": ["deprecatedFlag"],
                    "onlyIfValueEquals": True,
                },
            },
            {
                "id": "drop-old-mcp",
                "version": 2,
                "target": "serverSettings",
                "kind": "removeRecordEntry",
                "params": {
                    "path": ["mcpServers", "legacy"],
                },
            },
        ],
        "defaults": {
            "automaticGitFetchInterval": {"hasDefault": True, "value": 30000},
            "providerModelPreferences": {"hasDefault": True, "value": None},
            "defaultThreadEnvMode": {"hasDefault": False},
        },
    }


class TestManifestSchemaStructure(unittest.TestCase):
    """Validate manifest/schema.json itself for Draft 2020-12 hygiene and completeness."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.validator = Draft202012Validator(cls.schema)

    def test_schema_metadata_and_entrypoints(self) -> None:
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["$id"], "https://iced-t3.griset.io/manifest/v1/schema.json")
        self.assertEqual(self.schema["type"], "object")
        self.assertIs(self.schema["additionalProperties"], False)
        self.assertEqual(
            self.schema["required"],
            [
                "schemaVersion",
                "runtimeVersion",
                "targets",
                "operations",
                "themes",
                "migrations",
                "defaults",
            ],
        )

        defs = self.schema["$defs"]
        for expected_def in (
            "rawManifest",
            "rawOperation",
            "compiledOperation",
            "targetSpec",
            "targetsMap",
            "leafUnit",
            "keybindingRule",
            "absentSentinel",
            "themeSpec",
            "themesMap",
            "migrationImportLegacySeedLedger",
            "migrationRemoveKey",
            "migrationRemoveRecordEntry",
            "defaultEntry",
            "defaultsMap",
        ):
            self.assertIn(expected_def, defs, f"Missing $defs.{expected_def}")

        raw = defs["rawManifest"]
        self.assertEqual(raw["required"], ["schemaVersion", "targets", "operations"])
        self.assertIs(raw["additionalProperties"], False)

    def test_all_refs_regexes_and_keywords_are_valid(self) -> None:
        allowed_keywords = METADATA_KEYWORDS | SUPPORTED_KEYWORDS

        def walk(node: Any, location: str) -> None:
            if not isinstance(node, dict):
                return
            for key, val in node.items():
                self.assertIn(key, allowed_keywords, f"Unrecognized keyword {key!r} at {location}")
                if key == "$ref":
                    self.validator.resolve_ref(val)
                elif key == "pattern":
                    re.compile(val)
                elif key == "patternProperties":
                    for pat, sub in val.items():
                        re.compile(pat)
                        walk(sub, f"{location}.patternProperties[{pat!r}]")
                elif key in ("properties", "$defs"):
                    for name, sub in val.items():
                        walk(sub, f"{location}.{key}.{name}")
                elif key in ("allOf", "anyOf", "oneOf"):
                    for idx, sub in enumerate(val):
                        walk(sub, f"{location}.{key}[{idx}]")
                elif key in ("items", "additionalProperties", "propertyNames", "not", "if", "then", "else"):
                    walk(val, f"{location}.{key}")

        walk(self.schema, "$")

    def test_reserved_theme_ids_enforced_in_schema(self) -> None:
        forbidden = set(self.schema["$defs"]["themesMap"]["propertyNames"]["not"]["enum"])
        self.assertEqual(forbidden, RESERVED_THEME_IDS)
        self.assertEqual(len(forbidden), 14)


class TestGoldenRawExamples(unittest.TestCase):
    """Validate minimal-raw.json and full-raw.json against #/$defs/rawManifest."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.raw_schema = cls.schema["$defs"]["rawManifest"]
        cls.validator = Draft202012Validator(cls.schema)

    def test_minimal_raw_example_validates_as_raw_only(self) -> None:
        doc = json.loads(MINIMAL_RAW_PATH.read_text(encoding="utf-8"))
        self.assertEqual(self.validator.validate(doc, self.raw_schema), [])
        # Must fail top-level compiled manifest validation (missing runtimeVersion/defaults/etc.)
        self.assertNotEqual(self.validator.validate(doc, self.schema), [])

        op_paths = [op["path"] for op in doc["operations"]]
        self.assertIn(["automaticGitFetchInterval"], op_paths)
        self.assertIn(["branchNamePrefix"], op_paths)

    def test_full_raw_example_validates_and_covers_all_features(self) -> None:
        doc = json.loads(FULL_RAW_PATH.read_text(encoding="utf-8"))
        self.assertEqual(self.validator.validate(doc, self.raw_schema), [])
        self.assertNotEqual(self.validator.validate(doc, self.schema), [])

        # All five standard targets
        self.assertEqual(
            set(doc["targets"].keys()),
            {"serverSettings", "desktopSettings", "clientSettings", "keybindings", "themes"},
        )

        # All modes, strategies, and retire variants exercised
        modes = {op["mode"] for op in doc["operations"]}
        strategies = {op["strategy"] for op in doc["operations"]}
        retires = {op["retire"] for op in doc["operations"]}
        self.assertEqual(modes, {"enforce", "default", "seedOnce"})
        self.assertEqual(
            strategies,
            {"atomic", "leaves", "recordEntry", "setMembers", "keybindingRules"},
        )
        self.assertEqual(
            retires,
            {"none", "removeKey", "removeEntryIfOwned", "removeOwnedMembers"},
        )

        # Unique operation IDs
        op_ids = [op["id"] for op in doc["operations"]]
        self.assertEqual(len(op_ids), len(set(op_ids)))

        # Specific golden scenarios present
        paths = [op["path"] for op in doc["operations"]]
        self.assertIn(["sourceControlHosts", "github.com"], paths)
        self.assertIn(["providerModelPreferences"], paths)
        self.assertIn(["storageCleanup"], paths)
        self.assertIn(["mcpServers", "github"], paths)
        self.assertIn([], paths)
        self.assertEqual(doc["themes"], {})
        self.assertGreaterEqual(len(doc["migrations"]), 1)


class TestCompiledAndNegativeCases(unittest.TestCase):
    """Exercise compiled manifest validation and negative cases against manifest/schema.json."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.raw_schema = cls.schema["$defs"]["rawManifest"]
        cls.validator = Draft202012Validator(cls.schema)

    def assert_valid(self, doc: dict[str, Any], raw: bool = False) -> None:
        target = self.raw_schema if raw else self.schema
        errors = self.validator.validate(doc, target)
        self.assertEqual(errors, [], f"Expected valid manifest, got errors: {errors}")

    def assert_invalid(self, doc: dict[str, Any], raw: bool = False, msg: str = "") -> None:
        target = self.raw_schema if raw else self.schema
        errors = self.validator.validate(doc, target)
        self.assertNotEqual(errors, [], msg or "Expected manifest to fail schema validation")

    def test_compiled_manifest_baseline_is_valid(self) -> None:
        self.assert_valid(_make_compiled_manifest())

    def test_top_level_version_and_required_fields(self) -> None:
        for bad_version in (0, 2, "1", True, None):
            doc = _make_compiled_manifest()
            doc["schemaVersion"] = bad_version
            self.assert_invalid(doc, msg=f"bad schemaVersion {bad_version!r} accepted")

        for field in ("runtimeVersion", "targets", "operations", "themes", "migrations", "defaults"):
            doc = _make_compiled_manifest()
            del doc[field]
            self.assert_invalid(doc, msg=f"missing required field {field!r} accepted")

        doc = _make_compiled_manifest()
        doc["unexpectedExtra"] = True
        self.assert_invalid(doc)

    def test_targets_and_relative_path_safety(self) -> None:
        doc = _make_compiled_manifest()
        doc["targets"] = {}
        self.assert_invalid(doc, msg="empty targets map accepted")

        for bad_id in ("1invalid", "has.dot", "has space", "", "a" * 65):
            doc = _make_compiled_manifest()
            doc["targets"][bad_id] = {
                "relativePath": "custom.json",
                "format": "json-object",
                "permissions": "0600",
            }
            self.assert_invalid(doc, msg=f"invalid target ID {bad_id!r} accepted")

        bad_paths = [
            "",
            "/etc/passwd",
            "..",
            ".",
            "../settings.json",
            "sub/../settings.json",
            "./settings.json",
            "sub/./settings.json",
            "sub\\settings.json",
            "sub//settings.json",
            "settings.json/",
            "bad\x00name.json",
            "bad\nname.json",
        ]
        for bad_path in bad_paths:
            doc = _make_compiled_manifest()
            doc["targets"]["serverSettings"]["relativePath"] = bad_path
            self.assert_invalid(doc, msg=f"unsafe relativePath {bad_path!r} accepted")

        for good_path in (
            "settings.json",
            ".nix-defaults-seeded.json",
            "nested/sub/settings.json",
            "..double-dot-prefix",
            "name..with..dots.json",
        ):
            doc = _make_compiled_manifest()
            doc["targets"]["serverSettings"]["relativePath"] = good_path
            self.assert_valid(doc)

        for bad_perm in ("600", "0800", "06444", "060", 600):
            doc = _make_compiled_manifest()
            doc["targets"]["serverSettings"]["permissions"] = bad_perm
            self.assert_invalid(doc, msg=f"bad permissions {bad_perm!r} accepted")

        doc = _make_compiled_manifest()
        doc["targets"]["themes"]["dirPermissions"] = "755"
        self.assert_invalid(doc, msg="bad dirPermissions accepted")

        doc = _make_compiled_manifest()
        doc["targets"]["serverSettings"]["format"] = "yaml"
        self.assert_invalid(doc, msg="bad target format accepted")

    def test_compiled_expected_persisted_forms_and_leaf_units(self) -> None:
        # Missing expectedPersistedForms
        doc = _make_compiled_manifest()
        del doc["operations"][0]["expectedPersistedForms"]
        self.assert_invalid(doc)

        # Empty expectedPersistedForms
        doc = _make_compiled_manifest()
        doc["operations"][0]["expectedPersistedForms"] = []
        self.assert_invalid(doc)

        # Compiled leaves missing leafUnits
        doc = _make_compiled_manifest()
        del doc["operations"][1]["leafUnits"]
        self.assert_invalid(doc)

        # Compiled non-leaves carrying leafUnits
        doc = _make_compiled_manifest()
        doc["operations"][0]["leafUnits"] = [
            {"path": ["automaticGitFetchInterval"], "value": 30000, "expectedPersistedForms": [30000]}
        ]
        self.assert_invalid(doc)

        # Raw non-leaves carrying leafUnits also rejected
        raw = json.loads(MINIMAL_RAW_PATH.read_text(encoding="utf-8"))
        raw["operations"][0]["leafUnits"] = [
            {"path": ["automaticGitFetchInterval"], "value": 30000, "expectedPersistedForms": [30000]}
        ]
        self.assert_invalid(raw, raw=True)

    def test_operation_modes_strategies_paths_and_retire_rules(self) -> None:
        # Dotted string path instead of segment array
        doc = _make_compiled_manifest()
        doc["operations"][0]["path"] = "storageCleanup.logsAfterDays"
        self.assert_invalid(doc)

        # Empty segment inside path
        doc = _make_compiled_manifest()
        doc["operations"][0]["path"] = ["storageCleanup", ""]
        self.assert_invalid(doc)

        # Invalid mode / strategy / retire
        for field, bad_val in (
            ("mode", "overwrite"),
            ("strategy", "merge"),
            ("retire", "deleteAll"),
        ):
            doc = _make_compiled_manifest()
            doc["operations"][0][field] = bad_val
            self.assert_invalid(doc, msg=f"invalid {field}={bad_val!r} accepted")

        # seedOnce must use retire: "none"
        for bad_retire in ("removeKey", "removeEntryIfOwned", "removeOwnedMembers"):
            doc = _make_compiled_manifest()
            doc["operations"][0]["mode"] = "seedOnce"
            doc["operations"][0]["retire"] = bad_retire
            self.assert_invalid(doc, msg=f"seedOnce with retire={bad_retire!r} accepted")

        doc = _make_compiled_manifest()
        doc["operations"][0]["mode"] = "seedOnce"
        doc["operations"][0]["retire"] = "none"
        self.assert_valid(doc)

        # atomic cannot use removeEntryIfOwned or removeOwnedMembers
        for bad_retire in ("removeEntryIfOwned", "removeOwnedMembers"):
            doc = _make_compiled_manifest()
            doc["operations"][0]["retire"] = bad_retire
            self.assert_invalid(doc)

        # leaves requires non-empty object value and path.length >= 1
        doc = _make_compiled_manifest()
        doc["operations"][1]["value"] = {}
        self.assert_invalid(doc, msg="empty leaves object accepted")

        doc = _make_compiled_manifest()
        doc["operations"][1]["value"] = ["not-an-object"]
        self.assert_invalid(doc, msg="non-object leaves value accepted")

        doc = _make_compiled_manifest()
        doc["operations"][1]["path"] = []
        self.assert_invalid(doc, msg="leaves with empty path accepted")

        # recordEntry requires path.length >= 2 and object value
        raw = json.loads(FULL_RAW_PATH.read_text(encoding="utf-8"))
        rec_op = next(op for op in raw["operations"] if op["strategy"] == "recordEntry")
        bad_raw = copy.deepcopy(raw)
        bad_op = next(op for op in bad_raw["operations"] if op["id"] == rec_op["id"])
        bad_op["path"] = ["providerInstances"]
        self.assert_invalid(bad_raw, raw=True, msg="recordEntry with 1-segment path accepted")

        bad_raw = copy.deepcopy(raw)
        bad_op = next(op for op in bad_raw["operations"] if op["id"] == rec_op["id"])
        bad_op["value"] = "not-an-object"
        self.assert_invalid(bad_raw, raw=True, msg="recordEntry with non-object value accepted")

        # setMembers requires array value with unique items
        set_op = next(op for op in raw["operations"] if op["strategy"] == "setMembers")
        bad_raw = copy.deepcopy(raw)
        bad_op = next(op for op in bad_raw["operations"] if op["id"] == set_op["id"])
        bad_op["value"] = ["dup", "dup"]
        self.assert_invalid(bad_raw, raw=True, msg="setMembers with duplicates accepted")

        bad_raw = copy.deepcopy(raw)
        bad_op = next(op for op in bad_raw["operations"] if op["id"] == set_op["id"])
        bad_op["value"] = {"not": "array"}
        self.assert_invalid(bad_raw, raw=True, msg="setMembers with object accepted")

        # keybindingRules requires path == [], <= 256 valid rules, unique, allowed retire
        doc = _make_compiled_manifest()
        kb_op = doc["operations"][2]
        kb_op["path"] = ["bindings"]
        self.assert_invalid(doc, msg="keybindingRules with non-empty path accepted")

        doc = _make_compiled_manifest()
        doc["operations"][2]["value"] = [
            {"key": f"mod+shift+{i}", "command": f"cmd.{i}"} for i in range(257)
        ]
        self.assert_invalid(doc, msg="keybindingRules > 256 items accepted")

        doc = _make_compiled_manifest()
        doc["operations"][2]["value"] = [{"key": "mod+k"}]
        self.assert_invalid(doc, msg="keybinding rule missing command accepted")

        doc = _make_compiled_manifest()
        doc["operations"][2]["value"] = [{"key": "mod+k", "command": "x", "extra": 1}]
        self.assert_invalid(doc, msg="keybinding rule with extra property accepted")

        doc = _make_compiled_manifest()
        doc["operations"][2]["retire"] = "removeKey"
        self.assert_invalid(doc, msg="keybindingRules with retire=removeKey accepted")

    def test_absent_sentinel_rejected_in_values(self) -> None:
        sentinel = {"__iced_t3_absent__": True}

        # Direct operation value
        doc = _make_compiled_manifest()
        doc["operations"][0]["value"] = sentinel
        self.assert_invalid(doc, msg="sentinel accepted directly in operation value")

        # Nested inside object value
        doc = _make_compiled_manifest()
        doc["operations"][1]["value"]["logsAfterDays"] = sentinel
        self.assert_invalid(doc, msg="sentinel accepted nested in object value")

        # Nested inside array value
        doc = _make_compiled_manifest()
        doc["operations"][0]["value"] = [1, sentinel]
        self.assert_invalid(doc, msg="sentinel accepted inside array value")

        # Inside leafUnit value
        doc = _make_compiled_manifest()
        doc["operations"][1]["leafUnits"][0]["value"] = sentinel
        self.assert_invalid(doc, msg="sentinel accepted inside leafUnit value")

    def test_theme_validation(self) -> None:
        for bad_id in ("UpperCase", "-leading-dash", "has_underscore", "", "a" * 49):
            doc = _make_compiled_manifest()
            doc["themes"] = {
                bad_id: {
                    "sourcePath": "/nix/store/theme.json",
                    "contentHash": "a" * 64,
                }
            }
            self.assert_invalid(doc, msg=f"bad theme ID {bad_id!r} accepted")

        # Every single one of the 14 reserved T3 built-in theme IDs must be rejected
        for reserved_id in sorted(RESERVED_THEME_IDS):
            doc = _make_compiled_manifest()
            doc["themes"] = {
                reserved_id: {
                    "sourcePath": "/nix/store/theme.json",
                    "contentHash": "a" * 64,
                }
            }
            self.assert_invalid(doc, msg=f"reserved theme ID {reserved_id!r} accepted")

        # > 32 custom themes rejected
        doc = _make_compiled_manifest()
        doc["themes"] = {
            f"custom-{i}": {
                "sourcePath": f"/nix/store/theme-{i}.json",
                "contentHash": "a" * 64,
            }
            for i in range(33)
        }
        self.assert_invalid(doc, msg="> 32 themes accepted")

        # Bad sourcePath and bad contentHash
        for bad_source in ("relative/theme.json", "/", ""):
            doc = _make_compiled_manifest()
            doc["themes"]["nord-frost"]["sourcePath"] = bad_source
            self.assert_invalid(doc, msg=f"bad theme sourcePath {bad_source!r} accepted")

        for bad_hash in ("sha256:1234", "A" * 64, "md5:" + "a" * 64, "a" * 63):
            doc = _make_compiled_manifest()
            doc["themes"]["nord-frost"]["contentHash"] = bad_hash
            self.assert_invalid(doc, msg=f"bad theme contentHash {bad_hash!r} accepted")

        # seedOnce theme with retire: removeFile rejected
        doc = _make_compiled_manifest()
        doc["themes"]["nord-frost"]["mode"] = "seedOnce"
        doc["themes"]["nord-frost"]["retire"] = "removeFile"
        self.assert_invalid(doc, msg="seedOnce theme with retire=removeFile accepted")

    def test_migration_validation(self) -> None:
        # Bad version values
        for bad_ver in (0, -1, True, "1"):
            doc = _make_compiled_manifest()
            doc["migrations"][0]["version"] = bad_ver
            self.assert_invalid(doc, msg=f"bad migration version {bad_ver!r} accepted")

        # Unknown kind
        doc = _make_compiled_manifest()
        doc["migrations"][0]["kind"] = "rewriteEverything"
        self.assert_invalid(doc)

        # Traversal in importLegacySeedLedger.params.legacyRelativePath
        doc = _make_compiled_manifest()
        doc["migrations"][0]["params"]["legacyRelativePath"] = "../escape.json"
        self.assert_invalid(doc)

        # Extra param on importLegacySeedLedger
        doc = _make_compiled_manifest()
        doc["migrations"][0]["params"]["extra"] = 1
        self.assert_invalid(doc)

        # removeKey empty path
        doc = _make_compiled_manifest()
        doc["migrations"][1]["params"]["path"] = []
        self.assert_invalid(doc)

        # removeRecordEntry path < 2 segments
        doc = _make_compiled_manifest()
        doc["migrations"][2]["params"]["path"] = ["mcpServers"]
        self.assert_invalid(doc)

        # Cross-kind params mismatch
        doc = _make_compiled_manifest()
        doc["migrations"][1]["params"] = {"legacyRelativePath": ".legacy.json"}
        self.assert_invalid(doc)

    def test_defaults_validation(self) -> None:
        # hasDefault: true without value
        doc = _make_compiled_manifest()
        doc["defaults"]["foo"] = {"hasDefault": True}
        self.assert_invalid(doc)

        # hasDefault: false with value
        doc = _make_compiled_manifest()
        doc["defaults"]["foo"] = {"hasDefault": False, "value": 123}
        self.assert_invalid(doc)

        # Empty setting path key
        doc = _make_compiled_manifest()
        doc["defaults"][""] = {"hasDefault": False}
        self.assert_invalid(doc)


if __name__ == "__main__":
    unittest.main()
