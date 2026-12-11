"""Validation rules R1-R7 (R6 is in the Stretch phase). Deterministic Python, no LLM.

Every rule is its own function: rule(data) -> list[Issue]. A rule only looks at the loaded
data and the snapshot time; it never touches the database or the answer key.

One issue per container per rule (source_file = the first file where the problem shows),
except R4, which is one issue per container per MESSAGE (a duplicate belongs to one message).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

from core import iso6346
from core.models import Issue


@dataclass
class EventRow:
    container_no: str
    event_type: str
    timestamp: datetime
    vessel_id: str | None
    weight: int | None
    iso_type: str | None
    source_file: str | None


@dataclass
class VesselRow:
    id: str
    export_cutoff: datetime | None
    departure_time: datetime | None


@dataclass
class ValidationData:
    events: list[EventRow]  # in the order the files were received
    directions: dict[str, str]  # container_no -> export | import
    vessels: dict[str, VesselRow]
    snapshot: datetime | None  # newest received_at: "now" for the time-based rules
    policy: dict

    @cached_property
    def by_container(self) -> dict[str, list[EventRow]]:
        grouped: dict[str, list[EventRow]] = {}
        for e in self.events:
            grouped.setdefault(e.container_no, []).append(e)
        return grouped


def _first(events: list[EventRow], *types: str) -> EventRow | None:
    return next((e for e in events if e.event_type in types), None)


def _has(events: list[EventRow], event_type: str) -> bool:
    return any(e.event_type == event_type for e in events)


# ------------------------------------------------------------------ R1
def r1_container_number(data: ValidationData) -> list[Issue]:
    """R1: not a valid ISO 6346 number: bad shape OR wrong check digit."""
    issues = []
    for no, events in data.by_container.items():
        if iso6346.is_valid(no):
            continue
        if not iso6346.has_valid_shape(no):
            msg = (
                f"Container number {no!r} has the wrong format "
                "(need 3 letters + U/J/Z + 7 digits)"
            )
        else:
            msg = (
                f"Container number {no} has a wrong check digit "
                f"(found {no[10]}, expected {iso6346.check_digit(no[:10])})"
            )
        issues.append(Issue(rule_id="R1", container_no=no, message=msg,
                            source_file=events[0].source_file))
    return issues


# ------------------------------------------------------------------ R2
def r2_weight(data: ValidationData) -> list[Issue]:
    """R2: weight missing, or outside the limits in policy.yaml (validation.weight_kg)."""
    limits = data.policy["validation"]["weight_kg"]
    low, high = limits["min"], limits["max"]
    issues = []
    for no, events in data.by_container.items():
        for e in events:
            if e.weight is None:
                msg = f"Weight is missing for container {no}"
            elif not low <= e.weight <= high:
                msg = f"Weight {e.weight} kg for container {no} is outside {low}-{high} kg"
            else:
                continue
            issues.append(Issue(rule_id="R2", container_no=no, message=msg,
                                source_file=e.source_file))
            break  # one issue per container
    return issues


# ------------------------------------------------------------------ R3
def r3_type_code(data: ValidationData) -> list[Issue]:
    """R3: ISO size/type code is not valid (known list OR looks like an ISO type code)."""
    issues = []
    for no, events in data.by_container.items():
        for e in events:
            if e.iso_type is not None and not iso6346.is_valid_type_code(e.iso_type):
                msg = f"Size/type code {e.iso_type!r} of container {no} is not a valid ISO code"
                issues.append(Issue(rule_id="R3", container_no=no, message=msg,
                                    source_file=e.source_file))
                break
    return issues


# ------------------------------------------------------------------ R4
def r4_duplicate_in_message(data: ValidationData) -> list[Issue]:
    """R4: the same container appears more than once in ONE message (file)."""
    counts: dict[tuple[str | None, str], int] = {}
    for e in data.events:
        key = (e.source_file, e.container_no)
        counts[key] = counts.get(key, 0) + 1
    return [
        Issue(rule_id="R4", container_no=no, source_file=file,
              message=f"Container {no} appears {n} times in one message")
        for (file, no), n in counts.items()
        if n > 1
    ]


# ------------------------------------------------------------------ R5
def r5_export_not_gated_in(data: ValidationData) -> list[Issue]:
    """R5: export on a load list, no gate-in, and the vessel's export cutoff has passed."""
    if data.snapshot is None:
        return []
    issues = []
    for no, events in data.by_container.items():
        if data.directions.get(no) != "export" or _has(events, "gate_in"):
            continue
        listed = _first(events, "load_listed")
        vessel = data.vessels.get(listed.vessel_id) if listed and listed.vessel_id else None
        if vessel is None or vessel.export_cutoff is None or vessel.export_cutoff > data.snapshot:
            continue
        msg = (
            f"Export container {no} is on the load list of vessel {vessel.id} but has no "
            f"gate-in, and the export cutoff ({vessel.export_cutoff:%Y-%m-%d %H:%M}) has passed"
        )
        issues.append(Issue(rule_id="R5", container_no=no, message=msg,
                            source_file=listed.source_file))
    return issues


# ------------------------------------------------------------------ R7
def r7_not_loaded(data: ValidationData) -> list[Issue]:
    """R7: gated-in export that was NOT loaded, after the vessel has departed.

    Form 1: the load confirmation lists it as not_loaded.
    Form 2: it is missing from the load confirmation. Only checked for a vessel whose load
            confirmation has actually been received (some container has a loaded/not_loaded
            event for it); otherwise the data may simply not have arrived yet.
    """
    if data.snapshot is None:
        return []
    confirmed_vessels = {
        e.vessel_id for e in data.events if e.event_type in ("loaded", "not_loaded") and e.vessel_id
    }
    issues = []
    for no, events in data.by_container.items():
        if data.directions.get(no) != "export":
            continue
        if not _has(events, "gate_in") or _has(events, "loaded"):
            continue
        listed = _first(events, "load_listed")
        not_loaded = _first(events, "not_loaded")
        vessel_id = (not_loaded or listed).vessel_id if (not_loaded or listed) else None
        vessel = data.vessels.get(vessel_id) if vessel_id else None
        if vessel is None or vessel.departure_time is None or vessel.departure_time > data.snapshot:
            continue
        if not_loaded is not None:
            msg = (
                f"Container {no} is listed as NOT LOADED by vessel {vessel.id}, "
                "which has departed"
            )
            source = not_loaded.source_file
        elif listed is not None and vessel.id in confirmed_vessels:
            msg = (
                f"Container {no} was gated in and is on the load list of vessel {vessel.id}, "
                "which has departed, but it is missing from the load confirmation"
            )
            source = listed.source_file
        else:
            continue
        issues.append(Issue(rule_id="R7", container_no=no, message=msg, source_file=source))
    return issues


RULES: dict[str, Callable[[ValidationData], list[Issue]]] = {
    "R1": r1_container_number,
    "R2": r2_weight,
    "R3": r3_type_code,
    "R4": r4_duplicate_in_message,
    "R5": r5_export_not_gated_in,
    "R7": r7_not_loaded,
}


def run_rules(data: ValidationData) -> list[Issue]:
    return [issue for rule in RULES.values() for issue in rule(data)]
