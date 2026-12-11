"""Rule tests on small hand-made data (no database), plus engine tests in a throwaway schema."""

import json
import shutil
from datetime import datetime, timedelta

import psycopg
import pytest

from core import iso6346
from core.loader import PARSE_RULE_ID, load_directory
from core.policy import load_policy
from eval.eval_rules import evaluate
from validation.engine import run_validation
from validation.rules import (
    RULES,
    EventRow,
    ValidationData,
    VesselRow,
    r1_container_number,
    r2_weight,
    r3_type_code,
    r4_duplicate_in_message,
    r5_export_not_gated_in,
    r7_not_loaded,
    run_rules,
)

T0 = datetime(2026, 3, 1, 12, 0)
GOOD_NO = "CSQU3054383"  # a valid ISO 6346 number
POLICY = load_policy()


def ev(no=GOOD_NO, kind="gate_in", vessel="V1", weight=10000, iso="22G1", file="f1.edi", hours=0):
    return EventRow(no, kind, T0 + timedelta(hours=hours), vessel, weight, iso, file)


def vessel(cutoff_h=-10, departure_h=None):
    """A vessel whose cutoff / departure are N hours from the snapshot (negative = passed)."""
    return {"V1": VesselRow(
        "V1",
        T0 + timedelta(hours=cutoff_h),
        None if departure_h is None else T0 + timedelta(hours=departure_h),
    )}


def data(events, directions=None, vessels=None, snapshot=T0, policy=None):
    return ValidationData(
        events=events,
        directions=directions if directions is not None else {GOOD_NO: "export"},
        vessels=vessels if vessels is not None else vessel(),
        snapshot=snapshot,
        policy=policy or POLICY,
    )


def containers(issues):
    return [i.container_no for i in issues]


# ------------------------------------------------------------------ registry
def test_rules_are_separate_functions_for_r1_to_r7_except_r6():
    assert list(RULES) == ["R1", "R2", "R3", "R4", "R5", "R7"]
    assert len(set(RULES.values())) == 6


def test_issue_has_the_agreed_fields():
    issue = r1_container_number(data([ev(no="CSQU3054380")]))[0]
    assert (issue.rule_id, issue.severity, issue.container_no) == ("R1", "error", "CSQU3054380")
    assert issue.message and issue.source_file == "f1.edi"


# ------------------------------------------------------------------ R1
def test_r1_valid_number_is_fine():
    assert r1_container_number(data([ev()])) == []


def test_r1_wrong_check_digit_is_flagged():
    issues = r1_container_number(data([ev(no="CSQU3054380")]))
    assert containers(issues) == ["CSQU3054380"]
    assert "check digit" in issues[0].message and "expected 3" in issues[0].message


@pytest.mark.parametrize("bad_shape", [
    "CSQU305438",  # too short
    "CSQU30543831",  # too long
    "CSQX3054383",  # category letter must be U, J or Z
    "csqu3054383",  # lower case
    "CSQ13054383",  # digit where the category letter belongs
    "CSQU30A4383",  # letter inside the serial
    "CSQU3054383\n",  # trailing newline
    "CSQU 3054383",  # space
])
def test_r1_bad_shape_is_flagged_too(bad_shape):
    issues = r1_container_number(data([ev(no=bad_shape)], directions={}))
    assert containers(issues) == [bad_shape]
    assert "format" in issues[0].message


def test_r1_one_issue_per_container_even_in_many_files():
    events = [ev(no="CSQU3054380", file=f"f{i}.edi") for i in range(3)]
    issues = r1_container_number(data(events))
    assert len(issues) == 1 and issues[0].source_file == "f0.edi"


# ------------------------------------------------------------------ R2
def test_r2_missing_weight_is_flagged():
    issues = r2_weight(data([ev(weight=None)]))
    assert containers(issues) == [GOOD_NO] and "missing" in issues[0].message


