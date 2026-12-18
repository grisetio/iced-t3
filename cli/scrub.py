"""Secret, credential, and runtime-state scrubbing for ``iced-t3 freeze``.

Every live value passes through :class:`Scrubber` before it is compared or
rendered. Dropped values are only counted by category; no value, and no key
below a dropped location, ever reaches stdout, stderr, or an exception message.

The checks reuse ``scripts/t3_oracle.py`` (build-time secret oracle) and mirror
``modules/shared/secrets.nix`` (evaluation-time guards), then add freeze-only
rules for runtime auth and session state that T3 writes into its profile.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from reconciler.canonical import canonical_json

try:
    from scripts import t3_oracle
except ImportError:  # pragma: no cover - flat layout without the scripts package
    import t3_oracle  # type: ignore[no-redef]

CREDENTIALS = "credentials"
RUNTIME_AUTH = "runtime-auth"
PROJECT_OVERRIDES = "project-overrides"
BOOKKEEPING = "bookkeeping"
INVALID_PROVIDER = "invalid-provider"
INCOMPLETE = "incomplete-after-scrub"

DROP = object()

# -- Top-level roots that are never frozen ----------------------------------

ROOT_CATEGORIES: dict[str, str] = {
    "cloudSpeechCredentials": CREDENTIALS,
    "secretProviders": CREDENTIALS,
    "projectSettingsOverrides": PROJECT_OVERRIDES,
    "projectScriptOverrides": PROJECT_OVERRIDES,
    "deviceOnboardingCompleted": BOOKKEEPING,
    "githubStarPromptDismissed": BOOKKEEPING,
    "dismissedMcpSignIns": BOOKKEEPING,
    "providerDisplayNamesMigrated": BOOKKEEPING,
    "projectSettingsFolded": BOOKKEEPING,
    "defaultThemeSetAt": BOOKKEEPING,
    "defaultAppearanceSetAt": BOOKKEEPING,
    "previousWorktreesDirectories": BOOKKEEPING,
    "offeredSourceControlProviders": BOOKKEEPING,
}


def _norm(key: str) -> str:
    """Compare key names without case, ``-``, ``_``, or surrounding space."""
    return re.sub(r"[\s_-]", "", key).lower()


def _names(*names: str) -> frozenset[str]:
    return frozenset(_norm(name) for name in names)


# -- Key names that hold credentials or runtime auth state -------------------

GENERIC_CREDENTIAL_KEYS = _names(
    "apiKey",
    "apiToken",
    "accessToken",
    "refreshToken",
    "authToken",
    "bearerToken",
    "idToken",
    "privateKey",
    "clientSecret",
    "serverPassword",
    "password",
    "passwd",
    "personalAccessToken",
    "appPassword",
    "agentToken",
    "managementKey",
    "credentials",
    "sessionToken",
)
GENERIC_RUNTIME_KEYS = _names(
    "oauth",
    "oauthTokens",
    "oauthState",
    "authState",
    "sessionState",
    "cookies",
    "cookie",
)

# Extra keys dropped anywhere inside one record root (credential, runtime).
ROOT_KEYS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "sourceControlHosts": (
        _names(
            "token",
            "accessToken",
            "apiToken",
            "personalAccessToken",
            "appPassword",
            "password",
            "credentials",
        ),
        _names("tokens", "signIns", "oauth", "auth", "session"),
    ),
    "mcpServers": (
        _names("clientSecret", "accessToken", "refreshToken", "token", "tokens", "credentials"),
        frozenset(),
    ),
    "easDeviceHosts": (
        _names("accessToken", "token", "apiToken", "credentials"),
        _names("auth", "session"),
    ),
    "simlockDeviceHosts": (
        _names("agentToken", "accessToken", "token", "apiToken", "credentials"),
        _names("auth", "session"),
    ),
    "textGenerators": (
        _names("apiKey", "token", "accessToken", "apiToken", "password", "secret"),
        frozenset(),
    ),
    "usageLimitSources": (
        _names("managementKey", "apiKey", "token", "accessToken", "secret", "password"),
        frozenset(),
    ),
    "providerInstances": (
        _names(
            "serverPassword",
            "apiKey",
            "accessToken",
            "apiToken",
            "token",
            "password",
            "secret",
            "clientSecret",
            "privateKey",
            "bearerToken",
        ),
        _names(
            "auth",
            "oauth",
            "oauthTokens",
            "oauthState",
            "session",
            "sessions",
            "sessionState",
            "authState",
            "loginState",
            "credentials",
            "cookies",
            "tokens",
            "accountEmail",
            "signedIn",
        ),
    ),
}
# Record roots whose entries are dropped once scrubbing leaves them empty.
DROP_EMPTY_ENTRY_ROOTS = frozenset({"sourceControlHosts", "easDeviceHosts", "simlockDeviceHosts"})
# Any other key ending like this holds a credential when its value is a
# non-empty string ("githubToken", "dbPassword"); plurals such as "maxTokens"
# and non-string values such as booleans are left alone.
CREDENTIAL_SUFFIXES = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "privatekey",
    "accesskey",
    "secretkey",
    "credential",
    "credentials",
)
ARG_KEYS = _names("args", "launchArgs")
ENV_KEYS = _names("env", "environment")
HEADER_KEYS = _names("headers")

# -- Mirror of modules/shared/secrets.nix -------------------------------------

NON_SECRET_ENV_NAMES = frozenset(
    {"T3_CLAUDE_LATCH_CAP", "LATCH_AGENT_SOCKET", "CLAUDE_CODE_MAX_CONTEXT_TOKENS"}
)
NON_SECRET_ENV_PATTERNS = (".*_PUBLISHABLE_KEY", ".*_CLIENT_ID", ".*_TOKENS", ".*_TOKEN_LIMIT")
SECRET_ENV_NAMES = frozenset(
    {"T3CODE_AUTH_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
)
SECRET_ENV_PATTERN = (
    "(.*_)?(API_KEY|APIKEY|SECRET|SECRET_KEY|PASSWORD|PASSWD|ACCESS_TOKEN|AUTH_TOKEN"
    "|REFRESH_TOKEN|PRIVATE_KEY|BEARER_TOKEN|TOKEN)"
)
SECRET_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "x-auth-token",
        "x-access-token",
        "cookie",
    }
)
_URL_CREDS_ANY = re.compile(
    r"(.*[^A-Za-z0-9+.-])?[A-Za-z][A-Za-z0-9+.-]*://[^/?#@\s]*:[^/?#@\s]*@.*", re.S
)
_URL_CREDS_HTTP = re.compile(r"(.*[^A-Za-z0-9+.-])?[Hh][Tt][Tt][Pp][Ss]?://[^/?#@\s]+@.*", re.S)


def is_secret_env_name(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    upper = name.strip().upper()
    if upper in NON_SECRET_ENV_NAMES or any(
        re.fullmatch(pattern, upper) for pattern in NON_SECRET_ENV_PATTERNS
    ):
        return False
    return upper in SECRET_ENV_NAMES or re.fullmatch(SECRET_ENV_PATTERN, upper) is not None


def is_secret_header_name(name: Any) -> bool:
    return isinstance(name, str) and name.strip().lower() in SECRET_HEADER_NAMES


def is_secret_entry_name(name: Any, *, header: bool) -> bool:
    """True for env var or header names that carry credentials."""
    if not isinstance(name, str):
        return False
    if header:
        if is_secret_header_name(name):
            return True
        norm = _norm(name)
        return norm in GENERIC_CREDENTIAL_KEYS or norm.endswith(CREDENTIAL_SUFFIXES)
    if is_secret_env_name(name):
        return True
    upper = name.strip().upper()
    if upper in NON_SECRET_ENV_NAMES or any(
        re.fullmatch(pattern, upper) for pattern in NON_SECRET_ENV_PATTERNS
    ):
        return False
    norm = _norm(name)
    return norm in GENERIC_CREDENTIAL_KEYS or norm.endswith(CREDENTIAL_SUFFIXES)


def has_url_credentials(value: Any) -> bool:
    return isinstance(value, str) and (
        _URL_CREDS_ANY.fullmatch(value) is not None or _URL_CREDS_HTTP.fullmatch(value) is not None
    )


# -- Secret-looking strings ---------------------------------------------------

_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+")
SECRET_QUERY_NAMES = frozenset(
    {
        "token",
        "access_token",
        "api_key",
        "apikey",
        "secret",
        "password",
        "auth",
        "sig",
        "signature",
        "bearer",
        "key",
        "access_key",
        "jwt",
        "session",
    }
)
_SECRET_WORDS = (
    r"(?:token|api[-_]?key|apikey|api[-_]?token|access[-_]?token|auth[-_]?token|"
    r"refresh[-_]?token|bearer[-_]?token|password|passwd|secret|client[-_]?secret|"
    r"private[-_]?key|secret[-_]?key|access[-_]?key|management[-_]?key|bearer|credentials?)"
)
_SECRET_FLAG = re.compile(
    r"(?i)(?:^|[\s\"'])--?(?:[a-z0-9]+[-_])*" + _SECRET_WORDS + r"(?:=|\s+)(?!-)\S"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{4,}")
_SECRET_HEADER_LINE = re.compile(
    r"(?i)\b(?:proxy-authorization|authorization|x-api-key|api-key|x-auth-token|"
    r"x-access-token|cookie)\s*:\s*\S"
)
_ENV_ASSIGNMENT = re.compile(r"(?:^|[\s\"'])([A-Za-z_][A-Za-z0-9_]*)=(?=\S)")


def _secret_query_name(name: str) -> bool:
    lowered = name.strip().lower()
    return (
        lowered in SECRET_QUERY_NAMES
        or lowered.endswith("signature")
        or is_secret_env_name(lowered.replace("-", "_"))
    )


def has_url_secret_query(value: str) -> bool:
    for match in _URL_RE.finditer(value):
        try:
            parts = urlsplit(match.group(0))
            pairs = parse_qsl(parts.query, keep_blank_values=True) + parse_qsl(
                parts.fragment, keep_blank_values=True
            )
        except ValueError:
            return True
        if any(item and _secret_query_name(name) for name, item in pairs):
            return True
    return False


def is_secret_string(value: Any) -> bool:
    """True for strings carrying credentials in any common inline form."""
    if not isinstance(value, str):
        return False
    if has_url_credentials(value) or t3_oracle.has_url_userinfo(value):
        return True
    if has_url_secret_query(value):
        return True
    if _SECRET_FLAG.search(value) or _BEARER.search(value) or _SECRET_HEADER_LINE.search(value):
        return True
    return any(is_secret_env_name(m.group(1)) for m in _ENV_ASSIGNMENT.finditer(value))


def _populated(value: Any) -> bool:
    return value not in (None, "", [], {}) and not t3_oracle.is_secret_provider_ref(value)


# -- Scrubber -----------------------------------------------------------------


class Scrubber:
    """Remove secrets from live documents and remember where values were dropped.

    ``dropped`` holds ``(target, path)`` for every removed location, so callers
    can tell "removed by scrubbing" apart from "absent on disk".
    """

    def __init__(self) -> None:
        self.skipped: Counter[str] = Counter()
        self.dropped: set[tuple[str, tuple[str, ...]]] = set()

    def count(self, category: str, amount: int = 1) -> None:
        self.skipped[category] += amount

    def _drop(self, target: str, path: tuple[str, ...], category: str) -> object:
        self.skipped[category] += 1
        self.dropped.add((target, path))
        return DROP

    # Documents ---------------------------------------------------------------

    def scrub_document(self, target: str, root: Any) -> Any:
        if isinstance(root, dict):
            result = {}
            for key, value in root.items():
                category = ROOT_CATEGORIES.get(key)
                if category is not None:
                    self._drop(target, (key,), category)
                    continue
                key_category = self._key_category((), key, value)
                if key_category is not None and (key_category == RUNTIME_AUTH or _populated(value)):
                    self._drop(target, (key,), key_category)
                    continue
                scrubbed = self.scrub(target, (key,), value)
                if scrubbed is not DROP:
                    result[key] = scrubbed
            return result
        if isinstance(root, list):
            result_list = []
            for index, item in enumerate(root):
                scrubbed = self.scrub(target, (str(index),), item)
                if scrubbed is not DROP:
                    result_list.append(scrubbed)
            return result_list
        return root

    def scrub(self, target: str, path: tuple[str, ...], value: Any) -> Any:
        """Return a scrubbed copy of ``value`` at logical ``path``, or ``DROP``."""
        if t3_oracle.is_secret_provider_ref(value):
            return value
        if isinstance(value, str):
            return self._drop(target, path, CREDENTIALS) if is_secret_string(value) else value
        if isinstance(value, list):
            if path and _norm(path[-1]) in ARG_KEYS and self._secret_args(value):
                return self._drop(target, path, CREDENTIALS)
            return self._scrub_list(target, path, value)
        if isinstance(value, dict):
            return self._scrub_dict(target, path, value)
        return value

    @staticmethod
    def _secret_args(items: list) -> bool:
        strings = [item for item in items if isinstance(item, str)]
        return is_secret_string(" ".join(strings)) or any(map(is_secret_string, strings))

    def _scrub_list(self, target: str, path: tuple[str, ...], value: list) -> list:
        result = []
        for index, item in enumerate(value):
            scrubbed = self.scrub(target, (*path, str(index)), item)
            if scrubbed is not DROP:
                result.append(scrubbed)
        return result

    def _key_category(self, path: tuple[str, ...], key: str, child: Any) -> str | None:
        name = _norm(key)
        root = path[0] if path else key
        extra = ROOT_KEYS.get(root)
        if extra is not None:
            if name in extra[0]:
                return CREDENTIALS
            if name in extra[1]:
                return RUNTIME_AUTH
        if root == "mcpServers" and name == "oauth":
            return None  # scrubbed field by field below
        if name in GENERIC_CREDENTIAL_KEYS:
            return CREDENTIALS
        if name in GENERIC_RUNTIME_KEYS:
            return RUNTIME_AUTH
        if isinstance(child, str) and child.strip() and name.endswith(CREDENTIAL_SUFFIXES):
            return CREDENTIALS
        return None

    def _scrub_dict(self, target: str, path: tuple[str, ...], value: dict) -> Any:
        if value.get("sensitive") is True and _populated(value.get("value")):
            return self._drop(target, path, CREDENTIALS)
        result: dict[str, Any] = {}
        for key, child in value.items():
            child_path = (*path, key)
            category = self._key_category(path, key, child)
            if category is not None:
                # Runtime auth state goes regardless of content; credential
                # keys only when they hold a plaintext value.
                if category == RUNTIME_AUTH or _populated(child):
                    self._drop(target, child_path, category)
                    continue
            name = _norm(key)
            if name in ENV_KEYS or name in HEADER_KEYS:
                child = self._scrub_entries(target, child_path, child, header=name in HEADER_KEYS)
            else:
                child = self.scrub(target, child_path, child)
            if child is DROP:
                continue
            if path[:1] == ("mcpServers",) and name == "oauth" and child == {} and value[key] != {}:
                continue  # every oauth field was secret
            result[key] = child
        return self._finish_entry(target, path, value, result)

    def _finish_entry(
        self, target: str, path: tuple[str, ...], original: dict, result: dict
    ) -> Any:
        if len(path) == 2 and target == "serverSettings":
            root = path[0]
            if root in DROP_EMPTY_ENTRY_ROOTS and original and not result:
                return self._drop(target, path, CREDENTIALS)
            if root == "providerInstances":
                driver = result.get("driver")
                if not (isinstance(driver, str) and driver.strip()):
                    return self._drop(target, path, INVALID_PROVIDER)
        return result

    def _scrub_entries(
        self, target: str, path: tuple[str, ...], value: Any, *, header: bool
    ) -> Any:
        """Environment or header containers: list of ``{name, value}`` or a map."""

        def secret_entry(name: Any, item: Any, sensitive: bool) -> bool:
            if isinstance(item, str) and is_secret_string(item):
                return True
            return _populated(item) and (sensitive or is_secret_entry_name(name, header=header))

        if isinstance(value, list):
            result = []
            for index, entry in enumerate(value):
                entry_path = (*path, str(index))
                if isinstance(entry, dict) and "name" in entry:
                    if secret_entry(
                        entry.get("name"), entry.get("value"), entry.get("sensitive") is True
                    ):
                        self._drop(target, entry_path, CREDENTIALS)
                        continue
                scrubbed = self.scrub(target, entry_path, entry)
                if scrubbed is not DROP:
                    result.append(scrubbed)
            return result
        if isinstance(value, dict) and not t3_oracle.is_secret_provider_ref(value):
            result_map = {}
            for name, item in value.items():
                entry_path = (*path, name)
                if secret_entry(name, item, False):
                    self._drop(target, entry_path, CREDENTIALS)
                    continue
                scrubbed = self.scrub(target, entry_path, item)
                if scrubbed is not DROP:
                    result_map[name] = scrubbed
            return result_map
        return self.scrub(target, path, value)

    # Defense in depth ----------------------------------------------------------

    def verify(self, target: str, path: tuple[str, ...], value: Any) -> bool:
        """Re-check a candidate value with every independent guard.

        Returns False (and never raises) when any guard still objects.
        """
        if path and path[0] in ROOT_CATEGORIES and target != "keybindings":
            return False
        if path and target != "keybindings":
            key_category = self._key_category(path[:-1], path[-1], value)
            if key_category is not None and (key_category == RUNTIME_AUTH or _populated(value)):
                return False
        try:
            t3_oracle.check_secrets(list(path), value, "freeze")
        except Exception:  # noqa: BLE001 - OracleError or malformed input
            return False
        try:
            if not nix_secret_walk_ok(list(path), value):
                return False
            probe = Scrubber()
            if path and _norm(path[-1]) in (ENV_KEYS | HEADER_KEYS):
                again = probe._scrub_entries(
                    target, tuple(path), value, header=_norm(path[-1]) in HEADER_KEYS
                )
            else:
                again = probe.scrub(target, tuple(path), value)
            return again is not DROP and canonical_json(again) == canonical_json(value)
        except Exception:  # noqa: BLE001
            return False


# -- Mirror of the secrets.nix `walk` -----------------------------------------


def _container_kind(segs: list[str]) -> str | None:
    n = len(segs)
    if n == 0:
        return None
    root, parent = segs[0], segs[-1]
    if root == "mcpServers" and n >= 3 and parent == "headers":
        return "header"
    if root == "mcpServers" and n >= 3 and parent == "env":
        return "env"
    if root == "providerInstances" and n >= 3 and parent == "environment":
        return "env"
    if root == "textGenerators" and n >= 3 and parent in ("environment", "env"):
        return "env"
    return None


def _entry_ok(kind: str, name: Any, value: Any) -> bool:
    if not isinstance(name, str) or not _populated(value):
        return True
    return not (is_secret_header_name(name) if kind == "header" else is_secret_env_name(name))


def nix_secret_walk_ok(segs: list[str], value: Any) -> bool:
    """Python port of ``walk`` in modules/shared/secrets.nix (True when clean)."""
    if isinstance(value, str) and has_url_credentials(value):
        return False
    kind = _container_kind(segs[:-1]) if segs else None
    if kind is not None:
        if (
            isinstance(value, dict)
            and "name" in value
            and not t3_oracle.is_secret_provider_ref(value)
        ):
            if not _entry_ok(kind, value["name"], value.get("value")):
                return False
        elif not isinstance(value, (dict, list)):
            if not _entry_ok(kind, segs[-1], value):
                return False
    if isinstance(value, dict) and not t3_oracle.is_secret_provider_ref(value):
        return all(nix_secret_walk_ok([*segs, key], child) for key, child in value.items())
    if isinstance(value, list):
        return all(nix_secret_walk_ok([*segs, str(i)], child) for i, child in enumerate(value))
    return True
