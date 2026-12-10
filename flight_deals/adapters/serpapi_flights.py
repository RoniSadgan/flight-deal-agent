"""Google Flights adapter backed by SerpApi (https://serpapi.com/search)."""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import date
from typing import Iterable

from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.models import Deal, SearchQuery, SourceType

SERPAPI_ENDPOINT = "https://serpapi.com/search"
DEFAULT_API_KEY_ENV = "SERPAPI_API_KEY"


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    day_part = value.strip().split(" ")[0]
    return date.fromisoformat(day_part)


class SerpApiFlightsAdapter(SourceAdapter):
    name = "serpapi_google_flights"
    source_type = SourceType.AGGREGATOR

    def __init__(
        self,
        api_key: str | None = None,
        api_key_env: str = DEFAULT_API_KEY_ENV,
        timeout_seconds: float = 15.0,
        max_queries_per_run: int = 3,
    ) -> None:
        super().__init__()
        self.api_key = api_key if api_key is not None else os.environ.get(api_key_env, "").strip()
        self.timeout_seconds = timeout_seconds
        self.max_queries_per_run = max_queries_per_run

    def _build_requests(self, query: SearchQuery) -> list[dict[str, str]]:
        """Build a small, bounded list of round-trip queries to protect free quota."""
        if not self.api_key:
            return []
        destinations = sorted(query.destinations) if query.destinations else ["ATH"]
        ret_lo, ret_hi = query.return_bounds
        outbound = query.earliest_departure
        nights = max(query.min_trip_days, min(query.max_trip_days, (ret_lo - outbound).days))
        ret_date = outbound.fromordinal(outbound.toordinal() + nights)
        if ret_date > ret_hi:
            ret_date = ret_hi
        if ret_date <= outbound:
            return []

        params_list: list[dict[str, str]] = []
        for dest in destinations[: self.max_queries_per_run]:
            if dest == query.origin:
                continue
            params_list.append(
                {
                    "engine": "google_flights",
                    "type": "1",
                    "departure_id": query.origin,
                    "arrival_id": dest,
                    "outbound_date": outbound.isoformat(),
                    "return_date": ret_date.isoformat(),
                    "currency": query.currency,
                    "api_key": self.api_key,
                }
            )
        return params_list

    def fetch_raw(self, query: SearchQuery) -> Iterable[RawRecord]:
        records: list[RawRecord] = []
        for params in self._build_requests(query):
            url = f"{SERPAPI_ENDPOINT}?{urllib.parse.urlencode(params)}"
            req = urllib.request.Request(url, headers={"User-Agent": "flight-deal-agent/1.0"})
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("error"):
                continue
            dest = params["arrival_id"]
            out_dt = date.fromisoformat(params["outbound_date"])
            ret_dt = date.fromisoformat(params["return_date"])
            booking_url = (
                payload.get("search_metadata", {}).get("google_flights_url")
                or f"https://www.google.com/travel/flights?q=Flights+to+{dest}"
            )
            for bucket in ("best_flights", "other_flights"):
                for item in payload.get(bucket) or []:
                    if isinstance(item, dict):
                        enriched = dict(item)
                        enriched.setdefault("_destination", dest)
                        enriched.setdefault("_departure_date", out_dt.isoformat())
                        enriched.setdefault("_return_date", ret_dt.isoformat())
                        enriched.setdefault("_url", booking_url)
                        enriched.setdefault("_currency", params["currency"])
                        records.append(enriched)
        return records

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        raw_price = record.get("price")
        if raw_price is None:
            return None
        price = float(raw_price)
        if price <= 0:
            return None

        dest = str(record.get("_destination") or "").strip().upper()
        if not dest:
            return None

        dep_date = _parse_date(record.get("_departure_date"))
        ret_date = _parse_date(record.get("_return_date"))
        if dep_date is None or ret_date is None or ret_date < dep_date:
            return None

        flights = record.get("flights") or []
        airline = ""
        if flights and isinstance(flights, list) and isinstance(flights[0], dict):
            airline = str(flights[0].get("airline") or "").strip()

        stops: int | None = None
        if isinstance(flights, list) and len(flights) >= 1:
            stops = max(0, len(flights) - 1)

        url = str(record.get("_url") or f"https://www.google.com/travel/flights?q=Flights+to+{dest}")
        currency = str(record.get("_currency") or query.currency or "USD").upper()

        return Deal(
            origin=query.origin,
            destination=dest,
            departure_date=dep_date,
            return_date=ret_date,
            price=price,
            currency=currency,
            source=self.name,
            source_type=self.source_type,
            airline=airline,
            url=url,
            stops=stops,
        )
