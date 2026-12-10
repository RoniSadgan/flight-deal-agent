"""Secret Flights-style context: tags, value notes, history, flexible deduplicated alerts."""

import json
from datetime import datetime, timedelta

import pytest

from flight_deals.alerts import AlertRule, evaluate_alerts, global_rule, parse_alert_spec
from flight_deals.cli import main
from flight_deals.config import DEFAULT_FX_PER_USD
from flight_deals.context import ALL_TAGS, DealContext, build_context
from flight_deals.history import StateStore, is_meaningful_drop, trip_key
from flight_deals.models import Baggage
from flight_deals.normalize import convert

from .conftest import TODAY, StaticAdapter, make_deal
from .test_agent import agent_with


def usd(deal):
    return convert(deal.price, deal.currency, "USD", DEFAULT_FX_PER_USD)


def tags_of(deals, history=None, today=TODAY):
    ctx = build_context(deals, usd, history, today)
    return [set(ctx[d.dedupe_key].tags) for d in deals]


class TestTags:
    def test_direct_friendly_only_when_close_to_cheapest(self):
        cheap = make_deal("ATH", 100, stops=1, layover_airports=("IST",), depart_in=10)
        close_direct = make_deal("ATH", 112, stops=0, depart_in=11)
        dear_direct = make_deal("ATH", 140, stops=0, depart_in=12)
        t = tags_of([cheap, close_direct, dear_direct])
        assert "direct-friendly" in t[1] and "direct" in t[1]
        assert "direct" in t[2] and "direct-friendly" not in t[2]
        assert "direct" not in t[0]

    def test_trip_shape_tags(self):
        dep = TODAY + timedelta(days=(4 - TODAY.weekday()) % 7 + 7)  # a Friday
        weekend = make_deal("ATH", 90, depart_in=(dep - TODAY).days, days=2)
        long_stay = make_deal("BKK", 500, days=12)
        t = tags_of([weekend, long_stay])
        assert {"short-trip", "weekend"} <= t[0] and "long-stay" not in t[0]
        assert "long-stay" in t[1] and "short-trip" not in t[1]

    def test_bag_included(self):
        t = tags_of([make_deal(baggage_included=Baggage.CABIN_BAG), make_deal("BUD", baggage_included=Baggage.PERSONAL_ITEM)])
        assert "bag-included" in t[0] and "bag-included" not in t[1]

    def test_relative_value(self):
        deals = [make_deal("ATH", p, depart_in=10 + i) for i, p in enumerate([60, 85, 100, 100, 120])]
        ctx = build_context(deals, usd)
        first = ctx[deals[0].dedupe_key]
        assert {"great-value", "cheapest-to-dest"} <= set(first.tags)
        assert first.notes == ("40% below typical for Athens (median $100 over 5 fares)",)
        assert "good-value" in ctx[deals[1].dedupe_key].tags  # 15% below
        assert not {"great-value", "good-value"} & set(ctx[deals[2].dedupe_key].tags)

    def test_relative_value_needs_enough_fares(self):
        deals = [make_deal("ATH", p, depart_in=10 + i) for i, p in enumerate([50, 100, 100])]
        assert not any("great-value" in t for t in tags_of(deals))

    def test_quality_warning(self):
        dep = TODAY + timedelta(days=10)
        bad = make_deal(arrive_at=datetime.combine(dep, datetime.min.time()).replace(hour=23, minute=30))
        assert "quality-warning" in tags_of([bad])[0]

    def test_all_emitted_tags_are_documented(self):
        deals = [make_deal("ATH", 60 + i * 10, depart_in=5 + i, stops=0) for i in range(6)]
        for t in tags_of(deals):
            assert t <= set(ALL_TAGS)

    def test_tags_never_hide_deals_by_default(self):
        deals = [make_deal("ATH", 100, source="a"), make_deal("BUD", 300, days=12, source="a")]
        result = agent_with(StaticAdapter("a", deals)).discover(today=TODAY)
        assert len(result.deals) == 2
        assert "long-stay" in result.context_for(result.deals[1]).tags

    def test_require_tags_is_opt_in(self):
        deals = [make_deal("ATH", 100, stops=0, source="a"), make_deal("BUD", 90, stops=1,
                                                                      layover_airports=("IST",), source="a")]
        result = agent_with(StaticAdapter("a", deals)).discover(today=TODAY, require_tags={"direct"})
        assert [d.destination for d in result.deals] == ["ATH"]


