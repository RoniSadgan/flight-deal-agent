"""The discovery agent: fan out to all sources, normalize, rank cheapest first."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date

from flight_deals.adapters import SourceAdapter, registry
from flight_deals.config import Settings
from flight_deals.filters import DealFilter, cheapest_per_destination, dedupe, sort_deals
from flight_deals.models import Deal, SearchQuery
from flight_deals.normalize import convert

log = logging.getLogger(__name__)


@dataclass
class SourceStats:
    name: str
    source_type: str
    returned: int = 0  # deals the adapter normalized successfully
    skipped: int = 0  # malformed records the adapter dropped
    rejected: int = 0  # deals the agent dropped (wrong origin, outside date/trip window)
    elapsed_seconds: float = 0.0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class DiscoveryResult:
    query: SearchQuery
    deals: list[Deal]
    stats: list[SourceStats] = field(default_factory=list)

    @property
    def errors(self) -> dict[str, str]:
        return {s.name: s.error for s in self.stats if s.error}

    def to_dict(self) -> dict:
        return {
            "query": {
                "origin": self.query.origin,
                "earliest_departure": self.query.earliest_departure.isoformat(),
                "latest_departure": self.query.latest_departure.isoformat(),
                "min_trip_days": self.query.min_trip_days,
                "max_trip_days": self.query.max_trip_days,
                "currency": self.query.currency,
            },
            "deals": [d.to_dict() for d in self.deals],
            "sources": [
                {
                    "name": s.name,
                    "type": s.source_type,
                    "returned": s.returned,
                    "skipped": s.skipped,
                    "rejected": s.rejected,
                    "error": s.error,
                }
                for s in self.stats
            ],
        }


class DealDiscoveryAgent:
    def __init__(self, settings: Settings | None = None, adapters: list[SourceAdapter] | None = None):
        self.settings = settings or Settings()
        self.adapters = adapters if adapters is not None else registry.build(self.settings.enabled_sources)
        names = [a.name for a in self.adapters]
        if len(names) != len(set(names)):
            raise ValueError(f"adapter names must be unique, got {names}")

    def discover(
        self,
        today: date | None = None,
        deal_filter: DealFilter | None = None,
        one_per_destination: bool = False,
        limit: int | None = None,
    ) -> DiscoveryResult:
        """Search every source and return deals sorted cheapest to most expensive."""
        query = self.settings.build_query(today)
        raw, stats = self._gather(query)

        deals: list[Deal] = []
        by_name = {s.name: s for s in stats}
        for deal in raw:
            if self._in_scope(deal, query):
                deals.append(self._to_currency(deal, query.currency))
            else:
                by_name[deal.source].rejected += 1

        deals = dedupe(deals)
        if deal_filter is not None:
            deals = deal_filter.apply(deals)
        deals = cheapest_per_destination(deals) if one_per_destination else sort_deals(deals)
        limit = self.settings.max_results if limit is None else limit
        return DiscoveryResult(query=query, deals=deals[:limit], stats=stats)

    # -- internals ---------------------------------------------------------

    def _gather(self, query: SearchQuery) -> tuple[list[Deal], list[SourceStats]]:
        stats = {a.name: SourceStats(a.name, a.source_type.value) for a in self.adapters}
        results: list[Deal] = []
        if not self.adapters:
            return results, list(stats.values())

        def run(adapter: SourceAdapter) -> tuple[list[Deal], float]:
            start = time.perf_counter()
            found = adapter.search(query)
            return found, time.perf_counter() - start

        pool = ThreadPoolExecutor(max_workers=len(self.adapters), thread_name_prefix="source")
        try:
            futures = {pool.submit(run, a): a for a in self.adapters}
            done, pending = wait(futures, timeout=self.settings.adapter_timeout_seconds)
            for fut in pending:
                adapter = futures[fut]
                fut.cancel()
                stats[adapter.name].error = (
                    f"timed out after {self.settings.adapter_timeout_seconds:g}s"
                )
                log.warning("source %s timed out", adapter.name)
            for fut in done:
                adapter = futures[fut]
                s = stats[adapter.name]
                try:
                    found, s.elapsed_seconds = fut.result()
                except Exception as exc:  # one broken source must not kill discovery
                    s.error = f"{type(exc).__name__}: {exc}"
                    log.warning("source %s failed: %s", adapter.name, s.error)
                    continue
                s.returned = len(found)
                s.skipped = adapter.skipped
                results.extend(found)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        # Keep stats in adapter order for stable output.
        return results, [stats[a.name] for a in self.adapters]

    @staticmethod
    def _in_scope(deal: Deal, query: SearchQuery) -> bool:
        return (
            deal.origin == query.origin
            and query.earliest_departure <= deal.departure_date <= query.latest_departure
            and query.min_trip_days <= deal.trip_days <= query.max_trip_days
        )

    def _to_currency(self, deal: Deal, currency: str) -> Deal:
        if deal.currency == currency:
            return deal
        price = convert(deal.price, deal.currency, currency, self.settings.fx_per_usd)
        return replace(deal, price=price, currency=currency)
