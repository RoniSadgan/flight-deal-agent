"""Source adapter contract.

Every source, whether a meta-search aggregator, a deal site or an airline,
implements two steps:

1. ``fetch_raw(query)``: talk to the source and return its records in the
   source's *native* shape (JSON dicts, scraped post dicts, and so on).
2. ``normalize(record, query)``: map one native record to a ``Deal``.

``search()`` glues the two together and drops records that fail to normalize,
so one malformed record never sinks the whole source. Fares that are not a
verified round-trip total (one-way, single leg, ambiguous) must raise
``NotRoundTripError``; they are counted separately in ``skipped_not_round_trip``.

To add a real source, subclass ``SourceAdapter``, implement both methods and
register it.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Iterable

from flight_deals.models import Deal, NotRoundTripError, SearchQuery, SourceType

log = logging.getLogger(__name__)

RawRecord = dict[str, Any]


class SourceAdapter(ABC):
    #: Unique, stable identifier, used as ``Deal.source``.
    name: str = ""
    source_type: SourceType = SourceType.AGGREGATOR

    def __init__(self) -> None:
        if not self.name:
            raise TypeError(f"{type(self).__name__} must define a non-empty `name`")
        self.skipped: int = 0
        self.skipped_not_round_trip: int = 0

    @abstractmethod
    def fetch_raw(self, query: SearchQuery) -> Iterable[RawRecord]:
        """Return native records from the source."""

    @abstractmethod
    def normalize(self, record: RawRecord, query: SearchQuery) -> Deal | None:
        """Map one native record to a ``Deal``; return None to skip it on purpose."""

    def search(self, query: SearchQuery) -> list[Deal]:
        self.skipped = 0
        self.skipped_not_round_trip = 0
        deals: list[Deal] = []
        for record in self.fetch_raw(query):
            try:
                deal = self.normalize(record, query)
            except NotRoundTripError as exc:
                self.skipped_not_round_trip += 1
                log.debug("%s: skipping non-round-trip fare %r: %s", self.name, record, exc)
                continue
            except (KeyError, TypeError, ValueError) as exc:
                self.skipped += 1
                log.debug("%s: skipping malformed record %r: %s", self.name, record, exc)
                continue
            if deal is not None:
                deals.append(deal)
        return deals

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name!r} type={self.source_type.value}>"
