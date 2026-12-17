"""Canonical JSON, absence handling, strict parsing, and keybinding identity.

Nothing here knows T3 setting names. All comparisons are JSON comparisons
(``True`` and ``1`` are distinct), never Python equality.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from reconciler.errors import ValidationError

ABSENT_KEY = "__iced_t3_absent__"
ABSENT_JSON: dict[str, bool] = {ABSENT_KEY: True}


class _AbsentType:
    """In-memory marker for a key that is missing on disk.

    Distinct from ``None`` (JSON ``null``), ``{}``, and the literal sentinel
    object ``{"__iced_t3_absent__": true}``, which on disk is ordinary user data.
    """

    __slots__ = ()
    _instance: _AbsentType | None = None

    def __new__(cls) -> _AbsentType:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "ABSENT"

    def __copy__(self) -> _AbsentType:
        return self

    def __deepcopy__(self, memo: Any) -> _AbsentType:
        return self

    def __reduce__(self) -> str:
        return "ABSENT"


ABSENT = _AbsentType()

_SHA256_RE = re.compile(r"(sha256:)?([0-9a-f]{64})")
_WS_RE = re.compile(r"\s+")

_MODIFIER_ALIASES = {
    "mod": "mod",
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "opt": "alt",
    "option": "alt",
    "shift": "shift",
    "meta": "meta",
    "cmd": "meta",
    "command": "meta",
    "super": "meta",
}
_MODIFIER_ORDER = ("mod", "ctrl", "alt", "shift", "meta")
_KEY_ALIASES = {"esc": "escape", "space": " "}


def is_absent_sentinel_json(value: Any) -> bool:
    """True for the manifest's serialized absence sentinel object."""
    return isinstance(value, dict) and len(value) == 1 and value.get(ABSENT_KEY) is True


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def json_equal(a: Any, b: Any) -> bool:
    if a is ABSENT or b is ABSENT:
        return a is b
    return canonical_json(a) == canonical_json(b)


def matches_expected_forms(disk_value: Any, expected_forms: list[Any]) -> bool:
    """Compare a disk value (or ``ABSENT``) against compiled persisted forms.

    ``ABSENT`` matches only the sentinel form. A present disk value never matches
    the sentinel form, even when the disk value is the literal sentinel object.
    """
    if disk_value is ABSENT:
        return forms_include_absent(expected_forms)
    disk = canonical_json(disk_value)
    return any(
        not is_absent_sentinel_json(form) and canonical_json(form) == disk
        for form in expected_forms
    )


def forms_include_absent(expected_forms: list[Any]) -> bool:
    return any(is_absent_sentinel_json(form) for form in expected_forms)


def parse_json_strict(data: bytes | str, where: str) -> Any:
    """Parse JSON, rejecting duplicate keys, non-finite numbers, and bad UTF-8.

    Error messages carry only ``where`` and a position, never document content.
    """
    if isinstance(data, (bytes, bytearray, memoryview)):
        try:
            text = bytes(data).decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise ValidationError(f"{where}: invalid UTF-8") from None
    elif isinstance(data, str):
        text = data
    else:
        raise ValidationError(f"{where}: expected bytes or text")

    def reject_constant(_token: str) -> Any:
        raise ValidationError(f"{where}: non-finite JSON number")

    def finite_float(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValidationError(f"{where}: non-finite JSON number")
        return value

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValidationError(f"{where}: duplicate JSON key")
        return obj

    try:
        return json.loads(
            text,
            parse_constant=reject_constant,
            parse_float=finite_float,
            object_pairs_hook=unique_object,
        )
    except json.JSONDecodeError as error:
        raise ValidationError(
            f"{where}: invalid JSON at line {error.lineno} column {error.colno}"
        ) from None
    except RecursionError:
        raise ValidationError(f"{where}: JSON nesting too deep") from None
    except (ValueError, UnicodeError):
        raise ValidationError(f"{where}: invalid JSON") from None


def serialize_json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode(
        "utf-8"
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_sha256(digest: str) -> str:
    match = _SHA256_RE.fullmatch(digest) if isinstance(digest, str) else None
    if match is None:
        raise ValidationError("invalid SHA-256 digest (expected [sha256:]<64 hex>)")
    return f"sha256:{match.group(2)}"


def _split_chords(shortcut: str) -> list[str]:
    # Whitespace separates chords, except whitespace right after "+", which is
    # a literal space key ("mod+ " is mod plus space).
    chords: list[str] = []
    current = ""
    for char in shortcut:
        if char.isspace():
            if current.endswith("+"):
                current += " "
            elif current:
                chords.append(current)
                current = ""
        else:
            current += char
    if current:
        chords.append(current)
    return chords


def _canonical_chord(chord: str) -> str:
    if chord == " ":
        return " "
    trailing_key: str | None = None
    prefix = chord
    if chord == "+":
        trailing_key, prefix = "+", ""
    elif chord.endswith("++"):
        trailing_key, prefix = "+", chord[:-2]
    elif chord.endswith("+ "):
        trailing_key, prefix = " ", chord[:-2]
    tokens = [token.strip().lower() for token in prefix.split("+")] if prefix else []
    if any(not token for token in tokens) or (not tokens and trailing_key is None):
        raise ValidationError("keybinding shortcut has an empty chord or key token")
    modifiers: set[str] = set()
    keys: list[str] = []
    for token in tokens:
        mapped = _MODIFIER_ALIASES.get(token)
        if mapped is not None:
            modifiers.add(mapped)
        else:
            keys.append(_KEY_ALIASES.get(token, token))
    if trailing_key is not None:
        keys.append(trailing_key)
    return "+".join([m for m in _MODIFIER_ORDER if m in modifiers] + keys)


def canonical_shortcut_chords(shortcut: str) -> tuple[str, ...]:
    """Normalize a shortcut into per-chord canonical strings.

    Each chord has lowercased tokens, aliased and deduplicated modifiers in the
    order ``mod, ctrl, alt, shift, meta``, then the key token(s).
    """
    if not isinstance(shortcut, str):
        raise ValidationError("keybinding shortcut must be a string")
    if shortcut == " ":
        return (" ",)
    chords = _split_chords(shortcut)
    if not chords:
        raise ValidationError("keybinding shortcut is empty")
    return tuple(_canonical_chord(chord) for chord in chords)


def canonical_shortcut(shortcut: str) -> str:
    return " ".join(canonical_shortcut_chords(shortcut))


def normalize_when(when: str | None) -> str | None:
    return None if when is None else _WS_RE.sub(" ", when.strip())


def canonical_keybinding_identity(
    rule: dict[str, Any],
) -> tuple[str, tuple[str, ...], str | None]:
    return (
        rule["command"].strip(),
        canonical_shortcut_chords(rule["key"]),
        normalize_when(rule.get("when")),
    )


def expand_leaves(path: list[str], value: Any) -> list[tuple[list[str], Any]]:
    """Flatten a leaves value exactly like ``t3_oracle.leaves``.

    Non-empty objects recurse over sorted keys; ``{}``, arrays, and scalars are
    leaves.
    """
    result: list[tuple[list[str], Any]] = []

    def walk(current: list[str], node: Any) -> None:
        if isinstance(node, dict) and node:
            for key in sorted(node):
                if not isinstance(key, str) or not key.strip():
                    raise ValidationError(
                        f"{json.dumps(current)}: empty leaf path segment"
                    )
                walk([*current, key], node[key])
        else:
            result.append((current, node))

    walk(list(path), value)
    return result
