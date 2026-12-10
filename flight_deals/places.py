"""Destination geography: airport codes, cities, countries and regions.

Lets a search say "Thailand", "Brazil", "Europe", "London" or "ATH" and get
a set of airport codes. Only places listed here can be searched; unknown
names are reported instead of being silently ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Airport:
    code: str
    city: str
    country: str
    region: str


_RAW = [
    # code, city, country, region
    ("TLV", "Tel Aviv", "Israel", "Middle East"),
    ("ATH", "Athens", "Greece", "Europe"),
    ("RHO", "Rhodes", "Greece", "Europe"),
    ("SKG", "Thessaloniki", "Greece", "Europe"),
    ("LCA", "Larnaca", "Cyprus", "Europe"),
    ("PFO", "Paphos", "Cyprus", "Europe"),
    ("BUD", "Budapest", "Hungary", "Europe"),
    ("PRG", "Prague", "Czech Republic", "Europe"),
    ("VIE", "Vienna", "Austria", "Europe"),
    ("WAW", "Warsaw", "Poland", "Europe"),
    ("KRK", "Krakow", "Poland", "Europe"),
    ("OTP", "Bucharest", "Romania", "Europe"),
    ("SOF", "Sofia", "Bulgaria", "Europe"),
    ("BER", "Berlin", "Germany", "Europe"),
    ("MUC", "Munich", "Germany", "Europe"),
    ("FCO", "Rome", "Italy", "Europe"),
    ("MXP", "Milan", "Italy", "Europe"),
    ("BCN", "Barcelona", "Spain", "Europe"),
    ("MAD", "Madrid", "Spain", "Europe"),
    ("LIS", "Lisbon", "Portugal", "Europe"),
    ("CDG", "Paris", "France", "Europe"),
    ("AMS", "Amsterdam", "Netherlands", "Europe"),
    ("LHR", "London", "United Kingdom", "Europe"),
    ("LTN", "London", "United Kingdom", "Europe"),
    ("ZRH", "Zurich", "Switzerland", "Europe"),
    ("IST", "Istanbul", "Turkey", "Europe"),
    ("TBS", "Tbilisi", "Georgia", "Asia"),
    ("BUS", "Batumi", "Georgia", "Asia"),
    ("DXB", "Dubai", "United Arab Emirates", "Middle East"),
    ("AUH", "Abu Dhabi", "United Arab Emirates", "Middle East"),
    ("BKK", "Bangkok", "Thailand", "Asia"),
    ("HKT", "Phuket", "Thailand", "Asia"),
    ("CNX", "Chiang Mai", "Thailand", "Asia"),
    ("JFK", "New York", "United States", "North America"),
    ("GRU", "Sao Paulo", "Brazil", "South America"),
    ("GIG", "Rio de Janeiro", "Brazil", "South America"),
]

AIRPORTS: dict[str, Airport] = {row[0]: Airport(*row) for row in _RAW}

# Display names that differ from the city (several airports in one city).
_DISPLAY_OVERRIDES = {"LTN": "London Luton"}

COUNTRY_ALIASES = {
    "uk": "United Kingdom",
    "britain": "United Kingdom",
    "great britain": "United Kingdom",
    "england": "United Kingdom",
    "usa": "United States",
    "united states of america": "United States",
    "america": "United States",
    "uae": "United Arab Emirates",
    "emirates": "United Arab Emirates",
    "czechia": "Czech Republic",
    "holland": "Netherlands",
    "turkiye": "Turkey",
    "brasil": "Brazil",
}

REGION_ALIASES = {
    "europe": {"Europe"},
    "asia": {"Asia"},
    "southeast asia": {"Asia"},
    "far east": {"Asia"},
    "middle east": {"Middle East"},
    "gulf": {"Middle East"},
    "south america": {"South America"},
    "latin america": {"South America"},
    "north america": {"North America"},
    "americas": {"North America", "South America"},
}

CITY_ALIASES = {"rio": "Rio de Janeiro", "são paulo": "Sao Paulo", "nyc": "New York", "cracow": "Krakow"}

EVERYWHERE_WORDS = frozenset({"everywhere", "anywhere", "any destination", "all destinations"})


@dataclass(frozen=True)
class PlaceMatch:
    label: str  # e.g. "Thailand"
    kind: str  # airport | city | country | region | everywhere
    codes: frozenset[str]  # empty for "everywhere"


def display_name(code: str) -> str:
    code = code.upper()
    if code in _DISPLAY_OVERRIDES:
        return _DISPLAY_OVERRIDES[code]
    airport = AIRPORTS.get(code)
    return airport.city if airport else code


def _index() -> dict[str, PlaceMatch]:
    idx: dict[str, PlaceMatch] = {}
    by_city: dict[str, set[str]] = {}
    by_country: dict[str, set[str]] = {}
    by_region: dict[str, set[str]] = {}
    for a in AIRPORTS.values():
        by_city.setdefault(a.city, set()).add(a.code)
        by_country.setdefault(a.country, set()).add(a.code)
        by_region.setdefault(a.region, set()).add(a.code)
    for region_alias, regions in REGION_ALIASES.items():
        codes = set().union(*(by_region.get(r, set()) for r in regions))
        label = " & ".join(sorted(regions)) if len(regions) > 1 else next(iter(regions))
        idx[region_alias] = PlaceMatch(label, "region", frozenset(codes))
    for country, codes in by_country.items():
        idx[country.lower()] = PlaceMatch(country, "country", frozenset(codes))
    for alias, country in COUNTRY_ALIASES.items():
        idx[alias] = idx[country.lower()]
    for city, codes in by_city.items():
        idx[city.lower()] = PlaceMatch(city, "city", frozenset(codes))
    for alias, city in CITY_ALIASES.items():
        idx[alias] = idx[city.lower()]
    for name, code in ((v.lower(), k) for k, v in _DISPLAY_OVERRIDES.items()):
        idx[name] = PlaceMatch(_DISPLAY_OVERRIDES[code], "airport", frozenset({code}))
    for word in EVERYWHERE_WORDS:
        idx[word] = PlaceMatch("everywhere", "everywhere", frozenset())
    return idx


_INDEX = _index()
# Longest names first so "south america" beats "america" and "london luton" beats "london".
_NAMES_BY_LENGTH = sorted(_INDEX, key=len, reverse=True)
_NAME_RE = re.compile(
    r"(?<![\w])(" + "|".join(re.escape(n) for n in _NAMES_BY_LENGTH) + r")(?![\w])", re.IGNORECASE
)


def resolve_place(term: str) -> PlaceMatch | None:
    """Resolve one place term: IATA code, city, country, region or 'everywhere'."""
    t = " ".join(term.strip().lower().split())
    if not t:
        return None
    if t in _INDEX:
        return _INDEX[t]
    code = t.upper()
    if len(code) == 3 and code in AIRPORTS:
        return PlaceMatch(display_name(code), "airport", frozenset({code}))
    return None


def find_places(text: str) -> list[tuple[int, int, PlaceMatch]]:
    """Find place names in free text (longest match wins). Returns (start, end, match)."""
    found = []
    for m in _NAME_RE.finditer(text):
        found.append((m.start(), m.end(), _INDEX[m.group(1).lower()]))
    # Bare upper-case IATA codes (e.g. "ATH", "BKK") written in the text.
    for m in re.finditer(r"(?<![\w])([A-Z]{3})(?![\w])", text):
        if m.group(1) in AIRPORTS and not any(s <= m.start() < e for s, e, _ in found):
            found.append((m.start(), m.end(), PlaceMatch(display_name(m.group(1)), "airport",
                                                         frozenset({m.group(1)}))))
    return sorted(found, key=lambda f: f[0])
