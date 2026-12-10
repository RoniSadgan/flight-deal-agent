"""Command-line entry point: ``python -m flight_deals`` or ``flight-deals``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date

from flight_deals.adapters import registry
from flight_deals.agent import SORT_MODES, DealDiscoveryAgent, DiscoveryResult
from flight_deals.config import Settings
from flight_deals.filters import DealFilter
from flight_deals.formatting import baggage_label, ground_label, stops_label, stops_short, times_label
from flight_deals.models import Deal
from flight_deals.quality import quality_notes

ALERT_MARK = "*"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="flight-deals",
        description=(
            "Discover the cheapest round-trip destinations from your home airport "
            "(default TLV). Prices are always the total round-trip fare per adult."
        ),
    )
    p.add_argument("--origin", help="departure IATA code (default: TLV)")
    p.add_argument("--horizon", type=int, dest="horizon_days", help="days ahead to search")
    p.add_argument("--min-days", type=int, dest="min_trip_days", help="shortest trip length")
    p.add_argument("--max-days", type=int, dest="max_trip_days", help="longest trip length")
    p.add_argument("--currency", help="display currency (USD, EUR, GBP, ILS)")
    p.add_argument("--limit", type=int, help="max rows to show")
    p.add_argument("--sources", help="comma-separated adapter names (default: all)")
    p.add_argument("--max-price", type=float, help="optional price cap, applied after discovery")
    p.add_argument("--exclude", default="", help="comma-separated destination codes to hide")
    p.add_argument(
        "--per-destination", action="store_true", help="show only the best trip per destination"
    )
    stops = p.add_argument_group("stops and layovers (off by default: nothing is hidden)")
    stops.add_argument("--direct-only", action="store_true", help="only direct flights both ways")
    stops.add_argument("--max-stops", type=int, help="max stops in either direction")
    stops.add_argument(
        "--max-layover-minutes", type=int, help="hide connections with a longer (or unknown) layover"
    )
    p.add_argument(
        "--sort",
        choices=SORT_MODES,
        default="smart",
        help="smart: cheapest, preferring direct flights when prices are close (default); "
        "price: strict cheapest first",
    )
    alerts = p.add_argument_group("price alerts")
    alerts.add_argument(
        "--alert-under", type=float, metavar="USD", help="flag round-trip deals under this USD price"
    )
    alerts.add_argument("--alerts-only", action="store_true", help="list only deals under the alert price")
    p.add_argument("--today", type=date.fromisoformat, help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    p.add_argument("--list-sources", action="store_true", help="list available adapters and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def _details_line(deal: Deal) -> str:
    parts = [stops_label(deal), baggage_label(deal)]
    if times := times_label(deal):
        parts.append(times)
    notes = quality_notes(deal)
    line = " · ".join(parts)
    if notes:
        line += "  ⚠ " + "; ".join(notes)
    return line


def format_table(result: DiscoveryResult) -> str:
    q = result.query
    lines = [
        f"Cheapest ROUND-TRIP deals from {q.origin}  |  departures {q.earliest_departure} → "
        f"{q.latest_departure}  |  {q.min_trip_days}-{q.max_trip_days} day trips",
        f"Prices: total round-trip fare per adult, in {q.currency}",
    ]
    if result.sort == "smart" and result.stop_penalty_pct > 0:
        lines.append(
            f"Ranking: cheapest first, direct flights preferred when within "
            f"~{result.stop_penalty_pct:.0%} per stop (--sort price for strict price order)"
        )
    else:
        lines.append("Ranking: strict price, cheapest first")
    if result.alert_under_usd is not None:
        lines.append(f"{ALERT_MARK} = price alert: under {result.alert_under_usd:g} USD round-trip")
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
    if not result.deals:
        lines.append("  (no deals found)")

    lines.append("")
    lines.append(_summary(result))
    if result.alert_under_usd is not None:
        lines.append("")
        lines.extend(_alerts_section(result))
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
    return text


def _alerts_section(result: DiscoveryResult) -> list[str]:
    q = result.query
    threshold = result.alert_under_usd
    if not result.alerts:
        return [f"Price alerts: no round-trip deals under {threshold:g} USD"]
    out = [f"Price alerts: {len(result.alerts)} round-trip deal(s) under {threshold:g} USD"]
    for d in result.alerts[: max(len(result.deals), 10)]:
        out.append(
            f"  {ALERT_MARK} {d.destination_name or d.destination} ({d.destination})  "
            f"{d.departure_date} → {d.return_date}  {d.price:.2f} {q.currency}  "
            f"{stops_label(d)}  [{d.source}]"
        )
    hidden = len(result.alerts) - max(len(result.deals), 10)
    if hidden > 0:
        out.append(f"  … and {hidden} more (use --alerts-only or --limit)")
    return out


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)

    if args.list_sources:
        print("\n".join(registry.available()))
        return 0

    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip()) if args.sources else None
    try:
        settings = Settings.from_env().with_overrides(
            origin=args.origin,
            horizon_days=args.horizon_days,
            min_trip_days=args.min_trip_days,
            max_trip_days=args.max_trip_days,
            currency=args.currency,
            enabled_sources=sources,
            alert_under_usd=args.alert_under,
        )
        agent = DealDiscoveryAgent(settings)
        excluded = frozenset(c for c in args.exclude.split(",") if c.strip())
        filter_args = dict(
            max_price=args.max_price,
            exclude_destinations=excluded,
            direct_only=args.direct_only,
            max_stops=args.max_stops,
            max_layover_minutes=args.max_layover_minutes,
        )
        active = any(v for k, v in filter_args.items() if v is not None and v != frozenset())
        deal_filter = DealFilter(**filter_args) if active else None
        if args.alerts_only and settings.alert_under_usd is None:
            raise ValueError("--alerts-only needs --alert-under (or FLIGHT_DEALS_ALERT_UNDER_USD)")
        result = agent.discover(
            today=args.today,
            deal_filter=deal_filter,
            one_per_destination=args.per_destination,
            limit=args.limit,
            sort=args.sort,
            alerts_only=args.alerts_only,
        )
    except (ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(result.to_dict(), indent=2) if args.json else format_table(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
