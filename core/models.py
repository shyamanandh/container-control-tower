"""Shared Pydantic models. Every parser produces the same Event."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

EventType = Literal["load_listed", "gate_in", "gate_out", "discharged", "loaded", "not_loaded"]


class Event(BaseModel):
    """One thing that happened to one container, as stated in one EDI line."""

    container_no: str
    event_type: EventType
    timestamp: datetime
    vessel_id: str | None = None
    location: str | None = None
    weight: int | None = None
    iso_type: str | None = None
    source_file: str


class VesselInfo(BaseModel):
    id: str
    name: str
    voyage: str
    arrival_time: datetime | None = None
    export_cutoff: datetime | None = None
    departure_time: datetime | None = None


class ContainerInfo(BaseModel):
    container_no: str
    direction: Literal["export", "import"]  # inferred from the event type
    iso_type: str | None = None
    customer: str | None = None  # from the NAD segment
    vessel_id: str | None = None


class ParsedFile(BaseModel):
    source_file: str
    message_type: str  # COPRAR | CODECO | COARRI
    bgm_code: str
    events: list[Event]
    vessel: VesselInfo | None = None
    containers: list[ContainerInfo]


class ParseFailure(BaseModel):
    """A bad file. The loader turns this into a logged issue; nothing is raised."""

    source_file: str
    message: str


class Issue(BaseModel):
    """One finding of the validation engine (a row in the issues table)."""

    rule_id: str
    severity: Literal["error", "warning"] = "error"
    container_no: str | None = None
    message: str
    source_file: str | None = None


class ParseError(Exception):
    """Raised inside the parsers for a structural problem; parse_text() catches it."""
