"""
Tests for calendar_dates.parse_when / parse_time / format_when / strip_spans
(PLAN_calendar.md, Phase 1). "Today" is fixed at Wednesday 23 December 2026,
so dates with no year roll over into 2027.
"""

from datetime import date, time

import pytest

from localist.calendar_dates import format_when, parse_time, parse_when, strip_spans

WED = date(2026, 12, 23)


# (text, expected date, expected time or None, expected leftover text)
CASES = [
    # relative days
    ("call mom today", date(2026, 12, 23), None, "call mom"),
    ("call mom tomorrow", date(2026, 12, 24), None, "call mom"),
    ("call mom tmrw", date(2026, 12, 24), None, "call mom"),
    ("dinner tonight", date(2026, 12, 23), time(20, 0), "dinner"),
    ("dinner tonight at 7:30pm", date(2026, 12, 23), time(19, 30), "dinner"),
    ("the day after tomorrow pick up the car", date(2026, 12, 25), None, "pick up the car"),
    ("day after tomorrow", date(2026, 12, 25), None, ""),
    ("what did I have yesterday", date(2026, 12, 22), None, "what did I have"),
    ("pay rent in 3 days", date(2026, 12, 26), None, "pay rent"),
    ("pay rent in two weeks", date(2027, 1, 6), None, "pay rent"),
    ("in a week check the oil", date(2026, 12, 30), None, "check the oil"),
    ("renew in 2 months", date(2027, 2, 23), None, "renew"),
    ("renew in one month", date(2027, 1, 23), None, "renew"),
    ("plan the trip next week", date(2026, 12, 30), None, "plan the trip"),
    # weekdays (today is Wednesday)
    ("call the dentist on Friday at 3pm", date(2026, 12, 25), time(15, 0), "call the dentist"),
    ("call the dentist Friday", date(2026, 12, 25), None, "call the dentist"),
    ("this Friday", date(2026, 12, 25), None, ""),
    ("next Friday", date(2027, 1, 1), None, ""),
    ("next Monday", date(2026, 12, 28), None, ""),
    ("next Saturday", date(2027, 1, 2), None, ""),
    ("next Sunday", date(2026, 12, 27), None, ""),
    ("on Wednesday", date(2026, 12, 23), None, ""),
    ("next wednesday", date(2026, 12, 30), None, ""),
    ("by Tuesday send the invoice", date(2026, 12, 29), None, "send the invoice"),
    ("coming Thursday", date(2026, 12, 24), None, ""),
    # written dates
    ("Sam's birthday is March 4", date(2027, 3, 4), None, "Sam's birthday is"),
    ("Sam's birthday is on March 4th", date(2027, 3, 4), None, "Sam's birthday is"),
    ("party Jan 5", date(2027, 1, 5), None, "party"),
    ("party Jan. 5th, 2028", date(2028, 1, 5), None, "party"),
    ("party January 5 2027 at 6pm", date(2027, 1, 5), time(18, 0), "party"),
    ("party on December 31", date(2026, 12, 31), None, "party"),
    ("party on December 23", date(2026, 12, 23), None, "party"),
    ("party on December 22", date(2027, 12, 22), None, "party"),
    ("Sept 9 exam", date(2027, 9, 9), None, "exam"),
    ("5 January", date(2027, 1, 5), None, ""),
    ("the 5th of January at noon", date(2027, 1, 5), time(12, 0), ""),
    ("on the 12th of March", date(2027, 3, 12), None, ""),
    ("may 5 graduation", date(2027, 5, 5), None, "graduation"),
    ("Feb 29", date(2028, 2, 29), None, ""),
    # ordinal day only
    ("remind me on the 28th", date(2026, 12, 28), None, "remind me"),
    ("the 2nd", date(2027, 1, 2), None, ""),
    ("the 23rd", date(2026, 12, 23), None, ""),
    # numeric
    ("1/5 doctor", date(2027, 1, 5), None, "doctor"),
    ("doctor 1/5/27", date(2027, 1, 5), None, "doctor"),
    ("doctor on 1/5/2028", date(2028, 1, 5), None, "doctor"),
    ("doctor 12/24", date(2026, 12, 24), None, "doctor"),
    ("deadline 2027-02-03 at 15:30", date(2027, 2, 3), time(15, 30), "deadline"),
    # times
    ("meeting tomorrow at 9am", date(2026, 12, 24), time(9, 0), "meeting"),
    ("meeting tomorrow at 9 a.m.", date(2026, 12, 24), time(9, 0), "meeting"),
    ("meeting tomorrow 12:15", date(2026, 12, 24), time(12, 15), "meeting"),
    ("meeting tomorrow at 12am", date(2026, 12, 24), time(0, 0), "meeting"),
    ("meeting tomorrow at 12pm", date(2026, 12, 24), time(12, 0), "meeting"),
    ("meeting tomorrow at 7", date(2026, 12, 24), time(7, 0), "meeting"),
    ("meeting tomorrow at 3", date(2026, 12, 24), time(15, 0), "meeting"),
    ("meeting tomorrow at midnight", date(2026, 12, 24), time(0, 0), "meeting"),
    ("meeting tomorrow morning", date(2026, 12, 24), time(9, 0), "meeting"),
    ("meeting tomorrow in the afternoon", date(2026, 12, 24), time(15, 0), "meeting"),
    ("meeting Friday evening", date(2026, 12, 25), time(18, 0), "meeting"),
    ("at 3pm on Friday call the bank", date(2026, 12, 25), time(15, 0), "call the bank"),
]


