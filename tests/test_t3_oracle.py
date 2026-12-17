"""CLI tests for the build-time oracle. Set ICED_T3_BIN for live policy checks."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORACLE = ROOT / "scripts" / "t3_oracle.py"
SCHEMA = ROOT / "manifest" / "schema.json"
LIVE_BIN = os.environ.get("ICED_T3_BIN")
ABSENT = {"__iced_t3_absent__": True}
MODEL = {
    "instanceId": "codex",
    "model": "gpt-6-luna",
    "options": [{"id": "effort", "value": "low"}],
}
SETTINGS = """\
automaticGitFetchInterval = 30000
branchNamePrefix = "a = b"
cloudSpeechCredentials.openai = ""

backgroundActivity.profile = "balanced"
backgroundActivity.overrides.interval = (no default)
storageCleanup.worktreeOnMerge = false
storageCleanup.logsAfterDays = null
textGenerationModelSelection.instanceId = "codex"
textGenerationModelSelection.model = "gpt-6-luna"
textGenerationModelSelection.options = [{"value":"low","id":"effort"}]
defaultModelSelection = null
fallbackModelSelection = null
reviewGuideModelSelection = null
providerInstances = {}
textGenerators = {}
providerModelPreferences = null
worktreeCleanup = null
mcpServers = {}
easDeviceHosts = []
simlockDeviceHosts = []
usageLimitSources = {}
optionalSetting = (no default)
sourceControlHosts.github.com = {}
one = 1
two = 2
a = 1
b = 2
x = 1
futureKey = []
otherKey = false
"""

FAKE = r"""
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
args = sys.argv[1:]
assert os.environ["NO_COLOR"] == "1"
assert os.environ["PATH"] == "/usr/bin:/bin"
assert "ICED_TEST_INHERITED" not in os.environ
for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
    assert not list(Path(os.environ[key]).iterdir())
if args == ["--version"]:
    print("t3 v0.1.16")
elif args == ["policy", "settings"]:
    print((root / "settings").read_text(), end="")
else:
    assert args == ["policy", "check", "/dev/stdin"]
    policy = json.load(sys.stdin)
    assert policy["schemaVersion"] == 1 and policy["organization"]
    settings = policy["settings"]
    assert all(v["locked"] is True and "value" in v for v in settings.values())
    values = {k: v["value"] for k, v in settings.items()}
    with (root / "calls").open("a") as log:
        print(json.dumps(values), file=log)
    print("policy-stdout-must-be-hidden")
    def fail(reason):
        print("[T3] ERROR: ManagedPolicyFileError: " + reason, file=sys.stderr)
        print("    at decodeDocument (file:///stack-noise:123:4)", file=sys.stderr)
        sys.exit(77)
    for k, v in values.items():
        if k == "codexAccountUsageEnabled":
            fail("not a setting this version can manage")
        if k == "automaticGitFetchInterval" and type(v) is not int:
            fail("a managed setting has a value of the wrong type")
        if k.startswith("sourceControlHosts.github.com"):
            fail("literal host key was split")
        if (k == "storageCleanup" or k.startswith("storageCleanup.worktree")) and "worktreeCleanup" not in values:
            fail("missing companion")
        if k.startswith("providerInstances.") and (k.count(".") != 1 or "driver" not in v):
            fail("expected one complete instance")
        if k == "providerInstances.bad":
            fail("invalid instance group")
        if k.startswith("providerModelPreferences."):
            fail("inside a setting that can be empty; manage it as a whole")
    if "one" in values and "two" in values:
        fail("incompatible settings")
