"""Helpers adapters use to turn messy source data into ``Deal`` fields."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Mapping

_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₪": "ILS"}
_DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%d.%m.%Y", "%Y%m%d")
_PRICE_RE = re.compile(r"(?P<sym>[$€£₪])?\s*(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<code>[A-Za-z]{3})?")

# Minimal display names for common TLV routes; unknown codes fall back to the code.
AIRPORT_NAMES: dict[str, str] = {
    "ATH": "Athens",
    "LCA": "Larnaca",
    "PFO": "Paphos",
    "RHO": "Rhodes",
    "SKG": "Thessaloniki",
    "BUD": "Budapest",
    "PRG": "Prague",
    "VIE": "Vienna",
    "WAW": "Warsaw",
    "KRK": "Krakow",
    "OTP": "Bucharest",
    "SOF": "Sofia",
    "BER": "Berlin",
    "FCO": "Rome",
    "MXP": "Milan",
    "BCN": "Barcelona",
    "MAD": "Madrid",
    "LIS": "Lisbon",
    "CDG": "Paris",
    "AMS": "Amsterdam",
    "LHR": "London",
    "LTN": "London Luton",
    "TBS": "Tbilisi",
    "BUS": "Batumi",
    "DXB": "Dubai",
    "AUH": "Abu Dhabi",
    "BKK": "Bangkok",
    "JFK": "New York",
    "TLV": "Tel Aviv",
}
_NAME_TO_CODE = {name.lower(): code for code, name in AIRPORT_NAMES.items()}


def airport_name(code: str) -> str:
    return AIRPORT_NAMES.get(code.upper(), code.upper())


def code_for_city(name: str) -> str | None:
    """Map a free-text city name (as deal sites write it) to an IATA code."""
    return _NAME_TO_CODE.get(name.strip().lower())


def parse_date(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = value.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognized date: {value!r}")


def parse_price(text: str | float | int, default_currency: str = "USD") -> tuple[float, str]:
    """Parse '$89', '€1,049.50', '320 ILS', or a bare number into (amount, currency)."""
    if isinstance(text, (int, float)):
        return float(text), default_currency.upper()
    match = _PRICE_RE.search(text)
    if not match:
        raise ValueError(f"no price in {text!r}")
    amount = float(match.group("num").replace(",", ""))
    if match.group("sym"):
        currency = _CURRENCY_SYMBOLS[match.group("sym")]
    elif match.group("code"):
        currency = match.group("code").upper()
    else:
        currency = default_currency.upper()
    return amount, currency


def convert(amount: float, from_ccy: str, to_ccy: str, fx_per_usd: Mapping[str, float]) -> float:
    """Convert via USD using a units-per-USD table."""
    from_ccy, to_ccy = from_ccy.upper(), to_ccy.upper()
    if from_ccy == to_ccy:
        return amount
    try:
        usd = amount / fx_per_usd[from_ccy]
        return usd * fx_per_usd[to_ccy]
    except KeyError as exc:
        raise ValueError(f"no FX rate for {exc.args[0]}") from None