@pytest.mark.parametrize("text, expected_date, expected_time, leftover", CASES)
def test_parse_when(text, expected_date, expected_time, leftover):
    when = parse_when(text, WED)
    assert when is not None, text
    assert when.date == expected_date
    assert when.time == expected_time
    assert strip_spans(text, when.spans) == leftover


@pytest.mark.parametrize("text", [
    "remind me what we planned",
    "at 3pm",
    "call mom",
    "I sat on the sun deck on wed",
    "add 1/2 cup",          # day 2 of January would be a misread; see below
    "the 31st of nothing",
    "in many days",
    "may I ask something",
    "2027-02-30",
    "13/40",
])
def test_no_date(text):
    when = parse_when(text, WED)
    if text == "add 1/2 cup":
        # Known limit: a fraction reads as month/day. Left in on purpose
        # (a gate in Phase 3 needs a save phrase too) and pinned here so a
        # change is noticed.
        assert when is not None and when.date == date(2027, 1, 2)
        return
    if text == "the 31st of nothing":
        # December has a 31st, so this is the 31st of this month.
        assert when is not None and when.date == date(2026, 12, 31)
        return
    assert when is None, (text, when)


def test_ordinal_day_skips_short_month():
    # From 31 January, "the 30th" can't be in February; it is 30 March.
    assert parse_when("the 30th", date(2027, 1, 31)).date == date(2027, 3, 30)
    # From 15 January, "the 30th" is this month.
    assert parse_when("the 30th", date(2027, 1, 15)).date == date(2027, 1, 30)


def test_next_weekday_from_sunday():
    # Weeks run Sunday to Saturday, so on a Sunday this week's Friday is 5
    # days off and "next Friday" is the one after. Ambiguous in speech; the
    # saved-entry card shows the date, so a misreading gets caught.
    sunday = date(2027, 1, 3)
    assert parse_when("Friday", sunday).date == date(2027, 1, 8)
    assert parse_when("next Friday", sunday).date == date(2027, 1, 15)
    assert parse_when("next Sunday", sunday).date == date(2027, 1, 10)
    assert parse_when("Sunday", sunday).date == sunday


def test_next_weekday_from_saturday():
    saturday = date(2027, 1, 2)
    assert parse_when("next Monday", saturday).date == date(2027, 1, 4)
    assert parse_when("next Saturday", saturday).date == date(2027, 1, 9)


def test_in_months_clamps_to_month_end():
    assert parse_when("in 1 month", date(2027, 1, 31)).date == date(2027, 2, 28)


def test_first_date_wins():
    when = parse_when("move it from Friday to Monday", WED)
    assert when.date == date(2026, 12, 25)


def test_tonight_with_explicit_time_keeps_explicit_time():
    assert parse_when("tonight at 9pm", WED).time == time(21, 0)


class TestParseTime:

    def test_time_alone(self):
        value, span = parse_time("at 3:45 pm please")
        assert value == time(15, 45)
        assert span == (0, 10)

    def test_excluded_span_is_skipped(self):
        assert parse_time("15:00", exclude=(0, 5)) is None

    @pytest.mark.parametrize("text", ["at 13pm", "at 99:00", "at 0", "at 50 percent", "no time here"])
    def test_not_a_time(self, text):
        assert parse_time(text) is None


class TestFormatWhen:

    def test_date_only(self):
        assert format_when(date(2027, 1, 8)) == "Friday, January 8, 2027"

    def test_with_time(self):
        assert format_when(date(2027, 1, 8), time(15, 0)) == "Friday, January 8, 2027 at 3:00 PM"
        assert format_when(date(2027, 1, 8), time(0, 5)) == "Friday, January 8, 2027 at 12:05 AM"
        assert format_when(date(2027, 1, 8), time(12, 30)) == "Friday, January 8, 2027 at 12:30 PM"


def test_strip_spans_tidies_spacing_and_punctuation():
    assert strip_spans("remind me, on Friday, to call", ((10, 20),)) == "remind me, to call"
    assert strip_spans("  x  ", ()) == "x"
