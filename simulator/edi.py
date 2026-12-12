"""Build simplified but structurally valid EDIFACT text with pydifact.

Every file is one interchange holding one message:
  UNB (interchange header) > UNH (message header) > ...body... > UNT (message trailer) > UNZ.
The body is simplified (not a full COPRAR/CODECO/COARRI implementation guide); the codes
used are documented next to each segment.
"""

from __future__ import annotations

import warnings
from datetime import datetime

from pydifact.segmentcollection import Interchange, Message
from pydifact.segments import Segment

from simulator.models import MessageSpec, Row

TERMINAL_LOCATION = "XXCCT"  # made-up UN/LOCODE for our synthetic terminal

# BGM document codes (simplified, our own convention for the demo)
BGM_CODES = {
    "load_list": "45",
    "gate_in": "34",
    "gate_out": "36",
    "discharge": "98",
    "load_confirmation": "46",
}

# (sender, recipient) per message type
PARTIES = {
    "COPRAR": ("LINEOP", "CCTTERM"),
    "CODECO": ("CCTTERM", "LINEOP"),
    "COARRI": ("CCTTERM", "LINEOP"),
}


def fmt(dt: datetime) -> str:
    """EDIFACT date format 203: CCYYMMDDHHMM."""
    return dt.strftime("%Y%m%d%H%M")


def _clean(text: str) -> str:
    for bad in "+:'?":
        if bad in text:
            raise ValueError(f"EDIFACT special character {bad!r} in {text!r}")
    return text


def _header_segments(spec: MessageSpec) -> list[Segment]:
    segs = [
        Segment("BGM", BGM_CODES[spec.purpose], f"{spec.message_type}{spec.seq:05d}", "9"),
        Segment("DTM", ["137", fmt(spec.send_time), "203"]),  # 137 = document date/time
    ]
    v = spec.vessel
    if v is not None:
        segs.append(
            Segment("TDT", "20", _clean(v.voyage), "1", "", "LINEOP", "", "",
                    [v.id, "", "", _clean(v.name)])
        )
        segs.append(Segment("DTM", ["132", fmt(v.arrival), "203"]))  # 132 = arrival (planned)
        if spec.message_type == "COPRAR":
            # 180 = closing time (export cutoff)
            segs.append(Segment("DTM", ["180", fmt(v.cutoff), "203"]))
        segs.append(Segment("DTM", ["133", fmt(v.departure), "203"]))  # 133 = departure (planned)
    segs.append(Segment("LOC", "165", [TERMINAL_LOCATION, "139", "6"]))  # 165 = terminal
    return segs


def _row_segments(spec: MessageSpec, row: Row) -> list[Segment]:
    b = row.box
    segs = [
        Segment("EQD", "CN", b.container_no, [b.iso_type, "102", "5"], "", "5"),
        Segment("RFF", ["VON", row.vessel_id or b.vessel_id]),  # voyage/vessel reference
    ]
    if spec.purpose in ("load_list", "discharge"):
        segs.append(Segment("NAD", "CN", [b.customer_id, "", "ZZ"], "", _clean(b.customer_name)))
    if b.weight is not None:
        segs.append(Segment("MEA", "AAE", "G", ["KGM", str(b.weight)]))  # gross weight in kg
    if row.not_loaded:
        segs.append(Segment("FTX", "AAI", "", "", "NOT LOADED"))
    elif row.event_time is not None:
        segs.append(Segment("DTM", ["7", fmt(row.event_time), "203"]))  # 7 = effective time
    return segs


def build_text(spec: MessageSpec) -> str:
    sender, recipient = PARTIES[spec.message_type]
    interchange = Interchange(
        sender, recipient, f"{spec.seq:08d}", ("UNOA", 2), timestamp=spec.send_time
    )
    message = Message(f"{spec.seq}", [spec.message_type, "D", "95B", "UN"])
    for seg in _header_segments(spec):
        message.add_segment(seg)
    for row in spec.rows:
        for seg in _row_segments(spec, row):
            message.add_segment(seg)
    interchange.add_message(message)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # pydifact warns it has no XML segment definitions
        text = interchange.serialize(break_lines=True)
    return text.replace("\r\n", "\n").rstrip("\n") + "\n"
