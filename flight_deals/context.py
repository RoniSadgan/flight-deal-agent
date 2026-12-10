"""Deal context: tags and value notes, in the spirit of a curated deal site.

Tags describe a deal and never hide it. They only filter when the user
explicitly asks (``--tag price-drop``). Relative-value tags compare a fare
with every other fare to the same destination in this search; the baseline
uses all in-scope fares, before optional filters, so filters cannot distort
"typical".

Tags:
  direct            nonstop both ways
  direct-friendly   direct, and within 15% of the cheapest fare to that destination
  short-trip        3 nights or fewer
  weekend           leaves Thu/Fri/Sat for 2-3 nights
  long-stay         10 nights or more
  bag-included      cabin or checked bag included in the fare
  cheapest-to-dest  lowest fare to that destination in this search (2+ fares)
  great-value       25%+ below the median fare to that destination (4+ fares)
  good-value        15-25% below that median (4+ fares)
  price-drop        cheaper than when this exact trip was last seen (history)
  new-low           lowest price recorded for this route (history)
  quality-warning   late/red-eye arrival, early return, short stay or long layover
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Callable, Iterable

from flight_deals.history import PriceHistory, is_meaningful_drop
from flight_deals.models import Baggage, Deal
from flight_deals.places import display_name
from flight_deals.quality import quality_notes

ALL_TAGS = (
    "direct", "direct-friendly", "short-trip", "weekend", "long-stay", "bag-included",
    "cheapest-to-dest", "great-value", "good-value", "price-drop", "new-low", "quality-warning",
)

DIRECT_FRIENDLY_PCT = 0.15
GREAT_VALUE_PCT = 0.25
GOOD_VALUE_PCT = 0.15
MIN_FARES_FOR_MEDIAN = 4


@dataclass(frozen=True)
class DealContext:
    tags: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default=())

    def has(self, tag: str) -> bool:
        return tag in self.tags


def _money(usd: float) -> str:
    return f"${usd:,.0f}"


def build_context(
    deals: Iterable[Deal],
    price_usd: Callable[[Deal], float],
    history: PriceHistory | None = None,
    today=None,
) -> dict[tuple, DealContext]:
    """Return ``{deal.dedupe_key: DealContext}`` for every deal."""
    deals = list(deals)
    usd = {d.dedupe_key: price_usd(d) for d in deals}
    by_dest: dict[str, list[float]] = {}
    for d in deals:
        by_dest.setdefault(d.destination, []).append(usd[d.dedupe_key])
    cheapest = {k: min(v) for k, v in by_dest.items()}
    medians = {k: statistics.median(v) for k, v in by_dest.items() if len(v) >= MIN_FARES_FOR_MEDIAN}

    out: dict[tuple, DealContext] = {}
    for d in deals:
        p = usd[d.dedupe_key]
        tags: list[str] = []
        notes: list[str] = []
        name = display_name(d.destination)

        if d.is_direct:
            tags.append("direct")
            if p <= cheapest[d.destination] * (1 + DIRECT_FRIENDLY_PCT):
                tags.append("direct-friendly")
        if d.trip_days <= 3:
            tags.append("short-trip")
        if d.departure_date.weekday() in (3, 4, 5) and 2 <= d.trip_days <= 3:
            tags.append("weekend")
        if d.trip_days >= 10:
            tags.append("long-stay")
        if d.baggage_included in (Baggage.CABIN_BAG, Baggage.CHECKED_BAG):
            tags.append("bag-included")
        if len(by_dest[d.destination]) >= 2 and p <= cheapest[d.destination]:
            tags.append("cheapest-to-dest")

        median = medians.get(d.destination)
        if median:
            below = 1 - p / median
            if below >= GREAT_VALUE_PCT:
                tags.append("great-value")
            elif below >= GOOD_VALUE_PCT:
                tags.append("good-value")
            if below >= GOOD_VALUE_PCT:
                n = len(by_dest[d.destination])
                notes.append(f"{below:.0%} below typical for {name} (median {_money(median)} over {n} fares)")

        if history is not None:
            prev = history.previous(d, before=today)
            if prev and is_meaningful_drop(prev.price_usd, p):
                tags.append("price-drop")
                change = prev.price_usd - p
                notes.append(f"↓ {_money(change)} ({change / prev.price_usd:.0%}) since {prev.last_seen}")
            low = history.route_low(d, before=today)
            if low and p < low[0] * 0.99:
                tags.append("new-low")
                notes.append(f"lowest {d.origin}→{name} seen (prev low {_money(low[0])} on {low[1]})")

        if quality_notes(d):
            tags.append("quality-warning")
        out[d.dedupe_key] = DealContext(tuple(tags), tuple(notes))
    return out
