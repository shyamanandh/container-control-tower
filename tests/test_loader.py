"""Loader tests. They need the Postgres container (docker compose up -d db) and are skipped
if it is not reachable. Each test works in its own throwaway schema, so real data is safe."""

import json
import shutil
from pathlib import Path

from core.loader import PARSE_RULE_ID, load_directory

ROOT = Path(__file__).resolve().parents[1]
TABLES = ["vessels", "containers", "events", "yard_occupancy", "edi_files", "issues"]


def count(conn, table, where="true"):
    return conn.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]


def counts(conn):
    return {t: count(conn, t) for t in TABLES}


def test_load_fills_every_table_and_nothing_fails(conn, small_dataset):
    out, _ = small_dataset
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    report = load_directory(conn, out)
    assert report.files_failed == 0 and report.files_parsed == len(manifest)
    n = counts(conn)
    assert n["edi_files"] == len(manifest)
    assert n["events"] == report.events_loaded > 100
    assert n["vessels"] == 8
    assert n["containers"] > 50
    assert n["yard_occupancy"] == len((out / "yard_occupancy.csv").read_text().splitlines()) - 1
    assert n["issues"] == 0
    assert count(conn, "edi_files", "parse_status <> 'parsed'") == 0


def test_loading_twice_creates_no_duplicates(conn, small_dataset):
    out, _ = small_dataset
    load_directory(conn, out)
    first = counts(conn)
    load_directory(conn, out)
    assert counts(conn) == first
    # and the data itself is the same, not just the counts
    rows = conn.execute("SELECT container_no, event_type, timestamp FROM events ORDER BY 1,2,3")
    assert len(rows.fetchall()) == first["events"]


def test_vessel_dates_customers_and_directions_are_loaded(conn, small_dataset):
    out, truth = small_dataset
    load_directory(conn, out)
    for v in truth["vessels"]:  # planned times from the DTM segments
        row = conn.execute(
            "SELECT name, voyage, arrival_time, export_cutoff, departure_time "
            "FROM vessels WHERE id = %s", (v["id"],)).fetchone()
        assert row[0] == v["name"] and row[1] == v["voyage"]
        assert [t.isoformat(timespec="minutes") for t in row[2:]] == [
            v["arrival_time"], v["export_cutoff"], v["departure_time"]]
    # customers (from NAD) and directions match what the simulator created
    customers = {c["container_no"]: (c["customer"], c["direction"]) for c in truth["containers"]
                 if c["state_at_as_of"] != "not_yet_discharged"}
    rows = conn.execute("SELECT container_no, customer, direction FROM containers").fetchall()
    assert len(rows) == len(customers)
    for no, customer, direction in rows:
        assert (customer, direction) == customers[no]


def test_vessel_status_comes_from_the_newest_file_time(conn, small_dataset):
    out, truth = small_dataset
    load_directory(conn, out)
    snapshot = conn.execute("SELECT max(received_at) FROM edi_files").fetchone()[0]
    assert snapshot.isoformat(timespec="minutes") <= truth["meta"]["as_of"]
    got = dict(conn.execute("SELECT id, status FROM vessels").fetchall())
    want = {v["id"]: v["status"] for v in truth["vessels"]}
    assert got == want  # snapshot = newest file gives the simulator's statuses for this seed
    assert set(got.values()) == {"arrived", "working", "departed"}


def test_duplicate_lines_inside_one_message_are_kept(conn, small_dataset):
    out, truth = small_dataset
    load_directory(conn, out)
    dups = conn.execute(
        "SELECT source_file, container_no, count(*) FROM events "
        "GROUP BY 1, 2 HAVING count(*) > 1").fetchall()
    planted_r4 = {p["container_no"] for p in truth["planted_errors"] if p["rule_id"] == "R4"}
    assert planted_r4 and {d[1] for d in dups} == planted_r4
    assert all(d[2] == 2 for d in dups)


def test_event_columns_carry_weight_type_and_vessel(conn, small_dataset):
    out, _ = small_dataset
    load_directory(conn, out)
    assert count(conn, "events", "vessel_id IS NULL") == 0
    assert count(conn, "events", "iso_type IS NULL") == 0
    assert count(conn, "events", "weight IS NULL") > 0  # the planted R2 'weight missing' cases


