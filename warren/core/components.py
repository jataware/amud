"""Typed component registry.

Components are frozen dataclasses registered under a stable name. They are an
entity's immutable configuration — what the entity *is* and what it supports.
Mutable condition lives in ``Entity.state``.

    @component("carryable")
    class Carryable:
        weight: int = 1

Scenario-local components register the same way; the registry exists so worlds
can be serialized to/from plain JSON (traces, REST) without losing types.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass, asdict
from typing import Any, TypeVar

COMPONENT_REGISTRY: dict[str, type] = {}

T = TypeVar("T")


def component(name: str):
    """Class decorator: freeze, register, and name a component dataclass."""

    def wrap(cls):
        if not is_dataclass(cls):
            cls = dataclass(frozen=True)(cls)
        existing = COMPONENT_REGISTRY.get(name)
        if existing is not None and existing is not cls:
            # Re-registration with an identical definition happens under test
            # reloads; a *different* definition is an authoring bug.
            if [f.name for f in fields(existing)] != [f.name for f in fields(cls)]:
                raise ValueError(
                    f"component name {name!r} is already registered by "
                    f"{existing.__module__}.{existing.__qualname__} with different fields"
                )
        cls.__component_name__ = name
        COMPONENT_REGISTRY[name] = cls
        return cls

    return wrap


def component_name(instance: Any) -> str:
    name = getattr(type(instance), "__component_name__", None)
    if name is None:
        raise TypeError(
            f"{type(instance).__name__} is not a registered component; "
            f"decorate it with @component(\"name\")"
        )
    return name


def serialize_components(components: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {name: asdict(instance) for name, instance in sorted(components.items())}


def deserialize_components(payload: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, kwargs in payload.items():
        cls = COMPONENT_REGISTRY.get(name)
        if cls is None:
            raise KeyError(
                f"unknown component {name!r}; import the module that registers it "
                f"before deserializing"
            )
        out[name] = cls(**kwargs)
    return out
