"""A tool as one line of Python, for a model that calls it from code.

`tracker__list_issues(state: "open"|"closed" = "open", page: int = 1) -> {total: int}`
says what its JSON schema does in about a tenth of the tokens. The schemas of
a server the user added are other people's text, and these lines go into the
instructions: only names and values that are plain words are passed on. They
may also be malformed, refer to themselves or be huge: whatever they hold, the
result is one short line.
"""

import json
import keyword
import re
from collections.abc import Mapping, Sequence
from typing import Any

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")
_WORD = re.compile(r"[A-Za-z0-9_.:/+-]{1,40}")
_PLAIN = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "null": "None",
}
MAX_CHOICES = 8
MAX_FIELDS = 14
DEEPEST = 4
LINE_CHARS = 600
# Parts of a schema looked at for one line: one that refers to itself has no end.
PARTS = 300


def signature(name: str, schema: Mapping[str, Any], returns: Mapping[str, Any] | None) -> str:
    """The call, its arguments in the order `arguments_in_order` takes them, in
    less detail when it would be long."""
    for deepest in range(DEEPEST, -1, -1):
        line = f"{name}({_arguments(schema, deepest)})"
        if returns is not None and fields_of(returns):
            line += f" -> {_Types(returns, deepest).of(returns)}"
        if len(line) <= LINE_CHARS:
            return line
    return f"{name}(...)"


def arguments_in_order(schema: Mapping[str, Any]) -> list[str]:
    """Those code can name, the required ones first, as Python wants them."""
    names = [n for n in fields_of(schema) if _NAME.fullmatch(n) and not keyword.iskeyword(n)]
    needed = required(schema)
    return [n for n in names if n in needed] + [n for n in names if n not in needed]


def required(schema: Mapping[str, Any]) -> set[str]:
    """The arguments a schema says must be given."""
    names = schema.get("required")
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def fields_of(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    """The arguments a schema describes."""
    fields = schema.get("properties")
    return fields if isinstance(fields, Mapping) else {}


def _arguments(schema: Mapping[str, Any], deepest: int) -> str:
    fields, needed, types = fields_of(schema), required(schema), _Types(schema, deepest)
    parts = []
    for field in arguments_in_order(schema):
        part = f"{field}: {types.of(fields[field])}"
        if field not in needed:
            part += f" = {_default(types.resolved(fields[field]).get('default', ...))}"
        parts.append(part)
    if len(parts) < len(fields):
        parts.append("...")
    return ", ".join(parts)


class _Types:
    """Writes the types in one schema, at most `deepest` levels into it."""

    def __init__(self, root: Mapping[str, Any], deepest: int) -> None:
        self._root = root
        self._deepest = deepest
        self._left = PARTS

    def of(self, schema: Any, depth: int = 0) -> str:
        self._left -= 1
        if self._left < 0:
            return "any"
        schema = self.resolved(schema)
        if isinstance(values := schema.get("enum"), list):
            return _choices(values)
        if "const" in schema:
            return _choices([schema["const"]])
        kind = schema.get("type")
        if isinstance(kind, list):
            return "|".join(_PLAIN.get(str(k), "any") for k in kind if k != "null") or "any"
        within = depth < self._deepest
        for key in ("anyOf", "oneOf"):
            if isinstance(options := schema.get(key), list) and options:
                # That it may be left out shows in its default.
                kinds = [self.of(o, depth + 1) for o in options[:MAX_CHOICES]] if within else []
                return "|".join(dict.fromkeys(k for k in kinds if k != "None")) or "any"
        if kind == "array":
            return f"[{self.of(schema.get('items'), depth + 1)}]" if within else "list"
        if kind == "object":
            return self._object(schema, depth) if within and fields_of(schema) else "dict"
        return _PLAIN.get(str(kind), "any")

    def _object(self, schema: Mapping[str, Any], depth: int) -> str:
        fields, needed = fields_of(schema), required(schema)
        names = [name for name in fields if _NAME.fullmatch(name)][:MAX_FIELDS]
        inside = [
            f"{name}{'' if name in needed else '?'}: {self.of(fields[name], depth + 1)}"
            for name in names
        ]
        if len(inside) < len(fields):
            inside.append("...")
        return "{" + ", ".join(inside) + "}"

    def resolved(self, schema: Any) -> Mapping[str, Any]:
        """`schema`, with a reference into the root's definitions followed once."""
        if not isinstance(schema, Mapping):
            return {}
        ref = schema.get("$ref")
        if not isinstance(ref, str):
            return schema
        for table in ("$defs", "definitions"):
            known = self._root.get(table)
            found = known.get(ref.removeprefix(f"#/{table}/")) if isinstance(known, dict) else None
            if isinstance(found, Mapping):
                return found
        return {}


def _choices(values: Sequence[Any]) -> str:
    kept = [text for v in values[: MAX_CHOICES + 1] if (text := _plain(v)) is not None]
    shown = "|".join(kept[:MAX_CHOICES])
    return f"{shown}|..." if shown and len(kept[:MAX_CHOICES]) < len(values) else shown or "str"


def _plain(value: Any) -> str | None:
    """A value as JSON, if it is a plain word or number and nothing more."""
    if value is None or isinstance(value, bool | int | float):
        return json.dumps(value)
    if isinstance(value, str) and _WORD.fullmatch(value):
        return json.dumps(value)
    return None


def _default(value: Any) -> str:
    if value is None or isinstance(value, bool | int | float):
        return repr(value)
    return '""' if value == "" else _plain(value) or "..."


def shape(value: object, depth: int = 0) -> str:
    """What a value is made of, without what it holds."""
    if isinstance(value, dict):
        if depth >= DEEPEST or not value:
            return "dict"
        inside = [f"{k}: {shape(v, depth + 1)}" for k, v in list(value.items())[:MAX_FIELDS]]
        return "{" + ", ".join([*inside, *(["..."] if len(value) > MAX_FIELDS else [])]) + "}"
    if isinstance(value, list):
        if depth >= DEEPEST:
            return "list"
        return f"[{len(value)} x {shape(value[0], depth + 1)}]" if value else "[]"
    return type(value).__name__
