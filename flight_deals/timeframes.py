"""Parse flexible timeframes into a departure window.

Supported forms (case-insensitive):

  2027                       whole year
  2027-03, 03/2027           one month
  march 2027, mar 2027       one month
  march                      next upcoming March
  mar-may 2027, march to may one or more months (wraps over New Year: nov-feb 2027)
  summer 2027, winter        seasons (winter YYYY = Dec YYYY to Feb YYYY+1)
  next 3 months, next 30 days, next 2 weeks, next month, this month
  2027-03-01..2027-03-20     explicit date range (also "to" or " - ")

The window bounds the DEPARTURE date. Returns are governed by trip length
and an optional separate return window.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS = {
    name: i
    for i in range(1, 13)
    for name in (calendar.month_name[i].lower(), calendar.month_abbr[i].lower())
}
MONTHS["sept"] = 9
MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))

SEASONS = {"spring": (3, 5), "summer": (6, 8), "autumn": (9, 11), "fall": (9, 11), "winter": (12, 2)}

ISO_DATE = r"\d{4}-\d{2}-\d{2}"


@dataclass(frozen=True)
class Timeframe:
    start: date
    end: date
    label: str

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"timeframe {self.label!r} ends before it starts")

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def _month_span(y1: int, m1: int, y2: int, m2: int, label: str) -> Timeframe:
    return Timeframe(date(y1, m1, 1), month_end(y2, m2), label)


def _next_year_for_month(month: int, today: date) -> int:
    return today.year if month >= today.month else today.year + 1


def _label_month(y: int, m: int) -> str:
    return f"{calendar.month_abbr[m]} {y}"


def parse_when(text: str, today: date) -> Timeframe:
    t = " ".join(text.strip().lower().replace("–", "-").split())
    if not t:
        raise ValueError("empty timeframe")

    m = re.fullmatch(rf"({ISO_DATE})\s*(?:\.\.|to|-|until)\s*({ISO_DATE})", t)
    if m:
        a, b = date.fromisoformat(m[1]), date.fromisoformat(m[2])
        return Timeframe(a, b, f"{a}–{b}")

    if re.fullmatch(ISO_DATE, t):
        d = date.fromisoformat(t)
        return Timeframe(d, d, t)

    m = re.fullmatch(r"(20\d{2})", t)
    if m:
        y = int(m[1])
        return Timeframe(date(y, 1, 1), date(y, 12, 31), str(y))

    m = re.fullmatch(r"(20\d{2})-(\d{1,2})", t) or re.fullmatch(r"(\d{1,2})/(20\d{2})", t)
    if m:
        a, b = int(m[1]), int(m[2])
        y, mo = (a, b) if a > 12 else (b, a)
        if not 1 <= mo <= 12:
            raise ValueError(f"bad month in {text!r}")
        return _month_span(y, mo, y, mo, _label_month(y, mo))

    m = re.fullmatch(rf"({MONTH_RE})\s*(?:-|to|through|until)\s*({MONTH_RE})(?:\s+(20\d{{2}}))?", t)
    if m:
        m1, m2 = MONTHS[m[1]], MONTHS[m[2]]
        if m[3]:
            y2 = int(m[3])
            y1 = y2 if m1 <= m2 else y2 - 1
        else:
            y1 = _next_year_for_month(m1, today)
            y2 = y1 if m1 <= m2 else y1 + 1
        return _month_span(y1, m1, y2, m2, f"{_label_month(y1, m1)}–{_label_month(y2, m2)}")

    m = re.fullmatch(rf"({MONTH_RE})(?:\s+(20\d{{2}}))?", t)
    if m:
        mo = MONTHS[m[1]]
        y = int(m[2]) if m[2] else _next_year_for_month(mo, today)
        return _month_span(y, mo, y, mo, _label_month(y, mo))

    m = re.fullmatch(r"(spring|summer|autumn|fall|winter)(?:\s+(20\d{2}))?", t)
    if m:
        m1, m2 = SEASONS[m[1]]
        if m[2]:
            y1 = int(m[2])
        else:
            y1 = today.year
            if month_end(y1 + (1 if m1 > m2 else 0), m2) < today:
                y1 += 1
        y2 = y1 + 1 if m1 > m2 else y1
        return _month_span(y1, m1, y2, m2, f"{m[1]} {y1}")

    m = re.fullmatch(r"(?:next|coming)\s+(\d+)\s+(day|week|month)s?", t)
    if m:
        n, unit = int(m[1]), m[2]
        end = (
            today + timedelta(days=n) if unit == "day"
            else today + timedelta(weeks=n) if unit == "week"
            else _add_months(today, n)
        )
        return Timeframe(today, end, f"next {n} {unit}{'s' if n != 1 else ''}")

    if t in ("this month",):
        return Timeframe(today, month_end(today.year, today.month), "this month")
    if t in ("next month",):
        nxt = _add_months(today.replace(day=1), 1)
        return _month_span(nxt.year, nxt.month, nxt.year, nxt.month, _label_month(nxt.year, nxt.month))
    if t in ("next year",):
        y = today.year + 1
        return Timeframe(date(y, 1, 1), date(y, 12, 31), str(y))

    raise ValueError(f"unrecognized timeframe: {text!r}")


def parse_nights(text: str) -> tuple[int, int]:
    """'7-14' -> (7, 14); '5' -> (5, 5)."""
    m = re.fullmatch(r"\s*(\d+)\s*(?:-|to|–|\.\.)\s*(\d+)\s*", text) or re.fullmatch(r"\s*(\d+)\s*", text)
    if not m:
        raise ValueError(f"unrecognized nights range: {text!r}")
    lo = int(m[1])
    hi = int(m[2]) if m.lastindex and m.lastindex >= 2 else lo
    if lo > hi:
        raise ValueError(f"nights range {text!r} is inverted")
    return lo, hi
