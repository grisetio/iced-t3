"""Serialize JSON values and freeze results as valid Nix expressions.

Rules that keep the output parseable and value-preserving:

* strings are raw UTF-8 inside ``"..."``; only ``\\``, ``"``, newline, carriage
  return, tab, and ``${`` are escaped (Nix has no ``\\uXXXX`` escape);
* NUL, lone surrogates, subnormal floats, and integers outside 64 bits have no
  Nix literal and raise :class:`NixFormatError` without echoing the value;
* attribute names are bare only when they are identifiers and not keywords;
* negative numbers inside lists are parenthesized (``[ -1 ]`` is subtraction);
* floats always carry a fraction so Nix lexes them as floats.
"""

from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import dataclass, field
from typing import Any

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_'-]*")
KEYWORDS = frozenset({"assert", "else", "if", "in", "inherit", "let", "or", "rec", "then", "with"})
INT_MIN = -(2**63)
INT_MAX = 2**63 - 1
INDENT = "  "


class NixFormatError(ValueError):
    """A value has no faithful Nix literal. Messages never include the value."""


def nix_string(text: str) -> str:
    out = ['"']
    length = len(text)
    for index, char in enumerate(text):
        if char == "\x00":
            raise NixFormatError("a string contains a NUL character, which Nix cannot represent")
        if "\ud800" <= char <= "\udfff":
            raise NixFormatError("a string contains an unpaired UTF-16 surrogate")
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif char == "$" and index + 1 < length and text[index + 1] == "{":
            out.append("\\$")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def nix_attr_name(name: str) -> str:
    if _IDENT.fullmatch(name) and name not in KEYWORDS:
        return name
    return nix_string(name)


def nix_attr_path(segments: tuple[str, ...] | list[str]) -> str:
    return ".".join(nix_attr_name(segment) for segment in segments)


def _int(value: int, in_list: bool) -> str:
    if value < INT_MIN or value > INT_MAX:
        raise NixFormatError("an integer is outside the 64-bit range Nix supports")
    if value == INT_MIN:
        return f"({INT_MAX * -1} - 1)"
    text = str(value)
    return f"({text})" if in_list and value < 0 else text


def _float(value: float, in_list: bool) -> str:
    if not math.isfinite(value):
        raise NixFormatError("a number is not finite")
    magnitude = abs(value)
    if 0.0 < magnitude < sys.float_info.min:
        raise NixFormatError("a float is subnormal, which Nix cannot parse")
    text = repr(magnitude)
    if "e" in text:
        mantissa, exponent = text.split("e")
        if "." not in mantissa:
            mantissa += ".0"
        text = f"{mantissa}e{exponent}"
    elif "." not in text:
        text += ".0"
    if math.copysign(1.0, value) < 0:
        text = f"-{text}"
        return f"({text})" if in_list else text
    return text


def nix_value(value: Any, indent: int = 0, *, in_list: bool = False) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return _int(value, in_list)
    if isinstance(value, float):
        return _float(value, in_list)
    if isinstance(value, str):
        return nix_string(value)
    pad = INDENT * (indent + 1)
    end = INDENT * indent
    if isinstance(value, list):
        if not value:
            return "[ ]"
        items = [f"{pad}{nix_value(item, indent + 1, in_list=True)}" for item in value]
        return "[\n" + "\n".join(items) + f"\n{end}]"
    if isinstance(value, dict):
        if not value:
            return "{ }"
        lines = []
        for key in sorted(value):
            if not isinstance(key, str):
                raise NixFormatError("an attribute name is not a string")
            lines.append(f"{pad}{nix_attr_name(key)} = {nix_value(value[key], indent + 1)};")
        return "{\n" + "\n".join(lines) + f"\n{end}}}"
    raise NixFormatError("a value has no JSON type")


def comment(text: str) -> str:
    """One ``#`` comment line. Control characters are escaped, so the comment
    can never end early and turn the rest of the text into code."""
    safe = json.dumps(text, ensure_ascii=True)[1:-1].replace('\\"', '"')
    return f"# {safe}" if safe else "#"


# -- Document model -------------------------------------------------------------


@dataclass
class Assignment:
    """``<path> = <value>;`` with optional comment lines above it."""

    path: tuple[str, ...]
    value: Any
    comments: list[str] = field(default_factory=list)


@dataclass
class ListAssignment:
    """``<path> = [ ... ];`` whose items are grouped under comment lines."""

    path: tuple[str, ...]
    groups: list[tuple[list[str], list[Any]]] = field(default_factory=list)

    def add(self, comments: list[str], items: list[Any]) -> None:
        if items:
            self.groups.append((list(comments), list(items)))


@dataclass
class Comment:
    lines: list[str]


Entry = Assignment | ListAssignment | Comment


def render_document(header: list[str], body: list[Entry]) -> str:
    """Render a ``{ ... }`` expression. Empty bodies become ``{ }``."""
    out = [comment(line) for line in header]
    rendered: list[str] = []
    for entry in body:
        if isinstance(entry, Comment):
            rendered.extend(f"{INDENT}{comment(line)}" for line in entry.lines)
        elif isinstance(entry, Assignment):
            rendered.extend(f"{INDENT}{comment(line)}" for line in entry.comments)
            rendered.append(f"{INDENT}{nix_attr_path(entry.path)} = {nix_value(entry.value, 1)};")
        else:
            if not any(items for _, items in entry.groups):
                continue
            rendered.append(f"{INDENT}{nix_attr_path(entry.path)} = [")
            for comments, items in entry.groups:
                rendered.extend(f"{INDENT * 2}{comment(line)}" for line in comments)
                rendered.extend(f"{INDENT * 2}{nix_value(item, 2, in_list=True)}" for item in items)
            rendered.append(f"{INDENT}];")
    if rendered:
        out.extend(["{", *rendered, "}"])
    else:
        out.append("{ }")
    return "\n".join(out) + "\n"
