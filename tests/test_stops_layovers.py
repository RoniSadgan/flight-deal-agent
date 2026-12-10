"""Direct-flight preference, layover transparency, stop filters and labels."""

import json

import pytest

from flight_deals.adapters import MockDealSiteAdapter
from flight_deals.adapters.mock_deal_site import parse_stops
from flight_deals.agent import DealDiscoveryAgent
from flight_deals.cli import main
from flight_deals.filters import DealFilter, cheapest_per_destination, dedupe, rank_key, sort_deals
from flight_deals.formatting import format_minutes, stops_label, stops_short

from .conftest import TODAY, StaticAdapter, make_deal
from .test_agent import agent_with


def direct(dest="ATH", price=100.0, **kw):
    return make_deal(dest, price, stops=0, **kw)


def one_stop(dest="ATH", price=100.0, airport="IST", minutes=135, **kw):
    return make_deal(dest, price, outbound_stops=1, return_stops=0,
                     layover_airports=(airport,), layover_minutes=(minutes,), **kw)


class TestDealStopFields:
    def test_direct(self):
        d = direct()
        assert d.stops == 0 and d.is_direct and d.layover_airports == ()

    def test_stops_derived_from_directions(self):
        d = make_deal(outbound_stops=1, return_stops=2, layover_airports=("IST", "ATH", "FCO"))
        assert d.stops == 2 and not d.is_direct

    def test_unknown_stops_default(self):
        d = make_deal()
        assert d.stops is None and not d.is_direct

    def test_codes_normalized(self):
        d = make_deal(stops=1, layover_airports=(" ist ",), layover_minutes=(90,))
        assert d.layover_airports == ("IST",) and d.max_layover_minutes == 90

    def test_to_dict_lists(self):
        data = one_stop().to_dict()
        assert data["layover_airports"] == ["IST"] and data["layover_minutes"] == [135]
        assert data["stops"] == 1

    @pytest.mark.parametrize("kw", [
        dict(stops=0, layover_airports=("IST",)),  # direct with a layover
        dict(layover_airports=("IST",)),  # layovers but unknown stops
        dict(stops=1, layover_airports=("IST",), layover_minutes=(60, 70)),  # misaligned
        dict(stops=1, layover_airports=("ISTANBUL",)),  # bad code
        dict(stops=-1),
        dict(stops=1, layover_airports=("IST",), layover_minutes=(-5,)),
        dict(outbound_stops=1, return_stops=1, layover_airports=("IST",)),  # count mismatch
        dict(stops=2, outbound_stops=1, return_stops=0),  # disagrees with split
    ])
    def test_invalid_combinations_rejected(self, kw):
        with pytest.raises(ValueError):
            make_deal(**kw)

    def test_stops_part_of_dedupe_key(self):
        assert direct().dedupe_key != one_stop().dedupe_key


class TestRanking:
    def test_direct_preferred_when_price_close(self):
        cheap_connecting = one_stop("BUD", 100)
        direct_slightly_dearer = direct("ATH", 108)
        assert sort_deals([cheap_connecting, direct_slightly_dearer], stop_penalty_pct=0.10) == [
            direct_slightly_dearer, cheap_connecting]

    def test_much_cheaper_connecting_still_wins(self):
        cheap_connecting = one_stop("BUD", 70)
        pricey_direct = direct("ATH", 100)
        assert sort_deals([pricey_direct, cheap_connecting], stop_penalty_pct=0.10)[0] is cheap_connecting

    def test_strict_price_mode(self):
        cheap_connecting = one_stop("BUD", 100)
        direct_dearer = direct("ATH", 101)
        assert sort_deals([direct_dearer, cheap_connecting], stop_penalty_pct=0) == [
            cheap_connecting, direct_dearer]

    def test_direct_wins_exact_price_tie_even_in_strict_mode(self):
        a, b = one_stop("ATH", 100), direct("BUD", 100)
        assert sort_deals([a, b]) == [b, a]

    def test_unknown_stops_ranked_like_one_stop_but_after_known(self):
        unknown = make_deal("ATH", 100)
        known = one_stop("BUD", 100)
        assert rank_key(unknown, 0.1)[0] == rank_key(known, 0.1)[0]
        assert sort_deals([unknown, known], stop_penalty_pct=0.1) == [known, unknown]

    def test_penalty_never_changes_displayed_price(self):
        d = one_stop(price=100)
        sort_deals([d], stop_penalty_pct=0.5)
        assert d.price == 100

    def test_dedupe_keeps_direct_and_connecting_of_same_trip(self):
        result = dedupe([direct(price=120, source="a"), one_stop(price=90, source="b"),
                         direct(price=110, source="c")])
        assert sorted((d.stops, d.price) for d in result) == [(0, 110), (1, 90)]

    def test_per_destination_prefers_direct_when_close(self):
        best = cheapest_per_destination([one_stop("ATH", 100), direct("ATH", 105, depart_in=20)], 0.10)
        assert len(best) == 1 and best[0].is_direct

    def test_agent_smart_vs_price_sort(self):
        agent = agent_with(StaticAdapter("a", [one_stop("BUD", 100, source="a"),
                                              direct("ATH", 105, source="a")]))
        assert agent.discover(today=TODAY).deals[0].destination == "ATH"
        assert agent.discover(today=TODAY, sort="price").deals[0].destination == "BUD"
        with pytest.raises(ValueError):
            agent.discover(today=TODAY, sort="random")

    def test_penalty_configurable(self):
        agent = agent_with(StaticAdapter("a", [one_stop("BUD", 100, source="a"),
                                              direct("ATH", 105, source="a")]), stop_penalty_pct=0.0)
        assert agent.discover(today=TODAY).deals[0].destination == "BUD"


