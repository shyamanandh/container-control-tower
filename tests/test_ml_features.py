"""Risk-model dataset tests (no database, no Gemini): features, leakage proofs, labels, rows."""

import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from core.charges import days_used
from core.policy import load_policy
from core.timeline import TimelineEvent, build_timeline
from ml.features import FEATURES, Source, build_dataset, occupancy_at, type_group
from tests.helpers import source_from_files

POLICY = load_policy()  # free import days 4, N = 2
SNAP = datetime(2026, 3, 30, 12, 0)


def tl(no, discharge, gate_out=None, vessel="V1", customer="Acme", iso="42G1", extra=()):
    events = [TimelineEvent(event_type="discharged", timestamp=discharge)]
    if gate_out:
        events.append(TimelineEvent(event_type="gate_out", timestamp=gate_out))
    events += list(extra)
    return build_timeline(no, "import", events, SNAP, iso_type=iso, customer=customer,
                          vessel_id=vessel)


def make_source(*timelines, occupancy=None, snapshot=SNAP):
    occ = occupancy or {date(2026, 3, d): 50.0 + d for d in range(1, 31)}
    return Source({t.container_no: t for t in timelines}, occ, snapshot)


def rows(*timelines, **kw):
    return build_dataset(make_source(*timelines, **kw), POLICY).set_index("container_no")


def t(day, hour=0, minute=0):
    return datetime(2026, 3, day, hour, minute)


# ------------------------------------------------------------------ features at M
def test_features_are_described_at_the_moment():
    df = rows(tl("A", t(10, 22, 30), t(20, 9)), tl("B", t(10, 23), t(11, 8)),
              tl("C", t(10, 9), t(13, 9)))
    a = df.loc["A"]
    assert a["moment"] == t(12, 22, 30)  # discharge + 2 days
    assert (a["day_of_week"], a["moment_hour"]) == (t(12).weekday(), 22)
    assert a["customer"] == "Acme" and a["type_group"] == "G" and a["size_class"] == "40"
    assert a["yard_occupancy_pct"] == 62.0  # occupancy of 12 March (50 + 12)
    # B gated out before its moment -> not a row.  At A's moment: 3 discharged (A, B, C),
    # B left (11th) and C has not -> 1 of 3 gated out.
    assert "B" not in df.index
    assert a["vessel_discharged_so_far"] == 3
    assert a["vessel_gated_out_share"] == pytest.approx(1 / 3)


def test_type_group_and_size_for_odd_codes_is_unknown_not_a_crash():
    assert type_group("22R1") == "R" and type_group("garbage") == "unknown"
    assert type_group(None) == "unknown"
    df = rows(tl("A", t(10, 9), t(20, 9), iso="99X9"))
    assert df.loc["A", "size_class"] == "unknown"


def test_no_feature_is_the_label_or_ground_truth():
    assert "label" not in FEATURES and "container_no" not in FEATURES
    assert "vessel_id" not in FEATURES  # a vessel id cannot generalise to unseen vessels


# ------------------------------------------------------------------ leakage proofs
def _features(df):
    return df[FEATURES].astype(str)  # astype(str): NaN == NaN


def test_future_events_cannot_change_the_features():
    base = [tl("A", t(10, 9), t(20, 9)), tl("B", t(10, 10), t(25, 9)),
            tl("C", t(11, 9), t(26, 9)), tl("D", t(10, 12))]
    # Same containers, but EVERYTHING after the latest moment (13 March 09:00) is rewritten:
    # gate-outs moved, a container's gate-out removed, a new container appears later.
    changed = [tl("A", t(10, 9), t(14, 13)), tl("B", t(10, 10), t(15, 1)),
               tl("C", t(11, 9)), tl("D", t(10, 12), t(27, 5)),
               tl("E", t(14, 9), t(16, 9))]
    a, b = rows(*base), rows(*changed)
    assert _features(a).loc[["A", "B", "C", "D"]].equals(_features(b).loc[["A", "B", "C", "D"]])


def test_future_occupancy_cannot_change_the_features():
    timelines = [tl("A", t(10, 9), t(20, 9)), tl("B", t(11, 14))]
    clean = {date(2026, 3, d): 50.0 + d for d in range(1, 31)}
    poisoned = {d: (v if d <= date(2026, 3, 12) else 9999.0) for d, v in clean.items()}
    a, b = rows(*timelines, occupancy=clean), rows(*timelines, occupancy=poisoned)
    # A's moment is on the 12th: unchanged. B's moment is on the 13th: it IS allowed to change.
    assert a.loc["A", "yard_occupancy_pct"] == b.loc["A", "yard_occupancy_pct"] == 62.0
    assert b.loc["B", "yard_occupancy_pct"] == 9999.0  # the 13th is B's own prediction day
    assert occupancy_at(poisoned, t(12, 23)) == 62.0


