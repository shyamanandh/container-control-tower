"""Risk-model tests: split, baselines, training, SHAP, saving, and (db) scoring.
No test calls Gemini. Tests using `conn` are auto-marked `db`."""

import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
import xgboost as xgb

from core.loader import load_directory
from core.policy import load_policy
from ml import explain
from ml.explain import contributions, top_reasons
from ml.features import (
    CATEGORICAL,
    FEATURES,
    NO_CUSTOMER_VESSEL,
    build_dataset,
    category_levels,
    load_source,
    to_matrix,
)
from ml.score import score_live
from ml.train import (
    MODEL_NAMES,
    best_threshold,
    fit_model,
    holdout_split,
    load_model,
    metrics,
    run_experiment,
    save_model,
    split_vessels,
    xgb_vs_logistic,
)
from tests.helpers import source_from_files


def fake_dataset(n_vessels=14, per_vessel=30, seed=0) -> pd.DataFrame:
    """Synthetic rows with a real signal (busy yard + slow customer -> over free days)."""
    rng = np.random.default_rng(seed)
    n = n_vessels * per_vessel
    occ = rng.uniform(40, 90, n)
    customer = rng.choice(["Slow Co", "Fast Co", "Mid Co"], n)
    risk = 0.05 * (occ - 65) + np.where(customer == "Slow Co", 1.2, 0) + rng.normal(0, 0.7, n)
    return pd.DataFrame({
        "container_no": [f"C{i:05d}" for i in range(n)],
        "vessel_id": [f"V{i // per_vessel:03d}" for i in range(n)],
        "discharge_time": datetime(2026, 1, 1), "moment": datetime(2026, 1, 3),
        "label": (risk > 0.3).astype(int),
        "customer": customer, "type_group": rng.choice(["G", "R"], n),
        "size_class": rng.choice(["20", "40"], n),
        "day_of_week": rng.integers(0, 7, n), "moment_hour": rng.integers(0, 24, n),
        "yard_occupancy_pct": occ,
        "vessel_discharged_so_far": rng.integers(1, 80, n),
        "vessel_gated_out_share": rng.uniform(0, 1, n),
    })


@pytest.fixture(scope="module")
def fake():
    return fake_dataset()


# ------------------------------------------------------------------ split
def test_split_vessels_is_fixed_and_a_quarter():
    vessels = [f"V{i:03d}" for i in range(40)]
    rest, chosen = split_vessels(vessels, 0.25, seed=1)
    assert len(chosen) == 10 and not set(rest) & set(chosen)
    assert (rest, chosen) == split_vessels(vessels, 0.25, seed=1)  # same seed, same split


def test_no_vessel_is_in_two_sets(fake):
    s = holdout_split(fake)
    sets = [set(s.fit["vessel_id"]), set(s.val["vessel_id"]), set(s.test["vessel_id"])]
    assert all(sets)
    assert not (sets[0] & sets[1] or sets[0] & sets[2] or sets[1] & sets[2])
    assert len(s.fit) + len(s.val) + len(s.test) == len(fake)


# ------------------------------------------------------------------ metrics and baselines
def test_metrics_precision_is_none_when_nothing_is_flagged():
    m = metrics([0, 1, 1, 0], [0.1, 0.2, 0.3, 0.1], threshold=0.9)
    assert m["precision"] is None and m["recall"] == 0.0


def test_metrics_hand_computed():
    m = metrics([1, 1, 0, 0, 0], [0.9, 0.4, 0.8, 0.2, 0.1], threshold=0.5)
    assert m["precision"] == pytest.approx(0.5) and m["recall"] == pytest.approx(0.5)
    assert m["roc_auc"] == pytest.approx(5 / 6)  # 5 of 6 positive-negative pairs ranked right


def test_best_threshold_maximises_f1():
    y = np.array([0, 0, 0, 1, 1, 1])
    p = np.array([0.1, 0.2, 0.3, 0.6, 0.7, 0.9])
    assert 0.3 < best_threshold(y, p) <= 0.6


def test_majority_baseline_predicts_the_training_majority(fake):
    s = holdout_split(fake)
    f = fit_model("majority", s.fit, s.val, category_levels(fake))
    p = f.predict(s.test)
    assert len(set(p)) == 1 and p[0] == float(s.fit["label"].mean() >= 0.5)
    assert metrics(s.test["label"], p, f.threshold)["roc_auc"] == 0.5


def test_logistic_baseline_uses_only_two_moment_features(fake):
    s = holdout_split(fake)
    f = fit_model("logistic", s.fit, s.val, category_levels(fake))
    assert f.features == ["yard_occupancy_pct", "moment_hour"]
    p = f.predict(s.test.assign(customer="Other", vessel_discharged_so_far=0))
    assert np.allclose(p, f.predict(s.test))  # nothing else matters to it


def test_logistic_survives_missing_occupancy(fake):
    s = holdout_split(fake)
    f = fit_model("logistic", s.fit, s.val, category_levels(fake))
    gap = s.test.copy()
    gap["yard_occupancy_pct"] = np.nan
    assert not np.isnan(f.predict(gap)).any()


# ------------------------------------------------------------------ the experiment
@pytest.fixture(scope="module")
def experiment(fake):
    return run_experiment(fake, folds=3)


def test_experiment_runs_all_four_models_and_learns_the_signal(experiment):
    assert set(experiment.holdout) == set(MODEL_NAMES) == set(experiment.cv)
    assert experiment.holdout["xgboost"]["roc_auc"] > 0.7  # planted signal is found
    assert experiment.holdout["majority"]["roc_auc"] == 0.5
    assert all(len(v["roc_auc"]) == 3 for v in experiment.cv.values())  # 3 folds


