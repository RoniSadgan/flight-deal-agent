"""Skyscanner-style flexibility: destinations, windows, trip lengths, period summaries."""

from datetime import date, timedelta

import pytest

from flight_deals.adapters import MockAggregatorAdapter, MockDealSiteAdapter, legacy_carrier, low_cost_carrier
from flight_deals.agent import DealDiscoveryAgent
from flight_deals.cli import main
from flight_deals.config import Settings
from flight_deals.models import SearchQuery
from flight_deals.periods import auto_group, cheapest_period, summarize
from flight_deals.query import parse_query, plan

from .conftest import TODAY, StaticAdapter, make_deal
from .test_agent import agent_with


def sq(**kw):
    base = dict(origin="TLV", earliest_departure=date(2027, 3, 1), latest_departure=date(2027, 3, 31),
                min_trip_days=3, max_trip_days=7, as_of=TODAY)
    return SearchQuery(**{**base, **kw})


class TestSearchQuery:
    def test_everywhere(self):
        q = sq()
        assert q.is_everywhere and q.allows_destination("BKK")

    def test_destinations_normalized(self):
        q = sq(destinations={"bkk", " hkt"})
        assert q.destinations == {"BKK", "HKT"} and not q.allows_destination("ATH")

    def test_nights_range_respects_return_window(self):
        q = sq(latest_return=date(2027, 3, 10))
        assert q.nights_range(date(2027, 3, 1)) == (3, 7)
        assert q.nights_range(date(2027, 3, 5)) == (3, 5)
        assert q.nights_range(date(2027, 3, 8)) is None

    def test_covers(self):
        q = sq(destinations={"ATH"}, earliest_return=date(2027, 3, 8))
        assert q.covers("TLV", "ATH", date(2027, 3, 3), date(2027, 3, 9))
        assert not q.covers("TLV", "ATH", date(2027, 3, 3), date(2027, 3, 6))  # returns too early
        assert not q.covers("TLV", "BUD", date(2027, 3, 3), date(2027, 3, 9))
        assert not q.covers("ETM", "ATH", date(2027, 3, 3), date(2027, 3, 9))

    def test_impossible_return_window_rejected(self):
        with pytest.raises(ValueError):
            sq(latest_return=date(2027, 3, 2))
        with pytest.raises(ValueError):
            sq(earliest_return=date(2027, 3, 20), latest_return=date(2027, 3, 10))


ALL_MOCKS = [MockAggregatorAdapter, MockDealSiteAdapter, legacy_carrier, low_cost_carrier]


class TestAdaptersHonourQuery:
    @pytest.mark.parametrize("factory", ALL_MOCKS)
    def test_destination_scope(self, factory):
        q = sq(destinations={"ATH", "BUD", "BKK"})
        for d in factory().search(q):
            assert d.destination in {"ATH", "BUD", "BKK"}

    @pytest.mark.parametrize("factory", ALL_MOCKS)
    def test_return_window(self, factory):
        q = sq(earliest_return=date(2027, 3, 10), latest_return=date(2027, 3, 20))
        for d in factory().search(q):
            assert q.covers(d.origin, d.destination, d.departure_date, d.return_date)

    def test_airline_without_route_returns_nothing(self):
        assert low_cost_carrier().search(sq(destinations={"JFK"})) == []

    def test_no_direct_routes_are_never_direct(self):
        deals = MockAggregatorAdapter().search(sq(destinations={"GRU", "GIG", "HKT", "CNX"}))
        assert deals and all(d.stops for d in deals)

    def test_wider_window_more_quotes(self):
        month = MockAggregatorAdapter().fetch_raw(sq())
        year = MockAggregatorAdapter().fetch_raw(sq(latest_departure=date(2028, 2, 28)))
        assert len(year) > len(month)

    def test_drift_changes_prices_not_trips(self):
        a = MockAggregatorAdapter().search(sq(as_of=date(2026, 12, 10)))
        b = MockAggregatorAdapter().search(sq(as_of=date(2026, 12, 11)))
        assert [d.dedupe_key for d in a] == [d.dedupe_key for d in b]
        assert [d.price for d in a] != [d.price for d in b]


