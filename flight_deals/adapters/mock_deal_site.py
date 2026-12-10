"""Mock curated deal site (Secret Flights-style posts).

Deal sites publish human-written posts, so the native record is mostly
free text: a title like "Tel Aviv to Athens from $89 return", a date range
string, a details line ("Direct flights · cabin bag included") and a link.

Round-trip enforcement: a post is accepted only if its title states that the
price is a return/round-trip fare. Posts marked one-way, and posts that do
not say, raise ``NotRoundTripError``. Posts rarely give flight times, so
these deals have no time-on-the-ground figure.
"""

from __future__ import annotations

import random
import re
from typing import Iterable

from flight_deals.adapters._mock_data import BASE_FARES_USD, generate_trips, scaled_count
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.config import DEFAULT_FX_PER_USD as FX_PER_USD
from flight_deals.models import Deal, NotRoundTripError, SearchQuery, SourceType
from flight_deals.normalize import airport_name, code_for_city, parse_baggage, parse_date, parse_price

_TITLE_RE = re.compile(
    r"^(?P<origin>.+?)\s+to\s+(?P<dest>.+?)\s+(?:from|for|only)\s+(?P<price>\S+)(?P<rest>.*)$",
    re.IGNORECASE,
)
_DATES_RE = re.compile(r"(\S+)\s*(?:-|–|to)\s*(\S+)")
_ONE_WAY_RE = re.compile(r"\bone[\s-]?way\b", re.IGNORECASE)
_ROUND_TRIP_RE = re.compile(r"\b(?:return|round[\s-]?trip|r/t)\b", re.IGNORECASE)
_DIRECT_RE = re.compile(r"\b(?:direct|non[\s-]?stop)\b", re.IGNORECASE)
_VIA_RE = re.compile(r"\bvia\s+([A-Z]{3}(?:\s*(?:,|and|/)\s*[A-Z]{3})*)")
_STOPS_RE = re.compile(r"\b(\d)\s*stops?\b", re.IGNORECASE)

_BAG_TEXT = ["personal item only", "cabin bag included", "checked bag included", ""]


def parse_stops(details: str) -> tuple[int | None, tuple[str, ...]]:
    """Return (stops, layover airports) from a details line; (None, ()) if not stated."""
    if _DIRECT_RE.search(details):
        return 0, ()
    via = _VIA_RE.search(details)
    airports = tuple(re.findall(r"[A-Z]{3}", via.group(1))) if via else ()
    count = _STOPS_RE.search(details)
    if count:
        return int(count.group(1)), airports
    if airports:
        return len(airports), airports
    return None, ()


class MockDealSiteAdapter(SourceAdapter):
    name = "mock_deal_site"
    source_type = SourceType.DEAL_SITE
    base_url = "https://deals.example/deal"
    ONE_WAY_EVERY = 6  # every Nth generated post advertises a one-way fare

    def __init__(
        self,
        seed: int = 7,
        count: int = 20,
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
        origin_city = airport_name(query.origin)
        # Deal sites only post destinations they can name, and their fares
        # skew cheap (that is the point of a deal site).
        named = [c for c in BASE_FARES_USD if airport_name(c) != c]
        posts: list[RawRecord] = []
        for i, trip in enumerate(generate_trips(query, rng, named, scaled_count(query, self.count), price_factor=0.7)):
            symbol, ccy = rng.choice([("$", "USD"), ("€", "EUR")])
            one_way = (i + 1) % self.ONE_WAY_EVERY == 0
            amount = round(trip.price_usd * FX_PER_USD[ccy] * (0.5 if one_way else 1))
            basis = "one way" if one_way else rng.choice(["return", "round trip"])
            if trip.stops == 0:
                stops_text = "Direct flights"
            elif rng.random() < 0.3:
                stops_text = ""  # post does not mention stops
            else:
                hubs = sorted({code for code, _ in trip.layovers})
                plural = "s" if trip.stops > 1 else ""
                stops_text = f"{trip.stops} stop{plural} via {', '.join(hubs)}"
            details = " · ".join(t for t in (stops_text, rng.choice(_BAG_TEXT)) if t)
            posts.append(
                {
                    "id": f"post-{i}",
                    "title": f"{origin_city} to {airport_name(trip.destination)} from {symbol}{amount} {basis}",
                    "dates": f"{trip.departure:%d/%m/%Y} - {trip.return_:%d/%m/%Y}",
                    "details": details,
                    "airline": rng.choice(["Wizz Air", "Ryanair", "Israir", "Arkia", "El Al", ""]),
                    "link": f"{self.base_url}/{i}",
                }
            )
        # Real feeds are messy: a post for another origin, and one broken post.
        posts.append(
            {
                "id": "post-other-origin",
                "title": "London to Rome from £25 return",
                "dates": posts[0]["dates"] if posts else "01/01/2030 - 05/01/2030",
                "airline": "Ryanair",
                "link": f"{self.base_url}/other",
            }
        )
        posts.append({"id": "post-broken", "title": "Mystery deal!!", "dates": "soon", "link": ""})
        return posts

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        title = _TITLE_RE.match(record["title"].strip())
        if not title:
            raise ValueError(f"unparseable title {record['title']!r}")
        origin = code_for_city(title["origin"])
        if origin != query.origin:
            return None  # deal for another departure city: not an error, just irrelevant
        if _ONE_WAY_RE.search(record["title"]):
            raise NotRoundTripError("post advertises a one-way fare")
        if not _ROUND_TRIP_RE.search(title["rest"]):
            raise NotRoundTripError("post does not say the price is a round-trip fare")
        dest = code_for_city(title["dest"])
        if dest is None:
            raise ValueError(f"unknown destination city {title['dest']!r}")
        dates = _DATES_RE.search(record["dates"])
        if not dates:
            raise ValueError(f"unparseable dates {record['dates']!r}")
        amount, ccy = parse_price(title["price"])
        details = record.get("details", "")
        stops, airports = parse_stops(details)
        return Deal(
            origin=origin,
            destination=dest,
            destination_name=airport_name(dest),
            departure_date=parse_date(dates.group(1)),
            return_date=parse_date(dates.group(2)),
            price=amount,
            currency=ccy,
            source=self.name,
            source_type=self.source_type,
            airline=record.get("airline", ""),
            url=record["link"],
            baggage_included=parse_baggage(details),
            stops=stops,
            layover_airports=airports,
        )