class TestStopFilters:
    deals = [
        direct("ATH", 100),
        one_stop("BUD", 80, minutes=90),
        one_stop("BCN", 70, airport="FCO", minutes=480),
        make_deal("LCA", 60, outbound_stops=2, return_stops=1, layover_airports=("IST", "VIE", "ATH")),
        make_deal("PFO", 50),  # stops unknown
    ]

    def dests(self, **kw):
        return [d.destination for d in DealFilter(**kw).apply(self.deals)]

    def test_off_by_default(self):
        assert len(self.dests()) == 5

    def test_direct_only(self):
        assert self.dests(direct_only=True) == ["ATH"]

    def test_max_stops(self):
        assert self.dests(max_stops=1) == ["ATH", "BUD", "BCN"]
        assert self.dests(max_stops=0) == ["ATH"]

    def test_max_layover_minutes_excludes_long_and_unverifiable(self):
        # LCA has no layover durations and PFO unknown stops: both unverifiable.
        assert self.dests(max_layover_minutes=120) == ["ATH", "BUD"]

    def test_invalid_values(self):
        with pytest.raises(ValueError):
            DealFilter(max_stops=-1)
        with pytest.raises(ValueError):
            DealFilter(max_layover_minutes=-1)


class TestLabels:
    @pytest.mark.parametrize("minutes, text", [(135, "2h 15m"), (45, "45m"), (120, "2h 00m"), (0, "0m")])
    def test_format_minutes(self, minutes, text):
        assert format_minutes(minutes) == text

    def test_direct(self):
        assert stops_label(direct()) == "Direct" and stops_short(direct()) == "Direct"

    def test_unknown(self):
        assert stops_label(make_deal()) == "Stops unknown"
        assert stops_short(make_deal()) == "Stops ?"

    def test_one_stop_without_direction_split(self):
        d = make_deal(stops=1, layover_airports=("IST",), layover_minutes=(135,))
        assert stops_label(d) == "1 stop via IST (2h 15m)"

    def test_per_direction(self):
        assert stops_label(one_stop()) == "1 stop: out via IST (2h 15m) · back direct"
        d = make_deal(outbound_stops=0, return_stops=2, layover_airports=("IST", "VIE"),
                      layover_minutes=(60, 95))
        assert stops_label(d) == "2 stops: out direct · back via IST (1h 00m), VIE (1h 35m)"

    def test_without_minutes(self):
        d = make_deal(stops=1, layover_airports=("MUC",))
        assert stops_label(d) == "1 stop via MUC"


class TestDealSiteStops:
    @pytest.mark.parametrize("details, expected", [
        ("Direct flights · cabin bag included", (0, ())),
        ("Nonstop", (0, ())),
        ("1 stop via IST", (1, ("IST",))),
        ("via IST, VIE", (2, ("IST", "VIE"))),
        ("2 stops via ATH", (2, ("ATH",))),
        ("cabin bag included", (None, ())),
        ("", (None, ())),
    ])
    def test_parse_stops(self, details, expected):
        assert parse_stops(details) == expected

    def test_adapter_sets_stop_fields(self, query):
        post = {"title": "Tel Aviv to Athens from $89 return", "dates": "05/01/2027 - 09/01/2027",
                "details": "1 stop via IST", "link": "https://x.example/1"}
        [deal] = MockDealSiteAdapter(records=[post]).search(query)
        assert (deal.stops, deal.layover_airports) == (1, ("IST",))


class TestCli:
    def test_table_always_shows_stop_details(self, capsys):
        assert main(["--today", "2026-12-10", "--limit", "40", "--sort", "price"]) == 0
        out = capsys.readouterr().out
        assert "Direct" in out and "via " in out
        assert "↳" in out and "direct ·" in out

    def test_direct_only_flag(self, capsys):
        assert main(["--today", "2026-12-10", "--direct-only", "--json", "--limit", "500"]) == 0
        deals = json.loads(capsys.readouterr().out)["deals"]
        assert deals and all(d["stops"] == 0 and d["stops_label"] == "Direct" for d in deals)

    def test_max_stops_and_layover_flags(self, capsys):
        assert main(["--today", "2026-12-10", "--max-stops", "1", "--max-layover-minutes", "180",
                     "--json", "--limit", "500"]) == 0
        deals = json.loads(capsys.readouterr().out)["deals"]
        assert deals
        for d in deals:
            assert d["stops"] is not None and d["stops"] <= 1
            assert all(m <= 180 for m in d["layover_minutes"])
            if d["stops"]:
                assert d["layover_minutes"]

    def test_mock_data_has_both_direct_and_connecting(self):
        result = DealDiscoveryAgent().discover(today=TODAY, limit=1000)
        stops = {d.stops for d in result.deals}
        assert 0 in stops and any(s for s in stops if s)
