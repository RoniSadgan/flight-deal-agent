"""Helpers adapters use to turn messy source data into ``Deal`` fields."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Mapping

from flight_deals.models import Baggage, NotRoundTripError

_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₪": "ILS"}
_DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%d.%m.%Y", "%Y%m%d")
_TIME_RE = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2})(?:\s*\+(?P<plus>\d))?$")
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
    "IST": "Istanbul",
    "MUC": "Munich",
    "ZRH": "Zurich",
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


def parse_datetime(value: str | datetime | None) -> datetime | None:
    """Parse an ISO-8601 local datetime; None/empty passes through as None."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.strip())


def parse_time_on(day: date, text: str) -> datetime:
    """Parse '06:10' or '01:20+1' (next day) into a datetime on/after ``day``."""
    match = _TIME_RE.match(text.strip())
    if not match:
        raise ValueError(f"unrecognized time: {text!r}")
    hour, minute = int(match["h"]), int(match["m"])
    if hour > 23 or minute > 59:
        raise ValueError(f"time out of range: {text!r}")
    base = datetime(day.year, day.month, day.day, hour, minute)
    return base + timedelta(days=int(match["plus"] or 0))


def round_trip_total(
    outbound: tuple[float, str] | None,
    inbound: tuple[float, str] | None,
) -> tuple[float, str]:
    """Combine two one-way leg fares into a validated round-trip total.

    Each leg is ``(amount, currency)``. A missing leg means the fare is
    one-way and cannot be shown as a round trip.
    """
    if outbound is None or inbound is None:
        raise NotRoundTripError("fare covers only one direction")
    (out_amt, out_ccy), (in_amt, in_ccy) = outbound, inbound
    if out_ccy.upper() != in_ccy.upper():
        raise ValueError(f"leg currencies differ: {out_ccy} vs {in_ccy}")
    if out_amt <= 0 or in_amt <= 0:
        raise ValueError("leg fares must be positive")
    return round(out_amt + in_amt, 2), out_ccy.upper()


_BAGGAGE_PHRASES = (
    (Baggage.CHECKED_BAG, ("checked bag", "hold bag", "checked luggage", "23kg", "20kg")),
    (Baggage.CABIN_BAG, ("cabin bag", "trolley", "carry-on", "carry on", "hand luggage")),
    (Baggage.PERSONAL_ITEM, ("personal item", "small bag only", "underseat", "under-seat")),
)


def parse_baggage(text: str | None) -> Baggage:
    """Map free text like 'cabin bag included' to the most generous allowance mentioned."""
    lowered = (text or "").lower()
    for baggage, phrases in _BAGGAGE_PHRASES:
        if any(p in lowered for p in phrases):
            return baggage
    return Baggage.UNKNOWN
