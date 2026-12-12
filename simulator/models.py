"""Plain data classes shared by the simulator modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

HALF_DAY = timedelta(hours=12)  # one discharge report per 12-hour window


@dataclass
class SimConfig:
    seed: int = 42
    n_vessels: int = 45
    start: datetime = datetime(2026, 1, 5, 6, 0)
    boxes_per_vessel: tuple[int, int] = (60, 120)
    export_share: float = 0.45

    # Planted error counts (a count is capped if there are not enough eligible containers)
    n_r1: int = 20
    n_r2_missing: int = 10
    n_r2_range: int = 10
    n_r3: int = 15
    n_r4_coprar: int = 10
    n_r4_coarri: int = 5
    n_r5: int = 20
    n_r7_not_loaded: int = 10
    n_r7_absent: int = 10
    r5_max_share: float = 0.20  # R5 never takes more than this share of a working vessel's exports

    # NOISY mode only (clean mode never reads these)
    n_new_kind: int = 10  # planted cases of EACH new error type N1..N4 (no rule covers them)
    n_truncated_files: int = 3  # files cut off in the middle
    share_messy_files: float = 0.20  # share of the other files with messy formatting


@dataclass
class Vessel:
    id: str
    name: str
    voyage: str
    arrival: datetime
    cutoff: datetime
    departure: datetime
    status: str = ""  # arrived | working | departed (set relative to as_of)


@dataclass
class Box:
    """One container and its simulated life. Times are the TRUE times (may be after as_of)."""

    container_no: str
    direction: str  # export | import
    iso_type: str
    weight: int | None
    customer_id: str
    customer_name: str
    vessel_id: str
    discharge_time: datetime | None = None  # import
    gate_out_time: datetime | None = None  # import
    gate_in_time: datetime | None = None  # export (None for planted R5)
    load_time: datetime | None = None  # export
    load_state: str = "n/a"  # export: loaded | not_loaded | absent | pending
    planted: str | None = None  # R1..R7 label, or None for a clean container
    planted_variant: str | None = None
    original_no: str | None = None  # R1: the valid number before the check digit was broken
    original_weight: int | None = None
    original_type: str | None = None
    duplicate_in_first_message: bool = False  # R4
    time_shift_hours: int = 0  # N2: the gate-out row is stamped this many hours LATER
    wrong_vessel_id: str | None = None  # N3: the load confirmation names another vessel
    duplicate_next_message: bool = False  # N4: also reported in the next discharge message
    files: list[str] = field(default_factory=list)  # filenames this container appears in


@dataclass
class Row:
    """One container line inside an EDI message."""

    box: Box
    event_time: datetime | None = None
    not_loaded: bool = False
    vessel_id: str | None = None  # overrides box.vessel_id in the file (N3)


@dataclass
class MessageSpec:
    message_type: str  # COPRAR | CODECO | COARRI
    purpose: str  # load_list | gate_in | gate_out | discharge | load_confirmation
    send_time: datetime
    vessel: Vessel | None
    rows: list[Row]
    filename: str = ""
    seq: int = 0
