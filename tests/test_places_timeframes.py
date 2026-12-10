from datetime import date

import pytest

from flight_deals.places import display_name, find_places, resolve_place
from flight_deals.timeframes import parse_nights, parse_when

TODAY = date(2026, 12, 10)


class TestResolvePlace:
    @pytest.mark.parametrize("term, kind, codes", [
        ("Thailand", "country", {"BKK", "HKT", "CNX"}),
        ("brazil", "country", {"GRU", "GIG"}),
        ("Brasil", "country", {"GRU", "GIG"}),
        ("UK", "country", {"LHR", "LTN"}),
        ("London", "city", {"LHR", "LTN"}),
        ("london luton", "airport", {"LTN"}),
        ("ath", "airport", {"ATH"}),
        ("BKK", "airport", {"BKK"}),
        ("Rio", "city", {"GIG"}),
        ("South America", "region", {"GRU", "GIG"}),
        ("everywhere", "everywhere", set()),
        ("  Anywhere ", "everywhere", set()),
    ])
    def test_known(self, term, kind, codes):
        match = resolve_place(term)
        assert match is not None and match.kind == kind and set(match.codes) == codes

    def test_region_europe_is_broad(self):
        codes = resolve_place("Europe").codes
        assert {"ATH", "BCN", "LHR", "IST"} <= codes and "BKK" not in codes

    @pytest.mark.parametrize("term", ["Japan", "Atlantis", "", "XYZ"])
    def test_unknown(self, term):
        assert resolve_place(term) is None

    def test_display_name(self):
        assert display_name("LTN") == "London Luton"
        assert display_name("hkt") == "Phuket"
        assert display_name("ZZZ") == "ZZZ"


class TestFindPlaces:
    def test_longest_match_wins(self):
        [(_, _, m)] = find_places("cheap flights to south america please")
        assert m.label == "South America"

    def test_multiple_and_codes(self):
        labels = [m.label for _, _, m in find_places("Thailand or BKK or Rome")]
        assert labels == ["Thailand", "Bangkok", "Rome"]

    def test_lowercase_code_inside_words_ignored(self):
        assert find_places("bath towels") == []


class TestParseWhen:
    @pytest.mark.parametrize("text, start, end", [
        ("2027", date(2027, 1, 1), date(2027, 12, 31)),
        ("2027-03", date(2027, 3, 1), date(2027, 3, 31)),
        ("03/2027", date(2027, 3, 1), date(2027, 3, 31)),
        ("March 2027", date(2027, 3, 1), date(2027, 3, 31)),
        ("feb 2028", date(2028, 2, 1), date(2028, 2, 29)),
        ("mar-may 2027", date(2027, 3, 1), date(2027, 5, 31)),
        ("March to May 2027", date(2027, 3, 1), date(2027, 5, 31)),
        ("nov-feb 2027", date(2026, 11, 1), date(2027, 2, 28)),
        ("summer 2027", date(2027, 6, 1), date(2027, 8, 31)),
        ("winter 2027", date(2027, 12, 1), date(2028, 2, 29)),
        ("2027-03-01..2027-03-20", date(2027, 3, 1), date(2027, 3, 20)),
        ("2027-03-01 to 2027-03-20", date(2027, 3, 1), date(2027, 3, 20)),
        ("next 3 months", TODAY, date(2027, 3, 10)),
        ("next 30 days", TODAY, date(2027, 1, 9)),
        ("next 2 weeks", TODAY, date(2026, 12, 24)),
        ("next month", date(2027, 1, 1), date(2027, 1, 31)),
        ("this month", TODAY, date(2026, 12, 31)),
        ("next year", date(2027, 1, 1), date(2027, 12, 31)),
    ])
    def test_forms(self, text, start, end):
        tf = parse_when(text, TODAY)
        assert (tf.start, tf.end) == (start, end)

    def test_month_without_year_is_next_occurrence(self):
        assert parse_when("march", TODAY).start == date(2027, 3, 1)
        assert parse_when("december", TODAY).start == date(2026, 12, 1)  # current month counts

    def test_season_without_year_is_upcoming(self):
        assert parse_when("summer", TODAY).start == date(2027, 6, 1)
        assert parse_when("winter", TODAY).start == date(2026, 12, 1)  # we're in it

    def test_labels(self):
        assert parse_when("mar-may 2027", TODAY).label == "Mar 2027–May 2027"
        assert parse_when("2027", TODAY).days == 365

    @pytest.mark.parametrize("text", ["someday", "2027-13", "", "2027-03-10..2027-03-01"])
    def test_invalid(self, text):
        with pytest.raises(ValueError):
            parse_when(text, TODAY)


@pytest.mark.parametrize("text, expected", [("7-14", (7, 14)), ("5", (5, 5)), (" 3 to 4 ", (3, 4)), ("2..3", (2, 3))])
def test_parse_nights(text, expected):
    assert parse_nights(text) == expected


@pytest.mark.parametrize("text", ["14-7", "a week", ""])
def test_parse_nights_invalid(text):
    with pytest.raises(ValueError):
        parse_nights(text)
