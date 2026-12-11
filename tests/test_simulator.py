"""Structure + answer-key tests for the clean-mode simulator.

The planted-error checks read the .edi files with a tiny parser written here, NOT with the
simulator's own code, so they test what is really on disk.
"""

import json
import statistics
import warnings
from collections import defaultdict
from datetime import datetime, timedelta

import pytest
from pydifact.segmentcollection import Interchange

from core import iso6346
from simulator.generate import generate
from simulator.models import SimConfig


@pytest.fixture(scope="module")
def ds(tmp_path_factory):
    out = tmp_path_factory.mktemp("clean")
    truth = generate(SimConfig(seed=42), out)
    return out, truth


def read_files(out):
    """filename -> {'purpose', 'segments', 'rows': [{'no','type','weight','not_loaded'}]}"""
    files = {}
    for path in sorted((out / "edi").glob("*.edi")):
        text = path.read_text(encoding="utf-8")
        segments = [s.split("+") for s in text.split("'\n") if s.strip()]
        rows, row = [], None
        for seg in segments:
            if seg[0] == "EQD":
                row = {"no": seg[2], "type": seg[3].split(":")[0], "weight": None,
                       "not_loaded": False}
                rows.append(row)
            elif seg[0] == "MEA" and row is not None:
                row["weight"] = int(seg[3].split(":")[1])
            elif seg[0] == "FTX" and row is not None and "NOT LOADED" in seg[-1]:
                row["not_loaded"] = True
        purpose = path.name.split("_", 2)[2].rsplit("_", 1)[0]
        files[path.name] = {"purpose": purpose, "segments": segments, "rows": rows}
    return files


def parse_dt(s):
    return datetime.fromisoformat(s)


# ------------------------------------------------------------------ structure
def test_every_file_has_valid_envelope(ds):
    out, _ = ds
    for name, f in read_files(out).items():
        segs = f["segments"]
        tags = [s[0] for s in segs]
        assert tags[0] == "UNB" and tags[1] == "UNH", name
        assert tags[-2] == "UNT" and tags[-1] == "UNZ", name
        unh, unt, unb, unz = segs[1], segs[-2], segs[0], segs[-1]
        assert unh[1] == unt[2], name  # message reference matches
        assert int(unt[1]) == len(segs) - 2, name  # UNT counts UNH..UNT
        assert unz[1] == "1" and unz[2] == unb[5], name  # 1 message, same control ref


def test_every_file_round_trips_through_pydifact(ds):
    out, _ = ds
    for path in sorted((out / "edi").glob("*.edi")):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            parsed = Interchange.from_str(path.read_text(encoding="utf-8"))
            messages = list(parsed.get_messages())
        assert len(messages) == 1, path.name
        assert messages[0].identifier[0] == path.name.split("_")[1], path.name


def test_files_are_in_time_order_and_manifest_matches(ds):
    out, truth = ds
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    names = [m["filename"] for m in manifest]
    stamps = [n[:13] for n in names]  # file name starts with the send time
    assert stamps == sorted(stamps)
    assert sorted(names) == [p.name for p in sorted((out / "edi").glob("*.edi"))]
    times = [m["received_at"] for m in manifest]
    assert times == sorted(times)
    assert len(manifest) == truth["meta"]["n_files"]
    assert {m["message_type"] for m in manifest} == {"COPRAR", "CODECO", "COARRI"}
    as_of = truth["meta"]["as_of"]
    assert all(t <= as_of for t in times)  # nothing from the future


def test_load_list_comes_before_gate_ins_and_load_report_after(ds):
    out, truth = ds
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    by_vessel = defaultdict(dict)
    for m in manifest:
        if m["vessel_id"]:
            by_vessel[m["vessel_id"]].setdefault(m["purpose"], []).append(m["received_at"])
    for v in truth["vessels"]:
        purposes = by_vessel[v["id"]]
        assert purposes["load_list"][0] < v["arrival_time"]
        if v["status"] == "departed":
            assert purposes["load_confirmation"][0] >= v["departure_time"]
        else:
            assert "load_confirmation" not in purposes


# ------------------------------------------------------------------ determinism
def test_same_seed_same_bytes_different_seed_different(tmp_path):
    cfg = dict(n_vessels=8, boxes_per_vessel=(10, 20))
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    generate(SimConfig(seed=7, **cfg), a)
    generate(SimConfig(seed=7, **cfg), b)
    generate(SimConfig(seed=8, **cfg), c)

    def snapshot(d):
        files = sorted(p for p in d.rglob("*") if p.is_file())
        return {p.relative_to(d).as_posix(): p.read_bytes() for p in files}

    assert snapshot(a) == snapshot(b)
    assert snapshot(a) != snapshot(c)


# ------------------------------------------------------------------ planted errors
def test_planted_counts(ds):
    _, truth = ds
    counts = truth["planted_counts"]
    assert counts["R1"] == 20 and counts["R2"] == 20 and counts["R3"] == 15
    assert counts["R4"] == 15 and counts["R7"] == 20
    assert counts["R5"] >= 10  # capped by eligible exports on working vessels
    variants = [p["variant"] for p in truth["planted_errors"] if p["rule_id"] == "R7"]
    assert variants.count("listed_not_loaded") == 10 and variants.count("absent_from_coarri") == 10


def test_each_container_has_at_most_one_planted_error(ds):
    _, truth = ds
    nos = [p["container_no"] for p in truth["planted_errors"]]
    assert len(nos) == len(set(nos))


