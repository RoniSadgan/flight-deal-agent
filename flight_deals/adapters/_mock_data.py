"""Deterministic fake-trip generator shared by the mock adapters."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta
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


@dataclass(frozen=True)
class MockTrip:
    destination: str
    departure: date
    return_: date
    price_usd: float


def generate_trips(
    query: SearchQuery,
    rng: random.Random,
    destinations: list[str],
    count: int,
    price_factor: float = 1.0,
) -> Iterator[MockTrip]:
    window = (query.latest_departure - query.earliest_departure).days
    for _ in range(count):
        dest = rng.choice(destinations)
        departure = query.earliest_departure + timedelta(days=rng.randint(0, window))
        trip_days = rng.randint(query.min_trip_days, query.max_trip_days)
        base = BASE_FARES_USD.get(dest, 200)
        # Random noise plus a small premium for longer trips.
        price = base * price_factor * rng.uniform(0.6, 1.5) * (1 + 0.01 * trip_days)
        yield MockTrip(dest, departure, departure + timedelta(days=trip_days), round(price, 2))