def test_missing_occupancy_is_nan_not_a_crash():
    df = rows(tl("A", t(10, 9), t(20, 9)), occupancy={date(2026, 3, 1): 40.0})
    assert pd.isna(df.loc["A", "yard_occupancy_pct"])


# ------------------------------------------------------------------ labels and rows
@pytest.mark.parametrize("gate_out,label", [
    (t(14, 23, 59), 0),  # 4 days used = free time -> not over
    (t(15, 0, 1), 1),    # 5 days used -> over (calendar-day rule)
])
def test_label_follows_the_shared_day_counter(gate_out, label):
    discharge = t(10, 9)
    assert (days_used(discharge, gate_out) > 4) == bool(label)
    assert rows(tl("A", discharge, gate_out)).loc["A", "label"] == label


def test_late_night_discharge_example_label():
    # Mon 22:30 -> Fri 00:15 is 4 days used (not over); one more calendar day is over.
    monday = datetime(2026, 3, 2, 22, 30)
    assert rows(tl("A", monday, datetime(2026, 3, 6, 0, 15))).loc["A", "label"] == 0
    assert rows(tl("A", monday, datetime(2026, 3, 7, 0, 15))).loc["A", "label"] == 1


def test_still_in_yard_past_free_days_is_a_certain_positive():
    assert rows(tl("A", t(10, 9))).loc["A", "label"] == 1  # 20 days used, still there


def test_cohort_rule_drops_recent_containers_even_if_they_left_early():
    # snapshot 30 March: cohort = discharged on or before 25 March (30 - (4 + 1)).
    df = rows(tl("old", t(25, 23), t(28, 9)), tl("new", t(26, 1), t(28, 9)),
              tl("new_yard", t(26, 1)))
    assert list(df.index) == ["old"]


def test_rows_exclude_left_before_moment_and_moment_not_reached():
    df = rows(tl("early", t(10, 9), t(11, 9)),   # left before M (12 March 09:00)
              tl("kept", t(10, 9), t(12, 9, 1)),  # leaves one minute after M
              tl("exact", t(10, 9), t(12, 9)))    # gate-out at M counts as already gone
    assert list(df.index) == ["kept"]
    young = build_dataset(make_source(tl("y", t(29, 9)), snapshot=SNAP), POLICY, live=True)
    assert young.empty  # M = 31 March is after the snapshot


def test_live_rows_are_in_yard_only_and_have_no_label():
    live = build_dataset(make_source(tl("in_yard", t(25, 9)), tl("gone", t(25, 9), t(28, 9)),
                                     tl("young", t(29, 9))), POLICY, live=True)
    assert list(live["container_no"]) == ["in_yard"]
    assert live["label"].isna().all()


def test_exports_are_never_rows():
    exp = build_timeline("X", "export", [TimelineEvent(event_type="gate_in", timestamp=t(1))],
                         SNAP)
    assert build_dataset(make_source(exp), POLICY).empty


# ------------------------------------------------------------------ against the simulator
def test_dataset_from_files_matches_the_answer_key(small_dataset):
    out, truth = small_dataset
    source = source_from_files(out)
    df = build_dataset(source, POLICY).set_index("container_no")
    n_days, free = POLICY["prediction_moment_days"], POLICY["free_days"]["import"]
    cut = source.snapshot.date() - timedelta(days=free + 1)
    expected = {}
    for c in truth["containers"]:  # tests may read ground_truth.json
        if c["direction"] != "import" or not c["discharge_time"]:
            continue
        d = datetime.fromisoformat(c["discharge_time"])
        g = datetime.fromisoformat(c["gate_out_time"]) if c["gate_out_time"] else None
        m = d + timedelta(days=n_days)
        if m > source.snapshot or (g and g <= m) or d.date() > cut:
            continue
        expected[c["container_no"]] = int(days_used(d, g or source.snapshot) > free)
    assert len(expected) > 20
    assert df["label"].to_dict() == expected


def test_clean_dataset_has_values_for_every_feature(small_dataset):
    out, truth = small_dataset
    df = build_dataset(source_from_files(out), POLICY)
    assert df[FEATURES].notna().all().all()
    # An unreadable type code (a planted R3 error) gives 'unknown'; nothing else does.
    bad_type = {p["container_no"] for p in truth["planted_errors"] if p["rule_id"] == "R3"}
    unknown = set(df.loc[df["size_class"] == "unknown", "container_no"])
    assert unknown <= bad_type
    assert set(df["size_class"]) <= {"20", "40", "unknown"}


def test_files_never_leak_ground_truth_into_the_dataset(small_dataset):
    out, _ = small_dataset
    df = build_dataset(source_from_files(out), POLICY)
    assert "planted" not in " ".join(df.columns)
    assert json.dumps(df.columns.tolist()).count("truth") == 0
