"""Read-only diagnostic: does the customer signal exist, and is it washed out by the row rules?

Run: python -m eval.diag_customer [--dir data/generated/clean]
Reads ground_truth.json (allowed here, in eval/). Changes nothing.
"""

from __future__ import annotations

import argparse
import json
from datetime import timedelta
from pathlib import Path

import pandas as pd

from core import db
from core.policy import load_policy
from ml.features import _import_times, build_dataset, load_source
from ml.train import holdout_split

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT / "data" / "generated" / "clean"))
    args = ap.parse_args()
    policy = load_policy()
    with db.connect() as conn:
        src = load_source(conn)
    df = build_dataset(src, policy)
    n_days = policy["prediction_moment_days"]

    early = []  # imports whose moment passed but who had already left by M
    for no, tl in src.timelines.items():
        if tl.direction != "import":
            continue
        d, g = _import_times(tl)
        moment = d + timedelta(days=n_days) if d else None
        if moment and moment <= src.snapshot and g and g <= moment:
            early.append({"container_no": no, "customer": tl.customer or "unknown"})
    early = pd.DataFrame(early)

    truth = json.loads((Path(args.dir) / "ground_truth.json").read_text("utf-8"))
    done = pd.DataFrame([c for c in truth["containers"]
                         if c["direction"] == "import" and c["gate_out_time"]])
    dwell = done.groupby("customer")["dwell_days"].agg(["count", "mean", "median"])

    pos = df.groupby("customer")["label"].agg(rows="count", positive_rate="mean")
    mix_c = df["customer"].value_counts(normalize=True)
    mix_e = early["customer"].value_counts(normalize=True)
    table = pos.join(dwell.rename(columns={"count": "all_completed", "mean": "mean_dwell_d",
                                           "median": "median_dwell_d"}))
    table["early_leavers"] = early["customer"].value_counts()
    table["early_share_pct"] = (mix_e * 100).round(1)
    table["cohort_share_pct"] = (mix_c * 100).round(1)
    table["early_leaver_rate_pct"] = (table["early_leavers"]
                                      / (table["early_leavers"] + table["rows"]) * 100).round(1)
    pd.set_option("display.width", 250)
    print(f"cohort rows {len(df)}, early leavers {len(early)}, completed imports {len(done)}")
    print(table.round(2).sort_values("mean_dwell_d").to_string())

    s = holdout_split(df)
    def bad(part):
        return int((part["customer"].isna() | (part["customer"] == "unknown")).sum())

    for name, part in (("fit", s.fit), ("val", s.val), ("test", s.test)):
        print(f"{name}: {part['customer'].nunique()} customers, missing/unknown = {bad(part)}")
    print("in whole cohort: missing/unknown =", bad(df))


if __name__ == "__main__":
    main()
