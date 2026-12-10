"""Command-line entry point: ``python -m flight_deals`` or ``flight-deals``.

Free text and flags fill the same query and run the same pipeline:

  flight-deals                                   # everywhere, next ~90 days
  flight-deals "Thailand 2027"                   # + month-by-month summary
  flight-deals Brazil --when "may 2027" --nights 10-14
  flight-deals "Europe mar-may 2027 weekend direct" --alert "ATH<80"
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

from flight_deals.adapters import registry
from flight_deals.agent import SORT_MODES, DealDiscoveryAgent, DiscoveryResult
from flight_deals.config import Settings
from flight_deals.context import ALL_TAGS
from flight_deals.formatting import baggage_label, ground_label, stops_label, stops_short, times_label
from flight_deals.history import StateStore
from flight_deals.models import Deal
from flight_deals.periods import cheapest_period
from flight_deals.quality import quality_notes
from flight_deals.query import SearchPlan, TripQuery, parse_query, plan
from flight_deals.timeframes import parse_nights

ALERT_MARK = "*"
DETAIL_TAGS_HIDDEN = {"direct", "quality-warning", "bag-included"}  # already shown elsewhere in the row


def _split(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        out.extend(x.strip() for x in v.split(",") if x.strip())
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="flight-deals",
        description=(
            "Discover cheap round-trip flights from your home airport (default TLV): everywhere "
            "or anywhere you name, over flexible dates. Prices are always the total round-trip "
            "fare per adult."
        ),
        epilog=(
            'Examples: flight-deals "Thailand 2027" | flight-deals "Brazil in May 2027 10-14 nights" | '
            'flight-deals --to Europe --when "mar-may 2027" --direct-only --alert "ATH<80"'
        ),
    )
    p.add_argument("query", nargs="*", help='free-text query, e.g. "Thailand summer 2027 7-14 nights direct"')

    where = p.add_argument_group("where and when")
    where.add_argument("--origin", help="departure IATA code (default: TLV)")
    where.add_argument("--to", action="append", metavar="PLACE",
                       help="destination: IATA code, city, country, region or 'everywhere' (repeatable, comma-separated)")
    where.add_argument("--exclude", action="append", metavar="PLACE", help="places to hide (repeatable, comma-separated)")
    where.add_argument("--when", help='departure timeframe: 2027, 2027-03, "mar-may 2027", "summer 2027", "next 3 months"')
    where.add_argument("--depart-from", type=date.fromisoformat, metavar="DATE")
    where.add_argument("--depart-to", type=date.fromisoformat, metavar="DATE")
    where.add_argument("--return-from", type=date.fromisoformat, metavar="DATE")
    where.add_argument("--return-to", type=date.fromisoformat, metavar="DATE")
    where.add_argument("--nights", help="trip length range, e.g. 7-14 or 5")
    where.add_argument("--min-nights", "--min-days", type=int, dest="min_nights", help="shortest trip (nights)")
    where.add_argument("--max-nights", "--max-days", type=int, dest="max_nights", help="longest trip (nights)")
    where.add_argument("--horizon", type=int, dest="horizon_days", help="default window length in days (no --when)")

    shaping = p.add_argument_group("filters (off by default: nothing is hidden unless you ask)")
    shaping.add_argument("--max-price", type=float, help="price cap in the display currency")
    shaping.add_argument("--direct-only", action="store_true", help="only direct flights both ways")
    shaping.add_argument("--max-stops", type=int, help="max stops in either direction")
    shaping.add_argument("--max-layover-minutes", type=int, help="hide connections with a longer (or unknown) layover")
    shaping.add_argument("--tag", action="append", metavar="TAG", help=f"require tag(s): {', '.join(ALL_TAGS)}")

    view = p.add_argument_group("view")
    view.add_argument("--currency", help="display currency (USD, EUR, GBP, ILS)")
    view.add_argument("--limit", type=int, help="max rows to show")
    view.add_argument("--per-destination", action="store_true", help="only the best trip per destination")
    view.add_argument("--group-by", choices=("auto", "none", "month", "week", "destination"),
                      help="period summary (auto: by month for windows of 2+ months)")
    view.add_argument("--sort", choices=SORT_MODES, default="smart",
                      help="smart: cheapest, preferring direct flights when prices are close (default); "
                           "price: strict cheapest first")
    view.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    view.add_argument("--explain", action="store_true", help="show how the query was understood, without searching")

    alerts = p.add_argument_group("alerts")
    alerts.add_argument("--alert-under", type=float, metavar="USD", help="global alert: round trips under this USD price")
    alerts.add_argument("--alert", action="append", metavar="SPEC",
                        help='scoped/change-aware alert, e.g. "ATH<80", "Thailand<700 direct", "price-drop Brazil"')
    alerts.add_argument("--alerts-file", type=Path, help="file with one alert spec per line (# comments)")
    alerts.add_argument("--alerts-only", action="store_true", help="list only deals matching an alert")
    alerts.add_argument("--show-repeat-alerts", action="store_true", help="also list alerts already reported")

    state = p.add_argument_group("local state (price history and alert de-duplication)")
    state.add_argument("--state-dir", help="where to keep state.json (default ~/.flight-deals)")
    state.add_argument("--no-history", action="store_true", help="don't read or write local state")

    p.add_argument("--sources", help="comma-separated adapter names (default: all)")
    p.add_argument("--list-sources", action="store_true", help="list available adapters and exit")
    p.add_argument("--today", type=date.fromisoformat, help=argparse.SUPPRESS)
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def trip_query_from_args(args: argparse.Namespace) -> TripQuery:
    """Free text first, then explicit flags on top (flags win)."""
    base = parse_query(" ".join(args.query)) if args.query else TripQuery()
    flags = TripQuery(
        origin=args.origin.upper() if args.origin else None,
        destinations=_split(args.to),
        exclude=_split(args.exclude),
        when=args.when,
        depart_from=args.depart_from,
        depart_to=args.depart_to,
        return_from=args.return_from,
        return_to=args.return_to,
        min_nights=args.min_nights,
        max_nights=args.max_nights,
        max_price=args.max_price,
        direct_only=args.direct_only,
        max_stops=args.max_stops,
        max_layover_minutes=args.max_layover_minutes,
        group_by=args.group_by,
        alert_specs=list(args.alert or []) + _read_alerts_file(args.alerts_file),
        tags=_split(args.tag),
    )
    if args.nights:
        flags.min_nights, flags.max_nights = parse_nights(args.nights)
    if flags.destinations:
        base.destinations = []  # explicit --to replaces places found in free text
    if args.max_price is not None:
        base.price_currency = None  # flag price is in the display currency
    return base.merged(flags)


def _read_alerts_file(path: Path | None) -> list[str]:
    if path is None:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


def _details_line(deal: Deal) -> str:
    parts = [stops_label(deal), baggage_label(deal)]
    if times := times_label(deal):
        parts.append(times)
    notes = quality_notes(deal)
    line = " · ".join(parts)
    if notes:
        line += "  ⚠ " + "; ".join(notes)
    return line


def _context_line(result: DiscoveryResult, deal: Deal) -> str:
    ctx = result.context_for(deal)
    tags = [t for t in ctx.tags if t not in DETAIL_TAGS_HIDDEN]
    if not tags and not ctx.notes:
        return ""
    text = "[" + ", ".join(tags) + "]" if tags else ""
    if ctx.notes:
        text += ("  " if text else "") + "; ".join(ctx.notes)
    return text


def format_table(result: DiscoveryResult, search: SearchPlan | None = None, show_repeats: bool = False) -> str:
    q = result.query
    lines = [
        f"Cheapest ROUND-TRIP deals from {q.origin}  |  departures {q.earliest_departure} → "
        f"{q.latest_departure}  |  {q.min_trip_days}-{q.max_trip_days} day trips",
    ]
    if search is not None:
        lines.append(f"Search: {search.description}")
        for w in search.warnings:
            lines.append(f"Note: {w}")
    lines.append(f"Prices: total round-trip fare per adult, in {q.currency}")
    if result.sort == "smart" and result.stop_penalty_pct > 0:
        lines.append(
            f"Ranking: cheapest first, direct flights preferred when within "
            f"~{result.stop_penalty_pct:.0%} per stop (--sort price for strict price order)"
        )
    else:
        lines.append("Ranking: strict price, cheapest first")
    if result.alert_rules:
        lines.append(f"{ALERT_MARK} = matches an alert: " + " | ".join(r.label for r in result.alert_rules))
    lines.append("")

    price_hdr = f"Round-trip {q.currency}"
    header = (
        f"{'#':>3} {'':1} {'Destination':<20} {'Depart':<10}  {'Return':<10}  {'Days':>4}  "
        f"{'Ground':>6}  {price_hdr:>14}  {'Stops':<7}  {'Airline':<14} {'Source':<20}"
    )
    lines += [header, "-" * len(header)]
    for i, d in enumerate(result.deals, 1):
        dest = f"{d.destination_name} ({d.destination})" if d.destination_name else d.destination
        mark = ALERT_MARK if result.is_alert(d) else ""
        lines.append(
            f"{i:>3} {mark:1} {dest[:20]:<20} {d.departure_date}  {d.return_date}  {d.trip_days:>4}  "
            f"{ground_label(d):>6}  {d.price:>14.2f}  {stops_short(d):<7}  "
            f"{(d.airline or '-')[:14]:<14} {d.source[:20]:<20}"
        )
        lines.append(f"{'':6}↳ {_details_line(d)}")
        if ctx := _context_line(result, d):
            lines.append(f"{'':8}{ctx}")
    if not result.deals:
        lines.append("  (no deals found)")

    lines.append("")
    lines.append(_summary(result))
    if result.periods:
        lines.append("")
        lines.extend(_periods_section(result))
    if result.alert_rules:
        lines.append("")
        lines.extend(_alerts_section(result, show_repeats))
    for name, err in result.errors.items():
        lines.append(f"! source {name} failed: {err}")
    return "\n".join(lines)


def _summary(result: DiscoveryResult) -> str:
    shown = result.deals
    direct = sum(1 for d in shown if d.stops == 0)
    connecting = sum(1 for d in shown if d.stops)
    unknown = sum(1 for d in shown if d.stops is None)
    text = (
        f"Showing {len(shown)} of {result.total_matches} round-trip deals · "
        f"{direct} direct · {connecting} connecting · {unknown} stops unknown"
    )
    if result.skipped_not_round_trip:
        text += f" · skipped {result.skipped_not_round_trip} one-way/unverified fares"
    if result.history_size is not None:
        text += f" · history: {result.history_size} trips remembered"
    return text


def _periods_section(result: DiscoveryResult) -> list[str]:
    ccy = result.query.currency
    by = result.group_by
    title = {"month": "Cheapest by departure month", "week": "Cheapest by departure week",
             "destination": "Best per destination"}[by]
    out = [f"{title} (round-trip {ccy}; covers all {result.total_matches} matching deals):"]
    first = "Destination" if by == "destination" else "Period"
    out.append(f"  {first:<22} {'Cheapest':>9}  {'Where / when':<34} {'Stops':<7} {'Direct from':>11}  "
               f"{'Median':>8}  {'Fares':>5}" + ("  Best month" if by == "destination" else ""))
    best = cheapest_period(result.periods)
    for s in result.periods:
        c = s.cheapest
        where = (f"{c.departure_date} → {c.return_date}" if by == "destination"
                 else f"{(c.destination_name or c.destination)[:14]} {c.departure_date:%d %b}–{c.return_date:%d %b}")
        direct = f"{s.cheapest_direct.price:.2f}" if s.cheapest_direct else "-"
        star = " ◀ cheapest" if s is best and by != "destination" else ""
        out.append(f"  {s.label[:22]:<22} {c.price:>9.2f}  {where[:34]:<34} {stops_short(c):<7} {direct:>11}  "
                   f"{s.median_price:>8.2f}  {s.count:>5}" + (f"  {s.best_month}" if by == "destination" else "") + star)
    return out


def _alerts_section(result: DiscoveryResult, show_repeats: bool) -> list[str]:
    ccy = result.query.currency
    entries = result.alert_report.by_deal()
    fresh = [e for e in entries if e.is_fresh]
    repeats = [e for e in entries if not e.is_fresh]
    head = f"Alerts: {len(fresh)} new"
    if repeats:
        head += f" · {len(repeats)} already reported" + ("" if show_repeats else " (hidden; --show-repeat-alerts)")
    out = [head]
    shown = entries if show_repeats else fresh
    cap = max(len(result.deals), 10)
    for e in shown[:cap]:
        d = e.deal
        status = {"new": "NEW", "improved": "CHEAPER", "repeat": "seen"}[e.status]
        out.append(
            f"  {ALERT_MARK} [{status:<7}] {d.destination_name or d.destination} ({d.destination})  "
            f"{d.departure_date} → {d.return_date}  {d.price:.2f} {ccy} (${e.price_usd:.0f})  "
            f"{stops_label(d)}  — {' | '.join(e.rule_labels)}"
        )
    if len(shown) > cap:
        out.append(f"  … and {len(shown) - cap} more (use --alerts-only or --limit)")
    if not entries:
        out.append("  (no deals match your alerts)")
    return out


def format_explain(search: SearchPlan) -> str:
    q = search.query
    lines = [
        "Query understood as:",
        f"  origin        {q.origin}",
        f"  destinations  {search.destination_label}",
        f"  departures    {q.earliest_departure} → {q.latest_departure}  ({search.timeframe_label})",
        f"  trip length   {q.min_trip_days}-{q.max_trip_days} nights",
        f"  returns       {q.earliest_return or 'any'} → {q.latest_return or 'any'}",
        f"  filters       {search.filter_text}",
        f"  required tags {', '.join(sorted(search.require_tags)) or 'none'}",
        f"  alerts        {' | '.join(r.label for r in search.alert_rules) or 'none'}",
        f"  group by      {search.group_by or 'none'}",
    ]
    lines += [f"  note          {w}" for w in search.warnings]
    return "\n".join(lines)


# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)

    if args.list_sources:
        print("\n".join(registry.available()))
        return 0

    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip()) if args.sources else None
    today = args.today or date.today()
    try:
        settings = Settings.from_env().with_overrides(
            horizon_days=args.horizon_days,
            currency=args.currency,
            enabled_sources=sources,
            alert_under_usd=args.alert_under,
            state_dir=args.state_dir,
        )
        search = plan(trip_query_from_args(args), settings, today)
        if args.explain:
            print(format_explain(search))
            return 0
        if args.alerts_only and not search.alert_rules:
            raise ValueError("--alerts-only needs --alert-under, --alert or FLIGHT_DEALS_ALERT_UNDER_USD")
        state = None if args.no_history else StateStore.in_dir(settings.state_dir)
        agent = DealDiscoveryAgent(settings.with_overrides(origin=search.query.origin), state=state)
        result = agent.discover(
            today=today,
            query=search.query,
            deal_filter=search.deal_filter,
            one_per_destination=args.per_destination,
            limit=args.limit,
            sort=args.sort,
            alert_rules=search.alert_rules,
            alerts_only=args.alerts_only,
            require_tags=search.require_tags,
            group_by=None if args.per_destination and args.group_by is None else search.group_by,
        )
    except (ValueError, KeyError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        data = result.to_dict()
        data["search"] = {"description": search.description, "warnings": list(search.warnings)}
        print(json.dumps(data, indent=2))
    else:
        print(format_table(result, search, show_repeats=args.show_repeat_alerts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
