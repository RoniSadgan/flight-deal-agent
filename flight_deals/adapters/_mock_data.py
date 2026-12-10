"""Deterministic fake-trip generator shared by the mock adapters.

Times are naive local wall-clock times and the generator ignores time-zone
offsets between airports. That is fine for mocks: time on the ground is
measured between two times at the same (destination) airport.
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
}

# Approximate direct block times from TLV, in minutes.
FLIGHT_MINUTES: dict[str, int] = {
    "LCA": 50, "PFO": 60, "ATH": 120, "RHO": 100, "SKG": 150, "SOF": 170,
    "OTP": 180, "BUD": 210, "KRK": 225, "WAW": 240, "PRG": 240, "VIE": 225,
    "BER": 255, "FCO": 210, "MXP": 240, "BCN": 285, "MAD": 315, "LIS": 345,
    "CDG": 285, "AMS": 290, "LTN": 300, "LHR": 315, "TBS": 150, "BUS": 140,
    "DXB": 190, "AUH": 195, "BKK": 660, "JFK": 720,
}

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


def generate_trips(
    query: SearchQuery,
    rng: random.Random,
    destinations: list[str],
    count: int,
    price_factor: float = 1.0,
    direct_probability: float | None = None,
) -> Iterator[MockTrip]:
    """Yield ``count`` random round trips inside the query window.

    ``direct_probability`` defaults to 0.7 for short-haul and 0.35 for long-haul.
    """
    window = (query.latest_departure - query.earliest_departure).days
    for _ in range(count):
        dest = rng.choice(destinations)
        departure = query.earliest_departure + timedelta(days=rng.randint(0, window))
        trip_days = rng.randint(query.min_trip_days, query.max_trip_days)
        return_ = departure + timedelta(days=trip_days)
        block = FLIGHT_MINUTES.get(dest, 240)

        p_direct = direct_probability if direct_probability is not None else (0.7 if block <= 300 else 0.35)
        if rng.random() < p_direct:
            out_conn = ret_conn = False
        else:
            out_conn, ret_conn = rng.choice([(True, True), (True, True), (True, False), (False, True)])

        outbound = _make_leg(rng, departure, (query.origin, dest), block, out_conn)
        inbound = _make_leg(rng, return_, (dest, query.origin), block, ret_conn)

        base = BASE_FARES_USD.get(dest, 200)
        price = base * price_factor * rng.uniform(0.6, 1.5) * (1 + 0.01 * trip_days)
        if out_conn or ret_conn:
            price *= CONNECTING_DISCOUNT
        # Rare edge case: a long connecting outbound can land after the return
        # flight leaves on a short trip; drop such impossible itineraries.
        if inbound.depart_at <= outbound.arrive_at:
            continue
        yield MockTrip(dest, departure, return_, round(price, 2), outbound, inbound)
