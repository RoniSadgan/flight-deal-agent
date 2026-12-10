"""Flexible queries: free text and CLI flags -> one normalized search plan.

Both entry points fill the same ``TripQuery``. ``plan()`` turns it into the
``SearchQuery`` adapters see, an optional ``DealFilter``, alert rules and
display options, so every way of asking runs the same pipeline.

Free-text examples (all optional, any order):

  "everywhere"                               open discovery (the default)
  "Thailand 2027"                            country + year
  "Brazil in May 2027 for 10-14 nights"      country + month + nights
  "Europe mar-may 2027 weekend direct"       region + month range + trip style
  "ATH next 2 months under $120"             airport + relative window + price cap
  "Thailand summer 2027 alert under 650"     scoped alert
  "depart 2027-03-01..2027-03-15 back by 2027-03-25"
  "cheapest month for Bangkok 2027"          month summary

Words the parser doesn't understand are reported as warnings, not errors.
"Days" means the same as nights here: return date minus departure date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, fields, replace
from datetime import date, timedelta

from flight_deals.alerts import AlertRule, global_rule, parse_alert_spec
from flight_deals.config import Settings
from flight_deals.context import ALL_TAGS
from flight_deals.filters import DealFilter
from flight_deals.models import SearchQuery
from flight_deals.normalize import convert, parse_price
from flight_deals.periods import GROUP_MODES, auto_group
from flight_deals.places import find_places, resolve_place
from flight_deals.timeframes import MONTH_RE, Timeframe, parse_when

ISO = r"\d{4}-\d{2}-\d{2}"
_MONEY = (r"([$€£₪])?\s*(\d+(?:[.,]\d+)?)\s*(shekels?|dollars?|euros?|usd|eur|ils|gbp|nis)?"
          r"(?!\s*(?:stops?|nights?|days?|weeks?|months?|hours?|h\b|min))")
_CCY_WORDS = {"nis": "ILS", "shekel": "ILS", "shekels": "ILS", "dollar": "USD", "dollars": "USD",
              "euro": "EUR", "euros": "EUR"}

STOPWORDS = frozenset("""
a an the to in for of on at from and with me show find get flights flight trip trips cheap cheapest
deal deals round return roundtrip ticket tickets fares fare price prices any time please i want go
going fly flying between during somewhere vacation holiday holidays break around about best
""".split())


@dataclass
class TripQuery:
    """User intent, before resolution. ``None``/empty means 'not specified'."""

    origin: str | None = None
    destinations: list[str] = field(default_factory=list)  # place terms; empty = everywhere
    exclude: list[str] = field(default_factory=list)  # place terms to hide from results
    when: str | None = None
    depart_from: date | None = None
    depart_to: date | None = None
    return_from: date | None = None
    return_to: date | None = None
    min_nights: int | None = None
    max_nights: int | None = None
    max_price: float | None = None
    price_currency: str | None = None  # currency max_price was given in; None = display currency
    direct_only: bool = False
    max_stops: int | None = None
    max_layover_minutes: int | None = None
    group_by: str | None = None
    alert_specs: list[str] = field(default_factory=list)
    scoped_alert_under: float | None = None  # "alert under 650" inside a query: scoped to it
    tags: list[str] = field(default_factory=list)
    unrecognized: list[str] = field(default_factory=list)

    def merged(self, override: "TripQuery") -> "TripQuery":
        """Fields set on ``override`` win; list fields are combined."""
        out = replace(self)
        for f in fields(self):
            value = getattr(override, f.name)
            if isinstance(value, list):
                setattr(out, f.name, list(dict.fromkeys(getattr(self, f.name) + value)))
            elif isinstance(value, bool):
                setattr(out, f.name, getattr(self, f.name) or value)
            elif value is not None:
                setattr(out, f.name, value)
        return out


# --------------------------------------------------------------------------
# Free-text parsing
# --------------------------------------------------------------------------


class _Text:
    """Lower-cased text whose matched spans get blanked out as they're consumed."""

    def __init__(self, raw: str):
        self.raw = raw
        self.text = " " + raw.lower().replace("–", "-").replace("—", "-") + " "

    def take(self, pattern: str):
        m = re.search(pattern, self.text)
        if m:
            self.text = self.text[: m.start()] + " " * (m.end() - m.start()) + self.text[m.end():]
        return m

    def take_all(self, pattern: str):
        out = []
        while m := self.take(pattern):
            out.append(m)
        return out


