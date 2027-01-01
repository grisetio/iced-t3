"""Live checks for checks.<system>.module-tests.

Reads the plan written by tests/modules/default.nix. Every path in it was
built natively, so the pinned T3 runtime, t3-oracle and the feature scanner
run on this host.
"""

import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ABSENT = {"__iced_t3_absent__": True}

plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, os.path.join(plan["src"], "tests"))
from test_manifest_schema import Draft202012Validator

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
                "OPENSSL_CONF=/dev/null",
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
fetch_default = introspection["defaults"].get("automaticGitFetchInterval", {})
expect_fetch_absent = fetch_default.get("hasDefault") is True and fetch_default.get("value") == 30000
check(
    "minimal: automaticGitFetchInterval persisted forms match runtime default",
    fetch["mode"] == "default"
    and 30000 in fetch["expectedPersistedForms"]
    and ((ABSENT in fetch["expectedPersistedForms"]) == expect_fetch_absent),
    json.dumps(fetch),
)
check("minimal: branchNamePrefix is enforced", ops[("branchNamePrefix",)]["mode"] == "enforce")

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
    ("automaticGitFetchInterval",),
    ("branchNamePrefix",),
    ("sidebarAutoSettleAfterDays",),
    ("storageCleanup",),
    ("disabledSkills",),
    ("updateChannel",),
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
logs_default = introspection["defaults"].get("storageCleanup.logsAfterDays", {})
wm_default = introspection["defaults"].get("storageCleanup.worktreeOnMerge", {})
expected_leaf_forms = {
    "logsAfterDays": [14, ABSENT] if logs_default.get("hasDefault") and logs_default.get("value") == 14 else [14],
    "worktreeOnMerge": [False, ABSENT] if wm_default.get("hasDefault") and wm_default.get("value") is False else [False],
}
check(
    "full: storageCleanup leaves accept absence only at T3's default",
    leaf_forms == expected_leaf_forms,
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
default_theme = ops[("defaultTheme",)]
expected_dep = "sha256:" + hashlib.sha256(
    json.dumps({"background": None, "id": "nord-frost", "json": nord_hash}, separators=(",", ":"), sort_keys=True).encode()
).hexdigest()
check(
    "full: defaultTheme carries v2 stampPath, coupledGroup, and dependencyHash",
    default_theme.get("stampPath") == ["defaultThemeSetAt"]
    and default_theme.get("coupledGroup") == "appearance-theme"
    and default_theme.get("absorbLegacyUnitPaths") == [["defaultThemeSetAt"]]
    and default_theme.get("dependencyHash") == expected_dep,
    json.dumps(default_theme),
)
check(
    "full: migrations survive compilation",
    [m["kind"] for m in full["migrations"]]
    == ["importLegacySeedLedger", "removeKey", "reconcileDenseDefaults"],
)

preference_ops = [op for op in full["operations"] if op["path"][:1] == ["providerModelPreferences"]]
preference_manifest = {
    **{k: full[k] for k in ("schemaVersion", "runtimeVersion", "defaults") if k in full},
    **({k: full[k] for k in ("nullableAncestors", "capabilities") if k in full}),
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
        rc1, out1 = run([plan["reconcilerBin"], "apply", "--state-dir", str(state), "--manifest", str(manifest_path)])
        assert rc1 == 0, out1
        first = json.loads(settings.read_text(encoding="utf-8"))
        retired = {**manifest, "operations": [op for op in manifest["operations"] if op["path"][1] != "codex"]}
        manifest_path.write_text(json.dumps(retired), encoding="utf-8")
        rc2, out2 = run([plan["reconcilerBin"], "apply", "--state-dir", str(state), "--manifest", str(manifest_path)])
        assert rc2 == 0, out2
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



def with_empty_options(value):
    """The entry as a T3 runtime with hiddenOptionValues saves it again."""
    return {**value, "hiddenOptionValues": {}}


codex_op = next(op for op in preference_ops if op["path"][1] == "codex")
check(
    "full: preferences without hiddenOptionValues also accept the empty object T3 saves",
    all(op["expectedPersistedForms"] == [op["value"], with_empty_options(op["value"])] for op in preference_ops),
    json.dumps(preference_ops),
)


def codex_preferences(value, mode="default", forms=None):
    return [{**codex_op, "mode": mode, "value": value, "expectedPersistedForms": forms or [value]}]


class PreferenceProfile:
    def __init__(self, scratch, entries):
        self.manifest = Path(scratch, "manifest.json")
        self.state = Path(scratch, "userdata")
        self.state.mkdir(mode=0o700)
        self.settings = self.state / "settings.json"
        self.save(entries)

    def save(self, entries):
        self.settings.write_text(json.dumps({"providerModelPreferences": entries}), encoding="utf-8")
        self.settings.chmod(0o600)

    def apply(self, operations):
        self.manifest.write_text(json.dumps({**preference_manifest, "operations": operations}), encoding="utf-8")
        rc, out = run([plan["reconcilerBin"], "apply", "--state-dir", str(self.state), "--manifest", str(self.manifest)])
        assert rc == 0, out
        return json.loads(self.settings.read_text(encoding="utf-8"))["providerModelPreferences"]


def hiding(*values):
    return {"hiddenModels": [], "hiddenOptionValues": {"gpt-6-luna": {"reasoningEffort": list(values)}}, "modelOrder": []}


with tempfile.TemporaryDirectory() as scratch:
    siblings = {"claudeWork": hiding("max")}
    profile = PreferenceProfile(scratch, siblings)
    for label, operations, expected in [
        ("apply", codex_preferences(hiding("low")), hiding("low")),
        ("update", codex_preferences(hiding("low", "high")), hiding("low", "high")),
    ]:
        live = profile.apply(operations)
        check(f"preferences: hiddenOptionValues {label}", live == {**siblings, "codex": expected}, json.dumps(live))
    edited = {**siblings, "codex": hiding("medium")}
    profile.save(edited)
    live = profile.apply(codex_preferences(hiding("low")))
    check("preferences: default mode keeps edited hiddenOptionValues", live == edited, json.dumps(live))
    live = profile.apply(codex_preferences(hiding("low"), mode="enforce"))
    check("preferences: enforce mode replaces edited hiddenOptionValues", live == {**siblings, "codex": hiding("low")}, json.dumps(live))
    live = profile.apply([])
    check("preferences: retiring hiddenOptionValues keeps the other entries", live == siblings, json.dumps(live))

with tempfile.TemporaryDirectory() as scratch:
    siblings = {"claudeWork": with_empty_options(USER_PREFS)}
    profile = PreferenceProfile(scratch, {**siblings, "codex": with_empty_options(codex_op["value"])})
    before = profile.settings.read_bytes()
    profile.apply([codex_op])
    check("preferences: an added empty hiddenOptionValues is not a user edit", profile.settings.read_bytes() == before)
    updated = {"hiddenModels": ["gpt-older"], "modelOrder": []}
    update = codex_preferences(updated, forms=[updated, with_empty_options(updated)])
    live = profile.apply(update)
    check("preferences: a later Nix update still applies over it", live == {**siblings, "codex": updated}, json.dumps(live))
    profile.save({**siblings, "codex": with_empty_options(updated)})
    before = profile.settings.read_bytes()
    profile.apply(update)
    check("preferences: a second save by T3 stays unchanged", profile.settings.read_bytes() == before)
    live = profile.apply([])
    check("preferences: an entry T3 saved again is still retired", live == siblings, json.dumps(live))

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
check("full: wrapper does not set OPENSSL_CONF", "OPENSSL_CONF" not in wrapper, wrapper)
for command in ["diff", "adopt"]:
    text = Path(full_plan[command]).read_text(encoding="utf-8")
    check(
        f"full: iced-t3-{command} runs t3-reconcile {command}",
        f"/bin/t3-reconcile {command} --state-dir {full_plan['stateDir']} --manifest {manifest_path} \"$@\"" in text,
        text,
    )

CLI_ENV = ("ICED_T3_STATE_DIR", "ICED_T3_MANIFEST", "ICED_T3_INTROSPECTION", "ICED_T3_RECONCILER")


def cli_wrapper(path):
    """Exports and exec line of a Home Manager iced-t3 wrapper."""
    exports, execs = {}, []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        words = shlex.split(line)
        if words[:1] == ["export"] and len(words) == 2 and "=" in words[1]:
            name, value = words[1].split("=", 1)
            exports[name] = value
        elif words[:1] == ["exec"]:
            execs.append(words[1:])
    return exports, execs


def check_cli_wrapper(label, fixture):
    path = fixture["cli"]
    exports, execs = cli_wrapper(path)
    check(f"{label}: iced-t3 wrapper is executable", os.access(path, os.X_OK))
    check(
        f"{label}: iced-t3 wrapper exports exactly the iced-t3 environment",
        set(exports) == set(CLI_ENV),
        json.dumps(exports),
    )
    check(
        f"{label}: iced-t3 wrapper points at the profile, manifest, introspection and reconciler",
        exports.get("ICED_T3_STATE_DIR") == fixture["stateDir"]
        and exports.get("ICED_T3_MANIFEST") == fixture["compiled"]
        and exports.get("ICED_T3_INTROSPECTION") == plan["introspection"]
        and exports.get("ICED_T3_RECONCILER") == fixture["reconciler"],
        json.dumps(exports),
    )
    check(
        f"{label}: iced-t3 wrapper execs the packaged CLI with its arguments",
        len(execs) == 1
        and len(execs[0]) == 2
        and execs[0][0].endswith("/bin/iced-t3")
        and execs[0][0] != path
        and execs[0][1] == "$@"
        and Path(execs[0][0]).is_file(),
        json.dumps(execs),
    )


owner_db_exports, _ = cli_wrapper(plan["ownerDb"]["cli"])
check(
    "v2: iced-t3 wrapper exports ICED_T3_SERVER_OWNER_DB when serverOwnerDb is set",
    owner_db_exports.get("ICED_T3_SERVER_OWNER_DB") == plan["ownerDb"]["serverOwnerDb"],
    json.dumps(owner_db_exports),
)


def run_cli(fixture, args, scratch, **extra_env):
    env = {"HOME": scratch, "PATH": "/usr/bin:/bin", "NO_COLOR": "1", **extra_env}
    res = subprocess.run([fixture["cli"], *args], text=True, capture_output=True, env=env, cwd=scratch)
    return res.returncode, res.stdout, res.stderr


cli_plan = plan["cli"]
check_cli_wrapper("full", full_plan)
for label, fixture in cli_plan.items():
    check_cli_wrapper(f"cli-{label}", fixture)

real = cli_plan["real"]
with tempfile.TemporaryDirectory() as scratch:
    rc, out, err = run_cli(real, ["settings", "--json"], scratch)
    try:
        report = json.loads(out)
    except ValueError:
        report = None
    check("cli: iced-t3 settings --json prints JSON", rc == 0 and isinstance(report, dict), out + err)
    if isinstance(report, dict):
        count = report.get("settingCount")
        check(
            "cli: iced-t3 settings reports the runtime's settings",
            isinstance(count, int) and count >= 100 and count == introspection["settingCount"],
            repr(count),
        )
        rows = {
            row["name"]: row
            for row in report.get("settings", [])
            if isinstance(row, dict) and "name" in row
        }
        check(
            "cli: iced-t3 settings shows automaticGitFetchInterval owned as default",
            rows.get("automaticGitFetchInterval", {}).get("ownership") == "default",
            json.dumps(rows.get("automaticGitFetchInterval")),
        )
        check(
            "cli: iced-t3 settings shows branchNamePrefix owned as enforce",
            rows.get("branchNamePrefix", {}).get("ownership") == "enforce",
            json.dumps(rows.get("branchNamePrefix")),
        )

SECRET = "sk-iced-t3-module-canary-7f3a9c"
TOKEN = "ghp_icedT3ModuleCanary0123456789abcdef"
with tempfile.TemporaryDirectory() as scratch:
    state = Path(scratch, "userdata")
    state.mkdir(mode=0o700)
    settings = state / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "automaticGitFetchInterval": 30000,
                "branchNamePrefix": "t3",
                "sidebarAutoSettleAfterDays": 3,
                "providerInstances": {"work": {"driver": "codex", "config": {"apiKey": SECRET}}},
                "sourceControlHosts": {"github": {"token": TOKEN}},
            }
        ),
        encoding="utf-8",
    )
    settings.chmod(0o600)
    before = settings.read_bytes()
    rc, out, err = run_cli(real, ["freeze", "--state-dir", str(state), "--format", "json"], scratch)
    try:
        frozen = json.loads(out)
    except ValueError:
        frozen = None
    check("cli: iced-t3 freeze --format json prints JSON", rc == 0 and isinstance(frozen, dict), out + err)
    unmanaged = frozen.get("unmanaged", []) if isinstance(frozen, dict) else []
    sidebar_units = [
        u for u in unmanaged if isinstance(u, dict) and u.get("target") == "serverSettings" and u.get("path") == ["sidebarAutoSettleAfterDays"]
    ]
    check(
        "cli: iced-t3 freeze captures an unmanaged setting",
        len(sidebar_units) == 1 and sidebar_units[0].get("value") == 3,
        out,
    )
    check(
        "cli: iced-t3 freeze never prints secrets",
        SECRET not in out + err and TOKEN not in out + err,
        out + err,
    )
    check("cli: iced-t3 freeze leaves settings.json untouched", settings.read_bytes() == before)


