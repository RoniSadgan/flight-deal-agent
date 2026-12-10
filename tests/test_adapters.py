from datetime import date

import pytest

from flight_deals.adapters import (
    MockAggregatorAdapter,
    MockAirlineAdapter,
    MockDealSiteAdapter,
    SourceAdapter,
    legacy_carrier,
    low_cost_carrier,
    registry,
)
from flight_deals.models import Baggage, Deal, SourceType

ALL_MOCKS = [MockAggregatorAdapter, MockDealSiteAdapter, legacy_carrier, low_cost_carrier]


@pytest.mark.parametrize("factory", ALL_MOCKS)
def test_mock_adapters_produce_valid_deals_in_window(factory, query):
    adapter = factory()
    deals = adapter.search(query)
    assert deals, f"{adapter.name} returned nothing"
    for d in deals:
        assert isinstance(d, Deal)
        assert d.origin == "TLV"
        assert d.source == adapter.name
        assert d.source_type == adapter.source_type
        assert query.earliest_departure <= d.departure_date <= query.latest_departure
        assert query.min_trip_days <= d.trip_days <= query.max_trip_days
        assert d.price > 0 and d.url.startswith("https://")


@pytest.mark.parametrize("factory", ALL_MOCKS)
def test_mock_adapters_are_deterministic(factory, query):
    assert factory().search(query) == factory().search(query)


def test_source_types_cover_all_kinds():
    kinds = {f().source_type for f in ALL_MOCKS}
    assert kinds == {SourceType.AGGREGATOR, SourceType.DEAL_SITE, SourceType.AIRLINE}


class TestAggregator:
    def test_normalizes_native_record(self, query):
        record = {
            "TripType": "RoundTrip", "MinPrice": 370, "Currency": "ILS",
            "OutboundLeg": {"OriginId": "TLV", "DestinationId": "ATH",
                            "DepartureDate": "2027-01-05T00:00:00", "CarrierIds": ["W6", "A3"],
                            "DepartureDateTime": "2027-01-05T06:10:00",
                            "ArrivalDateTime": "2027-01-05T10:45:00",
                            "Stops": [{"Code": "IST", "LayoverMinutes": 135}]},
            "InboundLeg": {"OriginId": "ATH", "DestinationId": "TLV",
                           "DepartureDate": "2027-01-09T00:00:00",
                           "DepartureDateTime": "2027-01-09T18:00:00",
                           "ArrivalDateTime": "2027-01-09T20:00:00", "Stops": []},
        }
        [deal] = MockAggregatorAdapter(records=[record]).search(query)
        assert deal.destination == "ATH" and deal.destination_name == "Athens"
        assert (deal.departure_date, deal.return_date, deal.trip_days) == (
            date(2027, 1, 5), date(2027, 1, 9), 4)
        assert (deal.price, deal.currency) == (370, "ILS")
        assert deal.airline == "W6,A3"
        assert deal.url.endswith("/tlv/ath/270105/270109")
        assert (deal.stops, deal.outbound_stops, deal.return_stops) == (1, 1, 0)
        assert (deal.layover_airports, deal.layover_minutes) == (("IST",), (135,))
        assert deal.effective_days == 4.3

    def test_skips_malformed_records(self, query):
        adapter = MockAggregatorAdapter(records=[{"TripType": "RoundTrip", "InboundLeg": {"x": 1}}])
        assert adapter.search(query) == []
        assert adapter.skipped == 1


class TestDealSite:
    def post(self, **kw):
        base = {"title": "Tel Aviv to Athens from $89 return", "dates": "05/01/2027 - 09/01/2027",
                "airline": "Wizz Air", "link": "https://deals.example/deal/1"}
        return {**base, **kw}

    def test_parses_free_text_post(self, query):
        [deal] = MockDealSiteAdapter(records=[self.post()]).search(query)
        assert (deal.destination, deal.price, deal.currency) == ("ATH", 89, "USD")
        assert deal.trip_days == 4
        assert deal.source_type == SourceType.DEAL_SITE

    def test_euro_price(self, query):
        post = self.post(title="Tel Aviv to Rome for €1,049 round trip")
        [deal] = MockDealSiteAdapter(records=[post]).search(query)
        assert (deal.destination, deal.price, deal.currency) == ("FCO", 1049, "EUR")

    def test_ignores_other_origins_without_counting_as_error(self, query):
        adapter = MockDealSiteAdapter(records=[self.post(title="London to Rome from £25")])
        assert adapter.search(query) == []
        assert adapter.skipped == 0

    @pytest.mark.parametrize("bad", [
        {"title": "Mystery deal!!"},
        {"title": "Tel Aviv to Atlantis from $10 return"},
        {"dates": "soon"},
    ])
    def test_malformed_posts_are_skipped(self, query, bad):
        adapter = MockDealSiteAdapter(records=[self.post(**bad), self.post()])
        assert len(adapter.search(query)) == 1
        assert adapter.skipped == 1

    def test_generated_feed_includes_noise_that_gets_dropped(self, query):
        adapter = MockDealSiteAdapter(count=6)
        deals = adapter.search(query)
        # 6th post is one-way; other-origin post filtered; broken post skipped
        assert len(deals) == 5
        assert adapter.skipped == 1
        assert adapter.skipped_not_round_trip == 1


class TestAirline:
    def test_only_serves_own_routes(self, query):
        adapter = low_cost_carrier()
        assert {d.destination for d in adapter.search(query)} <= set(adapter.routes)
        assert all(d.airline == "Wizz Air" for d in adapter.search(query))

    def test_normalizes_native_record(self, query):
        adapter = MockAirlineAdapter(
            name="t", carrier_code="ZZ", carrier_name="Test Air", routes=["ATH"],
            records=[{
                "bundle": "standard",
                "outbound": {"route": "TLV-ATH", "date": "05/01/2027", "dep": "22:30", "arr": "00:40+1",
                             "fare": {"amount": "39.90", "currency": "EUR"}},
                "inbound": {"route": "ATH-TLV", "date": "12/01/2027", "dep": "06:15", "arr": "08:20",
                            "fare": {"amount": "40.00", "currency": "EUR"}},
            }],
        )
        [deal] = adapter.search(query)
        assert (deal.price, deal.currency, deal.trip_days) == (79.9, "EUR", 7)
        assert deal.stops == 0 and deal.is_direct
        assert (deal.fare_type, deal.baggage_included) == ("standard", Baggage.CABIN_BAG)
        assert deal.arrive_at.isoformat() == "2027-01-06T00:40:00"
        assert deal.effective_days == 6.2
        assert deal.url == "https://zz.airline.example/book?from=TLV&to=ATH&out=2027-01-05&ret=2027-01-12"


class TestRegistry:
    def test_builtins_registered(self):
        assert {"mock_aggregator", "mock_deal_site", "mock_airline_legacy",
                "mock_airline_lowcost"} <= set(registry.available())

    def test_build_selected_and_unknown(self):
        [a] = registry.build(["mock_deal_site"])
        assert isinstance(a, MockDealSiteAdapter)
        with pytest.raises(KeyError):
            registry.build(["nope"])

    def test_register_custom_adapter(self):
        registry.register("custom_test", MockAggregatorAdapter)
        try:
            assert "custom_test" in registry.available()
            with pytest.raises(ValueError):
                registry.register("custom_test", MockAggregatorAdapter)
        finally:
            registry.unregister("custom_test")

    def test_adapter_requires_name(self):
        class Nameless(SourceAdapter):
            def fetch_raw(self, query):
                return []

            def normalize(self, record, query):
                return None

        with pytest.raises(TypeError):
            Nameless()
