import json

import pytest

from flight_deals.agent import DealDiscoveryAgent
from flight_deals.cli import main
from flight_deals.config import Settings
from flight_deals.filters import DealFilter
from flight_deals.models import SourceType

from .conftest import TODAY, StaticAdapter, make_deal


def agent_with(*adapters, **settings):
    return DealDiscoveryAgent(Settings(**settings), adapters=list(adapters))


def test_aggregates_all_sources_sorted_cheapest_first():
    agent = agent_with(
        StaticAdapter("agg", [make_deal("BCN", 250, source="agg"), make_deal("ATH", 120, source="agg")]),
        StaticAdapter("site", [make_deal("BUD", 60, source="site")], SourceType.DEAL_SITE),
        StaticAdapter("air", [make_deal("LCA", 90, source="air")], SourceType.AIRLINE),
    )
    result = agent.discover(today=TODAY)
    assert [d.destination for d in result.deals] == ["BUD", "LCA", "ATH", "BCN"]
    assert {s.name: s.returned for s in result.stats} == {"agg": 2, "site": 1, "air": 1}


def test_converts_prices_to_settings_currency_before_ranking():
    agent = agent_with(
        StaticAdapter("a", [
            make_deal("ATH", 370, currency="ILS", source="a"),  # = 100 USD
            make_deal("BUD", 92, currency="EUR", depart_in=20, source="a"),  # = 100 USD
            make_deal("LCA", 95, currency="USD", depart_in=30, source="a"),
        ]),
    )
    deals = agent.discover(today=TODAY).deals
    assert [d.destination for d in deals] == ["LCA", "ATH", "BUD"]
    assert all(d.currency == "USD" for d in deals)
    assert deals[1].price == pytest.approx(100)


def test_cross_source_duplicates_collapse_to_cheapest():
    agent = agent_with(
        StaticAdapter("air", [make_deal("ATH", 130, source="air")]),
        StaticAdapter("agg", [make_deal("ATH", 110, source="agg")]),
    )
    [deal] = agent.discover(today=TODAY).deals
    assert (deal.source, deal.price) == ("agg", 110)


def test_drops_out_of_scope_deals_and_counts_them():
    agent = agent_with(
        StaticAdapter("a", [
            make_deal("ATH", 50, origin="ETM", source="a"),  # wrong origin
            make_deal("ATH", 50, depart_in=1, source="a"),  # before window (offset 3)
            make_deal("ATH", 50, depart_in=200, source="a"),  # after horizon
            make_deal("ATH", 50, days=1, source="a"),  # trip too short
            make_deal("ATH", 50, days=30, source="a"),  # trip too long
            make_deal("BUD", 70, source="a"),
        ]),
    )
    result = agent.discover(today=TODAY)
    assert [d.destination for d in result.deals] == ["BUD"]
    assert result.stats[0].rejected == 5


def test_failing_source_does_not_break_discovery():
    agent = agent_with(
        StaticAdapter("ok", [make_deal("ATH", 100, source="ok")]),
        StaticAdapter("broken", error=ConnectionError("503")),
    )
    result = agent.discover(today=TODAY)
    assert len(result.deals) == 1
    assert result.errors == {"broken": "ConnectionError: 503"}


def test_slow_source_times_out():
    agent = agent_with(
        StaticAdapter("fast", [make_deal("ATH", 100, source="fast")]),
        StaticAdapter("slow", [make_deal("BUD", 1, source="slow")], delay=1.0),
        adapter_timeout_seconds=0.2,
    )
    result = agent.discover(today=TODAY)
    assert [d.source for d in result.deals] == ["fast"]
    assert "timed out" in result.errors["slow"]


def test_optional_filter_limit_and_per_destination():
    deals = [make_deal("ATH", p, depart_in=10 + i, source="a") for i, p in enumerate([80, 60, 200])]
    deals += [make_deal("BUD", 70, source="a"), make_deal("BKK", 500, source="a")]
    agent = agent_with(StaticAdapter("a", deals))

    capped = agent.discover(today=TODAY, deal_filter=DealFilter(max_price=100))
    assert [d.price for d in capped.deals] == [60, 70, 80]

    per_dest = agent.discover(today=TODAY, one_per_destination=True)
    assert [(d.destination, d.price) for d in per_dest.deals] == [("ATH", 60), ("BUD", 70), ("BKK", 500)]

    assert len(agent.discover(today=TODAY, limit=2).deals) == 2


def test_max_results_setting_applies_by_default():
    agent = agent_with(
        StaticAdapter("a", [make_deal("ATH", 50 + i, depart_in=5 + i, source="a") for i in range(10)]),
        max_results=3,
    )
    assert len(agent.discover(today=TODAY).deals) == 3


def test_duplicate_adapter_names_rejected():
    with pytest.raises(ValueError):
        agent_with(StaticAdapter("x"), StaticAdapter("x"))


def test_default_agent_uses_all_mock_sources_from_tlv():
    result = DealDiscoveryAgent().discover(today=TODAY, sort="price")
    assert result.query.origin == "TLV"
    assert result.deals
    prices = [d.price for d in result.deals]
    assert prices == sorted(prices)
    assert result.skipped_not_round_trip > 0  # mocks include one-way fares, all dropped
    assert all(d.trip_type == "round_trip" and d.return_date for d in result.deals)
    assert {s.source_type for s in result.stats} == {"aggregator", "deal_site", "airline"}
    assert not result.errors


def test_cli_json_output(capsys):
    assert main(["--today", "2026-12-10", "--json", "--limit", "5", "--currency", "ILS",
                 "--sort", "price"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["query"]["origin"] == "TLV"
    assert len(data["deals"]) == 5
    assert all(d["currency"] == "ILS" for d in data["deals"])
    assert all(d["trip_type"] == "round_trip" for d in data["deals"])
    assert {"stops", "layover_airports", "layover_minutes", "stops_label", "baggage_included",
            "fare_type", "effective_days", "quality_notes", "price_alert"} <= data["deals"][0].keys()
    prices = [d["price"] for d in data["deals"]]
    assert prices == sorted(prices)


def test_cli_table_and_bad_source(capsys):
    assert main(["--today", "2026-12-10", "--limit", "3"]) == 0
    out = capsys.readouterr().out
    assert "Cheapest ROUND-TRIP deals from TLV" in out
    assert "Round-trip USD" in out and "total round-trip fare" in out
    assert main(["--sources", "nope"]) == 2
