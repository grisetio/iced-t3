"""Live checks for checks.<system>.module-tests.

Reads the plan written by tests/modules/default.nix. Every path in it was
built natively, so the pinned T3 runtime, t3-oracle and the feature scanner
run on this host.
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ABSENT = {"__iced_t3_absent__": True}

plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, os.path.join(plan["src"], "tests"))
from test_manifest_schema import Draft202012Validator  # noqa: E402

validator = Draft202012Validator(json.loads(Path(plan["schema"]).read_text(encoding="utf-8")))
introspection = json.loads(Path(plan["introspection"]).read_text(encoding="utf-8"))
failures = []
passed = 0


def check(name, ok, detail=""):
    global passed
    if ok:
        passed += 1
        print(f"PASS {name}")
    else:
        failures.append(name)
        print(f"FAIL {name}" + (f"\n{detail}" if detail else ""))


def run(argv, **kwargs):
    res = subprocess.run(argv, text=True, capture_output=True, **kwargs)
    return res.returncode, (res.stdout + "\n" + res.stderr).strip()


def run_t3_policy_check(path):
    with tempfile.TemporaryDirectory() as scratch:
        return run(
            [
                "env",
                "-i",
                f"HOME={scratch}",
                f"XDG_CONFIG_HOME={scratch}/config",
                f"XDG_DATA_HOME={scratch}/data",
                "NO_COLOR=1",
                "PATH=/usr/bin:/bin",
                plan["t3Bin"],
                "policy",
                "check",
                path,
            ]
        )


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ops_by_path(manifest):
    return {tuple(op["path"]): op for op in manifest["operations"]}


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# -- Minimal Home Manager configuration --------------------------------------

minimal = load(plan["minimal"]["compiled"])
errors = validator.validate(minimal)
check("minimal: compiled manifest matches the schema", not errors, "\n".join(errors))
check(
    "minimal: compiled for the pinned runtime",
    minimal["runtimeVersion"] == introspection["runtimeVersion"],
)
ops = ops_by_path(minimal)
check("minimal: exactly the two declared operations", set(ops) == {("automaticGitFetchInterval",), ("branchNamePrefix",)})
check(
    "minimal: providerModelPreferences is not emitted and T3 keeps its null default",
    ("providerModelPreferences",) not in ops
    and minimal["defaults"]["providerModelPreferences"] == {"hasDefault": True, "value": None},
)
fetch = ops[("automaticGitFetchInterval",)]
check(
    "minimal: automaticGitFetchInterval accepts the absent form",
    fetch["mode"] == "default" and ABSENT in fetch["expectedPersistedForms"] and 30000 in fetch["expectedPersistedForms"],
    json.dumps(fetch),
)
check("minimal: branchNamePrefix is enforced", ops[("branchNamePrefix",)]["mode"] == "enforce")

# -- Full Home Manager configuration -----------------------------------------

full_plan = plan["full"]
full = load(full_plan["compiled"])
errors = validator.validate(full)
check("full: compiled manifest matches the schema", not errors, "\n".join(errors))
ops = ops_by_path(full)
expected_paths = {
    ("providerInstances", "codex"),
    ("providerInstances", "claudeAgent"),
    ("providerInstances", "antigravity"),
    ("providerModelPreferences", "codex"),
    ("providerModelPreferences", "claudeAgent"),
    ("mcpServers", "canonical-stdio"),
    ("mcpServers", "short-stdio"),
    ("mcpServers", "canonical-http"),
    ("mcpServers", "short-http"),
    ("mcpServers", "transport-short"),
    ("defaultTheme",),
    ("defaultThemeSetAt",),
    ("automaticGitFetchInterval",),
    ("branchNamePrefix",),
    ("sidebarAutoSettleAfterDays",),
    ("storageCleanup",),
    ("disabledSkills",),
    ("confirmQuit",),
    ("timestampFormat",),
    (),
    ("defaultModelSelection",),
    ("textGenerationModelSelection",),
    ("fallbackModelSelection",),
}
check("full: every declared operation was compiled", set(ops) == expected_paths, repr(set(ops) ^ expected_paths))
check(
    "full: every operation records its expected persisted forms",
    all(op.get("expectedPersistedForms") or op.get("leafUnits") for op in full["operations"]),
)
check(
    "full: codex launchArgs reach T3 shell-escaped",
    ops[("providerInstances", "codex")]["value"]["config"]["launchArgs"] == "--flag 'two words'",
)
check(
    "full: claudeAgent leaves become leaf units",
    {tuple(u["path"]) for u in ops[("providerInstances", "claudeAgent")]["leafUnits"]}
    >= {
        ("providerInstances", "claudeAgent", "config", "binaryPath"),
        ("providerInstances", "claudeAgent", "config", "homePath"),
    },
)
storage = ops[("storageCleanup",)]
leaf_forms = {u["path"][-1]: u["expectedPersistedForms"] for u in storage["leafUnits"]}
# T3 drops a leaf equal to its default, so only that leaf may be absent.
check(
    "full: storageCleanup leaves accept absence only at T3's default",
    leaf_forms == {"logsAfterDays": [14], "worktreeOnMerge": [False, ABSENT]},
    json.dumps(leaf_forms),
)
check(
    "full: defaultModelSelection options are sorted",
    [o["id"] for o in ops[("defaultModelSelection",)]["value"]["options"]] == ["effort", "thinking"],
)
for name, spec in full["themes"].items():
    check(
        f"full: theme {name} file matches its contentHash",
        spec["contentHash"] == "sha256:" + sha256_file(spec["sourcePath"]),
    )
nord_hash = full["themes"]["nord-frost"]["contentHash"]
set_at = ops[("defaultThemeSetAt",)]["value"]
check(
    "full: defaultThemeSetAt is derived from the default theme's content",
    set_at == "nix:" + hashlib.sha256(f"nord-frost:{nord_hash}".encode()).hexdigest()[:16] and len(set_at) <= 64,
    set_at,
)
check("full: migrations survive compilation", [m["kind"] for m in full["migrations"]] == ["importLegacySeedLedger", "removeKey"])

# -- Per-instance providerModelPreferences through the reconciler ------------

sys.path.insert(0, plan["src"])
from reconciler.reconcile import apply_manifest  # noqa: E402

preference_ops = [op for op in full["operations"] if op["path"][:1] == ["providerModelPreferences"]]
preference_manifest = {
    **{k: full[k] for k in ("schemaVersion", "runtimeVersion", "defaults")},
    "targets": {"serverSettings": full["targets"]["serverSettings"]},
    "operations": preference_ops,
    "themes": {},
    "migrations": [],
}
USER_PREFS = {"hiddenModels": ["user-hidden"], "modelOrder": []}
DECLARED = {tuple(op["path"]): op["value"] for op in preference_ops}


def reconcile_preferences(initial, manifest):
    with tempfile.TemporaryDirectory() as scratch:
        state = Path(scratch, "userdata")
        state.mkdir(mode=0o700)
        settings = state / "settings.json"
        if initial is not None:
            settings.write_text(json.dumps(initial), encoding="utf-8")
            settings.chmod(0o600)
        manifest_path = Path(scratch, "manifest.json")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        apply_manifest(state, manifest_path)
        first = json.loads(settings.read_text(encoding="utf-8"))
        retired = {**manifest, "operations": [op for op in manifest["operations"] if op["path"][1] != "codex"]}
        manifest_path.write_text(json.dumps(retired), encoding="utf-8")
        apply_manifest(state, manifest_path)
        return first, json.loads(settings.read_text(encoding="utf-8"))


check(
    "full: T3's providerModelPreferences default is null",
    full["defaults"]["providerModelPreferences"] == {"hasDefault": True, "value": None},
)
for label, initial in [
    ("absent settings.json", None),
    ("providerModelPreferences: null", {"providerModelPreferences": None}),
    ("sibling user entry", {"providerModelPreferences": {"claudeWork": USER_PREFS}}),
]:
    first, retired = reconcile_preferences(initial, preference_manifest)
    siblings = {"claudeWork": USER_PREFS} if "sibling" in label else {}
    expected = {**siblings, **{path[1]: value for path, value in DECLARED.items()}}
    check(
        f"full: preferences apply per instance from {label}",
        first == {"providerModelPreferences": expected},
        json.dumps(first),
    )
    expected.pop("codex")
    check(
        f"full: retiring codex preferences from {label} keeps the other entries",
        retired == {"providerModelPreferences": expected},
        json.dumps(retired),
    )

wrapper = Path(full_plan["wrapper"]).read_text(encoding="utf-8")
manifest_path = full_plan["compiled"]
for needle in [
    "/bin/t3-reconcile exec ",
    f"--state-dir {full_plan['stateDir']} ",
    f"--manifest {manifest_path} ",
    " -- ",
    "/bin/t3 serve ",
    f"--base-dir {full_plan['baseDir']} ",
    "--host 127.0.0.1 ",
    "--port 4888 ",
    "--tailscale-serve ",
    "--tailscale-serve-port 8443",
]:
    check(f"full: wrapper contains {needle.strip()!r}", needle in wrapper, wrapper)
check("full: wrapper is executable", os.access(full_plan["wrapper"], os.X_OK))
for command in ["diff", "adopt"]:
    text = Path(full_plan[command]).read_text(encoding="utf-8")
    check(
        f"full: iced-t3-{command} runs t3-reconcile {command}",
        f"/bin/t3-reconcile {command} --state-dir {full_plan['stateDir']} --manifest {manifest_path} \"$@\"" in text,
        text,
    )

# -- Fork features against upstream ------------------------------------------

with tempfile.TemporaryDirectory() as scratch:
    for case in plan["scannerFailures"]:
        rc, out = run(
            [
                "python3",
                plan["scanner"],
                "--features",
                case["features"],
                "--store-dir",
                plan["storeDir"],
                "--package",
                plan["runtimeOut"],
                "--executable",
                plan["t3Bin"],
                "--report",
                os.path.join(scratch, f"{case['name']}.json"),
            ]
        )
        check(
            f"fork: feature scanner rejects {case['name']} on upstream",
            rc != 0 and case["name"] in out,
            out,
        )

for case in plan["oracleFailures"]:
    rc, out = run(
        [
            plan["oracleBin"],
            "validate",
            "--t3-bin",
            plan["t3Bin"],
            "--manifest",
            case["manifest"],
            "--schema",
            plan["schema"],
            "--introspection",
            plan["introspection"],
        ]
    )
    check(
        f"oracle rejects {case['name']}",
        rc != 0 and all(s in out for s in case["expect"]),
        out,
    )

# -- Managed policy ----------------------------------------------------------

policy = plan["policy"]
for path in policy["files"]:
    check(f"policy: {path} has the expected document", load(path) == policy["expected"], Path(path).read_text())
    rc, out = run_t3_policy_check(path)
    check(f"policy: t3 policy check accepts {path}", rc == 0, out)


def replay(build):
    """Run a policy derivation's build script with its own inputs."""
    with tempfile.TemporaryDirectory() as scratch:
        out = os.path.join(scratch, "out")
        env = dict(os.environ)
        env.update({k: build[k] for k in ["featureReport", "introspectionFile", "t3Binary", "policySrc", "rootCheck"]})
        env["out"] = out
        rc, text = run(["bash", "-euo", "pipefail", "-c", build["buildCommand"]], cwd=scratch, env=env)
        content = Path(out).read_bytes() if os.path.exists(out) else None
        return rc, text, content


