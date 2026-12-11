"""Risk-model dataset: one row per import container, described AT its prediction moment.

Prediction moment  M = discharge time + N days   (N = prediction_moment_days in policy.yaml)
Question           will this import be charged (go past its free days)?

LEAKAGE RULE: a feature may only use events with timestamp <= M, and the yard occupancy of
dates <= the date of M. The simulator answer key is never read here (a guard test enforces it).
The tests prove it: changing / deleting everything after M leaves the features unchanged.

Rows
  training  imports discharged, whose M has passed, not yet gated out at M, and in the COHORT:
            discharge date <= snapshot date - (free days + 1). For such a container the answer is
            already certain at the snapshot (it left, or it is already past its free days), so the
            label never depends on the future and newest containers are not all-negative.
  live      imports still in the yard whose M has passed (no label): these get a risk score.
Label = chargeable_days(days_used(discharge, end), free_days) > 0, using the SHARED functions in
core/charges.py (end = gate-out, or the snapshot if still in the yard).
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd
import psycopg

from core.charges import ChargeError, chargeable_days, days_used, parse_charge_policy, size_class
from core.iso6346 import is_valid_type_code
from core.timeline import Timeline, get_all_timelines

CATEGORICAL = ["customer", "type_group", "size_class"]
NUMERIC = [
    "day_of_week", "moment_hour", "yard_occupancy_pct",
    "vessel_discharged_so_far", "vessel_gated_out_share",
]
FEATURES = CATEGORICAL + NUMERIC
VESSEL_FEATURES = ["vessel_discharged_so_far", "vessel_gated_out_share"]
# Ablation: what is left when customer and vessel information are removed.
NO_CUSTOMER_VESSEL = [f for f in FEATURES if f != "customer" and f not in VESSEL_FEATURES]
# Baseline: information available for every container at M without any history.
LOGISTIC_FEATURES = ["yard_occupancy_pct", "moment_hour"]

ROW_COLUMNS = ["container_no", "vessel_id", "discharge_time", "moment", "label", *FEATURES]


@dataclass
class Source:
    """Everything known at the snapshot time (built from Postgres or from parsed files)."""

    timelines: dict[str, Timeline]  # built with as_of = snapshot
    occupancy: dict[date, float]  # yard occupancy % per calendar date
    snapshot: datetime


def load_source(conn: psycopg.Connection) -> Source:
    snapshot = conn.execute("SELECT max(received_at) FROM edi_files").fetchone()[0]
    if snapshot is None:
        raise RuntimeError("no files loaded yet: run python -m core.loader first")
    occupancy = {d: float(p) for d, p in
                 conn.execute("SELECT date, occupancy_pct FROM yard_occupancy")}
    return Source(get_all_timelines(conn, snapshot), occupancy, snapshot)


# ------------------------------------------------------------------ small helpers
def _first_time(tl: Timeline, kind: str, not_before: datetime | None = None) -> datetime | None:
    for e in tl.events:  # sorted, oldest first
        if e.event_type == kind and (not_before is None or e.timestamp >= not_before):
            return e.timestamp
    return None


def _import_times(tl: Timeline) -> tuple[datetime | None, datetime | None]:
    discharge = _first_time(tl, "discharged")
    gate_out = _first_time(tl, "gate_out", discharge) if discharge else None
    return discharge, gate_out


def occupancy_at(occupancy: dict[date, float], moment: datetime) -> float:
    """Occupancy of the day of M. Only dates up to M's date are ever looked at."""
    known = {d: v for d, v in occupancy.items() if d <= moment.date()}
    return known.get(moment.date(), float("nan"))


def type_group(iso_type: str | None) -> str:
    """Equipment group letter of the ISO type (G general, R reefer, ...); 'unknown' if invalid."""
    return iso_type[2] if iso_type and is_valid_type_code(iso_type) else "unknown"


def _size(iso_type: str | None, policy: dict) -> str:
    try:
        return size_class(iso_type, parse_charge_policy(policy))
    except ChargeError:
        return "unknown"


class _VesselTimes:
    """Per vessel: sorted import discharge times and gate-out times (for counts as of M)."""

    def __init__(self, timelines: dict[str, Timeline]):
        self.discharges: dict[str, list[datetime]] = {}
        self.gate_outs: dict[str, list[datetime]] = {}
        for tl in timelines.values():
            if tl.direction != "import" or tl.vessel_id is None:
                continue
            discharge, gate_out = _import_times(tl)
            if discharge:
                self.discharges.setdefault(tl.vessel_id, []).append(discharge)
            if gate_out:
                self.gate_outs.setdefault(tl.vessel_id, []).append(gate_out)
        for lst in (*self.discharges.values(), *self.gate_outs.values()):
            lst.sort()

    def at(self, vessel_id: str | None, moment: datetime) -> tuple[int, float]:
        """(vessel imports discharged by M, share of them already gated out by M)."""
        done = bisect_right(self.discharges.get(vessel_id, []), moment)
        out = bisect_right(self.gate_outs.get(vessel_id, []), moment)
        return done, (out / done if done else float("nan"))


# ------------------------------------------------------------------ the dataset
def build_dataset(source: Source, policy: dict, *, live: bool = False) -> pd.DataFrame:
    """Rows described at their moment M.

    live=False: the labelled cohort (training). live=True: in-yard containers, no label.
    """
    cp = parse_charge_policy(policy)
    free = cp.free_days["import"]
    n_days = int(policy["prediction_moment_days"])
    snap = source.snapshot
    cohort_cut = snap.date() - timedelta(days=free + 1)
    vessels = _VesselTimes(source.timelines)
    rows = []
    for no, tl in source.timelines.items():
        if tl.direction != "import":
            continue
        discharge, gate_out = _import_times(tl)
        if discharge is None or discharge > snap:
            continue
        moment = discharge + timedelta(days=n_days)
        if moment > snap or (gate_out is not None and gate_out <= moment):
            continue  # M not reached yet, or the container had already left by M
        if live:
            if gate_out is not None:
                continue  # only containers still in the yard get a live score
            label = None
        else:
            if discharge.date() > cohort_cut:
                continue  # too recent: the answer is not certain yet
            end = gate_out or snap
            label = int(chargeable_days(days_used(discharge, end), free) > 0)
        done, share = vessels.at(tl.vessel_id, moment)
        rows.append({
            "container_no": no, "vessel_id": tl.vessel_id, "discharge_time": discharge,
            "moment": moment, "label": label,
            "customer": tl.customer or "unknown",
            "type_group": type_group(tl.iso_type),
            "size_class": _size(tl.iso_type, policy),
            "day_of_week": moment.weekday(), "moment_hour": moment.hour,
            "yard_occupancy_pct": occupancy_at(source.occupancy, moment),
            "vessel_discharged_so_far": done, "vessel_gated_out_share": share,
        })
    return pd.DataFrame(rows, columns=ROW_COLUMNS)


def category_levels(df: pd.DataFrame) -> dict[str, list[str]]:
    """The allowed values of each categorical feature (learned from training rows only)."""
    return {c: sorted(df[c].dropna().astype(str).unique()) for c in CATEGORICAL}


def to_matrix(df: pd.DataFrame, features: list[str], levels: dict[str, list[str]]) -> pd.DataFrame:
    """Feature matrix for XGBoost: fixed categories (an unseen value becomes missing)."""
    X = df[features].copy()
    for col in CATEGORICAL:
        if col in X:
            text = X[col].astype(str)
            X[col] = pd.Categorical(text.where(text.isin(levels[col])), categories=levels[col])
    return X
