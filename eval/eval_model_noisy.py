"""Does the risk model hold up on data it has never seen, and on noisy data?

Run:  python -m eval.eval_model_noisy       (writes eval/results/risk_noisy_eval.md / .json)

The models (majority class, logistic occupancy+hour, XGBoost, XGBoost without customer/vessel)
are trained ONCE on the clean seed-42 set, exactly as in Phase 6 (same vessel split, same
thresholds chosen on the validation vessels). They are never retrained and never tuned on the
sets below. Three scores are shown:

  clean seed 42, held-out test vessels   the Phase 6 number (the reference)
  clean seed 7, all vessels              CONTROL: new random data, NO noise
  noisy seed 7, all vessels              the same random data WITH the noise

Difference control vs reference  = the effect of a different random draw (the model learns
                                   this simulator, and customer effects are re-drawn per seed)
Difference noisy vs control      = the effect of the noise itself
Each data set is loaded into its own temporary schema; the real database is not touched.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pandas as pd

from core import db
from core.loader import load_directory
from core.policy import load_policy
from ml.features import build_dataset, category_levels, load_source
from ml.train import MODEL_NAMES, evaluate_models, holdout_split, metrics
from simulator.generate import generate
from simulator.models import SimConfig

ROOT = Path(__file__).resolve().parents[1]
LABELS = {
    "majority": "Majority class (baseline 1)",
    "logistic": "Logistic: occupancy + hour (baseline 2)",
    "xgboost": "XGBoost, all features",
    "xgboost_no_customer_vessel": "XGBoost, no customer/vessel",
}


def dataset_from_dir(data_dir: Path, policy: dict) -> pd.DataFrame:
    name = f"eval_{uuid.uuid4().hex[:8]}"
    with db.connect() as admin:
        admin.execute(f"CREATE SCHEMA {name}")
        try:
            with db.connect(name) as conn:
                db.init_schema(conn)
                load_directory(conn, data_dir)
                return build_dataset(load_source(conn), policy)
        finally:
            admin.execute(f"DROP SCHEMA {name} CASCADE")


def score_models(fitted: dict, df: pd.DataFrame) -> dict:
    y = df["label"].astype(int).to_numpy()
    return {n: metrics(y, f.predict(df), f.threshold) for n, f in fitted.items()}


def run(data_root: Path = ROOT / "data" / "generated", noisy_dir: Path | None = None,
        control_seed: int = 7) -> dict:
    policy = load_policy()
    clean = dataset_from_dir(data_root / "clean", policy)
    split = holdout_split(clean)
    levels = category_levels(pd.concat([split.fit, split.val]))
    reference, fitted = evaluate_models(split.fit, split.val, split.test, levels)

    control_dir = data_root / f"control_seed{control_seed}"  # same seed as the noisy set, no noise
    generate(SimConfig(seed=control_seed), control_dir, "clean")
    control = dataset_from_dir(control_dir, policy)
    noisy = dataset_from_dir(noisy_dir or data_root / "noisy", policy)

    def info(df):
        return {"rows": int(len(df)), "positives": int(df["label"].sum()),
                "base_rate": float(df["label"].mean()), "vessels": int(df["vessel_id"].nunique())}

    return {
        "sets": {"clean seed 42 (test vessels)": info(split.test),
                 f"clean seed {control_seed} (control)": info(control),
                 f"noisy seed {control_seed}": info(noisy)},
        "results": {"clean seed 42 (test vessels)": reference,
                    f"clean seed {control_seed} (control)": score_models(fitted, control),
                    f"noisy seed {control_seed}": score_models(fitted, noisy)},
        "thresholds": {n: f.threshold for n, f in fitted.items()},
    }


def _f(v) -> str:
    return "n/a" if v is None else f"{v:.3f}"


def format_report(out: dict) -> str:
    L = ["# Risk model on a new random draw and on noisy data", "",
         "Trained once on clean seed 42 (Phase 6 recipe). Never retrained or tuned on these sets.",
         "Label = the container went over its free days. Precision / recall use the threshold "
         "chosen on the Phase 6 validation vessels.", "",
         "| Set | Rows | Positives | Base rate | Vessels |", "|---|--:|--:|--:|--:|"]
    for name, i in out["sets"].items():
        L.append(f"| {name} | {i['rows']} | {i['positives']} | {i['base_rate']:.3f} | "
                 f"{i['vessels']} |")
    for metric, title in (("roc_auc", "ROC-AUC"), ("pr_auc", "PR-AUC"),
                          ("precision", "Precision"), ("recall", "Recall")):
        L += ["", f"### {title}", "", "| Model | " + " | ".join(out["sets"]) + " |",
              "|---|" + "--:|" * len(out["sets"])]
        for n in MODEL_NAMES:
            L.append(f"| {LABELS[n]} | " + " | ".join(
                _f(out["results"][s][n][metric]) for s in out["sets"]) + " |")
    L.append("")
    L.append("n/a = the model flagged nothing, so precision is undefined (the majority class "
             "baseline predicts 'no' for everything).")
    return "\n".join(L)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Risk model on a new seed, with and without noise")
    ap.add_argument("--noisy-dir", type=Path, default=ROOT / "data" / "generated" / "noisy")
    ap.add_argument("--seed", type=int, default=7, help="seed of the noisy set (and its control)")
    ap.add_argument("--name", default="risk_noisy_eval")
    args = ap.parse_args()
    out = run(noisy_dir=args.noisy_dir, control_seed=args.seed)
    text = format_report(out)
    results = ROOT / "eval" / "results"
    results.mkdir(parents=True, exist_ok=True)
    (results / f"{args.name}.md").write_text(text + "\n", encoding="utf-8")
    (results / f"{args.name}.json").write_text(json.dumps(out, indent=2) + "\n",
                                                  encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