class TestAgentWithQuery:
    def test_country_year_search_only_returns_that_country(self):
        p = plan(parse_query("Thailand 2027"), Settings(), TODAY)
        result = DealDiscoveryAgent().discover(today=TODAY, query=p.query, limit=1000)
        assert result.deals
        assert {d.destination for d in result.deals} <= {"BKK", "HKT", "CNX"}
        assert all(d.departure_date.year == 2027 for d in result.deals)

    def test_brazil_month_and_nights(self):
        p = plan(parse_query("Brazil in May 2027 for 10-14 nights"), Settings(), TODAY)
        result = DealDiscoveryAgent().discover(today=TODAY, query=p.query, limit=1000)
        assert result.deals
        for d in result.deals:
            assert d.destination in {"GRU", "GIG"} and d.departure_date.month == 5
            assert 10 <= d.trip_days <= 14

    def test_everywhere_finds_many_destinations(self):
        result = DealDiscoveryAgent().discover(today=TODAY, limit=1000)
        assert len({d.destination for d in result.deals}) >= 15

    def test_out_of_scope_deals_rejected_by_agent(self):
        q = sq(destinations={"ATH"})
        adapter = StaticAdapter("a", [make_deal("ATH", 50, depart_in=85, source="a"),
                                      make_deal("BUD", 40, depart_in=85, source="a")])
        result = DealDiscoveryAgent(Settings(), [adapter]).discover(query=q)
        assert [d.destination for d in result.deals] == ["ATH"] and result.stats[0].rejected == 1


def at(dep: date, dest="ATH", price=100.0, nights=4, **kw):
    return make_deal(dest, price, depart_in=(dep - TODAY).days, days=nights, **kw)


class TestPeriods:
    deals = [
        at(date(2027, 3, 5), "ATH", 120, stops=1, layover_airports=("IST",)),
        at(date(2027, 3, 20), "BUD", 90, stops=0),
        at(date(2027, 4, 2), "ATH", 70, stops=1, layover_airports=("IST",)),
        at(date(2027, 4, 9), "ATH", 95, stops=0),
        at(date(2027, 5, 1), "BCN", 200),
    ]

    def test_by_month(self):
        s = summarize(self.deals, "month")
        assert [x.label for x in s] == ["Mar 2027", "Apr 2027", "May 2027"]
        mar, apr, may = s
        assert (mar.cheapest.price, mar.cheapest_direct.price, mar.count, mar.median_price) == (90, 90, 2, 105)
        assert (apr.cheapest.price, apr.cheapest_direct.price, apr.direct_premium) == (70, 95, 25)
        assert may.cheapest_direct is None and may.direct_premium is None
        assert cheapest_period(s) is apr

    def test_by_week(self):
        s = summarize(self.deals, "week")
        assert s[0].key == "2027-W09" and s[0].label == "week of 2027-03-01"
        assert len(s) == 5

    def test_by_destination_with_best_month(self):
        s = summarize(self.deals, "destination")
        assert [x.key for x in s] == ["ATH", "BUD", "BCN"]
        assert s[0].best_month == "Apr 2027" and s[0].count == 3

    def test_invalid_mode(self):
        with pytest.raises(ValueError):
            summarize(self.deals, "year")

    def test_auto_group(self):
        assert auto_group(date(2027, 1, 1), date(2027, 12, 31)) == "month"
        assert auto_group(date(2027, 3, 1), date(2027, 3, 31)) is None
        assert auto_group(date(2027, 1, 1), date(2027, 12, 31), one_per_destination=True) is None

    def test_agent_period_summary_uses_all_matches_not_just_limit(self):
        agent = agent_with(StaticAdapter("a", [make_deal("ATH", 50 + i, depart_in=5 + 9 * i, source="a")
                                               for i in range(10)]))
        result = agent.discover(today=TODAY, group_by="month", limit=2)
        assert len(result.deals) == 2
        assert sum(p.count for p in result.periods) == 10

    def test_cli_month_summary_for_year(self, capsys):
        assert main(["Thailand 2027", "--today", "2026-12-10", "--limit", "3", "--no-history"]) == 0
        out = capsys.readouterr().out
        assert "Cheapest by departure month" in out and "◀ cheapest" in out
        assert "Jan 2027" in out and "Dec 2027" in out

    def test_cli_destination_overview(self, capsys):
        assert main(["--to", "Europe", "--when", "mar-may 2027", "--group-by", "destination",
                     "--today", "2026-12-10", "--limit", "3", "--no-history"]) == 0
        out = capsys.readouterr().out
        assert "Best per destination" in out and "Best month" in out


def test_window_days_property():
    assert sq().window_days == 31
    assert sq(latest_departure=date(2027, 3, 1) + timedelta(days=89)).window_days == 90