class TestHistory:
    def test_record_and_previous(self):
        store = StateStore(None)
        d = make_deal("ATH", 100)
        store.history.record([d], usd, TODAY)
        prev = store.history.previous(d)
        assert prev.price_usd == 100 and prev.first_seen == TODAY
        assert store.history.previous(d, before=TODAY) is None  # only seen today

    def test_same_day_rerun_compares_with_earlier_day(self):
        store = StateStore(None)
        store.history.record([make_deal("ATH", 120)], usd, TODAY - timedelta(days=2))
        store.history.record([make_deal("ATH", 100)], usd, TODAY)
        store.history.record([make_deal("ATH", 100)], usd, TODAY)  # rerun
        prev = store.history.previous(make_deal("ATH", 100), before=TODAY)
        assert (prev.price_usd, prev.last_seen) == (120, TODAY - timedelta(days=2))

    def test_route_low(self):
        store = StateStore(None)
        store.history.record([make_deal("ATH", 90, depart_in=5), make_deal("ATH", 110, depart_in=9)], usd, TODAY)
        assert store.history.route_low(make_deal("ATH")) == (90, TODAY)

    def test_prune_and_persistence(self, tmp_path):
        path = tmp_path / "s" / "state.json"
        store = StateStore(path)
        store.history.record([make_deal("ATH", 100, depart_in=1, days=2), make_deal("BUD", 80, depart_in=30)],
                             usd, TODAY)
        assert store.history.prune(TODAY + timedelta(days=5)) == 1
        store.save()
        reloaded = StateStore(path)
        assert len(reloaded.history) == 1 and json.loads(path.read_text())["version"] == 1
        assert not list(path.parent.glob(".state-*"))  # no temp files left behind

    def test_bad_state_file(self, tmp_path):
        bad = tmp_path / "state.json"
        bad.write_text("{not json")
        with pytest.raises(ValueError):
            StateStore(bad)
        bad.write_text(json.dumps({"version": 99}))
        with pytest.raises(ValueError):
            StateStore(bad)

    def test_meaningful_drop(self):
        assert is_meaningful_drop(100, 90)
        assert not is_meaningful_drop(100, 97)  # < $5
        assert not is_meaningful_drop(1000, 990)  # < 5%

    def test_price_drop_and_new_low_tags(self):
        store = StateStore(None)
        earlier = TODAY - timedelta(days=1)
        store.history.record([make_deal("ATH", 120), make_deal("ATH", 110, depart_in=20)], usd, earlier)
        now = [make_deal("ATH", 95), make_deal("ATH", 108, depart_in=20)]
        ctx = build_context(now, usd, store.history, TODAY)
        first = ctx[now[0].dedupe_key]
        assert {"price-drop", "new-low"} <= set(first.tags)
        assert any("↓ $25 (21%) since" in n for n in first.notes)
        assert "price-drop" not in ctx[now[1].dedupe_key].tags  # $2 drop is noise

    def test_no_new_low_on_first_ever_run(self):
        ctx = build_context([make_deal("ATH", 50)], usd, StateStore(None).history, TODAY)
        assert "new-low" not in next(iter(ctx.values())).tags


