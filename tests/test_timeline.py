"""Timeline tests: pure ones first, then database ones (auto-marked `db`), then the
check against the simulator's true dwell (tests may read ground_truth.json)."""

import json
from datetime import datetime, timedelta

import pytest

from core.loader import load_directory
from core.timeline import (
    TimelineEvent,
    build_timeline,
    get_all_timelines,
    get_timeline,
    infer_direction,
)
from parsers import parse_file

NO = "CSQU3054383"


def at(day, hour=0, minute=0):
    return datetime(2026, 3, day, hour, minute)


def ev(kind, when):
    return TimelineEvent(event_type=kind, timestamp=when)


EXPORT = [ev("load_listed", at(1, 8)), ev("gate_in", at(3, 10)), ev("loaded", at(5, 15))]
IMPORT = [ev("discharged", at(2, 9)), ev("gate_out", at(6, 14))]


def tl(direction, events, as_of):
    return build_timeline(NO, direction, events, as_of)


# ------------------------------------------------------------------ states over time
@pytest.mark.parametrize("as_of,state", [
    (at(1, 7), "unknown"),  # nothing has happened yet
    (at(1, 8), "expected"),  # as_of equal to the event time includes the event
    (at(4), "gated_in"),
    (at(5, 15), "loaded"),
    (at(30), "loaded"),
])
def test_export_state_follows_as_of(as_of, state):
    assert tl("export", EXPORT, as_of).state == state


@pytest.mark.parametrize("as_of,state", [
    (at(1), "unknown"), (at(3), "discharged"), (at(6, 14), "gated_out"), (at(30), "gated_out"),
])
def test_import_state_follows_as_of(as_of, state):
    assert tl("import", IMPORT, as_of).state == state


def test_not_loaded_is_the_exception_state_and_dwell_keeps_running():
    events = [*EXPORT[:2], ev("not_loaded", at(8))]
    t = tl("export", events, at(9))
    assert t.state == "not_loaded"
    assert t.ongoing and t.dwell == at(9) - at(3, 10)  # gate-in until as_of: never loaded


def test_container_with_no_visible_events_is_unknown_without_dwell():
    t = tl("import", IMPORT, at(1))
    assert (t.state, t.events) == ("unknown", [])
    assert (t.dwell, t.dwell_start, t.ongoing) == (None, None, False)


# ------------------------------------------------------------------ the future must not leak
def test_events_after_as_of_are_ignored_completely():
    t = tl("import", IMPORT, at(4))  # gate-out happens on the 6th
    assert [e.event_type for e in t.events] == ["discharged"]
    assert t.state == "discharged" and t.ongoing and t.dwell == at(4) - at(2, 9)


def test_result_is_identical_to_one_built_from_only_the_past():
    as_of = at(4)
    full = tl("import", IMPORT, as_of)
    past_only = tl("import", [e for e in IMPORT if e.timestamp <= as_of], as_of)
    assert full == past_only


def test_a_container_still_waiting_looks_the_same_whatever_happens_later():
    # Phase 6 guarantee: features at time T do not depend on events after T
    later = IMPORT + [ev("gate_out", at(20))]
    assert tl("import", later, at(4)) == tl("import", IMPORT[:1], at(4))


# ------------------------------------------------------------------ dwell
def test_import_dwell_completed_and_ongoing():
    done = tl("import", IMPORT, at(10))
    assert (done.dwell_start, done.dwell_end, done.ongoing) == (at(2, 9), at(6, 14), False)
    assert done.dwell == timedelta(days=4, hours=5)
    assert done.dwell_days == pytest.approx(4 + 5 / 24)
    waiting = tl("import", IMPORT, at(5))
    assert (waiting.dwell_end, waiting.ongoing, waiting.dwell) == (at(5), True, at(5) - at(2, 9))


def test_export_dwell_is_gate_in_to_loaded_or_as_of():
    done = tl("export", EXPORT, at(10))
    assert (done.dwell_start, done.dwell_end, done.ongoing) == (at(3, 10), at(5, 15), False)
    waiting = tl("export", EXPORT, at(4))
    assert (waiting.dwell_end, waiting.ongoing) == (at(4), True)


def test_no_start_event_means_no_dwell():
    no_gate_in = tl("export", [ev("load_listed", at(1))], at(10))  # the R5 situation
    assert (no_gate_in.state, no_gate_in.dwell, no_gate_in.dwell_days) == ("expected", None, None)
    no_discharge = tl("import", [ev("gate_out", at(6))], at(10))
    assert no_discharge.state == "gated_out" and no_discharge.dwell is None


def test_gate_out_before_discharge_is_not_used_as_the_end():
    t = tl("import", [ev("gate_out", at(1)), ev("discharged", at(2))], at(5))
    assert t.ongoing and t.dwell_end == at(5)


def test_duplicate_events_use_the_earliest():
    events = [ev("discharged", at(2, 9)), ev("discharged", at(2, 9)), ev("gate_out", at(6, 14)),
              ev("gate_out", at(7))]
    t = tl("import", events, at(10))
    assert t.dwell == timedelta(days=4, hours=5)


