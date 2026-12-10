from datetime import date, datetime

import pytest

from flight_deals.config import DEFAULT_FX_PER_USD
from flight_deals.normalize import airport_name, code_for_city, convert, parse_date, parse_price


@pytest.mark.parametrize(
    "text",
    ["2027-01-05", "2027-01-05T00:00:00", "05/01/2027", "05.01.2027", "20270105",
     date(2027, 1, 5), datetime(2027, 1, 5, 13, 30)],
)
def test_parse_date_formats(text):
    assert parse_date(text) == date(2027, 1, 5)


def test_parse_date_rejects_garbage():
    with pytest.raises(ValueError):
        parse_date("next week")


@pytest.mark.parametrize(
    "text, expected",
    [
        ("$89", (89.0, "USD")),
        ("€1,049.50", (1049.5, "EUR")),
        ("£25", (25.0, "GBP")),
        ("₪399", (399.0, "ILS")),
        ("320 ILS", (320.0, "ILS")),
        ("from 99", (99.0, "USD")),
        (150, (150.0, "USD")),
    ],
)
def test_parse_price(text, expected):
    assert parse_price(text) == expected


def test_parse_price_rejects_text_without_number():
    with pytest.raises(ValueError):
        parse_price("cheap!")


def test_convert_round_trip():
    ils = convert(100, "USD", "ILS", DEFAULT_FX_PER_USD)
    assert ils == pytest.approx(370)
    assert convert(ils, "ILS", "USD", DEFAULT_FX_PER_USD) == pytest.approx(100)
    assert convert(42, "EUR", "eur", DEFAULT_FX_PER_USD) == 42


def test_convert_unknown_currency():
    with pytest.raises(ValueError):
        convert(1, "XYZ", "USD", DEFAULT_FX_PER_USD)


def test_airport_lookup():
    assert airport_name("ath") == "Athens"
    assert airport_name("ZZZ") == "ZZZ"
    assert code_for_city("Tel Aviv") == "TLV"
    assert code_for_city("  athens ") == "ATH"
    assert code_for_city("Atlantis") is None
