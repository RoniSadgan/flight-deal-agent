"""Runtime configuration.

Defaults describe an open-ended "where can I fly cheaply?" search from Tel Aviv:
no budget and no destination are required. Every field can be overridden from
environment variables (prefix ``FLIGHT_DEALS_``) or by constructing ``Settings``
directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Mapping

from flight_deals.models import SearchQuery

DEFAULT_ORIGIN = "TLV"

# Static fallback FX table (units of currency per 1 USD). Real deployments
# should plug in a live rate provider; these only need to be roughly right for
# ranking deals that were quoted in different currencies.
DEFAULT_FX_PER_USD: dict[str, float] = {
    "USD": 1.0,
    "EUR": 0.92,
    "GBP": 0.79,
    "ILS": 3.70,
}

ENV_PREFIX = "FLIGHT_DEALS_"
DEFAULT_STATE_DIR = "~/.flight-deals"


@dataclass(frozen=True)
class Settings:
    origin: str = DEFAULT_ORIGIN
    # Look for departures starting `start_offset_days` from today and up to
    # `horizon_days` after that.
    start_offset_days: int = 3
    horizon_days: int = 90
    min_trip_days: int = 2
    max_trip_days: int = 14
    currency: str = "USD"
    max_results: int = 50
    # Per-adapter timeout when the agent runs sources concurrently.
    adapter_timeout_seconds: float = 20.0
    # Names of adapters to run; empty means "all registered".
    enabled_sources: tuple[str, ...] = ()
    # Ranking: each stop adds this fraction of the price to a deal's ranking
    # score (never to the displayed price). With 0.10, a direct flight up to
    # ~10% dearer ranks above a 1-stop one. 0 means strict price order.
    stop_penalty_pct: float = 0.10
    # Optional price alert: flag round-trip deals strictly under this many USD.
    alert_under_usd: float | None = None
    # Where the CLI keeps price history and the alert log (state.json).
    state_dir: str = DEFAULT_STATE_DIR
    fx_per_usd: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_FX_PER_USD))

    def __post_init__(self) -> None:
        origin = self.origin.strip().upper()
        if len(origin) != 3 or not origin.isalpha():
            raise ValueError(f"origin must be a 3-letter IATA code, got {self.origin!r}")
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "currency", self.currency.strip().upper())
        if self.currency not in self.fx_per_usd:
            raise ValueError(f"no FX rate configured for currency {self.currency!r}")
        if self.start_offset_days < 0 or self.horizon_days <= 0:
            raise ValueError("start_offset_days must be >= 0 and horizon_days > 0")
        if not 0 <= self.min_trip_days <= self.max_trip_days:
            raise ValueError("require 0 <= min_trip_days <= max_trip_days")
        if self.max_results <= 0:
            raise ValueError("max_results must be positive")
        if self.stop_penalty_pct < 0:
            raise ValueError("stop_penalty_pct must be >= 0")
        if self.alert_under_usd is not None and self.alert_under_usd <= 0:
            raise ValueError("alert_under_usd must be positive")

    def build_query(self, today: date | None = None) -> SearchQuery:
        """Turn the settings into a concrete, date-bounded search query."""
        today = today or date.today()
        earliest = today + timedelta(days=self.start_offset_days)
        return SearchQuery(
            origin=self.origin,
            earliest_departure=earliest,
            latest_departure=earliest + timedelta(days=self.horizon_days),
            min_trip_days=self.min_trip_days,
            max_trip_days=self.max_trip_days,
            currency=self.currency,
        )

    def with_overrides(self, **kwargs) -> "Settings":
        clean = {k: v for k, v in kwargs.items() if v is not None}
        return replace(self, **clean)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        kwargs: dict = {}
        int_fields = (
            "start_offset_days",
            "horizon_days",
            "min_trip_days",
            "max_trip_days",
            "max_results",
        )
        for name in ("origin", "currency", "state_dir"):
            if (value := env.get(ENV_PREFIX + name.upper())) is not None:
                kwargs[name] = value
        for name in int_fields:
            if (value := env.get(ENV_PREFIX + name.upper())) is not None:
                kwargs[name] = int(value)
        for name in ("adapter_timeout_seconds", "stop_penalty_pct", "alert_under_usd"):
            if (value := env.get(ENV_PREFIX + name.upper())) is not None:
                kwargs[name] = float(value)
        if (value := env.get(ENV_PREFIX + "ENABLED_SOURCES")) is not None:
            kwargs["enabled_sources"] = tuple(s.strip() for s in value.split(",") if s.strip())
        return cls(**kwargs)
