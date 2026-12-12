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

Run:  python -m eval.eval_rules --compare     clean AND noisy side by side (own temporary
                                              schemas: the real database is not touched)
Writes eval/results/rules_eval.md and rules_eval.json.
"""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

from core import db
from core.loader import load_directory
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



# ------------------------------------------------------------------ causes (noisy analysis)
def explain(truth: dict, flagged: list[tuple], parse_failed: set[str]) -> dict:
    """Why did the rules raise false alarms or miss planted errors?

    flagged: [(rule_id, container_no, message, source_file)] for rules R1..R7.
    A false alarm = a (rule, container) the rule raised that was not planted for THAT rule.
    """
    planted = truth["planted_errors"]
    by_no = {p["container_no"]: p for p in planted}
    planted_pairs = {(p["rule_id"], p["container_no"]) for p in planted if p["rule_id"]}
    lost = {no: c["filename"] for c in truth.get("corrupted_files", [])
            for no in c["containers_lost"]}
    wrongly_rejected = {no: f["filename"] for f in truth.get("formatting_noise", [])
                        if f["filename"] in parse_failed for no in f["containers"]}
    lower = {no for f in truth.get("formatting_noise", []) for no in f["lowercased"]}
    fa = {"planted for another rule": [], "uncovered error type": [],
          "lost with a damaged file": [], "lost with a messy file the parser rejected": [],
          "messy formatting": [], "unexplained": []}
    for rule, no, message, _file in flagged:
        if (rule, no) in planted_pairs:
            continue
        item = {"rule": rule, "container": no, "message": message}
        if no in by_no and by_no[no]["rule_id"]:
            fa["planted for another rule"].append(item)
        elif no in by_no:
            fa["uncovered error type"].append(item)
        elif no in lost:
            fa["lost with a damaged file"].append(item)
        elif no in wrongly_rejected:
            fa["lost with a messy file the parser rejected"].append(item)
        elif no.upper() in lower or no != no.upper():
            fa["messy formatting"].append(item)
        else:
            fa["unexplained"].append(item)
    flagged_pairs = {(r, no) for r, no, _m, _f in flagged}
    misses = {"file rejected by the parser": [], "no rule can see it": []}
    for p in planted:
        if not p["rule_id"] or (p["rule_id"], p["container_no"]) in flagged_pairs:
            continue
        key = ("file rejected by the parser" if set(p["files"]) & parse_failed
               else "no rule can see it")
        misses[key].append({"rule": p["rule_id"], "container": p["container_no"],
                            "variant": p["variant"]})
    return {"false_alarm_causes": fa, "miss_causes": misses}


def uncovered_table(truth: dict, flagged_nos: dict[str, set[str]]) -> dict:
    """The new error types: nothing is written for them, so a hit would be an accident."""
    out = {}
    for p in truth["planted_errors"]:
        if p["rule_id"] is not None:
            continue
        row = out.setdefault(p["variant"], {"planted": 0, "flagged_by_a_rule": 0})
        row["planted"] += 1
        row["flagged_by_a_rule"] += p["container_no"] in flagged_nos
    return out


def file_level(truth: dict, parse_failed: set[str]) -> dict:
    damaged = {c["filename"] for c in truth.get("corrupted_files", [])}
    messy = {f["filename"]: f for f in truth.get("formatting_noise", [])}
    rejected_messy = sorted(parse_failed & set(messy))
    return {
        "damaged_files": len(damaged), "damaged_detected": len(damaged & parse_failed),
        "messy_files": len(messy),
        "messy_rejected": [{"filename": n, "kinds": messy[n]["kinds"]} for n in rejected_messy],
        "other_parse_failures": sorted(parse_failed - damaged - set(messy)),
    }


def evaluate_dir(data_dir: Path) -> dict:
    """Load one generated data set into a TEMPORARY schema, run the rules, score, drop it."""
    truth = json.loads((data_dir / "ground_truth.json").read_text(encoding="utf-8"))
    name = f"eval_{uuid.uuid4().hex[:8]}"
    with db.connect() as admin:
        admin.execute(f"CREATE SCHEMA {name}")
        try:
            with db.connect(name) as conn:
                db.init_schema(conn)
                report = load_directory(conn, data_dir)
                result = evaluate(conn, truth)
                rows = conn.execute(
                    "SELECT rule_id, container_no, message, source_file FROM issues "
                    "WHERE rule_id = ANY(%s) ORDER BY rule_id, container_no",
                    (list(RULES),)).fetchall()
                parse_failed = {r[0] for r in conn.execute(
                    "SELECT source_file FROM issues WHERE rule_id = 'PARSE'").fetchall()}
        finally:
            admin.execute(f"DROP SCHEMA {name} CASCADE")
    out = {"meta": truth["meta"], "score": result, "load": {
        "files": report.files_total, "parsed": report.files_parsed,
        "failed": report.files_failed, "events": report.events_loaded}}
    out.update(explain(truth, rows, parse_failed))
    out["uncovered"] = uncovered_table(truth, {no for _r, no, _m, _f in rows})
    out["files"] = file_level(truth, parse_failed)
    return out


# ------------------------------------------------------------------ side-by-side report
def _n(x: float | None, pct: bool = True) -> str:
    return "n/a" if x is None else (f"{100 * x:.1f}%" if pct else f"{x:.2f}")


def format_compare(clean: dict, noisy: dict, examples: int = 4) -> str:
    L = []
    for title, d in (("clean", clean), ("noisy", noisy)):
        m = d["meta"]
        L.append(f"- **{title}**: seed {m['seed']}, {d['load']['files']} files "
                 f"({d['load']['failed']} could not be parsed), {d['score']['n_containers']} "
                 f"containers in the database, {d['score']['n_planted']} planted errors.")
    L += ["", "## Rules, clean and noisy side by side", "",
          "Scoring is by container + rule. FA = false alarms (flagged, but not planted for that "
          "rule). FA rate = FA / flagged. FA/1000 = FA per 1,000 containers not planted for the "
          "rule.", "",
          "| Rule | Set | Planted | Caught | Missed | Catch rate | Flagged | FA | FA rate "
          "| FA/1000 |",
          "|---|---|--:|--:|--:|--:|--:|--:|--:|--:|"]
    for rule in clean["score"]["rules"]:
        for title, d in (("clean", clean), ("noisy", noisy)):
            r = d["score"]["rules"][rule]
            L.append(f"| {rule} | {title} | {r['planted']} | {r['caught']} | {r['missed']} | "
                     f"{_n(r['catch_rate'])} | {r['flagged']} | {r['false_alarms']} | "
                     f"{_n(r['false_alarm_rate'])} | "
                     f"{_n(r['false_alarms_per_1000_clean'], False)} |")
    for title, d in (("clean", clean), ("noisy", noisy)):
        tot = d["score"]["rules"].values()
        planted, caught = sum(r["planted"] for r in tot), sum(r["caught"] for r in tot)
        fa = sum(r["false_alarms"] for r in tot)
        L.append(f"| **all** | {title} | {planted} | {caught} | {planted - caught} | "
                 f"{_n(caught / planted if planted else None)} | "
                 f"{sum(r['flagged'] for r in tot)} | {fa} | | |")
    L += ["", "Containers with NO planted error that got any issue: "
          f"clean {clean['score']['unplanted_containers_flagged']}, "
          f"noisy {noisy['score']['unplanted_containers_flagged']}.", ""]

    L += ["## New error types (no rule is written for them)", "",
          "| Type | Planted | Flagged by any rule |", "|---|--:|--:|"]
    for name, u in noisy["uncovered"].items():
        L.append(f"| {name} | {u['planted']} | {u['flagged_by_a_rule']} |")
    L += ["", "These are misses by design. They are shown apart so they do not hide how the "
          "covered rules did.", ""]

    f = noisy["files"]
    L += ["## Files (noisy set)", "",
          f"- Damaged (truncated) files: {f['damaged_files']}; logged as PARSE issues: "
          f"{f['damaged_detected']}.",
          f"- Files with messy formatting: {f['messy_files']}; wrongly rejected by the parser: "
          f"{len(f['messy_rejected'])}."]
    for item in f["messy_rejected"][:examples]:
        L.append(f"  - {item['filename']} ({', '.join(item['kinds'])})")
    if f["other_parse_failures"]:
        L.append(f"- Unexpected parse failures: {f['other_parse_failures']}")
    L.append("")

    L += ["## Where the noisy false alarms come from", "",
          "| Cause | Count |", "|---|--:|"]
    causes = noisy["false_alarm_causes"]
    for cause, items in causes.items():
        L.append(f"| {cause} | {len(items)} |")
    L.append("")
    for cause, items in causes.items():
        if not items:
            continue
        L.append(f"**{cause}** (examples):")
        for it in items[:examples]:
            L.append(f"- {it['rule']} on {it['container']}: {it['message']}")
        L.append("")
    L += ["## Why planted errors were missed (noisy)", "", "| Cause | Count |", "|---|--:|"]
    for cause, items in noisy["miss_causes"].items():
        L.append(f"| {cause} | {len(items)} |")
    for cause, items in noisy["miss_causes"].items():
        if items:
            L.append("")
            L.append(f"**{cause}** (examples): " + ", ".join(
                f"{i['rule']} {i['container']} ({i['variant']})" for i in items[:examples]))
    clean_fa = clean["false_alarm_causes"]
    L += ["", f"Clean set false alarms for comparison: "
          f"{sum(len(v) for v in clean_fa.values())}."]
    return "\n".join(L)


def compare(out_dir: Path, clean_dir: Path, noisy_dir: Path, name: str = "rules_eval",
            title: str = "Rules evaluation: clean and noisy") -> str:
    clean, noisy = evaluate_dir(clean_dir), evaluate_dir(noisy_dir)
    text = f"# {title}\n\n" + format_compare(clean, noisy) + "\n"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{name}.md").write_text(text, encoding="utf-8")
    (out_dir / f"{name}.json").write_text(
        json.dumps({"clean": clean, "noisy": noisy}, indent=2, default=str) + "\n",
        encoding="utf-8")
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate validation rules")
    parser.add_argument("--dir", type=Path, default=ROOT / "data" / "generated" / "clean")
    parser.add_argument("--compare", action="store_true",
                        help="clean AND noisy side by side; writes eval/results/")
    parser.add_argument("--noisy-dir", type=Path, default=ROOT / "data" / "generated" / "noisy")
    parser.add_argument("--name", default="rules_eval", help="result file name (no extension)")
    parser.add_argument("--title", default="Rules evaluation: clean and noisy")
    args = parser.parse_args()
    if args.compare:
        print(compare(ROOT / "eval" / "results", args.dir, args.noisy_dir, args.name, args.title))
        return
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