def _money(sym, amount, word) -> tuple[float, str | None]:
    value = float(amount.replace(",", "."))
    if sym:
        return value, parse_price(sym + "1")[1]
    if word:
        w = word.lower()
        return value, _CCY_WORDS.get(w, w.upper())
    return value, None


def parse_query(text: str) -> TripQuery:
    """Parse free text into a TripQuery. Never raises on unknown words."""
    q = TripQuery()
    t = _Text(text)

    # Explicit dates first so their digits aren't read as prices or nights.
    if m := t.take(rf"\b(?:depart(?:ing|ure)?|leav(?:e|ing)|out(?:bound)?)\s+(?:between\s+)?({ISO})\s*(?:\.\.|to|and|-)\s*({ISO})"):
        q.depart_from, q.depart_to = date.fromisoformat(m[1]), date.fromisoformat(m[2])
    if m := t.take(rf"\b(?:return(?:ing)?|back|inbound)\s+(?:between\s+)?({ISO})\s*(?:\.\.|to|and|-)\s*({ISO})"):
        q.return_from, q.return_to = date.fromisoformat(m[1]), date.fromisoformat(m[2])
    if m := t.take(rf"\b(?:back|return(?:ing)?|home)\s+by\s+({ISO})"):
        q.return_to = date.fromisoformat(m[1])
    if m := t.take(rf"\b(?:leave|leaving|depart(?:ing)?)\s+(?:after|from)\s+({ISO})"):
        q.depart_from = date.fromisoformat(m[1])
    if m := t.take(rf"\b(?:leave|leaving|depart(?:ing)?)\s+(?:before|by)\s+({ISO})"):
        q.depart_to = date.fromisoformat(m[1])
    if m := t.take(rf"({ISO})\s*(?:\.\.|to|-|until)\s*({ISO})"):
        q.when = f"{m[1]}..{m[2]}"

    # Relative windows before "N days" is read as trip length.
    if m := t.take(r"\b(?:next|coming)\s+\d+\s+(?:days?|weeks?|months?)\b"):
        q.when = q.when or m[0].strip()
    if m := t.take(r"\b(?:next|this)\s+(?:month|year)\b"):
        q.when = q.when or m[0].strip()

    # Stops and layovers (before prices, so 'max 1 stop' is not read as a price).
    if t.take(r"\b(?:direct(?:\s+only)?|non-?stop|no\s+(?:stops|layovers|connections))\b"):
        q.direct_only = True
    if m := t.take(r"\b(?:max(?:imum)?\s+|at\s+most\s+|up\s+to\s+)?(\d)\s+stops?\b"):
        q.max_stops = int(m[1])
    if m := t.take(r"\blayovers?\s+(?:under|below|max|up\s+to|<)\s*(\d+(?:\.\d+)?)\s*(h|hours?|m|min(?:utes?)?)\b"):
        value = float(m[1])
        q.max_layover_minutes = int(value * 60 if m[2].startswith("h") else value)

    # Alerts ("alert (me) (if/when) under 650") before plain price caps.
    if m := t.take(rf"\balert(?:\s+me)?(?:\s+(?:if|when))?(?:\s+(?:it'?s|its|fares?\s+(?:are|go)))?\s+(?:under|below|<)\s*{_MONEY}"):
        q.scoped_alert_under = _money(m[1], m[2], m[3])[0]
    if m := t.take(rf"(?:\bunder\b|\bbelow\b|\bmax(?:imum)?\b|\bbudget(?:\s+of)?\b|\bup\s+to\b|\bless\s+than\b|<)\s*{_MONEY}"):
        q.max_price, q.price_currency = _money(m[1], m[2], m[3])

    # Trip length.
    if m := t.take(r"\b(\d+)\s*(?:-|to|\.\.)\s*(\d+)\s*(?:nights?|days?)\b"):
        q.min_nights, q.max_nights = int(m[1]), int(m[2])
    elif m := t.take(r"\b(\d+)\s*(?:-|to)\s*(\d+)\s*weeks?\b"):
        q.min_nights, q.max_nights = int(m[1]) * 7 - 1, int(m[2]) * 7 + 1
    elif m := t.take(r"\b(?:min(?:imum)?|at\s+least)\s+(\d+)\s*(?:nights?|days?)\b"):
        q.min_nights = int(m[1])
    elif m := t.take(r"\b(\d+)\+\s*(?:nights?|days?)\b"):
        q.min_nights = int(m[1])
    elif m := t.take(r"\b(\d+)\s*(?:nights?|days?)\b"):
        q.min_nights = q.max_nights = int(m[1])
    elif t.take(r"\blong\s+weekend\b"):
        q.min_nights, q.max_nights = 3, 4
    elif t.take(r"\bweekend\b"):
        q.min_nights, q.max_nights = 2, 3
    elif m := t.take(r"\b(a|one|1|two|2|three|3)\s+weeks?\b"):
        n = {"a": 1, "one": 1, "1": 1, "two": 2, "2": 2, "three": 3, "3": 3}[m[1]]
        q.min_nights, q.max_nights = n * 7 - 1, n * 7 + 1
    if m := t.take(r"\b(?:max(?:imum)?|at\s+most|up\s+to)\s+(\d+)\s*(?:nights?|days?)\b"):
        q.max_nights = int(m[1])

    # Grouping / comparison intent.
    if t.take(r"\b(?:cheapest|best|which)\s+months?\b|\bby\s+months?\b|\bper\s+month\b|\bmonth\s+by\s+month\b"):
        q.group_by = "month"
    elif t.take(r"\b(?:cheapest|best|which)\s+weeks?\b|\bby\s+weeks?\b|\bper\s+week\b"):
        q.group_by = "week"
    elif t.take(r"\bby\s+destination\b|\bper\s+destination\b|\bwhere\s+(?:can|to|should)\b"):
        q.group_by = "destination"

    # Tag requests: "only price drops", "great value".
    for tag, pattern in (("price-drop", r"\bprice[\s-]drops?\b"), ("new-low", r"\bnew\s+lows?\b"),
                         ("great-value", r"\bgreat\s+value\b"), ("bag-included", r"\bwith\s+(?:a\s+)?bags?(?:\s+included)?\b|\bbags?\s+included\b")):
        if t.take(pattern):
            q.tags.append(tag)

    # Timeframes (first one wins; extra ones are reported).
    when_patterns = [
        rf"\b(?:{MONTH_RE})\s*(?:-|to|through|until)\s*(?:{MONTH_RE})(?:\s+20\d{{2}})?\b",
        r"\b(?:spring|summer|autumn|fall|winter)(?:\s+20\d{2})?\b",
        rf"\b(?:{MONTH_RE})\s+20\d{{2}}\b",
        r"\b20\d{2}-\d{2}\b",
        r"\b\d{1,2}/20\d{2}\b",
        r"\bin\s+may\b",
        rf"\b(?:{'|'.join(n for n in MONTH_RE.split('|') if n != 'may')})\b",
        r"\b20\d{2}\b",
    ]
    for pattern in when_patterns:
        for m in t.take_all(pattern):
            phrase = re.sub(r"^in\s+", "", m[0].strip())
            if q.when is None:
                q.when = phrase
            else:
                q.unrecognized.append(phrase)

    # Origin ("from TLV", "from tel aviv") then destinations.
    remaining = t.text
    for start, end, match in find_places(_restore_case(t.raw, remaining)):
        before = remaining[max(0, start - 6):start]
        if re.search(r"\bfrom\s+$", before) and match.kind in ("airport", "city") and len(match.codes) == 1:
            q.origin = next(iter(match.codes))
        elif match.kind == "everywhere":
            q.destinations = []
        else:
            q.destinations.append(match.label if match.kind != "airport" else next(iter(match.codes)))
        remaining = remaining[:start] + " " * (end - start) + remaining[end:]
    if m := re.search(r"\bfrom\s+([a-z]{3})\b", remaining):
        q.unrecognized.append(f"from {m[1]}")
        remaining = remaining[: m.start()] + " " * (m.end() - m.start()) + remaining[m.end():]

    for word in re.findall(r"[^\s,.;:!?()]+", remaining):
        if word not in STOPWORDS and not re.fullmatch(r"[-–/&+]+", word):
            q.unrecognized.append(word)
    q.destinations = list(dict.fromkeys(q.destinations))
    return q