class TestAlertRules:
    @pytest.mark.parametrize("spec, price, dests, trigger, direct, months", [
        ("<100", 100, set(), "below", False, 0),
        ("ATH<80", 80, {"ATH"}, "below", False, 0),
        ("Thailand < 700 direct", 700, {"BKK", "HKT", "CNX"}, "below", True, 0),
        ("BKK under 650 2027-03", 650, {"BKK"}, "below", False, 1),
        ("price-drop Brazil", None, {"GRU", "GIG"}, "price-drop", False, 0),
        ("new-low Europe <150", 150, None, "new-low", False, 0),
        ("below 90 mar-may 2027", 90, set(), "below", False, 3),
    ])
    def test_parse(self, spec, price, dests, trigger, direct, months):
        r = parse_alert_spec(spec, TODAY)
        assert (r.max_price_usd, r.trigger, r.direct_only, len(r.months)) == (price, trigger, direct, months)
        if dests is not None:
            assert set(r.destinations) == dests

    @pytest.mark.parametrize("spec", ["", "Thailand", "ATH<80 someday", "<0"])
    def test_invalid(self, spec):
        with pytest.raises(ValueError):
            parse_alert_spec(spec, TODAY)

    def test_labels(self):
        assert parse_alert_spec("Thailand<700 direct", TODAY).label == "Thailand · under 700 USD · direct"
        assert parse_alert_spec("price-drop Brazil", TODAY).label == "price-drop · Brazil"
        assert global_rule(100).label == "under 100 USD"

    def test_matching(self):
        rule = parse_alert_spec("ATH<100 direct 2026-12", TODAY)
        ok = make_deal("ATH", 90, stops=0, depart_in=10)
        assert rule.matches(ok, 90)
        assert not rule.matches(ok, 100)  # strictly under
        assert not rule.matches(make_deal("BUD", 90, stops=0, depart_in=10), 90)
        assert not rule.matches(make_deal("ATH", 90, stops=1, layover_airports=("IST",), depart_in=10), 90)
        assert not rule.matches(make_deal("ATH", 90, stops=0, depart_in=40), 90)  # January

    def test_change_trigger_needs_tag(self):
        rule = parse_alert_spec("price-drop", TODAY)
        d = make_deal()
        assert not rule.matches(d, 100, DealContext())
        assert rule.matches(d, 100, DealContext(tags=("price-drop",)))


class TestAlertDedup:
    def test_new_repeat_improved_and_reminder(self):
        log = StateStore(None).alert_log
        d = make_deal("ATH", 100)
        assert log.status("r", d, 100, TODAY) == "new"
        log.record("r", d, 100, TODAY)
        assert log.status("r", d, 100, TODAY + timedelta(days=1)) == "repeat"
        assert log.status("r", d, 98, TODAY + timedelta(days=1)) == "repeat"  # not meaningful
        assert log.status("r", d, 85, TODAY + timedelta(days=1)) == "improved"
        assert log.status("r", d, 100, TODAY + timedelta(days=7)) == "new"  # reminder due
        assert log.status("other-rule", d, 100, TODAY) == "new"

    def test_evaluate_records_and_suppresses(self):
        store = StateStore(None)
        rules = [global_rule(150), parse_alert_spec("ATH<120", TODAY)]
        deals = [make_deal("ATH", 100), make_deal("BUD", 140)]
        first = evaluate_alerts(rules, deals, usd, alert_log=store.alert_log, today=TODAY)
        assert [m.status for m in first.matches] == ["new", "new", "new"]
        assert len(first.by_deal()) == 2 and first.by_deal()[0].rule_labels == ["under 150 USD", "Athens · under 120 USD"]
        second = evaluate_alerts(rules, deals, usd, alert_log=store.alert_log, today=TODAY)
        assert not second.fresh and len(second.repeats) == 3

    def test_record_false_does_not_remember(self):
        store = StateStore(None)
        evaluate_alerts([global_rule(150)], [make_deal()], usd, alert_log=store.alert_log, today=TODAY, record=False)
        assert len(store.alert_log) == 0

    def test_without_log_everything_is_new(self):
        report = evaluate_alerts([global_rule(150)], [make_deal()], usd)
        assert [m.status for m in report.matches] == ["new"]

    def test_agent_runs_with_state(self):
        store = StateStore(None)
        day1 = [make_deal("ATH", 120, source="a"), make_deal("BUD", 200, source="a")]
        agent = agent_with(StaticAdapter("a", day1))
        agent.state = store
        rules = [parse_alert_spec("price-drop", TODAY), global_rule(130)]
        r1 = agent.discover(today=TODAY, alert_rules=rules)
        assert [m.status for m in r1.alert_matches] == ["new"]  # ATH < 130; no drops yet
        assert r1.history_size == 2

        day2 = [make_deal("ATH", 95, source="a"), make_deal("BUD", 200, source="a")]
        agent.adapters = [StaticAdapter("a", day2)]
        r2 = agent.discover(today=TODAY + timedelta(days=1), alert_rules=rules)
        ath = r2.deals[0]
        assert "price-drop" in r2.context_for(ath).tags
        entry = r2.alert_report.by_deal()[0]
        assert entry.status == "improved"  # under-130 alert got cheaper; price-drop alert is new
        assert {m.status for m in entry.matches} == {"improved", "new"}

        r3 = agent.discover(today=TODAY + timedelta(days=1), alert_rules=rules)
        assert all(m.status == "repeat" for m in r3.alert_matches)

    def test_alert_rule_ids_deduplicated(self):
        agent = agent_with(StaticAdapter("a", [make_deal("ATH", 50, source="a")]), alert_under_usd=100)
        result = agent.discover(today=TODAY, alert_rules=[global_rule(100)])
        assert len(result.alert_rules) == 1 and len(result.alert_matches) == 1


