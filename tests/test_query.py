"""Free-text and flag queries map into one normalized search plan."""

import json
from datetime import date

import pytest

from flight_deals.cli import build_parser, main, trip_query_from_args
from flight_deals.config import Settings
from flight_deals.query import TripQuery, parse_query, plan

TODAY = date(2026, 12, 10)


def planned(text: str, **settings):
    return plan(parse_query(text), Settings(**settings), TODAY)


class TestParseQuery:
    def test_everything_optional(self):
        q = parse_query("")
        assert q == TripQuery()

    def test_country_and_year(self):
        q = parse_query("Thailand 2027")
        assert (q.destinations, q.when, q.unrecognized) == (["Thailand"], "2027", [])

    def test_month_and_nights(self):
        q = parse_query("Brazil in May 2027 for 10-14 nights")
        assert q.destinations == ["Brazil"] and q.when == "may 2027"
        assert (q.min_nights, q.max_nights) == (10, 14)

    def test_bare_may_is_not_a_month_but_in_may_is(self):
        assert parse_query("may I fly to Rome").when is None
        assert parse_query("Rome in may").when == "may"

    def test_region_month_range_weekend_direct(self):
        q = parse_query("Europe mar-may 2027 weekend direct")
        assert q.destinations == ["Europe"] and q.when == "mar-may 2027"
        assert (q.min_nights, q.max_nights, q.direct_only) == (2, 3, True)

    @pytest.mark.parametrize("text, lo, hi", [
        ("1 week", 6, 8), ("two weeks", 13, 15), ("2-3 weeks", 13, 22), ("long weekend", 3, 4),
        ("5 nights", 5, 5), ("5 days", 5, 5), ("3 to 6 nights", 3, 6), ("10+ nights", 10, None),
    ])
    def test_trip_lengths(self, text, lo, hi):
        q = parse_query(text)
        assert (q.min_nights, q.max_nights) == (lo, hi)

    @pytest.mark.parametrize("text, price, ccy", [
        ("under $120", 120, "USD"), ("below 90 euros", 90, "EUR"), ("max 400", 400, None),
        ("budget of ₪1500", 1500, "ILS"), ("< 300 usd", 300, "USD"),
    ])
    def test_price_caps(self, text, price, ccy):
        q = parse_query(text)
        assert (q.max_price, q.price_currency) == (price, ccy)

    def test_max_stops_is_not_a_price(self):
        q = parse_query("Brazil max 1 stop")
        assert q.max_stops == 1 and q.max_price is None and not q.unrecognized

    def test_layover_limit(self):
        assert parse_query("layovers under 3h").max_layover_minutes == 180
        assert parse_query("layover max 90 min").max_layover_minutes == 90

    def test_scoped_alert_is_not_a_price_cap(self):
        q = parse_query("Thailand summer 2027 alert under 650")
        assert q.scoped_alert_under == 650 and q.max_price is None

    def test_explicit_date_windows(self):
        q = parse_query("depart 2027-03-01..2027-03-15 back by 2027-03-25")
        assert (q.depart_from, q.depart_to, q.return_to) == (date(2027, 3, 1), date(2027, 3, 15), date(2027, 3, 25))
        q = parse_query("return between 2027-04-01 and 2027-04-05")
        assert (q.return_from, q.return_to) == (date(2027, 4, 1), date(2027, 4, 5))

    def test_relative_window_days_not_trip_length(self):
        q = parse_query("next 30 days 4 nights")
        assert q.when == "next 30 days" and (q.min_nights, q.max_nights) == (4, 4)

    def test_grouping_and_tags(self):
        assert parse_query("cheapest month for Bangkok 2027").group_by == "month"
        assert parse_query("by week").group_by == "week"
        assert parse_query("where can I go").group_by == "destination"
        assert parse_query("only price drops with bags").tags == ["price-drop", "bag-included"]

    def test_origin(self):
        assert parse_query("from Athens to Rome").origin == "ATH"
        assert parse_query("ATH to BKK").destinations == ["ATH", "BKK"]

    def test_everywhere_and_unknown_words(self):
        q = parse_query("everywhere in japan soon")
        assert q.destinations == [] and q.unrecognized == ["japan", "soon"]

    def test_second_timeframe_reported(self):
        q = parse_query("march 2027 or april 2027")
        assert q.when == "march 2027" and "april 2027" in q.unrecognized


