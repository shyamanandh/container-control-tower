"""Train and compare the risk models. Run:  python -m ml.train

Everything is split BY VESSEL (all containers of a vessel are on one side), because a model that
has seen a vessel's other containers would look better than it really is.

  hold-out    ~25% of vessels are the TEST set (fixed seed). Never used for fitting, early
              stopping, or choosing the threshold.
  fit / val   the other vessels are split again: `fit` trains the models, `val` is used for
              early stopping (XGBoost) and for choosing the alert threshold (max F1).
  CV          5-fold GroupKFold by vessel over all rows, same recipe inside each fold.

Models: majority class, logistic regression (2 features), XGBoost (all features), and an
ablation: XGBoost without customer / vessel features.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from core import db
from core.policy import load_policy
from ml.features import (
    FEATURES,
    LOGISTIC_FEATURES,
    NO_CUSTOMER_VESSEL,
    build_dataset,
    category_levels,
    load_source,
    to_matrix,
)

MODEL_VERSION = "risk_v1"
MODEL_DIR = Path(__file__).resolve().parents[1] / "models"
SEED = 42
TEST_FRACTION = 0.25
VAL_FRACTION = 0.20
CV_FOLDS = 5
XGB_PARAMS = dict(
    n_estimators=300, max_depth=3, learning_rate=0.05, subsample=0.8, colsample_bytree=0.8,
    min_child_weight=5, tree_method="hist", enable_categorical=True, eval_metric="logloss",
    early_stopping_rounds=20, n_jobs=1,
)
MODEL_NAMES = ["majority", "logistic", "xgboost", "xgboost_no_customer_vessel"]


# ------------------------------------------------------------------ splitting
def split_vessels(vessels: list[str], fraction: float, seed: int) -> tuple[list[str], list[str]]:
    """(rest, chosen): `chosen` is ~fraction of the vessels, picked with a fixed seed."""
    ordered = sorted(set(vessels))
    k = max(1, round(len(ordered) * fraction))
    chosen = set(random.Random(seed).sample(ordered, k))
    return [v for v in ordered if v not in chosen], sorted(chosen)


@dataclass
class Split:
    fit: pd.DataFrame
    val: pd.DataFrame
    test: pd.DataFrame | None  # None inside a CV fold's training part


def holdout_split(df: pd.DataFrame, seed: int = SEED) -> Split:
    train_v, test_v = split_vessels(df["vessel_id"].tolist(), TEST_FRACTION, seed)
    fit_v, val_v = split_vessels(train_v, VAL_FRACTION, seed + 1)
    return Split(*(df[df["vessel_id"].isin(v)] for v in (fit_v, val_v, test_v)))


# ------------------------------------------------------------------ metrics
def best_threshold(y, p) -> float:
    """Alert threshold with the highest F1 on the validation vessels."""
    best, best_f1 = 0.5, -1.0
    for t in np.unique(np.round(p, 4)):
        f1 = _f1(y, p >= t)
        if f1 > best_f1:
            best, best_f1 = float(t), f1
    return best


def _f1(y, pred) -> float:
    tp = int(((pred == 1) & (y == 1)).sum())
    fp = int(((pred == 1) & (y == 0)).sum())
    fn = int(((pred == 0) & (y == 1)).sum())
    return 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else 0.0


def metrics(y, p, threshold: float) -> dict:
    """ROC-AUC and PR-AUC rank the scores; precision/recall/F1 use the threshold."""
    y = np.asarray(y)
    pred = (np.asarray(p) >= threshold).astype(int)
    tp = int(((pred == 1) & (y == 1)).sum())
    fp = int(((pred == 1) & (y == 0)).sum())
    fn = int(((pred == 0) & (y == 1)).sum())
    return {
        "roc_auc": float(roc_auc_score(y, p)) if len(set(y)) > 1 else None,
        "pr_auc": float(average_precision_score(y, p)) if len(set(y)) > 1 else None,
        "precision": tp / (tp + fp) if (tp + fp) else None,  # None = nothing was flagged
        "recall": tp / (tp + fn) if (tp + fn) else None,
        "f1": _f1(y, pred),
        "threshold": threshold,
        "n": int(len(y)), "positives": int(y.sum()),
    }


# ------------------------------------------------------------------ models
@dataclass
class Fitted:
    name: str
    predict: object  # callable: DataFrame -> probabilities
    threshold: float
    model: object = None  # the XGBClassifier (for SHAP / saving)
    features: list[str] = field(default_factory=list)


def fit_model(name: str, fit: pd.DataFrame, val: pd.DataFrame, levels: dict) -> Fitted:
    y_fit, y_val = fit["label"].astype(int).to_numpy(), val["label"].astype(int).to_numpy()
    if name == "majority":
        majority = int(y_fit.mean() >= 0.5)  # constant prediction: the training majority class
        return Fitted(name, lambda d: np.full(len(d), float(majority)), 0.5)
    if name == "logistic":
        feats = LOGISTIC_FEATURES
        pipe = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
        fill = fit[feats].mean()  # missing occupancy -> training mean
        pipe.fit(fit[feats].fillna(fill), y_fit)

        def predict(d):
            return pipe.predict_proba(d[feats].fillna(fill))[:, 1]

        return Fitted(name, predict, best_threshold(y_val, predict(val)), pipe, feats)
    feats = FEATURES if name == "xgboost" else NO_CUSTOMER_VESSEL
    clf = xgb.XGBClassifier(**XGB_PARAMS, random_state=SEED)
    clf.fit(to_matrix(fit, feats, levels), y_fit,
            eval_set=[(to_matrix(val, feats, levels), y_val)], verbose=False)

    def predict(d):
        return clf.predict_proba(to_matrix(d, feats, levels))[:, 1]

    return Fitted(name, predict, best_threshold(y_val, predict(val)), clf, feats)


def evaluate_models(fit: pd.DataFrame, val: pd.DataFrame, test: pd.DataFrame, levels: dict):
    """Fit all four models on fit/val; return ({name: metrics on test}, {name: Fitted})."""
    fitted = {n: fit_model(n, fit, val, levels) for n in MODEL_NAMES}
    y = test["label"].astype(int).to_numpy()
    return {n: metrics(y, f.predict(test), f.threshold) for n, f in fitted.items()}, fitted


# ------------------------------------------------------------------ the whole experiment
@dataclass
class Experiment:
    n_rows: int
    n_vessels: int
    balance: dict  # class balance overall / fit / val / test
    vessels: dict  # which vessels are on which side
    holdout: dict  # {model: metrics} on the test vessels
    cv: dict  # {model: {metric: [per fold]}}
    fitted: dict  # {model: Fitted} (trained on the hold-out fit part)
    levels: dict


def _balance(df: pd.DataFrame) -> dict:
    pos = int(df["label"].sum())
    return {"rows": int(len(df)), "positives": pos,
            "share": pos / len(df) if len(df) else None, "vessels": int(df["vessel_id"].nunique())}


def run_experiment(df: pd.DataFrame, seed: int = SEED, folds: int = CV_FOLDS) -> Experiment:
    split = holdout_split(df, seed)
    train_all = pd.concat([split.fit, split.val])
    levels = category_levels(train_all)
    holdout, fitted = evaluate_models(split.fit, split.val, split.test, levels)

    cv = {n: {} for n in MODEL_NAMES}
    for tr_idx, te_idx in GroupKFold(n_splits=folds).split(df, groups=df["vessel_id"]):
        tr, te = df.iloc[tr_idx], df.iloc[te_idx]
        fit_v, val_v = split_vessels(tr["vessel_id"].tolist(), VAL_FRACTION, seed + 1)
        fit, val = tr[tr["vessel_id"].isin(fit_v)], tr[tr["vessel_id"].isin(val_v)]
        res, _ = evaluate_models(fit, val, te, category_levels(tr))
        for n, m in res.items():
            for key, value in m.items():
                cv[n].setdefault(key, []).append(value)
    return Experiment(
        n_rows=len(df), n_vessels=int(df["vessel_id"].nunique()),
        balance={"all": _balance(df), "fit": _balance(split.fit), "val": _balance(split.val),
                 "test": _balance(split.test)},
        vessels={"fit": sorted(split.fit["vessel_id"].unique()),
                 "val": sorted(split.val["vessel_id"].unique()),
                 "test": sorted(split.test["vessel_id"].unique())},
        holdout=holdout, cv=cv, fitted=fitted, levels=levels,
    )


def cv_summary(values: list) -> tuple[float, float] | None:
    """(mean, spread = standard deviation) over folds, ignoring undefined values."""
    vals = [v for v in values if v is not None]
    return (float(np.mean(vals)), float(np.std(vals))) if vals else None


def xgb_vs_logistic(exp: Experiment) -> dict:
    """Does XGBoost CLEARLY beat the logistic baseline? Judged on ROC-AUC, never on the test
    set alone: it must win on the hold-out AND its fold-by-fold advantage must be larger than
    the fold-to-fold spread of that advantage."""
    diffs = [a - b for a, b in zip(exp.cv["xgboost"]["roc_auc"], exp.cv["logistic"]["roc_auc"],
                                   strict=True)]
    hold = exp.holdout["xgboost"]["roc_auc"] - exp.holdout["logistic"]["roc_auc"]
    mean, spread = float(np.mean(diffs)), float(np.std(diffs))
    return {"holdout_diff": hold, "cv_diff_mean": mean, "cv_diff_spread": spread,
            "clear": bool(hold > 0 and mean > spread and mean > 0.01)}


# ------------------------------------------------------------------ saving
def save_model(exp: Experiment, snapshot, policy: dict, directory: Path = MODEL_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    fx = exp.fitted["xgboost"]
    path = directory / f"{MODEL_VERSION}.json"
    fx.model.save_model(path)
    meta = {
        "version": MODEL_VERSION, "features": fx.features, "categories": exp.levels,
        "threshold": fx.threshold, "snapshot": snapshot.isoformat(),
        "prediction_moment_days": policy["prediction_moment_days"],
        "free_days_import": policy["free_days"]["import"],
        "n_rows": exp.n_rows, "base_rate": exp.balance["all"]["share"],
        "holdout_metrics": exp.holdout["xgboost"],
    }
    (directory / f"{MODEL_VERSION}_meta.json").write_text(json.dumps(meta, indent=2), "utf-8")
    return path


def load_model(directory: Path = MODEL_DIR) -> tuple[xgb.XGBClassifier, dict]:
    meta = json.loads((directory / f"{MODEL_VERSION}_meta.json").read_text("utf-8"))
    clf = xgb.XGBClassifier()
    clf.load_model(directory / f"{MODEL_VERSION}.json")
    return clf, meta


def main() -> None:
    policy = load_policy()
    with db.connect() as conn:
        source = load_source(conn)
    exp = run_experiment(build_dataset(source, policy))
    path = save_model(exp, source.snapshot, policy)
    h = exp.holdout
    print(f"rows {exp.n_rows} from {exp.n_vessels} vessels; saved {path}")
    for n in MODEL_NAMES:
        print(f"  {n:28s} test ROC-AUC {h[n]['roc_auc']:.3f}")
    print("full report: python -m eval.eval_model")


if __name__ == "__main__":
    main()
