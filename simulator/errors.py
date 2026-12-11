"""Plant known errors into the simulated containers (the answer key is built from this).

Rules: every planted container gets exactly ONE planted error and otherwise lives a normal
life, so planted cases never trigger other rules by accident.

  R1  wrong check digit (same wrong number in every file)
  R2  weight missing, or clearly out of range
  R3  invalid ISO size/type code
  R4  same container listed twice in ONE message
  R5  export on the load list, never gated in, cutoff passed, vessel not yet departed
  R7  export gated in, vessel departed, but
        - listed in the COARRI as NOT LOADED, or
        - simply absent from the COARRI
"""

from __future__ import annotations

import random
from datetime import datetime

from core import iso6346
from simulator.models import Box, SimConfig, Vessel

BAD_TYPE_CODES = ["99X9", "2Z11", "4Q00", "ZZZZ", "7G1X", "2G19"]
BAD_WEIGHTS = [0, 50, 90000, 120000]  # clearly outside any sane range for a container


def _visible(box: Box, as_of: datetime) -> bool:
    """Does this container appear in any file at all?"""
    return box.direction == "export" or (
        box.discharge_time is not None and box.discharge_time <= as_of
    )


def _take(rng: random.Random, pool: list[Box], n: int) -> list[Box]:
    """Pick up to n boxes from pool (in a seed-stable way) and remove them from the pool."""
    chosen = rng.sample(pool, min(n, len(pool)))
    ids = {id(b) for b in chosen}
    pool[:] = [b for b in pool if id(b) not in ids]
    return chosen


def plant_errors(
    boxes: list[Box],
    vessels: dict[str, Vessel],
    cfg: SimConfig,
    rng: random.Random,
    as_of: datetime,
) -> None:
    """Modify boxes in place. Must run BEFORE the EDI messages are built."""
    used_numbers = {b.container_no for b in boxes}

    # --- R5: exports on WORKING vessels (cutoff passed, vessel not departed) never gated in
    working = [v for v in vessels.values() if v.status == "working"]
    remaining = cfg.n_r5
    for i, vessel in enumerate(working):
        pool = [b for b in boxes if b.vessel_id == vessel.id and b.direction == "export"]
        share_cap = int(len(pool) * cfg.r5_max_share)
        vessels_left = len(working) - i
        quota = min(share_cap, -(-remaining // vessels_left))  # ceil(remaining / vessels_left)
        remaining -= quota
        for b in _take(rng, pool, quota):
            b.planted, b.planted_variant = "R5", "no_gate_in_after_cutoff"
            b.gate_in_time = None
            b.load_state = "pending"

    # --- R7: exports on DEPARTED vessels, gated in, but not loaded
    departed_exports = [
        b
        for b in boxes
        if b.direction == "export"
        and b.planted is None
        and vessels[b.vessel_id].status == "departed"
    ]
    for b in _take(rng, departed_exports, cfg.n_r7_not_loaded):
        b.planted, b.planted_variant = "R7", "listed_not_loaded"
        b.load_state = "not_loaded"
        b.load_time = None
    for b in _take(rng, departed_exports, cfg.n_r7_absent):
        b.planted, b.planted_variant = "R7", "absent_from_coarri"
        b.load_state = "absent"
        b.load_time = None

    # --- R1..R4 from clean, visible containers
    pool = [b for b in boxes if b.planted is None and _visible(b, as_of)]

    for b in _take(rng, pool, cfg.n_r1):
        b.planted, b.planted_variant = "R1", "bad_check_digit"
        b.original_no = b.container_no
        correct = int(b.container_no[10])
        while True:
            wrong = rng.choice([d for d in range(10) if d != correct])
            candidate = f"{b.container_no[:10]}{wrong}"
            if candidate not in used_numbers:
                break
        used_numbers.add(candidate)
        b.container_no = candidate

    for b in _take(rng, pool, cfg.n_r2_missing):
        b.planted, b.planted_variant = "R2", "weight_missing"
        b.original_weight = b.weight
        b.weight = None
    for b in _take(rng, pool, cfg.n_r2_range):
        b.planted, b.planted_variant = "R2", "weight_out_of_range"
        b.original_weight = b.weight
        b.weight = rng.choice(BAD_WEIGHTS)

    for b in _take(rng, pool, cfg.n_r3):
        b.planted, b.planted_variant = "R3", "invalid_type_code"
        b.original_type = b.iso_type
        b.iso_type = rng.choice(BAD_TYPE_CODES)

    exports = [b for b in pool if b.direction == "export"]
    imports = [b for b in pool if b.direction == "import"]
    for b in _take(rng, exports, cfg.n_r4_coprar):
        b.planted, b.planted_variant = "R4", "duplicate_in_coprar"
        b.duplicate_in_first_message = True
    for b in _take(rng, imports, cfg.n_r4_coarri):
        b.planted, b.planted_variant = "R4", "duplicate_in_coarri_discharge"
        b.duplicate_in_first_message = True


def assert_valid_clean_data(boxes: list[Box]) -> None:
    """Safety net: unplanted containers must have valid numbers/types/weights."""
    for b in boxes:
        if b.planted is None:
            assert iso6346.is_valid(b.container_no), b.container_no
            assert iso6346.is_valid_type_code(b.iso_type), b.iso_type
            assert b.weight is not None