def test_ablation_has_no_customer_or_vessel_features(experiment):
    assert experiment.fitted["xgboost_no_customer_vessel"].features == NO_CUSTOMER_VESSEL
    assert experiment.fitted["xgboost"].features == FEATURES


def test_experiment_test_vessels_are_not_in_training(experiment):
    v = experiment.vessels
    assert not set(v["test"]) & (set(v["fit"]) | set(v["val"]))


def test_verdict_is_computed_from_data(experiment):
    v = xgb_vs_logistic(experiment)
    assert set(v) == {"holdout_diff", "cv_diff_mean", "cv_diff_spread", "clear"}


def test_verdict_says_not_clear_when_xgboost_is_not_better(experiment):
    import copy
    exp = copy.deepcopy(experiment)
    exp.cv["xgboost"]["roc_auc"] = list(exp.cv["logistic"]["roc_auc"])  # identical folds
    assert xgb_vs_logistic(exp)["clear"] is False


# ------------------------------------------------------------------ SHAP
def test_shap_contributions_add_up_to_the_model_output(experiment, fake):
    f = experiment.fitted["xgboost"]
    X = to_matrix(fake.head(40), f.features, experiment.levels)
    contrib = contributions(f.model, X)
    margin = f.model.get_booster().predict(xgb.DMatrix(X, enable_categorical=True),
                                           output_margin=True)
    assert contrib.shape == (40, len(FEATURES) + 1)
    assert np.allclose(contrib.sum(axis=1), margin, atol=1e-3)


def test_reasons_are_three_real_feature_names_sorted_by_strength(experiment, fake):
    f = experiment.fitted["xgboost"]
    X = to_matrix(fake.head(15), f.features, experiment.levels)
    for reasons in top_reasons(f.model, X):
        assert len(reasons) == 3
        assert {r["feature"] for r in reasons} <= set(FEATURES)
        effects = [abs(r["effect"]) for r in reasons]
        assert effects == sorted(effects, reverse=True)
        assert all(r["direction"] in ("raises risk", "lowers risk") for r in reasons)
        assert explain.format_reason(reasons[0]).startswith(reasons[0]["feature"])


def test_unseen_category_becomes_missing_not_an_error(experiment, fake):
    f = experiment.fitted["xgboost"]
    odd = fake.head(3).assign(customer="Brand New Customer")
    X = to_matrix(odd, f.features, experiment.levels)
    assert X["customer"].isna().all()
    assert len(f.predict(odd)) == 3


# ------------------------------------------------------------------ saving
def test_model_save_and_load_roundtrip(experiment, fake, tmp_path):
    path = save_model(experiment, datetime(2026, 3, 26, 17, 29), load_policy(), tmp_path)
    clf, meta = load_model(tmp_path)
    assert path.exists() and meta["version"] == "risk_v1"
    assert meta["features"] == FEATURES and meta["categories"].keys() == set(CATEGORICAL)
    X = to_matrix(fake.head(25), meta["features"], meta["categories"])
    original = experiment.fitted["xgboost"].model.predict_proba(X)[:, 1]
    assert np.allclose(clf.predict_proba(X)[:, 1], original)
    assert json.loads((tmp_path / "risk_v1_meta.json").read_text("utf-8"))["threshold"] >= 0


# ------------------------------------------------------------------ database (auto-marked db)
@pytest.fixture
def loaded(conn, small_dataset):
    out, _ = small_dataset
    load_directory(conn, out)
    return conn, out


def test_dataset_from_postgres_equals_dataset_from_files(loaded):
    conn, out = loaded
    policy = load_policy()
    from_db = build_dataset(load_source(conn), policy)
    from_files = build_dataset(source_from_files(out), policy)
    key = ["container_no"]
    pd.testing.assert_frame_equal(from_db.sort_values(key).reset_index(drop=True),
                                  from_files.sort_values(key).reset_index(drop=True))
    assert len(from_db) > 20


def test_score_live_writes_only_live_containers_and_is_repeatable(loaded, experiment, tmp_path):
    conn, _ = loaded
    policy = load_policy()
    # A model trained on synthetic rows is enough here: this test is about the plumbing.
    # Use real category levels so the real customer names are known.
    live = build_dataset(load_source(conn), policy, live=True)
    save_model(experiment, datetime(2026, 3, 26), policy, tmp_path)
    first = score_live(conn, policy, tmp_path)
    table = conn.execute(
        "SELECT container_no, score, top_reasons FROM risk_scores ORDER BY container_no"
    ).fetchall()
    assert [r[0] for r in table] == sorted(live["container_no"])
    assert len(first) == len(live) > 0
    assert all(0 <= score <= 1 for _, score, _ in table)
    assert all(len(reasons) == 3 for _, _, reasons in table)
    score_live(conn, policy, tmp_path)  # run again
    assert conn.execute("SELECT count(*) FROM risk_scores").fetchone()[0] == len(live)
    in_yard = {r[0] for r in conn.execute(
        "SELECT c.container_no FROM containers c WHERE c.direction = 'import' AND NOT EXISTS "
        "(SELECT 1 FROM events e WHERE e.container_no = c.container_no "
        "AND e.event_type = 'gate_out')")}
    assert {r[0] for r in table} <= in_yard  # nobody who already left gets a score