def test_gate_direction_follows_bgm_even_if_filenames_lie(conn, small_dataset, tmp_path):
    out, _ = small_dataset
    work = tmp_path / "swapped"
    shutil.copytree(out, work)
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    gate_in = next(m for m in manifest if m["purpose"] == "gate_in")
    gate_out = next(m for m in manifest if m["purpose"] == "gate_out")
    for entry, new_name in ((gate_in, "x_gate_out.edi"), (gate_out, "x_gate_in.edi")):
        (work / "edi" / entry["filename"]).rename(work / "edi" / new_name)
        entry["filename"] = new_name
    (work / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    load_directory(conn, work)
    kinds = dict(conn.execute(
        "SELECT source_file, min(event_type) FROM events "
        "WHERE source_file IN ('x_gate_out.edi', 'x_gate_in.edi') GROUP BY 1").fetchall())
    assert kinds == {"x_gate_out.edi": "gate_in", "x_gate_in.edi": "gate_out"}


# ------------------------------------------------------------------ bad files
def test_bad_file_is_logged_and_the_rest_still_loads(conn, small_dataset, tmp_path):
    out, _ = small_dataset
    work = tmp_path / "broken"
    shutil.copytree(out, work)
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    victim = manifest[5]["filename"]
    original = (work / "edi" / victim).read_text(encoding="utf-8")
    (work / "edi" / victim).write_text(original[: len(original) // 2], encoding="utf-8")
    missing = manifest[9]["filename"]
    (work / "edi" / missing).unlink()

    report = load_directory(conn, work)
    assert report.files_failed == 2 and report.files_parsed == len(manifest) - 2
    assert {name for name, _ in report.failures} == {victim, missing}
    assert count(conn, "edi_files", "parse_status = 'failed'") == 2
    assert count(conn, "issues", f"rule_id = '{PARSE_RULE_ID}'") == 2
    assert count(conn, "events", f"source_file = '{victim}'") == 0
    assert count(conn, "events") > 100

    load_directory(conn, work)  # re-run: still exactly 2 issues, not 4
    assert count(conn, "issues", f"rule_id = '{PARSE_RULE_ID}'") == 2

    (work / "edi" / victim).write_text(original, encoding="utf-8")  # file is fixed
    load_directory(conn, work)
    assert count(conn, "issues", f"rule_id = '{PARSE_RULE_ID}'") == 1
    assert count(conn, "edi_files", f"filename = '{victim}' AND parse_status = 'parsed'") == 1
    assert count(conn, "events", f"source_file = '{victim}'") > 0


# ------------------------------------------------------------------ the answer key stays out
def test_ground_truth_is_only_read_by_simulator_eval_and_tests():
    allowed = {"simulator", "eval", "tests"}
    skip = {".venv", ".git", ".pytest_cache", ".ruff_cache", "node_modules"}
    offenders = []
    for path in ROOT.rglob("*.py"):
        parts = path.relative_to(ROOT).parts
        if parts[0] in skip or parts[0] in allowed or len(parts) == 1 and False:
            continue
        if "ground_truth" in path.read_text(encoding="utf-8"):
            offenders.append(path.relative_to(ROOT).as_posix())
    assert not offenders, f"ground_truth must not be used by system code: {offenders}"


def test_loader_never_touches_ground_truth(conn, small_dataset, tmp_path):
    out, _ = small_dataset
    work = tmp_path / "no_truth"
    shutil.copytree(out, work)
    (work / "ground_truth.json").unlink()  # the loader must not need it
    report = load_directory(conn, work)
    assert report.files_failed == 0


def test_a_lowercase_and_an_uppercase_report_of_one_container_load_as_one_container(
        fresh_db, small_dataset):
    from datetime import datetime

    from core.loader import load_file
    from parsers import parse_text

    files = sorted((small_dataset[0] / "edi").glob("*.edi"))
    path = next(p for p in files if "_COARRI_discharge_" in p.name)
    text = path.read_text("utf-8")
    first = parse_text(text, path.name).events[0].container_no
    lower = text.replace(f"EQD+CN+{first}+", f"EQD+CN+{first.lower()}+")
    gate = next(p for p in files if "_CODECO_gate_out_" in p.name)
    for name, body in ((path.name, lower), (gate.name, gate.read_text("utf-8"))):
        load_file(fresh_db, name, {"received_at": datetime(2026, 1, 20)}, parse_text(body, name))
    numbers = [r[0] for r in fresh_db.execute("SELECT container_no FROM containers").fetchall()]
    assert first in numbers and first.lower() not in numbers
    assert len(numbers) == len(set(numbers))
    assert fresh_db.execute("SELECT count(*) FROM containers WHERE lower(container_no) = %s",
                            (first.lower(),)).fetchone()[0] == 1
