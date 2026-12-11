"""Charge tests. The 5 hand-computed cases (approved by hand) are the heart of this file.

TEST_POLICY has the same numbers as the sample data/policy.yaml, but it is written out here so
these tests do not change if someone edits the sample policy.
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from core.charges import (
    NOT_LOADED_REASON,
    ChargeError,
    calc_charges,
    chargeable_days,
    days_used,
    free_time_status,
    parse_charge_policy,
    size_class,
)
from core.policy import load_policy
from core.timeline import TimelineEvent, build_timeline

TEST_POLICY = {
    "currency": "USD",
    "free_days": {"import": 4, "export": 3},
    "daily_rates": {"20": 35, "40": 70},
    "escalation": {"after_chargeable_days": 5, "daily_rates": {"20": 70, "40": 140}},
    "size_class_by_length_code": {"2": "20", "4": "40", "L": "40"},
}


def dt(day, hour=0, minute=0, month=3):
    return datetime(2026, month, day, hour, minute)


def timeline(direction, iso_type, start_kind, start, end_kind=None, end=None, as_of=None):
    """A Timeline with a start event and (optionally) an end event."""
    events = [TimelineEvent(event_type=start_kind, timestamp=start)]
    if end is not None:
        events.append(TimelineEvent(event_type=end_kind, timestamp=end))
    return build_timeline("CSQU3054383", direction, events, as_of or end or dt(30),
                          iso_type=iso_type)


# ---------------------------------------------------------------------------------------
# The 5 hand-computed cases. Mon 2026-03-02 is the start of the week. Free days: import 4,
# export 3. Rates 20 ft: 35 (then 70 after 5 chargeable days). 40 ft: 70 (then 140).
# ---------------------------------------------------------------------------------------
CASES = [
    # id, timeline args, days_used, free, chargeable, base_days, esc_days, total, ongoing
    ("1 inside free time",
     dict(direction="import", iso_type="22G1", start_kind="discharged", start=dt(2, 14),
          end_kind="gate_out", end=dt(4, 9)),
     2, 4, 0, 0, 0, "0.00", False),
    ("2 exactly the last free day (export, late-night gate-in)",
     dict(direction="export", iso_type="42G1", start_kind="gate_in", start=dt(2, 23, 50),
          end_kind="loaded", end=dt(5, 0, 20)),
     3, 3, 0, 0, 0, "0.00", False),
    ("3 one day over",
     dict(direction="import", iso_type="42G1", start_kind="discharged", start=dt(2, 8),
          end_kind="gate_out", end=dt(7, 6)),
     5, 4, 1, 1, 0, "70.00", False),
    ("4 long dwell reaches the escalation tier",
     dict(direction="import", iso_type="22G1", start_kind="discharged", start=dt(2, 11),
          end_kind="gate_out", end=dt(17, 16)),
     15, 4, 11, 5, 6, "595.00", False),  # 5 x 35 + 6 x 70 = 175 + 420
    ("5 missing gate-out (still in the yard, as_of Tue 03-10 09:00)",
     dict(direction="import", iso_type="42G1", start_kind="discharged", start=dt(4, 16),
          as_of=dt(10, 9)),
     6, 4, 2, 2, 0, "140.00", True),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_hand_computed_charge_cases(case):
    _, args, used, free, chargeable, base, esc, total, ongoing = case
    result = calc_charges(timeline(**args), TEST_POLICY)
    assert (result.free_days, result.days_used, result.chargeable_days) == (free, used, chargeable)
    assert (result.base_days, result.escalated_days) == (base, esc)
    assert result.total == Decimal(total)
    assert result.ongoing is ongoing
    assert result.currency == "USD"


def test_breakdown_fields_for_the_long_dwell_case():
    r = calc_charges(timeline(**CASES[3][1]), TEST_POLICY)
    assert (r.size_class, r.base_rate, r.escalated_rate) == ("20", Decimal("35"), Decimal("70"))
    assert r.direction == "import" and r.container_no == "CSQU3054383"
    assert r.dwell_start == dt(2, 11) and r.dwell_end == dt(17, 16)


def test_ongoing_charge_ends_at_as_of_not_later():
    args = dict(CASES[4][1])
    r = calc_charges(timeline(**args), TEST_POLICY)
    assert r.dwell_end == dt(10, 9) and r.ongoing
    later = dict(args, as_of=dt(11, 9))  # one more day in the yard: one more chargeable day
    assert calc_charges(timeline(**later), TEST_POLICY).total == Decimal("210.00")


# ------------------------------------------------------------------ the shared day counter
@pytest.mark.parametrize("start,end,expected", [
    (dt(2, 22, 30), dt(2, 23, 0), 0),  # same calendar day
    (dt(2, 22, 30), dt(3, 0, 15), 1),  # 1h45 later, but already the next calendar date
    (dt(2, 22, 30), dt(6, 0, 15), 4),  # Mon 22:30 -> Fri 00:15 (the README example)
    (dt(2, 0, 0), dt(3, 0, 0), 1),  # exactly midnight is the next day
    (dt(2, 23, 59), dt(3, 0, 0), 1),
    (dt(2, 6, 0), dt(2, 6, 0), 0),  # zero dwell
    (dt(28, month=2), dt(1, month=3), 1),  # month boundary (2026 is not a leap year)
    (datetime(2028, 2, 28, 10), datetime(2028, 3, 1, 10), 2),  # leap year: Feb 29 exists
    (datetime(2026, 12, 30, 23), datetime(2027, 1, 2, 1), 3),  # year boundary
    (dt(5), dt(2), 0),  # end before start never gives negative days
])
def test_days_used(start, end, expected):
    assert days_used(start, end) == expected


def test_days_used_ignores_time_of_day_only_the_date_matters():
    assert days_used(dt(2, 0, 1), dt(4, 23, 59)) == days_used(dt(2, 23, 59), dt(4, 0, 1)) == 2


def test_chargeable_days():
    assert [chargeable_days(u, 4) for u in (0, 3, 4, 5, 15)] == [0, 0, 0, 1, 11]


def test_calc_charges_uses_the_shared_day_counter(monkeypatch):
    import core.charges as charges

    monkeypatch.setattr(charges, "days_used", lambda start, end: 7)  # pretend 7 days
    r = calc_charges(timeline(**CASES[0][1]), TEST_POLICY)
    assert r.days_used == 7 and r.chargeable_days == 3 and r.total == Decimal("105.00")


# ------------------------------------------------------------------ escalation + money
def test_escalation_boundary_5th_chargeable_day_is_base_6th_is_escalated():
    # 20 ft, free 4: ending Mar 11 = 9 days used = 5 chargeable; Mar 12 = 10 used = 6 chargeable
    for end_day, total in ((11, "175.00"), (12, "245.00")):
        args = dict(CASES[0][1], start=dt(2, 14), end=dt(end_day, 9))
        assert calc_charges(timeline(**args), TEST_POLICY).total == Decimal(total)


def test_no_escalation_block_means_one_rate_forever():
    policy = {k: v for k, v in TEST_POLICY.items() if k != "escalation"}
    r = calc_charges(timeline(**CASES[3][1]), policy)
    assert (r.base_days, r.escalated_days, r.escalated_rate) == (11, 0, None)
    assert r.total == Decimal("385.00")  # 11 x 35


def test_decimal_rates_are_exact_and_money_is_never_a_float():
    policy = dict(TEST_POLICY, daily_rates={"20": 35.5, "40": 70.25}, escalation=None)
    r = calc_charges(timeline(**CASES[3][1]), policy)  # 11 chargeable days, 20 ft
    assert r.total == Decimal("390.50") and r.base_rate == Decimal("35.5")
    for value in (r.total, r.base_rate):
        assert isinstance(value, Decimal) and not isinstance(value, float)


def test_total_is_rounded_to_cents():
    policy = dict(TEST_POLICY, daily_rates={"20": "0.005", "40": 70}, escalation=None)
    r = calc_charges(timeline(**CASES[2][1] | {"iso_type": "22G1"}), policy)  # 1 chargeable day
    assert r.total == Decimal("0.01")  # 0.005 rounds half up


# ------------------------------------------------------------------ edge cases and errors
def test_clock_not_started_gives_zero_with_a_note():
    t = build_timeline("CSQU3054383", "import", [], dt(10), iso_type="22G1")
    r = calc_charges(t, TEST_POLICY)
    assert r.total == Decimal("0.00") and r.days_used == 0 and r.note and not r.ongoing


def test_as_of_before_the_start_event_ignores_it():
    args = dict(CASES[2][1], as_of=dt(1))  # the discharge happens after as_of
    r = calc_charges(timeline(**{**args, "end_kind": None, "end": None}), TEST_POLICY)
    assert r.total == Decimal("0.00") and r.note


def test_export_without_gate_in_has_no_charge():
    t = build_timeline("CSQU3054383", "export",
                       [TimelineEvent(event_type="load_listed", timestamp=dt(1))],
                       dt(10), iso_type="42G1")
    assert calc_charges(t, TEST_POLICY).total == Decimal("0.00")


@pytest.mark.parametrize("iso_type", [None, "", "99X9", "7G1X"])
def test_unknown_size_class_raises_instead_of_guessing(iso_type):
    t = timeline(**dict(CASES[0][1], iso_type=iso_type))
    with pytest.raises(ChargeError, match="size class"):
        calc_charges(t, TEST_POLICY)


def test_unknown_direction_raises():
    t = build_timeline("CSQU3054383", None, [], dt(10), iso_type="22G1")
    with pytest.raises(ChargeError, match="direction"):
        calc_charges(t, TEST_POLICY)


def test_bad_policy_raises_a_clear_error():
    with pytest.raises(ChargeError):
        calc_charges(timeline(**CASES[0][1]), {"currency": "USD"})
    with pytest.raises(ChargeError, match="non-negative"):
        parse_charge_policy(dict(TEST_POLICY, daily_rates={"20": -1, "40": 70}))
    no_40 = dict(TEST_POLICY, daily_rates={"20": 35})
    with pytest.raises(ChargeError, match="no rate for size class '40'"):
        calc_charges(timeline(**CASES[2][1]), no_40)


def test_size_class_lookup():
    cp = parse_charge_policy(TEST_POLICY)
    assert [size_class(c, cp) for c in ("22G1", "42G1", "L5G1")] == ["20", "40", "40"]


def test_real_policy_file_has_valid_charge_settings():
    cp = parse_charge_policy(load_policy())
    assert cp.free_days["import"] >= 0 and cp.free_days["export"] >= 0
    assert set(cp.base_rates) == {"20", "40"}
    assert cp.escalation_after is not None and set(cp.escalated_rates) == {"20", "40"}
    assert all(isinstance(rate, Decimal) for rate in cp.base_rates.values())


# ---------------------------------------------------------------------------------------
# Exports reported not loaded: no guess, a human decides (carrier terms)
# ---------------------------------------------------------------------------------------
def not_loaded_export(as_of=None):
    events = [TimelineEvent(event_type="gate_in", timestamp=dt(2, 9)),
              TimelineEvent(event_type="not_loaded", timestamp=dt(8, 9))]
    return build_timeline("CSQU3054383", "export", events, as_of or dt(20), iso_type="42G1")


def test_export_reported_not_loaded_raises_with_a_clear_reason():
    t = not_loaded_export()
    assert t.state == "not_loaded"
    with pytest.raises(ChargeError) as err:
        calc_charges(t, TEST_POLICY)
    assert str(err.value) == NOT_LOADED_REASON == (
        "export reported not loaded; storage treatment depends on carrier terms")


def test_not_loaded_is_checked_even_when_the_size_class_is_also_unknown():
    events = [TimelineEvent(event_type="gate_in", timestamp=dt(2)),
              TimelineEvent(event_type="not_loaded", timestamp=dt(8))]
    t = build_timeline("CSQU3054383", "export", events, dt(20), iso_type="99X9")
    with pytest.raises(ChargeError, match="not loaded"):
        calc_charges(t, TEST_POLICY)


def test_an_export_that_is_loaded_later_is_charged_normally():
    events = [TimelineEvent(event_type="gate_in", timestamp=dt(2, 9)),
              TimelineEvent(event_type="not_loaded", timestamp=dt(8, 9)),
              TimelineEvent(event_type="loaded", timestamp=dt(12, 9))]
    t = build_timeline("CSQU3054383", "export", events, dt(20), iso_type="42G1")
    assert t.state == "loaded" and calc_charges(t, TEST_POLICY).days_used == 10


def test_the_not_loaded_rule_does_not_touch_other_states():
    t = timeline("export", "42G1", "gate_in", dt(2, 9), as_of=dt(4))  # gated in, not reported
    assert calc_charges(t, TEST_POLICY).ongoing is True


# ---------------------------------------------------------------------------------------
# Free time: remaining days, last free day, expired (same day counter as the charges)
# ---------------------------------------------------------------------------------------
def import_at(as_of):
    """Import discharged Mon 03-02 22:30 (free days 4), still in the yard at `as_of`."""
    return timeline("import", "42G1", "discharged", dt(2, 22, 30), as_of=as_of)


def test_free_time_boundary_last_free_day_then_the_next_day():
    last_day = import_at(dt(6, 0, 15))  # Fri 03-06 = start + 4 days
    free = free_time_status(last_day, TEST_POLICY)
    assert str(free.free_time_ends_on) == "2026-03-06"
    assert free.days_used == free.free_days == 4
    assert free.free_days_remaining == 0 and free.free_time_expired is False
    assert calc_charges(last_day, TEST_POLICY).chargeable_days == 0  # still nothing to pay
    next_day = import_at(dt(7, 0, 15))  # Sat 03-07
    free2 = free_time_status(next_day, TEST_POLICY)
    assert free2.days_used == 5 and free2.free_time_expired is True
    assert free2.free_days_remaining == 0 and str(free2.free_time_ends_on) == "2026-03-06"
    assert calc_charges(next_day, TEST_POLICY).chargeable_days == 1


@pytest.mark.parametrize("as_of,remaining", [
    (dt(2, 23, 0), 4), (dt(3, 8), 3), (dt(4, 8), 2), (dt(5, 8), 1), (dt(6, 8), 0)])
def test_free_days_remaining_counts_down_by_calendar_day(as_of, remaining):
    assert free_time_status(import_at(as_of), TEST_POLICY).free_days_remaining == remaining


def test_expired_always_agrees_with_calc_charges():
    for hours in range(0, 24 * 12, 7):
        as_of = datetime(2026, 3, 2, 22, 30) + timedelta(hours=hours)
        t = import_at(as_of)
        ft, ch = free_time_status(t, TEST_POLICY), calc_charges(t, TEST_POLICY)
        assert ft.days_used == ch.days_used and ft.free_days == ch.free_days
        assert ft.free_time_expired == (ch.chargeable_days > 0)
        assert ft.free_days_remaining == max(0, ch.free_days - ch.days_used)


def test_export_free_time_uses_the_export_free_days():
    t = timeline("export", "42G1", "gate_in", dt(2, 9), as_of=dt(3, 9))
    ft = free_time_status(t, TEST_POLICY)
    assert ft.free_days == 3 and ft.free_days_remaining == 2
    assert str(ft.free_time_ends_on) == "2026-03-05"


def test_free_time_needs_no_size_class():
    t = timeline("import", "99X9", "discharged", dt(2, 9), as_of=dt(3, 9))
    assert free_time_status(t, TEST_POLICY).free_days_remaining == 3  # charges would raise


def test_free_time_for_a_not_loaded_export_goes_to_a_human():
    with pytest.raises(ChargeError, match="not loaded"):
        free_time_status(not_loaded_export(), TEST_POLICY)


def test_free_time_clock_not_started_and_unknown_direction():
    t = build_timeline("CSQU3054383", "import", [], dt(5), iso_type="42G1")
    ft = free_time_status(t, TEST_POLICY)
    assert ft.free_time_ends_on is None and ft.free_days_remaining == 4 and ft.note
    with pytest.raises(ChargeError):
        free_time_status(build_timeline("CSQU3054383", None, [], dt(5)), TEST_POLICY)


def test_free_time_reads_the_policy_not_a_constant():
    changed = {**TEST_POLICY, "free_days": {"import": 6, "export": 3}}
    assert free_time_status(import_at(dt(3, 8)), changed).free_days_remaining == 5
