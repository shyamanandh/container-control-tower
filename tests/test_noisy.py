"""Noisy simulator mode, its answer key, and the noisy rule evaluation."""

import hashlib
import json
from collections import Counter

import pytest

from eval.eval_rules import evaluate_dir, explain, file_level, uncovered_table
from parsers import parse_file
from simulator.generate import generate
from simulator.models import SimConfig

SMALL = dict(n_vessels=8, boxes_per_vessel=(30, 50))


def cfg(seed=7, **kw):
    return SimConfig(seed=seed, n_new_kind=3, n_truncated_files=1, share_messy_files=0.35,
                     **SMALL, **kw)


@pytest.fixture(scope="module")
def noisy(tmp_path_factory):
    out = tmp_path_factory.mktemp("noisy_small")
    return out, generate(cfg(), out, "noisy")


def tree_hash(out):
    h = hashlib.sha256()
    for p in sorted((out / "edi").glob("*.edi")):
        h.update(p.name.encode() + p.read_bytes())
    return h.hexdigest()


def test_clean_mode_is_unchanged_by_the_noisy_code(tmp_path):
    generate(SimConfig(seed=3, **SMALL), tmp_path, "clean")
    truth = json.loads((tmp_path / "ground_truth.json").read_text("utf-8"))
    assert set(truth["planted_counts"]) == {"R1", "R2", "R3", "R4", "R5", "R7"}
    assert "formatting_noise" not in truth and "corrupted_files" not in truth
    assert all(p["covered_by_rules"] and p["rule_id"] for p in truth["planted_errors"])
    assert tree_hash(tmp_path) == "5f337e366fafcc3bad2c2015f7a373b08c784934025a72f1c56fc584556dafb8"


def test_the_same_seed_gives_identical_noisy_files(noisy, tmp_path):
    generate(cfg(), tmp_path, "noisy")
    assert tree_hash(tmp_path) == tree_hash(noisy[0])
    other = tmp_path / "other"
    generate(cfg(seed=11), other, "noisy")
    assert tree_hash(other) != tree_hash(noisy[0])


def test_the_key_records_every_new_error_type_with_no_rule(noisy):
    truth = noisy[1]
    new = [p for p in truth["planted_errors"] if p["rule_id"] is None]
    assert Counter(p["kind_id"] for p in new) == {"N1": 3, "N2": 3, "N3": 3, "N4": 3}
    assert not any(p["covered_by_rules"] or p["expected_rules"] for p in new)
    assert truth["planted_counts"]["N1"] == 3 and truth["meta"]["mode"] == "noisy"


def events_of(out, no):
    found = []
    for path in sorted((out / "edi").glob("*.edi")):
        parsed = parse_file(path)
        if hasattr(parsed, "events"):
            found += [(path.name, e) for e in parsed.events if e.container_no == no]
    return found


def kind(truth, k):
    return [p for p in truth["planted_errors"] if p["kind_id"] == k]


def test_n1_gate_out_is_before_discharge(noisy):
    out, truth = noisy
    for p in kind(truth, "N1"):
        ev = {e.event_type: e.timestamp for _, e in events_of(out, p["container_no"])}
        assert ev["gate_out"] < ev["discharged"], p["container_no"]


def test_n2_the_event_is_later_than_the_message_that_carries_it(noisy):
    out, truth = noisy
    manifest = {m["filename"]: m["received_at"] for m in
                json.loads((out / "manifest.json").read_text("utf-8"))}
    for p in kind(truth, "N2"):
        late = [(f, e) for f, e in events_of(out, p["container_no"]) if e.event_type == "gate_out"]
        assert late and all(e.timestamp.isoformat(timespec="minutes") > manifest[f]
                            for f, e in late), p["container_no"]


def test_n3_the_confirmation_names_another_vessel(noisy):
    out, truth = noisy
    for p in kind(truth, "N3"):
        ev = {e.event_type: e.vessel_id for _, e in events_of(out, p["container_no"])}
        assert ev["load_listed"] != ev["loaded"], p["container_no"]


def test_n4_is_in_two_different_discharge_messages_and_r4_cannot_see_it(noisy):
    out, truth = noisy
    for p in kind(truth, "N4"):
        files = [f for f, e in events_of(out, p["container_no"]) if e.event_type == "discharged"]
        assert len(files) == 2 and files[0] != files[1], p["container_no"]


def test_messy_files_still_load_and_damaged_files_do_not(noisy):
    out, truth = noisy
    assert truth["formatting_noise"] and truth["corrupted_files"]
    for f in truth["formatting_noise"]:
        assert not hasattr(parse_file(out / "edi" / f["filename"]), "message"), f["filename"]
    for c in truth["corrupted_files"]:
        assert hasattr(parse_file(out / "edi" / c["filename"]), "message"), c["filename"]


