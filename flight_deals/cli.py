"""Command-line entry point: ``python -m flight_deals`` or ``flight-deals``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date

from flight_deals.adapters import registry
from flight_deals.agent import DealDiscoveryAgent, DiscoveryResult
from flight_deals.config import Settings
from flight_deals.filters import DealFilter


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="flight-deals",
        description="Discover the cheapest destinations from your home airport (default TLV).",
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
        "--per-destination", action="store_true", help="show only the cheapest trip per destination"
    )
    p.add_argument("--today", type=date.fromisoformat, help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    p.add_argument("--list-sources", action="store_true", help="list available adapters and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def format_table(result: DiscoveryResult) -> str:
    q = result.query
    lines = [
        f"Cheapest trips from {q.origin}  |  departures {q.earliest_departure} → "
        f"{q.latest_departure}  |  {q.min_trip_days}-{q.max_trip_days} days  |  {q.currency}",
        "",
    ]
    header = f"{'#':>3}  {'Destination':<20} {'Depart':<10}  {'Return':<10}  {'Days':>4}  {'Price':>9}  {'Airline':<14} {'Source':<22}"
    lines += [header, "-" * len(header)]
    for i, d in enumerate(result.deals, 1):
        dest = f"{d.destination_name} ({d.destination})" if d.destination_name else d.destination
        lines.append(
            f"{i:>3}  {dest[:20]:<20} {d.departure_date}  {d.return_date}  {d.trip_days:>4}  "
            f"{d.price:>9.2f}  {(d.airline or '-')[:14]:<14} {d.source[:22]:<22}"
        )
    if not result.deals:
        lines.append("  (no deals found)")
    for name, err in result.errors.items():
        lines.append(f"! source {name} failed: {err}")
    return "\n".join(lines)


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
        )
        agent = DealDiscoveryAgent(settings)
    except (ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    excluded = frozenset(c for c in args.exclude.split(",") if c.strip())
    deal_filter = (
        DealFilter(max_price=args.max_price, exclude_destinations=excluded)
        if args.max_price is not None or excluded
        else None
    )
    result = agent.discover(
        today=args.today,
        deal_filter=deal_filter,
        one_per_destination=args.per_destination,
        limit=args.limit,
    )
    print(json.dumps(result.to_dict(), indent=2) if args.json else format_table(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
