"""Flight Deal Discovery Agent.

Discovers currently cheap destinations from a home airport (TLV by default)
across flexible upcoming dates, aggregating many source types into a single
normalized schema.
"""

from flight_deals.agent import DealDiscoveryAgent, DiscoveryResult
from flight_deals.config import Settings
from flight_deals.models import Deal, SearchQuery, SourceType

__all__ = [
    "Deal",
    "DealDiscoveryAgent",
    "DiscoveryResult",
    "SearchQuery",
    "Settings",
    "SourceType",
]

__version__ = "0.1.0"
