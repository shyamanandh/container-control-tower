"""Load data/policy.yaml. Policy values (free days, rates, limits, ...) live there, not in code."""

from __future__ import annotations

from pathlib import Path

import yaml

POLICY_PATH = Path(__file__).resolve().parents[1] / "data" / "policy.yaml"


def load_policy(path: Path | None = None) -> dict:
    return yaml.safe_load(Path(path or POLICY_PATH).read_text(encoding="utf-8"))
