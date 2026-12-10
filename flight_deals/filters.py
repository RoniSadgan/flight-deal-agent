"""Sorting, de-duplication and optional filtering of normalized deals.

Nothing here is required up front. The agent discovers first, and these
filters only narrow results when the user asks (e.g. ``--max-price`` later).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from flight_deals.models import Deal, SourceType


def _price_sort_key(deal: Deal) -> tuple:
    # Cheapest first, then stable, human-friendly tie-breakers.
    return (deal.price, deal.departure_date, deal.trip_days, deal.destination, deal.source)


def sort_deals(deals: Iterable[Deal], descending: bool = False) -> list[Deal]:
    """Sort by price, cheapest first (or most expensive first if descending)."""
    return sorted(deals, key=_price_sort_key, reverse=descending)


def dedupe(deals: Iterable[Deal]) -> list[Deal]:
    """Collapse the same trip seen at several sources, keeping the cheapest offer."""
    best: dict[tuple, Deal] = {}
    for deal in deals:
        current = best.get(deal.dedupe_key)
        if current is None or _price_sort_key(deal) < _price_sort_key(current):
            best[deal.dedupe_key] = deal
    return list(best.values())


def cheapest_per_destination(deals: Iterable[Deal]) -> list[Deal]:
    """One row per destination (its cheapest trip): the "where can I go?" view."""
    best: dict[str, Deal] = {}
    for deal in deals:
        current = best.get(deal.destination)
        if current is None or _price_sort_key(deal) < _price_sort_key(current):
            best[deal.destination] = deal
    return sort_deals(best.values())


@dataclass(frozen=True)
class DealFilter:
    """Optional post-discovery narrowing. Every criterion defaults to 'no limit'."""

    max_price: float | None = None
    min_trip_days: int | None = None
    max_trip_days: int | None = None
    depart_after: date | None = None  # inclusive
    depart_before: date | None = None  # inclusive
    destinations: frozenset[str] = field(default_factory=frozenset)
    exclude_destinations: frozenset[str] = field(default_factory=frozenset)
    source_types: frozenset[SourceType] = field(default_factory=frozenset)
    sources: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        for name in ("destinations", "exclude_destinations"):
            values = getattr(self, name)
            object.__setattr__(self, name, frozenset(v.strip().upper() for v in values))
        object.__setattr__(self, "source_types", frozenset(SourceType(t) for t in self.source_types))
        object.__setattr__(self, "sources", frozenset(self.sources))
        if (
            self.min_trip_days is not None
            and self.max_trip_days is not None
            and self.min_trip_days > self.max_trip_days
        ):
            raise ValueError("min_trip_days must not exceed max_trip_days")

    def matches(self, deal: Deal) -> bool:
        if self.max_price is not None and deal.price > self.max_price:
            return False
        if self.min_trip_days is not None and deal.trip_days < self.min_trip_days:
            return False
        if self.max_trip_days is not None and deal.trip_days > self.max_trip_days:
            return False
        if self.depart_after is not None and deal.departure_date < self.depart_after:
            return False
        if self.depart_before is not None and deal.departure_date > self.depart_before:
            return False
        if self.destinations and deal.destination not in self.destinations:
            return False
        if deal.destination in self.exclude_destinations:
            return False
        if self.source_types and deal.source_type not in self.source_types:
            return False
        if self.sources and deal.source not in self.sources:
            return False
        return True

    def apply(self, deals: Iterable[Deal]) -> list[Deal]:
        return [d for d in deals if self.matches(d)]