def test_planted_cases_are_really_in_the_files(ds):
    out, truth = ds
    files = read_files(out)
    vessels = {v["id"]: v for v in truth["vessels"]}
    as_of = truth["meta"]["as_of"]
    gated_in = {r["no"] for f in files.values() if f["purpose"] == "gate_in" for r in f["rows"]}
    listed = {r["no"] for f in files.values() if f["purpose"] == "load_list" for r in f["rows"]}
    loaded = defaultdict(set)  # vessel -> containers in its load confirmation
    not_loaded = set()
    for f in files.values():
        if f["purpose"] == "load_confirmation":
            vid = next(s for s in f["segments"] if s[0] == "TDT")[8].split(":")[0]
            for r in f["rows"]:
                loaded[vid].add(r["no"])
                if r["not_loaded"]:
                    not_loaded.add(r["no"])

    for p in truth["planted_errors"]:
        no, v = p["container_no"], vessels[p["vessel_id"]]
        rows = [r for n in p["files"] for r in files[n]["rows"] if r["no"] == no]
        assert rows, p
        rule, variant = p["rule_id"], p["variant"]
        if rule == "R1":
            assert not iso6346.is_valid(no)
            assert iso6346.is_valid(p["details"]["original_valid_no"])
        elif rule == "R2" and variant == "weight_missing":
            assert all(r["weight"] is None for r in rows)
        elif rule == "R2":
            assert all(r["weight"] in (0, 50, 90000, 120000) for r in rows)
        elif rule == "R3":
            assert all(not iso6346.is_valid_type_code(r["type"]) for r in rows)
        elif rule == "R4":
            assert len(p["files"]) >= 1
            dup_file = [n for n in p["files"] if sum(r["no"] == no for r in files[n]["rows"]) == 2]
            assert len(dup_file) == 1  # twice in exactly one message
        elif rule == "R5":
            assert no in listed and no not in gated_in
            assert v["export_cutoff"] < as_of
            assert v["status"] == "working"  # cutoff passed, not departed
            assert no not in loaded[v["id"]]
        elif rule == "R7":
            assert v["status"] == "departed" and no in listed and no in gated_in
            if variant == "listed_not_loaded":
                assert no in not_loaded
            else:
                assert no not in loaded[v["id"]]


def test_clean_containers_pass_every_rule(ds):
    out, truth = ds
    planted = {p["container_no"] for p in truth["planted_errors"]}
    files = read_files(out)
    seen = defaultdict(int)
    for f in files.values():
        in_file = defaultdict(int)
        for r in f["rows"]:
            in_file[r["no"]] += 1
            if r["no"] in planted:
                continue
            assert iso6346.is_valid(r["no"]), r
            assert iso6346.is_valid_type_code(r["type"]), r
            assert r["weight"] is not None and 2000 <= r["weight"] <= 30000, r
        for no, n in in_file.items():
            if no not in planted:
                assert n == 1, no  # no accidental duplicates
            seen[no] += 1

    gated_in = {r["no"] for f in files.values() if f["purpose"] == "gate_in" for r in f["rows"]}
    loaded = {r["no"] for f in files.values() if f["purpose"] == "load_confirmation"
              for r in f["rows"] if not r["not_loaded"]}
    vessels = {v["id"]: v for v in truth["vessels"]}
    for c in truth["containers"]:
        if c["planted"] or c["direction"] != "export":
            continue
        v = vessels[c["vessel_id"]]
        if v["status"] in ("working", "departed"):  # cutoff passed
            assert c["container_no"] in gated_in  # so R5 stays quiet
        if v["status"] == "departed":
            assert c["container_no"] in loaded  # so R7 stays quiet


def test_negative_controls_exist_and_are_not_planted(ds):
    _, truth = ds
    neg = truth["negative_controls"]
    planted = {p["container_no"] for p in truth["planted_errors"]}
    assert len(neg["r5_not_due_cutoff_not_passed"]) > 0
    assert len(neg["r7_not_due_vessel_not_departed"]) > 0
    assert len(neg["imports_still_in_yard"]) > 0
    for lst in neg.values():
        assert not planted & set(lst)


def test_vessel_status_mix(ds):
    _, truth = ds
    statuses = {v["status"] for v in truth["vessels"]}
    assert statuses == {"arrived", "working", "departed"}


# ------------------------------------------------------------------ yard occupancy + delays
def test_yard_occupancy_one_row_per_day(ds):
    out, truth = ds
    lines = (out / "yard_occupancy.csv").read_text(encoding="utf-8").strip().splitlines()
    assert lines[0] == "date,occupancy_pct"
    days = [datetime.fromisoformat(r.split(",")[0]).date() for r in lines[1:]]
    assert days == sorted(set(days))
    assert all(b - a == timedelta(days=1) for a, b in zip(days, days[1:], strict=False))
    assert days[-1] == parse_dt(truth["meta"]["as_of"]).date()
    values = [float(r.split(",")[1]) for r in lines[1:]]
    assert all(0 <= x <= 100 for x in values) and statistics.pstdev(values) > 1


def test_delays_are_noisy_not_one_rule(ds):
    _, truth = ds
    by_customer = defaultdict(list)
    for c in truth["containers"]:
        if c["dwell_days"] is not None and c["state_at_as_of"] != "not_yet_discharged":
            by_customer[c["customer"]].append(c["dwell_days"])
    for customer, dwell in by_customer.items():
        assert len(dwell) > 30
        assert statistics.pstdev(dwell) / statistics.fmean(dwell) > 0.3, customer
    means = [statistics.fmean(d) for d in by_customer.values()]
    assert max(means) > 1.15 * min(means)  # customers differ too


def test_share_of_imports_over_free_days_is_in_target_range(ds):
    _, truth = ds
    share = truth["import_dwell_summary"]["share_dwell_over_free_days"]
    assert 0.15 <= share <= 0.40
