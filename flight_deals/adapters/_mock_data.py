"""Deterministic fake-trip generator shared by the mock adapters.

Times are naive local wall-clock times and the generator ignores time-zone
offsets between airports. That is fine for mocks: time on the ground is
measured between two times at the same (destination) airport.

Prices follow a simple seasonal curve (summer and holidays dearer) and a
small day-to-day drift keyed on ``query.as_of``. The drift does not change
which trips are generated, only their prices, so running the same search on
two different days shows price drops and rises, as a live market would.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterator

from flight_deals.models import SearchQuery

# Rough USD round-trip base fares from TLV, used only to make mock data plausible.
BASE_FARES_USD: dict[str, float] = {
    "LCA": 70, "PFO": 85, "ATH": 110, "RHO": 120, "SKG": 125, "SOF": 105,
    "OTP": 95, "BUD": 120, "KRK": 130, "WAW": 135, "PRG": 150, "VIE": 165,
    "BER": 170, "FCO": 160, "MXP": 150, "BCN": 190, "MAD": 210, "LIS": 260,
    "CDG": 230, "AMS": 240, "LTN": 180, "LHR": 300, "TBS": 140, "BUS": 150,
    "DXB": 220, "AUH": 230, "BKK": 520, "JFK": 650,
    "HKT": 610, "CNX": 640, "GRU": 880, "GIG": 920,
}

# Approximate direct block times from TLV, in minutes.
FLIGHT_MINUTES: dict[str, int] = {
    "LCA": 50, "PFO": 60, "ATH": 120, "RHO": 100, "SKG": 150, "SOF": 170,
    "OTP": 180, "BUD": 210, "KRK": 225, "WAW": 240, "PRG": 240, "VIE": 225,
    "BER": 255, "FCO": 210, "MXP": 240, "BCN": 285, "MAD": 315, "LIS": 345,
    "CDG": 285, "AMS": 290, "LTN": 300, "LHR": 315, "TBS": 150, "BUS": 140,
    "DXB": 190, "AUH": 195, "BKK": 660, "JFK": 720,
    "HKT": 720, "CNX": 700, "GRU": 900, "GIG": 930,
}

# No nonstop service from TLV in the mock world: always connecting.
NO_DIRECT = frozenset({"HKT", "CNX", "GRU", "GIG"})

# Month -> price multiplier (peak summer and holidays dearer, shoulder months cheaper).
SEASONALITY = {1: 0.9, 2: 0.85, 3: 0.95, 4: 1.05, 5: 1.0, 6: 1.15,
               7: 1.35, 8: 1.35, 9: 1.05, 10: 1.0, 11: 0.85, 12: 1.15}

DAILY_DRIFT = 0.06  # max +/- share a fare moves between search days

HUBS = ["IST", "ATH", "FCO", "VIE", "WAW", "MUC", "ZRH", "AUH", "LCA"]

CONNECTING_DISCOUNT = 0.82  # connecting itineraries are usually cheaper


@dataclass(frozen=True)
class MockLeg:
    depart_at: datetime
    arrive_at: datetime
    layovers: tuple[tuple[str, int], ...]  # (airport, minutes)

    @property
    def stops(self) -> int:
        return len(self.layovers)


@dataclass(frozen=True)
class MockTrip:
    destination: str
    departure: date
    return_: date
    price_usd: float
    outbound: MockLeg
    inbound: MockLeg

    @property
    def stops(self) -> int:
        return max(self.outbound.stops, self.inbound.stops)

    @property
    def layovers(self) -> tuple[tuple[str, int], ...]:
        return self.outbound.layovers + self.inbound.layovers


def _make_leg(rng: random.Random, day: date, ends: tuple[str, str], block: int, connecting: bool) -> MockLeg:
    depart = datetime.combine(day, time(rng.randrange(24), rng.randrange(0, 60, 5)))
    if not connecting:
        return MockLeg(depart, depart + timedelta(minutes=block), ())
    n_stops = 2 if block > 400 and rng.random() < 0.25 else 1
    hubs = rng.sample([h for h in HUBS if h not in ends], n_stops)
    layovers = tuple((h, rng.randrange(45, 540, 5)) for h in hubs)
    total = int(block * 1.25) + sum(m for _, m in layovers)
    return MockLeg(depart, depart + timedelta(minutes=total), layovers)


def scaled_count(query: SearchQuery, base: int) -> int:
    """More quotes for wider windows (a year has more fares than a month)."""
    return base * max(1, round(query.window_days / 90))


def market_drift(dest: str, departure: date, return_: date, as_of: date | None) -> float:
    """Deterministic per-trip, per-search-day price factor in [1-d, 1+d]."""
    if as_of is None:
        return 1.0
    r = random.Random(f"drift:{dest}:{departure}:{return_}:{as_of}")
    return 1 + DAILY_DRIFT * (2 * r.random() - 1)


def generate_trips(
    query: SearchQuery,
    rng: random.Random,
    destinations: list[str],
    count: int,
    price_factor: float = 1.0,
    direct_probability: float | None = None,
) -> Iterator[MockTrip]:
    """Yield up to ``count`` random round trips inside every window of the query.

    Only destinations the query allows are used ("everywhere" allows all).
    ``direct_probability`` defaults to 0.7 for short-haul and 0.35 for
    long-haul, and is 0 for routes in ``NO_DIRECT``.
    """
    allowed = [d for d in destinations if query.allows_destination(d) and d != query.origin]
    if not allowed:
        return
    window = (query.latest_departure - query.earliest_departure).days
    for _ in range(count):
        dest = rng.choice(allowed)
        departure = query.earliest_departure + timedelta(days=rng.randint(0, window))
        nights = query.nights_range(departure)
        if nights is None:
            rng.random()  # keep the stream aligned
            continue
        trip_days = rng.randint(*nights)
        return_ = departure + timedelta(days=trip_days)
        block = FLIGHT_MINUTES.get(dest, 240)

        if dest in NO_DIRECT:
            p_direct = 0.0
        elif direct_probability is not None:
            p_direct = direct_probability
        else:
            p_direct = 0.7 if block <= 300 else 0.35
        if rng.random() < p_direct:
            out_conn = ret_conn = False
        else:
            out_conn, ret_conn = rng.choice([(True, True), (True, True), (True, False), (False, True)])

        outbound = _make_leg(rng, departure, (query.origin, dest), block, out_conn)
        inbound = _make_leg(rng, return_, (dest, query.origin), block, ret_conn)

        base = BASE_FARES_USD.get(dest, 200)
        price = base * price_factor * rng.uniform(0.6, 1.5) * (1 + 0.01 * trip_days)
        price *= SEASONALITY[departure.month]
        price *= market_drift(dest, departure, return_, query.as_of)
        if out_conn or ret_conn:
            price *= CONNECTING_DISCOUNT
        # Rare edge case: a long connecting outbound can land after the return
        # flight leaves on a short trip; drop such impossible itineraries.
        if inbound.depart_at <= outbound.arrive_at:
            continue
        yield MockTrip(dest, departure, return_, round(price, 2), outbound, inbound)
