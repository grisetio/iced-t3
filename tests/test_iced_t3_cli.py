"""Zero-dependency suite for the unified ``iced-t3`` CLI (``cli/``).

Covers ``settings`` (ownership, defaults, filters, input resolution),
``freeze`` (secret scrubbing, ledger-aware divergence, grouping, file safety,
Nix rendering verified with ``nix-instantiate``), and the ``diff`` / ``adopt``
delegation to the reconciler.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import scrub as scrub_module  # noqa: E402
from cli.main import main  # noqa: E402
from cli.nix_format import NixFormatError, nix_attr_name, nix_string, nix_value  # noqa: E402
from cli.scrub import Scrubber  # noqa: E402
from reconciler.canonical import ABSENT_JSON, json_equal  # noqa: E402
from reconciler.commit import JOURNAL_FILENAME  # noqa: E402
from reconciler.errors import EXIT_CONFLICT, EXIT_SECURITY  # noqa: E402
from reconciler.reconcile import apply_manifest, diff_manifest  # noqa: E402

RUNTIME = "0.1.16"
SERVER = "serverSettings"
DESKTOP = "desktopSettings"
CLIENT = "clientSettings"
KEYS = "keybindings"
NIX = shutil.which("nix-instantiate")
SENTINEL = "SENTINEL"

TARGETS = {
    SERVER: {"relativePath": "settings.json", "format": "json-object", "permissions": "0600"},
    DESKTOP: {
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
}


def d(value: Any) -> dict[str, Any]:
    return {"hasDefault": True, "value": value}


NO_DEFAULT = {"hasDefault": False}
DEFAULTS: dict[str, dict[str, Any]] = {
    "automaticGitFetchInterval": d(30000),
    "autoResumeLimitedThreads": d(False),
    "branchNamePrefix": d("t3"),
    "cloudSpeechCredentials.openai": d(""),
    "defaultAppearanceSetAt": d(""),
    "defaultModelSelection": d(None),
    "defaultThemeSetAt": d(""),
    "deviceOnboardingCompleted": d(False),
    "disabledSkills": d([]),
    "dismissedMcpSignIns": d([]),
    "easDeviceHosts": d([]),
    "githubStarPromptDismissed": d(False),
    "idleCompaction": NO_DEFAULT,
    "mcpServers": d({}),
    "offeredSourceControlProviders": d({}),
    "previousWorktreesDirectories": d([]),
    "projectSettingsFolded": d(False),
    "providerDisplayNamesMigrated": d(False),
    "providerInstances": d({}),
    "providerModelPreferences": d(None),
    "secretProviders": d({}),
    "sidebarAutoSettleAfterDays": d(7),
    "simlockDeviceHosts": d([]),
    "sourceControlHosts": d({}),
    "sourceControlHosts.github.com": d(None),  # synthetic: must not match a dotted record ID
    "storageCleanup.logsAfterDays": d(None),
    "storageCleanup.worktreeKeepWhen": d("uncommitted-changes"),
    "storageCleanup.worktreeOnMerge": d(False),
    "storageCleanup.worktreeUnchanged": d(False),
    "textGenerationModelSelection.instanceId": d("codex"),
    "textGenerationModelSelection.model": d("gpt-6-luna"),
    "textGenerationModelSelection.options": d([{"id": "reasoningEffort", "value": "low"}]),
    "textGenerators": d({}),
    "usageLimitSources": d({}),
    "usageModelFilter": NO_DEFAULT,
}
TEXTGEN_DEFAULT = {
    "instanceId": "codex",
    "model": "gpt-6-luna",
    "options": [{"id": "reasoningEffort", "value": "low"}],
}
DEFAULT_RETIRE = {
    "atomic": "removeKey",
    "leaves": "removeKey",
    "recordEntry": "removeEntryIfOwned",
    "setMembers": "removeOwnedMembers",
    "keybindingRules": "removeOwnedMembers",
}


def default_of(path: list[str]) -> tuple[bool, Any]:
    entry = DEFAULTS.get(".".join(path))
    if entry is None or not entry["hasDefault"]:
        return False, None
    return True, entry["value"]


def persisted_forms(target: str, path: list[str], value: Any) -> list[Any]:
    """Mimic ``t3-oracle compile`` for the fixtures used here."""
    forms = [copy.deepcopy(value)]
    if target == SERVER:
        found, default = default_of(path)
        if found and json_equal(default, value):
            forms.append(dict(ABSENT_JSON))
    return forms


def op(
    op_id: str,
    path: list[str],
    value: Any,
    *,
    target: str = SERVER,
    mode: str = "default",
    strategy: str = "atomic",
    source: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": op_id,
        "target": target,
        "path": list(path),
        "mode": mode,
        "strategy": strategy,
        "value": copy.deepcopy(value),
        "expectedPersistedForms": persisted_forms(target, path, value),
        "retire": "none" if mode == "seedOnce" else DEFAULT_RETIRE[strategy],
        "source": source or f"programs.t3.{op_id}",
    }
    if strategy == "leaves":
        units = []

        def walk(current: list[str], node: Any) -> None:
            if isinstance(node, dict) and node:
                for key in sorted(node):
                    walk([*current, key], node[key])
            else:
                units.append(
                    {
                        "path": current,
                        "value": node,
                        "expectedPersistedForms": persisted_forms(target, current, node),
                    }
                )

        walk(list(path), value)
        result["leafUnits"] = units
    return result


def manifest(operations: list[dict], *, runtime: str = RUNTIME) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "runtimeVersion": runtime,
        "targets": copy.deepcopy(TARGETS),
        "operations": operations,
        "themes": {},
        "migrations": [],
        "defaults": copy.deepcopy(DEFAULTS),
    }


def base_operations() -> list[dict]:
    return [
        op("server.automaticGitFetchInterval", ["automaticGitFetchInterval"], 60000),
        op("server.branchNamePrefix", ["branchNamePrefix"], "kg", mode="enforce"),
        op(
            "server.sidebarAutoSettleAfterDays", ["sidebarAutoSettleAfterDays"], 14, mode="seedOnce"
        ),
        op(
            "server.providerInstances.codex",
            ["providerInstances", "codex"],
            {"driver": "codex", "enabled": True},
            mode="enforce",
            strategy="recordEntry",
        ),
        op(
            "server.providerInstances.claudeAgent",
            ["providerInstances", "claudeAgent"],
            {"driver": "claudeAgent", "enabled": True},
            strategy="recordEntry",
        ),
        op(
            "server.textGenerationModelSelection",
            ["textGenerationModelSelection"],
            {"instanceId": "codex", "model": "gpt-6-luna"},
        ),
        op(
            "server.storageCleanup",
            ["storageCleanup"],
            {"logsAfterDays": 14, "worktreeOnMerge": True},
            strategy="leaves",
            source="programs.t3.settings.leaves.storageCleanup",
        ),
        op(
            "server.sourceControlHosts.github",
            ["sourceControlHosts", "github.com"],
            {"kind": "github"},
            strategy="recordEntry",
        ),
        op(
            "server.usageLimitSources.a",
            ["usageLimitSources", "a"],
            {"kind": "a"},
            mode="enforce",
            strategy="recordEntry",
        ),
        op(
            "server.usageLimitSources.b",
            ["usageLimitSources", "b"],
            {"kind": "b"},
            mode="enforce",
            strategy="recordEntry",
        ),
        op(
            "server.disabledSkills",
            ["disabledSkills"],
            ["a-skill", {"a": 2, "b": 1}],
            strategy="setMembers",
        ),
        op("desktop.confirmQuit", ["confirmQuit"], False, target=DESKTOP),
        op("client.timestampFormat", ["timestampFormat"], "24-hour", target=CLIENT),
        op(
            "keybindings.rules",
            [],
            [
                {"key": "mod+k mod+s", "command": "save"},
                {"key": "mod+space", "command": "palette.open"},
            ],
            target=KEYS,
            strategy="keybindingRules",
            source="programs.t3.keybindings.default",
        ),
    ]


def introspection(runtime: str = RUNTIME) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "runtimeVersion": runtime,
        "settingCount": len(DEFAULTS),
        "defaults": copy.deepcopy(DEFAULTS),
    }


def run_cli(argv: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Run ``main`` in-process with a clean ``ICED_T3_*`` environment."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("ICED_T3_")}
    clean.update(env or {})
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, clean, clear=True):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


def nix_eval(test: unittest.TestCase, text: str) -> Any:
    """Parse and strictly evaluate Nix text; return the JSON value."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "frozen.nix"
        path.write_text(text, encoding="utf-8")
        parsed = subprocess.run(
            [NIX, "--parse", str(path)], capture_output=True, text=True, check=False
        )
        test.assertEqual(parsed.returncode, 0, parsed.stderr)
        evaluated = subprocess.run(
            [NIX, "--eval", "--strict", "--json", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        test.assertEqual(evaluated.returncode, 0, evaluated.stderr)
        return json.loads(evaluated.stdout)


def strict_equal(a: Any, b: Any) -> bool:
    """JSON equality where bools, ints, and floats stay distinct types."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, float) and isinstance(b, float) and a == b
    if isinstance(a, dict):
        return (
            isinstance(b, dict)
            and a.keys() == b.keys()
            and all(strict_equal(a[k], b[k]) for k in a)
        )
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(map(strict_equal, a, b))
    return type(a) is type(b) and a == b


class Fixture(unittest.TestCase):
    """A throwaway profile, manifest, and introspection per test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state"
        self.manifest_path = self.tmp / "manifest.json"
        self.intro_path = self.tmp / "introspection.json"
        self.intro_path.write_text(json.dumps(introspection()))

    def write_manifest(self, operations: list[dict] | None = None, **kwargs: Any) -> dict:
        data = manifest(base_operations() if operations is None else operations, **kwargs)
        self.manifest_path.write_text(json.dumps(data))
        return data

    def apply(self) -> None:
        apply_manifest(self.state, self.manifest_path)

    def read(self, rel: str) -> Any:
        return json.loads((self.state / rel).read_text())

    def write(self, rel: str, value: Any) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / rel).write_text(json.dumps(value))

    def edit(self, rel: str, change) -> None:
        doc = self.read(rel)
        change(doc)
        self.write(rel, doc)

    def freeze(self, *args: str, manifest: bool = True) -> tuple[int, str, str]:
        argv = ["freeze", "--state-dir", str(self.state)]
        argv += (
            ["--manifest", str(self.manifest_path)]
            if manifest
            else ["--introspection", str(self.intro_path)]
        )
        return run_cli([*argv, *args])

    def freeze_json(self, *args: str, manifest: bool = True) -> dict[str, Any]:
        code, out, err = self.freeze("--format", "json", *args, manifest=manifest)
        self.assertEqual(code, 0, err)
        return json.loads(out)


def paths(entries: list[dict], target: str = SERVER) -> list[list[str]]:
    return [entry["path"] for entry in entries if entry["target"] == target]


def entry_for(entries: list[dict], path: list[str], target: str = SERVER) -> dict:
    matches = [e for e in entries if e["target"] == target and e["path"] == path]
    if len(matches) != 1:
        raise AssertionError(f"expected one entry for {path}, found {len(matches)}")
    return matches[0]


# ---------------------------------------------------------------------------
# settings


class SettingsTests(Fixture):
    def settings_json(self, *args: str, env: dict[str, str] | None = None) -> dict:
        code, out, err = run_cli(["settings", "--json", *args], env)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def by_name(self, doc: dict) -> dict[str, dict]:
        return {row["name"]: row for row in doc["settings"]}

    def test_lists_every_setting_with_defaults(self) -> None:
        self.write_manifest()
        doc = self.settings_json(
            "--manifest", str(self.manifest_path), "--introspection", str(self.intro_path)
        )
        self.assertEqual(doc["runtimeVersion"], RUNTIME)
        self.assertEqual(doc["settingCount"], len(DEFAULTS))
        self.assertEqual(doc["matchedCount"], len(DEFAULTS))
        names = [row["name"] for row in doc["settings"]]
        self.assertEqual(names, sorted(DEFAULTS))
        rows = self.by_name(doc)
        self.assertEqual(rows["idleCompaction"]["hasDefault"], False)
        self.assertNotIn("default", rows["idleCompaction"])
        self.assertIs(rows["defaultModelSelection"]["hasDefault"], True)
        self.assertIn("default", rows["defaultModelSelection"])
        self.assertIsNone(rows["defaultModelSelection"]["default"])
        self.assertEqual(rows["automaticGitFetchInterval"]["default"], 30000)
        for row in doc["settings"]:
            self.assertEqual(
                set(row) - {"default"},
                {"name", "hasDefault", "ownership", "modes", "operationIds", "sources"},
            )

    def test_ownership_modes(self) -> None:
        self.write_manifest()
        rows = self.by_name(self.settings_json("--manifest", str(self.manifest_path)))

        def check(name: str, ownership: str, ids: list[str]) -> None:
            self.assertEqual(rows[name]["ownership"], ownership, name)
            self.assertEqual(rows[name]["operationIds"], sorted(ids), name)

        check("automaticGitFetchInterval", "default", ["server.automaticGitFetchInterval"])
        check("branchNamePrefix", "enforce", ["server.branchNamePrefix"])
        check("sidebarAutoSettleAfterDays", "seedOnce", ["server.sidebarAutoSettleAfterDays"])
        # Children with different modes, and children sharing one mode.
        check(
            "providerInstances",
            "mixed",
            ["server.providerInstances.claudeAgent", "server.providerInstances.codex"],
        )
        self.assertEqual(rows["providerInstances"]["modes"], ["default", "enforce"])
        check(
            "usageLimitSources",
            "enforce",
            ["server.usageLimitSources.a", "server.usageLimitSources.b"],
        )
        # An atomic ancestor owns dotted children.
        for child in ("instanceId", "model", "options"):
            check(
                f"textGenerationModelSelection.{child}",
                "default",
                ["server.textGenerationModelSelection"],
            )
        # A leaves operation owns only its expanded leaf units.
        check("storageCleanup.logsAfterDays", "default", ["server.storageCleanup"])
        check("storageCleanup.worktreeOnMerge", "default", ["server.storageCleanup"])
        check("storageCleanup.worktreeKeepWhen", "unmanaged", [])
        # A dotted record ID is one segment: the record root is owned, but the
        # unrelated three-segment name "sourceControlHosts.github.com" is not.
        check("sourceControlHosts", "default", ["server.sourceControlHosts.github"])
        check("sourceControlHosts.github.com", "unmanaged", [])
        check("mcpServers", "unmanaged", [])
        check("idleCompaction", "unmanaged", [])
        self.assertEqual(
            rows["storageCleanup.logsAfterDays"]["sources"],
            ["programs.t3.settings.leaves.storageCleanup"],
        )

    def test_leaf_units_match_exactly(self) -> None:
        ops = [
            op(
                "server.textGen",
                ["textGenerationModelSelection"],
                {"model": "m"},
                strategy="leaves",
            )
        ]
        # ModelSelection keys must stay atomic in real manifests; this only
        # checks that leaf matching follows leafUnits paths.
        self.write_manifest(ops)
        rows = self.by_name(self.settings_json("--manifest", str(self.manifest_path)))
        self.assertEqual(rows["textGenerationModelSelection.model"]["ownership"], "default")
        self.assertEqual(rows["textGenerationModelSelection.instanceId"]["ownership"], "unmanaged")

    def test_filters(self) -> None:
        self.write_manifest()
        base = ["--manifest", str(self.manifest_path)]
        glob = self.by_name(self.settings_json("*Model*", *base))
        self.assertEqual(
            sorted(glob),
            sorted(name for name in DEFAULTS if "model" in name.lower()),
        )
        anchored = self.by_name(self.settings_json("default*", *base))
        self.assertEqual(
            sorted(anchored),
            ["defaultAppearanceSetAt", "defaultModelSelection", "defaultThemeSetAt"],
        )
        for needle in ("storage", "STORAGE", "Storage"):
            doc = self.settings_json(needle, *base)
            self.assertEqual(
                [row["name"] for row in doc["settings"]],
                sorted(name for name in DEFAULTS if name.startswith("storageCleanup")),
            )
            self.assertEqual(doc["settingCount"], len(DEFAULTS))
        none = self.settings_json("NONEXISTENT", *base)
        self.assertEqual(none["matchedCount"], 0)
        self.assertEqual(none["settings"], [])
        code, out, _ = run_cli(["settings", "NONEXISTENT", *base])
        self.assertEqual(code, 0)
        self.assertIn("No settings match", out)

    def test_table_output(self) -> None:
        self.write_manifest()
        code, out, err = run_cli(["settings", "--manifest", str(self.manifest_path), "storage"])
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertIn(f"T3 {RUNTIME}: 4 of {len(DEFAULTS)} settings shown", lines[0])
        self.assertIn("default 2", lines[0])
        self.assertIn("unmanaged 2", lines[0])
        header = lines[1]
        self.assertTrue(header.startswith("SETTING"))
        owner_col, default_col = header.index("OWNERSHIP"), header.index("DEFAULT")
        rows = lines[2:]
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertNotEqual(row[owner_col], " ")
            self.assertEqual(row[owner_col - 1], " ")
            self.assertNotEqual(row[default_col], " ")
        self.assertIn('"uncommitted-changes"', out)
        self.assertIn("null", out)
        code, out, _ = run_cli(["settings", "--manifest", str(self.manifest_path), "idle"])
        self.assertIn("(no default)", out)

    def test_runtime_version_mismatch(self) -> None:
        self.write_manifest()
        self.intro_path.write_text(json.dumps(introspection("0.1.17")))
        code, out, err = run_cli(
            [
                "settings",
                "--manifest",
                str(self.manifest_path),
                "--introspection",
                str(self.intro_path),
            ]
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("runtime version mismatch", err)
        self.assertIn("0.1.17", err)
        # Both from the wrapper environment fail the same way.
        env = {
            "ICED_T3_MANIFEST": str(self.manifest_path),
            "ICED_T3_INTROSPECTION": str(self.intro_path),
        }
        code, _, err = run_cli(["settings"], env)
        self.assertNotEqual(code, 0)
        self.assertIn("runtime version mismatch", err)

    def test_explicit_manifest_ignores_wrapper_introspection(self) -> None:
        self.write_manifest()
        self.intro_path.write_text(json.dumps(introspection("0.1.17")))
        env = {"ICED_T3_INTROSPECTION": str(self.intro_path)}
        doc = self.settings_json("--manifest", str(self.manifest_path), env=env)
        self.assertEqual(doc["runtimeVersion"], RUNTIME)
        self.assertEqual(doc["settingCount"], len(DEFAULTS))

    def test_introspection_alone_and_global_flag_positions(self) -> None:
        self.write_manifest()
        for argv in (
            ["--introspection", str(self.intro_path), "settings", "--json"],
            ["settings", "--json", f"--introspection={self.intro_path}"],
            ["settings", "--introspection", str(self.intro_path), "--json"],
        ):
            code, out, err = run_cli(argv)
            self.assertEqual(code, 0, err)
            doc = json.loads(out)
            self.assertEqual(doc["matchedCount"], len(DEFAULTS))
            self.assertTrue(all(row["ownership"] == "unmanaged" for row in doc["settings"]))
        env = {"ICED_T3_MANIFEST": str(self.manifest_path)}
        code, out, err = run_cli(["settings", "--json", "branch"], env)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["settings"][0]["ownership"], "enforce")

    def test_requires_a_defaults_source(self) -> None:
        code, out, err = run_cli(["settings"])
        self.assertNotEqual(code, 0)
        self.assertIn("--introspection or --manifest", err)
        code, _, err = run_cli(["settings", "--manifest", str(self.tmp / "missing.json")])
        self.assertNotEqual(code, 0)
        self.assertIn("compiled manifest", err)
        self.intro_path.write_text(json.dumps({"schemaVersion": 1}))
        code, _, err = run_cli(["settings", "--introspection", str(self.intro_path)])
        self.assertNotEqual(code, 0)
        self.assertIn("introspection", err)

    def test_example_manifests(self) -> None:
        for name in ("minimal-compiled.json", "full-compiled.json"):
            path = REPO_ROOT / "manifest" / "examples" / name
            code, out, err = run_cli(["settings", "--manifest", str(path)])
            self.assertEqual(code, 0, err)
            self.assertIn("SETTING", out)

    def test_usage_errors(self) -> None:
        code, _, err = run_cli(["bogus"])
        self.assertNotEqual(code, 0)
        self.assertIn("unknown command", err)
        code, out, _ = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("freeze", out)
        code, _, err = run_cli([])
        self.assertNotEqual(code, 0)
        code, _, err = run_cli(["settings", "--manifest"])
        self.assertNotEqual(code, 0)
        code, _, err = run_cli(["settings", "--manifest", "a", "--manifest", "b"])
        self.assertNotEqual(code, 0)


# ---------------------------------------------------------------------------
# freeze: secrets


def secret_profile() -> dict[str, Any]:
    """Live settings.json where every value containing SENTINEL must vanish."""
    return {
        "autoResumeLimitedThreads": True,
        "cloudSpeechCredentials": {"openai": "SENTINEL-cloud-speech"},
        "secretProviders": {"vault": {"token": "SENTINEL-secret-provider"}},
        "projectSettingsOverrides": {"/p": {"branchNamePrefix": "SENTINEL-project"}},
        "projectScriptOverrides": {"/p": [{"command": "SENTINEL-script"}]},
        "deviceOnboardingCompleted": True,
        "githubStarPromptDismissed": True,
        "dismissedMcpSignIns": ["SENTINEL-dismissed"],
        "providerDisplayNamesMigrated": True,
        "projectSettingsFolded": True,
        "defaultThemeSetAt": "SENTINEL-theme-time",
        "defaultAppearanceSetAt": "SENTINEL-appearance-time",
        "previousWorktreesDirectories": ["/SENTINEL-worktrees"],
        "offeredSourceControlProviders": {"github": "SENTINEL-offered"},
        "databaseUrl": "postgres://user:SENTINEL-pg@db.example.com/app",
        "webhookUrl": "https://hooks.example.com/x?api_key=SENTINEL-query",
        "headerNote": "Authorization: Bearer SENTINEL-header-string",
        "plainUrl": "https://example.com/docs?page=2",
        "sourceControlHosts": {
            "gitlab.example.com": {
                "kind": "gitlab",
                "token": "SENTINEL-scm-token",
                "tokens": {"main": "SENTINEL-scm-tokens"},
                "signIns": [{"user": "SENTINEL-scm-signin"}],
                "url": "https://user:SENTINEL-scm-url@gitlab.example.com",
            },
            "ghe.example.com": {"accessToken": "SENTINEL-scm-only"},
        },
        "mcpServers": {
            "fs": {
                "enabled": True,
                "transport": {
                    "type": "stdio",
                    "command": "fs-mcp",
                    "args": ["--root", "/tmp", "--api-key", "SENTINEL-mcp-arg"],
                    "env": [
                        {"name": "GITHUB_TOKEN", "value": "SENTINEL-mcp-env"},
                        {"name": "CUSTOM", "value": "SENTINEL-mcp-sensitive", "sensitive": True},
                        {"name": "DB", "value": "postgres://u:SENTINEL-mcp-envurl@h/db"},
                        {"name": "LOG_LEVEL", "value": "debug"},
                    ],
                },
            },
            "web": {
                "enabled": True,
                "transport": {
                    "type": "http",
                    "url": "https://mcp.example.com/sse",
                    "headers": {
                        "Authorization": "Bearer SENTINEL-mcp-auth",
                        "X-Api-Key": "SENTINEL-mcp-apikey",
                        "Accept": "application/json",
                    },
                    "oauth": {
                        "clientId": "public-client",
                        "clientSecret": "SENTINEL-mcp-client-secret",
                        "accessToken": "SENTINEL-mcp-access",
                        "refreshToken": "SENTINEL-mcp-refresh",
                    },
                },
            },
            "listheaders": {
                "transport": {
                    "type": "http",
                    "url": "https://h.example.com",
                    "headers": [
                        {"name": "authorization", "value": "SENTINEL-mcp-list-auth"},
                        {"name": "X-Trace", "value": "on"},
                    ],
                }
            },
            "dictenv": {
                "transport": {
                    "type": "stdio",
                    "command": "x",
                    "args": ["--token=SENTINEL-mcp-eqarg"],
                    "env": {"OPENAI_API_KEY": "SENTINEL-mcp-dictenv", "HOME": "/home/u"},
                }
            },
        },
        "easDeviceHosts": [
            {"name": "mac", "url": "https://eas.example.com", "accessToken": "SENTINEL-eas"},
            {"token": "SENTINEL-eas-only"},
        ],
        "simlockDeviceHosts": [{"name": "sim", "agentToken": "SENTINEL-simlock"}],
        "textGenerators": {
            "local": {
                "driver": "openai",
                "baseUrl": "http://localhost:1234",
                "apiKey": "SENTINEL-textgen",
                "env": [{"name": "OPENAI_API_KEY", "value": "SENTINEL-textgen-env"}],
            }
        },
        "usageLimitSources": {"anthropic": {"kind": "admin", "managementKey": "SENTINEL-usage"}},
        "providerInstances": {
            "claudeX": {
                "driver": "claudeAgent",
                "enabled": True,
                "config": {
                    "apiKey": "SENTINEL-provider-apikey",
                    "serverPassword": "SENTINEL-provider-password",
                    "launchArgs": "--model x --token SENTINEL-provider-launch",
                    "binaryPath": "/bin/claude",
                },
                "environment": [{"name": "ANTHROPIC_API_KEY", "value": "SENTINEL-provider-env"}],
                "oauth": {"state": "SENTINEL-provider-oauth"},
                "session": {"id": "SENTINEL-provider-session"},
                "credentials": {"a": "SENTINEL-provider-credentials"},
                "cookies": ["SENTINEL-provider-cookie"],
                "accountEmail": "SENTINEL-provider@example.com",
                "signedIn": True,
            },
            "nodriver": {"enabled": True, "config": {"homePath": "/SENTINEL-nodriver"}},
        },
        "someTool": {"nested": {"bearerToken": "SENTINEL-generic", "keep": 1}},
        "secretRefTool": {"apiKey": {"provider": "latch", "reference": "openai"}},
    }


class FreezeSecretTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.write("settings.json", secret_profile())

    def assert_no_leak(self, *texts: str) -> None:
        for text in texts:
            self.assertNotIn(SENTINEL, text)
            self.assertNotIn("sentinel", text.lower())

    def test_every_secret_category_is_withheld(self) -> None:
        outputs = []
        for fmt in ("nix", "json"):
            for mode in ("default", "enforce"):
                for extra in ([], ["--include-managed"]):
                    code, out, err = self.freeze(
                        "--format", fmt, "--mode", mode, *extra, manifest=False
                    )
                    self.assertEqual(code, 0, err)
                    self.assert_no_leak(out, err)
                    outputs.append((fmt, mode, out, err))
        doc = self.freeze_json(manifest=False)
        skipped = doc["skipped"]
        self.assertEqual(skipped["bookkeeping"], 9)
        self.assertEqual(skipped["project-overrides"], 2)
        self.assertEqual(skipped["invalid-provider"], 1)
        self.assertGreater(skipped["credentials"], 20)
        self.assertGreater(skipped["runtime-auth"], 5)
        self.assertTrue(all(isinstance(v, int) for v in skipped.values()))

        unmanaged = {tuple(e["path"]): e for e in doc["unmanaged"]}
        self.assertEqual(unmanaged[("autoResumeLimitedThreads",)]["value"], True)
        self.assertEqual(unmanaged[("plainUrl",)]["value"], "https://example.com/docs?page=2")
        for gone in (
            ("cloudSpeechCredentials",),
            ("secretProviders",),
            ("projectSettingsOverrides",),
            ("databaseUrl",),
            ("webhookUrl",),
            ("headerNote",),
            ("sourceControlHosts", "ghe.example.com"),
            ("providerInstances", "nodriver"),
        ):
            self.assertNotIn(gone, unmanaged)
        self.assertEqual(
            unmanaged[("sourceControlHosts", "gitlab.example.com")]["value"], {"kind": "gitlab"}
        )
        fs = unmanaged[("mcpServers", "fs")]["value"]["transport"]
        self.assertEqual(fs["env"], [{"name": "LOG_LEVEL", "value": "debug"}])
        self.assertNotIn("args", fs)
        web = unmanaged[("mcpServers", "web")]["value"]["transport"]
        self.assertEqual(web["headers"], {"Accept": "application/json"})
        self.assertEqual(web["oauth"], {"clientId": "public-client"})
        self.assertEqual(
            unmanaged[("mcpServers", "listheaders")]["value"]["transport"]["headers"],
            [{"name": "X-Trace", "value": "on"}],
        )
        self.assertEqual(
            unmanaged[("mcpServers", "dictenv")]["value"]["transport"]["env"], {"HOME": "/home/u"}
        )
        self.assertEqual(
            unmanaged[("easDeviceHosts",)]["value"],
            [{"name": "mac", "url": "https://eas.example.com"}],
        )
        self.assertEqual(unmanaged[("simlockDeviceHosts",)]["value"], [{"name": "sim"}])
        self.assertEqual(
            unmanaged[("textGenerators", "local")]["value"],
            {"driver": "openai", "baseUrl": "http://localhost:1234", "env": []},
        )
        self.assertEqual(unmanaged[("usageLimitSources", "anthropic")]["value"], {"kind": "admin"})
        self.assertEqual(
            unmanaged[("providerInstances", "claudeX")]["value"],
            {
                "driver": "claudeAgent",
                "enabled": True,
                "config": {"binaryPath": "/bin/claude"},
                "environment": [],
            },
        )
        self.assertEqual(unmanaged[("someTool",)]["value"], {"nested": {"keep": 1}})
        # A { provider; reference; } secret reference is not a secret.
        self.assertEqual(
            unmanaged[("secretRefTool",)]["value"],
            {"apiKey": {"provider": "latch", "reference": "openai"}},
        )
        self.assertTrue(unmanaged[("mcpServers", "fs")]["scrubbed"])
        self.assertFalse(unmanaged[("autoResumeLimitedThreads",)]["scrubbed"])

    def test_summaries_name_categories_only(self) -> None:
        code, out, err = self.freeze(manifest=False)
        self.assertEqual(code, 0, err)
        self.assertIn("# Skipped (never emitted): ", out)
        for category in ("bookkeeping=9", "credentials=", "project-overrides=2", "runtime-auth="):
            self.assertIn(category, out)
            self.assertIn(category, err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertNotIn("cloudSpeechCredentials", err)
        self.assertIn("secret or runtime fields omitted", out)

    def test_enforce_omits_units_that_lost_fields(self) -> None:
        doc = self.freeze_json("--mode", "enforce", manifest=False)
        emitted = {tuple(e["path"]) for e in doc["unmanaged"]}
        self.assertIn(("autoResumeLimitedThreads",), emitted)
        self.assertNotIn(("mcpServers", "fs"), emitted)
        self.assertNotIn(("providerInstances", "claudeX"), emitted)
        self.assertGreater(doc["skipped"]["incomplete-after-scrub"], 5)
        self.assertTrue(all(not e["scrubbed"] for e in doc["unmanaged"]))

    @unittest.skipIf(NIX is None, "nix-instantiate is not on PATH")
    def test_scrubbed_nix_evaluates(self) -> None:
        code, out, err = self.freeze(manifest=False)
        self.assertEqual(code, 0, err)
        value = nix_eval(self, out)
        default = value["programs"]["t3"]["settings"]["default"]
        self.assertEqual(
            default["mcpServers.web"]["transport"]["oauth"], {"clientId": "public-client"}
        )
        ops = value["programs"]["t3"]["extraOperations"]
        self.assertEqual([o["path"] for o in ops], [["sourceControlHosts", "gitlab.example.com"]])

    def test_defense_in_depth_catches_a_scrubber_bypass(self) -> None:
        with mock.patch.object(Scrubber, "scrub_document", lambda self, target, root: root):
            code, out, err = self.freeze("--format", "json", manifest=False)
        self.assertEqual(code, 0, err)
        self.assert_no_leak(out, err)
        self.assertGreater(json.loads(out)["skipped"]["credentials"], 5)

    def test_verify_layers(self) -> None:
        scrubber = Scrubber()
        # Caught by t3_oracle.check_secrets only (path-based rule).
        self.assertFalse(
            scrubber.verify(SERVER, ("providerInstances", "x", "config", "token"), "abc")
        )
        # Caught by the secrets.nix env-container rule only.
        self.assertFalse(
            scrubber.verify(SERVER, ("textGenerators", "x", "env", "GITHUB_TOKEN"), "abc")
        )
        # Caught by the freeze scrubber (generic credential key).
        self.assertFalse(scrubber.verify(SERVER, ("tool",), {"refreshToken": "abc"}))
        self.assertTrue(
            scrubber.verify(SERVER, ("tool",), {"name": "ok", "url": "https://a.example"})
        )
        self.assertTrue(
            scrubber.verify(SERVER, ("tool",), {"apiKey": {"provider": "p", "reference": "r"}})
        )

    def test_secret_name_helpers_mirror_secrets_nix(self) -> None:
        for name in (
            "GITHUB_TOKEN",
            "gh_token",
            "OPENAI_API_KEY",
            "TOKEN",
            "API_KEY",
            "MY_SECRET",
            "DB_PASSWORD",
        ):
            self.assertTrue(scrub_module.is_secret_env_name(name), name)
        for name in (
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
            "STRIPE_PUBLISHABLE_KEY",
            "APP_CLIENT_ID",
            "MAX_TOKENS",
            "HOME",
        ):
            self.assertFalse(scrub_module.is_secret_env_name(name), name)
        for name in ("Authorization", " x-api-key ", "Cookie", "Proxy-Authorization"):
            self.assertTrue(scrub_module.is_secret_header_name(name), name)
        self.assertFalse(scrub_module.is_secret_header_name("Accept"))
        self.assertTrue(scrub_module.has_url_credentials("see postgres://u:p@h/db"))
        self.assertTrue(scrub_module.has_url_credentials("https://token@github.com/x"))
        self.assertFalse(scrub_module.has_url_credentials("https://github.com/x"))
        for text in (
            "--token=abc",
            "x --api-key abc",
            "Bearer abcdef",
            "OPENAI_API_KEY=sk-1",
            "https://x.example/?sig=abc",
            "https://maps.example/api?key=abc",
            "--secret-key=abc",
        ):
            self.assertTrue(scrub_module.is_secret_string(text), text)
        for text in (
            "--max-tokens=5",
            "--no-auth --verbose",
            "--token-file /run/secrets/t",
            "https://x.example/?page=1",
            "token budget",
        ):
            self.assertFalse(scrub_module.is_secret_string(text), text)

    def test_credential_suffixes_apply_to_string_values_only(self) -> None:
        scrubber = Scrubber()
        value = {
            "githubToken": "SENTINEL-suffix",
            "db_password": "SENTINEL-suffix2",
            "maxTokens": 5,
            "hideSecret": True,
            "tokenLimit": "100",
            "emptyToken": "",
        }
        result = scrubber.scrub(CLIENT, ("tool",), value)
        self.assertEqual(
            result, {"maxTokens": 5, "hideSecret": True, "tokenLimit": "100", "emptyToken": ""}
        )
        self.assertEqual(scrubber.skipped["credentials"], 2)
        self.assertEqual(
            scrubber.dropped, {(CLIENT, ("tool", "githubToken")), (CLIENT, ("tool", "db_password"))}
        )

    def test_blank_segments_are_counted_not_emitted(self) -> None:
        self.write("settings.json", {"": 1, " ": {"a": 1}, "ok": 2})
        doc = self.freeze_json(manifest=False)
        self.assertEqual(paths(doc["unmanaged"]), [["ok"]])
        self.assertEqual(doc["skipped"]["unsupported-path"], 2)

    def test_mcp_env_and_header_normalized_secret_names_both_forms(self) -> None:
        """S1: AWS_SECRET_ACCESS_KEY and PRIVATE-TOKEN are scrubbed in list & map forms."""
        self.write_manifest([])
        self.write(
            "settings.json",
            {
                "mcpServers": {
                    "listForm": {
                        "enabled": True,
                        "transport": {
                            "type": "stdio",
                            "command": "npx",
                            "env": [
                                {"name": "AWS_SECRET_ACCESS_KEY", "value": "SENTINEL-aws-list", "sensitive": False},
                                {"name": "CLAUDE_CODE_MAX_CONTEXT_TOKENS", "value": "200000", "sensitive": False},
                                {"name": "LOG_LEVEL", "value": "info", "sensitive": False},
                            ],
                        },
                    },
                    "httpList": {
                        "enabled": True,
                        "transport": {
                            "type": "http",
                            "url": "https://gitlab.example/mcp",
                            "headers": [
                                {"name": "PRIVATE-TOKEN", "value": "SENTINEL-gl-list", "sensitive": False},
                                {"name": "Accept", "value": "application/json", "sensitive": False},
                            ],
                        },
                    },
                    "mapForm": {
                        "enabled": True,
                        "url": "https://gitlab.example/mcp",
                        "env": {"AWS_SECRET_ACCESS_KEY": "SENTINEL-aws-map", "LOG_LEVEL": "debug"},
                        "headers": {"PRIVATE-TOKEN": "SENTINEL-gl-map", "X-Trace": "1"},
                    },
                }
            },
        )
        for fmt in ("nix", "json"):
            code, out, err = self.freeze("--format", fmt)
            self.assertEqual(code, 0, err)
            self.assertNotIn("SENTINEL", out + err)
        doc = self.freeze_json()
        list_entry = entry_for(doc["unmanaged"], ["mcpServers", "listForm"])["value"]
        self.assertEqual(
            [e["name"] for e in list_entry["transport"]["env"]],
            ["CLAUDE_CODE_MAX_CONTEXT_TOKENS", "LOG_LEVEL"],
        )
        http_entry = entry_for(doc["unmanaged"], ["mcpServers", "httpList"])["value"]
        self.assertEqual([h["name"] for h in http_entry["transport"]["headers"]], ["Accept"])
        map_entry = entry_for(doc["unmanaged"], ["mcpServers", "mapForm"])["value"]
        self.assertEqual(map_entry["env"], {"LOG_LEVEL": "debug"})
        self.assertEqual(map_entry["headers"], {"X-Trace": "1"})

    def test_top_level_credential_keys_scrubbed_at_document_root(self) -> None:
        """S2: Top-level authToken/sessionToken on any target are never emitted."""
        self.write_manifest([])
        self.write(
            "client-settings.json",
            {
                "authToken": "SENTINEL-client-auth",
                "sessionToken": "SENTINEL-client-session",
                "fontSize": 14,
            },
        )
        for fmt in ("nix", "json"):
            code, out, err = self.freeze("--target", "client", "--format", fmt)
            self.assertEqual(code, 0, err)
            self.assertNotIn("SENTINEL", out + err)
        doc = self.freeze_json("--target", "client")
        self.assertEqual(paths(doc["unmanaged"], target=CLIENT), [["fontSize"]])
        self.assertGreaterEqual(doc["skipped"].get("credentials", 0), 2)

    def test_enforced_leaves_withholds_scrubbed_unmanaged_leaf_even_in_default_mode(self) -> None:
        """S3: Scrubbed unmanaged leaf under an enforced leaves op is withheld under --mode default."""
        enforced_provider = op(
            "server.providerInstances.codex",
            ["providerInstances", "codex"],
            {"driver": "codex", "enabled": True},
            mode="enforce",
            strategy="leaves",
            source="programs.t3.providers.codex",
        )
        self.write_manifest([enforced_provider])
        self.apply()
        self.edit(
            "settings.json",
            lambda d: d["providerInstances"]["codex"].update(
                environment=[
                    {"name": "GITHUB_TOKEN", "value": "SENTINEL-gh", "sensitive": True},
                    {"name": "LOG_LEVEL", "value": "info", "sensitive": False},
                ]
            ),
        )
        code, out, err = self.freeze("--mode", "default")
        self.assertEqual(code, 0, err)
        self.assertNotIn("SENTINEL", out + err)
        doc = self.freeze_json("--mode", "default")
        self.assertNotIn(["providerInstances", "codex", "environment"], paths(doc["unmanaged"]))
        self.assertGreaterEqual(doc["skipped"].get("incomplete-after-scrub", 0), 1)


# ---------------------------------------------------------------------------
# freeze: classification


class FreezeClassificationTests(Fixture):
    def test_unmanaged_diverged_and_managed(self) -> None:
        self.write_manifest()
        self.apply()

        def change(doc: dict) -> None:
            doc["automaticGitFetchInterval"] = 45000  # user edit of a default
            doc["autoResumeLimitedThreads"] = True  # unmanaged
            doc["branchNamePrefix"] = "kg"  # enforce, unchanged
            doc["sidebarAutoSettleAfterDays"] = 3  # user edit of a seedOnce

        self.edit("settings.json", change)
        doc = self.freeze_json()
        self.assertEqual(paths(doc["unmanaged"]), [["autoResumeLimitedThreads"]])
        diverged = entry_for(doc["diverged"], ["automaticGitFetchInterval"])
        self.assertEqual(diverged["value"], 45000)
        self.assertEqual(diverged["operationId"], "server.automaticGitFetchInterval")
        self.assertEqual(entry_for(doc["diverged"], ["sidebarAutoSettleAfterDays"])["value"], 3)
        self.assertEqual(doc["managed"], [])
        managed = self.freeze_json("--include-managed")["managed"]
        self.assertEqual(entry_for(managed, ["branchNamePrefix"])["value"], "kg")
        self.assertEqual(
            entry_for(managed, ["providerInstances", "codex"])["operationMode"], "enforce"
        )

        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertIn("# Unmanaged: present in T3 but not declared in Nix", out)
        self.assertIn("# Diverged from declared default", out)
        self.assertIn("# declared at programs.t3.server.automaticGitFetchInterval", out)
        self.assertLess(out.index("# Unmanaged"), out.index("# Diverged"))
        self.assertIn("programs.t3.settings.default.automaticGitFetchInterval = 45000;", out)
        code, out, err = self.freeze("--mode", "enforce")
        self.assertIn("programs.t3.settings.enforce.autoResumeLimitedThreads = true;", out)
        self.assertNotIn("settings.default.", out)

    def test_sparse_save_reset_is_diverged_with_builtin_default(self) -> None:
        self.write_manifest()
        self.apply()
        self.assertEqual(self.read("settings.json")["automaticGitFetchInterval"], 60000)
        self.edit("settings.json", lambda doc: doc.pop("automaticGitFetchInterval"))
        doc = self.freeze_json()
        entry = entry_for(doc["diverged"], ["automaticGitFetchInterval"])
        self.assertEqual(entry["value"], 30000)
        self.assertEqual(entry["kind"], "value")

    def test_upgrade_is_not_divergence(self) -> None:
        # Declared value equals the built-in default, so T3 keeps it absent.
        self.write_manifest([op("server.interval", ["automaticGitFetchInterval"], 30000)])
        self.apply()
        self.write("settings.json", {"autoResumeLimitedThreads": False})
        self.assertEqual(diff_manifest(self.state, self.manifest_path).summary["unchanged"], 1)
        # The declaration changes; absence still matches the previous forms.
        self.write_manifest([op("server.interval", ["automaticGitFetchInterval"], 45000)])
        doc = self.freeze_json()
        self.assertEqual(doc["diverged"], [])
        self.assertEqual(doc["unmanaged"], [])
        self.assertEqual(doc["pendingApply"], 1)
        # A user reset of a non-default value is divergence.
        self.apply()
        self.edit("settings.json", lambda d: d.pop("automaticGitFetchInterval"))
        doc = self.freeze_json()
        self.assertEqual(entry_for(doc["diverged"], ["automaticGitFetchInterval"])["value"], 30000)

    def test_removed_record_without_default_is_reported(self) -> None:
        self.write_manifest()
        self.apply()
        self.edit("settings.json", lambda d: d["sourceControlHosts"].pop("github.com"))
        doc = self.freeze_json()
        entry = entry_for(doc["diverged"], ["sourceControlHosts", "github.com"])
        self.assertEqual(entry["kind"], "removed")
        self.assertNotIn("value", entry)
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertIn("was removed in T3", out)

    def test_pending_recovery_fails_closed(self) -> None:
        self.write_manifest()
        self.apply()
        self.edit("settings.json", lambda d: d.update(autoResumeLimitedThreads=True))
        (self.state / JOURNAL_FILENAME).write_text("{}")
        self.assertTrue(diff_manifest(self.state, self.manifest_path).pending_recovery)
        for fmt in ("nix", "json"):
            code, out, err = self.freeze("--format", fmt)
            self.assertNotEqual(code, 0)
            self.assertEqual(out, "")
            self.assertIn("pending reconciler commit", err)

    def test_targets(self) -> None:
        self.write_manifest()
        self.apply()
        self.edit("settings.json", lambda d: d.update(autoResumeLimitedThreads=True))
        self.edit("desktop-settings.json", lambda d: d.update(zoom=1.25))
        self.write("client-settings.json", {"timestampFormat": "24-hour", "fontSize": 14})
        self.edit("keybindings.json", lambda d: d.append({"key": "mod+p", "command": "open"}))
        expected = {
            "server": (SERVER, ["autoResumeLimitedThreads"]),
            "desktop": (DESKTOP, ["zoom"]),
            "client": (CLIENT, ["fontSize"]),
            "keybindings": (KEYS, []),
        }
        for name, (target, path) in expected.items():
            doc = self.freeze_json("--target", name)
            self.assertEqual(doc["targets"], [target])
            self.assertEqual([(e["target"], e["path"]) for e in doc["unmanaged"]], [(target, path)])
        everything = self.freeze_json("--target", "all")
        self.assertEqual(
            sorted(e["target"] for e in everything["unmanaged"]),
            sorted([SERVER, DESKTOP, CLIENT, KEYS]),
        )
        code, out, _ = self.freeze("--target", "desktop")
        self.assertIn("programs.t3.desktopSettings.default.zoom = 1.25;", out)
        self.assertNotIn("programs.t3.settings", out)
        code, out, _ = self.freeze("--target", "client", "--mode", "enforce")
        self.assertIn("programs.t3.clientSettings.enforce.fontSize = 14;", out)
        code, out, _ = self.freeze("--target", "keybindings")
        self.assertIn("programs.t3.keybindings.default = [", out)

    def test_freeze_needs_inputs(self) -> None:
        code, _, err = run_cli(["freeze"])
        self.assertNotEqual(code, 0)
        self.assertIn("--state-dir", err)
        code, _, err = run_cli(["freeze", "--state-dir", str(self.state)])
        self.assertNotEqual(code, 0)
        self.assertIn("defaults", err)
        # Non-server targets need no defaults.
        code, out, err = run_cli(["freeze", "--state-dir", str(self.state), "--target", "client"])
        self.assertEqual(code, 0, err)
        code, _, _ = run_cli(["freeze", "--state-dir", str(self.state), "--target", "nope"])
        self.assertNotEqual(code, 0)

    def test_missing_state_dir_freezes_to_empty(self) -> None:
        self.write_manifest()
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertTrue(out.rstrip().endswith("{ }"))
        doc = self.freeze_json()
        self.assertEqual(doc["unmanaged"] + doc["diverged"] + doc["managed"], [])

    def test_wrapper_environment(self) -> None:
        self.write_manifest()
        self.apply()
        self.edit("settings.json", lambda d: d.update(autoResumeLimitedThreads=True))
        env = {
            "ICED_T3_STATE_DIR": str(self.state),
            "ICED_T3_MANIFEST": str(self.manifest_path),
            "ICED_T3_INTROSPECTION": str(self.intro_path),
        }
        code, out, err = run_cli(["freeze", "--format", "json"], env)
        self.assertEqual(code, 0, err)
        self.assertEqual(paths(json.loads(out)["unmanaged"]), [["autoResumeLimitedThreads"]])
        # A CLI state dir overrides the environment.
        code, out, err = run_cli(
            ["freeze", "--format", "json", "--state-dir", str(self.tmp / "none")], env
        )
        self.assertEqual(json.loads(out)["unmanaged"], [])


# ---------------------------------------------------------------------------
# freeze: atomic, leaves, records, members, keybindings


class FreezeStructureTests(Fixture):
    def test_model_selection_is_atomic(self) -> None:
        self.write_manifest([])
        self.write("settings.json", {"textGenerationModelSelection": TEXTGEN_DEFAULT})
        self.assertEqual(self.freeze_json()["unmanaged"], [])  # equals the rebuilt default
        changed = {**TEXTGEN_DEFAULT, "model": "gpt-x"}
        # S7: When the referenced provider instance is not declared, flag the prerequisite
        # instead of emitting a declaration that fails referential validation.
        self.write(
            "settings.json",
            {"textGenerationModelSelection": changed, "defaultModelSelection": None},
        )
        doc = self.freeze_json()
        self.assertEqual(paths(doc["unmanaged"]), [["textGenerationModelSelection"]])
        self.assertEqual(doc["unmanaged"][0]["value"], changed)
        self.assertEqual(doc["unmanaged"][0]["missingProvider"], "codex")
        code, out, _ = self.freeze()
        self.assertNotIn("programs.t3.settings.default.textGenerationModelSelection", out)
        self.assertIn("Needs manual edits:", out)
        self.assertIn("programs.t3.providers.codex", out)
        # When the referenced provider IS frozen alongside (or declared), emit atomically.
        self.write(
            "settings.json",
            {
                "providerInstances": {"codex": {"driver": "codex", "enabled": True}},
                "textGenerationModelSelection": changed,
                "defaultModelSelection": None,
            },
        )
        doc = self.freeze_json()
        entry = entry_for(doc["unmanaged"], ["textGenerationModelSelection"])
        self.assertNotIn("missingProvider", entry)
        code, out, _ = self.freeze()
        self.assertIn("programs.t3.settings.default.textGenerationModelSelection = {", out)
        self.assertNotIn("textGenerationModelSelection.model", out)
        # Divergence from a declared selection is also whole-object (manifest declares codex).
        self.write_manifest()
        self.apply()
        self.edit(
            "settings.json",
            lambda d: d.update(textGenerationModelSelection={"instanceId": "codex", "model": "o"}),
        )
        doc = self.freeze_json()
        entry = entry_for(doc["diverged"], ["textGenerationModelSelection"])
        self.assertEqual(entry["value"], {"instanceId": "codex", "model": "o"})
        self.assertNotIn("missingProvider", entry)
        code, out, _ = self.freeze()
        self.assertIn("programs.t3.settings.default.textGenerationModelSelection = {", out)

    def test_provider_model_preferences_emits_valid_record_entry_extra_op(self) -> None:
        """S4: Per-instance providerModelPreferences compiles as recordEntry via extraOperations."""
        self.write_manifest([])
        prefs = {"hiddenModels": ["gpt-old"], "modelOrder": ["gpt-6-luna"]}
        self.write("settings.json", {"providerModelPreferences": {"codex": prefs}})
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn('settings.default."providerModelPreferences.codex"', out)
        self.assertIn("programs.t3.extraOperations = [", out)
        self.assertIn('strategy = "recordEntry";', out)
        self.assertIn('retire = "removeEntryIfOwned";', out)
        if NIX is not None:
            evaluated = nix_eval(self, out)
            extra_ops = evaluated["programs"]["t3"]["extraOperations"]
            self.assertEqual(len(extra_ops), 1)
            self.assertEqual(extra_ops[0]["strategy"], "recordEntry")
            self.assertEqual(extra_ops[0]["path"], ["providerModelPreferences", "codex"])
            # Validate the emitted operation directly with t3_oracle.
            from scripts import t3_oracle

            t3_oracle.validate_operations(
                extra_ops,
                {
                    SERVER: {
                        "relativePath": "settings.json",
                        "format": "json-object",
                        "permissions": "0600",
                    }
                },
            )
            t3_oracle.validate_preferences(extra_ops[0])

    def test_provider_leaves_emits_manual_merge_note_not_settings_leaves(self) -> None:
        """S5: Unmanaged leaf under programs.t3.providers.<id> (ownership=leaves) never emits duplicate settings.leaves."""
        provider_leaves = op(
            "server.providerInstances.claudeAgent",
            ["providerInstances", "claudeAgent"],
            {"driver": "claudeAgent", "enabled": True},
            mode="default",
            strategy="leaves",
            source="programs.t3.providers.claudeAgent",
        )
        self.write_manifest([provider_leaves])
        self.apply()
        self.edit(
            "settings.json",
            lambda d: d["providerInstances"]["claudeAgent"].update(displayName="Claude"),
        )
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn("settings.leaves", out)
        self.assertIn("Needs manual edits:", out)
        self.assertIn("programs.t3.providers.claudeAgent", out)
        self.assertIn("displayName", out)

    def test_keybindings_respect_existing_enforce_mode(self) -> None:
        """S6: Freezing new keybindings alongside keybindings.enforce uses enforce instead of conflicting default."""
        kb_enforce = op(
            "keybindings.rules",
            [],
            [{"key": "mod+k", "command": "palette"}],
            target=KEYS,
            mode="enforce",
            strategy="keybindingRules",
            source="programs.t3.keybindings.enforce",
        )
        self.write_manifest([kb_enforce])
        self.apply()
        self.edit("keybindings.json", lambda d: d.append({"key": "mod+p", "command": "files"}))
        code, out, err = self.freeze("--mode", "default")
        self.assertEqual(code, 0, err)
        self.assertIn("programs.t3.keybindings.enforce = [", out)
        self.assertNotIn("programs.t3.keybindings.default", out)
        self.assertIn("existing keybindings.enforce mode", out)

    def test_raw_extra_leaves_and_keybindings_emit_manual_notes(self) -> None:
        """S5 & S6: Raw extraOperations leaves or keybindings (incl. seedOnce) emit manual merge notes."""
        raw_leaves = op(
            "raw.storageCleanup",
            ["storageCleanup"],
            {"logsAfterDays": 14},
            strategy="leaves",
        )
        raw_leaves.pop("source", None)
        raw_kb_seed = op(
            "raw.kb.seed",
            [],
            [{"key": "mod+k", "command": "palette"}],
            target=KEYS,
            mode="seedOnce",
            strategy="keybindingRules",
        )
        raw_kb_seed.pop("source", None)
        self.write_manifest([raw_leaves, raw_kb_seed])
        self.apply()
        self.edit("settings.json", lambda d: d["storageCleanup"].update(worktreeUnchanged=True))
        self.edit("keybindings.json", lambda d: d.append({"key": "mod+p", "command": "files"}))
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn("settings.leaves", out)
        self.assertNotIn("programs.t3.keybindings.", out)
        self.assertIn("raw.storageCleanup", out)
        self.assertIn("raw.kb.seed", out)
        # Raw extraOperations keybindings with mode="default" (no typed source) also emits manual note.
        raw_kb_default = op(
            "raw.kb.default",
            [],
            [{"key": "mod+k", "command": "palette"}],
            target=KEYS,
            mode="default",
            strategy="keybindingRules",
        )
        raw_kb_default.pop("source", None)
        self.write_manifest([raw_kb_default])
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn("programs.t3.keybindings.", out)
        self.assertIn("raw.kb.default", out)

    def test_model_selection_oracle_validation_edge_cases(self) -> None:
        """S7: allowExternalInstance is not inherited; disabled provider/generator reports invalidSelection, not missingProvider."""
        ext_op = op(
            "server.defaultModelSelection",
            ["defaultModelSelection"],
            {"instanceId": "codex", "model": "gpt-6-luna"},
            mode="default",
            source="programs.t3.roles.default",
        )
        ext_op["allowExternalInstance"] = True
        self.write_manifest([ext_op])
        self.apply()
        self.edit(
            "settings.json",
            lambda d: d.update(defaultModelSelection={"instanceId": "codex", "model": "gpt-x"}),
        )
        doc = self.freeze_json()
        entry = entry_for(doc["diverged"], ["defaultModelSelection"])
        self.assertEqual(entry.get("missingProvider"), "codex")
        self.assertNotIn("invalidSelection", entry)
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn("programs.t3.settings.default.defaultModelSelection", out)
        self.assertIn("Needs manual edits:", out)
        self.assertIn("programs.t3.providers.codex", out)

        # Disabled provider must not be masked by an enabled generator with the same ID.
        disabled_provider = op(
            "server.providerInstances.shared",
            ["providerInstances", "shared"],
            {"driver": "codex", "enabled": False},
            strategy="recordEntry",
        )
        enabled_gen = op(
            "server.textGenerators.shared",
            ["textGenerators", "shared"],
            {"enabled": True},
            strategy="recordEntry",
        )
        self.write_manifest([disabled_provider, enabled_gen])
        self.write(
            "settings.json",
            {"defaultModelSelection": {"instanceId": "shared", "model": "gpt-x"}},
        )
        doc = self.freeze_json()
        entry = entry_for(doc["unmanaged"], ["defaultModelSelection"])
        self.assertTrue(entry.get("invalidSelection"))
        self.assertNotIn("missingProvider", entry)
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn("programs.t3.settings.default.defaultModelSelection", out)
        self.assertNotIn("declare programs.t3.providers.shared", out)
        self.assertIn("failed validation", out)

        # Disabled generator must not be masked by an enabled provider with the same ID.
        enabled_provider = op(
            "server.providerInstances.shared",
            ["providerInstances", "shared"],
            {"driver": "codex", "enabled": True},
            strategy="recordEntry",
        )
        disabled_gen = op(
            "server.textGenerators.shared",
            ["textGenerators", "shared"],
            {"enabled": False},
            strategy="recordEntry",
        )
        self.write_manifest([enabled_provider, disabled_gen])
        doc = self.freeze_json()
        entry = entry_for(doc["unmanaged"], ["defaultModelSelection"])
        self.assertTrue(entry.get("invalidSelection"))
        self.assertNotIn("missingProvider", entry)
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertNotIn("programs.t3.settings.default.defaultModelSelection", out)
        self.assertNotIn("declare programs.t3.providers.shared", out)
        self.assertIn("failed validation", out)

    def test_dotted_defaults_compare_leaf_by_leaf(self) -> None:
        self.write_manifest([])
        self.write(
            "settings.json",
            {
                "storageCleanup": {
                    "logsAfterDays": None,
                    "worktreeKeepWhen": "always",
                    "worktreeOnMerge": False,
                    "extra": {"a": 1},
                }
            },
        )
        doc = self.freeze_json()
        self.assertEqual(
            paths(doc["unmanaged"]),
            [["storageCleanup", "extra"], ["storageCleanup", "worktreeKeepWhen"]],
        )
        code, out, _ = self.freeze()
        # Without a leaves declaration, dotted keys do not clobber siblings.
        self.assertIn(
            'programs.t3.settings.default."storageCleanup.worktreeKeepWhen" = "always";', out
        )

    def test_existing_leaves_operation_is_not_overlapped(self) -> None:
        self.write_manifest()
        self.apply()
        self.assertEqual(
            self.read("settings.json")["storageCleanup"],
            {"logsAfterDays": 14, "worktreeOnMerge": True},
        )
        self.edit(
            "settings.json",
            lambda d: d["storageCleanup"].update(
                logsAfterDays=30, worktreeUnchanged=True, worktreeKeepWhen="uncommitted-changes"
            ),
        )
        doc = self.freeze_json("--include-managed")
        unmanaged = entry_for(doc["unmanaged"], ["storageCleanup", "worktreeUnchanged"])
        self.assertEqual((unmanaged["kind"], unmanaged["group"]), ("leaf", ["storageCleanup"]))
        self.assertNotIn(["storageCleanup", "worktreeKeepWhen"], paths(doc["unmanaged"]))
        self.assertEqual(
            entry_for(doc["diverged"], ["storageCleanup", "logsAfterDays"])["value"], 30
        )
        self.assertEqual(
            entry_for(doc["managed"], ["storageCleanup", "worktreeOnMerge"])["value"], True
        )
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertIn(
            "programs.t3.settings.leaves.storageCleanup.value.worktreeUnchanged = true;", out
        )
        self.assertIn("programs.t3.settings.leaves.storageCleanup.value.logsAfterDays = 30;", out)
        self.assertNotIn('"storageCleanup.', out)
        self.assertNotIn("settings.default.storageCleanup", out)

    def test_provider_model_preferences_null_vs_empty(self) -> None:
        self.write_manifest([])
        self.write("settings.json", {"providerModelPreferences": None})
        self.assertEqual(self.freeze_json()["unmanaged"], [])
        self.write("settings.json", {})
        self.assertEqual(self.freeze_json()["unmanaged"], [])
        self.write("settings.json", {"providerModelPreferences": {}})
        doc = self.freeze_json()
        self.assertEqual(entry_for(doc["unmanaged"], ["providerModelPreferences"])["value"], {})
        code, out, _ = self.freeze()
        self.assertIn("programs.t3.settings.default.providerModelPreferences = { };", out)
        # With per-instance declarations, never emit the whole object.
        prefs = {"hiddenModels": [], "modelOrder": ["a"]}
        self.write_manifest(
            [
                op(
                    "server.pmp.codex",
                    ["providerModelPreferences", "codex"],
                    prefs,
                    strategy="recordEntry",
                )
            ]
        )
        self.write(
            "settings.json",
            {
                "providerModelPreferences": {
                    "codex": prefs,
                    "claude": {"hiddenModels": ["x"], "modelOrder": []},
                }
            },
        )
        doc = self.freeze_json()
        self.assertEqual(paths(doc["unmanaged"]), [["providerModelPreferences", "claude"]])
        self.write("settings.json", {"providerModelPreferences": {}})
        doc = self.freeze_json()
        self.assertEqual(doc["unmanaged"], [])

    def test_records_split_per_entry(self) -> None:
        self.write_manifest()
        self.apply()

        def change(d: dict) -> None:
            d["providerInstances"]["local"] = {"driver": "opencode", "enabled": True}
            d["sourceControlHosts"]["gitlab.example.com"] = {"kind": "gitlab"}
            d["mcpServers"] = {"fs": {"enabled": True}}

        self.edit("settings.json", change)
        doc = self.freeze_json()
        self.assertEqual(
            paths(doc["unmanaged"]),
            [
                ["mcpServers", "fs"],
                ["providerInstances", "local"],
                ["sourceControlHosts", "gitlab.example.com"],
            ],
        )
        code, out, err = self.freeze()
        self.assertIn('programs.t3.settings.default."providerInstances.local" = {', out)
        self.assertIn('programs.t3.settings.default."mcpServers.fs" = {', out)
        self.assertIn('"gitlab.example.com"', out)
        self.assertIn("programs.t3.extraOperations = [", out)

    def test_set_members_compare_canonically(self) -> None:
        self.write_manifest()
        self.apply()
        self.assertEqual(
            self.read("settings.json")["disabledSkills"], ["a-skill", {"a": 2, "b": 1}]
        )
        self.write(
            "settings.json",
            {
                **self.read("settings.json"),
                "disabledSkills": [{"b": 1, "a": 2}, "a-skill", "b-skill", {"x": 1}, "b-skill"],
            },
        )
        doc = self.freeze_json("--include-managed")
        extra = entry_for(doc["unmanaged"], ["disabledSkills"])
        self.assertEqual((extra["kind"], extra["value"]), ("members", ["b-skill", {"x": 1}]))
        self.assertEqual(
            entry_for(doc["managed"], ["disabledSkills"])["value"], [{"b": 1, "a": 2}, "a-skill"]
        )
        code, out, _ = self.freeze()
        self.assertIn("programs.t3.settings.setMembers.disabledSkills.value = [", out)
        # Removing a declared member is divergence that Nix cannot express by adding.
        self.write("settings.json", {**self.read("settings.json"), "disabledSkills": ["b-skill"]})
        doc = self.freeze_json()
        removed = entry_for(doc["diverged"], ["disabledSkills"])
        self.assertEqual((removed["kind"], removed["removedCount"]), ("removedMembers", 2))

    def test_keybindings_canonical_identity(self) -> None:
        self.write_manifest()
        self.apply()
        self.write(
            "keybindings.json",
            [
                {"key": "Mod+K   Mod+S", "command": " save "},
                {"key": "mod+ ", "command": "palette.open"},
                {"key": "ctrl+shift+x", "command": "x", "when": "editorFocus"},
                {"key": "shift+control+x", "command": "x", "when": "  editorFocus "},
                {"key": "mod+j", "command": "jump", "when": "a  &&  b"},
                {"key": 5, "command": "broken"},
            ],
        )
        doc = self.freeze_json("--include-managed")
        rules = entry_for(doc["unmanaged"], [], KEYS)["value"]
        self.assertEqual(
            rules,
            [
                {"key": "ctrl+shift+x", "command": "x", "when": "editorFocus"},
                {"key": "mod+j", "command": "jump", "when": "a  &&  b"},
            ],
        )
        self.assertEqual(len(entry_for(doc["managed"], [], KEYS)["value"]), 2)
        self.assertEqual(doc["skipped"]["unsupported-keybinding"], 1)
        # Deleting a declared rule is divergence.
        self.write("keybindings.json", [{"key": "mod+space", "command": "palette.open"}])
        doc = self.freeze_json()
        self.assertEqual(entry_for(doc["diverged"], [], KEYS)["removedCount"], 1)

    def test_keybinding_cap(self) -> None:
        rules = [{"key": f"mod+f{i}", "command": f"c{i}"} for i in range(257)]
        # Without a manifest, the live file alone is over the limit.
        self.write("keybindings.json", rules)
        code, out, err = run_cli(
            ["freeze", "--state-dir", str(self.state), "--target", "keybindings"]
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("256-rule limit", err)
        # With two declared rules, 255 live rules would merge past the limit.
        self.write_manifest()
        self.write("keybindings.json", rules[:255])
        code, out, err = self.freeze("--target", "keybindings")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("exceed", err)
        self.write("keybindings.json", rules[:254])
        code, out, err = self.freeze("--target", "keybindings", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out)["unmanaged"][0]["value"]), 254)

    def test_legacy_client_wrapper(self) -> None:
        self.write_manifest()
        self.write(
            "client-settings.json",
            {"settings": {"theme": "dark", "timestampFormat": "12-hour"}, "fontSize": 14},
        )
        doc = self.freeze_json("--target", "client")
        self.assertEqual(paths(doc["unmanaged"], CLIENT), [["fontSize"], ["theme"]])
        self.assertEqual(
            entry_for(doc["diverged"], ["timestampFormat"], CLIENT)["value"], "12-hour"
        )
        self.write("client-settings.json", {"settings": {"fontSize": 12}, "fontSize": 14})
        code, out, err = self.freeze("--target", "client")
        self.assertEqual(code, EXIT_CONFLICT)
        self.assertEqual(out, "")
        self.assertIn("ambiguous wrapped/flat collision", err)
        self.write("client-settings.json", {"settings": "SENTINEL-malformed"})
        code, out, err = self.freeze("--target", "client", manifest=False)
        self.assertNotEqual(code, 0)
        self.assertIn("malformed legacy settings wrapper", err)
        self.assertNotIn(SENTINEL, out + err)


# ---------------------------------------------------------------------------
# freeze: file safety


class FreezeFileSafetyTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.write_manifest([])
        self.secret = self.tmp / "elsewhere.json"
        self.secret.write_text(json.dumps({"autoResumeLimitedThreads": "SENTINEL-link"}))

    def assert_refused(self, *, code: int | None = EXIT_SECURITY) -> None:
        for manifest in (True, False):
            for fmt in ("nix", "json"):
                rc, out, err = self.freeze("--format", fmt, manifest=manifest)
                self.assertNotEqual(rc, 0)
                if code is not None:
                    self.assertEqual(rc, code)
                self.assertEqual(out, "")
                self.assertNotIn(SENTINEL, err)
                self.assertTrue(err.startswith("iced-t3: "), err)

    def test_symlinked_settings_file(self) -> None:
        self.state.mkdir()
        (self.state / "settings.json").symlink_to(self.secret)
        self.assert_refused()

    def test_symlinked_state_dir(self) -> None:
        real = self.tmp / "real"
        real.mkdir()
        (real / "settings.json").write_text(self.secret.read_text())
        self.state.symlink_to(real, target_is_directory=True)
        self.assert_refused()

    def test_fifo_is_rejected_without_blocking(self) -> None:
        self.state.mkdir()
        os.mkfifo(self.state / "settings.json")
        self.assert_refused()

    def test_directory_in_place_of_file(self) -> None:
        (self.state / "settings.json").mkdir(parents=True)
        self.assert_refused()

    def test_empty_file_is_invalid_json(self) -> None:
        self.state.mkdir()
        (self.state / "settings.json").write_bytes(b"")
        rc, out, err = self.freeze(manifest=False)
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("settings.json: invalid JSON", err)

    def test_invalid_json_does_not_echo_content(self) -> None:
        self.write("settings.json", {})
        (self.state / "settings.json").write_text('{"a": "SENTINEL-bad", "a": 1}')
        rc, out, err = self.freeze(manifest=False)
        self.assertNotEqual(rc, 0)
        self.assertNotIn(SENTINEL, out + err)
        (self.state / "settings.json").write_text('["SENTINEL-array"]')
        rc, out, err = self.freeze(manifest=False)
        self.assertNotEqual(rc, 0)
        self.assertIn("unexpected JSON root type", err)
        self.assertNotIn(SENTINEL, out + err)


# ---------------------------------------------------------------------------
# Nix rendering


TRICKY = {
    "café": "é – ünïcödé ✓",
    "${foo}": '${bar} $${x} $ \\ " \n \r \t end$',
    "in": 1,
    "or": 2,
    "let": 3,
    "rec": "keyword",
    "true": "not a keyword",
    "with space": "x",
    "it's-ok_1": "bare identifier with quote and dash",
    "": "empty name",
    "github.com": {
        "numbers": [
            -1,
            -2.5,
            1e-07,
            0.0,
            -0.5,
            1e300,
            123456789012,
            -9223372036854775808,
            9223372036854775807,
            0.1,
            1.0,
            2.5e-300,
        ],
    },
    "nested": [[], {}, None, True, False, [-3]],
    "control": "a\x01b\x1bc",
    "emptyList": [],
    "emptyObject": {},
}


class NixFormatTests(unittest.TestCase):
    def test_strings_and_names(self) -> None:
        self.assertEqual(nix_string('a"b\\c\n${x}$y'), '"a\\"b\\\\c\\n\\${x}$y"')
        self.assertEqual(nix_string("é"), '"é"')
        self.assertNotIn("\\u", nix_string("é ✓"))
        self.assertEqual(nix_attr_name("in"), '"in"')
        self.assertEqual(nix_attr_name("github.com"), '"github.com"')
        self.assertEqual(nix_attr_name("${x}"), '"\\${x}"')
        self.assertEqual(nix_attr_name("foo-bar'"), "foo-bar'")
        self.assertEqual(nix_attr_name("1abc"), '"1abc"')
        self.assertEqual(nix_value([-1, -2.5]), "[\n  (-1)\n  (-2.5)\n]")
        self.assertEqual(nix_value(1e-07), "1.0e-07")
        self.assertEqual(nix_value([]), "[ ]")
        self.assertEqual(nix_value({}), "{ }")

    def test_unrepresentable_values_raise_without_content(self) -> None:
        for value in ("a\x00SENTINEL", "\ud800", 5e-324, 2**63, -(2**63) - 1):
            with self.assertRaises(NixFormatError) as raised:
                nix_value(value)
            self.assertNotIn(SENTINEL, str(raised.exception))

    @unittest.skipIf(NIX is None, "nix-instantiate is not on PATH")
    def test_round_trip(self) -> None:
        value = nix_eval(self, nix_value(TRICKY) + "\n")
        self.assertTrue(strict_equal(value, TRICKY), value)
        for scalar in (-5, -0.5, 1e-07, "${a}", "$${a}", "$", "a$"):
            self.assertTrue(strict_equal(nix_eval(self, nix_value(scalar)), scalar), scalar)


class FreezeNixRoundTripTests(Fixture):
    @unittest.skipIf(NIX is None, "nix-instantiate is not on PATH")
    def test_frozen_output_evaluates_to_live_values(self) -> None:
        self.write_manifest()
        self.apply()

        def change(d: dict) -> None:
            d["tricky"] = TRICKY
            d["in"] = [-1, -2.5]
            d["automaticGitFetchInterval"] = 1
            d["storageCleanup"]["worktreeUnchanged"] = True
            d["sourceControlHosts"]["gitlab.example.com"] = {"kind": "${gitlab}"}
            d["disabledSkills"].append("é-skill")

        self.edit("settings.json", change)
        self.edit(
            "keybindings.json",
            lambda d: d.append({"key": "mod+shift+${x}", "command": 'a"b', "when": "x\ny"}),
        )
        for mode in ("default", "enforce"):
            code, out, err = self.freeze("--mode", mode, "--include-managed")
            self.assertEqual(code, 0, err)
            t3 = nix_eval(self, out)["programs"]["t3"]
            settings = t3["settings"][mode]
            self.assertTrue(strict_equal(settings["tricky"], TRICKY))
            self.assertTrue(strict_equal(settings["in"], [-1, -2.5]))
            self.assertEqual(settings["automaticGitFetchInterval"], 1)
            self.assertEqual(settings["branchNamePrefix"], "kg")
            self.assertEqual(
                t3["settings"]["leaves"]["storageCleanup"]["value"],
                {"logsAfterDays": 14, "worktreeOnMerge": True, "worktreeUnchanged": True},
            )
            self.assertEqual(
                t3["settings"]["setMembers"]["disabledSkills"]["value"],
                ["é-skill", "a-skill", {"a": 2, "b": 1}],
            )
            # Existing manifest declares keybindings in default mode, so frozen
            # keybindings keep default mode to avoid conflicting enforce+default.
            self.assertIn(
                {"key": "mod+shift+${x}", "command": 'a"b', "when": "x\ny"},
                t3["keybindings"]["default"],
            )
            ops = {tuple(o["path"]): o for o in t3["extraOperations"]}
            self.assertEqual(
                ops[("sourceControlHosts", "gitlab.example.com")]["value"], {"kind": "${gitlab}"}
            )
            self.assertEqual(ops[("sourceControlHosts", "gitlab.example.com")]["mode"], mode)
            self.assertIn(("sourceControlHosts", "github.com"), ops)  # managed, dotted ID
            self.assertIn("é", out)
            self.assertNotIn("\\u00e9", out)

    @unittest.skipIf(NIX is None, "nix-instantiate is not on PATH")
    def test_empty_output_evaluates(self) -> None:
        self.write_manifest()
        code, out, err = self.freeze()
        self.assertEqual(code, 0, err)
        self.assertEqual(nix_eval(self, out), {})
        self.state.mkdir()
        (self.state / "settings.json").write_text("{}")
        self.assertEqual(nix_eval(self, self.freeze()[1]), {})

    def test_nul_fails_nix_but_not_json(self) -> None:
        self.write_manifest([])
        self.write("settings.json", {"note": "a\x00b"})
        code, out, err = self.freeze()
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("NUL", err)
        self.assertIn("--format json", err)
        self.assertEqual(self.freeze_json()["unmanaged"][0]["value"], "a\x00b")

    def test_subnormal_float_fails_cleanly(self) -> None:
        self.write_manifest([])
        self.state.mkdir()
        (self.state / "settings.json").write_text('{"tiny": 5e-324}')
        code, out, err = self.freeze()
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("subnormal", err)


# ---------------------------------------------------------------------------
# diff and adopt


class DelegationTests(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.write_manifest()
        self.apply()
        self.edit("settings.json", lambda d: d.update(automaticGitFetchInterval=45000))
        self.record = self.tmp / "argv.json"
        self.script = self.tmp / "fake-reconcile"
        self.script.write_text(
            textwrap.dedent(
                f"""\
                #!{sys.executable}
                import json, sys
                with open({str(self.record)!r}, "w") as handle:
                    json.dump(sys.argv[1:], handle)
                sys.exit(7)
                """
            )
        )
        self.script.chmod(self.script.stat().st_mode | stat.S_IXUSR)

    def test_diff_uses_the_bundled_reconciler(self) -> None:
        code, out, err = run_cli(
            [
                "diff",
                "--json",
                "--state-dir",
                str(self.state),
                "--manifest",
                str(self.manifest_path),
            ]
        )
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        expected = diff_manifest(self.state, self.manifest_path).to_dict()
        self.assertEqual(result, json.loads(json.dumps(expected)))
        self.assertEqual(result["summary"]["preserved-user-edit"], 1)
        env = {"ICED_T3_STATE_DIR": str(self.state), "ICED_T3_MANIFEST": str(self.manifest_path)}
        code, out, _ = run_cli(["diff"], env)
        self.assertEqual(code, 0)
        self.assertIn("preserved-user-edit", out)

    def test_adopt_uses_the_bundled_reconciler(self) -> None:
        base = ["--state-dir", str(self.state), "--manifest", str(self.manifest_path)]
        code, _, err = run_cli(["adopt", *base])
        self.assertNotEqual(code, 0)
        self.assertIn("t3-reconcile", err)
        code, _, err = run_cli(
            ["adopt", "--operation-id", "server.automaticGitFetchInterval", *base]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read("settings.json")["automaticGitFetchInterval"], 60000)
        code, _, err = run_cli([*base, "adopt", "--all"])
        self.assertEqual(code, 0, err)

    def test_custom_reconciler_receives_exact_argv(self) -> None:
        cases = [
            (
                [
                    "--reconciler",
                    str(self.script),
                    "diff",
                    "--json",
                    "--state-dir",
                    str(self.state),
                    "--manifest",
                    str(self.manifest_path),
                ],
                {},
                [
                    "diff",
                    "--state-dir",
                    str(self.state),
                    "--manifest",
                    str(self.manifest_path),
                    "--json",
                ],
            ),
            (
                [
                    "adopt",
                    "--operation-id",
                    "a",
                    "--verbose",
                    "--operation-id",
                    "b",
                    "--server-owner-db",
                    "/x/db",
                ],
                {
                    "ICED_T3_RECONCILER": str(self.script),
                    "ICED_T3_STATE_DIR": str(self.state),
                    "ICED_T3_MANIFEST": str(self.manifest_path),
                },
                [
                    "adopt",
                    "--state-dir",
                    str(self.state),
                    "--manifest",
                    str(self.manifest_path),
                    "--operation-id",
                    "a",
                    "--verbose",
                    "--operation-id",
                    "b",
                    "--server-owner-db",
                    "/x/db",
                ],
            ),
            (
                [
                    "adopt",
                    "--all",
                    f"--state-dir={self.tmp}/cli-state",
                    f"--reconciler={self.script}",
                ],
                {"ICED_T3_STATE_DIR": "/env/state", "ICED_T3_MANIFEST": str(self.manifest_path)},
                [
                    "adopt",
                    "--state-dir",
                    f"{self.tmp}/cli-state",
                    "--manifest",
                    str(self.manifest_path),
                    "--all",
                ],
            ),
        ]
        for argv, env, expected in cases:
            self.record.unlink(missing_ok=True)
            code, _, _ = run_cli(argv, env)
            self.assertEqual(code, 7)
            self.assertEqual(json.loads(self.record.read_text()), expected)

    def test_delegation_needs_state_dir_and_manifest(self) -> None:
        code, _, err = run_cli(["diff", "--reconciler", str(self.script)])
        self.assertNotEqual(code, 0)
        self.assertIn("--state-dir and --manifest", err)
        self.assertFalse(self.record.exists())
        code, _, err = run_cli(
            [
                "diff",
                "--state-dir",
                str(self.state),
                "--manifest",
                str(self.manifest_path),
                "--reconciler",
                str(self.tmp / "missing"),
            ]
        )
        self.assertNotEqual(code, 0)
        self.assertIn("cannot run the configured reconciler", err)


# ---------------------------------------------------------------------------
# Packaging


class IsolationTests(Fixture):
    def test_runs_under_isolated_mode_with_a_poisoned_cwd(self) -> None:
        """Mirror the flake launcher: ``python3 -I`` plus an explicit sys.path entry."""
        self.write_manifest()
        poisoned = self.tmp / "cwd"
        for module in ("cli", "reconciler", "scripts", "t3_oracle"):
            (poisoned / module).mkdir(parents=True)
            (poisoned / module / "__init__.py").write_text(
                'raise RuntimeError("shadowed by CWD")\n'
            )
        launcher = self.tmp / "launcher" / "iced_t3_main.py"
        launcher.parent.mkdir()
        launcher.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            "from cli.main import main\n"
            "raise SystemExit(main())\n"
        )
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ICED_T3_")}
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(launcher),
                "settings",
                "--manifest",
                str(self.manifest_path),
                "--json",
            ],
            cwd=poisoned,
            capture_output=True,
            text=True,
            env=clean,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["settingCount"], len(DEFAULTS))
        probe = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                f"import sys; sys.path.insert(0, {str(REPO_ROOT)!r}); from scripts import t3_oracle; print(t3_oracle.__file__)",
            ],
            cwd=poisoned,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(Path(probe.stdout.strip()), REPO_ROOT / "scripts" / "t3_oracle.py")

    @unittest.skipUnless(os.environ.get("ICED_T3_BIN"), "ICED_T3_BIN is not set")
    def test_packaged_binary(self) -> None:
        self.write_manifest()
        self.apply()
        self.edit(
            "settings.json",
            lambda d: d.update(
                autoResumeLimitedThreads=True, cloudSpeechCredentials={"openai": "SENTINEL-bin"}
            ),
        )
        clean = {k: v for k, v in os.environ.items() if not k.startswith("ICED_T3_")}
        proc = subprocess.run(
            [
                os.environ["ICED_T3_BIN"],
                "freeze",
                "--format",
                "json",
                "--state-dir",
                str(self.state),
                "--manifest",
                str(self.manifest_path),
            ],
            capture_output=True,
            text=True,
            env=clean,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(SENTINEL, proc.stdout + proc.stderr)
        self.assertEqual(
            paths(json.loads(proc.stdout)["unmanaged"]), [["autoResumeLimitedThreads"]]
        )


if __name__ == "__main__":
    unittest.main()
