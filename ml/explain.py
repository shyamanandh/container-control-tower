"""Top reasons for one risk score, from SHAP (TreeSHAP) values: real feature names only.

SHAP splits the model's raw output (log-odds) into one contribution per feature plus a base
value. Positive = pushes the risk up; the pieces add up exactly to the model output.
We use XGBoost's own exact TreeSHAP (predict(pred_contribs=True)). We first tried
shap.TreeExplainer, but with this model's categorical splits its values did NOT add up to the
model output (off by up to 0.21 log-odds), so it is not used.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import xgboost as xgb


def contributions(model: xgb.XGBClassifier, X: pd.DataFrame) -> np.ndarray:
    """Array (rows, features + 1): one value per feature, the LAST column is the base value."""
    return model.get_booster().predict(xgb.DMatrix(X, enable_categorical=True),
                                       pred_contribs=True)


def top_reasons(
    model: xgb.XGBClassifier, X: pd.DataFrame, k: int = 3
) -> list[list[dict]]:
    """For each row: the k features with the largest |contribution|."""
    contrib = contributions(model, X)
    names = list(X.columns)
    out = []
    for i in range(len(X)):
        order = np.argsort(-np.abs(contrib[i, :-1]))[:k]
        out.append([
            {
                "feature": names[j],
                "value": _plain(X.iloc[i][names[j]]),
                "effect": round(float(contrib[i, j]), 4),
                "direction": "raises risk" if contrib[i, j] > 0 else "lowers risk",
            }
            for j in order
        ])
    return out


def _plain(value):
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return None if np.isnan(value) else round(float(value), 3)
    return str(value)


def format_reason(r: dict) -> str:
    return f"{r['feature']} = {r['value']} ({r['direction']}, {r['effect']:+.2f})"
