"""Zero-dependency JSON Schema validator for structured output enforcement."""
from __future__ import annotations

from typing import Any


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _validate(value: Any, schema: Any, path: str, errors: list[str], depth: int = 0) -> None:
    if depth > 32:
        errors.append(f"{path}: schema nesting depth exceeded")
        return
    if not isinstance(schema, dict):
        return

    if value is None and schema.get("nullable") is True:
        return

    if "const" in schema:
        if value != schema["const"] or type(value) is not type(schema["const"]):
            errors.append(f"{path}: expected constant {schema['const']!r}")
            return

    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(value == item and (not isinstance(value, bool) or isinstance(item, bool)) and (not isinstance(item, bool) or isinstance(value, bool)) for item in schema["enum"]):
            errors.append(f"{path}: value {value!r} not in enum {schema['enum']!r}")
            return

    if isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            _validate(value, sub, path, errors, depth + 1)

    if "not" in schema and isinstance(schema["not"], dict):
        not_errs: list[str] = []
        _validate(value, schema["not"], path, not_errs, depth + 1)
        if not not_errs:
            errors.append(f"{path}: value must not match 'not' schema")
            return

    for combiner in ("anyOf", "oneOf"):
        alts = schema.get(combiner)
        if isinstance(alts, list) and alts:
            matches = 0
            sub_errors: list[str] = []
            for alt in alts:
                alt_errs: list[str] = []
                _validate(value, alt, path, alt_errs, depth + 1)
                if not alt_errs:
                    matches += 1
                else:
                    sub_errors.extend(alt_errs[:2])
            if combiner == "anyOf" and matches == 0:
                errors.append(f"{path}: did not match anyOf ({'; '.join(sub_errors[:3])})")
                return
            if combiner == "oneOf" and matches != 1:
                errors.append(f"{path}: expected exactly 1 match in oneOf, got {matches}")
                return

    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _matches_type(value, expected_type):
            errors.append(f"{path}: expected {expected_type}, got {type(value).__name__}")
            return
    elif isinstance(expected_type, list) and expected_type:
        if not any(_matches_type(value, str(t)) for t in expected_type):
            errors.append(f"{path}: expected one of {expected_type}, got {type(value).__name__}")
            return

    if isinstance(value, str):
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            errors.append(f"{path}: string length {len(value)} < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string length {len(value)} > maxLength {schema['maxLength']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            errors.append(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                _validate(item, item_schema, f"{path}[{idx}]", errors, depth + 1)

    if isinstance(value, dict):
        req = schema.get("required")
        if isinstance(req, list):
            for key in req:
                if key not in value:
                    errors.append(f"{path}: missing required property '{key}'")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for key, prop_schema in props.items():
            if key in value:
                _validate(value[key], prop_schema, f"{path}.{key}", errors, depth + 1)
        addl = schema.get("additionalProperties", True)
        if addl is False:
            extra = [k for k in value.keys() if k not in props]
            if extra:
                errors.append(f"{path}: unexpected additional properties {extra}")
        elif isinstance(addl, dict):
            for key, val in value.items():
                if key not in props:
                    _validate(val, addl, f"{path}.{key}", errors, depth + 1)


def validate_json_schema(value: Any, schema: Any, path: str = "$") -> tuple[bool, list[str]]:
    errors: list[str] = []
    _validate(value, schema, path, errors)
    return (len(errors) == 0), errors
