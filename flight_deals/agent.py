"""The discovery agent: fan out to all sources, normalize, rank best first."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date

from flight_deals.adapters import SourceAdapter, registry
from flight_deals.alerts import AlertMatch, AlertReport, AlertRule, evaluate_alerts, global_rule
from flight_deals.config import Settings
from flight_deals.context import DealContext, build_context
from flight_deals.filters import DealFilter, cheapest_per_destination, dedupe, sort_deals
from flight_deals.formatting import stops_label
from flight_deals.history import StateStore
from flight_deals.models import Deal, SearchQuery
from flight_deals.normalize import convert
from flight_deals.periods import PeriodSummary, summarize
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
    alerts: list[Deal] = field(default_factory=list)  # deals matching any alert rule, cheapest first
    alert_under_usd: float | None = None  # global threshold, if any
    total_matches: int = 0  # deals that matched before `limit` was applied
    sort: str = "smart"
    stop_penalty_pct: float = 0.0
    contexts: dict[tuple, DealContext] = field(default_factory=dict)
    alert_report: AlertReport = field(default_factory=AlertReport)
    alert_rules: list[AlertRule] = field(default_factory=list)
    group_by: str | None = None
    periods: list[PeriodSummary] = field(default_factory=list)
    history_size: int | None = None  # trips remembered in local state (None = no state)

    def context_for(self, deal: Deal) -> DealContext:
        return self.contexts.get(deal.dedupe_key, DealContext())

    @property
    def alert_matches(self) -> list[AlertMatch]:
        return self.alert_report.matches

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
        ctx = self.context_for(deal)
        data["tags"] = list(ctx.tags)
        data["value_notes"] = list(ctx.notes)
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
                "destinations": sorted(self.query.destinations) or "everywhere",
                "earliest_return": self.query.earliest_return.isoformat() if self.query.earliest_return else None,
                "latest_return": self.query.latest_return.isoformat() if self.query.latest_return else None,
            },
            "ranking": {"sort": self.sort, "stop_penalty_pct": self.stop_penalty_pct},
            "total_matches": self.total_matches,
            "deals": [self._deal_dict(d) for d in self.deals],
            "alerts": {
                "under_usd": self.alert_under_usd,
                "rules": [{"spec": r.spec, "label": r.label, "trigger": r.trigger} for r in self.alert_rules],
                "count": len(self.alerts),
                "new_count": sum(1 for e in self.alert_report.by_deal() if e.is_fresh),
                "repeat_count": sum(1 for e in self.alert_report.by_deal() if not e.is_fresh),
                "matches": [
                    {"rule": m.rule.label, "status": m.status, "price_usd": round(m.price_usd, 2),
                     "destination": m.deal.destination, "departure_date": m.deal.departure_date.isoformat(),
                     "return_date": m.deal.return_date.isoformat(), "stops": m.deal.stops, "url": m.deal.url}
                    for m in self.alert_report.matches
                ],
                "deals": [self._deal_dict(d) for d in self.alerts],
            },
            "periods": {
                "group_by": self.group_by,
                "summaries": [
                    {"key": p.key, "label": p.label, "count": p.count, "median_price": p.median_price,
                     "destinations": p.destinations, "best_month": p.best_month or None,
                     "cheapest": self._deal_dict(p.cheapest),
                     "cheapest_direct": self._deal_dict(p.cheapest_direct) if p.cheapest_direct else None}
                    for p in self.periods
                ],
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
    def __init__(
        self,
        settings: Settings | None = None,
        adapters: list[SourceAdapter] | None = None,
        state: StateStore | None = None,
    ):
        """``state`` enables price history (price-drop/new-low tags) and alert de-duplication."""
        self.settings = settings or Settings()
        self.state = state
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
        query: SearchQuery | None = None,
        alert_rules: list[AlertRule] | tuple[AlertRule, ...] | None = None,
        require_tags: frozenset[str] | set[str] | None = None,
        group_by: str | None = None,
        record_state: bool = True,
    ) -> DiscoveryResult:
        """Search every source and return round-trip deals, best first.

        ``query`` (e.g. from ``query.plan``) overrides the default window built
        from Settings. It can scope destinations ("everywhere" when empty),
        departure/return windows and nights.

        ``sort="smart"`` ranks by price while preferring direct flights when
        prices are close (``Settings.stop_penalty_pct``). ``sort="price"`` is
        strict cheapest to most expensive.

        Alerts: ``alert_under_usd`` (default ``Settings.alert_under_usd``) is a
        global rule; ``alert_rules`` add scoped/change-aware ones. With a
        state store, repeats of already-reported alerts are marked ``repeat``.

        ``require_tags`` keeps only deals carrying every given tag (opt-in).
        ``group_by`` ("month", "week", "destination") adds period summaries.
        ``record_state=False`` reads history but doesn't update it.
        """
        if sort not in SORT_MODES:
            raise ValueError(f"sort must be one of {SORT_MODES}, got {sort!r}")
        penalty = self.settings.stop_penalty_pct if sort == "smart" else 0.0
        threshold = alert_under_usd if alert_under_usd is not None else self.settings.alert_under_usd
        if threshold is not None and threshold <= 0:
            raise ValueError("alert threshold must be positive")
        rules: list[AlertRule] = [global_rule(threshold)] if threshold is not None else []
        for rule in alert_rules or ():
            if all(rule.id != r.id for r in rules):
                rules.append(rule)
        if alerts_only and not rules:
            raise ValueError("alerts_only needs an alert threshold or rule")

        query = query or self.settings.build_query(today)
        as_of = query.as_of or today or date.today()
        raw, stats = self._gather(query)

        deals: list[Deal] = []
        by_name = {s.name: s for s in stats}
        for deal in raw:
            if query.covers(deal.origin, deal.destination, deal.departure_date, deal.return_date):
                deals.append(self._to_currency(deal, query.currency))
            else:
                by_name[deal.source].rejected += 1
        deals = dedupe(deals, penalty)

        history = self.state.history if self.state is not None else None
        contexts = build_context(deals, self.price_usd, history, as_of)

        ranked = deal_filter.apply(deals) if deal_filter is not None else list(deals)
        if require_tags:
            wanted = set(require_tags)
            ranked = [d for d in ranked if wanted <= set(contexts[d.dedupe_key].tags)]
        if one_per_destination:
            ranked = cheapest_per_destination(ranked, penalty)
        else:
            ranked = sort_deals(ranked, stop_penalty_pct=penalty)

        alert_log = self.state.alert_log if self.state is not None else None
        report = evaluate_alerts(rules, ranked, self.price_usd, contexts, alert_log, as_of, record=record_state)
        alerted = {id(m.deal) for m in report.matches}
        alerts = sort_deals(d for d in ranked if id(d) in alerted)
        if alerts_only:
            ranked = [d for d in ranked if id(d) in alerted]

        periods = summarize(ranked, group_by) if group_by else []

        history_size = None
        if self.state is not None:
            if record_state:
                self.state.history.record(deals, self.price_usd, as_of)
                self.state.history.prune(as_of)
                self.state.alert_log.prune(as_of)
                self.state.save()
            history_size = len(self.state.history)

        limit = self.settings.max_results if limit is None else limit
        return DiscoveryResult(
            query=query,
            deals=ranked[:limit],
            stats=stats,
            alerts=alerts,
            alert_under_usd=threshold,
            total_matches=len(ranked),
            sort=sort,
            stop_penalty_pct=penalty,
            contexts=contexts,
            alert_report=report,
            alert_rules=rules,
            group_by=group_by,
            periods=periods,
            history_size=history_size,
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

    def _to_currency(self, deal: Deal, currency: str) -> Deal:
        if deal.currency == currency:
            return deal
        price = convert(deal.price, deal.currency, currency, self.settings.fx_per_usd)
        return replace(deal, price=price, currency=currency)
