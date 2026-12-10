"""Round-trip enforcement: price is always a full round-trip total."""

from datetime import date

import pytest

from flight_deals.adapters import MockAggregatorAdapter, MockAirlineAdapter, MockDealSiteAdapter
from flight_deals.models import Baggage, NotRoundTripError
from flight_deals.normalize import parse_baggage, round_trip_total

from .conftest import make_deal


class TestRoundTripTotal:
    def test_sums_both_legs(self):
        assert round_trip_total((39.9, "eur"), (40.05, "EUR")) == (79.95, "EUR")

    @pytest.mark.parametrize("legs", [((50, "USD"), None), (None, (50, "USD")), (None, None)])
    def test_missing_leg_is_not_round_trip(self, legs):
        with pytest.raises(NotRoundTripError):
            round_trip_total(*legs)

    def test_mixed_currencies_rejected(self):
        with pytest.raises(ValueError):
            round_trip_total((50, "USD"), (50, "EUR"))

    def test_non_positive_leg_rejected(self):
        with pytest.raises(ValueError):
            round_trip_total((50, "USD"), (0, "USD"))


class TestDealIsRoundTrip:
    def test_trip_type_always_round_trip(self):
        deal = make_deal()
        assert deal.trip_type == "round_trip"
        assert deal.to_dict()["trip_type"] == "round_trip"

    def test_return_before_departure_is_not_round_trip(self):
        with pytest.raises(NotRoundTripError):
            make_deal(days=-1)

    def test_not_round_trip_error_is_a_value_error(self):
        # Adapters that only catch ValueError still drop bad fares.
        assert issubclass(NotRoundTripError, ValueError)


AGG_RT = {
    "TripType": "RoundTrip", "MinPrice": 400, "Currency": "ILS",
    "OutboundLeg": {"OriginId": "TLV", "DestinationId": "ATH", "DepartureDate": "2027-01-05T00:00:00",
                    "Stops": []},
    "InboundLeg": {"OriginId": "ATH", "DestinationId": "TLV", "DepartureDate": "2027-01-09T00:00:00",
                   "Stops": []},
}


class TestAdaptersSkipOneWay:
    def test_aggregator_one_way_quote(self, query):
        one_way = {**AGG_RT, "TripType": "OneWay"}
        del one_way["InboundLeg"]
        untyped = {k: v for k, v in AGG_RT.items() if k != "TripType"}
        adapter = MockAggregatorAdapter(records=[one_way, untyped, AGG_RT])
        deals = adapter.search(query)
        assert len(deals) == 1
        assert adapter.skipped_not_round_trip == 2
        assert adapter.skipped == 0

    def test_aggregator_round_trip_label_without_inbound_leg(self, query):
        record = {k: v for k, v in AGG_RT.items() if k != "InboundLeg"}
        adapter = MockAggregatorAdapter(records=[record])
        assert adapter.search(query) == []
        assert adapter.skipped_not_round_trip == 1

    @pytest.mark.parametrize("title", [
        "Tel Aviv to Athens from $45 one way",
        "Tel Aviv to Athens from $45 one-way",
        "Tel Aviv to Athens from $45",  # price basis not stated: not verified
    ])
    def test_deal_site_rejects_one_way_and_ambiguous(self, query, title):
        post = {"title": title, "dates": "05/01/2027 - 09/01/2027", "link": "https://x.example/1"}
        adapter = MockDealSiteAdapter(records=[post])
        assert adapter.search(query) == []
        assert adapter.skipped_not_round_trip == 1

    @pytest.mark.parametrize("suffix", ["return", "round trip", "round-trip", "R/T"])
    def test_deal_site_accepts_explicit_round_trip(self, query, suffix):
        post = {"title": f"Tel Aviv to Athens from $89 {suffix}", "dates": "05/01/2027 - 09/01/2027",
                "link": "https://x.example/1"}
        [deal] = MockDealSiteAdapter(records=[post]).search(query)
        assert deal.price == 89

    def _airline(self, records):
        return MockAirlineAdapter(name="t", carrier_code="ZZ", carrier_name="Test Air",
                                  routes=["ATH"], records=records)

    def leg(self, route, day, amount="40.00"):
        return {"route": route, "date": day, "dep": "10:00", "arr": "12:00",
                "fare": {"amount": amount, "currency": "EUR"}}

    def test_airline_combines_legs_into_round_trip_total(self, query):
        adapter = self._airline([{"outbound": self.leg("TLV-ATH", "05/01/2027", "30.50"),
                                  "inbound": self.leg("ATH-TLV", "09/01/2027", "45.25")}])
        [deal] = adapter.search(query)
        assert (deal.price, deal.currency) == (75.75, "EUR")

    def test_airline_one_way_fare_skipped(self, query):
        adapter = self._airline([{"outbound": self.leg("TLV-ATH", "05/01/2027")}])
        assert adapter.search(query) == []
        assert adapter.skipped_not_round_trip == 1

    def test_airline_inbound_must_return_home(self, query):
        adapter = self._airline([{"outbound": self.leg("TLV-ATH", "05/01/2027"),
                                  "inbound": self.leg("ATH-ETM", "09/01/2027")}])
        assert adapter.search(query) == []
        assert adapter.skipped_not_round_trip == 1

    def test_generated_mock_feeds_drop_their_one_way_fares(self, query):
        for adapter in (MockAggregatorAdapter(), MockDealSiteAdapter(),
                        MockAirlineAdapter("t", "ZZ", "Test Air", ["ATH", "LCA"], seed=3)):
            deals = adapter.search(query)
            assert adapter.skipped_not_round_trip > 0, adapter.name
            assert all(d.return_date > d.departure_date for d in deals)


class TestBaggage:
    @pytest.mark.parametrize("text, expected", [
        ("Direct · cabin bag included", Baggage.CABIN_BAG),
        ("checked bag included", Baggage.CHECKED_BAG),
        ("personal item only", Baggage.PERSONAL_ITEM),
        ("1 stop via IST", Baggage.UNKNOWN),
        (None, Baggage.UNKNOWN),
    ])
    def test_parse_baggage(self, text, expected):
        assert parse_baggage(text) == expected

    def test_deal_defaults_to_unknown(self):
        deal = make_deal()
        assert deal.baggage_included == Baggage.UNKNOWN and deal.fare_type == "unknown"

    def test_deal_site_baggage_from_details(self, query):
        post = {"title": "Tel Aviv to Athens from $89 return", "dates": "05/01/2027 - 09/01/2027",
                "details": "Direct flights · checked bag included", "link": "https://x.example/1"}
        [deal] = MockDealSiteAdapter(records=[post]).search(query)
        assert deal.baggage_included == Baggage.CHECKED_BAG
        assert deal.to_dict()["baggage_included"] == "checked_bag"
        assert deal.departure_date == date(2027, 1, 5)
