"""Runtime type checking and conversion between Python and BSON values."""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from functools import lru_cache
from types import UnionType
from typing import (
    Annotated, Any, Literal, NewType, TypeVar, Union,
    get_args, get_origin, get_type_hints, is_typeddict,
)


_cached_hints = lru_cache(maxsize=None)(get_type_hints)


def type_hints(cls: Any) -> dict[str, Any]:
    # Resolved on first use, not at class creation, so a model may refer to a
    # type that is defined further down the file.
    return _cached_hints(cls)


def matches(value: Any, hint: Any) -> bool:
    """Return True when ``value`` satisfies the annotation ``hint``."""
    if hint is Any or isinstance(hint, TypeVar):
        return True
    if hint is None or hint is type(None):
        return value is None
    if isinstance(hint, NewType):
        return matches(value, hint.__supertype__)

    origin, args = get_origin(hint), get_args(hint)

    if origin is Annotated:
        return matches(value, args[0])
    if origin in (Union, UnionType):
        return any(matches(value, option) for option in args)
    if origin is Literal:
        return any(type(value) is type(option) and value == option for option in args)
    if origin in (list, set, frozenset) and args:
        return isinstance(value, origin) and all(matches(v, args[0]) for v in value)
    if origin is dict and args:
        return isinstance(value, dict) and all(
            matches(k, args[0]) and matches(v, args[1]) for k, v in value.items()
        )
    if origin is not None:
        return isinstance(value, origin)

    # bool is a subclass of int in Python, but price=True is always a mistake.
    if hint is int:
        return isinstance(value, int) and not isinstance(value, bool)
    # Accept price=10 for a float field, as type checkers do.
    if hint is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if is_typeddict(hint):
        return isinstance(value, dict)
    if isinstance(hint, type) and is_dataclass(hint):
        if not isinstance(value, hint):
            return False
        hints = type_hints(hint)
        return all(matches(getattr(value, f.name), hints[f.name]) for f in fields(hint))
    if isinstance(hint, type):
        return isinstance(value, hint)
    return True


def to_bson(value: Any) -> Any:
    """Convert a Python value into something PyMongo can store."""
    if isinstance(value, Enum):
        return to_bson(value.value)
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_bson(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {k: to_bson(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_bson(v) for v in value]
    return value


def from_bson(value: Any, hint: Any) -> Any:
    """Rebuild the declared Python type from a stored value."""
    if value is None:
        return None
    # MongoDB stores UTC; a client without tz_aware=True returns naive values.
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

    origin, args = get_origin(hint), get_args(hint)

    if origin is Annotated:
        return from_bson(value, args[0])
    if origin in (Union, UnionType):
        options = [a for a in args if a is not type(None)]
        return from_bson(value, options[0]) if len(options) == 1 else value

    if isinstance(value, list):
        item_hint = args[0] if args else Any
        items = [from_bson(v, item_hint) for v in value]
        container = origin or hint
        return container(items) if container in (tuple, set, frozenset) else items

    if isinstance(value, dict):
        if isinstance(hint, type) and is_dataclass(hint):
            hints = type_hints(hint)
            return hint(**{
                f.name: from_bson(value[f.name], hints[f.name])
                for f in fields(hint)
                if f.init and f.name in value
            })
        item_hint = args[1] if origin is dict and args else Any
        return {k: from_bson(v, item_hint) for k, v in value.items()}

    if isinstance(hint, type) and issubclass(hint, Enum):
        return hint(value)
    return value
