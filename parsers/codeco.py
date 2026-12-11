"""CODECO parser: gate movements.

Gate-in vs gate-out is decided by the BGM code ONLY (never by the file name):
  BGM 34 = gate-in  (export container arrives at the terminal)
  BGM 36 = gate-out (import container leaves the terminal)
"""

from __future__ import annotations

from core.models import ContainerInfo, Event, ParsedFile, ParseError
from parsers.common import Header, RowData

MESSAGE_TYPE = "CODECO"
# BGM code -> (event type, direction inferred from it)
BGM_MAP = {"34": ("gate_in", "export"), "36": ("gate_out", "import")}


def build(header: Header, rows: list[RowData], source_file: str) -> ParsedFile:
    if header.bgm_code not in BGM_MAP:
        raise ParseError(f"CODECO with unknown BGM code {header.bgm_code!r}")
    event_type, direction = BGM_MAP[header.bgm_code]
    events, containers = [], []
    for r in rows:
        if r.time is None:
            raise ParseError(f"{r.container_no}: gate movement without a time (DTM 7)")
        events.append(Event(
            container_no=r.container_no, event_type=event_type, timestamp=r.time,
            vessel_id=r.vessel_id, location=header.location, weight=r.weight,
            iso_type=r.iso_type, source_file=source_file,
        ))
        containers.append(ContainerInfo(
            container_no=r.container_no, direction=direction, iso_type=r.iso_type,
            customer=r.customer, vessel_id=r.vessel_id,
        ))
    return ParsedFile(
        source_file=source_file, message_type=MESSAGE_TYPE, bgm_code=header.bgm_code,
        events=events, vessel=header.vessel, containers=containers,
    )
