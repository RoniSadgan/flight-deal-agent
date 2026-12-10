from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

import pytest

from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.models import Deal, SearchQuery, SourceType

TODAY = date(2026, 12, 10)


@pytest.fixture
def today() -> date:
    return TODAY


@pytest.fixture
def query() -> SearchQuery:
    return SearchQuery(
        origin="TLV",
        earliest_departure=TODAY + timedelta(days=3),
        latest_departure=TODAY + timedelta(days=93),
        min_trip_days=2,
        max_trip_days=14,
        currency="USD",
    )


def make_deal(
    destination: str = "ATH",
    price: float = 100.0,
    depart_in: int = 10,
    days: int = 5,
    source: str = "test",
    **kw,
) -> Deal:
    dep = TODAY + timedelta(days=depart_in)
    return Deal(
        destination=destination,
        departure_date=dep,
        return_date=dep + timedelta(days=days),
        price=price,
        source=source,
        airline=kw.pop("airline", "XX"),
        url=kw.pop("url", f"https://example.test/{destination}"),
        **kw,
    )


@pytest.fixture
def deal_factory():
    return make_deal


class StaticAdapter(SourceAdapter):
    """Adapter that returns pre-built deals; handy for agent tests."""

    def __init__(self, name: str, deals: Iterable[Deal] = (), source_type=SourceType.AGGREGATOR,
                 error: Exception | None = None, delay: float = 0.0):
        self.name = name
        self.source_type = source_type
        super().__init__()
        self._deals = list(deals)
        self._error = error
        self._delay = delay

    def fetch_raw(self, query: SearchQuery) -> Iterable[RawRecord]:
        if self._delay:
            import time

            time.sleep(self._delay)
        if self._error:
            raise self._error
        return [{"deal": d} for d in self._deals]

    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        return record["deal"]