def _restore_case(raw: str, blanked_lower: str) -> str:
    """Original-case text with consumed spans blanked (keeps upper-case IATA codes findable)."""
    padded = " " + raw.replace("–", "-").replace("—", "-") + " "
    return "".join(c if b != " " or c == " " else " " for c, b in zip(padded, blanked_lower))


# --------------------------------------------------------------------------
# Planning: TripQuery -> SearchQuery + filter + alerts
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SearchPlan:
    query: SearchQuery
    deal_filter: DealFilter | None
    alert_rules: tuple[AlertRule, ...]
    group_by: str | None
    require_tags: frozenset[str]
    destination_label: str
    timeframe_label: str
    warnings: tuple[str, ...] = ()

    @property
    def filter_text(self) -> str:
        f = self.deal_filter
        if f is None:
            return "none"
        parts = []
        if f.max_price is not None:
            parts.append(f"price under {f.max_price:g} {self.query.currency}")
        if f.direct_only:
            parts.append("direct only")
        elif f.max_stops is not None:
            parts.append(f"max {f.max_stops} stop{'s' if f.max_stops != 1 else ''}")
        if f.max_layover_minutes is not None:
            parts.append(f"layovers <= {f.max_layover_minutes} min")
        if f.exclude_destinations:
            parts.append("excluding " + ", ".join(sorted(f.exclude_destinations)))
        return ", ".join(parts) or "none"

    @property
    def description(self) -> str:
        q = self.query
        parts = [
            f"{q.origin} → {self.destination_label}",
            f"depart {q.earliest_departure} → {q.latest_departure} ({self.timeframe_label})",
            f"{q.min_trip_days}-{q.max_trip_days} nights",
        ]
        if q.earliest_return or q.latest_return:
            parts.append(f"return {q.earliest_return or '…'} → {q.latest_return or '…'}")
        f = self.deal_filter
        if f is not None:
            if f.direct_only:
                parts.append("direct only")
            elif f.max_stops is not None:
                parts.append(f"max {f.max_stops} stop{'s' if f.max_stops != 1 else ''}")
            if f.max_layover_minutes is not None:
                parts.append(f"layovers ≤ {f.max_layover_minutes} min")
            if f.max_price is not None:
                parts.append(f"under {f.max_price:g} {q.currency}")
        if self.require_tags:
            parts.append("tags: " + ", ".join(sorted(self.require_tags)))
        return " · ".join(parts)


