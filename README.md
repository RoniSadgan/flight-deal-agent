# Flight Deal Discovery Agent

Finds the cheapest places to fly from a home airport (**TLV by default**)
across flexible dates. It never asks for a budget or a destination, but
you can name one: "everywhere", a country, region, city or airport, a year,
month or season, a trip length. It searches every source, normalizes the
results and ranks them from cheapest to most expensive, preferring direct
flights when prices are close. Deals carry value context (great value, price
drop, new low, direct-friendly, ...), and alerts can be global, scoped or
change-aware, de-duplicated across runs.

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

# Flexible search: free text or flags, same pipeline
python -m flight_deals "Thailand 2027"                          # whole year + cheapest-month summary
python -m flight_deals "Brazil in May 2027 for 10-14 nights"
python -m flight_deals "Europe mar-may 2027 weekend direct"
python -m flight_deals "ATH next 2 months under 90 euros"
python -m flight_deals --to Europe --when "mar-may 2027" --group-by destination
python -m flight_deals --depart-from 2027-03-01 --depart-to 2027-03-15 --return-to 2027-03-25
python -m flight_deals "Thailand summer 2027" --explain          # show how the query was understood

# Deal context and alerts
python -m flight_deals --tag great-value                         # opt-in tag filter
python -m flight_deals --alert "Thailand<700 direct" --alert "price-drop Brazil" --alert "BKK<650 2027-03"
python -m flight_deals --alerts-file my-alerts.txt --alerts-only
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
  places.py          Airports -> cities, countries, regions; "Thailand"/"Europe"/"everywhere" -> codes
  timeframes.py      "2027", "mar-may 2027", "summer 2027", "next 3 months", date ranges
  query.py           Free-text parser + TripQuery -> SearchPlan (SearchQuery, DealFilter, alert rules)
  context.py         Deal tags and value notes (great-value, price-drop, new-low, direct-friendly, ...)
  alerts.py          Alert rule grammar, matching, new/improved/repeat classification
  history.py         Local state (JSON): price history and alert log
  periods.py         Cheapest by month/week, best per destination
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

## Flexible search

Free text and CLI flags fill the same `TripQuery`. `query.plan()` turns it
into the `SearchQuery` adapters receive, plus an optional `DealFilter`,
alert rules, a period grouping and required tags. Flags win over free text.

| ask for | free text | flags |
|---|---|---|
| everywhere (default) | `everywhere` | (nothing) |
| destination | `Thailand`, `Europe`, `London`, `BKK` | `--to Thailand,Brazil` |
| departure window | `2027`, `may 2027`, `mar-may 2027`, `summer 2027`, `next 3 months` | `--when`, `--depart-from/--depart-to` |
| return window | `back by 2027-03-25`, `return 2027-04-01..2027-04-05` | `--return-from/--return-to` |
| trip length (nights) | `7-14 nights`, `1 week`, `weekend`, `long weekend`, `10+ nights` | `--nights 7-14`, `--min-nights/--max-nights` |
| stops | `direct`, `max 1 stop`, `layovers under 3h` | `--direct-only`, `--max-stops`, `--max-layover-minutes` |
| price cap | `under $120`, `below 90 euros`, `budget of ₪1500` | `--max-price` (display currency) |
| comparison | `cheapest month`, `by week`, `where can I go` | `--group-by month/week/destination/none` |
| tags | `price drops`, `great value`, `with bags` | `--tag` |
| alert | `alert under 650` (scoped to the query) | `--alert SPEC`, `--alerts-file`, `--alert-under` |

Notes:

- "Days" and "nights" both mean return date minus departure date.
- A timeframe bounds the departure date and is clamped to start no earlier
  than today plus the configured offset.
- Searches of 2+ months show a cheapest-by-month table automatically. It
  covers every matching deal, not just the rows shown.
- Words the parser doesn't understand are shown as notes, never silently
  dropped. Unknown places given with `--to` are an error. Use `--explain` to
  check the interpretation.

## Deal context and alerts

Tags inform; they never hide deals unless you pass `--tag`. Relative-value
tags compare a fare with every fare to the same destination in this search:

`direct`, `direct-friendly` (direct and within 15% of the cheapest fare to
that destination), `short-trip`, `weekend`, `long-stay`, `bag-included`,
`cheapest-to-dest`, `great-value` / `good-value` (25% / 15% below the
destination's median, 4+ fares), `price-drop`, `new-low`, `quality-warning`.

`price-drop` and `new-low` use local history: `~/.flight-deals/state.json`
(`--state-dir`, `FLIGHT_DEALS_STATE_DIR`; `--no-history` to disable). A drop
must be at least $5 and 5%, measured against the trip's price on an earlier
day, so same-day reruns are stable.

Alert specs combine any of: a price (`<700`, `under 700`, in USD), places,
a departure month or season, `direct`, and a change trigger (`price-drop`,
`new-low`). For example: `"ATH<80"`, `"Thailand<700 direct"`,
`"BKK<650 2027-03"`, `"price-drop Brazil"`, `"new-low Europe <150"`.

With history on, each alerted deal is **NEW**, **CHEAPER** (meaningfully
below the price last reported for that rule) or already reported. Already
reported alerts are hidden (`--show-repeat-alerts`) until the price improves
or 7 days pass. A deal matching several rules is listed once.

The mock adapters add a small deterministic price drift per search day, so
running the same search with a later `--today` shows realistic drops and
rises.

## Pipeline

1. Free text and/or flags become a `TripQuery`; `query.plan()` resolves it
   into a `SearchQuery` (origin, destinations or everywhere, departure and
   return windows, nights), an optional `DealFilter`, alert rules and a
   grouping. With no input, this is TLV → everywhere, departing today+3 to
   today+93, 2-14 nights.
2. The agent runs all enabled adapters concurrently with a per-source
   timeout. A failing or slow source is reported in `result.stats` and never
   aborts the run.
3. Each adapter fetches records in its native format for the query's
   destinations and windows, and normalizes them. Malformed and one-way
   records are skipped and counted, not raised.
4. The agent drops deals outside the query scope, converts every price to the
   display currency, and collapses the same trip seen at several sources.
5. It tags every deal (value vs. the destination median, price history,
   trip shape), then applies any optional filter and tag requirement, and
   ranks (cheapest first, direct preferred when close).
6. Alert rules are evaluated and classified new/improved/repeat; period
   summaries (by month/week/destination) are built from all matches; history
   is updated and saved; results are truncated to `--limit`.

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
`STOP_PENALTY_PCT`, `ALERT_UNDER_USD`, `STATE_DIR` and `ENABLED_SOURCES`
(comma-separated). CLI flags override environment variables.

## Next steps

- Real adapters: aggregator APIs (partner keys), deal-site RSS/feeds, airline
  low-fare endpoints. Respect each site's terms and robots rules.
- A live FX provider in place of the static `DEFAULT_FX_PER_USD` table.
- Response caching and price history, to flag "unusually cheap" fares
  against a baseline.
