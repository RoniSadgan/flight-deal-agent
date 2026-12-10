"""Local state: price history and an alert log, kept in one JSON file.

* ``PriceHistory`` remembers the last price seen for each exact trip and the
  lowest price seen per route. That powers the ``price-drop`` and ``new-low``
  tags and change-aware alerts.
* ``AlertLog`` remembers which alerts were already reported, so repeated
  runs don't re-announce the same deal. It re-alerts only when the price
  improves meaningfully or after ``renotify_days``.

The file is written atomically (temp file + rename). ``StateStore(None)``
keeps everything in memory, which tests and ``--no-history`` use.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Iterable

from flight_deals.models import Deal

STATE_VERSION = 1
DEFAULT_STATE_FILE = "state.json"

# A change counts as meaningful when it is at least this much (both conditions).
MIN_DROP_USD = 5.0
MIN_DROP_PCT = 0.05


def trip_key(deal: Deal) -> str:
    stops = "?" if deal.stops is None else str(deal.stops)
    return f"{deal.origin}-{deal.destination}-{deal.departure_date}-{deal.return_date}-{stops}"


def route_key(deal: Deal) -> str:
    return f"{deal.origin}-{deal.destination}"


def is_meaningful_drop(old: float, new: float) -> bool:
    return old - new >= MIN_DROP_USD and (old - new) >= MIN_DROP_PCT * old


class StateStore:
    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.data: dict = {"version": STATE_VERSION, "prices": {}, "routes": {}, "alerts": {}}
        if self.path and self.path.exists():
            self.load()

    @classmethod
    def in_dir(cls, directory: str | Path) -> "StateStore":
        return cls(Path(directory).expanduser() / DEFAULT_STATE_FILE)

    def load(self) -> None:
        assert self.path is not None
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read state file {self.path}: {exc}") from None
        if loaded.get("version") != STATE_VERSION:
            raise ValueError(f"unsupported state file version in {self.path}")
        for section in ("prices", "routes", "alerts"):
            loaded.setdefault(section, {})
        self.data = loaded

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    @property
    def history(self) -> "PriceHistory":
        return PriceHistory(self)

    @property
    def alert_log(self) -> "AlertLog":
        return AlertLog(self)


@dataclass(frozen=True)
class SeenPrice:
    price_usd: float
    first_seen: date
    last_seen: date
    min_price_usd: float


class PriceHistory:
    """Prices seen in earlier runs. All prices are stored in USD."""

    def __init__(self, store: StateStore):
        self._prices: dict = store.data["prices"]
        self._routes: dict = store.data["routes"]

    def previous(self, deal: Deal, before: date | None = None) -> SeenPrice | None:
        """Last observation of this exact trip, optionally only from before ``before``."""
        entry = self._prices.get(trip_key(deal))
        if not entry:
            return None
        last_seen = date.fromisoformat(entry["last_seen"])
        price = entry["price_usd"]
        if before is not None and last_seen >= before:
            # Seen earlier today: compare against the observation before today's.
            if "prev_price_usd" not in entry:
                return None
            price = entry["prev_price_usd"]
            last_seen = date.fromisoformat(entry["prev_seen"])
        return SeenPrice(price, date.fromisoformat(entry["first_seen"]), last_seen, entry["min_price_usd"])

    def route_low(self, deal: Deal, before: date | None = None) -> tuple[float, date] | None:
        """Lowest price recorded for this route (from earlier days only, if ``before`` given)."""
        entry = self._routes.get(route_key(deal))
        if not entry:
            return None
        if before is not None and date.fromisoformat(entry["low_seen"]) >= before:
            if "prev_low_usd" not in entry:
                return None
            return entry["prev_low_usd"], date.fromisoformat(entry["prev_low_seen"])
        return entry["low_usd"], date.fromisoformat(entry["low_seen"])

    def record(self, deals: Iterable[Deal], price_usd: Callable[[Deal], float], today: date) -> None:
        stamp = today.isoformat()
        for deal in deals:
            usd = round(price_usd(deal), 2)
            key = trip_key(deal)
            entry = self._prices.get(key)
            if entry is None:
                self._prices[key] = {"price_usd": usd, "first_seen": stamp, "last_seen": stamp,
                                     "min_price_usd": usd, "return_date": deal.return_date.isoformat()}
            else:
                if entry["last_seen"] != stamp:
                    entry["prev_price_usd"], entry["prev_seen"] = entry["price_usd"], entry["last_seen"]
                entry.update(price_usd=usd, last_seen=stamp, min_price_usd=min(entry["min_price_usd"], usd))
            route = self._routes.get(route_key(deal))
            if route is None:
                self._routes[route_key(deal)] = {"low_usd": usd, "low_seen": stamp}
            elif usd < route["low_usd"]:
                if route["low_seen"] != stamp:
                    route["prev_low_usd"], route["prev_low_seen"] = route["low_usd"], route["low_seen"]
                route.update(low_usd=usd, low_seen=stamp)

    def prune(self, today: date) -> int:
        """Forget trips whose return date has passed."""
        stale = [k for k, v in self._prices.items() if date.fromisoformat(v["return_date"]) < today]
        for k in stale:
            del self._prices[k]
        return len(stale)

    def __len__(self) -> int:
        return len(self._prices)


class AlertLog:
    """Which (rule, trip) alerts were already reported, at what price."""

    def __init__(self, store: StateStore, renotify_days: int = 7):
        self._alerts: dict = store.data["alerts"]
        self.renotify_days = renotify_days

    @staticmethod
    def _key(rule_id: str, deal: Deal) -> str:
        return f"{rule_id}|{trip_key(deal)}"

    def status(self, rule_id: str, deal: Deal, price_usd: float, today: date) -> str:
        """'new' (never sent or reminder due), 'improved' (cheaper now) or 'repeat' (suppress)."""
        entry = self._alerts.get(self._key(rule_id, deal))
        if entry is None:
            return "new"
        if is_meaningful_drop(entry["price_usd"], price_usd):
            return "improved"
        if today - date.fromisoformat(entry["notified"]) >= timedelta(days=self.renotify_days):
            return "new"
        return "repeat"

    def record(self, rule_id: str, deal: Deal, price_usd: float, today: date) -> None:
        self._alerts[self._key(rule_id, deal)] = {"price_usd": round(price_usd, 2), "notified": today.isoformat(),
                                                  "return_date": deal.return_date.isoformat()}

    def prune(self, today: date) -> int:
        stale = [k for k, v in self._alerts.items() if date.fromisoformat(v["return_date"]) < today]
        for k in stale:
            del self._alerts[k]
        return len(stale)

    def __len__(self) -> int:
        return len(self._alerts)