def resolve_destinations(terms: list[str], origin: str) -> tuple[frozenset[str], str]:
    """Place terms -> (codes, label). Raises on unknown places. Empty -> everywhere."""
    codes: set[str] = set()
    labels: list[str] = []
    for term in terms:
        match = resolve_place(term)
        if match is None:
            raise ValueError(f"unknown destination {term!r} (try a country, city, region or IATA code)")
        if match.kind == "everywhere":
            return frozenset(), "everywhere"
        codes |= match.codes
        labels.append(match.label if match.kind != "airport" else f"{match.label} ({next(iter(match.codes))})")
    codes.discard(origin)
    if terms and not codes:
        raise ValueError(f"no destinations left after removing the origin {origin}")
    if not codes:
        return frozenset(), "everywhere"
    label = ", ".join(labels)
    if len(codes) > 1 and not all(c in label for c in codes):
        listed = ", ".join(sorted(codes)) if len(codes) <= 6 else f"{len(codes)} airports"
        label += f" [{listed}]"
    return frozenset(codes), label


def plan(tq: TripQuery, settings: Settings, today: date | None = None) -> SearchPlan:
    today = today or date.today()
    warnings = [f"ignored: {w!r}" for w in tq.unrecognized]
    origin = (tq.origin or settings.origin).upper()
    dest_codes, dest_label = resolve_destinations(tq.destinations, origin)

    if tq.when:
        tf = parse_when(tq.when, today)
    else:
        default = settings.build_query(today)
        tf = Timeframe(default.earliest_departure, default.latest_departure, f"next {settings.horizon_days} days")
    start, end = tq.depart_from or tf.start, tq.depart_to or tf.end
    earliest_allowed = today + timedelta(days=settings.start_offset_days)
    if end < earliest_allowed:
        raise ValueError(f"departure window {start} → {end} is already in the past")
    if start < earliest_allowed:
        start = earliest_allowed
    if start > end:
        raise ValueError(f"departure window {start} → {end} is empty")

    lo = tq.min_nights if tq.min_nights is not None else settings.min_trip_days
    hi = tq.max_nights if tq.max_nights is not None else settings.max_trip_days
    if lo > hi:
        if tq.max_nights is None:
            hi = lo
        elif tq.min_nights is None:
            lo = hi
        else:
            raise ValueError(f"min nights {lo} is more than max nights {hi}")

    query = SearchQuery(
        origin=origin,
        earliest_departure=start,
        latest_departure=end,
        min_trip_days=lo,
        max_trip_days=hi,
        currency=settings.currency,
        destinations=dest_codes,
        earliest_return=tq.return_from,
        latest_return=tq.return_to,
        as_of=today,
    )

    max_price = tq.max_price
    if max_price is not None and tq.price_currency and tq.price_currency != settings.currency:
        max_price = round(convert(max_price, tq.price_currency, settings.currency, settings.fx_per_usd), 2)
    excluded: set[str] = set()
    for term in tq.exclude:
        match = resolve_place(term)
        if match is None or match.kind == "everywhere":
            raise ValueError(f"unknown place to exclude: {term!r}")
        excluded |= match.codes
    filter_kwargs = dict(max_price=max_price, direct_only=tq.direct_only, max_stops=tq.max_stops,
                         max_layover_minutes=tq.max_layover_minutes, exclude_destinations=frozenset(excluded))
    active = any(v not in (None, False, frozenset()) for v in filter_kwargs.values())
    deal_filter = DealFilter(**filter_kwargs) if active else None

    rules: list[AlertRule] = []
    if settings.alert_under_usd is not None:
        rules.append(global_rule(settings.alert_under_usd))
    for spec in tq.alert_specs:
        rules.append(parse_alert_spec(spec, today))
    if tq.scoped_alert_under is not None:
        rules.append(AlertRule(
            spec=f"{dest_label}<{tq.scoped_alert_under:g}",
            max_price_usd=tq.scoped_alert_under,
            destinations=dest_codes,
            place_label="" if not dest_codes else dest_label.split(" [")[0],
        ))

    group_by = tq.group_by
    if group_by in (None, "auto"):
        group_by = auto_group(start, end)
    elif group_by == "none":
        group_by = None
    elif group_by not in GROUP_MODES:
        raise ValueError(f"group by must be one of auto, none, {', '.join(GROUP_MODES)}")

    unknown_tags = [t for t in tq.tags if t not in ALL_TAGS]
    if unknown_tags:
        raise ValueError(f"unknown tag(s) {unknown_tags}; known: {', '.join(ALL_TAGS)}")

    return SearchPlan(
        query=query,
        deal_filter=deal_filter,
        alert_rules=tuple(rules),
        group_by=group_by,
        require_tags=frozenset(tq.tags),
        destination_label=dest_label,
        timeframe_label=tf.label if not (tq.depart_from or tq.depart_to) else "custom",
        warnings=tuple(warnings),
    )
