"""COARRI parser: vessel operation reports, told apart by the BGM code ONLY.

  BGM 98 = discharge report  (import containers taken off the vessel)
  BGM 46 = load confirmation (export containers put on the vessel)
           a row with an FTX 'NOT LOADED' note becomes a `not_loaded` event
           (that row has no time of its own, so it gets the message date, DTM 137)
"""

from __future__ import annotations

from core.models import ContainerInfo, Event, ParsedFile, ParseError
from parsers.common import Header, RowData

MESSAGE_TYPE = "COARRI"
BGM_DISCHARGE = "98"
BGM_LOAD_CONFIRMATION = "46"


def build(header: Header, rows: list[RowData], source_file: str) -> ParsedFile:
    if header.bgm_code not in (BGM_DISCHARGE, BGM_LOAD_CONFIRMATION):
        raise ParseError(f"COARRI with unknown BGM code {header.bgm_code!r}")
    is_discharge = header.bgm_code == BGM_DISCHARGE
    direction = "import" if is_discharge else "export"
    default_vessel = header.vessel.id if header.vessel else None
    events, containers = [], []
    for r in rows:
        if is_discharge:
            event_type = "discharged"
        else:
            event_type = "not_loaded" if r.not_loaded else "loaded"
        timestamp = r.time
        if event_type == "not_loaded":
            timestamp = header.doc_time
        if timestamp is None:
            raise ParseError(f"{r.container_no}: {event_type} row without a time (DTM 7)")
        vessel_id = r.vessel_id or default_vessel
        events.append(Event(
            container_no=r.container_no, event_type=event_type, timestamp=timestamp,
            vessel_id=vessel_id, location=header.location, weight=r.weight,
            iso_type=r.iso_type, source_file=source_file,
        ))
        containers.append(ContainerInfo(
            container_no=r.container_no, direction=direction, iso_type=r.iso_type,
            customer=r.customer, vessel_id=vessel_id,
        ))
    return ParsedFile(
        source_file=source_file, message_type=MESSAGE_TYPE, bgm_code=header.bgm_code,
        events=events, vessel=header.vessel, containers=containers,
    )
