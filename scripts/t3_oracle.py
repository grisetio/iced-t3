#!/usr/bin/env python3
"""Compile iced-t3 manifests against the selected T3 runtime, without user state."""

import argparse
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

ABSENT = {"__iced_t3_absent__": True}
MODES = ("enforce", "default", "seedOnce")
TARGETS = {
    "serverSettings": "json-object",
    "desktopSettings": "json-object",
    "clientSettings": "json-object",
    "keybindings": "json-array",
    "themes": "theme-files",
}
RETIRE = {
    "atomic": ("none", "removeKey"),
    "leaves": ("none", "removeKey"),
    "recordEntry": ("none", "removeEntryIfOwned", "removeKey"),
    "setMembers": ("none", "removeOwnedMembers", "removeKey"),
    "keybindingRules": ("none", "removeOwnedMembers"),
}
RESERVED_THEMES = {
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
}


DEFAULT_DISABLED_DRIVERS = frozenset(
    {"cursor", "fx", "kiro", "muse", "pi", "opencode", "antigravity"}
)
ALWAYS_DISABLED_DRIVERS = frozenset({"grok"})
ATOMIC_SPARSE_ROOTS = frozenset(
    {"backgroundActivity", "providerModelPreferences", "worktreeCleanup"}
)
KEY_ALIASES = {
    "esc": "escape",
    "space": " ",
}
AUTH_HEADERS = frozenset({"authorization", "proxy-authorization"})
MODIFIER_ALIASES = {
    "mod": "mod",
    "meta": "meta",
    "cmd": "meta",
    "command": "meta",
    "super": "meta",
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "option": "alt",
    "opt": "alt",
    "shift": "shift",
}
MODIFIER_ORDER = ("mod", "ctrl", "alt", "shift", "meta")


class OracleError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise OracleError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def fields(value, where, required, optional=()):
    require(isinstance(value, dict), f"{where}: expected an object")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    require(not missing, f"{where}: missing {', '.join(sorted(missing))}")
    require(not extra, f"{where}: unknown field(s) {', '.join(sorted(extra))}")


def canonical(value):
    # JSON comparison, not Python equality (True and 1 are distinct).
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def parse_json(text, where):
    def number(token):
        value = float(token)
        require(math.isfinite(value), f"{where}: invalid JSON number")
        return value

    def unique_object(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"{where}: duplicate JSON key")
        return obj

    try:
        return json.loads(
            text,
            parse_constant=number,
            parse_float=number,
            object_pairs_hook=unique_object,
        )
    except (ValueError, UnicodeError) as error:
        raise OracleError(f"{where}: invalid JSON") from error


def read_json(path):
    return parse_json(path.read_bytes(), str(path))


def write_json(value, path):
    data = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if path is None:
        sys.stdout.write(data)
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        tmp = Path(staging, "output.json")
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, path)


