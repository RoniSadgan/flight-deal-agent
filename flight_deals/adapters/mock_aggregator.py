"""Mock meta-search aggregator (Skyscanner-style "search everywhere").

The native record mimics a browse-quotes response: legs keyed by place id,
ISO datetimes, prices in ILS, carriers as a list of codes, and each leg's
connections as a ``Stops`` list. Quotes carry a ``TripType``; ``OneWay``
quotes (no inbound leg) are rejected because their price is not a
round-trip total.
"""

from __future__ import annotations

import random
from typing import Iterable

from flight_deals.adapters._mock_data import BASE_FARES_USD, MockLeg, generate_trips, scaled_count
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.config import DEFAULT_FX_PER_USD as FX_PER_USD
from flight_deals.models import Deal, NotRoundTripError, SearchQuery, SourceType
from flight_deals.normalize import airport_name, parse_date, parse_datetime


def _native_leg(leg: MockLeg, origin: str, dest: str) -> dict:
    return {
        "OriginId": origin,
        "DestinationId": dest,
        "DepartureDate": leg.depart_at.date().isoformat() + "T00:00:00",
        "DepartureDateTime": leg.depart_at.isoformat(),
        "ArrivalDateTime": leg.arrive_at.isoformat(),
        "Stops": [{"Code": code, "LayoverMinutes": mins} for code, mins in leg.layovers],
    }


class MockAggregatorAdapter(SourceAdapter):
    name = "mock_aggregator"
    source_type = SourceType.AGGREGATOR
    base_url = "https://aggregator.example/transport/flights"

    CARRIERS = ["W6", "FR", "LY", "6H", "IZ", "A3", "U2", "LO", "TK"]
    ONE_WAY_EVERY = 12  # every Nth generated quote is a one-way fare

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
        for i, trip in enumerate(generate_trips(query, rng, list(BASE_FARES_USD), scaled_count(query, self.count))):
            one_way = (i + 1) % self.ONE_WAY_EVERY == 0
            outbound = _native_leg(trip.outbound, query.origin, trip.destination)
            outbound["CarrierIds"] = [rng.choice(self.CARRIERS)]
            record = {
                "QuoteId": i + 1,
                "TripType": "OneWay" if one_way else "RoundTrip",
                "MinPrice": round(trip.price_usd * FX_PER_USD["ILS"] * (0.5 if one_way else 1)),
                "Currency": "ILS",
                "Direct": trip.stops == 0,
                "OutboundLeg": outbound,
            }
            if not one_way:
                record["InboundLeg"] = _native_leg(trip.inbound, trip.destination, query.origin)
            out.append(record)
        return out

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        trip_type = record.get("TripType", "")
        inbound = record.get("InboundLeg")
        if trip_type != "RoundTrip" or not inbound:
            raise NotRoundTripError(f"quote {record.get('QuoteId')} is {trip_type or 'untyped'}")
        out = record["OutboundLeg"]
        dest = out["DestinationId"]
        dep = parse_date(out["DepartureDate"])
        ret = parse_date(inbound["DepartureDate"])
        out_stops = out.get("Stops")
        in_stops = inbound.get("Stops")
        stops_known = out_stops is not None and in_stops is not None
        layovers = (out_stops or []) + (in_stops or [])
        carriers = out.get("CarrierIds") or []
        times = {
            k: parse_datetime(leg.get(key))
            for k, leg, key in (
                ("depart_at", out, "DepartureDateTime"),
                ("arrive_at", out, "ArrivalDateTime"),
                ("return_depart_at", inbound, "DepartureDateTime"),
                ("return_arrive_at", inbound, "ArrivalDateTime"),
            )
        }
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
            outbound_stops=len(out_stops) if stops_known else None,
            return_stops=len(in_stops) if stops_known else None,
            stops=None if stops_known else (0 if record.get("Direct") else None),
            layover_airports=tuple(s["Code"] for s in layovers) if stops_known else (),
            layover_minutes=(
                tuple(s["LayoverMinutes"] for s in layovers)
                if stops_known and all("LayoverMinutes" in s for s in layovers)
                else ()
            ),
            **times,
        )
