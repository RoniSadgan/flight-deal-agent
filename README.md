# Flight Deal Discovery Agent

Finds the cheapest places to fly from a home airport (**TLV by default**)
across flexible upcoming dates. It never asks for a budget or a destination:
it searches every source, normalizes the results and ranks them from
cheapest to most expensive.

Pure Python 3.10+ standard library; `pytest` is only needed for the tests.

## Quick start

```bash
python -m flight_deals                         # cheapest trips from TLV, next ~90 days
python -m flight_deals --per-destination       # one row per destination ("where can I go?")
python -m flight_deals --currency ILS --limit 20 --json
python -m flight_deals --max-price 120 --exclude LCA,PFO   # optional narrowing, after discovery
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
  filters.py         sort_deals, dedupe, cheapest_per_destination, DealFilter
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
from flight_deals.models import Deal, SourceType

class MyAirlineAdapter(SourceAdapter):
    name = "my_airline"
    source_type = SourceType.AIRLINE

    def fetch_raw(self, query):
        return http_get_low_fare_calendar(query.origin, query.earliest_departure, ...)

    def normalize(self, record, query):
        return Deal(destination=..., departure_date=..., return_date=..., price=...,
                    currency=..., source=self.name, source_type=self.source_type,
                    airline=..., url=..., origin=query.origin)

registry.register("my_airline", MyAirlineAdapter)
```

Report prices in the source's own currency; the agent converts them.

## Configuration

Environment variables with the prefix `FLIGHT_DEALS_` override the defaults:
`ORIGIN`, `START_OFFSET_DAYS`, `HORIZON_DAYS`, `MIN_TRIP_DAYS`,
`MAX_TRIP_DAYS`, `CURRENCY`, `MAX_RESULTS`, `ADAPTER_TIMEOUT_SECONDS` and
`ENABLED_SOURCES` (comma-separated). CLI flags override environment variables.

## Next steps

- Real adapters: aggregator APIs (partner keys), deal-site RSS/feeds, airline
  low-fare endpoints. Respect each site's terms and robots rules.
- A live FX provider in place of the static `DEFAULT_FX_PER_USD` table.
- Response caching and price history, to flag "unusually cheap" fares
  against a baseline.