def forwarded(argv):
    """(command, --state-dir/--manifest values, other arguments) of a reconciler call."""
    if not argv:
        return None
    options, rest, args = {}, [], iter(argv[1:])
    for arg in args:
        if arg in ("--state-dir", "--manifest"):
            options[arg] = next(args, None)
        else:
            rest.append(arg)
    return argv[0], options, sorted(rest)


recording = cli_plan["recording"]
for args, status in [(["diff", "--json"], 3), (["adopt", "--all"], 0), (["adopt", "--all"], 7)]:
    with tempfile.TemporaryDirectory() as scratch:
        record = Path(scratch, "argv")
        rc, out, err = run_cli(
            recording, args, scratch, ICED_T3_TEST_RECORD=str(record), ICED_T3_TEST_EXIT=str(status)
        )
        argv = record.read_bytes().decode().split("\0")[:-1] if record.exists() else None
    expected = (
        args[0],
        {"--state-dir": recording["stateDir"], "--manifest": recording["compiled"]},
        sorted(args[1:]),
    )
    check(
        f"cli: iced-t3 {' '.join(args)} forwards exactly to t3-reconcile {args[0]}",
        forwarded(argv) == expected,
        f"argv={argv!r}\n{out}{err}",
    )
    check(
        f"cli: iced-t3 {' '.join(args)} propagates exit status {status}",
        rc == status,
        f"rc={rc}\n{out}{err}",
    )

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

darwin = plan["darwin"]
for key in ["policyFile", "homePolicyFile"]:
    check(f"darwin: {key} has a valid policy document", load(darwin[key])["organization"] == "Iced Test Corp")
    rc, out = run_t3_policy_check(darwin[key])
    check(f"darwin: t3 policy check accepts {key}", rc == 0, out)


def localize(script, root):
    original = 'dir="/Library/Application Support/T3Code"'
    assert script.count(original) == 1, script
    script = script.replace(original, f'dir="{root}"')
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
