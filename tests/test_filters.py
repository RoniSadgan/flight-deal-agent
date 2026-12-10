import pytest

from flight_deals.filters import DealFilter, cheapest_per_destination, dedupe, sort_deals
from flight_deals.models import SourceType

from .conftest import TODAY, make_deal


def test_sort_cheapest_first():
    deals = [make_deal("BCN", 300), make_deal("ATH", 90), make_deal("BUD", 150)]
    assert [d.price for d in sort_deals(deals)] == [90, 150, 300]


def test_sort_descending():
    deals = [make_deal("BCN", 300), make_deal("ATH", 90)]
    assert [d.price for d in sort_deals(deals, descending=True)] == [300, 90]


def test_sort_tie_breaks_are_deterministic():
    later = make_deal("ATH", 100, depart_in=20)
    sooner = make_deal("BUD", 100, depart_in=5)
    assert sort_deals([later, sooner]) == [sooner, later]
    assert sort_deals([sooner, later]) == [sooner, later]


def test_dedupe_keeps_cheapest_offer_for_same_trip():
    dear = make_deal("ATH", 120, source="airline")
    cheap = make_deal("ATH", 95, source="aggregator")
    other_dates = make_deal("ATH", 80, depart_in=30)
    result = dedupe([dear, cheap, other_dates])
    assert len(result) == 2
    assert cheap in result and other_dates in result and dear not in result


def test_cheapest_per_destination():
    deals = [
        make_deal("ATH", 120), make_deal("ATH", 90, depart_in=40),
        make_deal("BUD", 70), make_deal("BUD", 200, depart_in=50),
    ]
    result = cheapest_per_destination(deals)
    assert [(d.destination, d.price) for d in result] == [("BUD", 70), ("ATH", 90)]


class TestDealFilter:
    deals = [
        make_deal("ATH", 90, days=3, source="a", source_type=SourceType.DEAL_SITE),
        make_deal("BUD", 150, days=7, depart_in=30, source="b", source_type=SourceType.AIRLINE),
        make_deal("BKK", 600, days=14, depart_in=60, source="c"),
    ]

    def dests(self, f: DealFilter):
        return [d.destination for d in f.apply(self.deals)]

    def test_empty_filter_keeps_everything(self):
        assert self.dests(DealFilter()) == ["ATH", "BUD", "BKK"]

    def test_max_price_inclusive(self):
        assert self.dests(DealFilter(max_price=150)) == ["ATH", "BUD"]

    def test_trip_length(self):
        assert self.dests(DealFilter(min_trip_days=5, max_trip_days=10)) == ["BUD"]

    def test_departure_window(self):
        from datetime import timedelta

        f = DealFilter(depart_after=TODAY + timedelta(days=20), depart_before=TODAY + timedelta(days=30))
        assert self.dests(f) == ["BUD"]

    def test_include_and_exclude_destinations_case_insensitive(self):
        assert self.dests(DealFilter(destinations=frozenset({"ath", "bkk"}))) == ["ATH", "BKK"]
        assert self.dests(DealFilter(exclude_destinations=frozenset({"bkk"}))) == ["ATH", "BUD"]

    def test_source_and_source_type(self):
        assert self.dests(DealFilter(source_types=frozenset({"airline"}))) == ["BUD"]
        assert self.dests(DealFilter(sources=frozenset({"a", "c"}))) == ["ATH", "BKK"]

    def test_invalid_trip_range(self):
        with pytest.raises(ValueError):
            DealFilter(min_trip_days=10, max_trip_days=2)
