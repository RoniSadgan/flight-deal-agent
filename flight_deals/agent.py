"""The discovery agent: fan out to all sources, normalize, rank best first."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date

from flight_deals.adapters import SourceAdapter, registry
from flight_deals.config import Settings
from flight_deals.filters import DealFilter, cheapest_per_destination, dedupe, sort_deals
from flight_deals.formatting import stops_label
from flight_deals.models import Deal, SearchQuery
from flight_deals.normalize import convert
from flight_deals.quality import quality_notes

log = logging.getLogger(__name__)

SORT_MODES = ("smart", "price")


@dataclass
class SourceStats:
    name: str
    source_type: str
    returned: int = 0  # deals the adapter normalized successfully
    skipped: int = 0  # malformed records the adapter dropped
    skipped_not_round_trip: int = 0  # one-way / unverified fares the adapter dropped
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
    alerts: list[Deal] = field(default_factory=list)  # deals under alert_under_usd, cheapest first
    alert_under_usd: float | None = None
    total_matches: int = 0  # deals that matched before `limit` was applied
    sort: str = "smart"
    stop_penalty_pct: float = 0.0

    @property
    def errors(self) -> dict[str, str]:
        return {s.name: s.error for s in self.stats if s.error}

    @property
    def skipped_not_round_trip(self) -> int:
        return sum(s.skipped_not_round_trip for s in self.stats)

    def is_alert(self, deal: Deal) -> bool:
        return any(deal is a for a in self.alerts)

    def _deal_dict(self, deal: Deal) -> dict:
        data = deal.to_dict()
        data["stops_label"] = stops_label(deal)
        data["quality_notes"] = quality_notes(deal)
        data["price_alert"] = self.is_alert(deal)
        return data

    def to_dict(self) -> dict:
        return {
            "query": {
                "origin": self.query.origin,
                "earliest_departure": self.query.earliest_departure.isoformat(),
                "latest_departure": self.query.latest_departure.isoformat(),
                "min_trip_days": self.query.min_trip_days,
                "max_trip_days": self.query.max_trip_days,
                "currency": self.query.currency,
                "trip_type": "round_trip",
                "price_basis": "total round-trip fare per adult",
            },
            "ranking": {"sort": self.sort, "stop_penalty_pct": self.stop_penalty_pct},
            "total_matches": self.total_matches,
            "deals": [self._deal_dict(d) for d in self.deals],
            "alerts": {
                "under_usd": self.alert_under_usd,
                "count": len(self.alerts),
                "deals": [self._deal_dict(d) for d in self.alerts],
            },
            "sources": [
                {
                    "name": s.name,
                    "type": s.source_type,
                    "returned": s.returned,
                    "skipped": s.skipped,
                    "skipped_not_round_trip": s.skipped_not_round_trip,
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
        sort: str = "smart",
        alert_under_usd: float | None = None,
        alerts_only: bool = False,
    ) -> DiscoveryResult:
        """Search every source and return round-trip deals, best first.

        ``sort="smart"`` ranks by price while preferring direct flights when
        prices are close (``Settings.stop_penalty_pct``). ``sort="price"`` is
        strict cheapest to most expensive. ``alert_under_usd`` (default:
        ``Settings.alert_under_usd``) flags deals strictly under that USD price.
        """
        if sort not in SORT_MODES:
            raise ValueError(f"sort must be one of {SORT_MODES}, got {sort!r}")
        penalty = self.settings.stop_penalty_pct if sort == "smart" else 0.0
        threshold = alert_under_usd if alert_under_usd is not None else self.settings.alert_under_usd
        if threshold is not None and threshold <= 0:
            raise ValueError("alert threshold must be positive")

        query = self.settings.build_query(today)
        raw, stats = self._gather(query)

        deals: list[Deal] = []
        by_name = {s.name: s for s in stats}
        for deal in raw:
            if self._in_scope(deal, query):
                deals.append(self._to_currency(deal, query.currency))
            else:
                by_name[deal.source].rejected += 1

        deals = dedupe(deals, penalty)
        if deal_filter is not None:
            deals = deal_filter.apply(deals)
        if one_per_destination:
            deals = cheapest_per_destination(deals, penalty)
        else:
            deals = sort_deals(deals, stop_penalty_pct=penalty)

        alerts: list[Deal] = []
        if threshold is not None:
            alerts = sort_deals([d for d in deals if self.price_usd(d) < threshold])
        if alerts_only:
            if threshold is None:
                raise ValueError("alerts_only needs an alert threshold")
            deals = [d for d in deals if any(d is a for a in alerts)]

        limit = self.settings.max_results if limit is None else limit
        return DiscoveryResult(
            query=query,
            deals=deals[:limit],
            stats=stats,
            alerts=alerts,
            alert_under_usd=threshold,
            total_matches=len(deals),
            sort=sort,
            stop_penalty_pct=penalty,
        )

    def price_usd(self, deal: Deal) -> float:
        return convert(deal.price, deal.currency, "USD", self.settings.fx_per_usd)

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
                s.skipped_not_round_trip = adapter.skipped_not_round_trip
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
