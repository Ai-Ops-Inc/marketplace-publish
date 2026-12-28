"""Whether a value fits a schema of ``contract/``, by the keywords of JSON Schema those files use."""

from __future__ import annotations

from datetime import datetime
from typing import Any

_WORDS = {"title", "description", "default", "$schema"}
_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "integer": (int,),
    "null": (type(None),),
}


def _is(value: Any, name: str) -> bool:
    return isinstance(value, _TYPES[name]) and not (
        name == "integer" and isinstance(value, bool)
    )


def _is_time(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def misfits(
    value: Any, schema: dict[str, Any], root: dict[str, Any], at: str = "$"
) -> list[str]:
    """Where the value breaks the schema. ``root`` is what its references start from."""
    found: list[str] = []
    for keyword, rule in schema.items():
        match keyword:
            case _ if keyword in _WORDS:
                pass
            case "$ref":
                target = root
                for part in rule.removeprefix("#/").split("/"):
                    target = target[part]
                found += misfits(value, target, root, at)
            case "anyOf":
                if all(misfits(value, option, root, at) for option in rule):
                    found.append(f"{at} fits none of its shapes")
            case "type":
                names = [rule] if isinstance(rule, str) else rule
                if not any(_is(value, name) for name in names):
                    found.append(f"{at} is not {rule}")
            case "enum":
                if value not in rule:
                    found.append(f"{at} is {value!r}")
            case "required":
                if isinstance(value, dict):
                    found += [
                        f"{at}.{name} is missing" for name in rule if name not in value
                    ]
            case "properties":
                if isinstance(value, dict):
                    for name in rule.keys() & value.keys():
                        found += misfits(value[name], rule[name], root, f"{at}.{name}")
            case "additionalProperties":
                if isinstance(value, dict) and isinstance(rule, dict):
                    for name in value.keys() - schema.get("properties", {}).keys():
                        found += misfits(value[name], rule, root, f"{at}.{name}")
            case "items":
                if isinstance(value, list):
                    for n, item in enumerate(value):
                        found += misfits(item, rule, root, f"{at}[{n}]")
            case "format" if rule == "date-time":
                if isinstance(value, str) and not _is_time(value):
                    found.append(f"{at} is {value!r}, not a date and time")
            case _:
                raise NotImplementedError(keyword)
    return found
