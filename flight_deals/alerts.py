"""Flexible price alerts: global, scoped and change-aware, with de-duplication.

Rule spec grammar (order-free, case-insensitive):

  <700, under 700, below 700      price in USD (strictly under)
  Thailand, BKK, Europe, London   destination scope (any known place)
  2027, 2027-03, mar 2027, summer departure-month scope
  direct                          nonstop both ways only
  price-drop / drop               fire on deals tagged price-drop
  new-low                         fire on deals tagged new-low

Examples: "<100", "ATH<80", "Thailand < 700 direct", "BKK<650 2027-03",
"price-drop Brazil", "new-low Europe". A rule needs a price or a change
trigger.

De-duplication: with an ``AlertLog`` each match is ``new``, ``improved``
(meaningfully cheaper than when last reported) or ``repeat``. Callers show
new/improved and suppress repeats.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable

from flight_deals.context import DealContext
from flight_deals.history import AlertLog
from flight_deals.models import Deal
from flight_deals.places import find_places
from flight_deals.timeframes import parse_when

TRIGGERS = ("below", "price-drop", "new-low")

_PRICE_RE = re.compile(r"(?:<|\bunder\b|\bbelow\b)\s*\$?\s*(\d+(?:\.\d+)?)\s*(?:usd)?", re.IGNORECASE)
_DROP_RE = re.compile(r"\b(?:price-drops?|price drops?|drops?)\b", re.IGNORECASE)
_NEW_LOW_RE = re.compile(r"\bnew[- ]lows?\b", re.IGNORECASE)
_DIRECT_RE = re.compile(r"\b(?:direct|nonstop|non-stop)\b", re.IGNORECASE)


def _months_between(start: date, end: date) -> frozenset[tuple[int, int]]:
    months = set()
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.add((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return frozenset(months)


@dataclass(frozen=True)
class AlertRule:
    spec: str
    max_price_usd: float | None = None
    destinations: frozenset[str] = frozenset()
    months: frozenset[tuple[int, int]] = frozenset()
    direct_only: bool = False
    trigger: str = "below"
    place_label: str = ""  # human scope, e.g. "Thailand"
    label: str = ""

    def __post_init__(self) -> None:
        if self.trigger not in TRIGGERS:
            raise ValueError(f"unknown alert trigger {self.trigger!r}")
        if self.trigger == "below" and self.max_price_usd is None:
            raise ValueError(f"alert {self.spec!r} needs a price (e.g. '<100') or a trigger (price-drop, new-low)")
        if self.max_price_usd is not None and self.max_price_usd <= 0:
            raise ValueError("alert price must be positive")
        if not self.label:
            object.__setattr__(self, "label", self._describe())

    @property
    def id(self) -> str:
        return " ".join(self.spec.lower().split())

    def _describe(self) -> str:
        parts = []
        if self.trigger != "below":
            parts.append(self.trigger)
        if self.place_label:
            parts.append(self.place_label)
        if self.max_price_usd is not None:
            parts.append(f"under {self.max_price_usd:g} USD")
        if self.direct_only:
            parts.append("direct")
        if self.months:
            ms = sorted(self.months)
            parts.append(f"departing {ms[0][0]}-{ms[0][1]:02d}" + (f"..{ms[-1][0]}-{ms[-1][1]:02d}" if len(ms) > 1 else ""))
        return " · ".join(parts)

    def matches(self, deal: Deal, price_usd: float, context: DealContext | None = None) -> bool:
        if self.destinations and deal.destination not in self.destinations:
            return False
        if self.months and (deal.departure_date.year, deal.departure_date.month) not in self.months:
            return False
        if self.direct_only and not deal.is_direct:
            return False
        if self.max_price_usd is not None and not price_usd < self.max_price_usd:
            return False
        if self.trigger != "below" and not (context and context.has(self.trigger)):
            return False
        return True


def global_rule(threshold_usd: float) -> AlertRule:
    return AlertRule(spec=f"<{threshold_usd:g}", max_price_usd=threshold_usd,
                     label=f"under {threshold_usd:g} USD")


def parse_alert_spec(spec: str, today: date) -> AlertRule:
    text = spec.strip()
    if not text:
        raise ValueError("empty alert spec")
    price = None
    if m := _PRICE_RE.search(text):
        price = float(m[1])
        text = text[: m.start()] + " " + text[m.end():]
    trigger = "below"
    if m := _NEW_LOW_RE.search(text):
        trigger = "new-low"
        text = text[: m.start()] + " " + text[m.end():]
    elif m := _DROP_RE.search(text):
        trigger = "price-drop"
        text = text[: m.start()] + " " + text[m.end():]
    direct = False
    if m := _DIRECT_RE.search(text):
        direct = True
        text = text[: m.start()] + " " + text[m.end():]

    codes: set[str] = set()
    place_labels: list[str] = []
    for start, end, match in reversed(find_places(text)):
        codes |= match.codes
        if match.kind != "everywhere":
            place_labels.insert(0, match.label)
        text = text[:start] + " " + text[end:]

    months: frozenset[tuple[int, int]] = frozenset()
    rest = " ".join(text.replace(":", " ").replace(",", " ").split())
    if rest:
        try:
            tf = parse_when(rest, today)
        except ValueError:
            raise ValueError(f"alert {spec!r}: don't understand {rest!r}") from None
        months = _months_between(tf.start, tf.end)

    return AlertRule(spec=spec.strip(), max_price_usd=price, destinations=frozenset(codes), months=months,
                     direct_only=direct, trigger=trigger, place_label=", ".join(place_labels))


@dataclass
class AlertMatch:
    rule: AlertRule
    deal: Deal
    price_usd: float
    status: str = "new"  # new | improved | repeat

    @property
    def is_fresh(self) -> bool:
        return self.status != "repeat"


@dataclass
class AlertReport:
    matches: list[AlertMatch] = field(default_factory=list)

    @property
    def fresh(self) -> list[AlertMatch]:
        return [m for m in self.matches if m.is_fresh]

    @property
    def repeats(self) -> list[AlertMatch]:
        return [m for m in self.matches if not m.is_fresh]

    def by_deal(self) -> list["DealAlert"]:
        """One entry per deal (a deal can match several rules), cheapest first."""
        grouped: dict[int, DealAlert] = {}
        for m in self.matches:
            entry = grouped.get(id(m.deal))
            if entry is None:
                grouped[id(m.deal)] = DealAlert(m.deal, m.price_usd, [m])
            else:
                entry.matches.append(m)
        return list(grouped.values())


@dataclass
class DealAlert:
    deal: Deal
    price_usd: float
    matches: list[AlertMatch]

    @property
    def status(self) -> str:
        """Freshest status across rules: improved > new > repeat."""
        statuses = {m.status for m in self.matches}
        for s in ("improved", "new"):
            if s in statuses:
                return s
        return "repeat"

    @property
    def is_fresh(self) -> bool:
        return self.status != "repeat"

    @property
    def rule_labels(self) -> list[str]:
        return [m.rule.label for m in self.matches]


def evaluate_alerts(
    rules: Iterable[AlertRule],
    deals: Iterable[Deal],
    price_usd: Callable[[Deal], float],
    contexts: dict[tuple, DealContext] | None = None,
    alert_log: AlertLog | None = None,
    today: date | None = None,
    record: bool = True,
) -> AlertReport:
    """Match every rule against every deal; classify and (optionally) record matches."""
    contexts = contexts or {}
    rules = list(rules)
    report = AlertReport()
    for deal in deals:
        usd = price_usd(deal)
        for rule in rules:
            if not rule.matches(deal, usd, contexts.get(deal.dedupe_key)):
                continue
            status = "new"
            if alert_log is not None and today is not None:
                status = alert_log.status(rule.id, deal, usd, today)
                if record and status != "repeat":
                    alert_log.record(rule.id, deal, usd, today)
            report.matches.append(AlertMatch(rule, deal, usd, status))
    report.matches.sort(key=lambda m: (m.price_usd, m.deal.departure_date, m.rule.id))
    return report