"""


def op(path, value, *, target="serverSettings", strategy="atomic", **overrides):
    if isinstance(path, str):
        path = [path]
    name = ".".join(path) or target
    return {
        "id": f"op-{name}",
        "target": target,
        "path": path,
        "value": value,
        "mode": "default",
        "strategy": strategy,
        "retire": "none",
        "source": f"programs.t3.{target}.{name}",
        **overrides,
    }


def manifest(*operations, **overrides):
    targets = {}
    for key in (
        "serverSettings",
        "clientSettings",
        "desktopSettings",
        "keybindings",
        "themes",
    ):
        fmt = {"themes": "theme-files", "keybindings": "json-array"}.get(
            key, "json-object"
        )
        targets[key] = {"format": fmt, "permissions": "0600", "relativePath": key}
    return {
        "schemaVersion": 1,
        "targets": targets,
        "operations": list(operations),
        **overrides,
    }


def binding(rules, **changes):
    return op([], rules, target="keybindings", strategy="keybindingRules", **changes)


class OracleCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / "raw.json"
        self.output = self.root / "compiled.json"
        self.info = self.root / "info.json"

    def cli(self, command, *args, valid=True):
        result = subprocess.run(
            [sys.executable, ORACLE, command, "--t3-bin", self.binary, *args],
            env={**os.environ, "ICED_TEST_INHERITED": "yes"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("policy-stdout-must-be-hidden", result.stdout + result.stderr)
        if valid:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        if command != "introspect" or "--output" in args:
            self.assertEqual(result.stdout, "")
        return result

    def run_manifest(self, data, *args, compile=False, valid=True):
        self.raw.write_text(json.dumps(data))
        command = "compile" if compile else "validate"
        output = ["--output", self.output] if compile else []
        return self.cli(command, "--manifest", self.raw, *output, *args, valid=valid)

    def compiled(self, data, *args):
        self.run_manifest(data, *args, compile=True)
        return json.loads(self.output.read_text())

    def rejected(self, data, *messages, args=()):
        error = self.run_manifest(data, *args, valid=False).stderr
        for message in messages:
            self.assertIn(message, error)
        return error


class FakeOracleTests(OracleCLI):
    def setUp(self):
        super().setUp()
        self.binary = self.root / "t3"
        self.binary.write_text(f"#!{sys.executable}\n" + FAKE)
        self.binary.chmod(0o755)
        self.settings = self.root / "settings"
        self.settings.write_text(SETTINGS)
        self.calls = self.root / "calls"

    def policies(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_introspection_format_isolation_and_atomic_output(self):
        stdout = self.cli("introspect").stdout
        info = json.loads(stdout)
        self.assertEqual(info["schemaVersion"], 1)
        self.assertEqual(info["runtimeVersion"], "0.1.16")
        self.assertEqual(info["settingCount"], len(info["defaults"]))
        self.assertEqual(info["defaults"]["optionalSetting"], {"hasDefault": False})
        self.assertEqual(
            info["defaults"]["providerModelPreferences"],
            {"hasDefault": True, "value": None},
        )
        self.assertEqual(info["defaults"]["branchNamePrefix"]["value"], "a = b")
        self.assertEqual(stdout, json.dumps(info, indent=2, sort_keys=True) + "\n")
        self.cli("introspect", "--output", self.info)
        self.assertEqual(self.info.read_text(), stdout)
        self.settings.write_text("invalid")
        self.cli("introspect", "--output", self.info, valid=False)
        self.assertEqual(self.info.read_text(), stdout)

    def test_introspection_malformed(self):
        for text, reason in [
            ("\n \n", "no settings"),
            ("bad", "malformed"),
            (" = true", "empty"),
            ("a..b = 1", "empty"),
            ("a. = 2", "empty"),
            ("a = 1\na = 2", "duplicate"),
            ("bad = 01", "invalid JSON"),
            ("bad = NaN", "invalid JSON"),
            ("bad = (no default) ", "invalid JSON"),
        ]:
            with self.subTest(text=text):
                self.settings.write_text(text)
                self.assertIn(reason, self.cli("introspect", valid=False).stderr)

    def test_compilation_forms_and_cached_introspection(self):
        self.cli("introspect", "--output", self.info)
        self.settings.write_text("would fail if re-introspected")
        data = manifest(
            op("automaticGitFetchInterval", 30000, expectedPersistedForms=["stale"]),
            op(
                "storageCleanup",
                {"worktreeOnMerge": False, "logsAfterDays": 14},
                strategy="leaves",
            ),
            op("textGenerationModelSelection", MODEL),
            op(
                ["providerInstances", "codex"],
                {"driver": "codex", "config": {"binaryPath": "/bin/codex"}},
                strategy="leaves",
            ),
            op("backgroundActivity", {"profile": "balanced"}),
            op("optionalSetting", None),
            op(["sourceControlHosts", "github.com"], {}, strategy="recordEntry"),
            op(
                "providerModelPreferences",
                None,
                target="clientSettings",
                id="client-prefs",
            ),
        )
        args = ["--introspection", self.info, "--schema", SCHEMA]
        result = self.compiled(data, *args)
        self.assertEqual(result["runtimeVersion"], "0.1.16")
        self.assertEqual(
            result["defaults"], json.loads(self.info.read_text())["defaults"]
        )
        self.assertEqual(result["themes"], {})
        self.assertEqual(result["migrations"], [])
        operations = result["operations"]
        self.assertEqual(len(operations), len(data["operations"]))
        self.assertEqual(
            [o["expectedPersistedForms"] for o in operations],
            [
                [30000, ABSENT],
                [data["operations"][1]["value"]],
                [MODEL, ABSENT],
                [data["operations"][3]["value"]],
                [{"profile": "balanced"}],
                [None],
                [{}],
                [None],
            ],
        )
        self.assertEqual(
            operations[1]["leafUnits"],
            [
                {
                    "path": ["storageCleanup", "logsAfterDays"],
                    "value": 14,
                    "expectedPersistedForms": [14],
                },
                {
                    "path": ["storageCleanup", "worktreeOnMerge"],
                    "value": False,
                    "expectedPersistedForms": [False, ABSENT],
                },
            ],
        )
        self.assertEqual(len(self.policies()), 1)
        policy = self.policies()[0]
        self.assertEqual(policy["storageCleanup.logsAfterDays"], 14)
        self.assertIsNone(policy["worktreeCleanup"])
        self.assertEqual(policy["sourceControlHosts"], {"github.com": {}})
        self.assertEqual(
            policy["providerInstances.codex"],
            {"driver": "codex", "config": {"binaryPath": "/bin/codex"}},
        )
        self.assertEqual(self.compiled(result, *args), result)
        self.assertEqual(
            self.output.read_text(), json.dumps(result, indent=2, sort_keys=True) + "\n"
        )

    def test_compile_failure_preserves_prior_output_and_rejects_bad_cache(self):
        self.cli("introspect", "--output", self.info)
        args = ["--introspection", self.info]
        self.output.write_text("previous")
        self.rejected(
            manifest(runtimeVersion="9.9.9"), "runtimeVersion mismatch", args=args
        )
        self.run_manifest(
            manifest(op("codexAccountUsageEnabled", True)),
            *args,
            compile=True,
            valid=False,
        )
        self.assertEqual(self.output.read_text(), "previous")
        info = json.loads(self.info.read_text())
        info["settingCount"] += 1
        self.info.write_text(json.dumps(info))
        self.rejected(manifest(), "settingCount", args=args)

        # S7: stale introspection cache version rejected against selected binary
        stale = json.loads(self.info.read_text())
        stale["settingCount"] -= 1
        stale["runtimeVersion"] = "0.0.1"
        self.info.write_text(json.dumps(stale))
        self.rejected(manifest(), "0.0.1", "0.1.16", args=args)

    def test_atomic_composite_sparse_persisted_forms_and_retired_roots(self):
        # S4: atomic composite setting includes T3's sparse form while keeping ModelSelection atomic
        atomic_storage = op(
            "storageCleanup",
            {"worktreeOnMerge": False, "logsAfterDays": 14},
            strategy="atomic",
        )
        non_default_model = {
            **MODEL,
            "options": [{"id": "effort", "value": "high"}],
        }
        result = self.compiled(
            manifest(
                atomic_storage,
                op("textGenerationModelSelection", non_default_model, allowExternalInstance=True),
            )
        )
        self.assertEqual(
            result["operations"][0]["expectedPersistedForms"],
            [
                {"worktreeOnMerge": False, "logsAfterDays": 14},
                {"logsAfterDays": 14},
            ],
        )
        self.assertEqual(
            result["operations"][1]["expectedPersistedForms"],
            [non_default_model],
        )
        # S5: retired root absent from introspection rejected even when policy check exits 0
        self.rejected(
            manifest(op("linkedEnvironmentsEnabled", True, source="nix.retired")),
            "linkedEnvironmentsEnabled",
            "nix.retired",
            "not present in t3 policy settings",
        )

    def test_provider_preferences(self):
        for value in (None, {}, {"codex": {"hiddenModels": [], "modelOrder": ["a"]}}):
            with self.subTest(value=value):
                result = self.compiled(manifest(op("providerModelPreferences", value)))
                self.assertEqual(
                    result["operations"][0]["expectedPersistedForms"],
                    [None, ABSENT] if value is None else [value],
                )
        for bad in ([], {"a": {}}, {"a": {"modelOrder": [1], "hiddenModels": []}}):
            self.rejected(
                manifest(op("providerModelPreferences", bad)),
                "providerModelPreferences",
            )
        self.rejected(
            manifest(op(["providerModelPreferences", "a"], {})), "recordEntry"
        )
        self.rejected(
            manifest(op("providerModelPreferences", {}, strategy="recordEntry")),
            "recordEntry requires a record path",
        )
        self.compiled(
            manifest(
                op(
                    "providerModelPreferences",
                    {"codex": {"hiddenModels": [], "modelOrder": []}},
                    strategy="leaves",
                )
            )
        )

    def entry(self, name, value, **overrides):
        return op(
            ["providerModelPreferences", name],
            value,
            strategy="recordEntry",
            retire="removeEntryIfOwned",
            **overrides,
        )

    def test_provider_preference_entries_assemble_one_policy_group(self):
        codex = {"hiddenModels": ["gpt-old"], "modelOrder": ["gpt-6-luna"]}
        work = {"hiddenModels": [], "modelOrder": []}
        result = self.compiled(
            manifest(self.entry("codex", codex), self.entry("claudeWork", work))
        )
        self.assertEqual(
            [o["expectedPersistedForms"] for o in result["operations"]],
            [[codex], [work]],
        )
        self.assertEqual(
            self.policies(),
            [{"providerModelPreferences": {"codex": codex, "claudeWork": work}}],
        )

    def test_provider_preference_entries_reject_bad_values(self):
        for bad in (
            {},
            {"hiddenModels": []},
            {"hiddenModels": [], "modelOrder": [1]},
            {"hiddenModels": "a", "modelOrder": []},
            {"hiddenModels": [], "modelOrder": [], "extra": []},
        ):
            with self.subTest(bad=bad):
                self.rejected(
                    manifest(self.entry("codex", bad, source="nix.prefs")),
                    "nix.prefs",
                )
        self.rejected(
            manifest(
                self.entry("codex", {"hiddenModels": [], "modelOrder": []}),
                op("providerModelPreferences", None),
            ),
            "overlapping paths",
        )

    def test_dotted_siblings_and_provider_groups(self):
        data = manifest(
            op(["providerInstances", "work", "config", "binaryPath"], "codex"),
            op(["providerInstances", "work", "driver"], "codex"),
            op(["providerInstances", "work", "enabled"], True),
            op(
                ["providerInstances", "claudeAgent"],
                {"driver": "claudeAgent", "config": {"launchArgs": "--fast"}},
                strategy="leaves",
            ),
            op(
                "sourceControlHosts",
                {"example.com": {"provider": "github"}, "intranet": {}},
                strategy="leaves",
            ),
        )
        result = self.compiled(data)
        self.assertEqual(result["operations"][3]["value"]["driver"], "claudeAgent")
        # S3: missing explicit driver on built-in provider name must fail closed
        self.rejected(
            manifest(op(["providerInstances", "codex", "config", "binaryPath"], "codex")),
            "driver",
        )
        self.assertEqual(
            self.policies(),
            [
                {
                    "providerInstances.work": {
                        "driver": "codex",
                        "enabled": True,
                        "config": {"binaryPath": "codex"},
                    },
                    "providerInstances.claudeAgent": {
                        "driver": "claudeAgent",
                        "config": {"launchArgs": "--fast"},
                    },
                    "sourceControlHosts": {
                        "example.com": {"provider": "github"},
                        "intranet": {},
                    },
                }
            ],
        )
        self.run_manifest(
            manifest(
                op(["providerInstances", "work.lab"], {"driver": "codex"}),
                op(["providerInstances", "work"], {"driver": "codex"}),
            )
        )
        self.assertEqual(
            self.policies()[-1],
            {
                "providerInstances": {
                    "work.lab": {"driver": "codex"},
                    "work": {"driver": "codex"},
                }
            },
        )

    def test_bulk_retry_all_failures_without_stack_or_values(self):
        good = op("branchNamePrefix", "not-for-build-logs")
        dead = op("codexAccountUsageEnabled", True, id="obsolete", source="nix.dead")
        bad = op(
            "automaticGitFetchInterval", "bad", id="wrong-type", source="nix.fetch"
        )
        cleanup = op(["storageCleanup", "worktreeOnMerge"], False)
        error = self.rejected(
            manifest(good, dead, bad, cleanup),
            'path=["codexAccountUsageEnabled"]',
            "obsolete",
            "nix.dead",
            'path=["automaticGitFetchInterval"]',
            "wrong-type",
            "nix.fetch",
            "ManagedPolicyFileError: not a setting",
            "wrong type",
        )
        for text in ("stack-noise", "not-for-build-logs", good["id"], cleanup["id"]):
            self.assertNotIn(text, error)
        self.assertEqual(len(self.policies()), 5)
        self.assertEqual(
            self.policies()[-1],
            {"storageCleanup.worktreeOnMerge": False, "worktreeCleanup": None},
        )

    def test_explicit_companion_and_cross_group_failure(self):
        self.rejected(
            manifest(
                op("one", True),
                op("two", True),
                op("storageCleanup", {}),
                op("worktreeCleanup", {"explicit": True}),
            ),
            "cross-group",
            "incompatible settings",
        )
        policies = self.policies()
        self.assertEqual(policies[0]["worktreeCleanup"], {"explicit": True})
        self.assertEqual(
            policies[3], {"storageCleanup": {}, "worktreeCleanup": {"explicit": True}}
        )

    def test_retry_provider_group_attribution(self):
        bad = [
            op(
                ["providerInstances", "bad", "driver"],
                "codex",
                id="driver-id",
                source="nix.driver",
            ),
            op(
                ["providerInstances", "bad", "config", "enabled"],
                True,
                id="config-id",
                source="nix.enabled",
            ),
        ]
        self.rejected(
            manifest(*bad),
            "driver-id",
            "config-id",
            "nix.driver",
            "nix.enabled",
            "invalid instance group",
        )
        self.assertEqual(len(self.policies()), 2)
        self.assertEqual(self.policies()[0], self.policies()[1])

    def test_overlapping_operations(self):
        for first, second in [
            (
                op("storageCleanup", {"worktreeOnMerge": True}, strategy="leaves"),
                op(["storageCleanup", "logsAfterDays"], 7),
            ),
            (
                op("storageCleanup", {"logsAfterDays": 7}, strategy="leaves"),
                op(["storageCleanup", "logsAfterDays"], 9),
            ),
            (
                op(["providerInstances", "codex", "config", "binaryPath"], "codex"),
                op(
                    ["providerInstances", "codex"],
                    {"driver": "codex"},
                    strategy="recordEntry",
                ),
            ),
            (op("branchNamePrefix", "a"), op("branchNamePrefix", "b")),
        ]:
            first.update(id="first-id", source="nix.first")
            second.update(id="second-id", source="nix.second")
            self.rejected(
                manifest(first, second),
                "overlapping",
                "first-id",
                "second-id",
                "nix.first",
                "nix.second",
                json.dumps(first["path"]),
                json.dumps(second["path"]),
            )

    def test_auto_compact_window(self):
        def instance(value):
            return op(
                ["providerInstances", "claudeAgent"],
                {"driver": "claudeAgent", "config": {"autoCompactWindow": value}},
                strategy="recordEntry",
                source="nix.window",
            )

        for value in (None, "", "100000", "200000", "1000000", 100000, 200000, 1000000):
            with self.subTest(valid=value):
                self.run_manifest(manifest(instance(value)))
        for value in (
            "0",
            "1",
            "99999",
            "1000001",
            "0000100000",
            "-1",
            "+5",
            " 200000",
            "200000 ",
            "1e5",
            "not-a-number",
            "\u0661\u0660\u0660\u0660\u0660\u0660",
            "1\u06600000",
            0,
            1,
            99999,
            1000001,
            -5,
            True,
            False,
            1.5,
            200000.0,
            [],
            {},
        ):
            with self.subTest(invalid=value):
                self.rejected(
                    manifest(instance(value)),
                    "config.autoCompactWindow",
                    "nix.window",
                )

    def test_driver_config_for_whole_and_subpath_operations(self):
        invalid = {
            "binaryPath": 123,
            "homePath": "x\x00y",
            "shadowHomePath": None,
            "commandPath": True,
            "authMethodId": 3,
            "launchArgs": ["--flag"],
            "commandArgs": ["--flag", False],
            "serverUrl": "file://local",
            "apiEndpoint": "https://",
            "enabled": 0,
            "autoCompactWindow": True,
            "customModels": ["duplicate", {"slug": "duplicate"}],
        }
        for key, value in invalid.items():
            with self.subTest(key=key):
                record = op(
                    ["providerInstances", "work"],
                    {"driver": "codex", "config": {key: value}},
                    strategy="recordEntry",
                )
                leaf = op(["providerInstances", "codex", "config", key], value)
                driver_op = op(["providerInstances", "codex", "driver"], "codex")
                self.rejected(manifest(record), "config." + key, record["source"])
                self.rejected(manifest(driver_op, leaf), "config." + key, leaf["source"])
        # S10 + S13: invalid IPv6 URL, bad port, empty host, and URL userinfo rejected
        for bad_url in (
            "https://",
            "http://[::1",
            "http://example.com:99999",
            "https://bad host/path",
            "https://user:pass@example.test:4096",
        ):
            with self.subTest(bad_url=bad_url):
                self.rejected(
                    manifest(
                        op(
                            ["providerInstances", "opencode"],
                            {"driver": "opencode", "config": {"serverUrl": bad_url}},
                            strategy="recordEntry",
                        )
                    ),
                    "serverUrl",
                )
        valid = {
            "binaryPath": "codex",
            "commandArgs": ["--flag"],
            "launchArgs": "--flag",
            "serverUrl": "https://example.test",
            "apiEndpoint": "",
            "autoCompactWindow": None,
            "customModels": [
                "alpha",
                {"slug": "beta", "name": "Beta", "capabilities": {}},
            ],
        }
        self.run_manifest(
            manifest(
                op(
                    ["providerInstances", "codex"],
                    {"driver": "codex", "config": valid},
                    strategy="leaves",
                )
            )
        )

    def test_provider_instance_shape(self):
        for key, value in [
            ("driver", ""),
            ("enabled", "false"),
            ("displayName", 1),
            ("config", []),
            ("environment", {}),
            ("environment", [{"name": "N", "value": "v", "sensitive": 1}]),
        ]:
            self.rejected(
                manifest(
                    op("providerInstances", {"x": {"driver": "codex", key: value}})
                ),
                key,
            )
        for instance in ("codex", "work"):
            self.rejected(
                manifest(
                    op(["providerInstances", instance], {}, strategy="recordEntry")
                ),
                "driver",
            )
        self.rejected(
            manifest(
                op(["providerInstances", "work", "config"], {}, strategy="atomic")
            ),
            "driver",
        )
        self.rejected(
            manifest(
                op(
                    ["providerInstances", "codex"],
                    {"driver": "codex", "config": {"binaryPath": 42}},
                    strategy="leaves",
                )
            ),
            "config.binaryPath",
        )

    def test_model_references_and_disabled_external_instance(self):
        selection = op("defaultModelSelection", MODEL)
        self.rejected(manifest(selection), "undeclared", "codex")
        external = {**selection, "allowExternalInstance": True}
        self.run_manifest(manifest(external))
        for disabled in (
            {"driver": "codex", "enabled": False},
            {"driver": "codex", "config": {"enabled": False}},
        ):
            provider = op(["providerInstances", "codex"], disabled, strategy="leaves")
            for candidate in (selection, external):
                self.rejected(manifest(candidate, provider), "disabled", "codex")
        # S6: driver disabled by default (cursor) requires explicit enabled=true;
        # acpRegistry is enabled by default; legacy grok is always disabled even with enabled=true.
        cursor_sel = op("defaultModelSelection", {"instanceId": "cursor", "model": "grok-1"})
        cursor_implicit = op(["providerInstances", "cursor"], {"driver": "cursor"}, strategy="recordEntry")
        self.rejected(manifest(cursor_sel, cursor_implicit), "disabled", "cursor")
        cursor_explicit = op(
            ["providerInstances", "cursor"],
            {"driver": "cursor", "enabled": True},
            strategy="recordEntry",
        )
        self.run_manifest(manifest(cursor_sel, cursor_explicit))
        acp_sel = op("defaultModelSelection", {"instanceId": "acp", "model": "agent-1"})
        acp_inst = op(["providerInstances", "acp"], {"driver": "acpRegistry"}, strategy="recordEntry")
        self.run_manifest(manifest(acp_sel, acp_inst))
        grok_sel = op("defaultModelSelection", {"instanceId": "legacy", "model": "grok-1"})
        grok_inst = op(
            ["providerInstances", "legacy"],
            {"driver": "grok", "enabled": True},
            strategy="recordEntry",
        )
        self.rejected(manifest(grok_sel, grok_inst), "disabled", "legacy")
        generator = op(["textGenerators", "codex"], {"enabled": True})
        self.run_manifest(manifest(selection, generator))
        self.rejected(
            manifest(op("reviewGuideModelSelection", MODEL), generator), "undeclared"
        )
        self.run_manifest(manifest(op("fallbackModelSelection", None)))

    def test_model_shape_and_nested_selections(self):
        for path, value in [
            ("defaultModelSelection", MODEL),
            ("outer", {"futureModelSelection": MODEL}),
        ]:
            self.rejected(manifest(op(path, value, strategy="leaves")), "atomic")
        self.rejected(
            manifest(op(["defaultModelSelection", "instanceId"], "codex")), "atomic"
        )
        for bad in [
            [],
            {"model": "x"},
            {**MODEL, "other": 1},
            {**MODEL, "instanceId": ""},
            {**MODEL, "options": None},
            {**MODEL, "options": [{"id": "x", "value": None}]},
            {**MODEL, "options": [{"id": "x", "value": 1, "extra": 0}]},
        ]:
            self.rejected(
                manifest(op("defaultModelSelection", bad, allowExternalInstance=True)),
                "defaultModelSelection",
            )
        self.rejected(
            manifest(
                op("defaultModelSelection", {**MODEL, "options": MODEL["options"] * 2})
            ),
            "duplicate option",
        )
        self.rejected(
            manifest(op("wrapper", {"futureModelSelection": MODEL})), "undeclared"
        )

    def test_secret_fields_are_never_sent_or_printed(self):
        marker = "must-not-appear-in-diagnostics"
        entry = {"name": "TOKEN", "sensitive": True, "value": marker}
        cases = [
            op(["cloudSpeechCredentials", "openai"], marker),
            op("cloudSpeechCredentials", {"openai": marker}, target="desktopSettings"),
            op(["providerInstances", "work", "config", "serverPassword"], marker),
            op(["providerInstances", "work", "config", "apiKey"], marker),
            op("providerInstances", {"work": {"environment": [entry]}}),
            op(["mcpServers", "work"], {"transport": {"headers": [entry]}}),
            op(["mcpServers", "work"], {"transport": {"env": [entry]}}),
            op(
                ["mcpServers", "work", "transport", "oauth", "clientSecret"],
                {"value": marker},
            ),
            op("textGenerators", {"work": {"apiKey": marker}}),
            op(["usageLimitSources", "work", "managementKey"], marker),
            op("easDeviceHosts", [{"id": "mac", "accessToken": marker}]),
            op("simlockDeviceHosts", [{"agentToken": marker}]),
            op(["sourceControlHosts", "github"], {"token": marker}),
            op(["sourceControlHosts", "bitbucket"], {"apiToken": marker}),
            op(["sourceControlHosts", "github", "signIns", "github.com"], marker),
            op(["providerInstances", "opencode", "config", "serverUrl"], f" https://u:{marker}@example.test"),
            op(
                ["mcpServers", "work"],
                {
                    "transport": {
                        "type": "http",
                        "url": "https://example.test/mcp",
                        "headers": [
                            {"name": "Authorization ", "sensitive": False, "value": f"Bearer {marker}"}
                        ],
                    }
                },
            ),
            op(
                ["mcpServers", "shorthand"],
                {
                    "url": "https://example.test/mcp",
                    "headers": {"Authorization": f"Bearer {marker}"},
                },
            ),
        ]
        for operation in cases:
            with self.subTest(path=operation["path"]):
                error = self.rejected(
                    manifest(operation), "plaintext secret", operation["source"]
                )
                self.assertNotIn(marker, error)
        self.assertFalse(self.calls.exists())
        clean = self.compiled(
            manifest(
                op(["cloudSpeechCredentials", "openai"], ""),
                op(
                    ["providerInstances", "codex"],
                    {
                        "driver": "codex",
                        "environment": [
                            {**entry, "value": ""},
                            {"name": "LANG", "value": "C"},
                        ],
                    },
                    strategy="recordEntry",
                ),
            )
        )
        self.assertEqual(clean["operations"][0]["expectedPersistedForms"], ["", ABSENT])
        self.assertEqual(self.compiled(clean), clean)

    def test_targets_and_contract(self):
        self.rejected(manifest(schemaVersion=True), "schemaVersion")
        self.rejected(manifest(targets={}), "targets")
        spec = manifest()["targets"]["serverSettings"]
        self.rejected(manifest(targets={"bad.name": spec}), "target ID")
        for field, value in [
            ("format", "json-array"),
            ("permissions", "600"),
            ("dirPermissions", "8888"),
            ("relativePath", "/abs"),
            ("relativePath", "../escape"),
            ("relativePath", "dir/../x"),
            ("relativePath", "a\\b"),
            ("relativePath", "a//b"),
            ("relativePath", "a/./b"),
        ]:
            with self.subTest(value=value):
                self.rejected(
                    manifest(targets={"serverSettings": {**spec, field: value}}),
                    "targets.",
                )
        for path in ("serverSettings", "serverSettings/child"):
            self.rejected(
                manifest(
                    targets={
                        "serverSettings": spec,
                        "second": {**spec, "relativePath": path},
                    }
                ),
                "collides",
            )
        self.rejected(
            manifest(op("a", True), op("b", False, id="op-a")), "duplicate operation"
        )
        self.rejected(manifest(op("x", True, target="themes")), "theme-files")
        self.rejected(manifest(op("x", True, target="unknown")), "unknown target")
        self.rejected(manifest(op("x", {"items": [ABSENT]})), "sentinel")
        self.rejected(
            manifest(op("x", False, mode="seedOnce", retire="removeKey")), "seedOnce"
        )
        for operation in [
            op([], True),
            op(["x", ""], True),
            op("x", True, strategy="unknown"),
            op("x", True, mode="unknown"),
            op("x", True, retire="removeEntryIfOwned"),
            op("x", {}, strategy="leaves"),
            op("x", {}, strategy="recordEntry"),
            op(["x", "y"], [], strategy="recordEntry"),
            op("x", {}, strategy="setMembers"),
            op("x", [{"x": 1, "y": 2}, {"y": 2, "x": 1}], strategy="setMembers"),
            op("x", [], strategy="keybindingRules"),
            op("x", [], target="keybindings"),
            op([], [], target="keybindings", retire="removeKey"),
        ]:
            with self.subTest(operation=operation):
                self.rejected(manifest(operation))
        self.run_manifest(
            manifest(
                op(
                    "futureKey",
                    [True, 1],
                    strategy="setMembers",
                    retire="removeOwnedMembers",
                ),
                op("otherKey", True, mode="seedOnce"),
            )
        )

    def test_migrations(self):
        base = {"id": "m", "version": 1, "target": "serverSettings"}
        migrations = [
            {
                **base,
                "kind": "importLegacySeedLedger",
                "params": {"legacyRelativePath": ".legacy", "deleteAfterImport": False},
            },
            {
                **base,
                "version": 2,
                "kind": "removeKey",
                "params": {"path": ["x"], "onlyIfValueEquals": None},
            },
            {
                **base,
                "version": 3,
                "kind": "removeRecordEntry",
                "params": {"path": ["x", "y"]},
            },
        ]
        self.assertEqual(
            self.compiled(manifest(migrations=migrations), "--schema", SCHEMA)[
                "migrations"
            ],
            migrations,
        )
        self.rejected(manifest(migrations=migrations * 2), "duplicate migration")
        for bad in [
            {**migrations[0], "params": {"legacyRelativePath": "../unsafe"}},
            {**migrations[0], "target": "themes"},
            {
                **migrations[0],
                "params": {"legacyRelativePath": ".ledger", "deleteAfterImport": 1},
            },
            {**migrations[1], "params": {"path": ["x"], "extra": 1}},
            {**migrations[1], "target": "keybindings"},
            {**migrations[1], "target": "unlisted"},
            {**migrations[1], "version": True},
            {**migrations[1], "kind": "unknown"},
            {**migrations[2], "params": {"path": ["short"]}},
        ]:
            self.rejected(manifest(migrations=[bad]), "migrations[0]")

    def test_ui_known_and_future_keys(self):
        for target, pairs in {
            "desktopSettings": [
                ("confirmQuit", 1),
                ("autoUpdate", 1),
                ("launchAtLogin", "yes"),
                ("hardwareAcceleration", None),
                ("updateChannel", True),
            ],
            "clientSettings": [
                ("confirmThreadDelete", 1),
                ("confirmQuit", True),
                ("glassOpacity", True),
                ("fontSizeTerminal", "12"),
                ("timestampFormat", "12"),
                ("sendShortcut", "tab"),
                ("diffLayout", "other"),
                ("followUpBehavior", False),
            ],
        }.items():
            for key, value in pairs:
                self.rejected(manifest(op(key, value, target=target)), key)
        self.run_manifest(
            manifest(
                op("future", {}, target="desktopSettings"),
                op(
                    "future",
                    {"other": True},
                    target="clientSettings",
                    id="client.future",
                    strategy="leaves",
                ),
                op("sendShortcut", "mod-enter-multiline", target="clientSettings"),
                op("fontSizeTerminal", 14.5, target="clientSettings"),
                op("confirmQuit", "hold", target="desktopSettings"),
            )
        )
        self.assertFalse(self.calls.exists())

    def test_keybindings(self):
        rule = {"key": "mod+k", "command": "palette.open", "when": "editor"}
        self.run_manifest(manifest(binding([rule], retire="removeOwnedMembers")))
        for invalid in [
            [rule, dict(reversed(list(rule.items())))],
            [
                {"key": "mod+shift+p", "command": "commandPalette.toggle", "when": "editor  &&  !modal"},
                {"key": "Shift+Mod+P", "command": "commandPalette.toggle", "when": "editor && !modal"},
            ],
            [
                {"key": "Esc", "command": "modal.close", "when": "modalOpen"},
                {"key": "Escape", "command": "modal.close", "when": "modalOpen"},
            ],
            [{"key": "a"}],
            [{"command": "b"}],
            [{**rule, "when": ""}],
            [{**rule, "extra": "no"}],
            [{**rule, "key": str(i)} for i in range(257)],
        ]:
            self.rejected(manifest(binding(invalid)), "keybindings")
        self.rejected(manifest(op([], [{"key": "x"}], target="keybindings")), "command")

    def theme(self, data):
        file = self.root / "theme.json"
        file.write_bytes(data)
        return {
            "sourcePath": str(file),
            "contentHash": "sha256:" + hashlib.sha256(data).hexdigest(),
        }

    def test_theme_contents_hash_and_size(self):
        base = {"name": "Night", "appearance": "dark"}
        for colors in (
            {"canvas": "white", "accent": "blue"},
            {"colors": {"text": "#000"}},
        ):
            spec = self.theme(json.dumps({**base, **colors}).encode())
            self.run_manifest(manifest(themes={"night": spec}), "--check-theme-files")
        self.rejected(
            manifest(themes={"night": {**spec, "contentHash": "0" * 64}}),
            "hash mismatch",
        )
        self.rejected(manifest(themes={"night": self.theme(b"{")}), "invalid JSON")
        for bad in [
            base,
            {**base, "colors": {}},
            {**base, "appearance": "system"},
            {**base, "name": ""},
        ]:
            self.rejected(
                manifest(themes={"night": self.theme(json.dumps(bad).encode())}),
                "themes.night",
            )
        spec = self.theme(
            json.dumps({**base, "colors": {"x": "y"}}).encode() + b" " * (1024 * 1024)
        )
        self.rejected(manifest(themes={"first": spec, "second": spec}), "2 MiB")

    def test_reserved_and_missing_themes(self):
        missing = {
            "sourcePath": str(self.root / "not-present.json"),
            "contentHash": "0" * 64,
        }
        for name in (
            "system",
            "light",
            "dark",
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
            "t3-code",
        ):
            self.rejected(manifest(themes={name: missing}), "reserved theme ID")
        self.rejected(manifest(themes={"Not.Valid": missing}), "invalid theme ID")
        self.rejected(manifest(themes={str(i): missing for i in range(33)}), "32")
        self.rejected(
            manifest(themes={"test": {**missing, "sourcePath": "relative"}}), "absolute"
        )
        self.rejected(
            manifest(themes={"test": {**missing, "contentHash": "bad"}}), "contentHash"
        )
        self.run_manifest(manifest(themes={"test": missing}))
        self.rejected(
            manifest(themes={"test": missing}), "missing", args=["--check-theme-files"]
        )

    def test_schema_is_applied_to_raw_and_compiled_documents(self):
        for raw in (True, False):
            schema = json.loads(SCHEMA.read_text())
            rule = schema["$defs"]["rawManifest"] if raw else schema
            rule["required"].append("newRequiredKey")
            path = self.root / "schema.json"
            path.write_text(json.dumps(schema))
            self.rejected(
                manifest(),
                "raw manifest" if raw else "compiled manifest",
                args=["--schema", path],
            )


@unittest.skipUnless(LIVE_BIN, "set ICED_T3_BIN to test the pinned T3 runtime")
class LiveOracleTests(OracleCLI):
    def setUp(self):
        super().setUp()
        self.binary = LIVE_BIN

    def test_live_introspection_and_compilation(self):
        self.cli("introspect", "--output", self.info)
        info = json.loads(self.info.read_text())
        self.assertEqual(info["settingCount"], len(info["defaults"]))
        self.assertEqual(
            info["defaults"]["providerModelPreferences"],
            {"hasDefault": True, "value": None},
        )
        self.assertEqual(
            info["defaults"]["backgroundActivity.baseProfile"], {"hasDefault": False}
        )
        model = {
            k: info["defaults"]["textGenerationModelSelection." + k]["value"]
            for k in ("instanceId", "model", "options")
        }
        result = self.compiled(
            manifest(
                op("automaticGitFetchInterval", 30000),
                op(
                    "storageCleanup",
                    {"logsAfterDays": 14, "worktreeOnMerge": False},
                    strategy="leaves",
                ),
                op(
                    ["sourceControlHosts", "github.com"],
                    {"provider": "github"},
                    strategy="recordEntry",
                ),
                op(
                    ["providerModelPreferences", "codex"],
                    {"modelOrder": [], "hiddenModels": ["gpt-old"]},
                    strategy="recordEntry",
                ),
                op(
                    ["providerModelPreferences", "claudeWork"],
                    {"modelOrder": ["opus"], "hiddenModels": []},
                    strategy="recordEntry",
                ),
                op(
                    ["providerInstances", "codex"],
                    {"driver": "codex", "config": {"binaryPath": "/bin/codex"}},
                    strategy="leaves",
                ),
                op("textGenerationModelSelection", model),
            ),
            "--introspection",
            self.info,
            "--schema",
            SCHEMA,
        )
        self.assertEqual(result["runtimeVersion"], info["runtimeVersion"])
        self.assertEqual(
            result["operations"][0]["expectedPersistedForms"], [30000, ABSENT]
        )
        self.assertEqual(
            result["operations"][1]["leafUnits"][1]["expectedPersistedForms"],
            [False, ABSENT],
        )
        self.assertEqual(
            result["operations"][-1]["expectedPersistedForms"], [model, ABSENT]
        )

    def test_live_provider_preferences_whole_object(self):
        self.cli("introspect", "--output", self.info)
        for value in (None, {}, {"codex": {"hiddenModels": [], "modelOrder": ["a"]}}):
            with self.subTest(value=value):
                self.compiled(
                    manifest(op("providerModelPreferences", value)),
                    "--introspection",
                    self.info,
                )

    def test_live_provider_preference_entries_checked_as_one_record(self):
        self.cli("introspect", "--output", self.info)
        error = self.rejected(
            manifest(
                op(
                    ["providerModelPreferences", "codex"],
                    {"hiddenModels": [], "modelOrder": []},
                    strategy="recordEntry",
                    source="nix.codex",
                ),
                op(
                    ["providerModelPreferences", "work"],
                    {"hiddenModels": [], "modelOrder": ["gpt"]},
                    strategy="recordEntry",
                    source="nix.work",
                ),
                op("automaticGitFetchInterval", "bad", source="nix.fetch"),
            ),
            "nix.fetch",
            "wrong type",
            args=("--introspection", self.info),
        )
        self.assertNotIn("nix.codex", error)
        self.assertNotIn("can be empty", error)

    def test_live_auto_compact_window_string(self):
        self.cli("introspect", "--output", self.info)
        for value in ("", "200000", 200000):
            with self.subTest(value=value):
                self.compiled(
                    manifest(
                        op(
                            ["providerInstances", "claudeAgent"],
                            {
                                "driver": "claudeAgent",
                                "config": {"autoCompactWindow": value},
                            },
                            strategy="recordEntry",
                        )
                    ),
                    "--introspection",
                    self.info,
                )

    def test_live_failure_attribution(self):
        error = self.rejected(
            manifest(
                op("automaticGitFetchInterval", "bad", source="nix.fetch"),
                op("codexAccountUsageEnabled", False, source="nix.obsolete"),
                op(["storageCleanup", "worktreeAfterDays"], 30),
            ),
            "automaticGitFetchInterval",
            "codexAccountUsageEnabled",
            "nix.fetch",
            "nix.obsolete",
            "ManagedPolicyFileError",
            "wrong type",
            "not a setting",
        )
        self.assertNotIn("storageCleanup", error)
        self.assertNotIn("file://", error)
        # S5 live: retired key that t3 policy check silently ignores is still rejected
        self.rejected(
            manifest(op("linkedEnvironmentsEnabled", True, source="nix.linked")),
            "linkedEnvironmentsEnabled",
            "nix.linked",
            "not present in t3 policy settings",
        )


if __name__ == "__main__":
    unittest.main()
