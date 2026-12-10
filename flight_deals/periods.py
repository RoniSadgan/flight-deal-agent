"""Summaries across a broad timeframe: cheapest month/week, or best per destination.

Like a "whole month / cheapest month" calendar view: when searching a year
or several months, group the fares by departure month (or ISO week) and show
the cheapest round trip, the cheapest direct one, the median and how many
fares each period had. ``by="destination"`` gives an "everywhere" overview
with each destination's best month.
"""

from __future__ import annotations

import calendar
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable

from flight_deals.models import Deal

GROUP_MODES = ("month", "week", "destination")


@dataclass(frozen=True)
class PeriodSummary:
    key: str  # sortable: "2027-03", "2027-W09", or a destination code
    label: str  # "Mar 2027", "week of 2027-03-01", "Athens (ATH)"
    cheapest: Deal
    cheapest_direct: Deal | None
    count: int
    median_price: float
    destinations: int
    best_month: str = ""  # destination mode only

    @property
    def direct_premium(self) -> float | None:
        """How much more the cheapest direct fare costs than the cheapest overall (0 if same)."""
        if self.cheapest_direct is None:
            return None
        return round(self.cheapest_direct.price - self.cheapest.price, 2)


def _month_key(d: Deal) -> tuple[str, str]:
    dep = d.departure_date
    return f"{dep:%Y-%m}", f"{calendar.month_abbr[dep.month]} {dep.year}"


def _week_key(d: Deal) -> tuple[str, str]:
    iso = d.departure_date.isocalendar()
    monday = d.departure_date - timedelta(days=d.departure_date.weekday())
    return f"{iso.year}-W{iso.week:02d}", f"week of {monday}"


def _dest_key(d: Deal) -> tuple[str, str]:
    name = d.destination_name or d.destination
    return d.destination, f"{name} ({d.destination})"


def _cheapest(deals: list[Deal]) -> Deal:
    return min(deals, key=lambda d: (d.price, d.stops is None, d.stops or 0, d.departure_date))


def summarize(deals: Iterable[Deal], by: str = "month") -> list[PeriodSummary]:
    if by not in GROUP_MODES:
        raise ValueError(f"group by must be one of {GROUP_MODES}, got {by!r}")
    key_fn = {"month": _month_key, "week": _week_key, "destination": _dest_key}[by]
    groups: dict[str, tuple[str, list[Deal]]] = {}
    for d in deals:
        key, label = key_fn(d)
        groups.setdefault(key, (label, []))[1].append(d)

    out = []
    for key, (label, items) in groups.items():
        directs = [d for d in items if d.is_direct]
        best_month = ""
        if by == "destination":
            by_month: dict[str, list[Deal]] = {}
            for d in items:
                by_month.setdefault(_month_key(d)[1], []).append(d)
            best_month = min(by_month, key=lambda m: _cheapest(by_month[m]).price)
        out.append(PeriodSummary(
            key=key,
            label=label,
            cheapest=_cheapest(items),
            cheapest_direct=_cheapest(directs) if directs else None,
            count=len(items),
            median_price=round(statistics.median(d.price for d in items), 2),
            destinations=len({d.destination for d in items}),
            best_month=best_month,
        ))
    if by == "destination":
        out.sort(key=lambda s: (s.cheapest.price, s.key))
    else:
        out.sort(key=lambda s: s.key)
    return out


def cheapest_period(summaries: list[PeriodSummary]) -> PeriodSummary | None:
    return min(summaries, key=lambda s: s.cheapest.price) if summaries else None


def auto_group(window_start: date, window_end: date, one_per_destination: bool = False) -> str | None:
    """Pick a sensible grouping for a timeframe: months for 2+ months, else none."""
    if one_per_destination:
        return None
    months = (window_end.year - window_start.year) * 12 + window_end.month - window_start.month + 1
    return "month" if months >= 2 and (window_end - window_start).days >= 45 else None
