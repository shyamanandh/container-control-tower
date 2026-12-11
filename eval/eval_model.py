"""Honest report on the risk model. Run:  python -m eval.eval_model

Prints the class balance, row counts, the metrics table on the HELD-OUT test vessels (XGBoost vs
the two baselines and the ablation), the 5-fold by-vessel cross-validation (mean and spread), and
a plain verdict on whether XGBoost clearly beats the logistic baseline.
The test vessels are never used for tuning or for choosing the threshold.
"""

from __future__ import annotations

from core import db
from core.policy import load_policy
from ml.features import build_dataset, load_source
from ml.train import MODEL_NAMES, Experiment, cv_summary, run_experiment, xgb_vs_logistic

LABELS = {
    "majority": "Majority class (baseline 1)",
    "logistic": "Logistic: occupancy + hour (baseline 2)",
    "xgboost": "XGBoost, all features",
    "xgboost_no_customer_vessel": "XGBoost, no customer/vessel (ablation)",
}
COLS = [("roc_auc", "ROC-AUC"), ("pr_auc", "PR-AUC"), ("precision", "Precision"),
        ("recall", "Recall"), ("f1", "F1")]


def _fmt(v) -> str:
    return "n/a" if v is None else f"{v:.3f}"


def format_report(exp: Experiment) -> str:
    out = ["CLASS BALANCE (label 1 = went over the free days)"]
    for part, b in exp.balance.items():
        out.append(f"  {part:5s} {b['rows']:5d} rows, {b['positives']:4d} positive "
                   f"({b['share']:.1%}), {b['vessels']} vessels")
    out.append(f"  test vessels: {', '.join(exp.vessels['test'])}")

    out += ["", "HELD-OUT TEST VESSELS (threshold chosen on validation vessels)",
            f"  {'model':42s}" + "".join(f"{c[1]:>10s}" for c in COLS) + f"{'threshold':>11s}"]
    for n in MODEL_NAMES:
        m = exp.holdout[n]
        out.append(f"  {LABELS[n]:42s}" + "".join(f"{_fmt(m[k]):>10s}" for k, _ in COLS)
                   + f"{m['threshold']:>11.3f}")
    out.append("  (n/a = the model flagged nothing, so precision is undefined)")

    out += ["", f"{CV_FOLDS_TEXT} CROSS-VALIDATION BY VESSEL (mean +/- spread = std over folds)",
            f"  {'model':42s}" + "".join(f"{c[1]:>16s}" for c in COLS)]
    for n in MODEL_NAMES:
        cells = []
        for k, _ in COLS:
            s = cv_summary(exp.cv[n][k])
            cells.append("n/a" if s is None else f"{s[0]:.3f} +/- {s[1]:.3f}")
        out.append(f"  {LABELS[n]:42s}" + "".join(f"{c:>16s}" for c in cells))

    v = xgb_vs_logistic(exp)
    out += ["", "VERDICT (XGBoost vs logistic baseline, ROC-AUC)",
            f"  hold-out difference {v['holdout_diff']:+.3f}; cross-validation difference "
            f"{v['cv_diff_mean']:+.3f} +/- {v['cv_diff_spread']:.3f}",
            "  XGBoost CLEARLY beats the logistic baseline." if v["clear"] else
            "  XGBoost does NOT clearly beat the logistic baseline (the gap is within the noise "
            "or negative)."]
    base = exp.balance["test"]["share"]
    prec = exp.holdout["xgboost"]["precision"]
    if prec is not None and base:
        out.append(f"  Practical size of the gain: on the test vessels XGBoost precision is "
                   f"{prec:.3f} against a base rate of {base:.3f} (lift {prec / base:.2f}x). "
                   f"A model that flagged every container would have precision {base:.3f}.")
    return "\n".join(out)


CV_FOLDS_TEXT = "5-FOLD"


def main() -> None:
    with db.connect() as conn:
        source = load_source(conn)
    df = build_dataset(source, load_policy())
    print(f"snapshot {source.snapshot}; training rows {len(df)} "
          f"({df['vessel_id'].nunique()} vessels)\n")
    print(format_report(run_experiment(df)))


if __name__ == "__main__":
    main()
