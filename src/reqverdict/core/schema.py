"""A small JSON Schema validator for the subset used by the installed schemas.

It keeps the offline bundle pure Python. An unsupported keyword is an error rather than a silent pass.
"""

from __future__ import annotations

import functools
import re
from importlib import resources
from typing import Any

from .canonical import canonical, loads_strict
from .errors import Internal, Invalid

_ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description", "default"}
_KEYWORDS = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const", "pattern", "minLength",
    "maxLength", "minimum", "maximum", "minItems", "maxItems", "uniqueItems", "oneOf", "anyOf", "$ref",
    "minProperties", "maxProperties",
}
_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def errors(value: Any, schema: dict, root: dict | None = None, path: str = "$") -> list[str]:
    root = root or schema
    unknown = set(schema) - _KEYWORDS - _ANNOTATIONS
    if unknown:
        raise Internal("SCHEMA_UNSUPPORTED", f"Schema keyword not supported: {sorted(unknown)}", "Reinstall ReqVerdict.")
    if "$ref" in schema:
        target: Any = root
        for part in schema["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        return errors(value, target, root, path)
    out: list[str] = []
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_TYPES[t](value) for t in types):
            return [f"{path}: expected {' or '.join(types)}"]
    if "const" in schema and canonical(value) != canonical(schema["const"]):
        out.append(f"{path}: must equal {schema['const']!r}")
    if "enum" in schema and canonical(value) not in {canonical(v) for v in schema["enum"]}:
        out.append(f"{path}: must be one of {schema['enum']}")
    for key in ("oneOf", "anyOf"):
        if key in schema:
            hits = [s for s in schema[key] if not errors(value, s, root, path)]
            if not hits or (key == "oneOf" and len(hits) != 1):
                out.append(f"{path}: must match exactly one allowed form" if key == "oneOf" else f"{path}: matches no allowed form")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            out.append(f"{path}: is too short")
        if len(value) > schema.get("maxLength", len(value)):
            out.append(f"{path}: is too long")
        # Python's $ also matches before a trailing newline. JSON Schema's does not.
        if "pattern" in schema and not re.search(re.sub(r"\$$", r"\\Z", schema["pattern"]), value):
            out.append(f"{path}: does not match the required pattern")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < schema.get("minimum", value):
            out.append(f"{path}: is below {schema['minimum']}")
        if value > schema.get("maximum", value):
            out.append(f"{path}: is above {schema['maximum']}")
    elif isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append(f"{path}: has too few items")
        if len(value) > schema.get("maxItems", len(value)):
            out.append(f"{path}: has too many items")
        if schema.get("uniqueItems") and len({canonical(v) for v in value}) != len(value):
            out.append(f"{path}: repeats an item")
        if "items" in schema:
            for i, item in enumerate(value):
                out += errors(item, schema["items"], root, f"{path}[{i}]")
    elif isinstance(value, dict):
        if not schema.get("minProperties", 0) <= len(value) <= schema.get("maxProperties", len(value)):
            out.append(f"{path}: has the wrong number of properties")
        props = schema.get("properties", {})
        out += [f"{path}: is missing {k!r}" for k in schema.get("required", []) if k not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                out += errors(item, props[key], root, f"{path}.{key}")
            elif extra is False:
                out.append(f"{path}: unknown property {key!r}")
            elif isinstance(extra, dict):
                out += errors(item, extra, root, f"{path}.{key}")
    return out


@functools.cache
def load(name: str) -> dict:
    return loads_strict((resources.files("reqverdict") / "schemas" / f"{name}.json").read_bytes(), name)


def check(value: Any, name: str, what: str) -> Any:
    found = errors(value, load(name))
    if found:
        raise Invalid("SCHEMA_VIOLATION", f"The {what} does not match its schema. {found[0]}",
                      "Correct the listed fields.", details=found[:50])
    return value
