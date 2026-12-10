"""Core data models shared by every adapter and by the agent."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from enum import Enum


class SourceType(str, Enum):
    """The kind of source a deal came from."""

    AGGREGATOR = "aggregator"  # meta-search, e.g. a Skyscanner-style "explore everywhere"
    DEAL_SITE = "deal_site"  # curated deal feeds, e.g. Secret Flights-style posts
    AIRLINE = "airline"  # direct airline fare/low-fare-calendar APIs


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


@dataclass(frozen=True)
class Deal:
    """One round-trip fare, normalized to the common schema.

    The required schema fields are: destination, departure_date, return_date,
    trip_days, price, source, airline, url. ``origin``, ``currency``,
    ``source_type`` and ``destination_name`` add context for filtering/display.
    """

    destination: str  # IATA airport/city code, upper-case
    departure_date: date
    return_date: date
    price: float  # total round-trip price per adult, in ``currency``
    source: str  # adapter name
    airline: str  # carrier name or IATA code; "" when the source does not say
    url: str
    origin: str = "TLV"
    currency: str = "USD"
    source_type: SourceType = SourceType.AGGREGATOR
    destination_name: str = ""
    trip_days: int = field(init=False)

    def __post_init__(self) -> None:
        dest = self.destination.strip().upper()
        if not dest:
            raise ValueError("destination is required")
        object.__setattr__(self, "destination", dest)
        object.__setattr__(self, "origin", self.origin.strip().upper())
        object.__setattr__(self, "currency", self.currency.strip().upper())
        if self.return_date < self.departure_date:
            raise ValueError(
                f"return_date {self.return_date} is before departure_date {self.departure_date}"
            )
        if self.price <= 0:
            raise ValueError(f"price must be positive, got {self.price}")
        object.__setattr__(self, "price", round(float(self.price), 2))
        object.__setattr__(self, "trip_days", (self.return_date - self.departure_date).days)

    @property
    def dedupe_key(self) -> tuple:
        """Same trip offered by several sources collapses onto one key."""
        return (self.origin, self.destination, self.departure_date, self.return_date)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["departure_date"] = self.departure_date.isoformat()
        data["return_date"] = self.return_date.isoformat()
        data["source_type"] = self.source_type.value
        return data
