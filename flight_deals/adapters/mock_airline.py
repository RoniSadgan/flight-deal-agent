"""Mock direct-airline source (low-fare calendar style).

One adapter instance represents one carrier and only knows that carrier's
route network. Airlines price each direction separately, so the native
record has an ``outbound`` and an ``inbound`` leg, each with its own fare,
local times ("06:10", "01:20+1") and fare bundle. The adapter turns them
into a round-trip total with ``round_trip_total``. Records without an
inbound leg (one-way sale fares) raise ``NotRoundTripError``.
"""

from __future__ import annotations

import random
from typing import Iterable, Sequence

from flight_deals.adapters._mock_data import NO_DIRECT, MockLeg, generate_trips, scaled_count
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.config import DEFAULT_FX_PER_USD as FX_PER_USD
from flight_deals.models import Baggage, Deal, NotRoundTripError, SearchQuery, SourceType
from flight_deals.normalize import airport_name, parse_date, parse_time_on, round_trip_total

#: Fare bundle -> what it includes. Unknown bundles map to Baggage.UNKNOWN.
BUNDLE_BAGGAGE = {
    "basic": Baggage.PERSONAL_ITEM,
    "lite": Baggage.PERSONAL_ITEM,
    "standard": Baggage.CABIN_BAG,
    "classic": Baggage.CABIN_BAG,
    "plus": Baggage.CHECKED_BAG,
    "flex": Baggage.CHECKED_BAG,
}


def _clock(leg: MockLeg) -> tuple[str, str]:
    """Native 'HH:MM' strings; arrival gets '+N' when it lands on a later day."""
    days = (leg.arrive_at.date() - leg.depart_at.date()).days
    arr = f"{leg.arrive_at:%H:%M}" + (f"+{days}" if days else "")
    return f"{leg.depart_at:%H:%M}", arr


class MockAirlineAdapter(SourceAdapter):
    source_type = SourceType.AIRLINE
    ONE_WAY_EVERY = 8  # every Nth generated record is a one-way sale fare

    def __init__(
        self,
        name: str,
        carrier_code: str,
        carrier_name: str,
        routes: Sequence[str],
        fare_currency: str = "EUR",
        price_factor: float = 1.0,
        bundles: Sequence[str] = ("basic", "standard", "plus"),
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
        self.bundles = list(bundles)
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
        # An airline's own site sells its nonstop flights.
        trips = generate_trips(query, rng, [r for r in self.routes if r not in NO_DIRECT],
                               scaled_count(query, self.count), self.price_factor, direct_probability=1.0)
        for i, trip in enumerate(trips):
            total = trip.price_usd * FX_PER_USD[self.fare_currency]
            out_share = rng.uniform(0.4, 0.6)
            record: RawRecord = {"carrier": self.carrier_code, "bundle": rng.choice(self.bundles)}
            for key, leg, day, route, share in (
                ("outbound", trip.outbound, trip.departure, f"{query.origin}-{trip.destination}", out_share),
                ("inbound", trip.inbound, trip.return_, f"{trip.destination}-{query.origin}", 1 - out_share),
            ):
                dep, arr = _clock(leg)
                record[key] = {
                    "route": route,
                    "date": f"{day:%d/%m/%Y}",
                    "dep": dep,
                    "arr": arr,
                    "fare": {"amount": f"{total * share:.2f}", "currency": self.fare_currency},
                    "seatsLeft": rng.randint(1, 9),
                }
            if (i + 1) % self.ONE_WAY_EVERY == 0:
                del record["inbound"]
            out.append(record)
        return out

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        outbound = record["outbound"]
        inbound = record.get("inbound")
        if not inbound:
            raise NotRoundTripError("one-way fare: no inbound leg")
        origin, dest = outbound["route"].split("-")
        back_from, back_to = inbound["route"].split("-")
        if (back_from, back_to) != (dest, origin):
            raise NotRoundTripError(f"inbound {inbound['route']} does not return to {origin}")
        dep, ret = parse_date(outbound["date"]), parse_date(inbound["date"])
        price, currency = round_trip_total(
            (float(outbound["fare"]["amount"]), outbound["fare"]["currency"]),
            (float(inbound["fare"]["amount"]), inbound["fare"]["currency"]),
        )
        bundle = (record.get("bundle") or "unknown").lower()
        return Deal(
            origin=origin,
            destination=dest,
            destination_name=airport_name(dest),
            departure_date=dep,
            return_date=ret,
            price=price,
            currency=currency,
            source=self.name,
            source_type=self.source_type,
            airline=self.carrier_name,
            url=(
                f"{self.booking_base}?from={origin}&to={dest}"
                f"&out={dep.isoformat()}&ret={ret.isoformat()}"
            ),
            fare_type=bundle,
            baggage_included=BUNDLE_BAGGAGE.get(bundle, Baggage.UNKNOWN),
            outbound_stops=len(outbound.get("via", [])),
            return_stops=len(inbound.get("via", [])),
            layover_airports=tuple(outbound.get("via", [])) + tuple(inbound.get("via", [])),
            depart_at=parse_time_on(dep, outbound["dep"]),
            arrive_at=parse_time_on(dep, outbound["arr"]),
            return_depart_at=parse_time_on(ret, inbound["dep"]),
            return_arrive_at=parse_time_on(ret, inbound["arr"]),
        )


def legacy_carrier() -> MockAirlineAdapter:
    return MockAirlineAdapter(
        name="mock_airline_legacy",
        carrier_code="LY",
        carrier_name="El Al",
        routes=["ATH", "LCA", "FCO", "CDG", "LHR", "BCN", "BUD", "PRG", "JFK", "BKK", "DXB"],
        fare_currency="USD",
        price_factor=1.15,
        bundles=("lite", "classic", "flex"),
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
        bundles=("basic", "basic", "standard", "plus"),
        seed=23,
    )