def run_t3(binary, *args, policy=None):
    with tempfile.TemporaryDirectory() as root:
        home, config, data = (Path(root, name) for name in ("home", "config", "data"))
        for directory in (home, config, data):
            directory.mkdir()
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config),
            "XDG_DATA_HOME": str(data),
            "NO_COLOR": "1",
            "PATH": "/usr/bin:/bin",
        }
        # policy check echoes values even on success. Never inherit its stdout.
        return subprocess.run(
            [binary, *args],
            check=False,
            env=env,
            encoding="utf-8",
            input=canonical(policy) if policy is not None else None,
            stdout=subprocess.DEVNULL if policy is not None else subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


def t3_output(binary, *args):
    result = run_t3(binary, *args)
    require(result.returncode == 0, f"t3 {' '.join(args)} exited {result.returncode}")
    return result.stdout


def is_secret_provider_ref(value):
    return (
        isinstance(value, dict)
        and set(value.keys()) == {"provider", "reference"}
        and nonempty(value["provider"])
        and nonempty(value["reference"])
    )


def has_url_userinfo(value):
    if not isinstance(value, str):
        return False
    trimmed = value.strip()
    if not re.match(r"https?://", trimmed, re.IGNORECASE):
        return False
    try:
        parsed = urlsplit(trimmed)
    except ValueError:
        return bool(re.match(r"https?://[^/?#@]+@", trimmed, re.IGNORECASE))
    return parsed.username is not None or parsed.password is not None


def check_secrets(path, value, where):
    """Match logical settings paths, whether supplied whole or as a sub-operation."""

    def matches(*pattern):
        return len(path) == len(pattern) and all(
            part == "*" or part == key for part, key in zip(pattern, path)
        )

    if is_secret_provider_ref(value):
        return
    if has_url_userinfo(value):
        raise OracleError(f"{where}: plaintext secret forbidden at {'.'.join(path)}")

    sensitive = (
        matches("cloudSpeechCredentials", "*")
        or (
            len(path) == 4
            and path[0] == "providerInstances"
            and path[2] == "config"
            and path[3] in ("serverPassword", "apiKey", "accessToken", "apiToken", "token")
        )
        or matches("mcpServers", "*", "transport", "oauth", "clientSecret", "value")
        or matches("mcpServers", "*", "transport", "oauth", "clientSecret")
        or (
            len(path) >= 4
            and path[0] == "mcpServers"
            and path[-2] == "headers"
            and path[-1].strip().lower() in AUTH_HEADERS
        )
        or matches("textGenerators", "*", "apiKey")
        or matches("usageLimitSources", "*", "managementKey")
        or (
            len(path) == 3
            and path[0] == "easDeviceHosts"
            and path[2] in ("accessToken", "token", "apiToken")
        )
        or matches("simlockDeviceHosts", "*", "agentToken")
        or (
            len(path) == 3
            and path[0] == "sourceControlHosts"
            and path[2]
            in (
                "token",
                "accessToken",
                "apiToken",
                "personalAccessToken",
                "appPassword",
                "password",
            )
        )
        or (
            len(path) == 4
            and path[0] == "sourceControlHosts"
            and path[2] in ("tokens", "signIns")
        )
    )
    if (
        sensitive
        and not isinstance(value, (dict, list))
        and value not in (None, "")
    ):
        raise OracleError(f"{where}: plaintext secret forbidden at {'.'.join(path)}")
    if isinstance(value, dict):
        is_auth_header = (
            len(path) >= 4
            and path[0] == "mcpServers"
            and path[-2] == "headers"
            and isinstance(value.get("name"), str)
            and value["name"].strip().lower() in AUTH_HEADERS
        )
        raw_val = value.get("value")
        if (
            (value.get("sensitive") is True or is_auth_header)
            and not is_secret_provider_ref(raw_val)
            and raw_val not in (None, "", [], {})
        ):
            raise OracleError(
                f"{where}: plaintext secret forbidden at {'.'.join(path)}.value"
            )
        for key, child in value.items():
            check_secrets([*path, key], child, where)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            check_secrets([*path, str(index)], child, where)


def setting_path(name, where):
    parts = name.split(".")
    require(all(map(nonempty, parts)), f"{where}: empty setting path or segment")
    return parts


def runtime_version(binary):
    version = t3_output(binary, "--version").strip()
    match = re.fullmatch(r"(?:t3\s+)?v?(\d+\.\d+\.\d+(?:[-+][\w.+-]+)?)", version)
    require(match, "unexpected t3 --version format")
    return match[1]


def introspect(binary):
    version = runtime_version(binary)
    defaults = {}
    for number, line in enumerate(
        t3_output(binary, "policy", "settings").splitlines(), 1
    ):
        if not line.strip():
            continue
        where = f"t3 policy settings line {number}"
        require(" = " in line, f"{where}: malformed setting, expected ' = '")
        name, rhs = line.split(" = ", 1)
        path = setting_path(name, where)
        require(name not in defaults, f"{where}: duplicate setting {name}")
        entry = {"hasDefault": rhs != "(no default)"}
        if entry["hasDefault"]:
            entry["value"] = parse_json(rhs, where)
            check_secrets(path, entry["value"], where)
        defaults[name] = entry
    require(defaults, "t3 policy settings returned no settings")
    return {
        "schemaVersion": 1,
        "runtimeVersion": version,
        "settingCount": len(defaults),
        "defaults": defaults,
    }


def validate_defaults(defaults):
    require(isinstance(defaults, dict), "defaults must be an object")
    for name, entry in defaults.items():
        where = f"defaults.{name}"
        path = setting_path(name, where)
        fields(entry, where, ["hasDefault"], ["value"])
        require(
            entry["hasDefault"] is ("value" in entry),
            f"{where}: inconsistent hasDefault",
        )
        check_secrets(path, entry.get("value"), where)


def read_introspection(path):
    info = read_json(path)
    fields(
        info,
        "introspection",
        ["schemaVersion", "runtimeVersion", "settingCount", "defaults"],
    )
    require(
        type(info["schemaVersion"]) is int
        and info["schemaVersion"] == 1
        and nonempty(info["runtimeVersion"]),
        "invalid introspection version",
    )
    validate_defaults(info["defaults"])
    require(
        type(info["settingCount"]) is int
        and info["settingCount"] == len(info["defaults"]) > 0,
        "invalid introspection settingCount",
    )
    return info


def relative_path(value, where):
    require(
        nonempty(value)
        and not re.search(r"[\\\x00-\x1f]", value)
        and all(part not in ("", ".", "..") for part in value.split("/")),
        f"{where}: unsafe relative path",
    )
    path = Path(value)
    require(path.parts, f"{where}: empty relative path")
    return path


def validate_targets(targets):
    require(isinstance(targets, dict) and targets, "targets must be a non-empty object")
    paths = {}
    for target, spec in targets.items():
        where = f"targets.{target}"
        require(
            re.fullmatch("[a-zA-Z][a-zA-Z0-9_-]{0,63}", target),
            f"{where}: invalid target ID",
        )
        fields(
            spec, where, ["relativePath", "format", "permissions"], ["dirPermissions"]
        )
        require(
            spec["format"] in TARGETS.values()
            and TARGETS.get(target, spec["format"]) == spec["format"],
            f"{where}: invalid format",
        )
        for key in ("permissions", "dirPermissions"):
            if key in spec:
                require(
                    isinstance(spec[key], str) and re.fullmatch("0[0-7]{3}", spec[key]),
                    f"{where}: invalid {key}",
                )
        path = relative_path(spec["relativePath"], where)
        for previous, other in paths.items():
            require(
                path != previous
                and path not in previous.parents
                and previous not in path.parents,
                f"{where}: relativePath collides with targets.{other}",
            )
        paths[path] = target


def validate_path(path, where, minimum=1):
    require(
        isinstance(path, list) and len(path) >= minimum and all(map(nonempty, path)),
        f"{where}: path requires at least {minimum} non-empty string segments",
    )


def validate_migrations(migrations, targets):
    require(isinstance(migrations, list), "migrations must be an array")
    seen = set()
    for index, migration in enumerate(migrations):
        where = f"migrations[{index}]"
        fields(migration, where, ["id", "version", "kind", "target", "params"])
        key, version = migration["id"], migration["version"]
        require(
            nonempty(key) and type(version) is int and version >= 1,
            f"{where}: invalid id/version",
        )
        require((key, version) not in seen, f"{where}: duplicate migration id/version")
        seen.add((key, version))
        target, kind, params = (
            migration["target"],
            migration["kind"],
            migration["params"],
        )
        require(
            nonempty(target)
            and target in targets
            and targets[target]["format"] != "theme-files",
            f"{where}: unknown target or theme-files target",
        )
        if kind == "importLegacySeedLedger":
            fields(params, where, ["legacyRelativePath"], ["deleteAfterImport"])
            relative_path(params["legacyRelativePath"], where)
            require(
                isinstance(params.get("deleteAfterImport", False), bool),
                f"{where}: deleteAfterImport must be boolean",
            )
        else:
            require(
                kind in ("removeKey", "removeRecordEntry"),
                f"{where}: unknown migration kind",
            )
            require(
                targets[target]["format"] == "json-object",
                f"{where}: expected json-object target",
            )
            fields(params, where, ["path"], ["onlyIfValueEquals"])
            validate_path(
                params["path"], where, 2 if kind == "removeRecordEntry" else 1
            )
            check_secrets(params["path"], params.get("onlyIfValueEquals"), where)


def validate_themes(themes, targets, check_files):
    require(
        isinstance(themes, dict) and len(themes) <= 32,
        "themes must be an object with at most 32 entries",
    )
    require(
        not themes or any(spec["format"] == "theme-files" for spec in targets.values()),
        "themes require a theme-files target",
    )
    remaining = 2 * 1024 * 1024
    for name, spec in themes.items():
        where = f"themes.{name}"
        require(
            re.fullmatch("[a-z0-9][a-z0-9-]{0,47}", name), f"{where}: invalid theme ID"
        )
        require(name not in RESERVED_THEMES, f"{where}: reserved theme ID")
        fields(spec, where, ["sourcePath", "contentHash"], ["mode", "retire"])
        require(spec.get("mode", "enforce") in MODES, f"{where}: invalid mode")
        require(
            spec.get("retire", "removeFile") in ("none", "removeFile"),
            f"{where}: invalid retire",
        )
        require(
            spec.get("mode") != "seedOnce" or spec.get("retire", "none") == "none",
            f"{where}: seedOnce requires retire=none",
        )
        source, digest = spec["sourcePath"], spec["contentHash"]
        require(
            nonempty(source)
            and source.startswith("/")
            and len(source) > 1
            and "\x00" not in source,
            f"{where}: sourcePath must be absolute",
        )
        require(
            isinstance(digest, str) and re.fullmatch("(sha256:)?[0-9a-f]{64}", digest),
            f"{where}: invalid contentHash",
        )
        path = Path(source)
        if not check_files and not path.exists():
            continue
        require(
            path.exists() and stat.S_ISREG(path.stat().st_mode),
            f"{where}: missing or non-regular theme file",
        )
        with path.open("rb") as file:
            data = file.read(remaining + 1)
        remaining -= len(data)
        require(remaining >= 0, "themes exceed the 2 MiB total limit")
        require(
            hashlib.sha256(data).hexdigest() == digest.removeprefix("sha256:"),
            f"{where}: SHA-256 hash mismatch",
        )
        theme = parse_json(data, where)
        require(
            isinstance(theme, dict) and nonempty(theme.get("name")),
            f"{where}: missing theme name",
        )
        require(
            theme.get("appearance") in ("light", "dark"), f"{where}: invalid appearance"
        )
        require(
            (isinstance(theme.get("colors"), dict) and theme["colors"])
            or (nonempty(theme.get("canvas")) and nonempty(theme.get("accent"))),
            f"{where}: expected colors or canvas and accent",
        )


def leaves(path, value):
    if isinstance(value, dict) and value:
        for key in sorted(value):
            require(nonempty(key), f"{'.'.join(path)}: empty leaf path segment")
            yield from leaves([*path, key], value[key])
    else:
        yield path, value


def reject_sentinel(value, where):
    if isinstance(value, dict):
        require(
            not (len(value) == 1 and value.get("__iced_t3_absent__") is True),
            f"{where}: reserved absence sentinel in value",
        )
        for child in value.values():
            reject_sentinel(child, where)
    elif isinstance(value, list):
        for child in value:
            reject_sentinel(child, where)


def describe(op):
    path = op["path"]
    return (
        f"operation {op['id']} ({op['target']}) path={json.dumps(path)} "
        f"[{'.'.join(path)}] source={op.get('source', '<unspecified>')}"
    )


def canonical_shortcut(shortcut):
    raw_parts = [part.strip().lower() for part in shortcut.split("+")]
    trailing_empty = 0
    while raw_parts and raw_parts[-1] == "":
        trailing_empty += 1
        raw_parts.pop()
    if trailing_empty == 2:
        raw_parts.append("+")
    tokens = [part for part in raw_parts if part]
    modifiers = set()
    keys = []
    for token in tokens:
        mapped = MODIFIER_ALIASES.get(token)
        if mapped is not None:
            modifiers.add(mapped)
        else:
            keys.append(KEY_ALIASES.get(token, token))
    ordered = [m for m in MODIFIER_ORDER if m in modifiers] + keys
    return "+".join(ordered)


def canonical_keybinding_identity(rule):
    command = rule["command"].strip()
    shortcut = canonical_shortcut(rule["key"])
    when = re.sub(r"\s+", " ", rule["when"].strip()) if "when" in rule else None
    return (command, shortcut, when)


def validate_rules(value, where):
    require(
        isinstance(value, list) and len(value) <= 256,
        f"{where}: expected at most 256 keybinding rules",
    )
    seen = set()
    for index, rule in enumerate(value):
        context = f"{where} rule {index}"
        fields(rule, context, ["key", "command"], ["when"])
        require(
            all(map(nonempty, rule.values())), f"{context}: expected non-empty strings"
        )
        identity = canonical_keybinding_identity(rule)
        require(identity not in seen, f"{where}: duplicate keybinding rule")
        seen.add(identity)


def validate_operation(op, index, targets):
    where = f"operations[{index}]"
    fields(
        op,
        where,
        ["id", "target", "path", "mode", "strategy", "value", "retire"],
        ["source", "allowExternalInstance", "expectedPersistedForms", "leafUnits"],
    )
    require(nonempty(op["id"]), f"{where}: invalid operation id")
    target, path, strategy, value = (
        op["target"],
        op["path"],
        op["strategy"],
        op["value"],
    )
    require(
        nonempty(target)
        and target in targets
        and targets[target]["format"] != "theme-files",
        f"{where} {op['id']}: unknown target or theme-files target",
    )
    array = targets[target]["format"] == "json-array"
    validate_path(path, where, 0 if array else 1)
    require(
        "source" not in op or nonempty(op["source"]),
        f"{where}: source must be a non-empty string",
    )
    where = describe(op)
    require(not array or path == [], f"{where}: json-array requires path []")
    require(
        target != "serverSettings" or "." not in path[0],
        f"{where}: split the setting into path segments",
    )
    require(
        isinstance(op.get("allowExternalInstance", False), bool),
        f"{where}: invalid allowExternalInstance",
    )
    require(op["mode"] in MODES, f"{where}: invalid mode")
    require(nonempty(strategy) and strategy in RETIRE, f"{where}: invalid strategy")
    require(
        op["mode"] != "seedOnce" or op["retire"] == "none",
        f"{where}: seedOnce requires retire=none",
    )
    require(
        op["retire"] in RETIRE[strategy], f"{where}: incompatible retire for {strategy}"
    )
    check_secrets(path, value, where)
    reject_sentinel(value, where)
    if array:
        require(
            strategy in ("atomic", "keybindingRules"),
            f"{where}: invalid strategy for json-array",
        )
        require(
            strategy != "atomic" or op["retire"] == "none",
            f"{where}: atomic array requires retire=none",
        )
        if target == "keybindings" or strategy == "keybindingRules":
            validate_rules(value, where)
    elif strategy == "keybindingRules":
        raise OracleError(f"{where}: keybindingRules requires a json-array")
    elif strategy == "recordEntry":
        require(
            len(path) >= 2 and isinstance(value, dict),
            f"{where}: recordEntry requires a record path and object",
        )
    elif strategy == "leaves":
        require(
            isinstance(value, dict) and value,
            f"{where}: leaves requires a non-empty object",
        )
    elif strategy == "setMembers":
        require(isinstance(value, list), f"{where}: setMembers requires an array")
        require(
            len({canonical(item) for item in value}) == len(value),
            f"{where}: duplicate set member",
        )

    forms = op.get("expectedPersistedForms", [])
    require(
        isinstance(forms, list), f"{where}: expectedPersistedForms must be an array"
    )
    for form in forms:
        if canonical(form) != canonical(ABSENT):
            check_secrets(path, form, where)
    if "leafUnits" in op:
        require(
            strategy == "leaves"
            and isinstance(op["leafUnits"], list)
            and op["leafUnits"],
            f"{where}: invalid leafUnits",
        )
        for unit in op["leafUnits"]:
            fields(unit, where, ["path", "value", "expectedPersistedForms"])
            validate_path(unit["path"], where)
            reject_sentinel(unit["value"], where)
            check_secrets(unit["path"], unit["value"], where)
            forms = unit["expectedPersistedForms"]
            require(
                isinstance(forms, list) and forms,
                f"{where}: invalid leaf expectedPersistedForms",
            )
            for form in forms:
                if canonical(form) != canonical(ABSENT):
                    check_secrets(unit["path"], form, where)


def validate_operations(operations, targets):
    require(isinstance(operations, list), "operations must be an array")
    ids = set()
    owned = []
    for index, op in enumerate(operations):
        validate_operation(op, index, targets)
        require(op["id"] not in ids, f"{describe(op)}: duplicate operation id")
        ids.add(op["id"])
        owned.append((op["path"], op))
        if op["strategy"] == "leaves":
            owned.extend((path, op) for path, _ in leaves(op["path"], op["value"]))

    # Process shorter paths first so each possible owner is already indexed.
    owners = {}
    for path, op in sorted(owned, key=lambda pair: len(pair[0])):
        for length in range(len(path) + 1):
            other = owners.get((op["target"], tuple(path[:length])))
            if other is not None and other is not op:
                raise OracleError(
                    f"overlapping paths: {describe(other)} conflicts with {describe(op)}"
                )
        owners[op["target"], tuple(path)] = op


CLIENT_BOOLS = {
    "confirmThreadDelete",
    "confirmThreadArchive",
    "confirmTerminalClose",
    "confirmThreadUnpin",
    "diffFilesCollapsed",
    "diffIgnoreWhitespace",
    "fontSmoothing",
    "composerRichTextEnabled",
    "pullRequestLinksOpenInApp",
    "proactivePanelsEnabled",
    "showSkillsInSlashMenu",
    "boringSidebarEnabled",
    "threadPopoutWindowsEnabled",
    "usageLimitsShowUsed",
    "inAppNotificationsEnabled",
    "loadBalancingEnabled",
}
CLIENT_NUMBERS = {
    "glassOpacity",
    "appearanceContrast",
    "panelAnimationDurationMs",
    "fontSizeInterface",
    "fontSizePrompt",
    "fontSizeCode",
    "fontSizeTerminal",
}
CLIENT_CHOICES = {
    "sendShortcut": ("enter", "mod-enter-multiline", "mod-enter"),
    "followUpBehavior": ("queue", "steer"),
    "diffLayout": ("stacked", "unified", "split"),
    "timestampFormat": ("locale", "12-hour", "24-hour"),
}


def validate_ui_setting(op):
    client = op["target"] == "clientSettings"
    key = op["path"][0]
    value = op["value"] if len(op["path"]) == 1 else {}
    if key in (
        CLIENT_BOOLS
        if client
        else {"autoUpdate", "launchAtLogin", "hardwareAcceleration"}
    ):
        require(isinstance(value, bool), f"{describe(op)}: expected boolean")
    elif key == "confirmQuit" or (not client and key == "updateChannel"):
        require(nonempty(value), f"{describe(op)}: expected non-empty string")
    elif client and key in CLIENT_NUMBERS:
        require(type(value) in (int, float), f"{describe(op)}: expected number")
    elif client and key in CLIENT_CHOICES:
        require(value in CLIENT_CHOICES[key], f"{describe(op)}: invalid {key}")


def string_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def validate_models(models, where):
    require(isinstance(models, list), f"{where}: expected a list of models")
    seen = set()
    for model in models:
        if isinstance(model, dict):
            slug = model.get("slug")
            require(
                isinstance(model.get("name", ""), str), f"{where}: invalid model name"
            )
            require(
                isinstance(model.get("capabilities", {}), dict),
                f"{where}: invalid capabilities",
            )
        else:
            slug = model
        require(nonempty(slug), f"{where}: expected a non-empty model slug")
        require(slug not in seen, f"{where}: duplicate model slug")
        seen.add(slug)


def valid_http_url(value):
    if not isinstance(value, str):
        return False
    if not value:
        return True
    if any(ch.isspace() for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return True


def validate_config(config, where):
    require(isinstance(config, dict), f"{where}: expected an object")
    for key, value in config.items():
        field = f"{where}.{key}"
        if key in (
            "binaryPath",
            "homePath",
            "shadowHomePath",
            "commandPath",
            "authMethodId",
            "launchArgs",
        ):
            require(
                isinstance(value, str) and "\x00" not in value,
                f"{field}: expected a string without NUL",
            )
        elif key == "commandArgs":
            require(string_list(value), f"{field}: expected a list of strings")
        elif key in ("serverUrl", "apiEndpoint"):
            require(
                valid_http_url(value),
                f"{field}: expected an empty string or valid HTTP(S) URL",
            )
        elif key == "customModels":
            validate_models(value, field)
        elif key == "enabled":
            require(isinstance(value, bool), f"{field}: expected boolean")
        elif key == "autoCompactWindow":
            require(
                valid_auto_compact_window(value),
                f"{field}: expected an empty string, an integer in 100000..1000000 "
                "(as a digit string without leading zeros or number), or null",
            )


def valid_auto_compact_window(value):
    """T3 stores the window as a digit string; "" means the provider default."""
    if value is None or value == "":
        return True
    if isinstance(value, str):
        return bool(re.fullmatch(r"[1-9][0-9]*", value)) and 100_000 <= int(value) <= 1_000_000
    return type(value) is int and 100_000 <= value <= 1_000_000


def provider_policy_value(name, instance, contributors):
    where = "; ".join(map(describe, contributors)) + f": providerInstances.{name}"
    require(
        nonempty(name) and isinstance(instance, dict),
        f"{where}: expected a named instance object",
    )
    require(
        nonempty(instance.get("driver")), f"{where}: explicit non-empty driver required"
    )
    require(
        isinstance(instance.get("enabled", True), bool),
        f"{where}.enabled: expected boolean",
    )
    require(
        isinstance(instance.get("displayName", ""), str),
        f"{where}.displayName: expected string",
    )
    environment = instance.get("environment", [])
    require(isinstance(environment, list), f"{where}.environment: expected array")
    for index, entry in enumerate(environment):
        field = f"{where}.environment[{index}]"
        fields(entry, field, ["name", "value"], ["sensitive"])
        require(
            nonempty(entry["name"])
            and isinstance(entry["value"], str)
            and isinstance(entry.get("sensitive", False), bool),
            f"{field}: invalid environment entry",
        )
    validate_config(instance.get("config", {}), f"{where}.config")
    return instance


def validate_model_preferences(key, prefs, where):
    fields(prefs, where, ["hiddenModels", "modelOrder"])
    require(
        nonempty(key) and all(map(string_list, prefs.values())),
        f"{where}: invalid model preferences",
    )


def validate_preferences(op):
    """Whole nullable object (atomic) or one instance entry (recordEntry)."""
    where = describe(op)
    path, value = op["path"], op["value"]
    if len(path) == 2:
        require(
            op["strategy"] == "recordEntry",
            f"{where}: manage providerModelPreferences.<id> with recordEntry",
        )
        validate_model_preferences(path[1], value, where)
        return
    require(
        len(path) == 1,
        f"{where}: manage providerModelPreferences as a whole or per instance",
    )
    if value is not None:
        require(
            isinstance(value, dict), f"{where}: expected a preferences object or null"
        )
        for key, prefs in value.items():
            validate_model_preferences(key, prefs, where)


def model_selections(path, value):
    if path[-1].endswith("ModelSelection"):
        yield path, value
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from model_selections([*path, key], child)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from model_selections([*path, str(index)], child)


def disabled(instance):
    if not isinstance(instance, dict):
        return False
    config = instance.get("config")
    return instance.get("enabled") is False or (
        isinstance(config, dict) and config.get("enabled") is False
    )


def provider_effectively_enabled(instance):
    if not isinstance(instance, dict):
        return False
    driver = instance.get("driver")
    if driver in ALWAYS_DISABLED_DRIVERS or disabled(instance):
        return False
    config = instance.get("config")
    inst_enabled = instance.get("enabled") if isinstance(instance.get("enabled"), bool) else None
    config_enabled = (
        config.get("enabled")
        if isinstance(config, dict) and isinstance(config.get("enabled"), bool)
        else None
    )
    if inst_enabled is not None:
        return inst_enabled
    if config_enabled is not None:
        return config_enabled
    return driver not in DEFAULT_DISABLED_DRIVERS


def validate_selections(op, providers, generators):
    require(
        not any(key.endswith("ModelSelection") for key in op["path"][:-1]),
        f"{describe(op)}: manage ModelSelection as a whole with atomic strategy",
    )
    for path, value in model_selections(op["path"], op["value"]):
        where = f"{describe(op)}: {'.'.join(path)}"
        require(
            op["strategy"] == "atomic",
            f"{where}: ModelSelection requires atomic strategy",
        )
        if value is None:
            continue
        fields(value, where, ["instanceId", "model"], ["options"])
        name = value["instanceId"]
        require(
            nonempty(name) and nonempty(value["model"]),
            f"{where}: expected non-empty instanceId and model",
        )
        options = value.get("options", [])
        require(isinstance(options, list), f"{where}: options must be an array")
        seen = set()
        for option in options:
            fields(option, where, ["id", "value"])
            require(
                nonempty(option["id"])
                and type(option["value"]) in (str, int, float, bool),
                f"{where}: invalid model option id or value",
            )
            require(option["id"] not in seen, f"{where}: duplicate option id")
            seen.add(option["id"])
        generator_allowed = path[-1] != "reviewGuideModelSelection"
        declared = name in providers or (generator_allowed and name in generators)
        require(
            declared or op.get("allowExternalInstance", False),
            f"{where}: undeclared instanceId {name}",
        )
        if name in providers:
            require(
                provider_effectively_enabled(providers[name]),
                f"{where}: disabled instanceId {name} (driver {providers[name].get('driver')!r} requires explicit enabled=true if not enabled by default)",
            )
        require(
            not (generator_allowed and disabled(generators.get(name))),
            f"{where}: disabled instanceId {name}",
        )


def insert(root, path, value):
    """Assemble disjoint paths. Overlap has already been ruled out."""
    for key in path[:-1]:
        root = root.setdefault(key, {})
    root[path[-1]] = value


@dataclass
class PolicyGroup:
    path: list[str]
    value: object
    operations: list[dict]

    def attribution(self):
        return (
            "; ".join(map(describe, self.operations))
            + f" (policy {'.'.join(self.path)})"
        )


def policy_groups(operations):
    settings = {}
    groups = []
    owners = {}
    whole_providers = None
    preference_entries = []
    for op in operations:
        path, value = op["path"], op["value"]
        insert(settings, path, value)
        if path[0] == "providerInstances":
            if len(path) == 1:
                require(
                    isinstance(value, dict),
                    f"{describe(op)}: providerInstances must be an object",
                )
                if op["strategy"] != "leaves":
                    whole_providers = op
                owners = {key: [op] for key in value}
            else:
                owners.setdefault(path[1], []).append(op)
        elif path[0] == "providerModelPreferences":
            validate_preferences(op)
            if len(path) == 1:
                groups.append(PolicyGroup(path, value, [op]))
            else:
                preference_entries.append(op)
        elif op["strategy"] == "leaves":
            groups.extend(PolicyGroup(p, v, [op]) for p, v in leaves(path, value))
        else:
            groups.append(PolicyGroup(path, value, [op]))

    providers = settings.get("providerInstances", {})
    generators = settings.get("textGenerators", {})
    for name, contributors in owners.items():
        value = provider_policy_value(name, providers[name], contributors)
        if whole_providers is None:
            groups.append(PolicyGroup(["providerInstances", name], value, contributors))
    if whole_providers is not None:
        groups.append(PolicyGroup(["providerInstances"], providers, [whole_providers]))
    if preference_entries:
        # T3 locks the nullable record as a whole, so check the assembled entries.
        groups.append(
            PolicyGroup(
                ["providerModelPreferences"],
                settings["providerModelPreferences"],
                preference_entries,
            )
        )
    for op in operations:
        if op["path"][0] == "textGenerators":
            require(
                isinstance(generators, dict),
                f"{describe(op)}: textGenerators must be an object",
            )
        validate_selections(
            op, providers, generators if isinstance(generators, dict) else {}
        )
    return groups


def policy_document(groups, companion):
    # If one literal key has dots, its siblings must share the same enclosing
    # value in the bulk document. T3 cannot lock a parent and a child together.
    folded = {
        g.path[0] for g in groups if any("." in segment for segment in g.path[1:])
    }
    needs_companion = any(
        g.path[0] == "storageCleanup"
        and (len(g.path) == 1 or g.path[1].startswith("worktree"))
        for g in groups
    )
    if needs_companion:
        folded.add("worktreeCleanup")
    values = {}
    for group in groups:
        path = group.path
        if path[0] in folded:
            insert(values, path, group.value)
        else:
            values[".".join(path)] = group.value
    if needs_companion:
        values.setdefault("worktreeCleanup", companion)
    return {
        "schemaVersion": 1,
        "organization": "iced-t3",
        "settings": {
            key: {"locked": True, "value": value} for key, value in values.items()
        },
    }


def policy_error(binary, groups, companion):
    result = run_t3(
        binary,
        "policy",
        "check",
        "/dev/stdin",
        policy=policy_document(groups, companion),
    )
    if result.returncode == 0:
        return None
    reason = re.split(r"\n\s*at\s+", result.stderr, maxsplit=1)[0].strip()
    if "ManagedPolicyFileError" in reason:
        reason = reason[reason.index("ManagedPolicyFileError") :]
    return reason or f"t3 policy check exited {result.returncode}"


def check_policy(binary, groups):
    if not groups:
        return
    declared = {}
    for group in groups:
        if group.path[0] == "worktreeCleanup":
            insert(declared, group.path, group.value)
    companion = declared.get("worktreeCleanup")
    bulk_error = policy_error(binary, groups, companion)
    if bulk_error is None:
        return
    errors = []
    for group in groups:
        error = policy_error(binary, [group], companion)
        if error is not None:
            errors.append(f"{group.attribution()}: {error}")
    if not errors:
        errors.append(f"cross-group policy error: {bulk_error}")
        errors.extend(group.attribution() for group in groups)
    raise OracleError("\n".join(errors))


def matches_default(defaults, path, value, composite):
    if any("." in part for part in path):
        return False
    key = ".".join(path)
    if key in defaults:
        entry = defaults[key]
        return entry["hasDefault"] and canonical(entry["value"]) == canonical(value)
    if not composite or not isinstance(value, dict):
        return False
    # Do not infer a sparse form from only the children with known defaults.
    # A missing override or ambiguous parent/child pair invalidates the whole.
    prefix = key + "."
    children = {}
    for name, entry in defaults.items():
        if name.startswith(prefix):
            parts = name[len(prefix) :].split(".")
            if not entry["hasDefault"] or any(
                prefix + ".".join(parts[:i]) in defaults for i in range(1, len(parts))
            ):
                return False
            insert(children, parts, entry["value"])
    return bool(children) and canonical(children) == canonical(value)


def sparse_composite(defaults, path, value):
    """Return T3's sparse persisted dict for composite server settings, or None."""
    if (
        not isinstance(value, dict)
        or not value
        or any("." in part for part in path)
        or path[-1].endswith("ModelSelection")
        or path[0] in ATOMIC_SPARSE_ROOTS
    ):
        return None
    key = ".".join(path)
    prefix = key + "."
    if not any(name.startswith(prefix) for name in defaults):
        return None
    stripped = {}
    for child_key, child_val in value.items():
        child_path = [*path, child_key]
        if matches_default(defaults, child_path, child_val, composite=True):
            continue
        if isinstance(child_val, dict):
            sub_sparse = sparse_composite(defaults, child_path, child_val)
            if sub_sparse is not None:
                if sub_sparse:
                    stripped[child_key] = sub_sparse
                continue
        stripped[child_key] = child_val
    return stripped


def enrich(op, defaults):
    def forms(path, value, composite=False):
        result = [value]
        seen = {canonical(value)}
        if op["target"] == "serverSettings":
            if matches_default(defaults, path, value, composite):
                result.append(ABSENT)
                seen.add(canonical(ABSENT))
            elif composite:
                sparse = sparse_composite(defaults, path, value)
                if sparse:
                    if canonical(sparse) not in seen:
                        result.append(sparse)
                        seen.add(canonical(sparse))
        return result

    path, value = op["path"], op["value"]
    result = dict(
        op, expectedPersistedForms=forms(path, value, op["strategy"] == "atomic")
    )
    if op["strategy"] == "leaves":
        result["leafUnits"] = [
            {"path": p, "value": v, "expectedPersistedForms": forms(p, v)}
            for p, v in leaves(path, value)
        ]
    return result


def check_schema(schema, value, *, raw):
    """Check the local v1 schema vocabulary. Never dereference external URLs."""
    require(
        isinstance(schema, dict)
        and isinstance(schema.get("$defs"), dict)
        and "rawManifest" in schema["$defs"],
        "expected a v1 schema with $defs.rawManifest",
    )
    definitions = schema["$defs"]
    types = {
        "object": dict,
        "array": list,
        "string": str,
        "integer": int,
        "boolean": bool,
    }
    keywords = {
        "$schema",
        "$defs",
        "$id",
        "$ref",
        "title",
        "description",
        "type",
        "const",
        "enum",
        "allOf",
        "not",
        "oneOf",
        "if",
        "then",
        "else",
        "properties",
        "required",
        "propertyNames",
        "patternProperties",
        "additionalProperties",
        "minProperties",
        "maxProperties",
        "minLength",
        "pattern",
        "minimum",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
    }

    def matches(rule, data):
        if isinstance(rule, bool):
            return rule
        require(
            isinstance(rule, dict) and not rule.keys() - keywords,
            "unsupported v1 schema rule",
        )
        if "$ref" in rule:
            ref = rule["$ref"]
            require(
                ref.startswith("#/$defs/") and ref[8:] in definitions,
                "unknown schema reference",
            )
            if not matches(definitions[ref[8:]], data):
                return False
        if "type" in rule and type(data) is not types.get(rule["type"]):
            return False
        if "const" in rule and canonical(rule["const"]) != canonical(data):
            return False
        if "enum" in rule and data not in rule["enum"]:
            return False
        if not all(matches(child, data) for child in rule.get("allOf", [])):
            return False
        if "not" in rule and matches(rule["not"], data):
            return False
        if (
            "oneOf" in rule
            and sum(matches(child, data) for child in rule["oneOf"]) != 1
        ):
            return False
        if "if" in rule:
            branch = "then" if matches(rule["if"], data) else "else"
            if not matches(rule.get(branch, True), data):
                return False
        if isinstance(data, dict):
            if (
                not rule.get("minProperties", 0)
                <= len(data)
                <= rule.get("maxProperties", len(data))
            ):
                return False
            if not data.keys() >= set(rule.get("required", [])):
                return False
            for key, child in data.items():
                if not matches(rule.get("propertyNames", True), key):
                    return False
                rules = [
                    item
                    for pattern, item in rule.get("patternProperties", {}).items()
                    if re.search(pattern, key)
                ]
                if key in rule.get("properties", {}):
                    rules.append(rule["properties"][key])
                if not all(
                    matches(r, child)
                    for r in rules or [rule.get("additionalProperties", True)]
                ):
                    return False
        if isinstance(data, list):
            if (
                not rule.get("minItems", 0)
                <= len(data)
                <= rule.get("maxItems", len(data))
            ):
                return False
            if rule.get("uniqueItems") and len(
                {canonical(item) for item in data}
            ) != len(data):
                return False
            return all(matches(rule.get("items", True), item) for item in data)
        if isinstance(data, str):
            return len(data) >= rule.get("minLength", 0) and (
                "pattern" not in rule or re.search(rule["pattern"], data) is not None
            )
        return type(data) is not int or data >= rule.get("minimum", data)

    try:
        valid = matches(definitions["rawManifest"] if raw else schema, value)
    except (AttributeError, KeyError, TypeError, re.error) as error:
        raise OracleError("malformed v1 manifest schema") from error
    require(
        valid,
        f"{'raw' if raw else 'compiled'} manifest does not satisfy the supplied schema",
    )


def compile_manifest(args):
    manifest = read_json(args.manifest)
    fields(
        manifest,
        "manifest",
        ["schemaVersion", "targets", "operations"],
        ["runtimeVersion", "themes", "migrations", "defaults"],
    )
    require(
        type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 1,
        "unsupported manifest schemaVersion (expected 1)",
    )
    targets, operations = manifest["targets"], manifest["operations"]
    themes, migrations = manifest.get("themes", {}), manifest.get("migrations", [])
    validate_targets(targets)
    validate_operations(operations, targets)
    validate_migrations(migrations, targets)
    validate_defaults(manifest.get("defaults", {}))
    validate_themes(themes, targets, args.check_theme_files)
    for op in operations:
        if op["target"] in ("clientSettings", "desktopSettings"):
            validate_ui_setting(op)
    groups = policy_groups(
        [op for op in operations if op["target"] == "serverSettings"]
    )

    if args.schema:
        schema = read_json(args.schema)
        check_schema(schema, manifest, raw=True)
    if args.introspection:
        info = read_introspection(args.introspection)
        actual_version = runtime_version(args.t3_bin)
        require(
            info["runtimeVersion"] == actual_version,
            f"introspection cache version {info['runtimeVersion']} does not match selected T3 runtime {actual_version}",
        )
    else:
        info = introspect(args.t3_bin)
    version = info["runtimeVersion"]
    require(
        manifest.get("runtimeVersion", version) == version,
        f"runtimeVersion mismatch: selected T3 runtime is {version}",
    )
    known_roots = {name.split(".", 1)[0] for name in info["defaults"]}
    unknown_root_ops = [
        op
        for op in operations
        if op["target"] == "serverSettings" and op["path"][0] not in known_roots
    ]
    policy_errors = []
    try:
        check_policy(args.t3_bin, groups)
    except OracleError as error:
        policy_errors = str(error).splitlines()
    for op in unknown_root_ops:
        attr = describe(op)
        if not any(attr in line for line in policy_errors):
            policy_errors.append(
                f"{attr}: setting root {op['path'][0]!r} is not present in t3 policy settings for runtime {version}"
            )
    if policy_errors:
        raise OracleError("\n".join(policy_errors))
    compiled = dict(
        manifest,
        runtimeVersion=version,
        themes=themes,
        migrations=migrations,
        defaults=info["defaults"],
        operations=[enrich(op, info["defaults"]) for op in operations],
    )
    if args.schema:
        check_schema(schema, compiled, raw=False)
    return compiled


def main():
    parser = argparse.ArgumentParser(prog="t3-oracle", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("introspect", "validate", "compile"):
        command = commands.add_parser(name)
        command.add_argument("--t3-bin", required=True)
        if name != "introspect":
            command.add_argument("--manifest", type=Path, required=True)
            command.add_argument("--schema", type=Path)
            command.add_argument("--introspection", type=Path)
            command.add_argument("--check-theme-files", action="store_true")
        if name != "validate":
            command.add_argument("--output", type=Path, required=name == "compile")
    args = parser.parse_args()
    try:
        if args.command == "introspect":
            write_json(introspect(args.t3_bin), args.output)
        else:
            compiled = compile_manifest(args)
            if args.command == "compile":
                write_json(compiled, args.output)
    except (OracleError, OSError, UnicodeError, RecursionError) as error:
        print(f"t3-oracle: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
