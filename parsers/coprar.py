"""COPRAR parser: the load list (which export containers are expected on a vessel).

BGM 45 = load list. Rows carry no time of their own, so the event time is the message
date (DTM 137). This is also where the vessel's arrival / cutoff / departure come from.
"""

from __future__ import annotations

from core.models import ContainerInfo, Event, ParsedFile, ParseError
from parsers.common import Header, RowData

MESSAGE_TYPE = "COPRAR"
BGM_LOAD_LIST = "45"


def build(header: Header, rows: list[RowData], source_file: str) -> ParsedFile:
    if header.bgm_code != BGM_LOAD_LIST:
        raise ParseError(f"COPRAR with unknown BGM code {header.bgm_code!r}")
    default_vessel = header.vessel.id if header.vessel else None
    events, containers = [], []
    for r in rows:
        vessel_id = r.vessel_id or default_vessel
        events.append(Event(
            container_no=r.container_no, event_type="load_listed", timestamp=header.doc_time,
            vessel_id=vessel_id, location=header.location, weight=r.weight,
            iso_type=r.iso_type, source_file=source_file,
        ))
        containers.append(ContainerInfo(
            container_no=r.container_no, direction="export", iso_type=r.iso_type,
            customer=r.customer, vessel_id=vessel_id,
        ))
    return ParsedFile(
        source_file=source_file, message_type=MESSAGE_TYPE, bgm_code=header.bgm_code,
        events=events, vessel=header.vessel, containers=containers,
    )
