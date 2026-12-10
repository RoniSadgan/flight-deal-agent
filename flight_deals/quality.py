"""Practical trip-quality checks, so 'cheap but bad' trips stand out.

A 2-day trip that lands at 23:40 and flies home at 06:15 is barely a trip.
These checks only run when the source supplies flight times or layover
durations; otherwise they say nothing rather than guess.
"""

from __future__ import annotations

from dataclasses import dataclass

from flight_deals.formatting import format_minutes
from flight_deals.models import Deal


@dataclass(frozen=True)
class QualityRules:
    late_arrival_hour: int = 22  # landing at or after 22:00...
    early_arrival_hour: int = 6  # ...or before 06:00 is a late-night/red-eye arrival
    early_return_hour: int = 8  # return flight leaving before 08:00
    long_layover_minutes: int = 360  # a 6h+ connection
    # Flag a stay when time on the ground falls short of trip_days by more than this.
    short_stay_slack_days: float = 1.0


DEFAULT_RULES = QualityRules()


def _hhmm(dt) -> str:
    return f"{dt:%H:%M}"


def quality_notes(deal: Deal, rules: QualityRules = DEFAULT_RULES) -> list[str]:
    notes: list[str] = []
    if deal.arrive_at is not None:
        hour = deal.arrive_at.hour
        if hour >= rules.late_arrival_hour:
            notes.append(f"late arrival {_hhmm(deal.arrive_at)}")
        elif hour < rules.early_arrival_hour:
            notes.append(f"red-eye arrival {_hhmm(deal.arrive_at)}")
    if deal.return_depart_at is not None and deal.return_depart_at.hour < rules.early_return_hour:
        notes.append(f"early return flight {_hhmm(deal.return_depart_at)}")
    eff = deal.effective_days
    if eff is not None and eff < deal.trip_days - rules.short_stay_slack_days:
        notes.append(f"only {eff:.1f}d on the ground")
    for airport, minutes in zip(deal.layover_airports, deal.layover_minutes):
        if minutes >= rules.long_layover_minutes:
            notes.append(f"long layover {format_minutes(minutes)} at {airport}")
    return notes


def has_quality_warning(deal: Deal, rules: QualityRules = DEFAULT_RULES) -> bool:
    return bool(quality_notes(deal, rules))
