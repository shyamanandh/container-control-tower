"""Normalizer + loader: EDI files -> PostgreSQL.

Run:  python -m core.loader --dir data/generated/clean

Reads ONLY  <dir>/manifest.json, <dir>/edi/*.edi and <dir>/yard_occupancy.csv.
Safe to run again and again: each file is replaced as a unit (its old events are deleted and
re-inserted in one transaction), everything else is an upsert.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import psycopg

from core import db
from core.models import ParsedFile, ParseFailure
from parsers import parse_file

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]

# Rule id used for "this file could not be parsed" issues (not one of the data rules R1..R7).
PARSE_RULE_ID = "PARSE"


@dataclass
class LoadReport:
    files_total: int = 0
    files_parsed: int = 0
    files_failed: int = 0
    events_loaded: int = 0
    yard_days: int = 0
    failures: list[tuple[str, str]] = field(default_factory=list)


UPSERT_VESSEL = """
INSERT INTO vessels (id, name, voyage, status, arrival_time, export_cutoff, departure_time)
VALUES (%s, %s, %s, 'arrived', %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    voyage = EXCLUDED.voyage,
    arrival_time = COALESCE(EXCLUDED.arrival_time, vessels.arrival_time),
    export_cutoff = COALESCE(EXCLUDED.export_cutoff, vessels.export_cutoff),
    departure_time = COALESCE(EXCLUDED.departure_time, vessels.departure_time)
"""

# "First non-empty value wins": a later file never overwrites what we already know.
UPSERT_CONTAINER = """
INSERT INTO containers (container_no, direction, iso_type, customer, vessel_id)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (container_no) DO UPDATE SET
    iso_type = COALESCE(containers.iso_type, EXCLUDED.iso_type),
    customer = COALESCE(containers.customer, EXCLUDED.customer),
    vessel_id = COALESCE(containers.vessel_id, EXCLUDED.vessel_id)
"""

INSERT_EVENT = """
INSERT INTO events (container_no, event_type, timestamp, location, source_file,
                    vessel_id, weight, iso_type)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""

# Snapshot time = the newest file we have received. Status is derived from it.
UPDATE_VESSEL_STATUS = """
UPDATE vessels SET status = CASE
    WHEN vessels.departure_time <= s.t THEN 'departed'
    WHEN vessels.export_cutoff <= s.t THEN 'working'
    ELSE 'arrived'
END
FROM (SELECT max(received_at) AS t FROM edi_files) AS s
WHERE s.t IS NOT NULL
"""


def _first_merge(parsed: ParsedFile) -> list[tuple]:
    """One row per container for this file (first non-empty value wins inside the file too)."""
    merged: dict[str, dict] = {}
    for c in parsed.containers:
        m = merged.setdefault(c.container_no, {"direction": c.direction})
        for key in ("iso_type", "customer", "vessel_id"):
            if m.get(key) is None:
                m[key] = getattr(c, key)
    return [
        (no, m["direction"], m.get("iso_type"), m.get("customer"), m.get("vessel_id"))
        for no, m in merged.items()
    ]


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_file(
    conn: psycopg.Connection, filename: str, manifest_entry: dict,
    result: ParsedFile | ParseFailure, sha256: str | None = None,
) -> None:
    """Replace everything we know about one file, in one transaction."""
    failed = isinstance(result, ParseFailure)
    message_type = manifest_entry.get("message_type") or (None if failed else result.message_type)
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO edi_files
                (filename, message_type, received_at, parse_status, content_sha256)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (filename) DO UPDATE SET
                message_type = EXCLUDED.message_type,
                received_at = EXCLUDED.received_at,
                parse_status = EXCLUDED.parse_status,
                content_sha256 = EXCLUDED.content_sha256
            """,
            (
                filename,
                message_type,
                manifest_entry["received_at"],
                "failed" if failed else "parsed",
                sha256,
            ),
        )
        conn.execute("DELETE FROM events WHERE source_file = %s", (filename,))
        conn.execute(
            "DELETE FROM issues WHERE source_file = %s AND rule_id = %s", (filename, PARSE_RULE_ID)
        )
        if failed:
            conn.execute(
                "INSERT INTO issues (rule_id, severity, container_no, message, source_file) "
                "VALUES (%s, 'error', NULL, %s, %s)",
                (PARSE_RULE_ID, f"could not parse file: {result.message}", filename),
            )
            return
        v = result.vessel
        if v is not None:
            conn.execute(
                UPSERT_VESSEL,
                (v.id, v.name, v.voyage, v.arrival_time, v.export_cutoff, v.departure_time),
            )
        with conn.cursor() as cur:
            cur.executemany(UPSERT_CONTAINER, _first_merge(result))
            cur.executemany(
                INSERT_EVENT,
                [
                    (e.container_no, e.event_type, e.timestamp, e.location, e.source_file,
                     e.vessel_id, e.weight, e.iso_type)
                    for e in result.events
                ],
            )


def load_yard_occupancy(conn: psycopg.Connection, csv_path: Path) -> int:
    with csv_path.open(encoding="utf-8", newline="") as f:
        rows = [(r["date"], r["occupancy_pct"]) for r in csv.DictReader(f)]
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO yard_occupancy (date, occupancy_pct) VALUES (%s, %s) "
            "ON CONFLICT (date) DO UPDATE SET occupancy_pct = EXCLUDED.occupancy_pct",
            rows,
        )
    return len(rows)


def load_directory(conn: psycopg.Connection, data_dir: Path) -> LoadReport:
    data_dir = Path(data_dir)
    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    report = LoadReport(files_total=len(manifest))
    for entry in manifest:
        filename = entry["filename"]
        path = data_dir / "edi" / filename
        result = parse_file(path)
        digest = sha256_of(path.read_bytes()) if path.exists() else None
        load_file(conn, filename, entry, result, digest)
        if isinstance(result, ParseFailure):
            report.files_failed += 1
            report.failures.append((filename, result.message))
        else:
            report.files_parsed += 1
            report.events_loaded += len(result.events)
    report.yard_days = load_yard_occupancy(conn, data_dir / "yard_occupancy.csv")
    conn.execute(UPDATE_VESSEL_STATUS)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Load simulator output into PostgreSQL")
    parser.add_argument("--dir", type=Path, default=ROOT / "data" / "generated" / "clean")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with db.connect() as conn:
        report = load_directory(conn, args.dir)
    print(
        f"files: {report.files_total} total, {report.files_parsed} parsed, "
        f"{report.files_failed} failed; events loaded: {report.events_loaded}; "
        f"yard days: {report.yard_days}"
    )
    for name, message in report.failures:
        print(f"  FAILED {name}: {message}")


if __name__ == "__main__":
    main()
