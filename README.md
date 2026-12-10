# Flight Deal Discovery Agent

Finds the cheapest places to fly from a home airport (**TLV by default**)
across flexible upcoming dates. It never asks for a budget or a destination:
it searches every source, normalizes the results and ranks them from
cheapest to most expensive, preferring direct flights when prices are close.

**Every price is a round-trip total** (both directions, per adult). One-way
and unverified fares are dropped, never shown.

Pure Python 3.10+ standard library; `pytest` is only needed for the tests.

## Quick start

```bash
python -m flight_deals                         # cheapest trips from TLV, next ~90 days
python -m flight_deals --per-destination       # one row per destination ("where can I go?")
python -m flight_deals --currency ILS --limit 20 --json
python -m flight_deals --max-price 120 --exclude LCA,PFO   # optional narrowing, after discovery
python -m flight_deals --direct-only                       # or --max-stops 1 --max-layover-minutes 180
python -m flight_deals --alert-under 100                   # flag round trips under $100
python -m flight_deals --alert-under 100 --alerts-only     # list only those
python -m flight_deals --sort price                        # strict cheapest first
python -m flight_deals --list-sources
python -m pytest                               # run the tests
```

`pip install -e .[dev]` also installs a `flight-deals` command.

## Layout

```
flight_deals/
  config.py          Settings: TLV default, date window, trip length, currency, FX table, env overrides
  models.py          Deal (common schema), SearchQuery, SourceType
  normalize.py       Date/price/currency parsing, city<->IATA lookup, FX conversion
  filters.py         Ranking (direct preference), dedupe, cheapest_per_destination, DealFilter
  quality.py         Trip-quality notes: late/red-eye arrival, early return, short stay, long layover
  formatting.py      Labels: "Direct", "1 stop: out via IST (2h 15m) · back direct", baggage, ground time
  agent.py           DealDiscoveryAgent: concurrent fan-out, scope checks, currency, dedupe, ranking
  cli.py             Command-line interface (table or JSON)
  adapters/
    base.py          SourceAdapter contract: fetch_raw() + normalize()
    registry.py      Name -> factory registry (enable sources by config)
    mock_aggregator.py   Meta-search, Skyscanner-style browse quotes (ILS, nested legs)
    mock_deal_site.py    Curated deal posts, Secret Flights-style (free-text titles, mixed currencies, noise)
    mock_airline.py      Direct airline low-fare calendar; one instance per carrier/route network
tests/               Unit tests for models, config, normalization, filters, adapters, agent, CLI
```

## Common schema

Every adapter emits `Deal` objects with:

| field | notes |
|---|---|
| `destination` | IATA code, upper-case |
| `departure_date`, `return_date` | `datetime.date` |
| `trip_days` | derived: `return_date - departure_date` |
| `price` | round-trip total, in `currency` |
| `source` | adapter name |
| `airline` | carrier name/code, `""` if the source does not say |
| `url` | booking or deal link |

There are also context fields: `origin`, `currency`, `source_type`
(`aggregator` / `deal_site` / `airline`) and `destination_name`.

Optional metadata, filled in where the source provides it:

| field | notes |
|---|---|
| `fare_type` | fare brand/bundle, e.g. `basic`, `standard`, `flex`; `unknown` otherwise |
| `baggage_included` | `personal_item`, `cabin_bag`, `checked_bag` or `unknown` |
| `stops` | most stops in either direction; `0` = direct both ways; `None` = source didn't say |
| `layover_airports` | every connection in travel order (outbound, then return), e.g. `["IST"]` |
| `layover_minutes` | aligned with `layover_airports`; empty if unknown |
| `outbound_stops`, `return_stops` | per-direction split, when known |
| `depart_at`, `arrive_at`, `return_depart_at`, `return_arrive_at` | local times |
| `effective_days` (derived) | days on the ground: `return_depart_at - arrive_at` |

`trip_type` is always `round_trip`.

### Round-trip enforcement

A `Deal`'s `price` is always the total round-trip fare. Adapters must:

- combine per-direction fares with `normalize.round_trip_total(out, back)`,
  which refuses a missing leg or mixed currencies, or