class TestCliAlertsAndTags:
    def run(self, capsys, *argv):
        assert main(list(argv)) == 0
        return capsys.readouterr().out

    def test_repeated_runs_do_not_spam(self, capsys):
        args = ["--today", "2026-12-10", "--alert-under", "70", "--alert", "Cyprus<60", "--limit", "5"]
        first = self.run(capsys, *args)
        assert "Alerts: " in first and "[NEW" in first
        second = self.run(capsys, *args)
        assert "Alerts: 0 new" in second and "already reported" in second and "[NEW" not in second
        shown = self.run(capsys, *args, "--show-repeat-alerts")
        assert "[seen" in shown

    def test_no_history_never_dedupes(self, capsys, isolated_state):
        args = ["--today", "2026-12-10", "--alert-under", "70", "--no-history", "--limit", "3"]
        self.run(capsys, *args)
        assert "already reported" not in self.run(capsys, *args)
        assert not isolated_state.exists()

    def test_price_drop_across_days(self, capsys):
        base = ["Thailand", "--when", "feb 2027", "--today"]
        self.run(capsys, *base, "2026-12-10", "--limit", "3")
        out = self.run(capsys, *base, "2026-12-12", "--json", "--limit", "500")
        deals = json.loads(out)["deals"]
        drops = [d for d in deals if "price-drop" in d["tags"]]
        assert drops and all(any("since 2026-12-10" in n for n in d["value_notes"]) for d in drops)

    def test_tag_filter_flag(self, capsys):
        out = self.run(capsys, "--today", "2026-12-10", "--tag", "direct-friendly", "--json", "--limit", "500",
                       "--no-history")
        deals = json.loads(out)["deals"]
        assert deals and all("direct-friendly" in d["tags"] for d in deals)

    def test_table_shows_tags_and_alert_status(self, capsys):
        out = self.run(capsys, "--today", "2026-12-10", "--limit", "5", "--alert", "Europe<70 direct")
        assert "[direct-friendly" in out or "cheapest-to-dest" in out
        assert "Europe · under 70 USD · direct" in out

    def test_json_alert_matches(self, capsys):
        out = self.run(capsys, "--today", "2026-12-10", "--alert", "ATH<200", "--alerts-only", "--json")
        data = json.loads(out)["alerts"]
        assert data["rules"][0]["label"] == "Athens · under 200 USD"
        assert data["matches"] and all(m["destination"] == "ATH" and m["status"] == "new" for m in data["matches"])


def test_trip_key_includes_stops():
    assert trip_key(make_deal(stops=0)) != trip_key(make_deal(stops=1, layover_airports=("IST",)))
    assert trip_key(make_deal()).endswith("-?")


def test_alert_rule_validation():
    with pytest.raises(ValueError):
        AlertRule(spec="x", trigger="sometimes", max_price_usd=10)
