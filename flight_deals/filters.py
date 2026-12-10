"""Ranking, de-duplication and optional filtering of normalized deals.

Nothing here is required up front. The agent discovers first, and these
filters only narrow results when the user asks (e.g. ``--max-price`` later).

Ranking: ``stop_penalty_pct`` adds a share of the price per stop to a deal's
*ranking score* (the displayed price never changes). With the default 0.10
from Settings, a direct flight that costs up to ~10% more ranks above a
1-stop flight. Unknown stops are scored like one stop. With 0, deals sort by
price alone, and direct flights still win exact ties.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from flight_deals.models import Deal, SourceType

UNKNOWN_STOPS_PENALTY = 1  # treat "source didn't say" like one stop when ranking


def _stops_for_rank(deal: Deal) -> int:
    return UNKNOWN_STOPS_PENALTY if deal.stops is None else deal.stops


def rank_key(deal: Deal, stop_penalty_pct: float = 0.0) -> tuple:
    stops = _stops_for_rank(deal)
    score = deal.price * (1 + stop_penalty_pct * stops)
    # Stable, human-friendly tie-breakers: fewer stops, sooner, shorter, A-Z.
    return (
        round(score, 6),
        stops,
        deal.stops is None,
        deal.price,
        deal.departure_date,
        deal.trip_days,
        deal.destination,
        deal.source,
    )


def sort_deals(
    deals: Iterable[Deal], descending: bool = False, stop_penalty_pct: float = 0.0
) -> list[Deal]:
    """Best first: cheapest, with an optional preference for direct flights."""
    return sorted(deals, key=lambda d: rank_key(d, stop_penalty_pct), reverse=descending)


def _best_by(deals: Iterable[Deal], key_fn, stop_penalty_pct: float) -> list[Deal]:
    best: dict = {}
    for deal in deals:
        k = key_fn(deal)
        current = best.get(k)
        if current is None or rank_key(deal, stop_penalty_pct) < rank_key(current, stop_penalty_pct):
            best[k] = deal
    return list(best.values())


def dedupe(deals: Iterable[Deal], stop_penalty_pct: float = 0.0) -> list[Deal]:
    """Collapse the same trip seen at several sources, keeping the best offer.

    Direct and connecting versions of the same dates are kept apart
    (see ``Deal.dedupe_key``).
    """
    return _best_by(deals, lambda d: d.dedupe_key, stop_penalty_pct)


def cheapest_per_destination(deals: Iterable[Deal], stop_penalty_pct: float = 0.0) -> list[Deal]:
    """One row per destination (its best trip): the "where can I go?" view."""
    return sort_deals(_best_by(deals, lambda d: d.destination, stop_penalty_pct),
                      stop_penalty_pct=stop_penalty_pct)


@dataclass(frozen=True)
class DealFilter:
    """Optional post-discovery narrowing. Every criterion defaults to 'no limit'.

    Stop filters are strict: when ``direct_only``/``max_stops`` is set, deals
    whose stops are unknown are excluded. With ``max_layover_minutes``,
    connecting deals with unknown layover durations are excluded too, because
    they cannot be verified. Direct deals always pass the layover check.
    """

    max_price: float | None = None
    min_trip_days: int | None = None
    max_trip_days: int | None = None
    depart_after: date | None = None  # inclusive
    depart_before: date | None = None  # inclusive
    destinations: frozenset[str] = field(default_factory=frozenset)
    exclude_destinations: frozenset[str] = field(default_factory=frozenset)
    source_types: frozenset[SourceType] = field(default_factory=frozenset)
    sources: frozenset[str] = field(default_factory=frozenset)
    direct_only: bool = False
    max_stops: int | None = None
    max_layover_minutes: int | None = None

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
        if self.max_stops is not None and self.max_stops < 0:
            raise ValueError("max_stops must be >= 0")
        if self.max_layover_minutes is not None and self.max_layover_minutes < 0:
            raise ValueError("max_layover_minutes must be >= 0")

    @property
    def effective_max_stops(self) -> int | None:
        if self.direct_only:
            return 0
        return self.max_stops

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
        max_stops = self.effective_max_stops
        if max_stops is not None and (deal.stops is None or deal.stops > max_stops):
            return False
        if self.max_layover_minutes is not None and not deal.is_direct:
            longest = deal.max_layover_minutes
            if longest is None or longest > self.max_layover_minutes:
                return False
        return True

    def apply(self, deals: Iterable[Deal]) -> list[Deal]:
        return [d for d in deals if self.matches(d)]