- raise `NotRoundTripError` for one-way, single-leg or ambiguous fares (for
  example, a deal post that doesn't say "return" or "round trip").

`SourceAdapter.search` counts these in `skipped_not_round_trip`, and the CLI
summary reports how many were dropped.

### Ranking: direct preferred when prices are close

With `--sort smart` (the default), each stop adds `stop_penalty_pct` (default
10%) of the price to a deal's *ranking score*; the displayed price never
changes. So a direct flight up to ~10% dearer ranks above a 1-stop one, and a
much cheaper connection still wins. Unknown stops are scored like one stop.
`--sort price` gives strict cheapest-first order, with direct flights winning
exact ties. Direct and connecting options on the same dates are both kept.

Stop filters are off by default. `--direct-only`, `--max-stops` and
`--max-layover-minutes` are strict: deals that can't be verified (unknown
stops or layover durations) are excluded when they are used.

### Trip quality and alerts

When flight times are known, the table shows time on the ground (`Ground`)
and flags trips like "late arrival 23:40", "early return flight 06:15",
"only 1.3d on the ground" or "long layover 7h 00m at IST".

`--alert-under USD` (or `FLIGHT_DEALS_ALERT_UNDER_USD`) marks deals strictly
under that USD price with `*` and lists them in a "Price alerts" section,
whatever the display currency. `--alerts-only` shows only those.

## Pipeline

1. `Settings.build_query()` turns the defaults into a `SearchQuery`: origin
   TLV, departures from today+3 to today+93, trips of 2 to 14 days.
2. The agent runs all enabled adapters concurrently with a per-source
   timeout. A failing or slow source is reported in `result.stats` and never
   aborts the run.
3. Each adapter fetches records in its native format and normalizes them.
   Malformed records are skipped and counted, not raised.
4. The agent drops deals outside the query scope (wrong origin, outside the
   date window or trip length) and converts every price to the display
   currency, so fares quoted in ILS, EUR and USD rank fairly.
5. It collapses the same trip seen at several sources to the cheapest offer,
   applies any optional `DealFilter`, sorts cheapest first and truncates.

## Adding a real source

```python
from flight_deals.adapters import SourceAdapter, registry
from flight_deals.models import Deal, NotRoundTripError, SourceType
from flight_deals.normalize import round_trip_total

class MyAirlineAdapter(SourceAdapter):
    name = "my_airline"
    source_type = SourceType.AIRLINE

    def fetch_raw(self, query):
        return http_get_low_fare_calendar(query.origin, query.earliest_departure, ...)

    def normalize(self, record, query):
        if not record.get("inbound"):
            raise NotRoundTripError("one-way fare")
        price, currency = round_trip_total(outbound_fare, inbound_fare)
        return Deal(destination=..., departure_date=..., return_date=..., price=price,
                    currency=currency, source=self.name, source_type=self.source_type,
                    airline=..., url=..., origin=query.origin,
                    stops=..., layover_airports=..., layover_minutes=...,
                    baggage_included=..., arrive_at=..., return_depart_at=...)

registry.register("my_airline", MyAirlineAdapter)
```

Report prices in the source's own currency; the agent converts them.

## Configuration

Environment variables with the prefix `FLIGHT_DEALS_` override the defaults:
`ORIGIN`, `START_OFFSET_DAYS`, `HORIZON_DAYS`, `MIN_TRIP_DAYS`,
`MAX_TRIP_DAYS`, `CURRENCY`, `MAX_RESULTS`, `ADAPTER_TIMEOUT_SECONDS`,
`STOP_PENALTY_PCT`, `ALERT_UNDER_USD` and `ENABLED_SOURCES` (comma-separated). CLI flags override environment variables.

## Next steps

- Real adapters: aggregator APIs (partner keys), deal-site RSS/feeds, airline
  low-fare endpoints. Respect each site's terms and robots rules.
- A live FX provider in place of the static `DEFAULT_FX_PER_USD` table.
- Response caching and price history, to flag "unusually cheap" fares
  against a baseline.
