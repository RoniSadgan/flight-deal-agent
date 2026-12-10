"""Name -> adapter factory registry so sources can be enabled by config."""

from __future__ import annotations

from typing import Callable, Iterable

from flight_deals.adapters.base import SourceAdapter

AdapterFactory = Callable[[], SourceAdapter]

_REGISTRY: dict[str, AdapterFactory] = {}


def register(name: str, factory: AdapterFactory, *, replace: bool = False) -> None:
    if name in _REGISTRY and not replace:
        raise ValueError(f"adapter {name!r} is already registered")
    _REGISTRY[name] = factory


def unregister(name: str) -> None:
    _REGISTRY.pop(name, None)


def available() -> list[str]:
    return sorted(_REGISTRY)


def build(names: Iterable[str] | None = None) -> list[SourceAdapter]:
    """Instantiate the named adapters, or every registered one if names is empty."""
    selected = list(names or ()) or available()
    unknown = [n for n in selected if n not in _REGISTRY]
    if unknown:
        raise KeyError(f"unknown adapter(s): {', '.join(unknown)}; available: {available()}")
    return [_REGISTRY[n]() for n in selected]
