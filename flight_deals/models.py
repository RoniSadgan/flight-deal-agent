"""Core data models shared by every adapter and by the agent."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date, datetime
from enum import Enum

TRIP_TYPE = "round_trip"


class SourceType(str, Enum):
    """The kind of source a deal came from."""

    AGGREGATOR = "aggregator"  # meta-search, e.g. a Skyscanner-style "explore everywhere"
    DEAL_SITE = "deal_site"  # curated deal feeds, e.g. Secret Flights-style posts
    AIRLINE = "airline"  # direct airline fare/low-fare-calendar APIs


class Baggage(str, Enum):
    """Most generous bag allowance included in the fare, when the source says."""

    PERSONAL_ITEM = "personal_item"  # under-seat bag only
    CABIN_BAG = "cabin_bag"  # overhead trolley included
    CHECKED_BAG = "checked_bag"  # hold bag included
    UNKNOWN = "unknown"


class NotRoundTripError(ValueError):
    """A fare that is not a verified round-trip total (one-way, single leg, ambiguous).

    Adapters raise this from ``normalize()``; ``SourceAdapter.search`` counts
    these separately from malformed records.
    """


@dataclass(frozen=True)
class SearchQuery:
    """An open-ended search: origin + date window, no destination or budget."""

    origin: str
    earliest_departure: date
    latest_departure: date
    min_trip_days: int
    max_trip_days: int
    currency: str = "USD"

    def __post_init__(self) -> None:
        if self.latest_departure < self.earliest_departure:
            raise ValueError("latest_departure must not be before earliest_departure")
        if not 0 <= self.min_trip_days <= self.max_trip_days:
            raise ValueError("require 0 <= min_trip_days <= max_trip_days")


def _iata(code: str) -> str:
    code = code.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise ValueError(f"not an IATA airport code: {code!r}")
    return code


@dataclass(frozen=True)
class Deal:
    """One round-trip fare, normalized to the common schema.

    Every Deal is a round trip: ``price`` is always the total fare for both
    directions, per adult. Adapters must not build a Deal from a one-way fare;
    they combine both legs with ``normalize.round_trip_total`` or raise
    ``NotRoundTripError``.

    Required schema: destination, departure_date, return_date, trip_days,
    price, source, airline, url.

    Stops and layovers:
      * ``stops``: the most stops in either direction (0 = direct both ways),
        or None when the source does not say.
      * ``layover_airports`` / ``layover_minutes``: every connection in
        travel order (outbound first, then return). Minutes may be empty when
        unknown; otherwise they align with the airports.
      * ``outbound_stops`` / ``return_stops``: per-direction split, when known.

    Times (``depart_at`` etc.) are local wall-clock times. ``arrive_at`` and
    ``return_depart_at`` are both at the destination, so the time on the
    ground (``effective_days``) needs no time-zone maths.
    """

    destination: str  # IATA airport/city code, upper-case
    departure_date: date
    return_date: date
    price: float  # TOTAL round-trip price per adult, in ``currency``
    source: str  # adapter name
    airline: str  # carrier name or IATA code; "" when the source does not say
    url: str
    origin: str = "TLV"
    currency: str = "USD"
    source_type: SourceType = SourceType.AGGREGATOR
    destination_name: str = ""
    # Fare metadata
    fare_type: str = "unknown"  # fare brand/bundle as the source names it, e.g. "basic"
    baggage_included: Baggage = Baggage.UNKNOWN
    # Stops / layovers
    stops: int | None = None
    layover_airports: tuple[str, ...] = ()
    layover_minutes: tuple[int, ...] = ()
    outbound_stops: int | None = None
    return_stops: int | None = None
    # Local times, when the source provides them
    depart_at: datetime | None = None  # leave origin
    arrive_at: datetime | None = None  # land at destination
    return_depart_at: datetime | None = None  # leave destination
    return_arrive_at: datetime | None = None  # land back at origin
    trip_days: int = field(init=False)

    def __post_init__(self) -> None:
        set_ = lambda name, value: object.__setattr__(self, name, value)  # noqa: E731

        dest = self.destination.strip().upper()
        if not dest:
            raise ValueError("destination is required")
        set_("destination", dest)
        set_("origin", self.origin.strip().upper())
        set_("currency", self.currency.strip().upper())
        if self.return_date < self.departure_date:
            raise NotRoundTripError(
                f"return_date {self.return_date} is before departure_date {self.departure_date}"
            )
        if self.price <= 0:
            raise ValueError(f"price must be positive, got {self.price}")
        set_("price", round(float(self.price), 2))
        set_("trip_days", (self.return_date - self.departure_date).days)
        set_("baggage_included", Baggage(self.baggage_included))
        set_("fare_type", (self.fare_type or "unknown").strip().lower())
        self._validate_stops(set_)
        self._validate_times()

    def _validate_stops(self, set_) -> None:
        airports = tuple(_iata(a) for a in self.layover_airports)
        minutes = tuple(int(m) for m in self.layover_minutes)
        set_("layover_airports", airports)
        set_("layover_minutes", minutes)

        out, ret = self.outbound_stops, self.return_stops
        for value in (self.stops, out, ret):
            if value is not None and value < 0:
                raise ValueError("stop counts must be >= 0")
        if out is not None and ret is not None:
            derived = max(out, ret)
            if self.stops is not None and self.stops != derived:
                raise ValueError(f"stops={self.stops} disagrees with outbound/return {out}/{ret}")
            set_("stops", derived)
            if airports and len(airports) != out + ret:
                raise ValueError("layover_airports must list outbound_stops + return_stops airports")
        if airports and not self.stops:
            raise ValueError("layover_airports given but stops is 0 or unknown")
        if minutes and len(minutes) != len(airports):
            raise ValueError("layover_minutes must align with layover_airports")
        if any(m < 0 for m in minutes):
            raise ValueError("layover_minutes must be >= 0")

    def _validate_times(self) -> None:
        if self.depart_at and self.depart_at.date() != self.departure_date:
            raise ValueError("depart_at does not fall on departure_date")
        if self.return_depart_at and self.return_depart_at.date() != self.return_date:
            raise ValueError("return_depart_at does not fall on return_date")
        if self.arrive_at and self.return_depart_at and self.return_depart_at <= self.arrive_at:
            raise ValueError("return flight leaves before the outbound flight lands")

    # -- derived values ----------------------------------------------------

    @property
    def trip_type(self) -> str:
        return TRIP_TYPE

    @property
    def is_direct(self) -> bool:
        return self.stops == 0

    @property
    def max_layover_minutes(self) -> int | None:
        return max(self.layover_minutes) if self.layover_minutes else None

    @property
    def effective_days(self) -> float | None:
        """Days actually on the ground at the destination, when times are known."""
        if self.arrive_at is None or self.return_depart_at is None:
            return None
        return round((self.return_depart_at - self.arrive_at).total_seconds() / 86400, 1)

    @property
    def dedupe_key(self) -> tuple:
        """Same trip offered by several sources collapses onto one key.

        Stops are part of the key so a direct option and a connecting option
        on the same dates are both kept and the user can choose.
        """
        return (self.origin, self.destination, self.departure_date, self.return_date, self.stops)

    def to_dict(self) -> dict:
        data: dict = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, Enum):
                value = value.value
            elif isinstance(value, (date, datetime)):
                value = value.isoformat()
            elif isinstance(value, tuple):
                value = list(value)
            data[f.name] = value
        data["trip_type"] = self.trip_type
        data["effective_days"] = self.effective_days
        return data
