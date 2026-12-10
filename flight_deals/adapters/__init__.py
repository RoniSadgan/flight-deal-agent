"""Source adapters. Importing this package registers the built-in (mock) sources."""

from flight_deals.adapters import registry
from flight_deals.adapters.base import RawRecord, SourceAdapter
from flight_deals.adapters.mock_aggregator import MockAggregatorAdapter
from flight_deals.adapters.mock_airline import MockAirlineAdapter, legacy_carrier, low_cost_carrier
from flight_deals.adapters.mock_deal_site import MockDealSiteAdapter
from flight_deals.adapters.serpapi_flights import SerpApiFlightsAdapter


def register_builtin_adapters() -> None:
    registry.register("mock_aggregator", MockAggregatorAdapter, replace=True)
    registry.register("mock_deal_site", MockDealSiteAdapter, replace=True)
    registry.register("mock_airline_legacy", legacy_carrier, replace=True)
    registry.register("mock_airline_lowcost", low_cost_carrier, replace=True)
    registry.register("serpapi_google_flights", SerpApiFlightsAdapter, replace=True)


register_builtin_adapters()

__all__ = [
    "MockAggregatorAdapter",
    "MockAirlineAdapter",
    "MockDealSiteAdapter",
    "RawRecord",
    "SerpApiFlightsAdapter",
    "SourceAdapter",
    "legacy_carrier",
    "low_cost_carrier",
    "register_builtin_adapters",
    "registry",
]
