"""Mock direct-airline source (low-fare calendar style).

One adapter instance represents one carrier and only knows that carrier's
route network. Native records use "TLV-ATH" route strings, dd/mm/yyyy dates
and a nested fare object with a string amount.
"""

from __future__ import annotations

import random
from typing import Iterable, Sequence

from flight_deals.adapters._mock_data import generate_trips
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.config import DEFAULT_FX_PER_USD as FX_PER_USD
from flight_deals.models import Deal, SearchQuery, SourceType
from flight_deals.normalize import airport_name, parse_date


class MockAirlineAdapter(SourceAdapter):
    source_type = SourceType.AIRLINE

    def __init__(
        self,
        name: str,
        carrier_code: str,
        carrier_name: str,
        routes: Sequence[str],
        fare_currency: str = "EUR",
        price_factor: float = 1.0,
        seed: int = 1,
        count: int = 25,
        records: list[RawRecord] | None = None,
    ) -> None:
        self.name = name
        super().__init__()
        self.carrier_code = carrier_code
        self.carrier_name = carrier_name
        self.routes = list(routes)
        self.fare_currency = fare_currency
        self.price_factor = price_factor
        self.seed = seed
        self.count = count
        self._records = records

    @property
    def booking_base(self) -> str:
        return f"https://{self.carrier_code.lower()}.airline.example/book"

    def fetch_raw(self, query: SearchQuery) -> Iterable[RawRecord]:
        if self._records is not None:
            return list(self._records)
        rng = random.Random(f"{self.name}:{self.seed}")
        out = []
        for trip in generate_trips(query, rng, self.routes, self.count, self.price_factor):
            fare = trip.price_usd * FX_PER_USD[self.fare_currency]
            out.append(
                {
                    "route": f"{query.origin}-{trip.destination}",
                    "out": f"{trip.departure:%d/%m/%Y}",
                    "ret": f"{trip.return_:%d/%m/%Y}",
                    "fare": {"amount": f"{fare:.2f}", "currency": self.fare_currency},
                    "carrier": self.carrier_code,
                    "seatsLeft": rng.randint(1, 9),
                }
            )
        return out

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        origin, dest = record["route"].split("-")
        dep, ret = parse_date(record["out"]), parse_date(record["ret"])
        fare = record["fare"]
        return Deal(
            origin=origin,
            destination=dest,
            destination_name=airport_name(dest),
            departure_date=dep,
            return_date=ret,
            price=float(fare["amount"]),
            currency=fare["currency"],
            source=self.name,
            source_type=self.source_type,
            airline=self.carrier_name,
            url=(
                f"{self.booking_base}?from={origin}&to={dest}"
                f"&out={dep.isoformat()}&ret={ret.isoformat()}"
            ),
        )


def legacy_carrier() -> MockAirlineAdapter:
    return MockAirlineAdapter(
        name="mock_airline_legacy",
        carrier_code="LY",
        carrier_name="El Al",
        routes=["ATH", "LCA", "FCO", "CDG", "LHR", "BCN", "BUD", "PRG", "JFK", "BKK", "DXB"],
        fare_currency="USD",
        price_factor=1.15,
        seed=11,
    )


def low_cost_carrier() -> MockAirlineAdapter:
    return MockAirlineAdapter(
        name="mock_airline_lowcost",
        carrier_code="W6",
        carrier_name="Wizz Air",
        routes=["BUD", "OTP", "SOF", "KRK", "WAW", "VIE", "LTN", "FCO", "ATH", "LCA", "AUH"],
        fare_currency="EUR",
        price_factor=0.75,
        seed=23,
    )
