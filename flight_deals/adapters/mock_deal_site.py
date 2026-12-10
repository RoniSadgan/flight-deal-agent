"""Mock curated deal site (Secret Flights-style posts).

Deal sites publish human-written posts, so the native record is mostly
free text: a title like "Tel Aviv to Athens from $89 return", a date range
string and a link. Posts can cover other origins or be malformed, so the
adapter has to parse and filter them.
"""

from __future__ import annotations

import random
import re
from typing import Iterable

from flight_deals.adapters._mock_data import BASE_FARES_USD, generate_trips
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.config import DEFAULT_FX_PER_USD as FX_PER_USD
from flight_deals.models import Deal, SearchQuery, SourceType
from flight_deals.normalize import airport_name, code_for_city, parse_date, parse_price

_TITLE_RE = re.compile(
    r"^(?P<origin>.+?)\s+to\s+(?P<dest>.+?)\s+(?:from|for|only)\s+(?P<price>\S+)",
    re.IGNORECASE,
)
_DATES_RE = re.compile(r"(\S+)\s*(?:-|–|to)\s*(\S+)")


class MockDealSiteAdapter(SourceAdapter):
    name = "mock_deal_site"
    source_type = SourceType.DEAL_SITE
    base_url = "https://deals.example/deal"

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
        for i, trip in enumerate(generate_trips(query, rng, named, self.count, price_factor=0.7)):
            symbol, ccy = rng.choice([("$", "USD"), ("€", "EUR")])
            amount = round(trip.price_usd * FX_PER_USD[ccy])
            posts.append(
                {
                    "id": f"post-{i}",
                    "title": f"{origin_city} to {airport_name(trip.destination)} from {symbol}{amount} return",
                    "dates": f"{trip.departure:%d/%m/%Y} - {trip.return_:%d/%m/%Y}",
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
        dest = code_for_city(title["dest"])
        if dest is None:
            raise ValueError(f"unknown destination city {title['dest']!r}")
        dates = _DATES_RE.search(record["dates"])
        if not dates:
            raise ValueError(f"unparseable dates {record['dates']!r}")
        amount, ccy = parse_price(title["price"])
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
        )