def test_r2_limits_come_from_policy_and_are_inclusive():
    low, high = POLICY["validation"]["weight_kg"]["min"], POLICY["validation"]["weight_kg"]["max"]
    for ok in (low, high, (low + high) // 2):
        assert r2_weight(data([ev(weight=ok)])) == []
    for bad in (low - 1, high + 1, 0, 120000):
        assert containers(r2_weight(data([ev(weight=bad)]))) == [GOOD_NO]


def test_r2_changing_the_policy_changes_the_result():
    strict = {"validation": {"weight_kg": {"min": 5000, "max": 6000}}}
    assert r2_weight(data([ev(weight=10000)])) == []
    assert containers(r2_weight(data([ev(weight=10000)], policy=strict))) == [GOOD_NO]


def test_r2_one_issue_per_container():
    events = [ev(weight=None, file="a.edi"), ev(weight=0, file="b.edi")]
    assert len(r2_weight(data(events))) == 1


# ------------------------------------------------------------------ R3
@pytest.mark.parametrize(
    "code", ["99X9", "2Z11", "4Q00", "ZZZZ", "7G1X", "2G19", "22G", "22G11", ""]
)
def test_r3_invalid_codes_are_flagged(code):
    assert containers(r3_type_code(data([ev(iso=code)]))) == [GOOD_NO]


@pytest.mark.parametrize("code", [
    "20G1", "22G1", "42G1", "45G1", "22R1", "45R1", "22U1", "42U1",  # simulator codes
    "22P1", "22T0", "45U1", "22V0", "20H0", "25G0",  # real codes beyond those 8
    "L5G1", "2EG0", "4CG0",  # newer length / width-height letters
    "22G7", "42B3",  # looks like an ISO code, even if it may not exist: lenient on purpose
])
def test_r3_real_and_code_shaped_values_are_not_flagged(code):
    assert r3_type_code(data([ev(iso=code)])) == []


def test_r3_missing_type_is_not_r3():
    assert r3_type_code(data([ev(iso=None)])) == []


def test_every_known_type_code_passes_r3():
    assert all(iso6346.is_valid_type_code(c) for c in iso6346.KNOWN_TYPE_CODES)


# ------------------------------------------------------------------ R4
def test_r4_duplicate_in_one_message_is_flagged_once():
    issues = r4_duplicate_in_message(data([ev(file="a.edi"), ev(file="a.edi")]))
    assert [(i.container_no, i.source_file) for i in issues] == [(GOOD_NO, "a.edi")]
    assert "2 times" in issues[0].message


def test_r4_same_container_in_different_messages_is_fine():
    assert r4_duplicate_in_message(data([ev(file="a.edi"), ev(file="b.edi")])) == []


def test_r4_is_per_message():
    events = [ev(file="a.edi"), ev(file="a.edi"), ev(file="b.edi"), ev(file="b.edi")]
    assert len(r4_duplicate_in_message(data(events))) == 2


# ------------------------------------------------------------------ R5
def listed(**kw):
    return ev(kind="load_listed", **kw)


def test_r5_after_cutoff_without_gate_in_is_flagged():
    issues = r5_export_not_gated_in(data([listed()], vessels=vessel(cutoff_h=-1)))
    assert containers(issues) == [GOOD_NO] and issues[0].source_file == "f1.edi"


def test_r5_exactly_at_cutoff_counts_as_passed():
    assert len(r5_export_not_gated_in(data([listed()], vessels=vessel(cutoff_h=0)))) == 1


def test_r5_before_cutoff_is_not_flagged():
    assert r5_export_not_gated_in(data([listed()], vessels=vessel(cutoff_h=5))) == []


def test_r5_gated_in_container_is_fine():
    events = [listed(), ev(kind="gate_in", hours=-20)]
    assert r5_export_not_gated_in(data(events, vessels=vessel(cutoff_h=-1))) == []


def test_r5_only_for_exports():
    d = data([listed()], directions={GOOD_NO: "import"}, vessels=vessel(cutoff_h=-1))
    assert r5_export_not_gated_in(d) == []


def test_r5_needs_a_snapshot_and_a_known_cutoff():
    assert r5_export_not_gated_in(data([listed()], snapshot=None)) == []
    assert r5_export_not_gated_in(data([listed()], vessels={})) == []


# ------------------------------------------------------------------ R7
def gated_in():
    return ev(kind="gate_in", file="g.edi", hours=-30)


def test_r7_listed_as_not_loaded_is_flagged_after_departure():
    events = [listed(), gated_in(), ev(kind="not_loaded", file="c.edi")]
    issues = r7_not_loaded(data(events, vessels=vessel(departure_h=-1)))
    assert containers(issues) == [GOOD_NO] and issues[0].source_file == "c.edi"
    assert "NOT LOADED" in issues[0].message


def test_r7_missing_from_confirmation_is_flagged_when_a_confirmation_was_received():
    other = "KRTU1234567"
    events = [listed(), gated_in(), ev(no=other, kind="loaded", file="c.edi")]
    issues = r7_not_loaded(data(events, directions={GOOD_NO: "export", other: "export"},
                                vessels=vessel(departure_h=-1)))
    assert containers(issues) == [GOOD_NO]
    assert "missing from the load confirmation" in issues[0].message
    assert issues[0].source_file == "f1.edi"  # the load list it is on


def test_r7_missing_form_stays_quiet_if_no_confirmation_was_received():
    events = [listed(), gated_in()]  # nothing loaded / not_loaded for vessel V1 at all
    assert r7_not_loaded(data(events, vessels=vessel(departure_h=-1))) == []


def test_r7_confirmation_of_another_vessel_does_not_count():
    other = "KRTU1234567"
    events = [listed(), gated_in(), ev(no=other, kind="loaded", vessel="V2")]
    d = data(events, directions={GOOD_NO: "export", other: "export"},
             vessels=vessel(departure_h=-1))
    assert r7_not_loaded(d) == []


def test_r7_not_before_departure():
    events = [listed(), gated_in(), ev(kind="not_loaded")]
    assert r7_not_loaded(data(events, vessels=vessel(departure_h=+5))) == []
    assert r7_not_loaded(data(events, vessels=vessel(departure_h=None))) == []


def test_r7_only_for_gated_in_exports():
    not_gated = [listed(), ev(kind="not_loaded")]  # R5 territory, not R7
    assert r7_not_loaded(data(not_gated, vessels=vessel(departure_h=-1))) == []
    imp = data([gated_in(), ev(kind="not_loaded")], directions={GOOD_NO: "import"},
               vessels=vessel(departure_h=-1))
    assert r7_not_loaded(imp) == []


def test_r7_loaded_container_is_fine():
    events = [listed(), gated_in(), ev(kind="loaded")]
    assert r7_not_loaded(data(events, vessels=vessel(departure_h=-1))) == []


def test_r7_needs_a_snapshot():
    events = [listed(), gated_in(), ev(kind="not_loaded")]
    assert r7_not_loaded(data(events, vessels=vessel(departure_h=-1), snapshot=None)) == []


def test_run_rules_runs_everything():
    events = [ev(no="CSQU3054380", weight=None, iso="99X9")]
    got = sorted({i.rule_id for i in run_rules(data(events, directions={}))})
    assert got == ["R1", "R2", "R3"]


# ------------------------------------------------------------------ engine + database
def issue_rows(conn):
    return conn.execute(
        "SELECT rule_id, container_no, source_file, message FROM issues ORDER BY 1, 2, 3"
    ).fetchall()


def test_engine_matches_the_answer_key_on_the_small_dataset(conn, small_dataset):
    out, truth = small_dataset
    load_directory(conn, out)
    result = evaluate(conn, truth)
    for rule, r in result["rules"].items():
        assert r["missed"] == 0 and r["false_alarms"] == 0, (rule, r)
        assert r["planted"] > 0, rule  # every rule has planted cases in this data set too
    assert result["unplanted_containers_flagged"] == 0
    assert result["issue_rows_on_unplanted_containers"] == 0
    assert all(c["wrongly_flagged"] == 0 for c in result["negative_controls"].values())


def test_rerunning_the_engine_creates_no_duplicates(conn, small_dataset):
    out, _ = small_dataset
    load_directory(conn, out)
    run_validation(conn)
    first = issue_rows(conn)
    assert first
    run_validation(conn)
    run_validation(conn)
    assert issue_rows(conn) == first


def test_unique_index_blocks_duplicate_issues(conn):
    sql = ("INSERT INTO issues (rule_id, severity, container_no, message, source_file) "
           "VALUES ('R1', 'error', 'X', 'm', 'f.edi')")
    conn.execute(sql)
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(sql)


def test_parse_issues_survive_validation(conn, small_dataset, tmp_path):
    out, _ = small_dataset
    work = tmp_path / "broken"
    shutil.copytree(out, work)
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    victim = next(m["filename"] for m in manifest if m["purpose"] == "gate_out")
    (work / "edi" / victim).write_text("garbage", encoding="utf-8")
    load_directory(conn, work)
    run_validation(conn)
    run_validation(conn)
    assert conn.execute("SELECT count(*) FROM issues WHERE rule_id = %s", (PARSE_RULE_ID,)
                        ).fetchone()[0] == 1


def test_r7_absent_form_needs_a_received_confirmation(conn, small_dataset, tmp_path):
    out, truth = small_dataset
    work = tmp_path / "no_confirmation"
    shutil.copytree(out, work)
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    # find a departed vessel that has a planted R7 container, and drop its confirmation file
    r7 = [p for p in truth["planted_errors"] if p["rule_id"] == "R7"]
    vessel_id = r7[0]["vessel_id"]
    gone = [
        m for m in manifest if m["purpose"] == "load_confirmation" and m["vessel_id"] == vessel_id
    ]
    assert len(gone) == 1
    (work / "edi" / gone[0]["filename"]).unlink()
    manifest = [m for m in manifest if m is not gone[0]]
    (work / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    load_directory(conn, work)
    run_validation(conn)
    flagged = {no for rule, no, *_ in issue_rows(conn) if rule == "R7"}
    expected = {p["container_no"] for p in r7 if p["vessel_id"] != vessel_id}
    assert flagged == expected  # nothing flagged for the vessel whose confirmation never came