rc, out, content = replay(policy["accepted"])
check(
    "policy: replayed build accepts the valid policy",
    rc == 0 and content == Path(policy["accepted"]["policySrc"]).read_bytes(),
    out,
)
rc, out, content = replay(policy["retired"])
check(
    "policy: retired linkedEnvironmentsEnabled fails the root check",
    rc != 0 and content is None and "linkedEnvironmentsEnabled" in out and "retired or misspelled" in out,
    out,
)
rc, out = run_t3_policy_check(policy["retired"]["policySrc"])
check("policy: t3 policy check alone accepts the retired key silently", rc == 0, out)

# -- nix-darwin activation ---------------------------------------------------

darwin = plan["darwin"]
for key in ["policyFile", "homePolicyFile"]:
    check(f"darwin: {key} has a valid policy document", load(darwin[key])["organization"] == "Iced Test Corp")
    rc, out = run_t3_policy_check(darwin[key])
    check(f"darwin: t3 policy check accepts {key}", rc == 0, out)


def localize(script, root):
    original = 'dir="/Library/Application Support/T3Code"'
    assert script.count(original) == 1, script
    script = script.replace(original, f'dir="{root}"')
    # The sandbox has no root:wheel; ownership is the only skipped step.
    return (
        script.replace('chown root:wheel "$dir"', ":")
        .replace('chown root:wheel "$tmp" "$markerTmp"', ":")
    )


