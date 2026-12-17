"""Pydantic model → strict-mode JSON schema (CLAUDE.md §7.9).

Strict tool calls need every property in ``required`` and ``additionalProperties: false`` on every
object, and accept only part of JSON Schema. Constraints that get dropped here (string lengths,
array sizes, date formats) are still enforced when Pydantic validates the answer.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

_FORMATS = frozenset({"email", "hostname", "ipv4", "ipv6", "uuid"})
_KEEP = frozenset(
    {
        "type",
        "description",
        "enum",
        "pattern",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    }
)
_NULL: dict[str, Any] = {"type": "null"}


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema of ``model`` in the strict subset.

    Optional fields (``X | None = None``) become required and nullable. A field whose default
    isn't null (``list = []``) becomes required and stays non-null: the model must state a value,
    because a null there wouldn't validate.
    """
    raw = model.model_json_schema()
    return _convert(raw, raw.get("$defs", {}), ())


def _convert(node: dict[str, Any], defs: dict[str, Any], stack: tuple[str, ...]) -> dict[str, Any]:
    if "$ref" in node:
        # DECISION: references are inlined. DeepSeek documents "$def", not the standard "$defs"
        # Pydantic emits, so relying on either spelling is fragile.
        name = str(node["$ref"]).rsplit("/", 1)[-1]
        if name in stack:
            raise ValueError(f"recursive model {name!r} can't be a strict schema")
        merged = {**defs[name], **{k: v for k, v in node.items() if k != "$ref"}}
        return _convert(merged, defs, (*stack, name))
    if len(node.get("allOf", [])) == 1:
        rest = {k: v for k, v in node.items() if k != "allOf"}
        return _convert({**node["allOf"][0], **rest}, defs, stack)

    out = {k: v for k, v in node.items() if k in _KEEP}
    if "const" in node:
        out["enum"] = [node["const"]]
    if node.get("format") in _FORMATS:
        out["format"] = node["format"]
    variants = node.get("anyOf") or node.get("oneOf")
    if variants:
        out["anyOf"] = [_convert(v, defs, stack) for v in variants]
    if node.get("type") == "array":
        if not node.get("items"):
            raise ValueError("arrays need an item type in strict mode")
        out["items"] = _convert(node["items"], defs, stack)
    if node.get("type") == "object":
        if "properties" not in node:
            raise ValueError("free-form objects (dict) aren't allowed in strict mode")
        out["properties"] = {k: _convert(v, defs, stack) for k, v in node["properties"].items()}
        out["required"] = list(node["properties"])
        out["additionalProperties"] = False
    return out


def example_for(schema: dict[str, Any]) -> Any:
    """A placeholder value with the shape of a strict schema, for JSON-mode prompts."""
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema:
        return example_for(next((v for v in schema["anyOf"] if v != _NULL), _NULL))
    scalars: dict[str, Any] = {
        "string": "...",
        "integer": int(schema.get("minimum", 0)),
        "number": float(schema.get("minimum", 0)),
        "boolean": False,
    }
    match schema.get("type"):
        case "object":
            return {k: example_for(v) for k, v in schema["properties"].items()}
        case "array":
            return [example_for(schema["items"])]
        case other:
            return scalars.get(str(other))
