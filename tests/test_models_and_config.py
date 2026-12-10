from datetime import date, timedelta

import pytest

from flight_deals.config import DEFAULT_ORIGIN, Settings
from flight_deals.models import Deal, SearchQuery, SourceType

from .conftest import make_deal

REQUIRED_SCHEMA = {
    "destination", "departure_date", "return_date", "trip_days",
    "price", "source", "airline", "url",
}


class TestDeal:
    def test_trip_days_is_derived(self):
        deal = make_deal(days=7)
        assert deal.trip_days == 7

    def test_normalizes_codes_and_rounds_price(self):
        deal = make_deal(destination=" ath ", price=99.999, origin="tlv", currency="usd")
        assert (deal.destination, deal.origin, deal.currency) == ("ATH", "TLV", "USD")
        assert deal.price == 100.0

    def test_to_dict_contains_common_schema(self):
        data = make_deal().to_dict()
        assert REQUIRED_SCHEMA <= data.keys()
        assert isinstance(data["departure_date"], str)
        assert data["source_type"] == "aggregator"

    @pytest.mark.parametrize("price", [0, -5])
    def test_rejects_non_positive_price(self, price):
        with pytest.raises(ValueError):
            make_deal(price=price)

    def test_rejects_return_before_departure(self):
        with pytest.raises(ValueError):
            Deal(destination="ATH", departure_date=date(2027, 1, 5), return_date=date(2027, 1, 4),
                 price=10, source="s", airline="", url="u")

    def test_rejects_empty_destination(self):
        with pytest.raises(ValueError):
            make_deal(destination="  ")

    def test_dedupe_key_ignores_source_and_price(self):
        a = make_deal(price=100, source="a", source_type=SourceType.AIRLINE)
        b = make_deal(price=80, source="b")
        assert a.dedupe_key == b.dedupe_key


class TestSearchQuery:
    def test_rejects_inverted_window(self):
        with pytest.raises(ValueError):
            SearchQuery("TLV", date(2027, 1, 2), date(2027, 1, 1), 2, 5)

    def test_rejects_bad_trip_range(self):
        with pytest.raises(ValueError):
            SearchQuery("TLV", date(2027, 1, 1), date(2027, 2, 1), 6, 5)


class TestSettings:
    def test_tlv_is_default_origin(self):
        assert DEFAULT_ORIGIN == "TLV"
        assert Settings().origin == "TLV"

    def test_no_budget_or_destination_required(self):
        # Discovery works from defaults alone; there are no such fields to fill in.
        fields = Settings.__dataclass_fields__
        assert not {"budget", "max_price", "destination"} & fields.keys()

    def test_build_query_uses_flexible_window(self, today):
        s = Settings(start_offset_days=3, horizon_days=60, min_trip_days=3, max_trip_days=10)
        q = s.build_query(today)
        assert q.origin == "TLV"
        assert q.earliest_departure == today + timedelta(days=3)
        assert q.latest_departure == today + timedelta(days=63)
        assert (q.min_trip_days, q.max_trip_days) == (3, 10)

    def test_origin_is_uppercased_and_validated(self):
        assert Settings(origin="ath").origin == "ATH"
        with pytest.raises(ValueError):
            Settings(origin="TELAVIV")

    def test_unknown_currency_rejected(self):
        with pytest.raises(ValueError):
            Settings(currency="XYZ")

    def test_invalid_ranges_rejected(self):
        with pytest.raises(ValueError):
            Settings(min_trip_days=10, max_trip_days=3)
        with pytest.raises(ValueError):
            Settings(horizon_days=0)

    def test_from_env(self):
        env = {
            "FLIGHT_DEALS_ORIGIN": "eto",
            "FLIGHT_DEALS_HORIZON_DAYS": "30",
            "FLIGHT_DEALS_CURRENCY": "ils",
            "FLIGHT_DEALS_ENABLED_SOURCES": "mock_aggregator, mock_deal_site",
        }
        s = Settings.from_env(env)
        assert s.origin == "ETO"
        assert s.horizon_days == 30
        assert s.currency == "ILS"
        assert s.enabled_sources == ("mock_aggregator", "mock_deal_site")

    def test_from_env_empty_gives_defaults(self):
        assert Settings.from_env({}) == Settings()

    def test_with_overrides_ignores_none(self):
        s = Settings().with_overrides(origin=None, horizon_days=10)
        assert s.origin == "TLV" and s.horizon_days == 10
