"""Score the validation rules against the simulator's answer key.

Run:  python -m eval.eval_rules [--dir data/generated/clean]

This script is ALLOWED to read ground_truth.json (system code is not). It runs the validation
engine on the database, then compares the issues with the planted errors.

Scoring is by CONTAINER + RULE, not by file or issue row:
  planted      containers planted for the rule
  caught       planted containers the rule flagged
  missed       planted containers the rule did not flag
  false alarm  a container the rule flagged that was NOT planted for that rule
  catch rate        = caught / planted
  false-alarm rate  = false alarms / containers flagged by the rule  (1 - precision)
  false alarms per 1,000 clean containers
                    = false alarms / (containers in DB - planted for that rule) * 1000
Unseen error types simply count as misses (they are in no rule's planted set).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from core import db
from validation.engine import run_validation
from validation.rules import RULES

ROOT = Path(__file__).resolve().parents[1]


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def score(
    planted: list[dict],
    flagged: set[tuple[str, str]],
    n_containers: int,
    negative_controls: dict[str, list[str]],
    n_issue_rows_unplanted: int | None = None,
) -> dict:
    """planted: [{rule_id, container_no, variant}], flagged: {(rule_id, container_no)}."""
    rules = {}
    for rule in RULES:
        p = {x["container_no"] for x in planted if x["rule_id"] == rule}
        d = {no for r, no in flagged if r == rule}
        caught, false_alarms = p & d, d - p
        rules[rule] = {
            "planted": len(p),
            "caught": len(caught),
            "missed": len(p - d),
            "false_alarms": len(false_alarms),
            "flagged": len(d),
            "catch_rate": _ratio(len(caught), len(p)),
            "false_alarm_rate": _ratio(len(false_alarms), len(d)),
            "false_alarms_per_1000_clean": 1000 * len(false_alarms) / max(1, n_containers - len(p)),
            "missed_examples": sorted(p - d)[:5],
            "false_alarm_examples": sorted(false_alarms)[:5],
        }

    variants = {}
    for rule in ("R2", "R7"):
        for variant in sorted({x["variant"] for x in planted if x["rule_id"] == rule}):
            p = {x["container_no"] for x in planted
                 if x["rule_id"] == rule and x["variant"] == variant}
            d = {no for r, no in flagged if r == rule}
            variants[f"{rule} {variant}"] = {
                "planted": len(p), "caught": len(p & d), "missed": len(p - d)}

    any_planted = {x["container_no"] for x in planted}
    any_flagged = {no for _, no in flagged}
    controls = {}
    for name, containers in negative_controls.items():
        controls[name] = {"size": len(containers),
                          "wrongly_flagged": len(set(containers) & any_flagged)}
    return {
        "rules": rules,
        "variants": variants,
        "negative_controls": controls,
        "unplanted_containers_flagged": len(any_flagged - any_planted),
        "issue_rows_on_unplanted_containers": n_issue_rows_unplanted,
        "n_containers": n_containers,
        "n_planted": len(planted),
        "n_flagged_pairs": len(flagged),
    }


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def format_report(result: dict, title: str = "") -> str:
    lines = []
    if title:
        lines += [title, ""]
    lines.append(
        f"containers in DB: {result['n_containers']}   planted errors: {result['n_planted']}   "
        f"flagged (container, rule) pairs: {result['n_flagged_pairs']}"
    )
    lines.append("")
    header = (f"{'rule':<5}{'planted':>8}{'caught':>8}{'missed':>8}{'false':>7}"
              f"{'catch':>9}{'FA rate':>9}{'FA/1000':>9}")
    lines += [header, "-" * len(header)]
    for rule, r in result["rules"].items():
        lines.append(
            f"{rule:<5}{r['planted']:>8}{r['caught']:>8}{r['missed']:>8}{r['false_alarms']:>7}"
            f"{_pct(r['catch_rate']):>9}{_pct(r['false_alarm_rate']):>9}"
            f"{r['false_alarms_per_1000_clean']:>9.2f}"
        )
    lines += [
        "",
        "FA rate = false alarms / containers the rule flagged (n/a if it flagged none).",
        "FA/1000 = false alarms per 1,000 containers not planted for that rule.",
        "",
        "Planted variants:",
    ]
    for name, v in result["variants"].items():
        lines.append(f"  {name:<32} planted {v['planted']:>3}  caught {v['caught']:>3}  "
                     f"missed {v['missed']:>3}")
    lines += ["", "Negative controls (must NOT be flagged by any rule):"]
    for name, c in result["negative_controls"].items():
        lines.append(f"  {name:<34} {c['size']:>5} containers, wrongly flagged: "
                     f"{c['wrongly_flagged']}")
    lines += [
        "",
        f"Containers with NO planted error that got any issue: "
        f"{result['unplanted_containers_flagged']}  "
        f"(issue rows: {result['issue_rows_on_unplanted_containers']})",
    ]
    for rule, r in result["rules"].items():
        if r["missed_examples"]:
            lines.append(f"  {rule} missed e.g. {r['missed_examples']}")
        if r["false_alarm_examples"]:
            lines.append(f"  {rule} false alarms e.g. {r['false_alarm_examples']}")
    return "\n".join(lines)


def evaluate(conn, truth: dict) -> dict:
    """Run the engine on the database and score it against the answer key."""
    run_validation(conn)
    rows = conn.execute(
        "SELECT rule_id, container_no FROM issues WHERE rule_id = ANY(%s)", (list(RULES),)
    ).fetchall()
    n_containers = conn.execute("SELECT count(*) FROM containers").fetchone()[0]
    planted = truth["planted_errors"]
    planted_nos = {p["container_no"] for p in planted}
    return score(
        planted,
        {(r, no) for r, no in rows},
        n_containers,
        truth["negative_controls"],
        n_issue_rows_unplanted=sum(1 for _, no in rows if no not in planted_nos),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate validation rules")
    parser.add_argument("--dir", type=Path, default=ROOT / "data" / "generated" / "clean")
    args = parser.parse_args()
    truth = json.loads((args.dir / "ground_truth.json").read_text(encoding="utf-8"))
    with db.connect() as conn:
        n_files = conn.execute("SELECT count(*) FROM edi_files").fetchone()[0]
        if n_files != truth["meta"]["n_files"]:
            print(f"WARNING: database has {n_files} files but the answer key is for "
                  f"{truth['meta']['n_files']}. Did you load the same data set?\n")
        result = evaluate(conn, truth)
    meta = truth["meta"]
    print(format_report(result, f"Rule evaluation ({meta['mode']} set, seed {meta['seed']})"))


if __name__ == "__main__":
    main()
