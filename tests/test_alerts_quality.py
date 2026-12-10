"""Price-alert thresholds and practical trip-quality checks."""

import json
from datetime import datetime

import pytest

from flight_deals.cli import main
from flight_deals.config import Settings
from flight_deals.formatting import ground_label, times_label
from flight_deals.quality import QualityRules, quality_notes

from .conftest import TODAY, StaticAdapter, make_deal
from .test_agent import agent_with


def timed(arrive: str, leave: str, days: int = 2, depart_in: int = 10, **kw):
    """Deal whose outbound lands at `arrive` on day 0 and return leaves at `leave` on the last day."""
    base = make_deal(depart_in=depart_in, days=days)
    a = datetime.combine(base.departure_date, datetime.strptime(arrive, "%H:%M").time())
    r = datetime.combine(base.return_date, datetime.strptime(leave, "%H:%M").time())
    return make_deal(depart_in=depart_in, days=days, arrive_at=a, return_depart_at=r, **kw)


class TestEffectiveDays:
    def test_computed_from_destination_times(self):
        assert timed("12:00", "12:00", days=3).effective_days == 3.0
        assert timed("23:40", "06:15", days=2).effective_days == 1.3

    def test_unknown_without_times(self):
        d = make_deal()
        assert d.effective_days is None and ground_label(d) == "-" and times_label(d) == ""

    def test_labels(self):
        d = timed("23:40", "06:15")
        assert ground_label(d) == "1.3d"
        assert times_label(d) == "lands 23:40, leaves 06:15"
        assert d.to_dict()["effective_days"] == 1.3

    def test_return_must_leave_after_arrival(self):
        with pytest.raises(ValueError):
            timed("20:00", "10:00", days=0)

    def test_depart_at_must_match_departure_date(self):
        with pytest.raises(ValueError):
            make_deal(depart_in=10, depart_at=datetime(2030, 1, 1, 10, 0))


class TestQualityNotes:
    def test_bad_two_day_trip_stands_out(self):
        notes = quality_notes(timed("23:40", "06:15", days=2))
        assert "late arrival 23:40" in notes
        assert "early return flight 06:15" in notes

    def test_red_eye_arrival(self):
        notes = quality_notes(timed("03:00", "12:00", days=3))
        assert notes == ["red-eye arrival 03:00"]

    def test_short_stay_when_connection_lands_next_day(self):
        from datetime import timedelta

        base = make_deal(days=3)
        arrive = datetime.combine(base.departure_date + timedelta(days=1), datetime.min.time()).replace(hour=22)
        leave = datetime.combine(base.return_date, datetime.min.time()).replace(hour=6)
        d = make_deal(days=3, arrive_at=arrive, return_depart_at=leave)
        assert d.effective_days == 1.3
        assert quality_notes(d) == ["late arrival 22:00", "early return flight 06:00",
                                    "only 1.3d on the ground"]

    def test_good_trip_has_no_notes(self):
        assert quality_notes(timed("11:00", "18:00", days=4)) == []

    def test_no_times_no_notes(self):
        assert quality_notes(make_deal()) == []

    def test_long_layover(self):
        d = make_deal(stops=1, layover_airports=("IST",), layover_minutes=(420,))
        assert quality_notes(d) == ["long layover 7h 00m at IST"]

    def test_rules_are_configurable(self):
        d = timed("21:00", "09:00")
        assert quality_notes(d) == []
        assert "late arrival 21:00" in quality_notes(d, QualityRules(late_arrival_hour=21))


class TestPriceAlerts:
    def deals(self):
        return [
            make_deal("ATH", 60, source="a", depart_in=10),
            make_deal("BUD", 99.99, source="a", depart_in=11),
            make_deal("LCA", 100, source="a", depart_in=12),  # not *under* 100
            make_deal("BCN", 333, currency="ILS", source="a", depart_in=13),  # = 90 USD
            make_deal("FCO", 150, source="a", depart_in=14),
        ]

    def test_flags_deals_strictly_under_threshold_in_usd(self):
        result = agent_with(StaticAdapter("a", self.deals())).discover(today=TODAY, alert_under_usd=100)
        assert [d.destination for d in result.alerts] == ["ATH", "BCN", "BUD"]
        assert result.alert_under_usd == 100
        assert [d.destination for d in result.deals if result.is_alert(d)] == ["ATH", "BCN", "BUD"]

    def test_threshold_applies_in_usd_even_when_displaying_ils(self):
        agent = agent_with(StaticAdapter("a", self.deals()), currency="ILS")
        result = agent.discover(today=TODAY, alert_under_usd=100)
        assert {d.destination for d in result.alerts} == {"ATH", "BCN", "BUD"}
        assert all(d.currency == "ILS" for d in result.alerts)

    def test_alerts_only(self):
        result = agent_with(StaticAdapter("a", self.deals())).discover(
            today=TODAY, alert_under_usd=100, alerts_only=True)
        assert {d.destination for d in result.deals} == {"ATH", "BCN", "BUD"}
        assert result.total_matches == 3

    def test_alerts_only_requires_threshold(self):
        with pytest.raises(ValueError):
            agent_with(StaticAdapter("a", self.deals())).discover(today=TODAY, alerts_only=True)

    def test_alerts_are_not_truncated_by_limit(self):
        result = agent_with(StaticAdapter("a", self.deals())).discover(
            today=TODAY, alert_under_usd=100, limit=1)
        assert len(result.deals) == 1 and len(result.alerts) == 3

    def test_no_threshold_no_alerts(self):
        result = agent_with(StaticAdapter("a", self.deals())).discover(today=TODAY)
        assert result.alerts == [] and result.alert_under_usd is None

    def test_settings_default_threshold_and_validation(self):
        result = agent_with(StaticAdapter("a", self.deals()), alert_under_usd=70).discover(today=TODAY)
        assert [d.destination for d in result.alerts] == ["ATH"]
        assert Settings.from_env({"FLIGHT_DEALS_ALERT_UNDER_USD": "85"}).alert_under_usd == 85
        with pytest.raises(ValueError):
            Settings(alert_under_usd=0)

    def test_alerts_respect_filters(self):
        from flight_deals.filters import DealFilter

        result = agent_with(StaticAdapter("a", self.deals())).discover(
            today=TODAY, alert_under_usd=100, deal_filter=DealFilter(exclude_destinations=frozenset({"ATH"})))
        assert "ATH" not in {d.destination for d in result.alerts}

    def test_cli_alert_section_and_json(self, capsys):
        assert main(["--today", "2026-12-10", "--alert-under", "80", "--limit", "5"]) == 0
        out = capsys.readouterr().out
        assert "price alert: under 80 USD round-trip" in out
        assert "Price alerts:" in out and "round-trip deal(s) under 80 USD" in out

        assert main(["--today", "2026-12-10", "--alert-under", "80", "--alerts-only", "--json",
                     "--currency", "EUR"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["alerts"]["under_usd"] == 80
        assert data["deals"] and all(d["price_alert"] for d in data["deals"])
        assert all(d["price"] / 0.92 < 80 for d in data["deals"])

    def test_cli_alerts_only_without_threshold_errors(self, capsys):
        assert main(["--alerts-only"]) == 2
        assert "--alert-under" in capsys.readouterr().err