class TestPlan:
    def test_default_is_everywhere_next_horizon(self):
        p = plan(TripQuery(), Settings(), TODAY)
        assert p.query.is_everywhere and p.destination_label == "everywhere"
        assert p.query.earliest_departure == date(2026, 12, 13)
        assert p.query.latest_departure == date(2027, 3, 13)
        assert p.deal_filter is None and p.group_by == "month"

    def test_destination_only(self):
        p = planned("Thailand")
        assert p.query.destinations == {"BKK", "HKT", "CNX"}
        assert p.timeframe_label == "next 90 days"

    def test_date_only(self):
        p = planned("march 2027")
        assert p.query.is_everywhere and p.query.latest_departure == date(2027, 3, 31)
        assert p.group_by is None  # one month: no period summary by default

    def test_year_window_clamped_to_today(self):
        p = planned("2026")
        assert p.query.earliest_departure == date(2026, 12, 13)
        assert p.query.latest_departure == date(2026, 12, 31)

    def test_past_window_rejected(self):
        with pytest.raises(ValueError, match="past"):
            planned("2025")

    def test_nights_reconciled_with_defaults(self):
        p = planned("20 nights")  # beyond default max 14
        assert (p.query.min_trip_days, p.query.max_trip_days) == (20, 20)
        p = plan(TripQuery(max_nights=1), Settings(), TODAY)  # below default min 2
        assert (p.query.min_trip_days, p.query.max_trip_days) == (1, 1)
        with pytest.raises(ValueError):
            plan(TripQuery(min_nights=9, max_nights=3), Settings(), TODAY)

    def test_return_window(self):
        p = planned("march 2027 back by 2027-03-20")
        assert p.query.latest_return == date(2027, 3, 20)
        with pytest.raises(ValueError):
            planned("march 2027 back by 2027-02-01")

    def test_price_converted_to_display_currency(self):
        p = planned("under 92 eur")
        assert p.deal_filter.max_price == pytest.approx(100)
        p = planned("under 370", currency="ILS")
        assert p.deal_filter.max_price == 370

    def test_origin_removed_from_destinations(self):
        p = plan(TripQuery(destinations=["Middle East"]), Settings(), TODAY)
        assert "TLV" not in p.query.destinations and "DXB" in p.query.destinations

    def test_unknown_destination_flag_rejected(self):
        with pytest.raises(ValueError, match="unknown destination"):
            plan(TripQuery(destinations=["Japan"]), Settings(), TODAY)

    def test_exclude(self):
        p = plan(TripQuery(exclude=["Cyprus"]), Settings(), TODAY)
        assert p.deal_filter.exclude_destinations == {"LCA", "PFO"}

    def test_alert_rules(self):
        p = plan(parse_query("Thailand 2027 alert under 650"), Settings(alert_under_usd=100), TODAY)
        labels = [r.label for r in p.alert_rules]
        assert labels == ["under 100 USD", "Thailand · under 650 USD"]
        assert p.alert_rules[1].destinations == {"BKK", "HKT", "CNX"}

    def test_group_by_and_tags_validation(self):
        assert plan(TripQuery(when="2027", group_by="none"), Settings(), TODAY).group_by is None
        assert plan(TripQuery(group_by="week"), Settings(), TODAY).group_by == "week"
        with pytest.raises(ValueError):
            plan(TripQuery(tags=["bogus"]), Settings(), TODAY)

    def test_description_and_warnings(self):
        p = planned("Brazil in May 2027 10-14 nights max 1 stop under $900 zzz")
        assert "TLV → Brazil [GIG, GRU]" in p.description
        assert "10-14 nights" in p.description and "max 1 stop" in p.description
        assert p.warnings == ("ignored: 'zzz'",)


class TestMergeAndCli:
    def test_merged_flags_win_and_lists_combine(self):
        base = TripQuery(destinations=["Thailand"], when="2027", tags=["direct"], min_nights=3)
        merged = base.merged(TripQuery(when="2028", tags=["weekend"], direct_only=True))
        assert merged.when == "2028" and merged.min_nights == 3 and merged.direct_only
        assert merged.tags == ["direct", "weekend"]

    def args(self, *argv):
        return trip_query_from_args(build_parser().parse_args(list(argv)))

    def test_flags_override_free_text(self):
        q = self.args("Thailand 2027 5 nights", "--to", "Brazil", "--nights", "7-10", "--when", "may 2027")
        assert q.destinations == ["Brazil"] and q.when == "may 2027"
        assert (q.min_nights, q.max_nights) == (7, 10)

    def test_flags_alone(self):
        q = self.args("--to", "ATH,Rome", "--depart-from", "2027-01-05", "--return-to", "2027-01-20",
                      "--direct-only", "--tag", "weekend", "--alert", "ATH<80")
        assert q.destinations == ["ATH", "Rome"] and q.depart_from == date(2027, 1, 5)
        assert q.return_to == date(2027, 1, 20) and q.direct_only and q.tags == ["weekend"]
        assert q.alert_specs == ["ATH<80"]

    def test_free_text_and_flags_produce_same_plan(self):
        a = plan(self.args("Brazil may 2027 10-14 nights direct"), Settings(), TODAY)
        b = plan(self.args("--to", "Brazil", "--when", "may 2027", "--nights", "10-14", "--direct-only"),
                 Settings(), TODAY)
        assert a.query == b.query and a.deal_filter == b.deal_filter

    def test_alerts_file(self, tmp_path):
        f = tmp_path / "alerts.txt"
        f.write_text("# my alerts\nATH<80\n\nprice-drop Thailand\n")
        assert self.args("--alerts-file", str(f)).alert_specs == ["ATH<80", "price-drop Thailand"]

    def test_explain(self, capsys):
        assert main(["Thailand summer 2027 7-14 nights direct", "--explain", "--today", "2026-12-10"]) == 0
        out = capsys.readouterr().out
        assert "Thailand [BKK, CNX, HKT]" in out and "2027-06-01 → 2027-08-31" in out
        assert "7-14 nights" in out and "direct only" in out

    def test_cli_errors(self, capsys):
        assert main(["--to", "Japan", "--today", "2026-12-10"]) == 2
        assert "unknown destination" in capsys.readouterr().err
        assert main(["--when", "someday"]) == 2
        assert main(["2025", "--today", "2026-12-10"]) == 2

    def test_cli_json_includes_search(self, capsys):
        assert main(["Brazil in May 2027", "--json", "--today", "2026-12-10", "--no-history"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["query"]["destinations"] == ["GIG", "GRU"]
        assert data["search"]["description"].startswith("TLV → Brazil")
        assert data["deals"] and {d["destination"] for d in data["deals"]} <= {"GIG", "GRU"}
