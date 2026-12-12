"""Shared EDIFACT reading code for the three parsers (built on pydifact).

read_message() checks the envelope and splits the message into a header and container rows.
Segments we do not know are simply ignored. We do NOT judge data quality here (bad check
digits, missing weights, duplicate lines are all kept): that is the validation engine's job.
"""

from __future__ import annotations

import logging
import re
import warnings
from dataclasses import dataclass
from datetime import datetime

from pydifact.segmentcollection import Interchange
from pydifact.segments import Segment

from core.models import ParseError, VesselInfo

logging.getLogger("pydifact").setLevel(logging.WARNING)  # it logs one INFO line per file

_UNZ_RE =re.compile(r"UNZ\+(\d+)\+([^'+:]+)'\s*$")


@dataclass
class Header:
    message_type: str
    bgm_code: str
    doc_time: datetime
    location: str | None
    vessel: VesselInfo | None


@dataclass
class RowData:
    container_no: str
    iso_type: str | None = None
    vessel_id: str | None = None
    customer: str | None = None
    weight: int | None = None
    time: datetime | None = None  # DTM+7 on the row, if any
    not_loaded: bool = False


def _comp(element, index: int = 0) -> str | None:
    """Component `index` of a data element (elements are a str or a list of str)."""
    if isinstance(element, list):
        return element[index] if index < len(element) else None
    return element if index == 0 else None


def _parse_time(value: str | None, what: str) -> datetime:
    if not value or not re.fullmatch(r"\d{12}", value):
        raise ParseError(f"bad {what} timestamp: {value!r}")
    try:
        return datetime.strptime(value, "%Y%m%d%H%M")
    except ValueError as exc:
        raise ParseError(f"bad {what} timestamp: {value!r}") from exc


def _dtm(seg: Segment) -> tuple[str | None, str | None]:
    """(qualifier, value) of a DTM segment."""
    el = seg.elements[0] if seg.elements else None
    return _comp(el, 0), _comp(el, 1)


def _read_envelope(text: str):
    if not text.strip():
        raise ParseError("empty file")
    text = text.lstrip()
    if text.startswith("UNA"):  # optional service string advice; only the standard one is used
        if text[3:9] != ":+.? '":
            raise ParseError("unsupported UNA separators (only the standard ones are accepted)")
        text = text[9:].lstrip()
    if not text.startswith("UNB"):
        raise ParseError("file does not start with UNB")
    unz = _UNZ_RE.search(text)
    if not unz:
        raise ParseError("missing UNZ trailer (truncated file?)")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # pydifact has no XML segment definitions
            interchange = Interchange.from_str(text)
            messages = list(interchange.get_messages())
    except Exception as exc:  # pydifact raises several different error types
        raise ParseError(f"not valid EDIFACT: {exc}") from exc
    unb = interchange.get_header_segment()
    if unz.group(2) != str(unb.elements[4]):
        raise ParseError("UNZ control reference does not match UNB")
    if int(unz.group(1)) != len(messages) or len(messages) != 1:
        raise ParseError(f"expected exactly 1 message, found {len(messages)}")
    message = messages[0]
    segs = interchange.segments  # UNH ... UNT
    unt = segs[-1]
    if unt.tag != "UNT" or int(unt.elements[0]) != len(segs):
        raise ParseError("UNT segment count does not match the message (truncated file?)")
    if str(unt.elements[1]) != str(message.reference_number):
        raise ParseError("UNT reference does not match UNH")
    return message


def read_message(text: str) -> tuple[Header, list[RowData]]:
    message = _read_envelope(text)
    message_type = message.identifier[0]

    bgm_code = None
    doc_time = None
    location = None
    vessel_fields: dict = {}
    times: dict[str, datetime] = {}
    rows: list[RowData] = []
    row: RowData | None = None

    for seg in message.segments:
        tag, el = seg.tag, seg.elements
        if tag == "EQD":
            number = (_comp(el[1]) if len(el) > 1 else None) or ""
            if not number.strip():
                raise ParseError("EQD segment without a container number")
            iso_type = _comp(el[2], 0) if len(el) > 2 else None
            # The ONE place container numbers are normalised: upper case, no padding. Files may
            # write "drfu6637477" or " DRFU6637477 "; everything after the parser sees one number.
            row = RowData(container_no=number.strip().upper(), iso_type=iso_type)
            rows.append(row)
            continue
        if row is None:  # header part
            if tag == "BGM" and bgm_code is None:
                bgm_code = _comp(el[0])
            elif tag == "DTM":
                qualifier, value = _dtm(seg)
                if qualifier == "137":
                    doc_time = _parse_time(value, "document date (DTM 137)")
                elif qualifier in ("132", "133", "180"):
                    times[qualifier] = _parse_time(value, f"DTM {qualifier}")
            elif tag == "LOC" and _comp(el[0]) == "165":
                location = _comp(el[1], 0) if len(el) > 1 else None
            elif tag == "TDT":
                vessel_fields = {
                    "voyage": _comp(el[1]) if len(el) > 1 else None,
                    "id": _comp(el[7], 0) if len(el) > 7 else None,
                    "name": _comp(el[7], 3) if len(el) > 7 else None,
                }
            continue
        # container part (segments after an EQD belong to that container)
        if tag == "RFF" and _comp(el[0], 0) == "VON":
            row.vessel_id = _comp(el[0], 1)
        elif tag == "NAD" and _comp(el[0]) == "CN":
            row.customer = (_comp(el[3]) if len(el) > 3 else None) or None
        elif tag == "MEA" and len(el) > 2 and _comp(el[2], 0) == "KGM":
            raw = _comp(el[2], 1)
            try:
                row.weight = int(raw)
            except (TypeError, ValueError) as exc:
                raise ParseError(f"bad weight {raw!r} for {row.container_no}") from exc
        elif tag == "FTX" and "NOT LOADED" in " ".join(str(_comp(e) or "") for e in el):
            row.not_loaded = True
        elif tag == "DTM":
            qualifier, value = _dtm(seg)
            if qualifier == "7":
                row.time = _parse_time(value, f"event time for {row.container_no}")
        # every other segment is ignored on purpose

    if not bgm_code:
        raise ParseError("missing BGM segment")
    if doc_time is None:
        raise ParseError("missing document date (DTM 137)")

    vessel = None
    if vessel_fields.get("id"):
        vessel = VesselInfo(
            id=vessel_fields["id"],
            name=vessel_fields.get("name") or vessel_fields["id"],
            voyage=vessel_fields.get("voyage") or "",
            arrival_time=times.get("132"),
            export_cutoff=times.get("180"),
            departure_time=times.get("133"),
        )
    return Header(message_type, bgm_code, doc_time, location, vessel), rows
