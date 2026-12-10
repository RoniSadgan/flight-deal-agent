"""Mock meta-search aggregator (Skyscanner-style "search everywhere").

The native record mimics a browse-quotes response: legs keyed by place id,
ISO datetimes, prices in ILS, and carriers as a list of codes.
"""

from __future__ import annotations

import random
from typing import Iterable

from flight_deals.adapters._mock_data import BASE_FARES_USD, generate_trips
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.config import DEFAULT_FX_PER_USD as FX_PER_USD
from flight_deals.models import Deal, SearchQuery, SourceType
from flight_deals.normalize import airport_name, parse_date


class MockAggregatorAdapter(SourceAdapter):
    name = "mock_aggregator"
    source_type = SourceType.AGGREGATOR
    base_url = "https://aggregator.example/transport/flights"

    CARRIERS = ["W6", "FR", "LY", "6H", "IZ", "A3", "U2", "LO"]

    def __init__(
        self,
        seed: int = 42,
        count: int = 60,
        records: list[RawRecord] | None = None,
    ) -> None:
        super().__init__()
        self.seed = seed
        self.count = count
        self._records = records

    def fetch_raw(self, query: SearchQuery) -> Iterable[RawRecord]:
        if self._records is not None:
            return list(self._records)
        rng = random.Random(f"{self.name}:{self.seed}")
        out = []
        for trip in generate_trips(query, rng, list(BASE_FARES_USD), self.count):
            out.append(
                {
                    "QuoteId": len(out) + 1,
                    "MinPrice": round(trip.price_usd * FX_PER_USD["ILS"]),
                    "Currency": "ILS",
                    "Direct": rng.random() < 0.6,
                    "OutboundLeg": {
                        "OriginId": query.origin,
                        "DestinationId": trip.destination,
                        "DepartureDate": trip.departure.isoformat() + "T00:00:00",
                        "CarrierIds": [rng.choice(self.CARRIERS)],
                    },
                    "InboundLeg": {
                        "OriginId": trip.destination,
                        "DestinationId": query.origin,
                        "DepartureDate": trip.return_.isoformat() + "T00:00:00",
                    },
                }
            )
        return out

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        out, inbound = record["OutboundLeg"], record["InboundLeg"]
        dest = out["DestinationId"]
        dep = parse_date(out["DepartureDate"])
        ret = parse_date(inbound["DepartureDate"])
        carriers = out.get("CarrierIds") or []
        return Deal(
            origin=out["OriginId"],
            destination=dest,
            destination_name=airport_name(dest),
            departure_date=dep,
            return_date=ret,
            price=float(record["MinPrice"]),
            currency=record["Currency"],
            source=self.name,
            source_type=self.source_type,
            airline=",".join(carriers),
            url=(
                f"{self.base_url}/{out['OriginId'].lower()}/{dest.lower()}/"
                f"{dep:%y%m%d}/{ret:%y%m%d}"
            ),
        )