with tempfile.TemporaryDirectory() as scratch:
    root = Path(scratch) / "Library" / "Application Support" / "T3Code"
    target, marker = root / "policy.json", root / ".iced-t3-managed-policy"
    install = localize(darwin["install"], root)
    remove = localize(darwin["remove"], root)
    policy_bytes = Path(darwin["policyFile"]).read_bytes()
    digest_line = hashlib.sha256(policy_bytes).hexdigest() + "  -\n"

    def installed():
        st = os.lstat(target)
        dir_st = os.lstat(root)
        return (
            stat.S_ISDIR(dir_st.st_mode)
            and stat.S_IMODE(dir_st.st_mode) == 0o755
            and stat.S_ISREG(st.st_mode)
            and stat.S_IMODE(st.st_mode) == 0o644
            and target.read_bytes() == policy_bytes
            and marker.read_text() == digest_line
        )

    rc, out = run(["bash", "-c", "umask 077\n" + install])
    check("darwin: activation installs a regular 0644 policy with a SHA-256 marker", rc == 0 and installed(), out)
    rc, out = run(["bash", "-c", install])
    check("darwin: activation is idempotent", rc == 0 and installed(), out)
    check("darwin: no temporary files are left behind", sorted(p.name for p in root.iterdir()) == [".iced-t3-managed-policy", "policy.json"])

    target.unlink()
    decoy = Path(scratch) / "decoy.json"
    decoy.write_text("decoy")
    target.symlink_to(decoy)
    rc, out = run(["bash", "-c", install])
    check(
        "darwin: activation refuses a symlinked policy.json",
        rc != 0 and "refusing symlink" in out and target.is_symlink() and decoy.read_text() == "decoy",
        out,
    )
    target.unlink()

    rc, out = run(["bash", "-c", install])
    rc2, out2 = run(["bash", "-c", remove])
    check(
        "darwin: disabling removes the policy it installed",
        rc == 0 and rc2 == 0 and not target.exists() and not marker.exists(),
        out + out2,
    )

    run(["bash", "-c", install])
    target.write_text('{"schemaVersion":1,"organization":"someone else"}')
    rc, out = run(["bash", "-c", remove])
    check(
        "darwin: disabling keeps a policy another manager replaced",
        rc == 0 and target.exists() and "someone else" in target.read_text() and not marker.exists(),
        out,
    )

    target.unlink()
    moved = Path(scratch) / "real"
    root.rename(moved)
    root.symlink_to(moved)
    rc, out = run(["bash", "-c", install])
    check(
        "darwin: activation refuses a symlinked policy directory",
        rc != 0 and "refusing symlink" in out and not (moved / "policy.json").exists(),
        out,
    )

print(f"\n{passed} live checks passed, {len(failures)} failed")
if failures:
    print("Failed:\n  - " + "\n  - ".join(failures))
    sys.exit(1)
