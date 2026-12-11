"""Helpers shared by the ML tests."""

import csv
import json
from datetime import date, datetime
from pathlib import Path

from core.timeline import TimelineEvent, build_timeline
from ml.features import Source
from parsers import parse_file


def source_from_files(out: Path) -> Source:
    """Build a Source straight from the generated EDI files (no database)."""
    manifest = sorted(json.loads((out / "manifest.json").read_text("utf-8")),
                      key=lambda m: (m["received_at"], m["filename"]))
    snapshot = max(datetime.fromisoformat(m["received_at"]) for m in manifest)
    info: dict[str, dict] = {}
    events: dict[str, list[TimelineEvent]] = {}
    for m in manifest:
        parsed = parse_file(out / "edi" / m["filename"])
        for c in parsed.containers:
            cur = info.setdefault(c.container_no, {"direction": c.direction})
            for key in ("iso_type", "customer", "vessel_id"):  # first non-empty value wins
                if cur.get(key) is None and getattr(c, key):
                    cur[key] = getattr(c, key)
        for e in parsed.events:
            events.setdefault(e.container_no, []).append(
                TimelineEvent(event_type=e.event_type, timestamp=e.timestamp))
    timelines = {
        no: build_timeline(no, i["direction"], events.get(no, []), snapshot,
                           iso_type=i.get("iso_type"), customer=i.get("customer"),
                           vessel_id=i.get("vessel_id"))
        for no, i in info.items()
    }
    with (out / "yard_occupancy.csv").open(newline="", encoding="utf-8") as f:
        occupancy = {date.fromisoformat(r["date"]): float(r["occupancy_pct"])
                     for r in csv.DictReader(f)}
    return Source(timelines, occupancy, snapshot)