# ------------------------------------------------------------------ ordering, direction
def test_events_come_back_sorted_whatever_the_input_order():
    t = tl("export", [EXPORT[2], EXPORT[0], EXPORT[1]], at(10))
    assert [e.event_type for e in t.events] == ["load_listed", "gate_in", "loaded"]


def test_same_time_events_are_ordered_by_lifecycle():
    same = [ev("loaded", at(5)), ev("gate_in", at(5)), ev("load_listed", at(5))]
    assert [e.event_type for e in tl("export", same, at(5)).events] == [
        "load_listed", "gate_in", "loaded"]
    assert tl("export", same, at(5)).state == "loaded"


def test_direction_is_inferred_from_event_types_when_not_given():
    assert infer_direction(["gate_in"]) == "export"
    assert infer_direction(["discharged"]) == "import"
    assert infer_direction([]) is None
    assert tl(None, IMPORT, at(10)).direction == "import"
    assert tl(None, EXPORT, at(10)).direction == "export"
    assert tl(None, [], at(10)).direction is None


def test_unknown_event_types_are_ignored():
    t = tl("import", [ev("mystery", at(1)), *IMPORT], at(10))
    assert [e.event_type for e in t.events] == ["discharged", "gate_out"]


def test_timeline_is_json_friendly_for_the_agent():
    as_json = tl("import", IMPORT, at(10)).model_dump_json()
    assert '"state":"gated_out"' in as_json


# ------------------------------------------------------------------ database
@pytest.fixture
def loaded(conn, small_dataset):
    out, truth = small_dataset
    load_directory(conn, out)
    snapshot = conn.execute("SELECT max(received_at) FROM edi_files").fetchone()[0]
    return conn, truth, snapshot


def test_get_timeline_reads_the_database(loaded):
    conn, truth, snapshot = loaded
    done = next(c for c in truth["containers"]
                if c["direction"] == "import" and c["state_at_as_of"] == "gated_out")
    t = get_timeline(done["container_no"], snapshot, conn)
    assert t.state == "gated_out" and not t.ongoing and t.customer == done["customer"]
    assert t.direction == "import" and t.iso_type == done["iso_type"]
    # the same container seen BEFORE its gate-out
    earlier = get_timeline(done["container_no"], datetime.fromisoformat(done["gate_out_time"])
                           - timedelta(minutes=1), conn)
    assert earlier.state == "discharged" and earlier.ongoing


def test_get_timeline_unknown_container_is_none(loaded):
    conn, _, snapshot = loaded
    assert get_timeline("ZZZU0000000", snapshot, conn) is None


def test_get_all_timelines_matches_get_timeline(loaded):
    conn, _, snapshot = loaded
    everything = get_all_timelines(conn, snapshot)
    assert len(everything) == conn.execute("SELECT count(*) FROM containers").fetchone()[0]
    for no in list(everything)[:25]:
        assert everything[no] == get_timeline(no, snapshot, conn)


def test_get_all_timelines_respects_as_of(loaded):
    conn, _, snapshot = loaded
    early = datetime.fromisoformat(
        conn.execute("SELECT min(timestamp) FROM events").fetchone()[0].isoformat()
    ) - timedelta(days=1)
    assert all(t.state == "unknown" for t in get_all_timelines(conn, early).values())
    full = get_all_timelines(conn, snapshot)
    assert any(t.state != "unknown" for t in full.values())


# ------------------------------------------------------------------ true dwell from the simulator
def completed_imports(truth, as_of):
    return [c for c in truth["containers"] if c["direction"] == "import"
            and c["gate_out_time"] and datetime.fromisoformat(c["gate_out_time"]) <= as_of]


def check_dwell(timelines, truth, as_of):
    checked = 0
    for c in completed_imports(truth, as_of):
        t = timelines[c["container_no"]]
        assert t.state == "gated_out" and not t.ongoing, c["container_no"]
        assert t.dwell_days == pytest.approx(c["dwell_days"], abs=0.0006), c["container_no"]
        checked += 1
    return checked


def test_dwell_matches_the_simulators_true_dwell_from_the_files(small_dataset):
    """No database: parse the files, build timelines, compare with ground_truth.json."""
    out, truth = small_dataset
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    as_of = max(datetime.fromisoformat(m["received_at"]) for m in manifest)
    events, directions = {}, {}
    for m in manifest:
        parsed = parse_file(out / "edi" / m["filename"])
        for c in parsed.containers:
            directions.setdefault(c.container_no, c.direction)
        for e in parsed.events:
            events.setdefault(e.container_no, []).append(
                TimelineEvent(event_type=e.event_type, timestamp=e.timestamp))
    timelines = {no: build_timeline(no, directions[no], evs, as_of) for no, evs in events.items()}
    assert check_dwell(timelines, truth, as_of) > 30


def test_dwell_matches_the_simulators_true_dwell_through_postgres(loaded):
    conn, truth, snapshot = loaded
    assert check_dwell(get_all_timelines(conn, snapshot), truth, snapshot) > 30