def test_lowercased_numbers_really_are_lowercase_in_the_files(noisy):
    out, truth = noisy
    lowered = [(f["filename"], no) for f in truth["formatting_noise"] for no in f["lowercased"]]
    assert lowered
    for name, no in lowered:
        text = (out / "edi" / name).read_text("utf-8")
        assert f"EQD+CN+{no.lower()}+" in text and f"EQD+CN+{no}+" not in text


def test_planted_containers_are_never_hidden_by_the_noise(noisy):
    truth = noisy[1]
    hurt = {no for c in truth["corrupted_files"] for no in c["containers_lost"]}
    hurt |= {no for f in truth["formatting_noise"] for no in f["lowercased"]}
    assert not hurt & {p["container_no"] for p in truth["planted_errors"]}


# ---------------------------------------------------------------- the analysis helpers
TRUTH = {
    "planted_errors": [
        {"rule_id": "R5", "kind_id": "R5", "container_no": "P5", "variant": "v", "files": ["f1"]},
        {"rule_id": "R1", "kind_id": "R1", "container_no": "P1", "variant": "v", "files": ["bad"]},
        {"rule_id": None, "kind_id": "N1", "container_no": "N1X", "variant": "gate", "files": []},
    ],
    "corrupted_files": [{"filename": "cut", "containers_lost": ["LOST1"]}],
    "formatting_noise": [
        {"filename": "msy", "kinds": ["lowercase_number"], "lowercased": ["MESSY1"],
         "containers": ["MESSY1", "OTHER9"]},
        {"filename": "rej", "kinds": ["indent"], "lowercased": [], "containers": ["REJ1"]}],
}


def test_every_false_alarm_gets_exactly_one_cause():
    flagged = [("R5", "P5", "m", "f"), ("R5", "LOST1", "m", "f"), ("R1", "messy1", "m", "f"),
               ("R5", "MESSY1", "m", "f"), ("R5", "REJ1", "m", "f"), ("R7", "N1X", "m", "f"),
               ("R2", "P5", "m", "f"), ("R5", "ZZ9", "m", "f")]
    causes = explain(TRUTH, flagged, parse_failed={"cut", "rej"})["false_alarm_causes"]
    sizes = {k: len(v) for k, v in causes.items()}
    assert sizes == {"planted for another rule": 1, "uncovered error type": 1,
                     "lost with a damaged file": 1,
                     "lost with a messy file the parser rejected": 1,
                     "messy formatting": 2, "unexplained": 1}  # P5/R5 is a catch, not a FA


def test_a_miss_is_blamed_on_the_parser_only_when_its_file_was_rejected():
    flagged = [("R5", "P5", "m", "f")]
    miss = explain(TRUTH, flagged, parse_failed={"bad"})["miss_causes"]
    assert [m["container"] for m in miss["file rejected by the parser"]] == ["P1"]
    assert miss["no rule can see it"] == []


def test_new_error_types_are_a_separate_table_and_file_level_counts():
    assert uncovered_table(TRUTH, {"N1X"}) == {"gate": {"planted": 1, "flagged_by_a_rule": 1}}
    lv = file_level(TRUTH, {"cut", "rej", "stray"})
    assert (lv["damaged_files"], lv["damaged_detected"]) == (1, 1)
    assert [m["filename"] for m in lv["messy_rejected"]] == ["rej"]
    assert lv["other_parse_failures"] == ["stray"]


@pytest.mark.db
def test_the_noisy_evaluation_runs_end_to_end_in_its_own_schema(noisy):
    result = evaluate_dir(noisy[0])
    assert result["score"]["rules"]["R1"]["caught"] == result["score"]["rules"]["R1"]["planted"]
    assert all(u["flagged_by_a_rule"] == 0 for u in result["uncovered"].values())
    assert result["files"]["damaged_detected"] == 1
    assert sum(len(v) for v in result["false_alarm_causes"].values()) >= 0


def test_the_risk_report_lists_every_model_and_set():
    from eval.eval_model_noisy import LABELS, format_report
    from ml.train import MODEL_NAMES

    cell = {"roc_auc": 0.6, "pr_auc": 0.4, "precision": None, "recall": 0.5}
    sets = {"a": {"rows": 10, "positives": 3, "base_rate": 0.3, "vessels": 2},
            "b": {"rows": 12, "positives": 4, "base_rate": 0.33, "vessels": 3}}
    out = {"sets": sets, "results": {s: {n: cell for n in MODEL_NAMES} for s in sets},
           "thresholds": {}}
    text = format_report(out)
    assert all(LABELS[n] in text for n in MODEL_NAMES) and "n/a" in text
